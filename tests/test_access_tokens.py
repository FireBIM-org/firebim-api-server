"""Access token validation and DPoP (RFC 9449) through the real get_current_user, on GET /users/me."""

import json
import time

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from jwt.algorithms import ECAlgorithm
from sqlalchemy import func
from sqlmodel import select

from app.auth import dpop, dpop_replay, oidc
from app.auth import jwt as auth_jwt
from app.core.config import settings
from app.main import app
from app.models.models import DPoPProof
from tests.auth_helpers import API_URL, OTHER_KEY, DPoPKey, FakeJwksClient, issue_token, public_jwk, use_real_auth

ME = f"{API_URL}/users/me"


@pytest.fixture
def real_auth(client, monkeypatch):
    use_real_auth(app, monkeypatch)
    return client


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# --- plain bearer tokens ---------------------------------------------------------------------------------------------


def test_valid_token_resolves_the_user(real_auth, test_user):
    response = real_auth.get("/users/me", headers=_bearer(issue_token()))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] == test_user.id
    assert body["scopes"] == ["email", "models:read", "models:write", "openid", "profile"]
    assert body["is_admin"] is False
    assert body["admin_session"] is False


def test_new_subject_is_provisioned(real_auth, session):
    token = issue_token(sub="brand-new", preferred_username="newbie", email="new@example.org")
    body = real_auth.get("/users/me", headers=_bearer(token)).json()
    assert body["username"] == "newbie"
    assert body["email"] == "new@example.org"


@pytest.mark.parametrize(
    "claims",
    [
        {"iss": "https://elsewhere.example/realms/firebim"},
        {"aud": "account"},
        {"aud": None},
        {"exp": int(time.time()) - 60},
        {"iat": None},
        {"typ": "ID"},
        {"key": OTHER_KEY},
        {"kid": "unknown-kid"},
    ],
    ids=["issuer", "audience", "no-audience", "expired", "no-iat", "id-token", "wrong-key", "unknown-kid"],
)
def test_invalid_tokens_are_refused(real_auth, claims):
    response = real_auth.get("/users/me", headers=_bearer(issue_token(**claims)))
    assert response.status_code == 401
    assert response.json()["code"] == "UNAUTHORIZED"
    assert response.headers["www-authenticate"].startswith('Bearer error="invalid_token"')
    assert "DPoP algs=" in response.headers["www-authenticate"]


@pytest.mark.parametrize(
    ("claim", "offset", "status"),
    [("iat", 5, 200), ("nbf", 5, 200), ("exp", -5, 200), ("iat", 60, 401), ("exp", -60, 401)],
    ids=["iat-ahead", "nbf-ahead", "just-expired", "iat-far-ahead", "long-expired"],
)
def test_clock_skew_leeway(real_auth, claim, offset, status):
    # A few seconds' difference between the authorization server's clock and the API's is tolerated, no more. The
    # time is taken here, not when the cases are collected, which can be many seconds earlier.
    token = issue_token(**{claim: int(time.time()) + offset})
    assert real_auth.get("/users/me", headers=_bearer(token)).status_code == status


def test_unreachable_signing_keys_are_503_not_an_invalid_token(real_auth, monkeypatch):
    class UnreachableJwks:
        def get_signing_key_from_jwt(self, token):
            raise jwt.PyJWKClientConnectionError("down")

    monkeypatch.setattr(auth_jwt, "get_jwks_client", lambda: UnreachableJwks())
    response = real_auth.get("/users/me", headers=_bearer(issue_token()))
    assert response.status_code == 503
    assert response.json()["code"] == "AUTH_SERVER_UNAVAILABLE"
    assert response.headers["retry-after"] == "10"
    assert "invalid_token" not in response.headers.get("www-authenticate", "")


@pytest.mark.parametrize("algorithm", ["HS256", "none"])
def test_symmetric_and_unsigned_tokens_are_refused(real_auth, algorithm):
    key = "a-shared-secret-long-enough-for-hmac-sha256" if algorithm == "HS256" else None
    token = issue_token(key=key, algorithm=algorithm)
    assert real_auth.get("/users/me", headers=_bearer(token)).status_code == 401


