# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx>=0.28", "pyyaml>=6"]
# ///
"""Apply the realm definition to Keycloak through its Admin REST API. Idempotent: run it again after every change.

    uv run keycloak/provision.py keycloak/realm.yaml [keycloak/local.yaml ...]
    uv run keycloak/provision.py --check keycloak/realm.yaml

Later files add to earlier ones: their mappings are merged and their lists appended. ``${NAME}`` is replaced by a
required environment variable and ``${NAME:-default}`` by an optional one; a list item with ``when: NAME`` is applied
only when NAME is set and not empty.

Creates or updates the realm settings, client scopes, groups, the realm's default client scopes, clients (with their
scopes and service-account roles), the "full scope allowed" switch of built-in clients, authentication flows,
fine-grained admin permissions, client policies, identity providers, users and organizations. Anything the files do
not name is left alone, except fine-grained admin permissions and client policies, which the files own completely, and
company identity providers: every provider linked to an organization of the live realm, also one set up by hand in the
admin console, is restricted to its organizations' verified email domains, and the run fails for an enabled one that
cannot be (protect_company_providers).

Every run also puts the identity provider of the sign-in into every client's access tokens (claim idp, in the built-in
client scope basic; protect_sign_in_provider_claim), which the API's company sign-in age limit relies on.

``--check`` changes nothing and exits non-zero when a provider linked to an organization is not restricted or the idp
claim is not set up, so it can run on a schedule against staging and production.

Connection, from the environment:

- KC_URL: Keycloak's base URL as this script reaches it, e.g. http://keycloak:8080
- KC_ADMIN_USER and KC_ADMIN_PASSWORD: an administrator of the master realm; or KC_ADMIN_CLIENT_ID and
  KC_ADMIN_CLIENT_SECRET for a master-realm admin service account
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import yaml

PLACEHOLDER = re.compile(r"\$\{(\w+)(?::-([^${}]*))?\}")
FALLBACK_BROWSER_FLOW = "browser"
FALLBACK_FIRST_BROKER_LOGIN_FLOW = "first broker login"
PAGE_SIZE = 100
COMPANY_FIRST_LOGIN_FLOW = "firebim company first login"
CONFIGURE_TOTP = "CONFIGURE_TOTP"


class ProvisioningError(SystemExit):
    pass


# --- configuration ----------------------------------------------------------------------------------------------------


def merge(base: Any, addition: Any) -> Any:
    if isinstance(base, dict) and isinstance(addition, dict):
        return {**base, **{key: merge(base[key], value) if key in base else value for key, value in addition.items()}}
    if isinstance(base, list) and isinstance(addition, list):
        return base + addition
    return addition


def substitute(value: Any, env: dict[str, str]) -> Any:
    if isinstance(value, str):

        def replace(match: re.Match[str]) -> str:
            name, default = match.group(1), match.group(2)
            if env.get(name):
                return env[name]
            if default is not None:
                return default
            raise ProvisioningError(f"environment variable {name} is required")

        previous = None
        while previous != value:
            previous, value = value, PLACEHOLDER.sub(replace, value)
        return value
    if isinstance(value, list):
        return [substitute(item, env) for item in value if applies(item, env)]
    if isinstance(value, dict):
        return {key: substitute(item, env) for key, item in value.items() if key != "when"}
    return value


def applies(item: Any, env: dict[str, str]) -> bool:
    """False for a list item with ``when: NAME`` while NAME is unset or empty."""
    return not isinstance(item, dict) or "when" not in item or bool(env.get(item["when"]))


def load(paths: list[Path], env: dict[str, str]) -> dict[str, Any]:
    config: dict[str, Any] = {}
    for path in paths:
        config = merge(config, yaml.safe_load(path.read_text(encoding="utf-8")) or {})
    return substitute(config, env)


# --- Admin REST API ---------------------------------------------------------------------------------------------------


class Admin:
    def __init__(self, base_url: str, env: dict[str, str]) -> None:
        self.base_url = base_url.rstrip("/")
        self.env = env
        self.http = httpx.Client(timeout=60)
        self._token = ""
        self._expires_at = 0.0

    def _headers(self) -> dict[str, str]:
        if time.time() > self._expires_at - 20:
            if self.env.get("KC_ADMIN_CLIENT_ID"):
                data = {
                    "grant_type": "client_credentials",
                    "client_id": self.env["KC_ADMIN_CLIENT_ID"],
                    "client_secret": self.env["KC_ADMIN_CLIENT_SECRET"],
                }
            else:
                data = {
                    "grant_type": "password",
                    "client_id": "admin-cli",
                    "username": self.env["KC_ADMIN_USER"],
                    "password": self.env["KC_ADMIN_PASSWORD"],
                }
            response = self.http.post(f"{self.base_url}/realms/master/protocol/openid-connect/token", data=data)
            if response.status_code != 200:
                raise ProvisioningError(f"admin sign-in failed: {response.status_code} {response.text[:300]}")
            body = response.json()
            self._token = body["access_token"]
            self._expires_at = time.time() + body["expires_in"]
        return {"Authorization": f"Bearer {self._token}"}

    def call(self, method: str, path: str, ok: tuple[int, ...] = (200, 201, 204), **kwargs: Any) -> httpx.Response:
        headers = {**self._headers(), **kwargs.pop("headers", {})}
        response = self.http.request(method, f"{self.base_url}/admin/realms{path}", headers=headers, **kwargs)
        if response.status_code not in ok:
            raise ProvisioningError(f"{method} {path}: {response.status_code} {response.text[:800]}")
        return response

    def get(self, path: str, **kwargs: Any) -> Any:
        return self.call("GET", path, **kwargs).json()


def log(message: str) -> None:
    print(f"  {message}", flush=True)


def q(value: str) -> str:
    return quote(value, safe="")


# --- realm, scopes, groups --------------------------------------------------------------------------------------------


def ensure_realm(kc: Admin, spec: dict[str, Any]) -> str:
    name = spec["realm"]
    if kc.call("GET", f"/{name}", ok=(200, 404)).status_code == 404:
        kc.call("POST", "", json={"realm": name, "enabled": True})
        log(f"realm {name} created")
    current = kc.get(f"/{name}")
    kc.call(
        "PUT", f"/{name}", json={**spec, "attributes": {**current.get("attributes", {}), **spec.get("attributes", {})}}
    )
    log(f"realm {name} settings applied")
    return name


def scopes_by_name(kc: Admin, realm: str) -> dict[str, dict[str, Any]]:
    return {scope["name"]: scope for scope in kc.get(f"/{realm}/client-scopes")}


def ensure_client_scopes(kc: Admin, realm: str, specs: list[dict[str, Any]]) -> None:
    existing = scopes_by_name(kc, realm)
    for spec in specs:
        attributes = {
            "display.on.consent.screen": "true",
            "include.in.token.scope": "true",
            **spec.get("attributes", {}),
        }
        if "consent" in spec:
            attributes["consent.screen.text"] = spec["consent"]
        if "tier" in spec:
            attributes["firebim.tier"] = spec["tier"]
        representation = {
            "name": spec["name"],
            "description": spec.get("description", ""),
            "protocol": "openid-connect",
            "attributes": attributes,
        }
        if spec["name"] in existing:
            scope_id = existing[spec["name"]]["id"]
            kc.call("PUT", f"/{realm}/client-scopes/{scope_id}", json={**representation, "id": scope_id})
        else:
            kc.call("POST", f"/{realm}/client-scopes", json=representation)
            scope_id = scopes_by_name(kc, realm)[spec["name"]]["id"]
        mappers_path = f"/{realm}/client-scopes/{scope_id}/protocol-mappers/models"
        mappers = {mapper["name"]: mapper for mapper in kc.get(mappers_path)}
        for mapper in spec.get("mappers", []):
            mapper_representation = {"protocol": "openid-connect", **mapper}
            if mapper["name"] in mappers:
                mapper_id = mappers[mapper["name"]]["id"]
                kc.call("PUT", f"{mappers_path}/{mapper_id}", json={**mapper_representation, "id": mapper_id})
            else:
                kc.call("POST", mappers_path, json=mapper_representation)
    log(f"{len(specs)} client scopes applied")


def groups_by_name(kc: Admin, realm: str) -> dict[str, str]:
    groups = kc.get(f"/{realm}/groups", params={"briefRepresentation": "true", "max": 1000})
    return {group["name"]: group["id"] for group in groups}


def ensure_groups(kc: Admin, realm: str, names: list[str]) -> dict[str, str]:
    existing = groups_by_name(kc, realm)
    for name in names:
        if name not in existing:
            kc.call("POST", f"/{realm}/groups", json={"name": name})
    log(f"groups {', '.join(names)} present")
    return groups_by_name(kc, realm)


def ensure_realm_default_scopes(kc: Admin, realm: str, spec: dict[str, list[str]]) -> None:
    scopes = scopes_by_name(kc, realm)
    for kind in ("optional", "default"):
        path = f"/{realm}/default-{kind}-client-scopes"
        current = {scope["name"]: scope["id"] for scope in kc.get(path)}
        for name, scope_id in current.items():
            if name not in spec[kind]:
                kc.call("DELETE", f"{path}/{scope_id}")
        for name in spec[kind]:
            if name not in current:
                kc.call("PUT", f"{path}/{scopes[name]['id']}")
    log("realm default client scopes applied")


# --- clients ----------------------------------------------------------------------------------------------------------


def find_client(kc: Admin, realm: str, client_id: str) -> dict[str, Any] | None:
    found = [c for c in kc.get(f"/{realm}/clients", params={"clientId": client_id}) if c["clientId"] == client_id]
    return found[0] if found else None


def sync_client_scopes(
    kc: Admin, realm: str, client_uuid: str, kind: str, wanted: list[str], scopes: dict[str, Any]
) -> None:
    path = f"/{realm}/clients/{client_uuid}/{kind}-client-scopes"
    current = {scope["name"]: scope["id"] for scope in kc.get(path)}
    for name, scope_id in current.items():
        if name not in wanted:
            kc.call("DELETE", f"{path}/{scope_id}")
    for name in wanted:
        if name not in current:
            if name not in scopes:
                raise ProvisioningError(f"unknown client scope {name}")
            kc.call("PUT", f"{path}/{scopes[name]['id']}")


def sync_role_list(kc: Admin, path: str, wanted: list[dict[str, Any]]) -> None:
    """Make the client roles at ``path`` (a role mapping or scope mapping endpoint) exactly ``wanted``."""
    current = kc.get(path)
    wanted_names = {role["name"] for role in wanted}
    extra = [role for role in current if role["name"] not in wanted_names]
    if extra:
        kc.call("DELETE", path, json=extra)
    current_names = {role["name"] for role in current}
    missing = [role for role in wanted if role["name"] not in current_names]
    if missing:
        kc.call("POST", path, json=missing)


def ensure_clients(kc: Admin, realm: str, specs: list[dict[str, Any]]) -> None:
    scopes = scopes_by_name(kc, realm)
    for spec in specs:
        spec = dict(spec)
        default_scopes = spec.pop("defaultClientScopes", [])
        optional_scopes = spec.pop("optionalClientScopes", [])
        service_account_roles = spec.pop("service_account_roles", {})
        representation = {"protocol": "openid-connect", "enabled": True, "fullScopeAllowed": False, **spec}
        existing = find_client(kc, realm, spec["clientId"])
        if existing:
            client_uuid = existing["id"]
            attributes = {**existing.get("attributes", {}), **representation.get("attributes", {})}
            kc.call(
                "PUT",
                f"/{realm}/clients/{client_uuid}",
                json={**existing, **representation, "attributes": attributes, "id": client_uuid},
            )
        else:
            kc.call("POST", f"/{realm}/clients", json=representation)
            client_uuid = find_client(kc, realm, spec["clientId"])["id"]
        # A scope can be in only one of the two lists, so both are emptied of unwanted scopes before either is filled.
        sync_client_scopes(kc, realm, client_uuid, "optional", optional_scopes, scopes)
        sync_client_scopes(kc, realm, client_uuid, "default", default_scopes, scopes)
        sync_client_scopes(kc, realm, client_uuid, "optional", optional_scopes, scopes)
        if service_account_roles:
            user = kc.get(f"/{realm}/clients/{client_uuid}/service-account-user")
            for role_client_id, role_names in service_account_roles.items():
                role_client = find_client(kc, realm, role_client_id)["id"]
                roles = [kc.get(f"/{realm}/clients/{role_client}/roles/{q(name)}") for name in role_names]
                sync_role_list(kc, f"/{realm}/users/{user['id']}/role-mappings/clients/{role_client}", roles)
                # Full scope is off, so the roles reach the token only through the client's role scope mappings.
                sync_role_list(kc, f"/{realm}/clients/{client_uuid}/scope-mappings/clients/{role_client}", roles)
        log(f"client {spec['clientId']} applied")


def builtin_full_scope_off(kc: Admin, realm: str, client_ids: list[str]) -> None:
    for client_id in client_ids:
        client = find_client(kc, realm, client_id)
        if client and client.get("fullScopeAllowed", True):
            kc.call("PUT", f"/{realm}/clients/{client['id']}", json={**client, "fullScopeAllowed": False})
    log(f"full scope off on {', '.join(client_ids)}")


# --- authentication flows ---------------------------------------------------------------------------------------------


def build_flow(kc: Admin, realm: str, parent: str, executions: list[dict[str, Any]]) -> None:
    for execution in executions:
        if "subflow" in execution:
            kc.call(
                "POST",
                f"/{realm}/authentication/flows/{q(parent)}/executions/flow",
                json={"alias": execution["subflow"], "type": "basic-flow", "description": execution["subflow"]},
            )
        else:
            kc.call(
                "POST",
                f"/{realm}/authentication/flows/{q(parent)}/executions/execution",
                json={"provider": execution["provider"]},
            )
        # The new execution is the last direct child of the parent flow.
        children = [e for e in kc.get(f"/{realm}/authentication/flows/{q(parent)}/executions") if e["level"] == 0]
        created = {**children[-1], "requirement": execution["requirement"]}
        kc.call("PUT", f"/{realm}/authentication/flows/{q(parent)}/executions", json=created)
        if "config" in execution:
            kc.call("POST", f"/{realm}/authentication/executions/{created['id']}/config", json=execution["config"])
        if "subflow" in execution:
            build_flow(kc, realm, execution["subflow"], execution["executions"])


def ensure_flows(kc: Admin, realm: str, specs: list[dict[str, Any]]) -> None:
    """Rebuild each flow whose definition changed (its description carries a digest of the definition)."""
    for spec in specs:
        digest = hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()[:12]
        description = f"{spec['description']} [definition {digest}]"
        current = {flow["alias"]: flow for flow in kc.get(f"/{realm}/authentication/flows")}.get(spec["alias"])
        if current and current.get("description") == description:
            log(f"flow {spec['alias']} unchanged")
        else:
            users = []
            if current:
                # A flow in use cannot be deleted: point its users at the built-in flows while it is rebuilt.
                if spec.get("bind"):
                    kc.call("PUT", f"/{realm}", json={**kc.get(f"/{realm}"), spec["bind"]: FALLBACK_BROWSER_FLOW})
                users = [
                    idp
                    for idp in kc.get(f"/{realm}/identity-provider/instances")
                    if idp.get("firstBrokerLoginFlowAlias") == spec["alias"]
                ]
                for idp in users:
                    set_first_broker_login_flow(kc, realm, idp, FALLBACK_FIRST_BROKER_LOGIN_FLOW)
                kc.call("DELETE", f"/{realm}/authentication/flows/{current['id']}")
            kc.call(
                "POST",
                f"/{realm}/authentication/flows",
                json={
                    "alias": spec["alias"],
                    "description": description,
                    "providerId": "basic-flow",
                    "topLevel": True,
                    "builtIn": False,
                },
            )
            build_flow(kc, realm, spec["alias"], spec["executions"])
            for idp in users:
                set_first_broker_login_flow(kc, realm, idp, spec["alias"])
            log(f"flow {spec['alias']} built")
        if spec.get("bind"):
            kc.call("PUT", f"/{realm}", json={**kc.get(f"/{realm}"), spec["bind"]: spec["alias"]})


def set_first_broker_login_flow(kc: Admin, realm: str, idp: dict[str, Any], alias: str) -> None:
    path = f"/{realm}/identity-provider/instances/{q(idp['alias'])}"
    kc.call("PUT", path, json={**kc.get(path), "firstBrokerLoginFlowAlias": alias})


# --- fine-grained admin permissions and client policies ---------------------------------------------------------------


def ensure_admin_permissions(kc: Admin, realm: str, spec: dict[str, Any]) -> None:
    permissions_client = find_client(kc, realm, "admin-permissions")
    if permissions_client is None:
        raise ProvisioningError("admin-permissions client missing: is adminPermissionsEnabled on?")
    base = f"/{realm}/clients/{permissions_client['id']}/authz/resource-server"
    for policy in spec["policies"]:
        client = find_client(kc, realm, policy["service_account_of"])
        user = kc.get(f"/{realm}/clients/{client['id']}/service-account-user")
        representation = {
            "name": policy["name"],
            "description": f"The service account of {policy['service_account_of']}",
            "logic": policy.get("logic", "POSITIVE"),
            "users": [user["id"]],
        }
        found = kc.call("GET", f"{base}/policy/search", params={"name": policy["name"]}, ok=(200, 204))
        if found.status_code == 200 and found.content:
            policy_id = found.json()["id"]
            kc.call("PUT", f"{base}/policy/user/{policy_id}", json={**representation, "id": policy_id})
        else:
            kc.call("POST", f"{base}/policy/user", json=representation)
    groups = groups_by_name(kc, realm)
    for permission in spec["permissions"]:
        resources = [find_client(kc, realm, client_id)["id"] for client_id in permission.get("clients", [])]
        resources += [groups[name] for name in permission.get("groups", [])]
        representation = {
            "name": permission["name"],
            "resourceType": permission["resourceType"],
            "scopes": permission["scopes"],
            "resources": resources,
            "policies": permission["policies"],
            "decisionStrategy": "UNANIMOUS",
        }
        found = kc.call("GET", f"{base}/permission/scope/search", params={"name": permission["name"]}, ok=(200, 204))
        if found.status_code == 200 and found.content:
            permission_id = found.json()["id"]
            kc.call("PUT", f"{base}/permission/scope/{permission_id}", json={**representation, "id": permission_id})
        else:
            kc.call("POST", f"{base}/permission/scope", json=representation)
    # The file owns every admin permission: one it no longer names (a withdrawn grant) is deleted.
    wanted = {permission["name"] for permission in spec["permissions"]}
    for permission in kc.get(f"{base}/permission/scope"):
        if permission["name"] not in wanted:
            kc.call("DELETE", f"{base}/permission/scope/{permission['id']}")
    log(f"{len(spec['permissions'])} admin permissions applied")


def ensure_client_policies(kc: Admin, realm: str, spec: dict[str, Any]) -> None:
    """Replace the realm's client profiles and policies with those in ``spec``."""
    kc.call("PUT", f"/{realm}/client-policies/profiles", json={"profiles": spec.get("profiles", [])})
    kc.call("PUT", f"/{realm}/client-policies/policies", json={"policies": spec.get("policies", [])})
    log(f"{len(spec.get('policies', []))} client policies applied")


