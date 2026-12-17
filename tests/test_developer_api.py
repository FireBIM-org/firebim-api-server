"""Developer endpoints, app review and suspension, against an in-memory Keycloak Admin REST API."""

import json

import httpx
import pytest
from sqlmodel import select

from app.auth.authz_server_admin import AuthServerAdmin, AuthServerUnavailable, get_auth_server_admin
from app.auth.principal import PrincipalKind
from app.core.config import settings
from app.main import app
from app.models.models import OAuthApp, OrganizationAdmin, ServiceAccount, User
from tests.auth_helpers import admin_principal, as_principal, make_principal
from tests.fake_keycloak import FakeKeycloak

SPA = {
    "name": "Model viewer",
    "client_type": "public",
    "redirect_uris": ["https://viewer.example/callback"],
    "web_origins": ["https://viewer.example"],
    "post_logout_redirect_uris": ["https://viewer.example/"],
    "scopes": ["models:read", "demo:approved"],
}
PUBLIC_JWK = {
    "kty": "EC",
    "crv": "P-256",
    "kid": "ci-key-1",
    "x": "f83OJ3D2xF1Bg8vub9tLe1gHMzV76e8Tus9uPHvRVEU",
    "y": "x_FEzRu9m36HLN_tue659LNpXW6pCyStikYjKIWI5a0",
}


@pytest.fixture
def keycloak():
    fake = FakeKeycloak()
    admin = fake.admin()
    app.dependency_overrides[get_auth_server_admin] = lambda: admin
    return fake


@pytest.fixture
def dev(client, test_user, keycloak):
    """The shared client as test_user signed in through the official web app."""
    as_principal(app, make_principal(test_user, scopes={"models:read"}))
    return client


def _create(client, **fields):
    response = client.post("/developer/apps", json={**SPA, **fields})
    assert response.status_code == 201, response.text
    return response.json()


def _as_admin(test_user):
    as_principal(app, admin_principal(test_user))


# --- scopes ----------------------------------------------------------------------------------------------------------


def test_scopes_list_the_tiered_scopes(dev):
    scopes = {item["name"]: item["tier"] for item in dev.get("/developer/scopes").json()}
    assert scopes["models:read"] == "open"
    assert scopes["demo:approved"] == "approval"
    assert scopes["firebim:admin"] == "first-party"
    assert "profile" not in scopes and "api.firebim.org" not in scopes


# --- apps ------------------------------------------------------------------------------------------------------------


def test_register_a_public_browser_app(dev, keycloak, test_user):
    body = _create(dev)
    assert body["status"] == "unapproved"
    assert body["verified"] is False
    assert body["client_secret"] is None
    assert body["user_count"] == 0
    assert body["user_cap"] == settings.UNAPPROVED_APP_USER_CAP
    assert (body["owner_type"], body["owner_id"]) == ("user", test_user.id)
    assert body["scopes"] == ["models:read", "demo:approved"]
    assert body["approved_scopes"] == []

    client = keycloak.client(body["client_id"])
    assert client["publicClient"] is True
    assert client["consentRequired"] is True
    assert client["fullScopeAllowed"] is False
    assert client["standardFlowEnabled"] is True
    assert client["implicitFlowEnabled"] is False
    assert client["directAccessGrantsEnabled"] is False
    assert client["serviceAccountsEnabled"] is False
    assert client["redirectUris"] == ["https://viewer.example/callback"]
    assert client["webOrigins"] == ["https://viewer.example"]
    assert "clientAuthenticatorType" not in client
    for deprecated in ("defaultRoles", "clientTemplate", "useTemplateConfig", "directGrantsOnly"):
        assert deprecated not in client
    assert client["attributes"] == {
        "firebim.kind": "app",
        "firebim.owner_type": "user",
        "firebim.owner_id": test_user.id,
        "firebim.verified": "false",
        "oauth2.device.authorization.grant.enabled": "false",
        "post.logout.redirect.uris": "https://viewer.example/",
        "pkce.code.challenge.method": "S256",
    }
    default, optional = keycloak.scope_names(client["id"])
    # The realm's default "roles" scope is removed: the consent screen would list "User roles".
    assert default == {"basic", "profile", "email", "api.firebim.org"}
    # Open-tier scopes only until approval; the realm's own optional scopes are left alone.
    assert optional == {"offline_access", "organization", "models:read"}