def test_es256_and_ps256_tokens_are_accepted(client, monkeypatch):
    ec_key = ec.generate_private_key(ec.SECP256R1())
    ec_jwk = {**json.loads(ECAlgorithm.to_jwk(ec_key.public_key())), "kid": "ec", "use": "sig", "alg": "ES256"}
    ps_jwk = {**public_jwk(OTHER_KEY, "ps"), "alg": "PS256"}
    use_real_auth(app, monkeypatch, FakeJwksClient([ec_jwk, ps_jwk]))
    for key, kid, alg in ((ec_key, "ec", "ES256"), (OTHER_KEY, "ps", "PS256")):
        token = issue_token(key=key, kid=kid, algorithm=alg)
        assert client.get("/users/me", headers=_bearer(token)).status_code == 200, alg


def test_missing_and_foreign_schemes_are_unauthenticated(real_auth):
    for headers in ({}, {"Authorization": "Basic dXNlcjpwYXNz"}, {"Authorization": "Bearer "}):
        response = real_auth.get("/users/me", headers=headers)
        assert response.status_code == 401
        assert response.headers["www-authenticate"] == f'Bearer, DPoP algs="{" ".join(dpop.PROOF_ALGORITHMS)}"'


# --- DPoP ------------------------------------------------------------------------------------------------------------


def _dpop_request(client, key: DPoPKey, token: str, *, url: str = ME, method: str = "GET", **proof_claims):
    proof = key.proof(method, url, token, **proof_claims)
    return client.request(method, "/users/me", headers={"Authorization": f"DPoP {token}", "DPoP": proof})


def test_dpop_bound_token_with_a_valid_proof(real_auth):
    key = DPoPKey()
    token = issue_token(cnf={"jkt": key.jkt})
    response = _dpop_request(real_auth, key, token)
    assert response.status_code == 200, response.text


def test_a_missing_scope_is_challenged_on_the_dpop_scheme(real_auth):
    key = DPoPKey()
    token = issue_token(cnf={"jkt": key.jkt}, scope="openid")
    url = f"{API_URL}/ifc-models"
    response = real_auth.get(
        "/ifc-models", headers={"Authorization": f"DPoP {token}", "DPoP": key.proof("GET", url, token)}
    )
    assert response.status_code == 403
    assert response.headers["www-authenticate"] == 'DPoP error="insufficient_scope", scope="models:read"'


def test_dpop_htu_is_compared_normalised_and_without_query(real_auth):
    key = DPoPKey()
    token = issue_token(cnf={"jkt": key.jkt})
    proof = key.proof("GET", "HTTP://TestServer:80/users/me?ignored=1#frag", token)
    response = real_auth.get("/users/me?x=1", headers={"Authorization": f"DPoP {token}", "DPoP": proof})
    assert response.status_code == 200, response.text


def test_dpop_htu_uses_the_public_api_url(real_auth, monkeypatch):
    monkeypatch.setattr(settings, "API_PUBLIC_URL", "https://api.example")
    key = DPoPKey()
    token = issue_token(cnf={"jkt": key.jkt})
    assert _dpop_request(real_auth, key, token, url="https://api.example/users/me").status_code == 200
    assert _dpop_request(real_auth, key, token, url=ME).status_code == 401


def _assert_invalid_proof(response):
    assert response.status_code == 401
    challenge = response.headers["www-authenticate"]
    assert challenge.startswith("DPoP ")
    assert 'error="invalid_dpop_proof"' in challenge