# --- identity providers, users, organizations -------------------------------------------------------------------------


def ensure_identity_providers(kc: Admin, realm: str, specs: list[dict[str, Any]]) -> None:
    for spec in specs:
        path = f"/{realm}/identity-provider/instances/{q(spec['alias'])}"
        if kc.call("GET", path, ok=(200, 404)).status_code == 200:
            current = kc.get(path)
            kc.call("PUT", path, json={**current, **spec, "config": {**current.get("config", {}), **spec["config"]}})
        else:
            kc.call("POST", f"/{realm}/identity-provider/instances", json=spec)
        log(f"identity provider {spec['alias']} applied")


def find_user(kc: Admin, realm: str, username: str) -> dict[str, Any] | None:
    found = kc.get(f"/{realm}/users", params={"username": username, "exact": "true"})
    return found[0] if found else None


def ensure_users(kc: Admin, realm: str, specs: list[dict[str, Any]], groups: dict[str, str]) -> None:
    for spec in specs:
        representation = {
            "username": spec["username"],
            "email": spec["email"],
            "firstName": spec.get("firstName", ""),
            "lastName": spec.get("lastName", ""),
            "enabled": True,
            "emailVerified": True,
        }
        user = find_user(kc, realm, spec["username"])
        created = user is None
        if created:
            kc.call("POST", f"/{realm}/users", json=representation)
            user = find_user(kc, realm, spec["username"])
        else:
            kc.call("PUT", f"/{realm}/users/{user['id']}", json={**user, **representation})
        user_id = user["id"]
        # The password is set only on creation, so a password changed or removed since (onboarding) stays that way.
        if created and spec.get("password"):
            kc.call(
                "PUT",
                f"/{realm}/users/{user_id}/reset-password",
                json={"type": "password", "value": spec["password"], "temporary": False},
            )
        credentials = kc.get(f"/{realm}/users/{user_id}/credentials")
        if spec.get("otp_secret") and not any(c["type"] == "otp" for c in credentials):
            # secretData and credentialData are the non-deprecated way to pass an OTP credential (26.8).
            otp = {
                "type": "otp",
                "userLabel": "authenticator",
                "secretData": json.dumps({"value": spec["otp_secret"]}),
                "credentialData": json.dumps(
                    {"subType": "totp", "digits": 6, "counter": 0, "period": 30, "algorithm": "HmacSHA1"}
                ),
            }
            kc.call(
                "PUT", f"/{realm}/users/{user_id}", json={**kc.get(f"/{realm}/users/{user_id}"), "credentials": [otp]}
            )
        if spec.get("require_otp") and not any(
            c["type"] == "otp" for c in kc.get(f"/{realm}/users/{user_id}/credentials")
        ):
            # The one-time code is set up at the next ordinary sign-in, not first when the admin pages ask for it.
            current = kc.get(f"/{realm}/users/{user_id}")
            actions = sorted({*current.get("requiredActions", []), CONFIGURE_TOTP})
            kc.call("PUT", f"/{realm}/users/{user_id}", json={**current, "requiredActions": actions})
        for group in spec.get("groups", []):
            kc.call("PUT", f"/{realm}/users/{user_id}/groups/{groups[group]}")
        log(f"user {spec['username']} applied")


