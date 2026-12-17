"""DPoP proof verification for sender-constrained access tokens (RFC 9449).

A token whose claims carry ``cnf.jkt`` is bound to a key pair held by the client. It is accepted only as
``Authorization: DPoP <token>`` together with a ``DPoP`` header holding a proof JWT that the client signed with that key
for this very request: :func:`verify_dpop_proof` checks the proof's type, algorithm, embedded public key, ``htm``,
``htu``, ``iat``, ``ath`` and ``jti``, and that the key's RFC 7638 thumbprint is the token's ``cnf.jkt``.

A replayed proof is refused: every accepted proof is recorded in the database shared by all API replicas
(app/auth/dpop_replay.py) until its acceptance window (``iat`` at most PROOF_MAX_AGE_SECONDS old) ends.
"""

from __future__ import annotations

import base64
import hashlib
import json
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import jwt
from jwt import PyJWK

from app.auth.dpop_replay import record_proof

# Asymmetric JWS algorithms accepted for proofs (RFC 9449 section 4.2: no "none", no MAC).
PROOF_ALGORITHMS = ("ES256", "ES384", "ES512", "RS256", "PS256", "EdDSA")
# A proof is accepted for this long after its iat, and this far ahead of our clock (client clock skew).
PROOF_MAX_AGE_SECONDS = 60
PROOF_MAX_FUTURE_SECONDS = 10
MIN_RSA_KEY_BITS = 2048
# JWK members that only private keys (or symmetric keys) have.
_PRIVATE_JWK_MEMBERS = frozenset({"d", "p", "q", "dp", "dq", "qi", "oth", "k"})
# RFC 7638 section 3.2: the required members of each key type, in lexicographic order.
_THUMBPRINT_MEMBERS = {"EC": ("crv", "kty", "x", "y"), "RSA": ("e", "kty", "n"), "OKP": ("crv", "kty", "x")}
_DEFAULT_PORTS = {"http": 80, "https": 443}
# RFC 3986 section 2.3 (unreserved) and 2.2 (reserved): characters a path keeps as they are.
_UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
_RESERVED = frozenset(":/?#[]@!$&'()*+,;=")
_HEX = frozenset("0123456789abcdefABCDEF")


