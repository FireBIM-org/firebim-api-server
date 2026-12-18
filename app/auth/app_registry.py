"""Registration, review and suspension of third-party apps and service accounts (docs/auth-design.md,
"Third-party developer programme"), shared by the developer and admin routes (app/api/developer.py,
app/api/admin_apps.py). Every authorization-server call goes through app/auth/authz_server_admin.py.

Scope rules, by the tier each client scope carries in the authorization server (attribute ``firebim.tier``):

- open: any registered client may hold it;
- approval: only after review; an approved app holds the approval-tier scopes granted to it;
- first-party: never assignable here (the admin scope belongs to the official web client only).

Apps get their scopes as optional client scopes, so the consent screen lists what the app requests, plus the audience
scope (OIDC_AUDIENCE) as a default scope. Service accounts get theirs as default scopes (client credentials tokens
carry them without asking) and may hold open-tier scopes only.
"""

from __future__ import annotations

import copy
import ipaddress
import logging
import secrets
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import func
from sqlmodel import Session, select

from app.auth.admin import admin_denial
from app.auth.authz_server_admin import (
    AUTHENTICATOR_JWT,
    AUTHENTICATOR_SECRET,
    AuthServerAdmin,
    AuthServerError,
    ClientScope,
    ClientSpec,
    api_error,
)
from app.auth.dpop import jwk_thumbprint
from app.auth.principal import Principal
from app.core.config import settings
from app.core.errors import ApiError
from app.models.models import OAuthApp, OAuthAppUser, OrganizationAdmin, ServiceAccount, User

logger = logging.getLogger(__name__)

OPEN, APPROVAL, FIRST_PARTY = "open", "approval", "first-party"
UNAPPROVED, PENDING, APPROVED, REJECTED, SUSPENDED = "unapproved", "pending", "approved", "rejected", "suspended"
ACTIVE = "active"
# Removed from every client the API manages, should the realm's defaults bring them: third-party tokens carry no roles
# (full scope is off), so the consent screen must not list "User roles".
UNWANTED_SCOPES = ("roles",)
# Standard OIDC scopes every client may request; they are not managed per client.
STANDARD_SCOPES = frozenset({"openid", "profile", "email", "offline_access", "organization"})
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_PRIVATE_JWK_MEMBERS = frozenset({"d", "p", "q", "dp", "dq", "qi", "oth", "k"})


def _invalid(detail: str, code: str = "INVALID_CLIENT_METADATA") -> ApiError:
    return ApiError(422, detail, code)


async def call(coroutine):
    """Await an authorization-server call, turning its errors into API errors."""
    try:
        return await coroutine
    except AuthServerError as exc:
        logger.warning("Admin REST API call failed: %s", exc)
        raise api_error(exc) from exc


# --- scopes -----------------------------------------------------------------------------------------------------------


async def tiered_scopes(admin: AuthServerAdmin) -> dict[str, ClientScope]:
    """The realm's API scopes (those with a tier), by name."""
    return {scope.name: scope for scope in await call(admin.list_client_scopes()) if scope.tier}


def check_requested_scopes(requested: list[str], tiers: dict[str, ClientScope], *, allow_approval: bool) -> list[str]:
    """``requested`` without standard OIDC scopes and duplicates; 422 for unknown, first-party or (when not allowed)
    approval-tier scopes."""
    names: list[str] = []
    for name in requested:
        if name in STANDARD_SCOPES or name in names:
            continue
        scope = tiers.get(name)
        if scope is None:
            raise _invalid(f"Unknown scope {name!r}", "UNKNOWN_SCOPE")
        if scope.tier == FIRST_PARTY:
            raise ApiError(403, f"The scope {name} is reserved for the official FireBIM app", "FIRST_PARTY_SCOPE")
        if scope.tier == APPROVAL and not allow_approval:
            raise _invalid(f"The scope {name} needs approval and is not available here", "APPROVAL_SCOPE")
        if scope.tier not in (OPEN, APPROVAL):
            raise _invalid(f"The scope {name} has an unknown tier", "UNKNOWN_SCOPE")
        names.append(name)
    return names


def granted_app_scopes(app: OAuthApp, tiers: dict[str, ClientScope]) -> list[str]:
    """The API scopes an app may hold now: its requested open-tier scopes plus, while it is verified, the approval-tier
    ones approved."""
    approved = set(app.approved_scopes or []) if app.verified else set()
    granted = []
    for name in app.scopes or []:
        scope = tiers.get(name)
        if scope is None:
            continue
        if scope.tier == OPEN or (scope.tier == APPROVAL and name in approved):
            granted.append(name)
    return granted


