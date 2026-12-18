"""Every call the API makes to the authorization server's Admin REST API (Keycloak 26.8) lives in this module.

The API authenticates as the confidential client AUTH_SERVER_ADMIN_CLIENT_ID with the client credentials grant at
AUTH_SERVER_TOKEN_URL; its access token is cached until shortly before it expires. That client is a narrowly scoped
service account whose fine-grained admin permissions let it manage third-party clients, non-admin users and
organizations, but not the official or built-in clients (keycloak/realm.yaml, keycloak/README.md). Since 26.8 the
Admin REST API also requires the built-in ``kc-admin-api`` client scope in the token (ADMIN_TOKEN_SCOPE, requested
explicitly so a client without it fails at the token endpoint with ``invalid_scope`` rather than with a 401 on every
call).

Only fields that are not deprecated in 26.8 are used (Keycloak 27 removes the deprecated Admin REST API fields), and
every client is created with ``fullScopeAllowed: false``. Dynamic client registration is never used: clients are
created here, with an accountable owner recorded in the API's registry and in the client's ``firebim.*`` attributes.

Errors from the authorization server become :class:`AuthServerError` subclasses; :func:`api_error` maps them to the
API's error responses.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

import httpx

from app.core.config import settings
from app.core.errors import ApiError

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT = httpx.Timeout(10.0, connect=3.0)
# Keycloak 26.8: the Admin REST API accepts only tokens with this built-in client scope (and the audience it adds).
ADMIN_TOKEN_SCOPE = "kc-admin-api"
# Refresh the admin token this long before it expires.
TOKEN_EXPIRY_MARGIN_SECONDS = 30.0
REQUIRED_ACTION_CONFIGURE_OTP = "CONFIGURE_TOTP"
# Users fetched per request when listing the accounts at a domain.
USER_PAGE_SIZE = 100
# How long the realm's client scopes (names, ids, tiers) are cached.
CLIENT_SCOPES_TTL_SECONDS = 60.0
# Client attributes (all values are strings).
ATTR_PKCE = "pkce.code.challenge.method"
ATTR_DEVICE_FLOW = "oauth2.device.authorization.grant.enabled"
ATTR_POST_LOGOUT_REDIRECT_URIS = "post.logout.redirect.uris"
ATTR_USE_JWKS_STRING = "use.jwks.string"
ATTR_USE_JWKS_URL = "use.jwks.url"
ATTR_JWKS_STRING = "jwks.string"
ATTR_LOGO_URI = "logoUri"
ATTR_POLICY_URI = "policyUri"
ATTR_VERIFIED = "firebim.verified"
ATTR_OWNER_TYPE = "firebim.owner_type"
ATTR_OWNER_ID = "firebim.owner_id"
ATTR_KIND = "firebim.kind"
TIER_ATTRIBUTE = "firebim.tier"
ATTR_CONSENT_TEXT = "consent.screen.text"
AUTHENTICATOR_SECRET = "client-secret"
AUTHENTICATOR_JWT = "client-jwt"


class AuthServerError(Exception):
    """A failed Admin REST API call."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class AuthServerUnavailable(AuthServerError):
    """Not reachable, timed out, or answered with a server error."""


class AuthServerNotConfigured(AuthServerError):
    """AUTH_SERVER_ADMIN_URL, AUTH_SERVER_TOKEN_URL or the admin client credentials are not set."""


class AuthServerConflict(AuthServerError):
    """409, e.g. a client id or username that exists already."""


class AuthServerNotFound(AuthServerError):
    """404."""


class AuthServerRejected(AuthServerError):
    """400: the authorization server refused the request (e.g. an invalid redirect URI)."""


class AuthServerForbidden(AuthServerError):
    """401/403 for the admin client itself: its credentials or roles are wrong."""