class DPoPProofError(Exception):
    """The DPoP proof is missing or invalid (``error="invalid_dpop_proof"``)."""


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def jwk_thumbprint(jwk: dict[str, Any]) -> str:
    """The base64url SHA-256 JWK thumbprint of a public key (RFC 7638)."""
    kty = jwk.get("kty")
    members = _THUMBPRINT_MEMBERS.get(kty) if isinstance(kty, str) else None
    if members is None:
        raise DPoPProofError(f"unsupported key type {kty!r}")
    try:
        canonical = {name: jwk[name] for name in members}
    except KeyError as exc:
        raise DPoPProofError(f"JWK lacks the {exc.args[0]!r} member") from None
    encoded = json.dumps(canonical, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode("utf-8")
    return b64url(hashlib.sha256(encoded).digest())


def access_token_hash(token: str) -> str:
    """The ``ath`` value for ``token``: base64url(SHA-256(ASCII token))."""
    return b64url(hashlib.sha256(token.encode("ascii")).digest())


def normalize_path(path: str) -> str:
    """``path`` in RFC 3986 section 6.2.2 normal form: percent-encodings in upper case, encoded unreserved characters
    decoded, reserved delimiters kept as they are (an encoded slash stays encoded), and every other character (a space,
    non-ASCII) percent-encoded as UTF-8."""
    out: list[str] = []
    index = 0
    while index < len(path):
        char = path[index]
        if char == "%" and index + 2 < len(path) and path[index + 1] in _HEX and path[index + 2] in _HEX:
            decoded = chr(int(path[index + 1 : index + 3], 16))
            out.append(decoded if decoded in _UNRESERVED else path[index : index + 3].upper())
            index += 3
            continue
        if char in _UNRESERVED or char in _RESERVED:
            out.append(char)
        else:
            out.extend(f"%{byte:02X}" for byte in char.encode("utf-8"))
        index += 1
    return "".join(out)


def normalize_htu(url: str) -> str:
    """``url`` without query and fragment, scheme and host lower-cased, default port dropped and the path in normal
    form (RFC 9449 section 4.3; RFC 3986 section 6.2.2-6.2.3)."""
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    try:
        port = parts.port
    except ValueError:
        port = None
    netloc = host if port is None or _DEFAULT_PORTS.get(scheme) == port else f"{host}:{port}"
    return urlunsplit((scheme, netloc, normalize_path(parts.path) or "/", "", ""))


def _public_key(header: dict[str, Any]) -> Any:
    jwk = header.get("jwk")
    if not isinstance(jwk, dict):
        raise DPoPProofError("the proof header has no jwk")
    if _PRIVATE_JWK_MEMBERS & jwk.keys():
        raise DPoPProofError("the proof's jwk must be a public key")
    if jwk.get("kty") not in _THUMBPRINT_MEMBERS:
        raise DPoPProofError("the proof's jwk must be an asymmetric key")
    try:
        key = PyJWK(jwk, algorithm=header["alg"]).key
    except Exception as exc:
        raise DPoPProofError(f"the proof's jwk is not usable: {exc}") from None
    if jwk["kty"] == "RSA" and getattr(key, "key_size", 0) < MIN_RSA_KEY_BITS:
        raise DPoPProofError("the proof's RSA key is too short")
    return key


def verify_dpop_proof(
    proof: str,
    *,
    method: str,
    url: str,
    access_token: str,
    expected_jkt: str,
    now: float | None = None,
    record: Callable[[str, str, float], bool] = record_proof,
) -> dict[str, Any]:
    """Check ``proof`` for a request ``method url`` that presents ``access_token`` bound to key ``expected_jkt``.

    ``record(jkt, jti, expires_at)`` remembers an accepted proof and returns False for one seen before. Returns the
    proof claims; raises DPoPProofError with a short reason otherwise."""
    now = time.time() if now is None else now
    try:
        header = jwt.get_unverified_header(proof)
    except jwt.PyJWTError:
        raise DPoPProofError("the DPoP header is not a JWT") from None
    if header.get("typ") != "dpop+jwt":
        raise DPoPProofError("the proof's typ must be dpop+jwt")
    alg = header.get("alg")
    if alg not in PROOF_ALGORITHMS:
        raise DPoPProofError("the proof must be signed with an asymmetric algorithm")
    key = _public_key(header)
    try:
        claims = jwt.decode(
            proof,
            key,
            algorithms=[alg],
            options={"verify_aud": False, "verify_exp": False, "verify_iat": False, "verify_nbf": False},
        )
    except jwt.PyJWTError as exc:
        raise DPoPProofError(f"the proof's signature does not verify: {exc}") from None

    for name in ("jti", "htm", "htu"):
        if not isinstance(claims.get(name), str) or not claims[name]:
            raise DPoPProofError(f"the proof has no {name}")
    iat = claims.get("iat")
    if not isinstance(iat, int | float) or isinstance(iat, bool):
        raise DPoPProofError("the proof has no iat")
    if claims["htm"] != method.upper():
        raise DPoPProofError("the proof's htm does not match the request method")
    if normalize_htu(claims["htu"]) != normalize_htu(url):
        raise DPoPProofError("the proof's htu does not match the request URL")
    if iat > now + PROOF_MAX_FUTURE_SECONDS or iat < now - PROOF_MAX_AGE_SECONDS:
        raise DPoPProofError("the proof's iat is outside the acceptance window")
    if claims.get("ath") != access_token_hash(access_token):
        raise DPoPProofError("the proof's ath does not match the access token")
    if jwk_thumbprint(header["jwk"]) != expected_jkt:
        raise DPoPProofError("the proof's key is not the key the token is bound to")
    # Last, so that an invalid proof does not use up its jti.
    if not record(expected_jkt, claims["jti"], float(iat) + PROOF_MAX_AGE_SECONDS):
        raise DPoPProofError("the proof has been used before")
    return claims


__all__ = [
    "PROOF_ALGORITHMS",
    "DPoPProofError",
    "access_token_hash",
    "jwk_thumbprint",
    "normalize_htu",
    "verify_dpop_proof",
]