async def sync_app_scopes(admin: AuthServerAdmin, app: OAuthApp, tiers: dict[str, ClientScope]) -> None:
    await call(
        admin.set_client_scopes(
            app.server_client_id,
            default=[settings.OIDC_AUDIENCE],
            optional=granted_app_scopes(app, tiers),
            managed=[*tiers, settings.OIDC_AUDIENCE, *UNWANTED_SCOPES],
        )
    )


async def sync_service_account_scopes(
    admin: AuthServerAdmin, account: ServiceAccount, tiers: dict[str, ClientScope]
) -> None:
    await call(
        admin.set_client_scopes(
            account.server_client_id,
            default=[settings.OIDC_AUDIENCE, *account.scopes],
            optional=[],
            managed=[*tiers, settings.OIDC_AUDIENCE, *UNWANTED_SCOPES],
        )
    )


# --- URI validation (exact, no wildcards, HTTPS or RFC 8252 loopback) -------------------------------------------------


def _origin(parts) -> str:
    default_port = {"http": 80, "https": 443}.get(parts.scheme)
    port = parts.port
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    return f"{parts.scheme}://{host}" if port in (None, default_port) else f"{parts.scheme}://{host}:{port}"


def _is_loopback(host: str | None) -> bool:
    if not host:
        return False
    if host in LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_uri(uri: str, *, allow_loopback_http: bool, what: str) -> str:
    """An exact redirect URI: absolute, no wildcard, no fragment or credentials; HTTPS or (if allowed) loopback HTTP."""
    uri = uri.strip()
    if not uri or "*" in uri or len(uri) > 500:
        raise _invalid(f"{what} {uri!r}: exact URIs only, without wildcards")
    try:
        parts = urlsplit(uri)
        parts.port  # noqa: B018 (raises ValueError for an invalid port)
    except ValueError:
        raise _invalid(f"{what} {uri!r} is not a valid URL") from None
    if not parts.hostname or parts.fragment or parts.username or parts.password:
        raise _invalid(f"{what} {uri!r} must be an absolute URL without fragment or credentials")
    if parts.scheme == "https" or (allow_loopback_http and parts.scheme == "http" and _is_loopback(parts.hostname)):
        return uri
    raise _invalid(f"{what} {uri!r} must use HTTPS")


# The app's optional public pages, with their names in messages: HTTPS only, wherever they are set.
APP_URL_FIELDS = {"homepage_url": "Homepage URL", "privacy_policy_url": "Privacy policy URL", "logo_url": "Logo URL"}


def check_optional_url(value: str | None, what: str) -> str | None:
    """None for an empty value (the field is cleared), else ``value`` checked as an HTTPS URL."""
    if value is None or not value.strip():
        return None
    return check_uri(value, allow_loopback_http=False, what=what)


def check_web_origin(origin: str, redirect_origins: set[str]) -> str:
    origin = origin.strip().rstrip("/")
    try:
        parts = urlsplit(origin)
        parts.port  # noqa: B018
    except ValueError:
        raise _invalid(f"Web origin {origin!r} is not a valid origin") from None
    if not parts.hostname or parts.path or parts.query or parts.fragment or "*" in origin:
        raise _invalid(f"Web origin {origin!r} must be scheme://host[:port] without a path or wildcard")
    if parts.scheme != "https" and not (parts.scheme == "http" and _is_loopback(parts.hostname)):
        raise _invalid(f"Web origin {origin!r} must use HTTPS")
    normalised = _origin(parts)
    if normalised not in redirect_origins:
        raise _invalid(f"Web origin {origin!r} is not the origin of any redirect URI")
    return normalised


def check_app_uris(
    *,
    client_type: str,
    redirect_uris: list[str],
    web_origins: list[str],
    post_logout_redirect_uris: list[str],
    device_flow: bool,
) -> tuple[list[str], list[str], list[str]]:
    """Validated ``(redirect_uris, web_origins, post_logout_redirect_uris)`` for an app; 422 otherwise."""
    public = client_type == "public"
    # Loopback HTTP serves native apps (RFC 8252) and a server-side app under development; a loopback address is only
    # reachable on the user's own machine.
    redirects = list(dict.fromkeys(check_uri(u, allow_loopback_http=True, what="Redirect URI") for u in redirect_uris))
    logouts = list(
        dict.fromkeys(
            check_uri(u, allow_loopback_http=True, what="Post-logout redirect URI") for u in post_logout_redirect_uris
        )
    )
    if not redirects and not device_flow:
        raise _invalid("An app needs at least one redirect URI or the device flow")
    if web_origins and not public:
        raise _invalid(
            "Confidential apps keep their secret on a server and call the API from there: they have no web origins. "
            "A browser app must be a public client (Authorization Code with PKCE, no secret)",
            "CLIENT_TYPE_MISMATCH",
        )
    redirect_origins = {_origin(urlsplit(uri)) for uri in redirects}
    origins = list(dict.fromkeys(check_web_origin(origin, redirect_origins) for origin in web_origins))
    return redirects, origins, logouts


