"""POST /admin/organizations/{id}/onboarding: moving existing accounts at a company's domains to its sign-in."""

import pytest

from app.api import admin_organizations
from app.auth.authz_server_admin import get_auth_server_admin
from app.core.config import settings
from app.main import app
from tests.auth_helpers import admin_principal, as_principal, make_principal
from tests.fake_keycloak import FakeKeycloak

ORG = "org-acme"
ROUTED = {"name": "acme.test", "verified": True, "identityProviderAlias": "acme-idp", "autoRedirect": True}


@pytest.fixture
def keycloak(client, test_user):
    fake = FakeKeycloak()
    admin = fake.admin()
    app.dependency_overrides[get_auth_server_admin] = lambda: admin
    as_principal(app, admin_principal(test_user))
    fake.add_organization(ORG, "Acme Corp", members=[], domains=[ROUTED, {"name": "acme-old.test", "verified": True}])
    fake.add_user("bob@acme.test", "bob@acme.test", user_id="bob", password=True)
    fake.add_user("dora@ACME.test", "dora@ACME.test", user_id="dora")
    fake.add_user("eve@acme.test", "eve@acme.test", user_id="eve", password=True, email_verified=False)
    fake.add_user("ada@acme.test", "ada@acme.test", user_id="ada", password=True, manageable=False)
    fake.add_user("olaf@acme-old.test", "olaf@acme-old.test", user_id="olaf", password=True)
    fake.add_user("mallory@notacme.test", "mallory@notacme.test", user_id="mallory", password=True)
    return fake


@pytest.fixture
def sent(monkeypatch):
    messages = []
    monkeypatch.setattr(settings, "SMTP_HOST", "mail.test")
    monkeypatch.setattr(settings, "SMTP_FROM", "noreply@firebim.test")
    monkeypatch.setattr(admin_organizations, "send_mail", lambda *message: messages.append(message))
    return messages


def _onboard(client, dry_run):
    response = client.post(f"/admin/organizations/{ORG}/onboarding", json={"dry_run": dry_run})
    assert response.status_code == 200, response.text
    return response.json()


def _by_user(result):
    return {user["user_id"]: user for user in result["users"]}


def test_dry_run_lists_the_accounts_and_changes_nothing(client, keycloak, sent):
    result = _onboard(client, dry_run=True)
    assert result["domains"] == ["acme.test"]
    users = _by_user(result)
    assert set(users) == {"bob", "dora", "eve", "ada"}
    assert users["bob"]["changes"] == ["member_added", "password_removed"]
    assert users["dora"]["changes"] == ["member_added"]
    assert keycloak.credentials["bob"] and not keycloak.org_members
    assert sent == []


def test_onboarding_moves_verified_accounts_and_emails_them(client, keycloak, sent):
    users = _by_user(_onboard(client, dry_run=False))
    assert users["bob"] == {
        "user_id": "bob",
        "email": "bob@acme.test",
        "changes": ["member_added", "password_removed"],
        "emailed": True,
        "error": None,
    }
    assert keycloak.credentials["bob"] == []
    assert keycloak.org_members["bob"] == {ORG} and keycloak.org_members["dora"] == {ORG}
    # An unverified address may belong to someone else; an administrator's account is out of the API's reach.
    assert users["eve"]["changes"] == [] and "not verified" in users["eve"]["error"]
    assert users["ada"]["changes"] == [] and "administrator" in users["ada"]["error"]
    assert keycloak.credentials["eve"] and keycloak.credentials["ada"]
    # Accounts at a domain that does not route to the identity provider are left alone.
    assert keycloak.credentials["olaf"] and "olaf" not in keycloak.org_members
    assert sorted(message[0] for message in sent) == ["bob@acme.test", "dora@ACME.test"]
    assert "Acme Corp" in sent[0][1] and "password has been removed" in sent[0][2]

    again = _by_user(_onboard(client, dry_run=False))
    assert again["bob"]["changes"] == [] and not again["bob"]["emailed"]
    assert len(sent) == 2


def test_without_smtp_nobody_is_emailed(client, keycloak, monkeypatch):
    monkeypatch.setattr(settings, "SMTP_HOST", "")
    users = _by_user(_onboard(client, dry_run=False))
    assert users["bob"]["changes"] == ["member_added", "password_removed"] and users["bob"]["emailed"] is False


def test_an_organization_without_a_routed_domain_is_refused(client, keycloak):
    keycloak.organizations[ORG]["domains"] = [{"name": "acme.test", "verified": True}]
    response = client.post(f"/admin/organizations/{ORG}/onboarding", json={"dry_run": False})
    assert response.status_code == 409
    assert response.json()["code"] == "NO_ROUTED_DOMAIN"
    assert keycloak.credentials["bob"]


def test_unknown_organization(client, keycloak):
    response = client.post("/admin/organizations/nope/onboarding", json={"dry_run": True})
    assert response.status_code == 404


def test_onboarding_needs_an_admin_session(client, keycloak, test_user):
    as_principal(app, make_principal(test_user, groups={settings.ADMIN_GROUP}))
    response = client.post(f"/admin/organizations/{ORG}/onboarding", json={"dry_run": False})
    assert response.status_code == 403
    assert response.json()["code"] == "ADMIN_SCOPE_REQUIRED"
    assert keycloak.credentials["bob"]
