"""Signed test access tokens, DPoP proofs, a fake JWKS and principal overrides for the auth tests."""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi import Request
from jwt import PyJWK
from jwt.algorithms import ECAlgorithm, RSAAlgorithm

from app.auth import jwt as auth_jwt
from app.auth import oidc
from app.auth.dpop import access_token_hash, jwk_thumbprint
from app.auth.jwt import get_current_active_user, get_current_principal
from app.auth.principal import Principal, PrincipalKind
from app.core.config import settings

SIGNING_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = "test-key"
API_URL = "http://testserver"


def public_jwk(private_key, kid: str = KID) -> dict[str, Any]:
    data = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    data.update({"kid": kid, "use": "sig", "alg": "RS256"})
    return data


class FakeJwksClient:
    """Serves SIGNING_KEY under KID, like PyJWKClient's two lookups."""

    def __init__(self, keys: list[dict[str, Any]] | None = None) -> None:
        self.keys = [PyJWK(key) for key in (keys or [public_jwk(SIGNING_KEY)])]

    def get_signing_keys(self, refresh: bool = False):
        return self.keys

    def get_signing_key_from_jwt(self, token: str):
        kid = jwt.get_unverified_header(token).get("kid")
        for key in self.keys:
            if key.key_id == kid:
                return key
        raise jwt.PyJWKClientError(f"no key {kid}")


def issue_token(*, key=SIGNING_KEY, kid: str = KID, algorithm: str = "RS256", headers=None, **claims) -> str:
    now = int(time.time())
    payload: dict[str, Any] = {
        "iss": settings.OIDC_ISSUER_URL,
        "aud": [settings.OIDC_AUDIENCE, "account"],
        "sub": "test-sub",
        "azp": "firebim-web",
        "iat": now,
        "exp": now + 300,
        "jti": str(uuid.uuid4()),
        "scope": "openid profile email models:read models:write",
        "preferred_username": "testuser",
        "email": "test@example.org",
        "acr": "1",
    }
    for name, value in claims.items():
        if value is None:
            payload.pop(name, None)
        else:
            payload[name] = value
    return jwt.encode(payload, key, algorithm=algorithm, headers={"kid": kid, **(headers or {})})


class DPoPKey:
    """A client's DPoP key pair (EC P-256)."""

    def __init__(self) -> None:
        self.private_key = ec.generate_private_key(ec.SECP256R1())
        self.jwk = json.loads(ECAlgorithm.to_jwk(self.private_key.public_key()))

    @property
    def jkt(self) -> str:
        return jwk_thumbprint(self.jwk)

    def proof(self, method: str, url: str, access_token: str | None, *, header=None, **claims) -> str:
        payload: dict[str, Any] = {"jti": str(uuid.uuid4()), "htm": method, "htu": url, "iat": int(time.time())}
        if access_token is not None:
            payload["ath"] = access_token_hash(access_token)
        for name, value in claims.items():
            if value is None:
                payload.pop(name, None)
            else:
                payload[name] = value
        headers = {"typ": "dpop+jwt", "jwk": self.jwk, **(header or {})}
        return jwt.encode(payload, self.private_key, algorithm="ES256", headers=headers)


def use_real_auth(app, monkeypatch, jwks_client=None) -> None:
    """Authenticate through the real get_current_user with tokens signed by SIGNING_KEY."""
    client = jwks_client or FakeJwksClient()
    monkeypatch.setattr(auth_jwt, "get_jwks_client", lambda: client)
    monkeypatch.setattr(oidc, "_jwks_client", client)
    monkeypatch.setattr(settings, "API_PUBLIC_URL", API_URL)
    app.dependency_overrides.pop(get_current_active_user, None)
    app.dependency_overrides.pop(get_current_principal, None)


def make_principal(user, *, kind: PrincipalKind = PrincipalKind.USER, **fields) -> Principal:
    values: dict[str, Any] = {
        "subject": getattr(user, "subject", None) or "test-sub",
        "client_id": "firebim-web",
        "scopes": frozenset(),
    }
    values.update(fields)
    if isinstance(values["scopes"], list | set | tuple):
        values["scopes"] = frozenset(values["scopes"])
    if isinstance(values.get("groups"), list | set | tuple):
        values["groups"] = frozenset(values["groups"])
    return Principal(kind=kind, user=user, **values)


def as_principal(app, principal: Principal) -> None:
    """Make every request of ``app`` authenticate as ``principal`` (its user for get_current_active_user)."""

    def override(request: Request):
        request.state.principal = principal
        return principal.user

    app.dependency_overrides[get_current_active_user] = override


def admin_principal(user, **fields) -> Principal:
    values = {
        "scopes": {settings.OIDC_ADMIN_SCOPE, "models:read"},
        "groups": {settings.ADMIN_GROUP},
        "acr": "mfa",
    }
    values.update(fields)
    return make_principal(user, **values)
