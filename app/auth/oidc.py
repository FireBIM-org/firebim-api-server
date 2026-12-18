"""The authorization server's discovery document, signing keys and the access-token rules.

Discovery and the JWKS are fetched from OIDC_INTERNAL_URL (for example the in-cluster URL of the realm) while the
issuer every token must carry stays OIDC_ISSUER_URL, the public one. Discovery answers with public endpoint URLs, so
their paths are re-based onto the internal origin. get_current_user (app/auth/jwt.py) and the rate limiter's verifier
(app/auth/token_identity.py) share the JWKS client and :func:`decode_access_token`.
"""

from __future__ import annotations

import logging
import threading
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
import jwt
from jwt import PyJWKClient

from app.core.config import settings

logger = logging.getLogger(__name__)

# Asymmetric algorithms only; the realm signs access tokens with RS256 by default.
ALGORITHMS = ["RS256", "ES256", "PS256"]
DISCOVERY_TIMEOUT_SECONDS = 3.0
JWKS_TIMEOUT_SECONDS = 3.0
# How long a fetched key set is used before it is fetched again (an unknown ``kid`` refetches at once).
JWKS_LIFESPAN_SECONDS = 300
# Tolerance for clocks that differ between the authorization server and the API, applied to exp, iat and nbf: without
# it a token issued a second "in the future" by the API's clock is refused.
CLOCK_SKEW_LEEWAY_SECONDS = 10
# Token types (Keycloak's ``typ`` claim) that are never access tokens, however they are signed.
NON_ACCESS_TOKEN_TYPES = frozenset({"ID", "Refresh", "Offline", "Logout"})

_lock = threading.Lock()
_discovery: dict[str, Any] | None = None
_jwks_client: PyJWKClient | None = None


def internal_base_url() -> str:
    """The realm URL that discovery is fetched from: OIDC_INTERNAL_URL, else the issuer."""
    return (settings.OIDC_INTERNAL_URL or settings.OIDC_ISSUER_URL).rstrip("/")


def rebase_onto_internal_origin(url: str) -> str:
    """``url`` with its scheme and host replaced by those of :func:`internal_base_url` (path and query kept)."""
    origin = urlsplit(internal_base_url())
    parts = urlsplit(url)
    return urlunsplit((origin.scheme, origin.netloc, parts.path, parts.query, ""))


def fetch_discovery() -> dict[str, Any]:
    """The OpenID Provider configuration, fetched once per process (a failed fetch is retried on the next call)."""
    global _discovery
    if _discovery is not None:
        return _discovery
    url = f"{internal_base_url()}/.well-known/openid-configuration"
    response = httpx.get(url, timeout=DISCOVERY_TIMEOUT_SECONDS, follow_redirects=False)
    response.raise_for_status()
    document = response.json()
    if not isinstance(document, dict) or not isinstance(document.get("jwks_uri"), str):
        raise ValueError(f"OIDC discovery at {url} has no jwks_uri")
    issuer = document.get("issuer")
    if issuer and issuer.rstrip("/") != settings.OIDC_ISSUER_URL.rstrip("/"):
        logger.warning(
            "OIDC discovery reports issuer %s but OIDC_ISSUER_URL is %s; tokens are checked against the latter",
            issuer,
            settings.OIDC_ISSUER_URL,
        )
    _discovery = document
    return document


def get_jwks_client() -> PyJWKClient:
    """The process-wide JWKS client for the authorization server's signing keys.

    Raises ``jwt.PyJWKClientConnectionError`` when discovery fails, so callers treat it like an unreachable JWKS."""
    global _jwks_client
    if _jwks_client is not None:
        return _jwks_client
    with _lock:
        if _jwks_client is None:
            try:
                jwks_uri = rebase_onto_internal_origin(fetch_discovery()["jwks_uri"])
            except Exception as exc:
                raise jwt.PyJWKClientConnectionError(f"OIDC discovery failed: {exc!r}") from exc
            _jwks_client = PyJWKClient(jwks_uri, lifespan=JWKS_LIFESPAN_SECONDS, timeout=JWKS_TIMEOUT_SECONDS)
    return _jwks_client


def peek_jwks_client() -> PyJWKClient | None:
    """The JWKS client if it has been created, without triggering discovery."""
    return _jwks_client


def decode_access_token(token: str, key: Any) -> dict[str, Any]:
    """Verify ``token``'s signature with ``key`` and the issuer, audience, expiry and algorithm rules.

    Raises ``jwt.PyJWTError`` when the token is not an acceptable access token for this API."""
    claims = jwt.decode(
        token,
        key,
        algorithms=ALGORITHMS,
        issuer=settings.OIDC_ISSUER_URL,
        audience=settings.OIDC_AUDIENCE,
        leeway=CLOCK_SKEW_LEEWAY_SECONDS,
        options={"require": ["exp", "iat", "iss", "aud", "sub"]},
    )
    if claims.get("typ") in NON_ACCESS_TOKEN_TYPES:
        raise jwt.InvalidTokenError(f"a {claims['typ']} token is not an access token")
    if not isinstance(claims.get("sub"), str) or not claims["sub"]:
        raise jwt.InvalidTokenError("token has no subject")
    return claims


def reset_oidc_caches() -> None:
    """Forget the discovery document and the JWKS client (tests, configuration changes)."""
    global _discovery, _jwks_client
    with _lock:
        _discovery = None
        _jwks_client = None


__all__ = [
    "ALGORITHMS",
    "decode_access_token",
    "fetch_discovery",
    "get_jwks_client",
    "internal_base_url",
    "peek_jwks_client",
    "rebase_onto_internal_origin",
    "reset_oidc_caches",
]
