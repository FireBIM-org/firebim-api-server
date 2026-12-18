"""An in-memory stand-in for the parts of Keycloak's Admin REST API that app/auth/authz_server_admin.py calls.

It is served through httpx.MockTransport, so tests exercise the real admin client (token caching, paths, bodies)."""

from __future__ import annotations

import copy
import json
import re
import uuid
from typing import Any
from urllib.parse import parse_qs

import httpx

from app.auth.authz_server_admin import AuthServerAdmin

BASE = "http://keycloak.test/admin/realms/firebim"
TOKEN_URL = "http://keycloak.test/realms/firebim/protocol/openid-connect/token"

SCOPES = [
    ("models:read", "open"),
    ("models:write", "open"),
    ("rules:read", "open"),
    ("rules:write", "open"),
    ("checks:run", "open"),
    ("ontologies:read", "open"),
    ("ontologies:write", "open"),
    ("demo:approved", "approval"),
    ("firebim:admin", "first-party"),
    ("api.firebim.org", None),
    ("basic", None),
    ("profile", None),
    ("email", None),
    ("offline_access", None),
    ("organization", None),
    ("roles", None),
]
# "roles" as in a realm whose defaults still include it; the API removes it from the clients it creates.
REALM_DEFAULT_SCOPES = ["basic", "profile", "email", "roles"]
REALM_OPTIONAL_SCOPES = ["offline_access", "organization"]


