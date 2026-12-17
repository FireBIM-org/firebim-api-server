"""The age limit of a company sign-in (app/auth/sign_in_age.py), alone and through the real get_current_user."""

import time

import pytest

from app.auth.sign_in_age import REAUTH_REQUIRED, sign_in_age_denial
from app.core.config import settings
from app.main import app
from tests.auth_helpers import API_URL, DPoPKey, issue_token, use_real_auth

LIMIT = 86400
NOW = 1_800_000_000


@pytest.fixture(autouse=True)
def _limit(monkeypatch):
    monkeypatch.setattr(settings, "COMPANY_SIGN_IN_MAX_AGE_SECONDS", LIMIT)
    monkeypatch.setattr(settings, "SOCIAL_IDENTITY_PROVIDERS", "google,microsoft,github")


def _claims(**claims):
    return {"azp": "firebim-web", "idp": "acme-idp", "auth_time": NOW - 60, **claims}


@pytest.mark.parametrize(
    "claims",
    [
        _claims(),
        _claims(auth_time=NOW - LIMIT),  # exactly at the limit
        _claims(idp=None),  # a password sign-in
        _claims(idp="google", auth_time=NOW - 10 * LIMIT),  # social sign-in
        _claims(azp="third-party-app", auth_time=NOW - 60),
        {"azp": "script", "client_id": "script", "sub": "service-account"},  # client credentials: no session, no idp
    ],
    ids=["recent", "at-the-limit", "password", "social", "third-party-recent", "service-account"],
)
def test_tokens_that_pass(claims):
    assert sign_in_age_denial(claims, "Bearer", now=NOW) is None


@pytest.mark.parametrize(
    "claims",
    [
        _claims(auth_time=NOW - LIMIT - 1),
        _claims(auth_time=None),  # fail closed
        _claims(auth_time="1800000000"),
        _claims(auth_time=True),
        _claims(idp="new-company-provider", auth_time=NOW - LIMIT - 1),  # an unknown alias counts as a company's
        _claims(azp="third-party-app", auth_time=NOW - LIMIT - 1),  # every client, not only the official one
    ],
    ids=["too-old", "no-auth-time", "auth-time-as-text", "auth-time-as-bool", "unknown-provider", "third-party"],
)
def test_tokens_that_are_refused(claims):
    denial = sign_in_age_denial({k: v for k, v in claims.items() if v is not None}, "Bearer", now=NOW)
    assert denial is not None
    assert (denial.status_code, denial.code, denial.extra) == (401, REAUTH_REQUIRED, {"max_age": LIMIT})
    assert denial.headers["WWW-Authenticate"] == (
        'Bearer error="insufficient_user_authentication", '
        f'error_description="A more recent sign-in through your company is required", max_age="{LIMIT}"'
    )


def test_a_limit_of_zero_switches_the_rule_off(monkeypatch):
    monkeypatch.setattr(settings, "COMPANY_SIGN_IN_MAX_AGE_SECONDS", 0)
    assert sign_in_age_denial(_claims(auth_time=None), "Bearer", now=NOW) is None


@pytest.fixture
def real_auth(client, monkeypatch):
    use_real_auth(app, monkeypatch)
    return client


def test_an_old_company_sign_in_is_refused_with_the_challenge(real_auth):
    old = int(time.time()) - LIMIT - 60
    response = real_auth.get("/users/me", headers={"Authorization": f"Bearer {issue_token(idp='acme', auth_time=old)}"})
    assert response.status_code == 401
    assert response.json() == {
        "detail": f"Sign in through your company again: FireBIM accepts a company sign-in for {LIMIT} seconds",
        "code": REAUTH_REQUIRED,
        "max_age": LIMIT,
    }
    assert response.headers["www-authenticate"].startswith('Bearer error="insufficient_user_authentication"')
    recent = issue_token(idp="acme", auth_time=int(time.time()) - 60)
    assert real_auth.get("/users/me", headers={"Authorization": f"Bearer {recent}"}).status_code == 200


def test_the_challenge_uses_the_dpop_scheme_for_a_dpop_token(real_auth):
    key = DPoPKey()
    token = issue_token(cnf={"jkt": key.jkt}, idp="acme", auth_time=int(time.time()) - LIMIT - 60)
    url = f"{API_URL}/users/me"
    response = real_auth.get(
        "/users/me", headers={"Authorization": f"DPoP {token}", "DPoP": key.proof("GET", url, token)}
    )
    assert response.status_code == 401
    assert response.headers["www-authenticate"].startswith('DPoP error="insufficient_user_authentication"')


def test_the_sign_in_age_is_checked_before_the_admin_checks(real_auth):
    # An administrator who signs in through a company, without the admin scope: the sign-in comes first.
    token = issue_token(
        idp="acme", auth_time=int(time.time()) - LIMIT - 60, groups=[settings.ADMIN_GROUP], scope="openid models:read"
    )
    response = real_auth.get("/admin/overview", headers={"Authorization": f"Bearer {token}"})
    assert (response.status_code, response.json()["code"]) == (401, REAUTH_REQUIRED)
