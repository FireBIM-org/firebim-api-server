"""Principal resolution (users, personal and organization service accounts), the registry checks and the user cap."""

from unittest.mock import AsyncMock

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.auth import owner_status
from app.auth.jwt import get_current_principal
from app.auth.principal import Principal, PrincipalKind
from app.core.config import settings
from app.core.errors import install_error_handlers
from app.models.database import get_db
from app.models.models import OAuthApp, OAuthAppUser, ServiceAccount, User
from tests.auth_helpers import issue_token, use_real_auth
from tests.fake_keycloak import FakeKeycloak


@pytest.fixture(autouse=True)
def keycloak(monkeypatch, test_user):
    """Keycloak as personal service accounts' owner checks see it: test_user's account is enabled."""
    fake = FakeKeycloak()
    fake.add_user("testuser", "test@example.org", user_id=test_user.subject)
    admin = fake.admin()
    monkeypatch.setattr(owner_status, "get_auth_server_admin", lambda: admin)
    owner_status.forget_owner_status()
    yield fake
    owner_status.forget_owner_status()


@pytest.fixture
def seen():
    """The principal of the last request to the probe app's /principal."""
    return {}


@pytest.fixture
def real_auth(session, test_user, seen, monkeypatch):
    """A small app with one route that reports its principal, authenticated through the real get_current_user."""
    probe_app = FastAPI()
    install_error_handlers(probe_app)

    async def probe(principal: Principal = Depends(get_current_principal)):
        seen["principal"] = principal
        return {"user_id": principal.user.id}

    def db():
        yield session

    probe_app.add_api_route("/__principal", probe, methods=["GET"])
    probe_app.dependency_overrides[get_db] = db
    use_real_auth(probe_app, monkeypatch)
    monkeypatch.setattr("app.auth.jwt.record_user_activity", AsyncMock())
    return TestClient(probe_app)


def _call(client, **claims):
    return client.get("/__principal", headers={"Authorization": f"Bearer {issue_token(**claims)}"})


def _service_account(session, *, owner_type="user", owner_id, status="active", user_id=None) -> ServiceAccount:
    account = ServiceAccount(
        client_id="sa-client",
        subject="sa-subject",
        name="CI",
        owner_type=owner_type,
        owner_id=owner_id,
        user_id=user_id,
        auth_method="client_secret",
        scopes=["models:read"],
        status=status,
    )
    session.add(account)
    session.commit()
    return account


def _sa_claims(**claims):
    values = {
        "sub": "sa-subject",
        "azp": "sa-client",
        "client_id": "sa-client",
        "preferred_username": "service-account-sa-client",
        "email": None,
        "scope": "models:read",
        "groups": None,
    }
    values.update(claims)
    return values


def _app(session, *, status="unapproved", client_id="third-party") -> OAuthApp:
    registered = OAuthApp(
        client_id=client_id,
        name="Third party",
        client_type="public",
        status=status,
        verified=status == "approved",
        owner_type="user",
        owner_id="someone",
    )
    session.add(registered)
    session.commit()
    return registered


# --- users -----------------------------------------------------------------------------------------------------------


def test_user_principal_from_the_official_client(real_auth, seen, test_user):
    response = _call(real_auth, groups=["staff"], acr="mfa", scope="openid models:read")
    assert response.status_code == 200, response.text
    principal = seen["principal"]
    assert principal.kind is PrincipalKind.USER
    assert principal.user.id == test_user.id
    assert principal.subject == "test-sub"
    assert principal.client_id == "firebim-web"
    assert principal.scopes == {"openid", "models:read"}
    assert principal.groups == {"staff"}
    assert principal.acr == "mfa"
    assert principal.app_id is None


def test_unregistered_third_party_client_is_refused(real_auth, seen):
    response = _call(real_auth, azp="not-registered")
    assert response.status_code == 403
    assert response.json()["code"] == "UNREGISTERED_CLIENT"


