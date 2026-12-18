"""The authentication dependency: verify the access token, resolve the principal, return the local user.

``get_current_user`` accepts the authorization server's JWT access tokens (app/auth/oidc.py: signature from the JWKS,
issuer, audience, expiry, asymmetric algorithms) in one of two forms:

- ``Authorization: Bearer <token>`` for tokens that are not sender-constrained;
- ``Authorization: DPoP <token>`` plus a ``DPoP`` proof header for tokens bound to a key (``cnf.jkt``, RFC 9449,
  app/auth/dpop.py). A bound token sent as Bearer, and a DPoP-scheme token without ``cnf``, are refused.

A company sign-in that is too old is refused (app/auth/sign_in_age.py). It then resolves the principal
(app/auth/principal.py), stores it on ``request.state.principal`` and returns the principal's local user, so routes
that only need the user keep depending on ``get_current_active_user``. Routes that check scopes or roles use
``get_current_principal`` (directly or through app/auth/scopes.py and app/auth/admin.py).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from functools import partial
from typing import Any
from urllib.parse import quote

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer, OAuth2AuthorizationCodeBearer
from sqlmodel import Session
from starlette.concurrency import run_in_threadpool

from app.auth.activity import record_user_activity
from app.auth.dpop import PROOF_ALGORITHMS, DPoPProofError, verify_dpop_proof
from app.auth.oidc import decode_access_token, get_jwks_client
from app.auth.owner_status import require_enabled_owner
from app.auth.principal import Principal, PrincipalKind, resolve_principal
from app.auth.sign_in_age import sign_in_age_denial
from app.core.config import settings
from app.core.errors import ApiError
from app.models.database import get_db
from app.models.models import User

logger = logging.getLogger(__name__)

# The security schemes only document authentication in OpenAPI and drive the Authorize dialog of /docs; the
# Authorization header is parsed below (Bearer or DPoP).
security = HTTPBearer(
    auto_error=False,
    description="An access token from the FireBIM authorization server, such as a service account's. Tokens bound "
    "with DPoP, such as the FireBIM web app's, are sent as `Authorization: DPoP <token>` with a `DPoP` proof header "
    "instead; the Authorize dialog of /docs cannot make those proofs.",
)

DOCS_SIGN_IN_SCHEME = "FireBIMSignIn"


def docs_sign_in_scheme(client_id: str, issuer_url: str) -> OAuth2AuthorizationCodeBearer | None:
    """The sign-in button of /docs: Swagger UI signs in with the authorization code flow and PKCE as the public
    client ``client_id`` and sends the token as Bearer. None without a client id."""
    if not client_id:
        return None
    issuer = issuer_url.rstrip("/")
    # Keycloak's endpoints under the realm's issuer URL.
    return OAuth2AuthorizationCodeBearer(
        authorizationUrl=f"{issuer}/protocol/openid-connect/auth",
        tokenUrl=f"{issuer}/protocol/openid-connect/token",
        scheme_name=DOCS_SIGN_IN_SCHEME,
        description="Sign in with your FireBIM account. Requests then act as you, on your own data. When they start "
        "answering 401, log out here and authorize again. Managing apps and administration need the FireBIM web app.",
        auto_error=False,
    )


async def _no_docs_sign_in() -> None:
    return None


docs_sign_in = docs_sign_in_scheme(settings.API_DOCS_CLIENT_ID, settings.OIDC_ISSUER_URL) or _no_docs_sign_in

_DPOP_ALGS = " ".join(PROOF_ALGORITHMS)
# Retry-After of a 503 when the authorization server's signing keys cannot be fetched.
KEYS_UNAVAILABLE_RETRY_AFTER_SECONDS = 10


def _challenge(scheme: str, error: str | None = None, description: str | None = None) -> str:
    params = []
    if scheme == "DPoP":
        params.append(f'algs="{_DPOP_ALGS}"')
    if error:
        params.append(f'error="{error}"')
    if description:
        safe = "".join(char for char in description if char.isprintable() and char not in '"\\')
        params.append(f'error_description="{safe}"')
    return f"{scheme} {', '.join(params)}" if params else scheme


def unauthorized(
    detail: str = "Could not validate credentials",
    *,
    scheme: str | None = None,
    error: str | None = "invalid_token",
    description: str | None = None,
) -> ApiError:
    """401 with a ``WWW-Authenticate`` challenge for both schemes; the error goes on the scheme the client used."""
    if scheme is None:
        challenges = [_challenge("Bearer"), _challenge("DPoP")]
    elif scheme == "DPoP":
        challenges = [_challenge("DPoP", error, description), _challenge("Bearer")]
    else:
        challenges = [_challenge("Bearer", error, description), _challenge("DPoP")]
    return ApiError(401, detail, "UNAUTHORIZED", headers={"WWW-Authenticate": ", ".join(challenges)})


@dataclass(frozen=True)
class PresentedToken:
    scheme: str  # "Bearer" or "DPoP"
    token: str


def presented_token(request: Request) -> PresentedToken | None:
    """The access token from the Authorization header, with its scheme; None when there is none."""
    authorization = request.headers.get("authorization") or ""
    scheme, _, token = authorization.partition(" ")
    token = token.strip()
    if not token:
        return None
    if scheme.lower() == "bearer":
        return PresentedToken("Bearer", token)
    if scheme.lower() == "dpop":
        return PresentedToken("DPoP", token)
    return None


def request_url_for_dpop(request: Request) -> str:
    """The URL of this request as the client sent it (a DPoP proof's ``htu``), without query: the trusted public
    origin API_PUBLIC_URL (behind a proxy the API sees another scheme and host), else the request's own, plus the path
    exactly as it arrived (the ASGI ``raw_path``, still percent-encoded). A server that does not pass ``raw_path`` gets
    the decoded path encoded again, which cannot tell an encoded slash from a slash."""
    raw_path = request.scope.get("raw_path")
    if raw_path:
        path = raw_path.decode("latin-1").split("?", 1)[0]
    else:
        path = quote(request.scope.get("path", "/"), safe="/:@!$&'()*+,;=")
    origin = (
        settings.API_PUBLIC_URL.rstrip("/")
        if settings.API_PUBLIC_URL
        else f"{request.url.scheme}://{request.url.netloc}"
    )
    return origin + path


def _verify_token_sync(token: str) -> dict[str, Any]:
    signing_key = get_jwks_client().get_signing_key_from_jwt(token)
    return decode_access_token(token, signing_key.key)


async def verify_request_token(request: Request) -> tuple[dict[str, Any], str]:
    """The verified claims of the request's access token (and its DPoP proof) and the scheme it came with ("Bearer"
    or "DPoP"); 401 otherwise."""
    presented = presented_token(request)
    if presented is None:
        raise unauthorized("Not authenticated", error=None)
    try:
        # A JWKS fetch may block; keep it off the event loop.
        claims = await run_in_threadpool(_verify_token_sync, presented.token)
    except jwt.PyJWKClientConnectionError:
        # Not the token's fault: a client that hears "invalid_token" discards its tokens and signs in again.
        logger.warning("The authorization server's signing keys could not be fetched", exc_info=True)
        raise ApiError(
            503,
            "The authorization server cannot be reached to check the access token; try again shortly",
            "AUTH_SERVER_UNAVAILABLE",
            headers={"Retry-After": str(KEYS_UNAVAILABLE_RETRY_AFTER_SECONDS)},
        ) from None
    except jwt.PyJWTError:
        raise unauthorized(scheme=presented.scheme) from None

    confirmation = claims.get("cnf")
    jkt = confirmation.get("jkt") if isinstance(confirmation, dict) else None
    if confirmation is not None and not jkt:
        raise unauthorized(scheme=presented.scheme, description="unsupported token binding")
    if jkt and presented.scheme != "DPoP":
        raise unauthorized(
            scheme="DPoP", description="this token is DPoP-bound; send it with the DPoP scheme and a proof"
        )
    if presented.scheme == "DPoP":
        if not jkt:
            raise unauthorized(scheme="DPoP", description="this token is not DPoP-bound; use the Bearer scheme")
        proofs = request.headers.getlist("dpop")
        if len(proofs) != 1:
            raise unauthorized(
                scheme="DPoP", error="invalid_dpop_proof", description="exactly one DPoP header is required"
            )
        try:
            # Recording the proof writes to the database.
            await run_in_threadpool(
                partial(
                    verify_dpop_proof,
                    proofs[0],
                    method=request.method,
                    url=request_url_for_dpop(request),
                    access_token=presented.token,
                    expected_jkt=jkt,
                )
            )
        except DPoPProofError as exc:
            raise unauthorized(
                "Invalid DPoP proof", scheme="DPoP", error="invalid_dpop_proof", description=str(exc)
            ) from None
    return claims, presented.scheme


async def get_current_user(
    request: Request,
    _docs_token: str | None = Depends(docs_sign_in),
    _credentials: HTTPAuthorizationCredentials | None = Depends(security),
    db: Session = Depends(get_db),
) -> User:
    """Authenticate the request, store its Principal on ``request.state.principal`` and return its local user."""
    claims, scheme = await verify_request_token(request)
    denial = sign_in_age_denial(claims, scheme)
    if denial is not None:
        raise denial
    principal = resolve_principal(db, claims, token_scheme=scheme)
    if principal.kind is PrincipalKind.PERSONAL_SERVICE_ACCOUNT:
        await require_enabled_owner(principal.user)
    request.state.principal = principal
    user = principal.user
    # Return the connection to the pool now. A session holds its connection from the first query until it closes,
    # and most authenticated routes (lexicon, ontologies, rulebuilder) never use the database, so keeping it would
    # tie up a pooled connection for the whole request. Closing detaches `user` with its columns loaded; a route
    # that uses the same session gets a fresh connection when it next queries.
    db.close()
    # A deactivated user is refused by get_current_active_user; their token must not keep moving last_seen_at.
    if user.is_active:
        await record_user_activity(user.id)
    return user


async def get_current_active_user(current_user: User = Depends(get_current_user)):
    """Check if the current user is active."""
    if not current_user.is_active:
        raise ApiError(400, "Inactive user", "INACTIVE_USER")
    return current_user


async def get_current_principal(request: Request, _user: User = Depends(get_current_active_user)) -> Principal:
    """The authenticated principal (user or service account) of the request."""
    principal = getattr(request.state, "principal", None)
    if not isinstance(principal, Principal):
        # get_current_user always sets it; anything else is a wiring error, so fail closed.
        raise unauthorized()
    return principal


__all__ = [
    "get_current_active_user",
    "get_current_principal",
    "get_current_user",
    "get_jwks_client",
    "presented_token",
    "request_url_for_dpop",
    "unauthorized",
    "verify_request_token",
]
