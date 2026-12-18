"""The sign-in button of /docs: the Swagger UI settings, its security scheme, its client in the realm file, and how
the API treats that client's tokens."""

import importlib.util
from pathlib import Path

from fastapi import Depends, FastAPI

from app.auth.jwt import DOCS_SIGN_IN_SCHEME, docs_sign_in_scheme
from app.main import app, docs_sign_in_settings
from tests.test_principals import _call, keycloak, real_auth, seen  # noqa: F401 (fixtures)

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("provision_for_docs", ROOT / "keycloak" / "provision.py")
provision = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(provision)

REALM_ENV = {
    "FIREBIM_WEB_URL": "https://app.example.test",
    "AUTH_SERVER_ADMIN_CLIENT_SECRET": "secret",
    "SMTP_HOST": "mail.example.test",
    "SMTP_FROM": "noreply@example.test",
}


def test_no_client_id_means_no_sign_in():
    assert docs_sign_in_scheme("", "https://auth.example.test/realms/firebim") is None
    assert docs_sign_in_settings("") == {}
    # The default (and the committed openapi.json) has the pasted token only.
    assert list(app.openapi()["components"]["securitySchemes"]) == ["HTTPBearer"]


def test_swagger_ui_signs_in_with_pkce_as_the_docs_client():
    settings = docs_sign_in_settings("firebim-api-docs")
    assert settings["swagger_ui_init_oauth"] == {
        "clientId": "firebim-api-docs",
        "usePkceWithAuthorizationCodeGrant": True,
        "appName": "FireBIM API",
    }
    assert DOCS_SIGN_IN_SCHEME in settings["description"]


def test_the_scheme_points_at_the_realms_endpoints():
    scheme = docs_sign_in_scheme("firebim-api-docs", "https://auth.example.test/realms/firebim/")
    probe = FastAPI()

    @probe.get("/probe")
    def route(_docs=Depends(scheme)):
        return {}

    schema = probe.openapi()
    flow = schema["components"]["securitySchemes"][DOCS_SIGN_IN_SCHEME]["flows"]["authorizationCode"]
    assert flow["authorizationUrl"] == "https://auth.example.test/realms/firebim/protocol/openid-connect/auth"
    assert flow["tokenUrl"] == "https://auth.example.test/realms/firebim/protocol/openid-connect/token"
    assert schema["paths"]["/probe"]["get"]["security"] == [{DOCS_SIGN_IN_SCHEME: []}]


def _realm(**env):
    return provision.load([ROOT / "keycloak" / "realm.yaml"], {**REALM_ENV, **env})


def _permission_names(realm):
    return [permission["name"] for permission in realm["admin_permissions"]["permissions"]]


def test_the_realm_has_the_docs_client_only_with_an_api_url():
    realm = _realm()
    assert "firebim-api-docs" not in [client["clientId"] for client in realm["clients"]]
    assert "api-not-manage-docs-client" not in _permission_names(realm)

    realm = _realm(FIREBIM_API_URL="https://api.example.test")
    client = next(client for client in realm["clients"] if client["clientId"] == "firebim-api-docs")
    assert "when" not in client
    assert client["redirectUris"] == ["https://api.example.test/docs/oauth2-redirect"]
    assert client["webOrigins"] == ["https://api.example.test"]
    assert client["publicClient"] is True and client["directAccessGrantsEnabled"] is False
    assert client["attributes"]["pkce.code.challenge.method"] == "S256"
    assert "dpop.bound.access.tokens" not in client["attributes"]
    # Not first-party: none of the official client's extra scopes, no cached logins.
    scopes = set(client["defaultClientScopes"]) | set(client["optionalClientScopes"])
    assert not scopes & {"firebim:admin", "groups", "offline_access", "demo:approved", "organization"}
    assert "api.firebim.org" in scopes
    assert "api-not-manage-docs-client" in _permission_names(realm)


def test_docs_client_tokens_need_no_registration(real_auth, seen, monkeypatch):  # noqa: F811
    monkeypatch.setattr("app.core.config.settings.API_DOCS_CLIENT_ID", "firebim-api-docs")
    response = _call(real_auth, azp="firebim-api-docs")
    assert response.status_code == 200, response.text
    principal = seen["principal"]
    assert principal.client_id == "firebim-api-docs"
    assert principal.app_id is None


def test_docs_client_tokens_are_refused_while_the_sign_in_is_off(real_auth, seen):  # noqa: F811
    response = _call(real_auth, azp="firebim-api-docs")
    assert response.status_code == 403
    assert response.json()["code"] == "UNREGISTERED_CLIENT"
