"""Scope enforcement on the API routes (app/auth/scopes.py)."""

import pytest
from fastapi import HTTPException
from fastapi.routing import APIRoute

from app.api import checks, graphs, ids, lexicon, models, ontologies, rulebuilder, rules
from app.auth.admin import require_admin
from app.auth.jwt import get_current_active_user
from app.auth.scopes import ScopePolicy
from app.main import app
from tests.auth_helpers import as_principal, make_principal


def _with_scopes(test_user, *scopes):
    as_principal(app, make_principal(test_user, scopes=set(scopes)))


@pytest.mark.parametrize(
    ("method", "path", "needed", "other"),
    [
        ("GET", "/ifc-models", "models:read", "models:write"),
        ("POST", "/ifc-models", "models:write", "models:read"),
        ("DELETE", "/ifc-models/m1", "models:write", "models:read"),
        ("GET", "/ids-files", "models:read", "rules:read"),
        ("POST", "/ids-files", "models:write", "models:read"),
        ("GET", "/rules/list", "rules:read", "models:read"),
        ("POST", "/rules/publish", "rules:write", "rules:read"),
        ("POST", "/rules/delete", "rules:write", "rules:read"),
        ("GET", "/rulebuilder/workspaces", "rules:read", "models:read"),
        ("POST", "/rulebuilder/workspaces", "rules:write", "rules:read"),
        ("GET", "/graphs", "rules:read", "models:read"),
        ("POST", "/graphs/publish", "rules:write", "rules:read"),
        ("POST", "/checks/run", "checks:run", "rules:read"),
        ("POST", "/ontologies/publish", "ontologies:write", "ontologies:read"),
        ("GET", "/ontologies/candidates/dictionaries", "ontologies:read", "models:read"),
        ("POST", "/lexicon/mappings", "ontologies:write", "ontologies:read"),
        ("GET", "/lexicon/mappings", "ontologies:read", "models:read"),
    ],
)
def test_route_needs_its_scope(client, test_user, method, path, needed, other):
    _with_scopes(test_user, other)
    response = client.request(method, path, json={})
    assert response.status_code == 403, response.text
    assert response.json() == {"detail": f"This token lacks the {needed} scope", "code": "INSUFFICIENT_SCOPE"}
    assert response.headers["www-authenticate"] == f'Bearer error="insufficient_scope", scope="{needed}"'

    _with_scopes(test_user, needed)
    assert client.request(method, path, json={}).status_code != 403


@pytest.mark.parametrize(
    "path",
    [
        "/rules/validate",
        "/rules/compile",
        "/rules/fetch",
        "/rules/terms/aggregate",
        "/graphs/extract-schema",
        "/ontologies/sync/preview",
        "/lexicon/mappings/evaluate",
    ],
)
def test_read_only_posts_need_only_the_read_scope(client, test_user, path, monkeypatch):
    def no_network(request):
        raise HTTPException(status_code=418)

    monkeypatch.setattr(ontologies, "_run_sync", no_network)  # the preview would fetch the public registry
    scope = {
        "rules": "rules:read",
        "graphs": "rules:read",
        "ontologies": "ontologies:read",
        "lexicon": "ontologies:read",
    }
    _with_scopes(test_user, scope[path.split("/")[1]])
    assert client.post(path, json={}).status_code != 403


@pytest.mark.parametrize(
    "path", ["/ontologies", "/ontologies/sync/source", "/lexicon/health", "/rules/health", "/graphs/health"]
)
def test_public_routes_need_no_token(client, path, monkeypatch):
    monkeypatch.setattr(graphs.repo, "health", lambda: True)
    app.dependency_overrides.pop(get_current_active_user, None)
    assert client.get(path).status_code not in (401, 403)


def test_scope_policy_classification():
    policy = ScopePolicy("r", "w", read_only=[("post", "/x/search")])
    assert policy.scope_for("GET", "/x") == "r"
    assert policy.scope_for("HEAD", "/x") == "r"
    assert policy.scope_for("POST", "/x/search") == "r"
    assert policy.scope_for("POST", "/x") == "w"
    assert policy.scope_for("PUT", "/x/search") == "w"
    assert policy.scope_for("DELETE", "/x") == "w"


def _calls(dependant):
    yield dependant.call
    for dependency in dependant.dependencies:
        yield from _calls(dependency)


# Authenticated routes that check something other than an API scope.
_NOT_SCOPED = ("/users/me", "/admin/", "/developer/")


def test_every_authenticated_api_route_has_a_scope_policy():
    """A new route on a scoped router must not silently skip its router's scope."""
    unscoped = []
    for route in app.routes:
        if not isinstance(route, APIRoute) or route.path.startswith(_NOT_SCOPED) or route.path == "/users/me":
            continue
        calls = list(_calls(route.dependant))
        if get_current_active_user not in calls:
            continue
        if not any(isinstance(call, ScopePolicy) for call in calls) and require_admin not in calls:
            unscoped.append((sorted(route.methods), route.path))
    assert unscoped == []


def test_policies_cover_the_contract_scopes():
    assert (models.scope_policy.read, models.scope_policy.write) == ("models:read", "models:write")
    assert (ids.scope_policy.read, ids.scope_policy.write) == ("models:read", "models:write")
    for module in (rules, rulebuilder, graphs):
        assert (module.scope_policy.read, module.scope_policy.write) == ("rules:read", "rules:write")
    assert (checks.scope_policy.read, checks.scope_policy.write) == ("checks:run", "checks:run")
    for module in (ontologies, lexicon):
        assert (module.scope_policy.read, module.scope_policy.write) == ("ontologies:read", "ontologies:write")