def check_jwks(jwks: dict[str, Any]) -> list[str]:
    """The key ids of a JWKS of public signing keys; 422 for private or unsuitable keys."""
    keys = jwks.get("keys")
    if not isinstance(keys, list) or not keys:
        raise _invalid("The JWKS must contain at least one key", "INVALID_JWKS")
    key_ids = []
    for key in keys:
        if not isinstance(key, dict) or key.get("kty") not in ("RSA", "EC", "OKP"):
            raise _invalid("Every key must be an RSA, EC or OKP public key", "INVALID_JWKS")
        if _PRIVATE_JWK_MEMBERS & key.keys():
            raise _invalid("The JWKS must contain public keys only; never upload a private key", "INVALID_JWKS")
        if key.get("use") not in (None, "sig"):
            raise _invalid("Keys must be signing keys (use: sig)", "INVALID_JWKS")
        try:
            key_ids.append(str(key.get("kid") or jwk_thumbprint(key)))
        except Exception:
            raise _invalid("A key lacks required members", "INVALID_JWKS") from None
    return key_ids


def check_app_name(name: str, principal: Principal) -> str:
    name = name.strip()
    if not name:
        raise _invalid("The name must not be empty")
    if "firebim" in name.lower().replace(" ", "").replace("-", "") and admin_denial(principal) is not None:
        raise _invalid("App names must not be confusable with FireBIM", "CONFUSABLE_NAME")
    return name


# --- owners and permissions ----------------------------------------------------------------------------------------


def require_developer(principal: Principal) -> User:
    """Developer endpoints are first-party: a user signed in through an official client."""
    if not principal.is_user:
        raise ApiError(403, "Service accounts cannot manage apps", "FORBIDDEN")
    if principal.client_id not in settings.official_client_ids:
        raise ApiError(403, "Apps are managed from the official FireBIM web app only", "FIRST_PARTY_ONLY")
    return principal.user


def is_platform_admin(principal: Principal) -> bool:
    return admin_denial(principal) is None


def org_admin_ids(db: Session, user_id: str) -> set[str]:
    return set(db.exec(select(OrganizationAdmin.organization_id).where(OrganizationAdmin.user_id == user_id)).all())


async def manageable_organizations(db: Session, admin: AuthServerAdmin, principal: Principal) -> set[str]:
    """Organizations the caller may manage: a member (authorization server) holding the API's org-admin role."""
    granted = org_admin_ids(db, principal.user.id)
    if not granted:
        return set()
    memberships = {org.get("id") for org in await call(admin.user_organizations(principal.subject))}
    return granted & memberships


async def require_owner_access(
    db: Session, admin: AuthServerAdmin, principal: Principal, owner_type: str, owner_id: str
) -> None:
    """403 unless the caller may manage things owned by (owner_type, owner_id)."""
    if owner_type == "user" and owner_id == principal.user.id:
        return
    if is_platform_admin(principal):
        return
    if owner_type == "organization":
        if owner_id not in org_admin_ids(db, principal.user.id):
            raise ApiError(403, "You are not an administrator of this organization", "NOT_ORG_ADMIN")
        if not await call(admin.is_organization_member(owner_id, principal.subject)):
            raise ApiError(403, "You are not a member of this organization", "NOT_ORG_MEMBER")
        return
    raise ApiError(404, "Not found", "NOT_FOUND")


def resolve_owner(owner, principal: Principal) -> tuple[str, str]:
    if owner.type == "organization":
        return "organization", owner.organization_id
    return "user", principal.user.id


def new_client_id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(8)}"


def now() -> datetime:
    return datetime.now(UTC)


# --- apps -------------------------------------------------------------------------------------------------------------