class FakeKeycloak:
    def __init__(self) -> None:
        self.scopes = {}
        for name, tier in SCOPES:
            attributes = {"firebim.tier": tier, "consent.screen.text": f"Consent text of {name}"} if tier else {}
            scope_id = f"scope-{name}"
            self.scopes[scope_id] = {
                "id": scope_id,
                "name": name,
                "description": f"{name} scope",
                "attributes": attributes,
            }
        self.clients: dict[str, dict[str, Any]] = {}
        self.default_scopes: dict[str, set[str]] = {}
        self.optional_scopes: dict[str, set[str]] = {}
        self.secrets: dict[str, str] = {}
        self.sa_users: dict[str, dict[str, Any]] = {}
        self.users: dict[str, dict[str, Any]] = {}
        # The secretData of credentials imported with POST /users, by user id (tests only; Keycloak never shows it).
        self.imported_secrets: dict[str, list[Any]] = {}
        self.groups: dict[str, dict[str, Any]] = {"group-admins": {"id": "group-admins", "name": "firebim-admins"}}
        self.group_members: dict[str, set[str]] = {}
        self.organizations: dict[str, dict[str, Any]] = {}
        self.org_members: dict[str, set[str]] = {}
        # user id -> UserConsentRepresentation list
        self.consents: dict[str, list[dict[str, Any]]] = {}
        # user id -> CredentialRepresentation list
        self.credentials: dict[str, list[dict[str, Any]]] = {}
        self.token_requests = 0
        self.requests: list[httpx.Request] = []
        self.fail_next: tuple[str, int] | None = None  # (path regex, status)

    # --- test setup helpers ---

    def add_organization(self, org_id: str, name: str, members: list[str], domains: list[dict] | None = None) -> None:
        self.organizations[org_id] = {
            "id": org_id,
            "name": name,
            "alias": name.lower(),
            "enabled": True,
            "domains": domains or [],
        }
        for member in members:
            self.org_members.setdefault(member, set()).add(org_id)

    def add_user(
        self,
        username: str,
        email: str | None = None,
        user_id: str | None = None,
        *,
        password: bool = False,
        email_verified: bool = True,
        manageable: bool = True,
    ) -> str:
        user_id = user_id or str(uuid.uuid4())
        self.users[user_id] = {
            "id": user_id,
            "username": username,
            "email": email,
            "emailVerified": email_verified,
            "enabled": True,
            "access": {"manage": manageable},
        }
        if password:
            self.credentials[user_id] = [{"id": f"password-{user_id}", "type": "password"}]
        return user_id

    def add_client(self, client_id: str, **fields) -> str:
        client_uuid = str(uuid.uuid4())
        self.clients[client_uuid] = {"id": client_uuid, "clientId": client_id, "attributes": {}, **fields}
        self.default_scopes[client_uuid] = set(REALM_DEFAULT_SCOPES)
        self.optional_scopes[client_uuid] = set(REALM_OPTIONAL_SCOPES)
        if fields.get("serviceAccountsEnabled"):
            self._service_account_user(client_uuid, client_id)
        if not fields.get("publicClient"):
            self.secrets[client_uuid] = f"secret-{uuid.uuid4().hex[:8]}"
        return client_uuid

    def client(self, client_id: str) -> dict[str, Any]:
        return next(client for client in self.clients.values() if client["clientId"] == client_id)

    def scope_names(self, client_uuid: str) -> tuple[set[str], set[str]]:
        return self.default_scopes[client_uuid], self.optional_scopes[client_uuid]

    def admin(self) -> AuthServerAdmin:
        return AuthServerAdmin(
            base_url=BASE,
            token_url=TOKEN_URL,
            client_id="firebim-api-admin",
            client_secret="admin-secret",
            transport=httpx.MockTransport(self.handle),
        )

    # --- request handling ---

    def _service_account_user(self, client_uuid: str, client_id: str) -> None:
        user_id = str(uuid.uuid4())
        self.sa_users[client_uuid] = {"id": user_id, "username": f"service-account-{client_id}", "enabled": True}

    def _scope_list(self, names: set[str]) -> list[dict[str, Any]]:
        return [scope for scope in self.scopes.values() if scope["name"] in names]

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url).split("?")[0]
        if url == TOKEN_URL:
            assert parse_qs(request.content.decode())["scope"] == ["kc-admin-api"]  # required by the 26.8 Admin API
            self.token_requests += 1
            return httpx.Response(200, json={"access_token": f"admin-token-{self.token_requests}", "expires_in": 300})
        assert request.headers["authorization"].startswith("Bearer admin-token-")
        path = url[len(BASE) :]
        if self.fail_next and re.fullmatch(self.fail_next[0], path):
            status, self.fail_next = self.fail_next[1], None
            return httpx.Response(status, json={"errorMessage": "injected failure"})
        query = {key: values[0] for key, values in parse_qs(request.url.query.decode()).items()}
        body = json.loads(request.content) if request.content else None
        method = request.method

        if path == "/client-scopes" and method == "GET":
            return httpx.Response(200, json=list(self.scopes.values()))
        if path == "/clients" and method == "POST":
            if any(client["clientId"] == body["clientId"] for client in self.clients.values()):
                return httpx.Response(409, json={"errorMessage": "Client already exists"})
            client_uuid = str(uuid.uuid4())
            self.clients[client_uuid] = {**copy.deepcopy(body), "id": client_uuid}
            self.default_scopes[client_uuid] = set(REALM_DEFAULT_SCOPES)
            self.optional_scopes[client_uuid] = set(REALM_OPTIONAL_SCOPES)
            if body.get("serviceAccountsEnabled"):
                self._service_account_user(client_uuid, body["clientId"])
            if not body.get("publicClient"):
                self.secrets[client_uuid] = f"secret-{uuid.uuid4().hex[:8]}"
            return httpx.Response(201, headers={"Location": f"{BASE}/clients/{client_uuid}"})
        if path == "/clients" and method == "GET":
            return httpx.Response(
                200, json=[c for c in self.clients.values() if c["clientId"] == query.get("clientId")]
            )
        match = re.fullmatch(r"/clients/([^/]+)(/.*)?", path)
        if match:
            client_uuid, rest = match.group(1), match.group(2) or ""
            if client_uuid not in self.clients:
                return httpx.Response(404, json={"error": "Could not find client"})
            if rest == "" and method == "GET":
                return httpx.Response(200, json=self.clients[client_uuid])
            if rest == "" and method == "PUT":
                self.clients[client_uuid] = {**copy.deepcopy(body), "id": client_uuid}
                return httpx.Response(204)
            if rest == "" and method == "DELETE":
                del self.clients[client_uuid]
                return httpx.Response(204)
            scope_match = re.fullmatch(r"/(default|optional)-client-scopes(?:/([^/]+))?", rest)
            if scope_match:
                store = self.default_scopes if scope_match.group(1) == "default" else self.optional_scopes
                if method == "GET":
                    return httpx.Response(200, json=self._scope_list(store[client_uuid]))
                name = self.scopes[scope_match.group(2)]["name"]
                if method == "PUT":
                    store[client_uuid].add(name)
                else:
                    store[client_uuid].discard(name)
                return httpx.Response(204)
            if rest == "/client-secret":
                if method == "POST":
                    self.secrets[client_uuid] = f"rotated-{uuid.uuid4().hex[:8]}"
                return httpx.Response(200, json={"type": "secret", "value": self.secrets[client_uuid]})
            if rest == "/service-account-user":
                user = self.sa_users.get(client_uuid)
                return httpx.Response(200, json=user) if user else httpx.Response(404)
        match = re.fullmatch(r"/organizations/members/([^/]+)/organizations", path)
        if match:
            ids = self.org_members.get(match.group(1), set())
            return httpx.Response(200, json=[self.organizations[org_id] for org_id in sorted(ids)])
        match = re.fullmatch(r"/organizations/([^/]+)/members", path)
        if match and method == "POST":
            self.org_members.setdefault(body, set()).add(match.group(1))
            return httpx.Response(201)
        match = re.fullmatch(r"/organizations/([^/]+)", path)
        if match:
            org = self.organizations.get(match.group(1))
            return httpx.Response(200, json=org) if org else httpx.Response(404)
        if path == "/users" and method == "GET" and query.get("email", "").startswith("@"):
            # Keycloak matches a non-exact email as a substring.
            matching = [u for u in self.users.values() if query["email"].lower() in (u.get("email") or "").lower()]
            first, page_size = int(query.get("first", 0)), int(query.get("max", 100))
            return httpx.Response(200, json=matching[first : first + page_size])
        if path == "/users" and method == "GET":
            if "email" in query:
                wanted = query["email"].lower()
                return httpx.Response(
                    200, json=[u for u in self.users.values() if (u.get("email") or "").lower() == wanted]
                )
            wanted = query.get("username", "").lower()
            return httpx.Response(200, json=[u for u in self.users.values() if u["username"].lower() == wanted])
        if path == "/users" and method == "POST":
            if any(u["username"].lower() == body["username"].lower() for u in self.users.values()):
                return httpx.Response(409, json={"errorMessage": "User exists with same username"})
            user_id = str(uuid.uuid4())
            credentials = body.pop("credentials", None) or []
            self.users[user_id] = {**body, "id": user_id}
            # Like Keycloak: the stored credential's metadata is readable, its secret part is not.
            self.credentials[user_id] = [
                {"id": f"{c['type']}-{user_id}", "type": c["type"], "credentialData": c.get("credentialData")}
                for c in credentials
            ]
            self.imported_secrets[user_id] = [c.get("secretData") for c in credentials]
            return httpx.Response(201, headers={"Location": f"{BASE}/users/{user_id}"})
        match = re.fullmatch(r"/users/([^/]+)/credentials(?:/([^/]+))?", path)
        if match:
            user_id = match.group(1)
            if not self.users[user_id].get("access", {}).get("manage", True) and method == "DELETE":
                return httpx.Response(403, json={"error": "HTTP 403 Forbidden"})
            credentials = self.credentials.setdefault(user_id, [])
            if method == "GET":
                return httpx.Response(200, json=credentials)
            self.credentials[user_id] = [c for c in credentials if c["id"] != match.group(2)]
            return httpx.Response(204)
        match = re.fullmatch(r"/users/([^/]+)/consents(?:/([^/]+))?", path)
        if match:
            consents = self.consents.setdefault(match.group(1), [])
            if method == "GET":
                return httpx.Response(200, json=consents)
            if not self.users.get(match.group(1), {}).get("access", {}).get("manage", True):
                return httpx.Response(403, json={"error": "HTTP 403 Forbidden"})
            remaining = [consent for consent in consents if consent["clientId"] != match.group(2)]
            if len(remaining) == len(consents):
                return httpx.Response(404, json={"error": "Consent nor offline token not found"})
            self.consents[match.group(1)] = remaining
            return httpx.Response(204)
        match = re.fullmatch(r"/users/([^/]+)/groups/([^/]+)", path)
        if match and method == "PUT":
            self.group_members.setdefault(match.group(2), set()).add(match.group(1))
            return httpx.Response(204)
        match = re.fullmatch(r"/users/([^/]+)", path)
        if match and method == "GET":
            user = self.users.get(match.group(1))
            return httpx.Response(200, json=user) if user else httpx.Response(404)
        if match and method == "PUT":
            if not self.users.get(match.group(1), {}).get("access", {}).get("manage", True):
                return httpx.Response(403, json={"error": "HTTP 403 Forbidden"})
            self.users[match.group(1)] = {**copy.deepcopy(body), "id": match.group(1)}
            return httpx.Response(204)
        if path == "/groups" and method == "GET":
            return httpx.Response(200, json=[g for g in self.groups.values() if g["name"] == query.get("search")])
        return httpx.Response(501, json={"error": f"fake does not implement {method} {path}"})
