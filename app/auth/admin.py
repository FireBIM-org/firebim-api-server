"""Who may use the admin endpoints, and the ``require_admin`` dependency for /admin.

An admin request needs all of (docs/auth-design.md, "First-party-only functions"):

1. a user principal (service accounts are never admins) in ADMIN_GROUP (the token's ``groups`` claim, resolved into
   the principal); otherwise 403 ``FORBIDDEN``;
2. the first-party-only scope OIDC_ADMIN_SCOPE, which the authorization server grants only to the official web
   client; otherwise 403 ``ADMIN_SCOPE_REQUIRED``, so the web app can sign in again asking for it;
3. when ADMIN_REQUIRED_ACR is set, one of those ``acr`` values (step-up authentication); otherwise 403
   ``STEP_UP_REQUIRED``, so the web app can run the step-up login.

``is_admin`` (shown by /users/me and cached per user for AdminUser.is_admin) only means "in the admin group"; the
web app uses it to decide what to show. ``admin_session`` means this very token passes all three checks.
"""

from __future__ import annotations

import threading
from collections import OrderedDict

from fastapi import Depends

from app.auth.jwt import get_current_active_user, get_current_principal
from app.auth.principal import Principal
from app.core.config import settings
from app.core.errors import ApiError
from app.models.models import User

FORBIDDEN = "FORBIDDEN"
ADMIN_SCOPE_REQUIRED = "ADMIN_SCOPE_REQUIRED"
STEP_UP_REQUIRED = "STEP_UP_REQUIRED"

# Last admin status determined for each user in this process, for AdminUser.is_admin (None = not seen yet).
_known_admin: OrderedDict[str, bool] = OrderedDict()
_known_admin_lock = threading.Lock()
_KNOWN_ADMIN_MAX = 10_000


def has_admin_role(principal: Principal) -> bool:
    """A user principal in ADMIN_GROUP."""
    return principal.is_user and bool(settings.ADMIN_GROUP) and settings.ADMIN_GROUP in principal.groups


def admin_denial(principal: Principal) -> ApiError | None:
    """Why ``principal`` may not use the admin endpoints with this token, or None if it may."""
    if not has_admin_role(principal):
        return ApiError(403, "Admin privileges required", FORBIDDEN)
    scope = settings.OIDC_ADMIN_SCOPE
    if not scope or not principal.has_scope(scope):
        return ApiError(
            403,
            f"Admin endpoints need a token with the {scope} scope from the official web app",
            ADMIN_SCOPE_REQUIRED,
            headers={"WWW-Authenticate": f'{principal.token_scheme} error="insufficient_scope", scope="{scope}"'},
        )
    required_acr = settings.admin_required_acr
    if required_acr and principal.acr not in required_acr:
        acr_values = " ".join(required_acr)
        return ApiError(
            403,
            f"Admin endpoints need a sign-in with stronger authentication (acr {acr_values})",
            STEP_UP_REQUIRED,
            headers={
                "WWW-Authenticate": (
                    f'{principal.token_scheme} error="insufficient_user_authentication", acr_values="{acr_values}"'
                )
            },
        )
    return None


def remember_admin_status(user_id: str, is_admin: bool) -> None:
    with _known_admin_lock:
        _known_admin[user_id] = is_admin
        _known_admin.move_to_end(user_id)
        while len(_known_admin) > _KNOWN_ADMIN_MAX:
            _known_admin.popitem(last=False)


def known_admin_status(user_id: str) -> bool | None:
    """The admin status last determined for ``user_id`` by this process, or None if it has not been seen."""
    with _known_admin_lock:
        return _known_admin.get(user_id)


def resolve_is_admin(principal: Principal) -> bool:
    """Whether ``principal`` has the admin role; remembered for user principals."""
    is_admin = has_admin_role(principal)
    if principal.is_user:
        remember_admin_status(principal.user.id, is_admin)
    return is_admin


async def get_is_admin(principal: Principal = Depends(get_current_principal)) -> bool:
    return resolve_is_admin(principal)


async def require_admin(
    user: User = Depends(get_current_active_user),
    principal: Principal = Depends(get_current_principal),
) -> User:
    """The current user, or 403 unless the request passes every admin check."""
    resolve_is_admin(principal)
    denial = admin_denial(principal)
    if denial is not None:
        raise denial
    return user


def reset_admin_caches() -> None:
    """Forget remembered admin statuses (tests)."""
    with _known_admin_lock:
        _known_admin.clear()


__all__ = [
    "ADMIN_SCOPE_REQUIRED",
    "FORBIDDEN",
    "STEP_UP_REQUIRED",
    "admin_denial",
    "get_is_admin",
    "has_admin_role",
    "known_admin_status",
    "remember_admin_status",
    "require_admin",
    "reset_admin_caches",
    "resolve_is_admin",
]