# Fields a reviewer looks at: a change of any of them changes the app's review_version.
REVIEWED_FIELDS = (
    "name",
    "description",
    "redirect_uris",
    "web_origins",
    "post_logout_redirect_uris",
    "device_flow",
    "scopes",
    "homepage_url",
    "privacy_policy_url",
    "logo_url",
    "support_contact",
)
# Where users are sent and what they are shown: a change of any of them makes a verified app unverified again until it
# is reviewed again.
MATERIAL_FIELDS = frozenset(
    {
        "name",
        "logo_url",
        "homepage_url",
        "privacy_policy_url",
        "redirect_uris",
        "web_origins",
        "post_logout_redirect_uris",
    }
)


def reviewed_values(app: OAuthApp) -> dict[str, Any]:
    return {name: copy.deepcopy(getattr(app, name)) for name in REVIEWED_FIELDS}


def note_changes(app: OAuthApp, before: dict[str, Any]) -> None:
    """After a change of ``app`` from ``before``: a new review_version if a reviewed field changed, and back to
    unverified (and out of an earlier approval) if a material one did."""
    changed = {name for name, value in before.items() if getattr(app, name) != value}
    if not changed:
        return
    app.review_version += 1
    if app.verified and changed & MATERIAL_FIELDS:
        app.verified = False
        if app.status in (APPROVED, PENDING):
            app.status = UNAPPROVED
        app.review_note = None


def development_redirects(app: OAuthApp) -> list[str]:
    """A confidential app's loopback HTTP redirect and post-logout URIs. They are fine while the app is developed, but
    an approved confidential app runs on a server and uses HTTPS only; public clients (native apps) keep them."""
    if app.client_type != "confidential":
        return []
    uris = [*(app.redirect_uris or []), *(app.post_logout_redirect_uris or [])]
    return [uri for uri in uris if urlsplit(uri).scheme == "http"]


def submission_gaps(app: OAuthApp) -> list[str]:
    """What the app's approval request lacks (empty when it is complete)."""
    required = {
        "terms": app.terms_accepted_at,
        "homepage": app.homepage_url,
        "privacy policy": app.privacy_policy_url,
        "support contact": app.support_contact,
        "security contact": app.security_contact,
    }
    return [name for name, value in required.items() if not value]


def app_client_spec(app: OAuthApp, *, enabled: bool = True) -> ClientSpec:
    return ClientSpec(
        client_id=app.client_id,
        name=app.name,
        kind="app",
        owner_type=app.owner_type,
        owner_id=app.owner_id,
        description=app.description,
        public=app.client_type == "public",
        redirect_uris=list(app.redirect_uris or []),
        web_origins=list(app.web_origins or []),
        post_logout_redirect_uris=list(app.post_logout_redirect_uris or []),
        device_flow=app.device_flow,
        consent_required=True,
        verified=app.verified,
        authenticator=AUTHENTICATOR_SECRET,
        logo_url=app.logo_url,
        privacy_policy_url=app.privacy_policy_url,
        homepage_url=app.homepage_url,
        enabled=enabled,
    )


def app_user_count(db: Session, app_id: str) -> int:
    return db.exec(select(func.count()).select_from(OAuthAppUser).where(OAuthAppUser.app_id == app_id)).one()


def app_user_counts(db: Session, app_ids: list[str]) -> dict[str, int]:
    if not app_ids:
        return {}
    rows = db.exec(
        select(OAuthAppUser.app_id, func.count()).where(OAuthAppUser.app_id.in_(app_ids)).group_by(OAuthAppUser.app_id)
    ).all()
    return {app_id: count for app_id, count in rows}


def service_account_client_spec(account: ServiceAccount, jwks: dict[str, Any] | None = None) -> ClientSpec:
    return ClientSpec(
        client_id=account.client_id,
        name=account.name,
        kind="service-account",
        owner_type=account.owner_type,
        owner_id=account.owner_id,
        public=False,
        service_account=True,
        authenticator=AUTHENTICATOR_JWT if account.auth_method == "private_key_jwt" else AUTHENTICATOR_SECRET,
        jwks=jwks,
        verified=False,
        enabled=account.status != SUSPENDED,
    )


__all__ = [
    "APPROVAL",
    "APPROVED",
    "FIRST_PARTY",
    "OPEN",
    "PENDING",
    "REJECTED",
    "SUSPENDED",
    "UNAPPROVED",
    "app_client_spec",
    "app_user_count",
    "app_user_counts",
    "call",
    "check_app_name",
    "check_app_uris",
    "check_jwks",
    "check_requested_scopes",
    "granted_app_scopes",
    "is_platform_admin",
    "manageable_organizations",
    "new_client_id",
    "require_developer",
    "require_owner_access",
    "resolve_owner",
    "service_account_client_spec",
    "sync_app_scopes",
    "sync_service_account_scopes",
    "tiered_scopes",
]