def api_error(exc: AuthServerError) -> ApiError:
    """The API error response for a failed Admin REST API call."""
    if isinstance(exc, AuthServerConflict):
        return ApiError(409, f"The authorization server reports a conflict: {exc}", "AUTH_SERVER_CONFLICT")
    if isinstance(exc, AuthServerNotFound):
        return ApiError(404, f"Not found in the authorization server: {exc}", "AUTH_SERVER_NOT_FOUND")
    if isinstance(exc, AuthServerRejected):
        return ApiError(422, f"The authorization server rejected the request: {exc}", "AUTH_SERVER_REJECTED")
    if isinstance(exc, AuthServerNotConfigured):
        return ApiError(503, "The authorization server's admin API is not configured", "AUTH_SERVER_NOT_CONFIGURED")
    if isinstance(exc, AuthServerForbidden):
        return ApiError(502, "The API is not allowed to manage the authorization server", "AUTH_SERVER_FORBIDDEN")
    return ApiError(503, "The authorization server is unavailable", "AUTH_SERVER_UNAVAILABLE")


@dataclass(frozen=True)
class ClientScope:
    id: str
    name: str
    description: str
    # "open", "approval" or "first-party"; None for scopes without the firebim.tier attribute.
    tier: str | None
    # What the consent screen shows: plain text, or a ``${messageKey}`` of the login theme for built-in scopes.
    consent_text: str = ""


@dataclass
class ClientSpec:
    """What the API wants a client to look like; :meth:`AuthServerAdmin.client_representation` renders it."""

    client_id: str
    name: str
    kind: str  # "app" | "service-account"
    owner_type: str
    owner_id: str
    description: str | None = None
    public: bool = False
    redirect_uris: list[str] = field(default_factory=list)
    web_origins: list[str] = field(default_factory=list)
    post_logout_redirect_uris: list[str] = field(default_factory=list)
    device_flow: bool = False
    service_account: bool = False
    consent_required: bool = False
    verified: bool = False
    # "client-secret" or "client-jwt" (private_key_jwt with the public keys in ``jwks``).
    authenticator: str = AUTHENTICATOR_SECRET
    jwks: dict[str, Any] | None = None
    logo_url: str | None = None
    privacy_policy_url: str | None = None
    homepage_url: str | None = None
    enabled: bool = True


def _error_message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.text[:200] or response.reason_phrase
    if isinstance(body, dict):
        for name in ("errorMessage", "error_description", "error"):
            if isinstance(body.get(name), str):
                return body[name]
    return response.reason_phrase


def _location_id(response: httpx.Response) -> str | None:
    location = response.headers.get("location")
    return location.rstrip("/").rsplit("/", 1)[-1] if location else None


