"""Access token verification used by the rate limiter (app/auth/token_identity.py)."""

import json
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt import PyJWK, PyJWKClient
from jwt.algorithms import RSAAlgorithm

from app.auth import oidc, token_identity
from app.core.config import settings

PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _jwk(private_key, kid: str) -> PyJWK:
    data = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    data.update({"kid": kid, "use": "sig", "alg": "RS256"})
    return PyJWK(data)


class FakeJwksClient:
    def __init__(self, keys=None, error: Exception | None = None) -> None:
        self.keys = keys if keys is not None else [_jwk(PRIVATE_KEY, "k1")]
        self.error = error
        self.calls = 0

    def get_signing_keys(self, refresh: bool = False):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.keys


def _token(*, key=PRIVATE_KEY, kid="k1", algorithm="RS256", **claims) -> str:
    payload = {
        "sub": "user-1",
        "iss": settings.OIDC_ISSUER_URL,
        "aud": settings.OIDC_AUDIENCE,
        "iat": int(time.time()),
        "exp": int(time.time()) + 300,
        **claims,
    }
    payload = {name: value for name, value in payload.items() if value is not None}
    return jwt.encode(payload, key, algorithm=algorithm, headers={"kid": kid})


@pytest.fixture(autouse=True)
def _reset_cooldown(monkeypatch):
    monkeypatch.setattr(token_identity, "_jwks_unavailable_until", 0.0)
    monkeypatch.setattr(oidc, "_jwks_client", None)
    monkeypatch.setattr(oidc, "_discovery", None)


def test_valid_token_returns_its_subject():
    assert token_identity.verify_subject_sync(_token(), jwks_client=FakeJwksClient()) == "user-1"


# Tokens are made when the test runs, not when the cases are collected: collected ones would be stale by then.
@pytest.mark.parametrize(
    "make_token",
    [
        lambda: "not-a-jwt",
        lambda: _token(key=OTHER_KEY),  # signed by a key the issuer does not publish
        lambda: _token(kid="unknown"),
        lambda: _token(exp=int(time.time()) - 60),  # beyond the clock-skew leeway
        lambda: _token(iss="https://evil.example.org/"),
        lambda: _token(sub=None),
        lambda: _token(aud="another-api"),
        lambda: _token(aud=None),
        lambda: _token(iat=None),
        lambda: _token(typ="ID"),
        lambda: _token(key="a-shared-secret-long-enough-for-hmac-sha256", algorithm="HS256"),
    ],
    ids=[
        "garbage",
        "wrong-key",
        "unknown-kid",
        "expired",
        "foreign-issuer",
        "no-sub",
        "wrong-audience",
        "no-audience",
        "no-iat",
        "id-token",
        "symmetric-alg",
    ],
)
def test_invalid_tokens_have_no_subject(make_token):
    assert token_identity.verify_subject_sync(make_token(), jwks_client=FakeJwksClient()) is None


def test_unknown_kid_does_not_force_a_jwks_refetch():
    client = FakeJwksClient()
    token_identity.verify_subject_sync(_token(kid="unknown"), jwks_client=client)
    assert client.calls == 1  # the cached set only; get_signing_keys(refresh=True) is never used


def test_jwks_failure_skips_verification_for_a_cooldown():
    broken = FakeJwksClient(error=jwt.PyJWKClientConnectionError("down"))
    assert token_identity.verify_subject_sync(_token(), jwks_client=broken) is None
    assert token_identity.verify_subject_sync(_token(), jwks_client=broken) is None
    assert broken.calls == 1


def _cached_client(monkeypatch, *, error: Exception) -> tuple[PyJWKClient, list[int]]:
    """A real PyJWKClient (with its JWK set cache) whose fetches raise ``error``."""
    client = PyJWKClient("http://auth.invalid/realms/firebim/protocol/openid-connect/certs")
    fetches: list[int] = []

    def fetch_data():
        fetches.append(1)
        raise error

    monkeypatch.setattr(client, "fetch_data", fetch_data)
    return client, fetches


def test_cooldown_ends_once_another_caller_refreshed_the_keys(monkeypatch):
    client, fetches = _cached_client(monkeypatch, error=jwt.PyJWKClientConnectionError("down"))
    assert token_identity.verify_subject_sync(_token(), jwks_client=client) is None
    assert token_identity._jwks_unavailable_until > time.monotonic()  # cooldown started

    # get_current_user shares the client and refetches successfully on the next request.
    key = json.loads(RSAAlgorithm.to_jwk(PRIVATE_KEY.public_key()))
    client.jwk_set_cache.put({"keys": [{**key, "kid": "k1", "use": "sig", "alg": "RS256"}]})

    assert token_identity.verify_subject_sync(_token(), jwks_client=client) == "user-1"
    assert fetches == [1]  # the fresh cache served it; the cooldown did not block it, and nothing was refetched


def test_cooldown_still_blocks_fetches_while_the_cache_is_stale(monkeypatch):
    client, fetches = _cached_client(monkeypatch, error=jwt.PyJWKClientConnectionError("down"))
    assert token_identity.verify_subject_sync(_token(), jwks_client=client) is None
    assert token_identity.verify_subject_sync(_token(), jwks_client=client) is None
    assert fetches == [1]


def test_non_json_jwks_response_also_starts_the_cooldown(monkeypatch):
    client, fetches = _cached_client(monkeypatch, error=json.JSONDecodeError("Expecting value", "<html>", 0))
    assert token_identity.verify_subject_sync(_token(), jwks_client=client) is None
    assert token_identity.verify_subject_sync(_token(), jwks_client=client) is None
    assert fetches == [1]  # no refetch on every bearer request


@pytest.mark.anyio
async def test_async_verifier_rejects_garbage_without_a_thread(monkeypatch):
    def fail(*_args, **_kwargs):
        raise AssertionError("no thread hop expected")

    monkeypatch.setattr(token_identity.to_thread, "run_sync", fail)
    assert await token_identity.verify_token_subject("not-a-jwt") is None


@pytest.mark.anyio
async def test_async_verifier_returns_the_subject(monkeypatch):
    monkeypatch.setattr(token_identity, "get_jwks_client", lambda: FakeJwksClient())
    assert await token_identity.verify_token_subject(_token()) == "user-1"


def test_audience_may_be_one_of_several():
    token = _token(aud=["account", settings.OIDC_AUDIENCE])
    assert token_identity.verify_subject_sync(token, jwks_client=FakeJwksClient()) == "user-1"


def test_failed_discovery_starts_the_cooldown(monkeypatch):
    calls = []

    def failing_discovery():
        calls.append(1)
        raise jwt.PyJWKClientConnectionError("discovery down")

    monkeypatch.setattr(token_identity, "get_jwks_client", failing_discovery)
    assert token_identity.verify_subject_sync(_token()) is None
    assert token_identity.verify_subject_sync(_token()) is None
    assert calls == [1]  # the second request is limited by IP without trying discovery again
