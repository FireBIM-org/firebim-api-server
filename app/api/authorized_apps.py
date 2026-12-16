"""The apps the user has approved on the consent screen, and withdrawing that approval.

Consent lives in the authorization server. Withdrawing it also revokes the app's offline tokens and ends its sessions
for this user, so the app has to ask again. Only the official web app may call these routes.
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Response, status

from app.auth import app_registry as registry
from app.auth.authz_server_admin import (
    ATTR_VERIFIED,
    AuthServerAdmin,
    AuthServerError,
    AuthServerForbidden,
    AuthServerNotFound,
    api_error,
    get_auth_server_admin,
)
from app.auth.jwt import get_current_principal
from app.auth.principal import Principal
from app.core.config import settings
from app.core.errors import ApiError
from app.schemas.authorized_apps import AuthorizedApp, GrantedScope

router = APIRouter(prefix="/users/me/authorized-apps", tags=["authentication"])

# Standard scopes a person can understand; their consent texts are message keys of the login theme.
STANDARD_SCOPE_DESCRIPTIONS = {
    "profile": "Your name and profile",
    "email": "Your email address",
    "phone": "Your phone number",
    "address": "Your address",
    "organization": "Your organization",
    "offline_access": "Access while you are not using the app",
}


async def get_first_party_user(principal: Principal = Depends(get_current_principal)) -> Principal:
    registry.require_developer(principal)
    return principal


def _granted_scopes(names: list[str], scopes: dict[str, str]) -> list[GrantedScope]:
    granted = []
    for name in names:
        description = STANDARD_SCOPE_DESCRIPTIONS.get(name) or scopes.get(name)
        if description:
            granted.append(GrantedScope(name=name, description=description))
    return granted


@router.get("", response_model=list[AuthorizedApp])
async def list_authorized_apps(
    principal: Principal = Depends(get_first_party_user), admin: AuthServerAdmin = Depends(get_auth_server_admin)
) -> list[AuthorizedApp]:
    """Apps the user has approved, newest first."""
    consents = await registry.call(admin.user_consents(principal.subject))
    tiered = {scope.name: scope.consent_text for scope in await registry.call(admin.list_client_scopes()) if scope.tier}
    apps = []
    for consent in consents:
        client_id = consent["clientId"]
        if client_id in settings.official_client_ids:
            continue
        client = await registry.call(admin.find_client(client_id))
        if client is None:
            continue
        updated = consent.get("lastUpdatedDate") or consent.get("createdDate") or 0
        apps.append(
            AuthorizedApp(
                client_id=client_id,
                name=client.get("name") or client_id,
                unverified=(client.get("attributes") or {}).get(ATTR_VERIFIED) != "true",
                scopes=_granted_scopes(consent.get("grantedClientScopes") or [], tiered),
                granted_at=datetime.fromtimestamp(updated / 1000, UTC),
            )
        )
    return sorted(apps, key=lambda app: app.granted_at, reverse=True)


@router.delete("/{client_id}", status_code=status.HTTP_204_NO_CONTENT)
async def withdraw_authorization(
    client_id: str,
    principal: Principal = Depends(get_first_party_user),
    admin: AuthServerAdmin = Depends(get_auth_server_admin),
) -> Response:
    """Withdraw the user's approval of the app and revoke its offline tokens; 404 if the user never approved it, 403
    USE_ACCOUNT_CONSOLE for an administrator, whose account the API may not change."""
    try:
        await admin.revoke_consent(principal.subject, client_id)
    except AuthServerNotFound:
        raise ApiError(404, "You have not approved this app", "NOT_FOUND") from None
    except AuthServerForbidden:
        # The API may not change administrators' accounts (keycloak/README.md); they withdraw it themselves there.
        raise ApiError(
            403,
            f"Withdraw it in your account console: {settings.OIDC_ISSUER_URL.rstrip('/')}/account/applications",
            "USE_ACCOUNT_CONSOLE",
        ) from None
    except AuthServerError as exc:
        raise api_error(exc) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
