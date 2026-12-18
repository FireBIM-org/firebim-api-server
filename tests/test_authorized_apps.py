"""GET and DELETE /users/me/authorized-apps: the apps the user approved on the consent screen."""

import pytest

from app.auth.authz_server_admin import get_auth_server_admin
from app.main import app
from tests.auth_helpers import as_principal, make_principal
from tests.fake_keycloak import FakeKeycloak


@pytest.fixture
def keycloak(client, test_user):
    fake = FakeKeycloak()
    admin = fake.admin()
    app.dependency_overrides[get_auth_server_admin] = lambda: admin
    as_principal(app, make_principal(test_user))
    fake.add_client("app-viewer", name="BIM Viewer", attributes={"firebim.verified": "false"})
    fake.add_client("app-approved", name="Approved Tool", attributes={"firebim.verified": "true"})
    fake.add_client("firebim-web", name="FireBIM")
    fake.consents["test-sub"] = [
        {
            "clientId": "app-viewer",
            "grantedClientScopes": ["models:read", "email", "roles", "offline_access"],
            "createdDate": 1_797_000_000_000,
            "lastUpdatedDate": 1_797_000_100_000,
        },
        {"clientId": "app-approved", "grantedClientScopes": ["demo:approved"], "createdDate": 1_797_100_000_000},
        {"clientId": "firebim-web", "grantedClientScopes": ["offline_access"], "createdDate": 1_797_200_000_000},
    ]
    return fake


def test_list_authorized_apps(client, keycloak):
    response = client.get("/users/me/authorized-apps")
    assert response.status_code == 200, response.text
    apps = response.json()
    # Newest first; the official app is not listed.
    assert [entry["client_id"] for entry in apps] == ["app-approved", "app-viewer"]
    viewer = apps[1]
    assert viewer["name"] == "BIM Viewer"
    assert viewer["unverified"] is True
    assert apps[0]["unverified"] is False
    # Technical scopes such as roles are left out; API scopes carry their consent text.
    assert viewer["scopes"] == [
        {"name": "models:read", "description": "Consent text of models:read"},
        {"name": "email", "description": "Your email address"},
        {"name": "offline_access", "description": "Access while you are not using the app"},
    ]
    assert viewer["granted_at"].startswith("2026-12-11T14:41:40")  # lastUpdatedDate


def test_withdraw_an_authorization(client, keycloak):
    assert client.delete("/users/me/authorized-apps/app-viewer").status_code == 204
    assert [consent["clientId"] for consent in keycloak.consents["test-sub"]] == ["app-approved", "firebim-web"]
    response = client.delete("/users/me/authorized-apps/app-viewer")
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


def test_administrators_are_sent_to_the_account_console(client, keycloak):
    # The API's admin client may not change an administrator's account, so Keycloak refuses the withdrawal.
    keycloak.add_user("admin@firebim.test", "admin@firebim.test", user_id="test-sub", manageable=False)
    response = client.delete("/users/me/authorized-apps/app-viewer")
    assert response.status_code == 403
    assert response.json()["code"] == "USE_ACCOUNT_CONSOLE"
    assert "/account/applications" in response.json()["detail"]
    assert len(keycloak.consents["test-sub"]) == 3


def test_only_the_official_app_may_list_or_withdraw(client, keycloak, test_user):
    as_principal(app, make_principal(test_user, client_id="app-viewer"))
    assert client.get("/users/me/authorized-apps").json()["code"] == "FIRST_PARTY_ONLY"
    assert client.delete("/users/me/authorized-apps/app-approved").status_code == 403
    assert len(keycloak.consents["test-sub"]) == 3