def test_register_a_confidential_web_app_returns_its_secret_once(dev, keycloak):
    body = _create(dev, client_type="confidential", web_origins=[])
    client = keycloak.client(body["client_id"])
    assert body["client_secret"] == keycloak.secrets[client["id"]]
    assert client["publicClient"] is False
    assert client["clientAuthenticatorType"] == "client-secret"
    assert "client_secret" not in dev.get(f"/developer/apps/{body['id']}").json()


def test_rotate_a_confidential_app_secret(dev, keycloak, session):
    body = _create(dev, client_type="confidential", web_origins=[])
    client = keycloak.client(body["client_id"])
    response = dev.post(f"/developer/apps/{body['id']}/secret")
    assert response.status_code == 200, response.text
    rotated = response.json()["client_secret"]
    assert rotated.startswith("rotated-") and rotated == keycloak.secrets[client["id"]] != body["client_secret"]
    assert dev.get(f"/developer/apps/{body['id']}").json()["status"] == "unapproved"
    # Someone else's app is not found.
    other = User(subject="other-sub", username="other", email="o@example.org")
    session.add(other)
    session.commit()
    as_principal(app, make_principal(other, subject="other-sub"))
    assert dev.post(f"/developer/apps/{body['id']}/secret").status_code == 404
    assert keycloak.secrets[client["id"]] == rotated


def test_a_public_app_has_no_secret_to_rotate(dev):
    body = _create(dev)
    response = dev.post(f"/developer/apps/{body['id']}/secret")
    assert response.status_code == 409
    assert response.json()["code"] == "PUBLIC_CLIENT"


def test_register_a_device_flow_app(dev, keycloak):
    body = _create(dev, redirect_uris=[], web_origins=[], post_logout_redirect_uris=[], device_flow=True)
    client = keycloak.client(body["client_id"])
    assert client["standardFlowEnabled"] is False
    assert client["attributes"]["oauth2.device.authorization.grant.enabled"] == "true"
    assert client["attributes"]["post.logout.redirect.uris"] == "-"
    assert "pkce.code.challenge.method" not in client["attributes"]


def test_loopback_redirects_for_native_apps_and_local_development(dev):
    body = _create(dev, redirect_uris=["http://127.0.0.1:8765/callback", "http://localhost/cb"], web_origins=[])
    assert body["redirect_uris"] == ["http://127.0.0.1:8765/callback", "http://localhost/cb"]
    body = _create(dev, client_type="confidential", redirect_uris=["http://localhost:5000/callback"], web_origins=[])
    assert body["redirect_uris"] == ["http://localhost:5000/callback"]


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        ({"redirect_uris": ["https://*.viewer.example/callback"]}, "INVALID_CLIENT_METADATA"),
        ({"redirect_uris": ["https://viewer.example/*"]}, "INVALID_CLIENT_METADATA"),
        ({"redirect_uris": ["http://viewer.example/callback"], "web_origins": []}, "INVALID_CLIENT_METADATA"),
        ({"redirect_uris": ["https://viewer.example/cb#frag"]}, "INVALID_CLIENT_METADATA"),
        ({"redirect_uris": ["viewer/callback"], "web_origins": []}, "INVALID_CLIENT_METADATA"),
        ({"redirect_uris": [], "web_origins": [], "post_logout_redirect_uris": []}, "INVALID_CLIENT_METADATA"),
        ({"web_origins": ["https://other.example"]}, "INVALID_CLIENT_METADATA"),
        ({"web_origins": ["https://viewer.example/path"]}, "INVALID_CLIENT_METADATA"),
        ({"client_type": "confidential"}, "CLIENT_TYPE_MISMATCH"),
        ({"scopes": ["no:such-scope"]}, "UNKNOWN_SCOPE"),
        ({"name": "FireBIM Official"}, "CONFUSABLE_NAME"),
    ],
)
def test_invalid_app_registrations(dev, keycloak, fields, code):
    response = dev.post("/developer/apps", json={**SPA, **fields})
    assert response.status_code == 422, response.text
    assert response.json()["code"] == code
    assert keycloak.clients == {}


def test_first_party_scopes_are_never_assignable(dev, keycloak):
    response = dev.post("/developer/apps", json={**SPA, "scopes": ["models:read", "firebim:admin"]})
    assert response.status_code == 403
    assert response.json()["code"] == "FIRST_PARTY_SCOPE"
    assert keycloak.clients == {}


