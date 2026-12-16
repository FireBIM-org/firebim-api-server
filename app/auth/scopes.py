"""OAuth scopes the API checks, and the dependencies that enforce them on routes.

Scopes limit what a client may do on the user's behalf; the authorization server decides which client may obtain
which scope (tiers ``open``, ``approval`` and ``first-party``, read from the client scope attribute ``firebim.tier``).
The API only checks that a request's principal holds the scope a route needs.

Each router gets a :class:`ScopePolicy`: its read scope for safe methods (GET, HEAD, OPTIONS), its write scope for
everything else, except the POST routes listed as read-only (searches, validations, previews and other computations
that store nothing). Routers that also serve public routes (``/ontologies``, ``/lexicon``) apply the policy per route
through :func:`scoped_user`, so their public routes stay public.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from fastapi import Depends, Request

from app.auth.jwt import get_current_active_user, get_current_principal
from app.auth.principal import Principal
from app.core.errors import ApiError
from app.models.models import User

MODELS_READ = "models:read"
MODELS_WRITE = "models:write"
RULES_READ = "rules:read"
RULES_WRITE = "rules:write"
CHECKS_RUN = "checks:run"
ONTOLOGIES_READ = "ontologies:read"
ONTOLOGIES_WRITE = "ontologies:write"
# Approval tier: only approved apps and the official client obtain it. A demonstration that guards GET /demo/approved.
DEMO_APPROVED = "demo:approved"

# Every API scope a route can require, apart from the admin scope (settings.OIDC_ADMIN_SCOPE).
API_SCOPES = (
    MODELS_READ,
    MODELS_WRITE,
    RULES_READ,
    RULES_WRITE,
    CHECKS_RUN,
    ONTOLOGIES_READ,
    ONTOLOGIES_WRITE,
    DEMO_APPROVED,
)

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def insufficient_scope(scope: str, scheme: str = "Bearer") -> ApiError:
    """403 with the challenge on the scheme (``Bearer`` or ``DPoP``) the token came with."""
    return ApiError(
        403,
        f"This token lacks the {scope} scope",
        "INSUFFICIENT_SCOPE",
        headers={"WWW-Authenticate": f'{scheme} error="insufficient_scope", scope="{scope}"'},
    )


def require_scope(principal: Principal, scope: str) -> None:
    if not principal.has_scope(scope):
        raise insufficient_scope(scope, principal.token_scheme)


def require_scopes(*scopes: str) -> Callable:
    """A dependency that returns the principal, or 403 INSUFFICIENT_SCOPE unless it holds every scope listed."""

    async def dependency(principal: Principal = Depends(get_current_principal)) -> Principal:
        for scope in scopes:
            require_scope(principal, scope)
        return principal

    return dependency


class ScopePolicy:
    """Read scope for safe methods, write scope otherwise; ``read_only`` lists ``(method, path)`` routes that only
    read although their method is unsafe (``path`` is the route template including the router prefix)."""

    def __init__(self, read: str, write: str, *, read_only: Iterable[tuple[str, str]] = ()) -> None:
        self.read = read
        self.write = write
        self.read_only = frozenset((method.upper(), path) for method, path in read_only)

    def scope_for(self, method: str, path: str) -> str:
        method = method.upper()
        if method in SAFE_METHODS or (method, path) in self.read_only:
            return self.read
        return self.write

    async def __call__(self, request: Request, principal: Principal = Depends(get_current_principal)) -> Principal:
        route = request.scope.get("route")
        path = getattr(route, "path", None) or request.scope.get("path", "")
        require_scope(principal, self.scope_for(request.method, path))
        return principal


def scoped_user(policy: ScopePolicy) -> Callable:
    """A drop-in for ``Depends(get_current_active_user)`` that also enforces ``policy`` on the route."""

    async def dependency(
        user: User = Depends(get_current_active_user), _principal: Principal = Depends(policy)
    ) -> User:
        return user

    return dependency


__all__ = [
    "API_SCOPES",
    "CHECKS_RUN",
    "DEMO_APPROVED",
    "MODELS_READ",
    "MODELS_WRITE",
    "ONTOLOGIES_READ",
    "ONTOLOGIES_WRITE",
    "RULES_READ",
    "RULES_WRITE",
    "ScopePolicy",
    "insufficient_scope",
    "require_scope",
    "require_scopes",
    "scoped_user",
]