def test_registered_app_user_is_recorded(real_auth, seen, session, test_user):
    registered = _app(session, status="approved")
    assert _call(real_auth, azp="third-party").status_code == 200
    assert seen["principal"].app_id == registered.id
    assert session.exec(select(OAuthAppUser)).all()[0].user_id == test_user.id


def test_suspended_app_is_refused(real_auth, seen, session):
    _app(session, status="suspended")
    response = _call(real_auth, azp="third-party")
    assert response.status_code == 403
    assert response.json()["code"] == "CLIENT_SUSPENDED"


def test_existing_username_without_subject_is_not_linked_automatically(real_auth, seen, session):
    session.add(User(authentik_sub="old-authentik-sub", username="legacy", email="legacy@example.org"))
    session.commit()
    response = _call(real_auth, sub="new-keycloak-sub", preferred_username="legacy")
    assert response.status_code == 409
    assert response.json()["code"] == "ACCOUNT_NOT_LINKED"


def test_profile_sync_keeps_a_username_another_user_holds(real_auth, seen, session, test_user, caplog):
    session.add(User(subject="someone-else", username="taken@firebim.test", email="other@example.org"))
    session.commit()
    for _ in range(2):
        response = _call(real_auth, preferred_username="taken@firebim.test", email="new@example.org")
        assert response.status_code == 200, response.text
    user = session.get(User, test_user.id)
    assert user.username == "testuser"
    assert user.email == "new@example.org"
    assert len([record for record in caplog.records if "keeps its local username" in record.message]) == 1


def test_profile_sync_survives_a_username_taken_at_commit(real_auth, seen, session, test_user, monkeypatch):
    # Another request takes the username between the check and the commit.
    original_commit = session.commit
    other = User(subject="racer", username="raced@firebim.test", email="r@example.org")

    def commit_after_the_race():
        monkeypatch.setattr(session, "commit", original_commit)
        with Session(session.get_bind()) as racer:
            racer.add(other)
            racer.commit()
        original_commit()

    monkeypatch.setattr(session, "commit", commit_after_the_race)
    response = _call(real_auth, preferred_username="raced@firebim.test")
    assert response.status_code == 200, response.text
    assert session.get(User, test_user.id).username == "testuser"


# --- user cap of unapproved apps -------------------------------------------------------------------------------------


@pytest.mark.parametrize("status", ["unapproved", "pending", "rejected"])
def test_unapproved_app_user_cap(real_auth, seen, session, monkeypatch, status):
    monkeypatch.setattr(settings, "UNAPPROVED_APP_USER_CAP", 2)
    _app(session, status=status)
    for n in (1, 2):
        assert _call(real_auth, azp="third-party", sub=f"user-{n}", preferred_username=f"u{n}").status_code == 200
    # Existing users keep working; a third new user is refused.
    assert _call(real_auth, azp="third-party", sub="user-1", preferred_username="u1").status_code == 200
    response = _call(real_auth, azp="third-party", sub="user-3", preferred_username="u3")
    assert response.status_code == 403
    assert response.json()["code"] == "APP_USER_CAP_REACHED"
    assert len(session.exec(select(OAuthAppUser)).all()) == 2


def test_approved_app_and_official_client_have_no_cap(real_auth, seen, session, monkeypatch):
    monkeypatch.setattr(settings, "UNAPPROVED_APP_USER_CAP", 0)
    _app(session, status="approved")
    assert _call(real_auth, azp="third-party").status_code == 200
    assert _call(real_auth, azp="firebim-web", sub="other", preferred_username="other").status_code == 200


# --- service accounts ------------------------------------------------------------------------------------------------


def test_personal_service_account_acts_as_its_owner(real_auth, seen, session, test_user):
    account = _service_account(session, owner_id=test_user.id)
    response = _call(real_auth, **_sa_claims())
    assert response.status_code == 200, response.text
    principal = seen["principal"]
    assert principal.kind is PrincipalKind.PERSONAL_SERVICE_ACCOUNT
    assert principal.user.id == test_user.id
    assert principal.service_account_id == account.id
    assert principal.client_id == "sa-client"
    assert principal.scopes == {"models:read"}
    assert principal.groups == frozenset()