def find_organization(kc: Admin, realm: str, alias: str) -> dict[str, Any] | None:
    found = [o for o in kc.get(f"/{realm}/organizations", params={"search": alias}) if o["alias"] == alias]
    return found[0] if found else None


def ensure_organizations(kc: Admin, realm: str, specs: list[dict[str, Any]]) -> None:
    for spec in specs:
        representation = {
            "name": spec["name"],
            "alias": spec["alias"],
            "description": spec.get("description", ""),
            "enabled": True,
        }
        organization = find_organization(kc, realm, spec["alias"])
        if organization is None:
            domains = [{"name": d["name"], "verified": d.get("verified", False)} for d in spec["domains"]]
            kc.call("POST", f"/{realm}/organizations", json={**representation, "domains": domains})
            organization = find_organization(kc, realm, spec["alias"])
        path = f"/{realm}/organizations/{organization['id']}"
        linked = {idp["alias"] for idp in kc.get(f"{path}/identity-providers")}
        for link in spec.get("link_identity_providers", []):
            if link["alias"] not in linked:
                # The body is the bare alias.
                kc.call(
                    "POST",
                    f"{path}/identity-providers",
                    content=link["alias"],
                    headers={"Content-Type": "application/json"},
                )
            kc.call(
                "PUT",
                f"{path}/identity-providers/{q(link['alias'])}",
                json={"autoMembership": link["autoMembership"], "membershipType": link["membershipType"]},
            )
        # Since 26.8 the routing (which provider handles a domain, and whether to redirect) is set on the domain.
        kc.call("PUT", path, json={**kc.get(path), **representation, "domains": spec["domains"]})
        log(f"organization {spec['alias']} applied")


