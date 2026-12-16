"""Admin checks (admin group, admin scope, step-up acr), /users/me and throttled user activity tracking."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.auth import activity
from app.auth import admin as admin_auth
from app.auth.principal import PrincipalKind
from app.core.config import settings
from app.main import app
from app.models.models import UserActivity
from tests.auth_helpers import admin_principal, as_principal, issue_token, make_principal, use_real_auth


@pytest.fixture(autouse=True)
def _reset_caches(monkeypatch):
    admin_auth.reset_admin_caches()
    activity.reset_activity_throttle()
    monkeypatch.setattr(settings, "ADMIN_REQUIRED_ACR", "mfa")
    yield
    admin_auth.reset_admin_caches()
    activity.reset_activity_throttle()


# --- the three admin checks ------------------------------------------------------------------------------------------


def test_admin_session_passes(client, test_user):
    as_principal(app, admin_principal(test_user))
    assert client.get("/admin/overview").status_code == 200
    me = client.get("/users/me").json()
    assert me["is_admin"] is True
    assert me["admin_session"] is True
    assert me["scopes"] == sorted([settings.OIDC_ADMIN_SCOPE, "models:read"])


def test_non_member_is_forbidden_even_with_the_scope(client, test_user):
    as_principal(app, admin_principal(test_user, groups={"staff"}))
    response = client.get("/admin/overview")
    assert response.status_code == 403
    assert response.json() == {"detail": "Admin privileges required", "code": "FORBIDDEN"}
    me = client.get("/users/me").json()
    assert (me["is_admin"], me["admin_session"]) == (False, False)


def test_admin_without_the_admin_scope_must_sign_in_again(client, test_user):
    as_principal(app, admin_principal(test_user, scopes={"models:read"}))
    response = client.get("/admin/overview")
    assert response.status_code == 403
    assert response.json()["code"] == "ADMIN_SCOPE_REQUIRED"
    assert 'error="insufficient_scope"' in response.headers["www-authenticate"]
    me = client.get("/users/me").json()
    assert (me["is_admin"], me["admin_session"]) == (True, False)


@pytest.mark.parametrize("acr", ["1", "pwd", None])
def test_admin_without_step_up_is_asked_for_it(client, test_user, acr):
    as_principal(app, admin_principal(test_user, acr=acr))
    response = client.get("/admin/overview")
    assert response.status_code == 403
    assert response.json()["code"] == "STEP_UP_REQUIRED"
    assert 'acr_values="mfa"' in response.headers["www-authenticate"]
    assert client.get("/users/me").json()["admin_session"] is False


def test_admin_challenges_name_the_scheme_the_token_came_with(client, test_user):
    as_principal(app, admin_principal(test_user, scopes={"models:read"}, token_scheme="DPoP"))
    assert client.get("/admin/overview").headers["www-authenticate"].startswith('DPoP error="insufficient_scope"')
    as_principal(app, admin_principal(test_user, acr="pwd", token_scheme="DPoP"))
    challenge = client.get("/admin/overview").headers["www-authenticate"]
    assert challenge.startswith('DPoP error="insufficient_user_authentication"')


def test_acr_check_is_off_when_not_configured(client, test_user, monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_REQUIRED_ACR", "")
    as_principal(app, admin_principal(test_user, acr="1"))
    assert client.get("/admin/overview").status_code == 200


def test_several_acceptable_acr_values(client, test_user, monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_REQUIRED_ACR", "mfa, hardware-key")
    as_principal(app, admin_principal(test_user, acr="hardware-key"))
    assert client.get("/admin/overview").status_code == 200


@pytest.mark.parametrize(
    "kind", [PrincipalKind.PERSONAL_SERVICE_ACCOUNT, PrincipalKind.ORGANIZATION_SERVICE_ACCOUNT], ids=str
)
def test_service_accounts_are_never_admins(client, test_user, kind):
    as_principal(app, admin_principal(test_user, kind=kind))
    response = client.get("/admin/overview")
    assert response.status_code == 403
    assert response.json()["code"] == "FORBIDDEN"
    assert client.get("/users/me").json()["is_admin"] is False


def test_admin_routes_require_authentication(client):
    from app.auth.jwt import get_current_active_user

    app.dependency_overrides.pop(get_current_active_user, None)
    response = client.get("/admin/overview")
    assert response.status_code == 401
    assert response.headers["www-authenticate"].startswith("Bearer")


def test_resolve_is_admin_remembers_status(test_user):
    assert admin_auth.known_admin_status(test_user.id) is None
    assert admin_auth.resolve_is_admin(admin_principal(test_user)) is True
    assert admin_auth.known_admin_status(test_user.id) is True
    assert admin_auth.resolve_is_admin(make_principal(test_user, groups={"other"})) is False
    assert admin_auth.known_admin_status(test_user.id) is False


# --- end to end through get_current_user -----------------------------------------------------------------------------


def _admin_token(**claims):
    values = {
        "groups": [settings.ADMIN_GROUP],
        "scope": f"openid profile {settings.OIDC_ADMIN_SCOPE} models:read",
        "acr": "mfa",
    }
    values.update(claims)
    return issue_token(**values)


def test_real_admin_token_passes_and_records_activity(client, session, test_user, monkeypatch):
    use_real_auth(app, monkeypatch)
    headers = {"Authorization": f"Bearer {_admin_token()}"}

    me = client.get("/users/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["is_admin"] is True
    assert me.json()["admin_session"] is True
    assert client.get("/admin/overview", headers=headers).status_code == 200

    session.expire_all()
    seen = session.exec(select(UserActivity).where(UserActivity.user_id == test_user.id)).all()
    assert len(seen) == 1


def test_real_token_with_full_group_paths(client, monkeypatch):
    use_real_auth(app, monkeypatch)
    headers = {"Authorization": f"Bearer {_admin_token(groups=[f'/{settings.ADMIN_GROUP}'])}"}
    assert client.get("/admin/overview", headers=headers).status_code == 200


@pytest.mark.parametrize(
    ("claims", "code"),
    [
        ({"groups": ["users"]}, "FORBIDDEN"),
        ({"groups": None}, "FORBIDDEN"),
        ({"scope": "openid models:read"}, "ADMIN_SCOPE_REQUIRED"),
        ({"acr": "1"}, "STEP_UP_REQUIRED"),
    ],
    ids=["other-group", "no-groups-claim", "no-admin-scope", "no-step-up"],
)
def test_real_tokens_that_fail_an_admin_check(client, monkeypatch, claims, code):
    use_real_auth(app, monkeypatch)
    response = client.get("/admin/overview", headers={"Authorization": f"Bearer {_admin_token(**claims)}"})
    assert response.status_code == 403
    assert response.json()["code"] == code


# --- activity tracking -----------------------------------------------------------------------------------------------


def test_activity_throttle_allows_one_write_per_interval():
    now = [100.0]
    throttle = activity.ActivityThrottle(interval_seconds=300, max_entries=2, clock=lambda: now[0])
    assert throttle.claim("u1") is True
    assert throttle.claim("u1") is False
    now[0] += 299
    assert throttle.claim("u1") is False
    now[0] += 2
    assert throttle.claim("u1") is True
    throttle.claim("u2")
    throttle.claim("u3")  # evicts u1 (bounded)
    assert throttle.claim("u1") is True


def test_upsert_last_seen_inserts_then_updates(engine, session):
    first = datetime(2026, 1, 1, tzinfo=UTC)
    activity.upsert_last_seen(engine, "user-1", first)
    activity.upsert_last_seen(engine, "user-1", first + timedelta(hours=1))
    rows = session.exec(select(UserActivity)).all()
    assert len(rows) == 1
    assert rows[0][0].last_seen_at.replace(tzinfo=UTC) == first + timedelta(hours=1)


@pytest.mark.asyncio
async def test_record_user_activity_is_throttled(monkeypatch):
    writes = []
    monkeypatch.setattr(activity, "upsert_last_seen", lambda engine, user_id, seen_at: writes.append(user_id))
    await activity.record_user_activity("u1")
    await activity.record_user_activity("u1")
    await activity.record_user_activity("u2")
    assert writes == ["u1", "u2"]


@pytest.mark.asyncio
async def test_record_user_activity_never_raises(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("database down")

    monkeypatch.setattr(activity, "upsert_last_seen", boom)
    await activity.record_user_activity("u1")  # logged, not raised
    await activity.record_user_activity(None)
