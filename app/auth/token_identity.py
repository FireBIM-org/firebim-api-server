"""Access token verification for request rate limiting (app/core/rate_limit.py).

Checks an access token's signature, issuer, audience, algorithm and expiry with the same rules and the same JWKS
client as get_current_user (app/auth/oidc.py) and returns its ``sub``, so rate limits follow the identity rather than
the token string. Tokens sent with the Bearer or the DPoP scheme are both keyed on their subject; the DPoP proof
itself is checked by get_current_user, not here. Unlike get_current_user it never touches the database and never
forces a JWKS refetch for an unknown ``kid``: a flood of invented tokens costs a header parse, or at most one
signature check, each. If discovery or the JWKS cannot be fetched, verification is skipped for a short cooldown and
such requests are limited per client IP; authentication itself still happens in the routes. The cooldown only applies
while the shared JWK set cache is empty or expired: once any caller (usually get_current_user) has fetched the keys
again, verification resumes at once.
"""

from __future__ import annotations

import logging
import time

import jwt
from anyio import to_thread

from app.auth.oidc import ALGORITHMS, decode_access_token, get_jwks_client, peek_jwks_client

logger = logging.getLogger(__name__)

__all__ = ["ALGORITHMS", "verify_subject_sync", "verify_token_subject"]

JWKS_FAILURE_COOLDOWN_SECONDS = 30.0

_jwks_unavailable_until = 0.0


def _has_fresh_jwk_set(jwks_client) -> bool:
    """True when the client's JWK set cache holds an unexpired key set, so get_signing_keys() will not fetch."""
    cache = getattr(jwks_client, "jwk_set_cache", None)
    return cache is not None and cache.get() is not None


def verify_subject_sync(token: str, *, jwks_client=None) -> str | None:
    """The verified ``sub`` of ``token``, or None when it is malformed, unsigned by a known key, expired or foreign."""
    global _jwks_unavailable_until
    try:
        kid = jwt.get_unverified_header(token).get("kid")
    except jwt.PyJWTError:
        return None
    client = jwks_client or peek_jwks_client()
    # The cooldown only stops fetches. Keys that another caller has fetched since the failure are used right away.
    if time.monotonic() < _jwks_unavailable_until and (client is None or not _has_fresh_jwk_set(client)):
        return None
    try:
        # Discovery runs once; the key set is served from the client's JWK set cache, only an expired one is fetched.
        client = client or get_jwks_client()
        signing_keys = client.get_signing_keys()
    except Exception:
        # PyJWKClientError for network errors, failed discovery and empty key sets, but e.g. a non-JSON 200 raises
        # JSONDecodeError; any failure must start the cooldown, or every bearer request would refetch.
        _jwks_unavailable_until = time.monotonic() + JWKS_FAILURE_COOLDOWN_SECONDS
        logger.warning("JWKS unavailable; rate limiting bearer requests by client IP for a while", exc_info=True)
        return None
    signing_key = next((key for key in signing_keys if key.key_id == kid), None)
    if signing_key is None:
        return None
    try:
        payload = decode_access_token(token, signing_key.key)
    except jwt.PyJWTError:
        return None
    return str(payload["sub"])


async def verify_token_subject(token: str) -> str | None:
    """Async ``TokenVerifier`` for RateLimitMiddleware; a possible JWKS fetch runs in the threadpool."""
    try:
        jwt.get_unverified_header(token)
    except jwt.PyJWTError:
        return None  # not even a JWT: no thread hop
    return await to_thread.run_sync(verify_subject_sync, token)