# --- company identity providers ---------------------------------------------------------------------------------------

# Provider types whose ID token the essential-claim filter checks.
OIDC_PROVIDER_TYPES = frozenset({"oidc", "keycloak-oidc"})


def company_email_pattern(domains: set[str]) -> str:
    """A Java regular expression that an email claim must match in full: an address at one of ``domains``."""
    return "(?i)[^@\\s]+@(" + "|".join(re.escape(domain) for domain in sorted(domains)) + ")"


def linked_providers(kc: Admin, realm: str) -> dict[str, set[str]]:
    """Every identity provider linked to an organization of the live realm, with its organizations' verified domains."""
    providers: dict[str, set[str]] = {}
    first = 0
    while True:
        page = kc.get(f"/{realm}/organizations", params={"first": first, "max": PAGE_SIZE})
        for organization in page:
            domains = {d["name"].lower() for d in organization.get("domains", []) if d.get("verified")}
            for provider in kc.get(f"/{realm}/organizations/{organization['id']}/identity-providers"):
                providers.setdefault(provider["alias"], set()).update(domains)
        if len(page) < PAGE_SIZE:
            return providers
        first += PAGE_SIZE


def plan_company_provider(provider: dict[str, Any], domains: set[str]) -> tuple[str | None, dict[str, tuple[Any, Any]]]:
    """``(problem, changes)`` that bring a company provider to the restricted state.

    A company's provider is trusted for the email it asserts, and Keycloak links an existing account with that address,
    or creates one, without checking it against the provider's organizations. The essential-claim filter refuses an ID
    token whose email is not at one of their verified domains before any account is touched, and userinfo is off
    because Keycloak would take the email from there instead. The address the user gave is passed on as login_hint, so
    the company's sign-in page starts with it. ``problem`` says why a provider cannot be restricted; ``changes`` maps
    each setting to its ``(current, wanted)`` values."""
    if provider.get("providerId") not in OIDC_PROVIDER_TYPES:
        return f"a {provider.get('providerId')} provider cannot be restricted to its organizations' domains", {}
    if not domains:
        return "its organizations have no verified domain to restrict it to", {}
    config = provider.get("config", {})
    wanted = {
        "filteredByClaim": "true",
        "claimFilterName": "email",
        "claimFilterValue": company_email_pattern(domains),
        "disableUserInfo": "true",
        "loginHint": "true",
    }
    changes = {name: (config.get(name), value) for name, value in wanted.items() if config.get(name) != value}
    if provider.get("firstBrokerLoginFlowAlias") != COMPANY_FIRST_LOGIN_FLOW:
        changes["firstBrokerLoginFlowAlias"] = (provider.get("firstBrokerLoginFlowAlias"), COMPANY_FIRST_LOGIN_FLOW)
    return None, changes


