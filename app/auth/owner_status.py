"""Whether the owner of a personal service account is still enabled in Keycloak.

A personal service account acts as its owner, but authenticates on its own (client credentials), so disabling the
owner in Keycloak alone would not stop it. Each request of a personal service account therefore needs its owner's
Keycloak account to be enabled, looked up through the Admin REST API and remembered for OWNER_STATUS_CACHE_SECONDS
(well within the 5-minute life of an access token). When Keycloak cannot be reached and nothing is remembered, the
request gets 503 AUTH_SERVER_UNAVAILABLE rather than being let through. Deactivating the owner in the API
(``PATCH /admin/users/{id}``) stops the account at once, and disables the Keycloak account too.
"""

from __future__ import annotations

import time

from app.auth.authz_server_admin import AuthServerError, AuthServerNotFound, get_auth_server_admin
from app.core.errors import ApiError
from app.models.models import User

OWNER_STATUS_CACHE_SECONDS = 60
OWNER_STATUS_RETRY_AFTER_SECONDS = 10

# Keycloak user id -> (enabled, when it was looked up).
_known: dict[str, tuple[bool, float]] = {}


def forget_owner_status(subject: str | None = None) -> None:
    """Forget the remembered status of ``subject``, or of everyone."""
    if subject is None:
        _known.clear()
    else:
        _known.pop(subject, None)


async def _enabled_in_keycloak(subject: str) -> bool:
    now = time.monotonic()
    known = _known.get(subject)
    if known is not None and now - known[1] < OWNER_STATUS_CACHE_SECONDS:
        return known[0]
    try:
        account = await get_auth_server_admin().get_user(subject)
        enabled = bool(account.get("enabled"))
    except AuthServerNotFound:
        enabled = False
    except AuthServerError:
        raise ApiError(
            503,
            "The authorization server cannot be reached to check this service account's owner; try again shortly",
            "AUTH_SERVER_UNAVAILABLE",
            headers={"Retry-After": str(OWNER_STATUS_RETRY_AFTER_SECONDS)},
        ) from None
    _known[subject] = (enabled, now)
    return enabled


async def require_enabled_owner(owner: User) -> None:
    """403 OWNER_INACTIVE unless ``owner`` is enabled in Keycloak (503 when that cannot be found out)."""
    if not owner.subject or not await _enabled_in_keycloak(owner.subject):
        raise ApiError(403, "The owner of this service account is not active", "OWNER_INACTIVE")


__all__ = ["OWNER_STATUS_CACHE_SECONDS", "forget_owner_status", "require_enabled_owner"]