@pytest.mark.parametrize(
    "proof_claims",
    [
        {"url": "http://testserver/other"},
        {"url": "https://testserver/users/me"},
        {"method": "POST"},
        {"ath": "not-the-hash"},
        {"ath": None},
        {"iat_offset": -600},
        {"iat_offset": 600},
        {"jti": None},
        {"htm": None},
    ],
    ids=["wrong-htu-path", "wrong-htu-scheme", "wrong-htm", "wrong-ath", "no-ath", "old", "future", "no-jti", "no-htm"],
)
def test_invalid_dpop_proofs_are_refused(real_auth, proof_claims):
    key = DPoPKey()
    token = issue_token(cnf={"jkt": key.jkt})
    url = proof_claims.pop("url", ME)
    method = proof_claims.pop("method", "GET")
    if "iat_offset" in proof_claims:
        proof_claims["iat"] = int(time.time()) + proof_claims.pop("iat_offset")
    proof = key.proof(method, url, token, **proof_claims)
    response = real_auth.get("/users/me", headers={"Authorization": f"DPoP {token}", "DPoP": proof})
    _assert_invalid_proof(response)


def test_replayed_dpop_proof_is_refused(real_auth):
    key = DPoPKey()
    token = issue_token(cnf={"jkt": key.jkt})
    proof = key.proof("GET", ME, token)
    headers = {"Authorization": f"DPoP {token}", "DPoP": proof}
    assert real_auth.get("/users/me", headers=headers).status_code == 200
    _assert_invalid_proof(real_auth.get("/users/me", headers=headers))
    # A fresh proof for the same token is fine.
    assert _dpop_request(real_auth, key, token).status_code == 200


def test_proof_signed_by_another_key_is_refused(real_auth):
    bound, attacker = DPoPKey(), DPoPKey()
    token = issue_token(cnf={"jkt": bound.jkt})
    _assert_invalid_proof(_dpop_request(real_auth, attacker, token))


def test_proof_with_a_mismatched_embedded_key_is_refused(real_auth):
    key, other = DPoPKey(), DPoPKey()
    token = issue_token(cnf={"jkt": key.jkt})
    proof = key.proof("GET", ME, token, header={"jwk": other.jwk})  # signature by key, header claims other
    _assert_invalid_proof(real_auth.get("/users/me", headers={"Authorization": f"DPoP {token}", "DPoP": proof}))


@pytest.mark.parametrize(
    "header",
    [{"typ": "JWT"}, {"jwk": "not-an-object"}, {"jwk": {"kty": "oct", "k": "c2VjcmV0"}}],
    ids=["wrong-typ", "no-jwk", "symmetric-jwk"],
)
def test_malformed_proof_headers_are_refused(real_auth, header):
    key = DPoPKey()
    token = issue_token(cnf={"jkt": key.jkt})
    proof = key.proof("GET", ME, token, header=header)
    _assert_invalid_proof(real_auth.get("/users/me", headers={"Authorization": f"DPoP {token}", "DPoP": proof}))


def test_proof_with_private_key_material_is_refused(real_auth):
    key = DPoPKey()
    token = issue_token(cnf={"jkt": key.jkt})
    proof = key.proof("GET", ME, token, header={"jwk": {**key.jwk, "d": "c2VjcmV0"}})
    _assert_invalid_proof(real_auth.get("/users/me", headers={"Authorization": f"DPoP {token}", "DPoP": proof}))


def test_missing_or_duplicate_dpop_header_is_refused(real_auth):
    key = DPoPKey()
    token = issue_token(cnf={"jkt": key.jkt})
    _assert_invalid_proof(real_auth.get("/users/me", headers={"Authorization": f"DPoP {token}"}))
    proof = key.proof("GET", ME, token)
    response = real_auth.get(
        "/users/me", headers=[("Authorization", f"DPoP {token}"), ("DPoP", proof), ("DPoP", proof)]
    )
    _assert_invalid_proof(response)


def test_bound_token_sent_as_bearer_is_refused(real_auth):
    key = DPoPKey()
    token = issue_token(cnf={"jkt": key.jkt})
    response = real_auth.get("/users/me", headers={**_bearer(token), "DPoP": key.proof("GET", ME, token)})
    assert response.status_code == 401
    assert response.headers["www-authenticate"].startswith('DPoP algs="')
    assert 'error="invalid_token"' in response.headers["www-authenticate"]