def protect_company_providers(kc: Admin, realm: str, *, check: bool) -> list[str]:
    """Bring every provider linked to an organization of the live realm to the restricted state; ``check`` only reports.

    Returns the problems: providers that cannot be restricted and are enabled, and with ``check`` also those that are
    not restricted yet."""
    problems = []
    for alias, domains in sorted(linked_providers(kc, realm).items()):
        path = f"/{realm}/identity-provider/instances/{q(alias)}"
        provider = kc.get(path)
        problem, changes = plan_company_provider(provider, domains)
        if problem:
            if provider.get("enabled", True):
                problems.append(f"identity provider {alias}: {problem}")
            else:
                log(f"identity provider {alias} is disabled, so not restricted: {problem}")
            continue
        restricted_to = f"restricted to {', '.join(sorted(domains))}"
        if not changes:
            log(f"identity provider {alias} {restricted_to}")
            continue
        described = "; ".join(f"{name} {old!r} -> {new!r}" for name, (old, new) in changes.items())
        if check:
            problems.append(f"identity provider {alias}: not restricted ({described})")
            continue
        config = {
            **provider.get("config", {}),
            **{name: new for name, (_, new) in changes.items() if name != "firstBrokerLoginFlowAlias"},
        }
        kc.call("PUT", path, json={**provider, "config": config, "firstBrokerLoginFlowAlias": COMPANY_FIRST_LOGIN_FLOW})
        log(f"identity provider {alias} {restricted_to}; changed {described}")
    return problems


