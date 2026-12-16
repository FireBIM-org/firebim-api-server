"""CORS for the configured origins and for registered third-party frontends (app/core/cors.py)."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core import cors
from app.core.cors import RegisteredOriginsCORSMiddleware
from app.main import app as main_app
from app.models.models import OAuthApp

OFFICIAL = "https://app.firebim.example"
THIRD_PARTY = "https://viewer.example"


class Loader:
    def __init__(self, origins=(), error: Exception | None = None):
        self.origins = set(origins)
        self.error = error
        self.calls = 0

    def __call__(self):
        self.calls += 1
        if self.error:
            raise self.error
        return set(self.origins)


def _client(loader, now=None):
    api = FastAPI()

    @api.get("/items")
    def items():
        return {"ok": True}

    clock = (lambda: now[0]) if now else None
    kwargs = {"static_origins": [OFFICIAL + "/"], "loader": loader}
    if clock:
        kwargs["clock"] = clock
    api.add_middleware(RegisteredOriginsCORSMiddleware, **kwargs)
    return TestClient(api)


def _preflight(client, origin, headers="authorization, dpop"):
    return client.options(
        "/items",
        headers={"Origin": origin, "Access-Control-Request-Method": "GET", "Access-Control-Request-Headers": headers},
    )


def test_configured_origin_keeps_credentials_and_needs_no_lookup():
    loader = Loader()
    client = _client(loader)
    response = client.get("/items", headers={"Origin": OFFICIAL})
    assert response.headers["access-control-allow-origin"] == OFFICIAL
    assert response.headers["access-control-allow-credentials"] == "true"
    assert loader.calls == 0


def test_registered_origin_gets_cors_without_credentials():
    client = _client(Loader([THIRD_PARTY]))
    response = client.get("/items", headers={"Origin": THIRD_PARTY})
    assert response.headers["access-control-allow-origin"] == THIRD_PARTY
    assert "access-control-allow-credentials" not in response.headers
    assert "Origin" in response.headers["vary"]
    assert "WWW-Authenticate" in response.headers["access-control-expose-headers"]


def test_registered_origin_preflight_allows_the_dpop_header():
    client = _client(Loader([THIRD_PARTY]))
    response = _preflight(client, THIRD_PARTY)
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == THIRD_PARTY
    assert "dpop" in response.headers["access-control-allow-headers"].lower()
    assert "access-control-allow-credentials" not in response.headers
    assert _preflight(client, OFFICIAL).headers["access-control-allow-credentials"] == "true"


def test_unknown_origin_gets_no_cors():
    client = _client(Loader([THIRD_PARTY]))
    assert "access-control-allow-origin" not in client.get("/items", headers={"Origin": "https://evil.example"}).headers
    assert _preflight(client, "https://evil.example").status_code == 400


def test_registered_origins_are_cached_and_reread():
    now = [0.0]
    loader = Loader([THIRD_PARTY])
    client = _client(loader, now)
    for _ in range(3):
        client.get("/items", headers={"Origin": "https://evil.example"})
    assert loader.calls == 1
    loader.origins = set()  # the app was suspended
    assert (
        client.get("/items", headers={"Origin": THIRD_PARTY}).headers.get("access-control-allow-origin") == THIRD_PARTY
    )
    now[0] += cors.REGISTERED_ORIGINS_TTL_SECONDS + 1
    assert "access-control-allow-origin" not in client.get("/items", headers={"Origin": THIRD_PARTY}).headers
    assert loader.calls == 2


def test_failed_lookup_keeps_the_last_known_origins():
    now = [0.0]
    loader = Loader([THIRD_PARTY])
    client = _client(loader, now)
    client.get("/items", headers={"Origin": THIRD_PARTY})
    loader.error = RuntimeError("database down")
    now[0] += cors.REGISTERED_ORIGINS_TTL_SECONDS + 1
    assert client.get("/items", headers={"Origin": THIRD_PARTY}).headers["access-control-allow-origin"] == THIRD_PARTY


@pytest.mark.parametrize(("status", "allowed"), [("unapproved", True), ("approved", True), ("suspended", False)])
def test_origins_come_from_registered_apps_that_are_not_suspended(client, session, status, allowed):
    session.add(
        OAuthApp(
            client_id=f"app-{status}",
            name="x",
            client_type="public",
            status=status,
            owner_type="user",
            owner_id="u",
            web_origins=[THIRD_PARTY],
        )
    )
    session.commit()
    assert (THIRD_PARTY in cors.load_registered_origins()) is allowed


def test_the_app_uses_the_registered_origins_middleware():
    assert any(middleware.cls is RegisteredOriginsCORSMiddleware for middleware in main_app.user_middleware)