def test_personal_service_account_of_an_inactive_owner_is_refused(real_auth, seen, session, test_user):
    test_user.is_active = False
    session.add(test_user)
    session.commit()
    _service_account(session, owner_id=test_user.id)
    response = _call(real_auth, **_sa_claims())
    assert response.status_code == 403
    assert response.json()["code"] == "OWNER_INACTIVE"


def test_personal_service_account_stops_when_the_owner_is_disabled_in_keycloak(
    real_auth, seen, session, test_user, keycloak, monkeypatch
):
    _service_account(session, owner_id=test_user.id)
    issued_before = issue_token(**_sa_claims())
    assert _call(real_auth, **_sa_claims()).status_code == 200
    keycloak.users[test_user.subject]["enabled"] = False  # disabled in Keycloak only
    clock = owner_status.time.monotonic() + owner_status.OWNER_STATUS_CACHE_SECONDS + 1
    monkeypatch.setattr(owner_status.time, "monotonic", lambda: clock)
    for response in (
        real_auth.get("/__principal", headers={"Authorization": f"Bearer {issued_before}"}),
        _call(real_auth, **_sa_claims()),  # a token requested after the disable
    ):
        assert (response.status_code, response.json()["code"]) == (403, "OWNER_INACTIVE")


def test_personal_service_account_fails_closed_when_keycloak_is_unreachable(
    real_auth, seen, session, test_user, monkeypatch
):
    from app.auth.authz_server_admin import AuthServerUnavailable

    class Down:
        async def get_user(self, user_id):
            raise AuthServerUnavailable("down")

    monkeypatch.setattr(owner_status, "get_auth_server_admin", lambda: Down())
    _service_account(session, owner_id=test_user.id)
    response = _call(real_auth, **_sa_claims())
    assert (response.status_code, response.json()["code"]) == (503, "AUTH_SERVER_UNAVAILABLE")
    assert response.headers["retry-after"] == "10"


def test_organization_service_account_needs_no_owner_check(real_auth, seen, session, monkeypatch):
    monkeypatch.setattr(owner_status, "get_auth_server_admin", lambda: None)  # never asked
    _service_account(session, owner_type="organization", owner_id="org-1")
    assert _call(real_auth, **_sa_claims()).status_code == 200


def test_organization_service_account_owns_data_through_its_own_user(real_auth, seen, session):
    account = _service_account(session, owner_type="organization", owner_id="org-1")
    account_id = account.id
    assert _call(real_auth, **_sa_claims()).status_code == 200
    principal = seen["principal"]
    assert principal.kind is PrincipalKind.ORGANIZATION_SERVICE_ACCOUNT
    assert principal.organization_id == "org-1"
    assert principal.user.subject == "sa-subject"
    assert principal.user.username == "service-account-sa-client"
    assert session.get(ServiceAccount, account_id).user_id == principal.user.id
    # The same row on the next call.
    assert _call(real_auth, **_sa_claims()).json()["user_id"] == principal.user.id


def test_unregistered_service_account_is_refused(real_auth, seen):
    response = _call(real_auth, **_sa_claims())
    assert response.status_code == 403
    assert response.json()["code"] == "UNREGISTERED_SERVICE_ACCOUNT"


def test_suspended_service_account_is_refused(real_auth, seen, session, test_user):
    _service_account(session, owner_id=test_user.id, status="suspended")
    response = _call(real_auth, **_sa_claims())
    assert response.status_code == 403
    assert response.json()["code"] == "CLIENT_SUSPENDED"


def test_service_account_subject_with_another_client_is_refused(real_auth, seen, session, test_user):
    _service_account(session, owner_id=test_user.id)
    response = _call(real_auth, **_sa_claims(azp="someone-else", client_id="someone-else"))
    assert response.status_code == 403
    assert response.json()["code"] == "CLIENT_MISMATCH"