# The identity provider the session was signed in with, as claim idp in every client's access tokens: the API limits
# the age of a company sign-in by it (app/auth/sign_in_age.py). It sits in Keycloak's built-in client scope basic,
# which also supplies sub and so is on every client whose tokens the API accepts (it refuses a token without sub); a
# separate scope could be missing from a client and let its tokens escape the limit. Kept in lightweight access
# tokens too.
SIGN_IN_PROVIDER_SCOPE = "basic"
SIGN_IN_PROVIDER_MAPPER = {
    "name": "identity provider",
    "protocol": "openid-connect",
    "protocolMapper": "oidc-usersessionmodel-note-mapper",
    "config": {
        "user.session.note": "identity_provider",
        "claim.name": "idp",
        "jsonType.label": "String",
        "access.token.claim": "true",
        "lightweight.claim": "true",
        "introspection.token.claim": "true",
        "id.token.claim": "false",
        "userinfo.token.claim": "false",
    },
}


def protect_sign_in_provider_claim(kc: Admin, realm: str, *, check: bool) -> list[str]:
    """Make the basic client scope carry SIGN_IN_PROVIDER_MAPPER; ``check`` only reports. Returns the problems."""
    scope = scopes_by_name(kc, realm).get(SIGN_IN_PROVIDER_SCOPE)
    if scope is None:
        return [f"client scope {SIGN_IN_PROVIDER_SCOPE} is missing, so no token carries the idp claim"]
    path = f"/{realm}/client-scopes/{scope['id']}/protocol-mappers/models"
    name = SIGN_IN_PROVIDER_MAPPER["name"]
    current = next((mapper for mapper in kc.get(path) if mapper["name"] == name), None)
    fields = ("protocolMapper", "config")
    if current is not None and all(current.get(key) == SIGN_IN_PROVIDER_MAPPER[key] for key in fields):
        log(f"client scope {SIGN_IN_PROVIDER_SCOPE} puts the sign-in's identity provider into tokens (idp)")
        return []
    if check:
        return [f"client scope {SIGN_IN_PROVIDER_SCOPE}: the mapper {name!r} (claim idp) is missing or changed"]
    if current is None:
        kc.call("POST", path, json=SIGN_IN_PROVIDER_MAPPER)
    else:
        kc.call("PUT", f"{path}/{current['id']}", json={**SIGN_IN_PROVIDER_MAPPER, "id": current["id"]})
    log(f"client scope {SIGN_IN_PROVIDER_SCOPE}: mapper {name!r} (claim idp) applied")
    return []