def test_failed_scope_assignment_removes_the_new_client(dev, keycloak, session):
    keycloak.fail_next = (r"/clients/[^/]+/optional-client-scopes/.*", 500)
    response = dev.post("/developer/apps", json=SPA)
    assert response.status_code == 503
    assert response.json()["code"] == "AUTH_SERVER_UNAVAILABLE"
    assert keycloak.clients == {}
    assert session.exec(select(OAuthApp)).all() == []


def test_apps_are_visible_to_their_owner_only(dev, test_user, session):
    mine = _create(dev)
    other = User(subject="other-sub", username="other", email="o@example.org")
    session.add(other)
    session.commit()
    as_principal(app, make_principal(other, subject="other-sub"))
    assert dev.get("/developer/apps").json() == []
    assert dev.get(f"/developer/apps/{mine['id']}").status_code == 404
    assert dev.patch(f"/developer/apps/{mine['id']}", json={"name": "Taken"}).status_code == 404
    assert dev.delete(f"/developer/apps/{mine['id']}").status_code == 404
    # A platform admin may manage it.
    as_principal(app, admin_principal(other, subject="other-sub"))
    assert dev.get(f"/developer/apps/{mine['id']}").status_code == 200


def test_update_app(dev, keycloak):
    created = _create(dev)
    response = dev.patch(
        f"/developer/apps/{created['id']}",
        json={"name": "Model viewer 2", "redirect_uris": ["https://viewer.example/cb2"], "scopes": ["rules:read"]},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["name"] == "Model viewer 2"
    assert body["scopes"] == ["rules:read"]
    client = keycloak.client(created["client_id"])
    assert client["name"] == "Model viewer 2"
    assert client["redirectUris"] == ["https://viewer.example/cb2"]
    assert client["fullScopeAllowed"] is False
    assert keycloak.scope_names(client["id"])[1] == {"offline_access", "organization", "rules:read"}


def test_update_rejects_web_origins_that_no_longer_match(dev):
    created = _create(dev)
    response = dev.patch(f"/developer/apps/{created['id']}", json={"redirect_uris": ["https://new.example/cb"]})
    assert response.status_code == 422


def test_delete_app_removes_its_client(dev, keycloak, session):
    created = _create(dev)
    assert dev.delete(f"/developer/apps/{created['id']}").status_code == 204
    assert keycloak.clients == {}
    assert session.exec(select(OAuthApp)).all() == []


# --- review ----------------------------------------------------------------------------------------------------------

APPROVAL_REQUEST = {
    "scope_justifications": {"demo:approved": "We show approved users the demo resource."},
    "homepage_url": "https://viewer.example",
    "privacy_policy_url": "https://viewer.example/privacy",
    "support_contact": "support@viewer.example",
    "security_contact": "security@viewer.example",
    "accepts_terms": True,
}


def _approve(client, app_body, **payload):
    return client.post(
        f"/admin/apps/{app_body['id']}/approve", json={"review_version": app_body["review_version"], **payload}
    )


def _reject(client, app_body, note):
    return client.post(
        f"/admin/apps/{app_body['id']}/reject", json={"review_version": app_body["review_version"], "note": note}
    )


def test_approval_flow(dev, keycloak, test_user):
    created = _create(dev)
    missing = dev.post(
        f"/developer/apps/{created['id']}/approval-request", json={**APPROVAL_REQUEST, "scope_justifications": {}}
    )
    assert missing.status_code == 422
    assert missing.json()["code"] == "JUSTIFICATION_REQUIRED"
    no_terms = dev.post(
        f"/developer/apps/{created['id']}/approval-request", json={**APPROVAL_REQUEST, "accepts_terms": False}
    )
    assert no_terms.status_code == 422

    pending = dev.post(f"/developer/apps/{created['id']}/approval-request", json=APPROVAL_REQUEST)
    assert pending.status_code == 200, pending.text
    assert pending.json()["status"] == "pending"
    assert pending.json()["review_version"] == created["review_version"] + 1
    pending = pending.json()

    # Non-admins cannot approve.
    assert _approve(dev, pending, scopes=["demo:approved"]).status_code == 403

    _as_admin(test_user)
    queue = dev.get("/admin/apps", params={"status": "pending"}).json()
    assert [item["id"] for item in queue] == [created["id"]]
    # The reviewer sees the request itself.
    assert queue[0]["scope_justifications"] == APPROVAL_REQUEST["scope_justifications"]
    assert queue[0]["security_contact"] == APPROVAL_REQUEST["security_contact"]
    assert _approve(dev, pending, scopes=["models:read"]).status_code == 422
    assert _approve(dev, pending, scopes=["firebim:admin"]).status_code == 422
    approved = _approve(dev, pending, scopes=["demo:approved"], note="ok")
    assert approved.status_code == 200, approved.text
    body = approved.json()
    assert (body["status"], body["verified"], body["user_cap"]) == ("approved", True, None)
    assert body["approved_scopes"] == ["demo:approved"]
    assert body["review_note"] == "ok"
    client = keycloak.client(created["client_id"])
    assert client["attributes"]["firebim.verified"] == "true"
    assert "demo:approved" in keycloak.scope_names(client["id"])[1]
    # The same decision again is stale.
    assert (_approve(dev, pending, scopes=["demo:approved"]).json()["code"]) == "NOT_PENDING"


def _approved_app(dev, test_user, keycloak, *, approve_scopes=()):
    created = _create(dev, scopes=["models:read", *approve_scopes])
    pending = dev.post(f"/developer/apps/{created['id']}/approval-request", json=APPROVAL_REQUEST)
    assert pending.status_code == 200, pending.text
    _as_admin(test_user)
    response = _approve(dev, pending.json(), scopes=list(approve_scopes))
    assert response.status_code == 200, response.text
    as_principal(app, make_principal(test_user))
    return response.json()


def test_new_approval_scopes_need_a_new_request(dev, keycloak, test_user):
    created = _approved_app(dev, test_user, keycloak)
    body = dev.patch(f"/developer/apps/{created['id']}", json={"scopes": ["models:read", "demo:approved"]}).json()
    assert (body["status"], body["verified"]) == ("approved", True)  # what was approved stays in effect
    client = keycloak.client(created["client_id"])
    assert "demo:approved" not in keycloak.scope_names(client["id"])[1]
    no_reason = dev.post(
        f"/developer/apps/{created['id']}/approval-request", json={**APPROVAL_REQUEST, "scope_justifications": {}}
    )
    assert no_reason.json()["code"] == "JUSTIFICATION_REQUIRED"
    pending = dev.post(f"/developer/apps/{created['id']}/approval-request", json=APPROVAL_REQUEST).json()
    assert (pending["status"], pending["verified"]) == ("pending", True)

    _as_admin(test_user)
    rejected = _reject(dev, pending, "Not needed").json()
    assert rejected["status"] == "approved"  # keeps its earlier approval
    assert rejected["scopes"] == ["models:read"]
    assert rejected["review_note"] == "Not needed"


def test_open_scope_changes_keep_an_approved_app_approved(dev, keycloak, test_user):
    created = _approved_app(dev, test_user, keycloak)
    body = dev.patch(f"/developer/apps/{created['id']}", json={"scopes": ["models:read", "rules:read"]}).json()
    assert (body["status"], body["verified"]) == ("approved", True)
    assert body["review_version"] == created["review_version"] + 1


@pytest.mark.parametrize(
    "change",
    [
        {"redirect_uris": ["https://elsewhere.example/callback"], "web_origins": ["https://elsewhere.example"]},
        {"post_logout_redirect_uris": ["https://elsewhere.example/"]},
        {"name": "Totally official viewer"},
        {"logo_url": "https://elsewhere.example/logo.png"},
        {"homepage_url": "https://elsewhere.example"},
        {"privacy_policy_url": "https://elsewhere.example/privacy"},
    ],
    ids=["redirect-and-origin", "post-logout", "name", "logo", "homepage", "privacy-policy"],
)
def test_a_material_change_makes_an_approved_app_unverified(dev, keycloak, test_user, change):
    created = _approved_app(dev, test_user, keycloak, approve_scopes=["demo:approved"])
    body = dev.patch(f"/developer/apps/{created['id']}", json=change).json()
    assert (body["status"], body["verified"], body["user_cap"]) == ("unapproved", False, 25)
    assert body["approved_scopes"] == ["demo:approved"]  # recorded, but not in effect until a new review
    client = keycloak.client(created["client_id"])
    assert client["attributes"]["firebim.verified"] == "false"
    assert "demo:approved" not in keycloak.scope_names(client["id"])[1]


def test_a_description_change_keeps_the_approval(dev, keycloak, test_user):
    created = _approved_app(dev, test_user, keycloak, approve_scopes=["demo:approved"])
    body = dev.patch(f"/developer/apps/{created['id']}", json={"description": "Now with dark mode"}).json()
    assert (body["status"], body["verified"]) == ("approved", True)


def test_approval_needs_a_submitted_request(dev, test_user):
    created = _create(dev)
    _as_admin(test_user)
    response = _approve(dev, created, scopes=[])
    assert (response.status_code, response.json()["code"]) == (409, "NOT_PENDING")


def test_a_stale_decision_is_refused(dev, test_user):
    created = _create(dev)
    pending = dev.post(f"/developer/apps/{created['id']}/approval-request", json=APPROVAL_REQUEST).json()
    dev.patch(f"/developer/apps/{created['id']}", json={"redirect_uris": ["https://viewer.example/other"]})
    _as_admin(test_user)
    for response in (_approve(dev, pending, scopes=["demo:approved"]), _reject(dev, pending, "No")):
        assert (response.status_code, response.json()["code"]) == (409, "STALE_REVIEW")
    current = dev.get("/admin/apps", params={"status": "pending"}).json()[0]
    assert _approve(dev, current, scopes=["demo:approved"]).status_code == 200


def test_approval_needs_a_complete_request_and_a_justification_per_scope(dev, test_user, session):
    created = _create(dev)
    pending = dev.post(f"/developer/apps/{created['id']}/approval-request", json=APPROVAL_REQUEST).json()
    row = session.get(OAuthApp, created["id"])
    row.scope_justifications = {}
    session.add(row)
    session.commit()
    _as_admin(test_user)
    response = _approve(dev, pending, scopes=["demo:approved"])
    assert (response.status_code, response.json()["code"]) == (422, "JUSTIFICATION_MISSING")
    row.security_contact = None
    session.add(row)
    session.commit()
    response = _approve(dev, pending, scopes=[])
    assert (response.status_code, response.json()["code"]) == (409, "INCOMPLETE_REQUEST")
    assert "security contact" in response.json()["detail"]


def test_reject_an_unverified_app(dev, test_user):
    created = _create(dev)
    pending = dev.post(f"/developer/apps/{created['id']}/approval-request", json=APPROVAL_REQUEST).json()
    _as_admin(test_user)
    assert _reject(dev, pending, "").status_code == 422
    body = _reject(dev, pending, "Privacy policy missing").json()
    assert body["status"] == "rejected"
    assert _reject(dev, body, "again").status_code == 409


def test_suspend_and_unsuspend_an_app(dev, keycloak, test_user):
    created = _create(dev)
    _as_admin(test_user)
    body = dev.post(f"/admin/apps/{created['id']}/suspend", json={"note": "Abuse report"}).json()
    assert body["status"] == "suspended"
    assert keycloak.client(created["client_id"])["enabled"] is False
    assert _approve(dev, body, scopes=[]).status_code == 409
    as_principal(app, make_principal(test_user))
    assert dev.patch(f"/developer/apps/{created['id']}", json={"name": "x"}).status_code == 409
    _as_admin(test_user)
    body = dev.post(f"/admin/apps/{created['id']}/unsuspend").json()
    assert body["status"] == "unapproved"
    assert keycloak.client(created["client_id"])["enabled"] is True
    assert dev.post(f"/admin/apps/{created['id']}/unsuspend").status_code == 409


# --- service accounts ------------------------------------------------------------------------------------------------


def test_service_account_with_a_client_secret(dev, keycloak, session, test_user):
    response = dev.post(
        "/developer/service-accounts",
        json={"name": "Nightly export", "auth_method": "client_secret", "scopes": ["models:read", "rules:read"]},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    client = keycloak.client(body["client_id"])
    assert body["client_secret"] == keycloak.secrets[client["id"]]
    assert (body["owner_type"], body["owner_id"], body["status"]) == ("user", test_user.id, "active")
    assert client["serviceAccountsEnabled"] is True
    assert client["standardFlowEnabled"] is False
    assert client["publicClient"] is False
    assert client["consentRequired"] is False
    assert client["fullScopeAllowed"] is False
    assert client["clientAuthenticatorType"] == "client-secret"
    assert client["attributes"]["firebim.kind"] == "service-account"
    default, _ = keycloak.scope_names(client["id"])
    assert {"api.firebim.org", "models:read", "rules:read"} <= default
    assert "roles" not in default
    stored = session.exec(select(ServiceAccount)).one()
    assert stored.subject == keycloak.sa_users[client["id"]]["id"]

    rotated = dev.post(f"/developer/service-accounts/{body['id']}/secret").json()["client_secret"]
    assert rotated.startswith("rotated-") and rotated == keycloak.secrets[client["id"]]
    keys = dev.post(f"/developer/service-accounts/{body['id']}/keys", json={"jwks": {"keys": [PUBLIC_JWK]}})
    assert keys.status_code == 409
    assert dev.get("/developer/service-accounts").json()[0]["id"] == body["id"]


def test_service_account_with_a_key_pair(dev, keycloak):
    response = dev.post(
        "/developer/service-accounts",
        json={
            "name": "CI",
            "auth_method": "private_key_jwt",
            "jwks": {"keys": [PUBLIC_JWK]},
            "scopes": ["checks:run"],
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["client_secret"] is None
    assert body["key_ids"] == ["ci-key-1"]
    client = keycloak.client(body["client_id"])
    assert client["clientAuthenticatorType"] == "client-jwt"
    assert client["attributes"]["use.jwks.string"] == "true"
    assert json.loads(client["attributes"]["jwks.string"]) == {"keys": [PUBLIC_JWK]}

    new_key = {**PUBLIC_JWK, "kid": "ci-key-2"}
    updated = dev.post(f"/developer/service-accounts/{body['id']}/keys", json={"jwks": {"keys": [new_key]}}).json()
    assert updated["key_ids"] == ["ci-key-2"]
    assert json.loads(keycloak.client(body["client_id"])["attributes"]["jwks.string"]) == {"keys": [new_key]}
    assert dev.post(f"/developer/service-accounts/{body['id']}/secret").status_code == 409

    assert dev.delete(f"/developer/service-accounts/{body['id']}").status_code == 204
    assert keycloak.clients == {}


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({"auth_method": "private_key_jwt"}, "INVALID_JWKS"),
        ({"auth_method": "private_key_jwt", "jwks": {"keys": [{**PUBLIC_JWK, "d": "secret"}]}}, "INVALID_JWKS"),
        ({"auth_method": "private_key_jwt", "jwks": {"keys": [{"kty": "oct", "k": "c2VjcmV0"}]}}, "INVALID_JWKS"),
        ({"auth_method": "client_secret", "jwks": {"keys": [PUBLIC_JWK]}}, "INVALID_JWKS"),
        ({"auth_method": "client_secret", "scopes": ["demo:approved"]}, "APPROVAL_SCOPE"),
    ],
)
def test_invalid_service_accounts(dev, keycloak, payload, code):
    response = dev.post("/developer/service-accounts", json={"name": "x", **payload})
    assert response.status_code == 422, response.text
    assert response.json()["code"] == code
    assert keycloak.clients == {}


def test_service_account_cannot_have_the_admin_scope(dev, keycloak):
    response = dev.post(
        "/developer/service-accounts", json={"name": "x", "auth_method": "client_secret", "scopes": ["firebim:admin"]}
    )
    assert response.status_code == 403


def test_suspend_a_service_account(dev, keycloak, test_user):
    body = dev.post("/developer/service-accounts", json={"name": "x", "auth_method": "client_secret"}).json()
    _as_admin(test_user)
    assert dev.post(f"/admin/service-accounts/{body['id']}/suspend").json()["status"] == "suspended"
    assert keycloak.client(body["client_id"])["enabled"] is False
    assert dev.post(f"/admin/service-accounts/{body['id']}/unsuspend").json()["status"] == "active"
    assert keycloak.client(body["client_id"])["enabled"] is True


# --- organizations ---------------------------------------------------------------------------------------------------


def test_organization_owned_apps_need_membership_and_the_org_admin_role(dev, keycloak, session, test_user):
    owner = {"type": "organization", "organization_id": "org-acme"}
    keycloak.add_organization("org-acme", "Acme", members=[])
    response = dev.post("/developer/apps", json={**SPA, "owner": owner})
    assert response.status_code == 403
    assert response.json()["code"] == "NOT_ORG_ADMIN"

    session.add(OrganizationAdmin(organization_id="org-acme", user_id=test_user.id))
    session.commit()
    response = dev.post("/developer/apps", json={**SPA, "owner": owner})
    assert response.status_code == 403
    assert response.json()["code"] == "NOT_ORG_MEMBER"

    keycloak.org_members["test-sub"] = {"org-acme"}
    created = _create(dev, owner=owner)
    assert (created["owner_type"], created["owner_id"]) == ("organization", "org-acme")
    assert keycloak.client(created["client_id"])["attributes"]["firebim.owner_type"] == "organization"
    assert [item["id"] for item in dev.get("/developer/apps").json()] == [created["id"]]
    assert dev.get("/developer/organizations").json() == [
        {"id": "org-acme", "name": "Acme", "alias": "acme", "is_org_admin": True}
    ]


def test_organization_service_account_gets_its_own_user_row(dev, keycloak, session, test_user):
    keycloak.add_organization("org-acme", "Acme", members=["test-sub"])
    session.add(OrganizationAdmin(organization_id="org-acme", user_id=test_user.id))
    session.commit()
    response = dev.post(
        "/developer/service-accounts",
        json={
            "name": "Acme CI",
            "auth_method": "client_secret",
            "owner": {"type": "organization", "organization_id": "org-acme"},
        },
    )
    assert response.status_code == 201, response.text
    account = session.exec(select(ServiceAccount)).one()
    user = session.get(User, account.user_id)
    assert user.subject == account.subject
    assert user.username == f"service-account-{account.client_id}"


def test_grant_and_revoke_the_org_admin_role(dev, keycloak, session, test_user):
    member = User(subject="member-sub", username="member", email="m@example.org")
    session.add(member)
    session.commit()
    keycloak.add_organization("org-acme", "Acme", members=["member-sub"])
    path = f"/admin/organizations/org-acme/admins/{member.id}"
    assert dev.put(path).status_code == 403  # not an admin
    _as_admin(test_user)
    assert dev.put(f"/admin/organizations/org-acme/admins/{test_user.id}").status_code == 409  # not a member
    assert dev.put("/admin/organizations/org-none/admins/" + member.id).status_code == 404
    assert dev.put(path).status_code == 204
    assert dev.put(path).status_code == 204  # idempotent
    assert session.exec(select(OrganizationAdmin)).one().granted_by == test_user.id
    assert dev.delete(path).status_code == 204
    assert session.exec(select(OrganizationAdmin)).all() == []


# --- who may use the developer endpoints -----------------------------------------------------------------------------


def test_developer_endpoints_are_first_party_only(dev, test_user):
    as_principal(app, make_principal(test_user, client_id="third-party-app"))
    response = dev.get("/developer/apps")
    assert response.status_code == 403
    assert response.json()["code"] == "FIRST_PARTY_ONLY"


def test_service_accounts_cannot_use_the_developer_endpoints(dev, test_user):
    as_principal(app, make_principal(test_user, kind=PrincipalKind.PERSONAL_SERVICE_ACCOUNT, client_id="firebim-web"))
    assert dev.get("/developer/apps").status_code == 403


def test_developer_endpoints_need_authentication(client):
    from app.auth.jwt import get_current_active_user

    app.dependency_overrides.pop(get_current_active_user, None)
    assert client.get("/developer/apps").status_code == 401


# --- the admin API client itself -------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_admin_token_is_cached_and_refreshed_after_a_401():
    fake = FakeKeycloak()
    admin = fake.admin()
    await admin.list_client_scopes(refresh=True)
    await admin.list_client_scopes(refresh=True)
    assert fake.token_requests == 1
    fake.fail_next = (r"/client-scopes", 401)
    await admin.list_client_scopes(refresh=True)
    assert fake.token_requests == 2  # a 401 fetches a new token once and retries


@pytest.mark.asyncio
async def test_admin_client_scopes_are_cached_briefly():
    fake = FakeKeycloak()
    admin = fake.admin()
    await admin.list_client_scopes()
    await admin.list_client_scopes()
    assert sum(1 for request in fake.requests if request.url.path.endswith("/client-scopes")) == 1


@pytest.mark.asyncio
async def test_unreachable_admin_api_is_unavailable():
    def down(request):
        raise httpx.ConnectError("refused")

    admin = AuthServerAdmin(
        base_url="http://kc/admin/realms/r",
        token_url="http://kc/token",
        client_id="c",
        client_secret="s",
        transport=httpx.MockTransport(down),
    )
    with pytest.raises(AuthServerUnavailable):
        await admin.list_client_scopes()


def test_unconfigured_admin_api_is_503(dev, monkeypatch):
    admin = AuthServerAdmin(base_url="", token_url="", client_id="", client_secret="")
    app.dependency_overrides[get_auth_server_admin] = lambda: admin
    response = dev.get("/developer/scopes")
    assert response.status_code == 503
    assert response.json()["code"] == "AUTH_SERVER_NOT_CONFIGURED"


# --- the registry and Keycloak stay in step -------------------------------------------------------------------------


def test_clearing_an_optional_field_clears_it_on_the_client(dev, keycloak):
    created = _create(
        dev,
        homepage_url="https://viewer.example",
        privacy_policy_url="https://viewer.example/privacy",
        logo_url="https://viewer.example/logo.png",
    )
    client = keycloak.client(created["client_id"])
    assert client["baseUrl"] == "https://viewer.example"
    assert client["attributes"]["policyUri"] == "https://viewer.example/privacy"
    response = dev.patch(
        f"/developer/apps/{created['id']}", json={"homepage_url": None, "privacy_policy_url": "", "logo_url": None}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["homepage_url"], body["privacy_policy_url"], body["logo_url"]) == (None, None, None)
    client = keycloak.client(created["client_id"])
    assert not client.get("baseUrl")
    assert "policyUri" not in client["attributes"] and "logoUri" not in client["attributes"]


@pytest.mark.parametrize("field", ["homepage_url", "privacy_policy_url", "logo_url"])
def test_public_pages_must_use_https_on_create_and_edit(dev, field):
    response = dev.post("/developer/apps", json={**SPA, field: "http://viewer.example/page"})
    assert (response.status_code, response.json()["code"]) == (422, "INVALID_CLIENT_METADATA")
    created = _create(dev)
    response = dev.patch(f"/developer/apps/{created['id']}", json={field: "http://viewer.example/page"})
    assert (response.status_code, response.json()["code"]) == (422, "INVALID_CLIENT_METADATA")


def test_a_failure_between_the_organization_accounts_two_rows_leaves_nothing(
    dev, keycloak, session, test_user, monkeypatch
):
    from app.api import developer

    session.add(OrganizationAdmin(organization_id="org-acme", user_id=test_user.id))
    session.commit()
    keycloak.add_organization("org-acme", "Acme", members=[])
    keycloak.org_members["test-sub"] = {"org-acme"}

    def fails_after_the_user_row(db, account, *, commit=True):
        developer.provision_service_account_user.__wrapped__(db, account, commit=commit)
        raise RuntimeError("the database went away")

    fails_after_the_user_row.__wrapped__ = developer.provision_service_account_user
    monkeypatch.setattr(developer, "provision_service_account_user", fails_after_the_user_row)
    before = set(keycloak.clients)
    response = dev.post(
        "/developer/service-accounts",
        json={
            "name": "CI",
            "auth_method": "client_secret",
            "scopes": ["models:read"],
            "owner": {"type": "organization", "organization_id": "org-acme"},
        },
    )
    assert response.status_code == 500
    session.rollback()
    assert session.exec(select(ServiceAccount)).all() == []
    assert session.exec(select(User).where(User.username.startswith("service-account-"))).all() == []
    assert set(keycloak.clients) == before


SERVER_APP = {
    "name": "Server report",
    "client_type": "confidential",
    "redirect_uris": ["http://localhost:5000/callback", "https://reports.example/callback"],
    "post_logout_redirect_uris": [],
    "scopes": ["models:read"],
}


def test_an_approved_confidential_app_uses_https_only(dev, test_user):
    created = dev.post("/developer/apps", json=SERVER_APP).json()
    pending = dev.post(f"/developer/apps/{created['id']}/approval-request", json=APPROVAL_REQUEST).json()
    _as_admin(test_user)
    refused = _approve(dev, pending, scopes=[])
    assert (refused.status_code, refused.json()["code"]) == (409, "LOOPBACK_REDIRECT")
    assert "http://localhost:5000/callback" in refused.json()["detail"]

    as_principal(app, make_principal(test_user))
    dev.patch(f"/developer/apps/{created['id']}", json={"redirect_uris": ["https://reports.example/callback"]})
    pending = dev.post(f"/developer/apps/{created['id']}/approval-request", json=APPROVAL_REQUEST).json()
    _as_admin(test_user)
    approved = _approve(dev, pending, scopes=[]).json()
    assert approved["verified"] is True

    # Adding a loopback callback back is a material change.
    as_principal(app, make_principal(test_user))
    uris = ["https://reports.example/callback", "http://127.0.0.1:5000/callback"]
    body = dev.patch(f"/developer/apps/{created['id']}", json={"redirect_uris": uris}).json()
    assert (body["status"], body["verified"]) == ("unapproved", False)


def test_a_public_app_keeps_its_loopback_callback_when_approved(dev, test_user):
    native = {**SPA, "redirect_uris": ["http://127.0.0.1:8400/callback"], "web_origins": [], "scopes": ["models:read"]}
    created = dev.post("/developer/apps", json=native).json()
    pending = dev.post(f"/developer/apps/{created['id']}/approval-request", json=APPROVAL_REQUEST).json()
    _as_admin(test_user)
    assert _approve(dev, pending, scopes=[]).status_code == 200