class AuthServerAdmin:
    """A client for one realm's Admin REST API."""

    def __init__(
        self,
        *,
        base_url: str,
        token_url: str,
        client_id: str,
        client_secret: str,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token_url = token_url
        self.client_id = client_id
        self.client_secret = client_secret
        self._transport = transport
        self._clock = clock
        self._token: str | None = None
        self._token_expires_at = 0.0
        self._token_lock = asyncio.Lock()
        self._scopes: list[ClientScope] | None = None
        self._scopes_expire_at = 0.0

    # --- plumbing ----------------------------------------------------------------------------------------------------

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=REQUEST_TIMEOUT, transport=self._transport, follow_redirects=False)

    def _check_configured(self) -> None:
        if not (self.base_url and self.token_url and self.client_id and self.client_secret):
            raise AuthServerNotConfigured("admin API settings missing")

    async def _access_token(self) -> str:
        self._check_configured()
        async with self._token_lock:
            if self._token and self._clock() < self._token_expires_at:
                return self._token
            try:
                async with self._client() as client:
                    response = await client.post(
                        self.token_url,
                        data={"grant_type": "client_credentials", "scope": ADMIN_TOKEN_SCOPE},
                        auth=(self.client_id, self.client_secret),
                    )
            except httpx.HTTPError as exc:
                raise AuthServerUnavailable(f"token request failed: {exc!r}") from exc
            if response.status_code in (400, 401, 403):
                raise AuthServerForbidden(f"admin client token refused: {_error_message(response)}", status_code=401)
            if response.status_code != 200:
                raise AuthServerUnavailable(f"token endpoint answered {response.status_code}")
            body = response.json()
            self._token = body["access_token"]
            lifetime = float(body.get("expires_in", 60))
            self._token_expires_at = self._clock() + max(0.0, lifetime - TOKEN_EXPIRY_MARGIN_SECONDS)
            return self._token

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        params: dict[str, Any] | None = None,
        not_found_ok: bool = False,
    ) -> httpx.Response | None:
        url = f"{self.base_url}{path}"
        for attempt in (1, 2):
            token = await self._access_token()
            try:
                async with self._client() as client:
                    response = await client.request(
                        method, url, json=json_body, params=params, headers={"Authorization": f"Bearer {token}"}
                    )
            except httpx.HTTPError as exc:
                raise AuthServerUnavailable(f"{method} {path} failed: {exc!r}") from exc
            if response.status_code == 401 and attempt == 1:
                self._token = None  # revoked or expired early: fetch a new one once
                continue
            break
        status = response.status_code
        if status < 300:
            return response
        message = f"{method} {path}: {_error_message(response)}"
        if status == 404:
            if not_found_ok:
                return None
            raise AuthServerNotFound(message, status_code=status)
        if status == 409:
            raise AuthServerConflict(message, status_code=status)
        if status == 400:
            raise AuthServerRejected(message, status_code=status)
        if status in (401, 403):
            raise AuthServerForbidden(message, status_code=status)
        raise AuthServerUnavailable(message, status_code=status)

    # --- client scopes -----------------------------------------------------------------------------------------------

    async def list_client_scopes(self, *, refresh: bool = False) -> list[ClientScope]:
        """The realm's client scopes with their tier, cached for CLIENT_SCOPES_TTL_SECONDS."""
        if not refresh and self._scopes is not None and self._clock() < self._scopes_expire_at:
            return self._scopes
        response = await self._request("GET", "/client-scopes")
        scopes = []
        for item in response.json():
            attributes = item.get("attributes") or {}
            scopes.append(
                ClientScope(
                    id=item["id"],
                    name=item["name"],
                    description=item.get("description") or "",
                    tier=attributes.get(TIER_ATTRIBUTE),
                    consent_text=attributes.get(ATTR_CONSENT_TEXT) or "",
                )
            )
        self._scopes = scopes
        self._scopes_expire_at = self._clock() + CLIENT_SCOPES_TTL_SECONDS
        return scopes

    async def _scope_ids(self, names: Iterable[str]) -> dict[str, str]:
        by_name = {scope.name: scope.id for scope in await self.list_client_scopes()}
        missing = sorted(set(names) - by_name.keys())
        if missing:
            by_name = {scope.name: scope.id for scope in await self.list_client_scopes(refresh=True)}
            missing = sorted(set(names) - by_name.keys())
            if missing:
                raise AuthServerRejected(f"unknown client scopes: {', '.join(missing)}")
        return by_name

    async def set_client_scopes(
        self, client_uuid: str, *, default: Iterable[str], optional: Iterable[str], managed: Iterable[str]
    ) -> None:
        """Make the client's ``managed`` scopes exactly ``default`` (always granted) and ``optional`` (on request).

        Scopes outside ``managed`` (the realm's own defaults such as profile, email, basic) are left alone."""
        default, optional, managed = set(default), set(optional) - set(default), set(managed)
        managed |= default | optional
        ids = await self._scope_ids(default | optional)
        for kind, wanted in (("default-client-scopes", default), ("optional-client-scopes", optional)):
            path = f"/clients/{client_uuid}/{kind}"
            current = {item["name"]: item["id"] for item in (await self._request("GET", path)).json()}
            for name in sorted((current.keys() & managed) - wanted):
                await self._request("DELETE", f"{path}/{current[name]}")
            for name in sorted(wanted - current.keys()):
                await self._request("PUT", f"{path}/{ids[name]}")

    # --- clients -----------------------------------------------------------------------------------------------------

    @staticmethod
    def client_representation(spec: ClientSpec) -> dict[str, Any]:
        """A ClientRepresentation (non-deprecated 26.8 fields only) for ``spec``."""
        attributes = {
            ATTR_KIND: spec.kind,
            ATTR_OWNER_TYPE: spec.owner_type,
            ATTR_OWNER_ID: spec.owner_id,
            ATTR_VERIFIED: "true" if spec.verified else "false",
            ATTR_DEVICE_FLOW: "true" if spec.device_flow else "false",
            # "-" disables post-logout redirects; an absent attribute would allow every redirect URI.
            ATTR_POST_LOGOUT_REDIRECT_URIS: "##".join(spec.post_logout_redirect_uris) or "-",
        }
        if spec.redirect_uris:
            attributes[ATTR_PKCE] = "S256"
        if spec.authenticator == AUTHENTICATOR_JWT:
            attributes[ATTR_USE_JWKS_URL] = "false"
            attributes[ATTR_USE_JWKS_STRING] = "true"
            attributes[ATTR_JWKS_STRING] = json.dumps(spec.jwks or {"keys": []}, separators=(",", ":"))
        if spec.logo_url:
            attributes[ATTR_LOGO_URI] = spec.logo_url
        if spec.privacy_policy_url:
            attributes[ATTR_POLICY_URI] = spec.privacy_policy_url
        representation: dict[str, Any] = {
            "clientId": spec.client_id,
            "name": spec.name,
            "description": spec.description or "",
            "enabled": spec.enabled,
            "protocol": "openid-connect",
            "publicClient": spec.public,
            "bearerOnly": False,
            "standardFlowEnabled": bool(spec.redirect_uris),
            "implicitFlowEnabled": False,
            "directAccessGrantsEnabled": False,
            "serviceAccountsEnabled": spec.service_account,
            "consentRequired": spec.consent_required,
            "fullScopeAllowed": False,
            "redirectUris": list(spec.redirect_uris),
            "webOrigins": list(spec.web_origins),
            "attributes": attributes,
        }
        if spec.homepage_url:
            representation["baseUrl"] = spec.homepage_url
        if not spec.public:
            representation["clientAuthenticatorType"] = spec.authenticator
        return representation

    async def create_client(self, spec: ClientSpec) -> str:
        """Create the client; returns its internal id (UUID)."""
        response = await self._request("POST", "/clients", json_body=self.client_representation(spec))
        client_uuid = _location_id(response)
        if client_uuid is None:
            found = await self.find_client(spec.client_id)
            if found is None:
                raise AuthServerUnavailable(f"created client {spec.client_id} cannot be found")
            client_uuid = found["id"]
        return client_uuid

    async def find_client(self, client_id: str) -> dict[str, Any] | None:
        """The ClientRepresentation with this clientId, or None."""
        response = await self._request("GET", "/clients", params={"clientId": client_id, "search": "false"})
        matches = [item for item in response.json() if item.get("clientId") == client_id]
        return matches[0] if matches else None

    async def get_client(self, client_uuid: str) -> dict[str, Any]:
        return (await self._request("GET", f"/clients/{client_uuid}")).json()

    async def update_client(self, client_uuid: str, spec: ClientSpec) -> None:
        """Bring the client in line with ``spec`` (read, merge, write the full representation)."""
        current = await self.get_client(client_uuid)
        wanted = self.client_representation(spec)
        attributes = dict(current.get("attributes") or {})
        attributes.update(wanted.pop("attributes"))
        if spec.authenticator != AUTHENTICATOR_JWT:
            for name in (ATTR_USE_JWKS_STRING, ATTR_JWKS_STRING):
                attributes.pop(name, None)
        if not spec.redirect_uris:
            attributes.pop(ATTR_PKCE, None)
        # Optional fields the spec leaves out were cleared: clear them on the client too.
        for name, value in ((ATTR_LOGO_URI, spec.logo_url), (ATTR_POLICY_URI, spec.privacy_policy_url)):
            if not value:
                attributes.pop(name, None)
        current.update(wanted)
        if not spec.homepage_url:
            current["baseUrl"] = ""
        current["attributes"] = attributes
        await self._request("PUT", f"/clients/{client_uuid}", json_body=current)

    async def update_client_attributes(self, client_uuid: str, attributes: dict[str, str]) -> None:
        current = await self.get_client(client_uuid)
        current["attributes"] = {**(current.get("attributes") or {}), **attributes}
        await self._request("PUT", f"/clients/{client_uuid}", json_body=current)

    async def set_client_enabled(self, client_uuid: str, enabled: bool) -> None:
        """Enable or disable a client. Disabling stops new tokens and refreshes; the API refuses its access tokens."""
        current = await self.get_client(client_uuid)
        current["enabled"] = enabled
        await self._request("PUT", f"/clients/{client_uuid}", json_body=current)

    async def delete_client(self, client_uuid: str) -> None:
        await self._request("DELETE", f"/clients/{client_uuid}", not_found_ok=True)

    async def get_client_secret(self, client_uuid: str) -> str:
        return (await self._request("GET", f"/clients/{client_uuid}/client-secret")).json()["value"]

    async def rotate_client_secret(self, client_uuid: str) -> str:
        return (await self._request("POST", f"/clients/{client_uuid}/client-secret")).json()["value"]

    async def get_service_account_user(self, client_uuid: str) -> dict[str, Any]:
        """The UserRepresentation of the client's service-account user (its id is the ``sub`` of its tokens)."""
        return (await self._request("GET", f"/clients/{client_uuid}/service-account-user")).json()

    # --- consents ----------------------------------------------------------------------------------------------------

    async def user_consents(self, user_id: str) -> list[dict[str, Any]]:
        """The user's consents (UserConsentRepresentation): client id, granted scopes, created and updated times."""
        return (await self._request("GET", f"/users/{quote(user_id, safe='')}/consents")).json()

    async def revoke_consent(self, user_id: str, client_id: str) -> None:
        """Withdraw the user's consent to the client and revoke the client's offline tokens for the user."""
        await self._request("DELETE", f"/users/{quote(user_id, safe='')}/consents/{quote(client_id, safe='')}")

    # --- organizations -----------------------------------------------------------------------------------------------

    async def user_organizations(self, user_id: str) -> list[dict[str, Any]]:
        """The organizations (OrganizationRepresentation) the user is a member of."""
        response = await self._request("GET", f"/organizations/members/{quote(user_id, safe='')}/organizations")
        return response.json()

    async def get_organization(self, organization_id: str) -> dict[str, Any] | None:
        response = await self._request("GET", f"/organizations/{quote(organization_id, safe='')}", not_found_ok=True)
        return response.json() if response is not None else None

    async def is_organization_member(self, organization_id: str, user_id: str) -> bool:
        return any(org.get("id") == organization_id for org in await self.user_organizations(user_id))

    async def add_organization_member(self, organization_id: str, user_id: str) -> None:
        """Make an existing user an unmanaged member (deleting the organization later keeps the account)."""
        await self._request("POST", f"/organizations/{quote(organization_id, safe='')}/members", json_body=user_id)

    # --- users and groups ------------------------------------------------------------------------------------------

    async def find_user_by_username(self, username: str) -> dict[str, Any] | None:
        response = await self._request(
            "GET", "/users", params={"username": username, "exact": "true", "briefRepresentation": "true"}
        )
        matches = [item for item in response.json() if (item.get("username") or "").lower() == username.lower()]
        return matches[0] if matches else None

    async def users_at_domain(self, domain: str) -> list[dict[str, Any]]:
        """Every user whose email address is at ``domain`` (case-insensitive)."""
        suffix = f"@{domain.lower()}"
        users: list[dict[str, Any]] = []
        first = 0
        while True:
            response = await self._request(
                "GET",
                "/users",
                params={"email": suffix, "first": first, "max": USER_PAGE_SIZE, "briefRepresentation": "true"},
            )
            page = response.json()
            users += [user for user in page if (user.get("email") or "").lower().endswith(suffix)]
            if len(page) < USER_PAGE_SIZE:
                return users
            first += USER_PAGE_SIZE

    async def user_credentials(self, user_id: str) -> list[dict[str, Any]]:
        return (await self._request("GET", f"/users/{quote(user_id, safe='')}/credentials")).json()

    async def delete_credential(self, user_id: str, credential_id: str) -> None:
        await self._request("DELETE", f"/users/{quote(user_id, safe='')}/credentials/{quote(credential_id, safe='')}")

    async def find_user_by_email(self, email: str) -> dict[str, Any] | None:
        response = await self._request(
            "GET", "/users", params={"email": email, "exact": "true", "briefRepresentation": "true"}
        )
        matches = [item for item in response.json() if (item.get("email") or "").lower() == email.lower()]
        return matches[0] if matches else None

    async def create_user(
        self,
        *,
        username: str,
        email: str | None,
        enabled: bool = True,
        first_name: str | None = None,
        last_name: str | None = None,
        password: dict[str, Any] | None = None,
    ) -> str:
        """Create a user; returns its id. Without ``password`` (an imported password credential representation) it has
        no credentials and the user sets a password with "Forgot password".

        Without a password the address counts as verified: the reset mail is the first thing that lets anyone into
        the account, so it proves the address, and an unverified one would make Keycloak send a verification mail as
        well. With one, nothing has proven the address, so Keycloak asks for its verification at the first sign-in."""
        body: dict[str, Any] = {"username": username, "enabled": enabled, "emailVerified": False}
        if email:
            body["email"] = email
            body["emailVerified"] = password is None
        if password is not None:
            body["credentials"] = [password]
        if first_name:
            body["firstName"] = first_name
        if last_name:
            body["lastName"] = last_name
        response = await self._request("POST", "/users", json_body=body)
        user_id = _location_id(response)
        if user_id is None:
            found = await self.find_user_by_username(username)
            if found is None:
                raise AuthServerUnavailable(f"created user {username} cannot be found")
            user_id = found["id"]
        return user_id

    async def get_user(self, user_id: str) -> dict[str, Any]:
        """The user's full representation."""
        return (await self._request("GET", f"/users/{quote(user_id, safe='')}")).json()

    async def set_user_enabled(self, user_id: str, enabled: bool) -> None:
        """Enable or disable the user's account (a disabled one cannot sign in or refresh tokens)."""
        path = f"/users/{quote(user_id, safe='')}"
        user = (await self._request("GET", path)).json()
        if user.get("enabled") != enabled:
            await self._request("PUT", path, json_body={**user, "enabled": enabled})

    async def set_user_names(self, user: dict[str, Any], *, first_name: str | None, last_name: str | None) -> None:
        """Set the names of ``user`` (its full representation, from get_user); an empty one is left as it is."""
        names = {key: value for key, value in (("firstName", first_name), ("lastName", last_name)) if value}
        await self._request("PUT", f"/users/{quote(user['id'], safe='')}", json_body={**user, **names})

    async def find_group(self, name: str) -> dict[str, Any] | None:
        """The top-level group called ``name``."""
        response = await self._request(
            "GET", "/groups", params={"search": name, "exact": "true", "briefRepresentation": "true"}
        )
        matches = [item for item in response.json() if item.get("name") == name]
        return matches[0] if matches else None

    async def add_user_to_group(self, user_id: str, group_id: str) -> None:
        await self._request("PUT", f"/users/{quote(user_id, safe='')}/groups/{quote(group_id, safe='')}")

    async def require_otp_setup(self, user_id: str) -> None:
        """Have the user set up a one-time code at their next sign-in, unless they have one already."""
        if any(credential.get("type") == "otp" for credential in await self.user_credentials(user_id)):
            return
        path = f"/users/{quote(user_id, safe='')}"
        user = (await self._request("GET", path)).json()
        actions = sorted({*(user.get("requiredActions") or []), REQUIRED_ACTION_CONFIGURE_OTP})
        await self._request("PUT", path, json_body={**user, "requiredActions": actions})


_admin: AuthServerAdmin | None = None


def get_auth_server_admin() -> AuthServerAdmin:
    """The process-wide admin API client built from the settings (a FastAPI dependency; tests override it)."""
    global _admin
    if _admin is None:
        _admin = AuthServerAdmin(
            base_url=settings.AUTH_SERVER_ADMIN_URL,
            token_url=settings.AUTH_SERVER_TOKEN_URL,
            client_id=settings.AUTH_SERVER_ADMIN_CLIENT_ID,
            client_secret=settings.AUTH_SERVER_ADMIN_CLIENT_SECRET.get_secret_value(),
        )
    return _admin


__all__ = [
    "AuthServerAdmin",
    "AuthServerConflict",
    "AuthServerError",
    "AuthServerForbidden",
    "AuthServerNotConfigured",
    "AuthServerNotFound",
    "AuthServerRejected",
    "AuthServerUnavailable",
    "ClientScope",
    "ClientSpec",
    "api_error",
    "get_auth_server_admin",
]