def main(argv: list[str]) -> None:
    check = "--check" in argv
    paths = [Path(arg) for arg in argv if arg != "--check"]
    if not paths:
        raise ProvisioningError(__doc__)
    env = dict(os.environ)
    kc = Admin(env.get("KC_URL") or "http://localhost:8080", env)
    if check:
        # Changes nothing and needs no other variables: the realm's name is all it reads from the files.
        realm = yaml.safe_load(paths[0].read_text(encoding="utf-8"))["realm"]["realm"]
        print(f"checking the company sign-in settings of realm {realm} at {kc.base_url}", flush=True)
        problems = protect_company_providers(kc, realm, check=True) + protect_sign_in_provider_claim(
            kc, realm, check=True
        )
    else:
        config = load(paths, env)
        print(f"provisioning realm {config['realm']['realm']} at {kc.base_url}", flush=True)
        realm = ensure_realm(kc, config["realm"])
        ensure_client_scopes(kc, realm, config.get("client_scopes", []))
        groups = ensure_groups(kc, realm, config.get("groups", []))
        ensure_realm_default_scopes(kc, realm, config["realm_default_client_scopes"])
        ensure_clients(kc, realm, config.get("clients", []))
        builtin_full_scope_off(kc, realm, config.get("builtin_clients_full_scope_off", []))
        ensure_flows(kc, realm, config.get("flows", []))
        if "admin_permissions" in config:
            ensure_admin_permissions(kc, realm, config["admin_permissions"])
        if "client_policies" in config:
            ensure_client_policies(kc, realm, config["client_policies"])
        ensure_identity_providers(kc, realm, config.get("identity_providers", []))
        ensure_users(kc, realm, config.get("users", []), groups)
        ensure_organizations(kc, realm, config.get("organizations", []))
        problems = protect_company_providers(kc, realm, check=False) + protect_sign_in_provider_claim(
            kc, realm, check=False
        )
    if problems:
        raise ProvisioningError("\n".join(["company sign-ins not protected:", *problems]))
    print("check passed" if check else "provisioning done", flush=True)


if __name__ == "__main__":
    main(sys.argv[1:])