def test_unbound_token_sent_with_the_dpop_scheme_is_refused(real_auth):
    key = DPoPKey()
    token = issue_token()
    response = _dpop_request(real_auth, key, token)
    assert response.status_code == 401
    assert response.headers["www-authenticate"].startswith("DPoP ")


def test_unknown_confirmation_method_is_refused(real_auth):
    token = issue_token(cnf={"x5t#S256": "abc"})
    assert real_auth.get("/users/me", headers=_bearer(token)).status_code == 401


# --- units -----------------------------------------------------------------------------------------------------------


def test_jwk_thumbprint_matches_rfc_7638_example():
    # RFC 7638 section 3.1.
    jwk = {
        "kty": "RSA",
        "n": (
            "0vx7agoebGcQSuuPiLJXZptN9nndrQmbXEps2aiAFbWhM78LhWx4cbbfAAtVT86zwu1RK7aPFFxuhDR1L6tSoc_BJECPebWKRXjB"
            "ZCiFV4n3oknjhMstn64tZ_2W-5JsGY4Hc5n9yBXArwl93lqt7_RN5w6Cf0h4QyQ5v-65YGjQR0_FDW2QvzqY368QQMicAtaSqzs8"
            "KJZgnYb9c7d0zgdAZHzu6qMQvRL5hajrn1n91CbOpbISD08qNLyrdkt-bFTWhAI4vMQFh6WeZu0fM4lFd2NcRwr3XPksINHaQ-G_"
            "xBniIqbw0Ls1jF44-csFCur-kEgU8awapJzKnqDKgw"
        ),
        "e": "AQAB",
        "alg": "RS256",
        "kid": "2011-04-29",
    }
    assert dpop.jwk_thumbprint(jwk) == "NzbLsXh8uDCcd-6MNwXF4W_7noWXFZAfHkxZsRGC9Xs"


def test_replay_detection_is_shared_and_forgets_expired_proofs(engine, session):
    now = time.time()
    assert dpop_replay.record_proof("key-1", "jti-1", now + 60, engine=engine) is True
    assert dpop_replay.record_proof("key-1", "jti-1", now + 60, engine=engine) is False
    # The same jti under another key is a different proof.
    assert dpop_replay.record_proof("key-2", "jti-1", now + 60, engine=engine) is True
    dpop_replay.record_proof("key-1", "jti-old", now - 1, engine=engine)
    dpop_replay.reset_cleanup_timer()
    dpop_replay.record_proof("key-1", "jti-2", now + 60, engine=engine)
    assert session.exec(select(func.count()).select_from(DPoPProof)).one() == 3


def test_discovery_rebases_the_jwks_uri_onto_the_internal_origin(monkeypatch):
    seen = []

    def fake_get(url, **kwargs):
        seen.append(url)
        return httpx.Response(
            200,
            json={
                "issuer": settings.OIDC_ISSUER_URL,
                "jwks_uri": "https://auth.example/realms/firebim/protocol/openid-connect/certs",
            },
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(settings, "OIDC_INTERNAL_URL", "http://keycloak.ns.svc:8080/realms/firebim")
    monkeypatch.setattr(oidc.httpx, "get", fake_get)
    monkeypatch.setattr(oidc, "_discovery", None)
    monkeypatch.setattr(oidc, "_jwks_client", None)
    client = oidc.get_jwks_client()
    assert seen == ["http://keycloak.ns.svc:8080/realms/firebim/.well-known/openid-configuration"]
    assert client.uri == "http://keycloak.ns.svc:8080/realms/firebim/protocol/openid-connect/certs"
    assert oidc.get_jwks_client() is client


def test_failed_discovery_is_a_key_fetch_error(monkeypatch):
    def failing_get(url, **kwargs):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(oidc.httpx, "get", failing_get)
    monkeypatch.setattr(oidc, "_discovery", None)
    monkeypatch.setattr(oidc, "_jwks_client", None)
    with pytest.raises(jwt.PyJWKClientConnectionError):
        oidc.get_jwks_client()
