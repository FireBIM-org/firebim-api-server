"""keycloak/provision.py: company identity providers linked to an organization are restricted to its domains."""

import copy
import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("provision", ROOT / "keycloak" / "provision.py")
provision = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(provision)

REALM = "firebim"


class FakeAdmin:
    """The few Admin REST API paths protect_company_providers and protect_sign_in_provider_claim use, with one page
    of organizations."""

    base_url = "http://keycloak.test"

    def __init__(self, organizations, providers, basic_mappers=None):
        self.organizations = organizations
        self.providers = {provider["alias"]: provider for provider in providers}
        self.basic_mappers = basic_mappers if basic_mappers is not None else [_sign_in_provider_mapper()]
        self.puts = []
        self.mapper_writes = []

    def get(self, path, params=None):
        if path == f"/{REALM}/client-scopes":
            return [{"id": "basic-id", "name": "basic"}, {"id": "email-id", "name": "email"}]
        if path == f"/{REALM}/client-scopes/basic-id/protocol-mappers/models":
            return copy.deepcopy(self.basic_mappers)
        if path == f"/{REALM}/organizations":
            return [{k: v for k, v in org.items() if k != "links"} for org in self.organizations]
        match = re.fullmatch(rf"/{REALM}/organizations/([^/]+)/identity-providers", path)
        if match:
            org = next(org for org in self.organizations if org["id"] == match.group(1))
            return [{"alias": alias} for alias in org["links"]]
        match = re.fullmatch(rf"/{REALM}/identity-provider/instances/([^/]+)", path)
        return copy.deepcopy(self.providers[match.group(1)])

    def call(self, method, path, json=None, **kwargs):
        if "/protocol-mappers/" in path:
            self.mapper_writes.append(method)
            self.basic_mappers = [m for m in self.basic_mappers if m["name"] != json["name"]] + [{"id": "m1", **json}]
            return
        assert method == "PUT"
        alias = path.rsplit("/", 1)[-1]
        self.puts.append(alias)
        self.providers[alias] = copy.deepcopy(json)


def _sign_in_provider_mapper(**config):
    mapper = copy.deepcopy(provision.SIGN_IN_PROVIDER_MAPPER)
    mapper["config"].update(config)
    return {"id": "m1", **mapper}


def _org(org_id, links, *domains, unverified=()):
    return {
        "id": org_id,
        "links": links,
        "domains": [{"name": d, "verified": True} for d in domains]
        + [{"name": d, "verified": False} for d in unverified],
    }


def _oidc(alias, **fields):
    return {"alias": alias, "providerId": "oidc", "enabled": True, "config": {"clientSecret": "**********"}, **fields}


def test_a_provider_made_by_hand_is_restricted_to_its_organizations_domains():
    kc = FakeAdmin(
        [_org("acme", ["acme-idp"], "acme.test", "ACME.example", unverified=["acme-new.test"])],
        [_oidc("acme-idp"), _oidc("google", providerId="google")],
    )
    assert provision.protect_company_providers(kc, REALM, check=False) == []
    provider = kc.providers["acme-idp"]
    assert provider["config"] == {
        "clientSecret": "**********",
        "filteredByClaim": "true",
        "claimFilterName": "email",
        "claimFilterValue": r"(?i)[^@\s]+@(acme\.example|acme\.test)",
        "disableUserInfo": "true",
        "loginHint": "true",
    }
    assert provider["firstBrokerLoginFlowAlias"] == "firebim company first login"
    # A provider no organization links (social sign-in) is left alone; a second run changes nothing.
    assert kc.puts == ["acme-idp"]
    assert provision.protect_company_providers(kc, REALM, check=False) == []
    assert kc.puts == ["acme-idp"]


def test_the_pattern_follows_the_verified_domains():
    kc = FakeAdmin([_org("acme", ["acme-idp"], "acme.test")], [_oidc("acme-idp")])
    provision.protect_company_providers(kc, REALM, check=False)
    kc.organizations[0]["domains"].append({"name": "acme.example", "verified": True})
    assert provision.protect_company_providers(kc, REALM, check=True) == [
        "identity provider acme-idp: not restricted (claimFilterValue '(?i)[^@\\\\s]+@(acme\\\\.test)' -> "
        "'(?i)[^@\\\\s]+@(acme\\\\.example|acme\\\\.test)')"
    ]
    provision.protect_company_providers(kc, REALM, check=False)
    assert kc.providers["acme-idp"]["config"]["claimFilterValue"] == r"(?i)[^@\s]+@(acme\.example|acme\.test)"


def test_a_shared_provider_gets_the_domains_of_all_its_organizations():
    kc = FakeAdmin(
        [_org("a", ["shared"], "a.test"), _org("b", ["shared"], "b.test")],
        [_oidc("shared")],
    )
    provision.protect_company_providers(kc, REALM, check=False)
    assert kc.providers["shared"]["config"]["claimFilterValue"] == r"(?i)[^@\s]+@(a\.test|b\.test)"


def test_check_mode_reports_and_changes_nothing():
    kc = FakeAdmin([_org("acme", ["acme-idp"], "acme.test")], [_oidc("acme-idp", config={"disableUserInfo": "false"})])
    problems = provision.protect_company_providers(kc, REALM, check=True)
    assert len(problems) == 1 and problems[0].startswith("identity provider acme-idp: not restricted (")
    assert "disableUserInfo 'false' -> 'true'" in problems[0]
    assert kc.puts == []


@pytest.mark.parametrize(
    ("organization", "provider", "message"),
    [
        (_org("acme", ["acme-saml"], "acme.test"), _oidc("acme-saml", providerId="saml"), "a saml provider cannot"),
        (_org("acme", ["acme-idp"], unverified=["acme.test"]), _oidc("acme-idp"), "no verified domain"),
    ],
    ids=["saml", "no-verified-domain"],
)
def test_a_provider_that_cannot_be_restricted_fails_unless_disabled(organization, provider, message):
    kc = FakeAdmin([organization], [provider])
    problems = provision.protect_company_providers(kc, REALM, check=False)
    assert len(problems) == 1 and provider["alias"] in problems[0] and message in problems[0]
    kc.providers[provider["alias"]]["enabled"] = False
    assert provision.protect_company_providers(kc, REALM, check=False) == []
    assert kc.puts == []


def test_main_fails_with_the_problems(monkeypatch, tmp_path):
    realm_file = tmp_path / "realm.yaml"
    realm_file.write_text("realm:\n  realm: firebim\n")
    kc = FakeAdmin([_org("acme", ["acme-idp"], "acme.test")], [_oidc("acme-idp")])
    monkeypatch.setattr(provision, "Admin", lambda *args: kc)
    with pytest.raises(provision.ProvisioningError, match="acme-idp: not restricted"):
        provision.main(["--check", str(realm_file)])
    assert kc.puts == []
    provision.protect_company_providers(kc, REALM, check=False)
    provision.main(["--check", str(realm_file)])


@pytest.mark.parametrize(
    ("mappers", "write"),
    [([], "POST"), ([_sign_in_provider_mapper(**{"lightweight.claim": "false"})], "PUT")],
    ids=["missing", "changed"],
)
def test_the_idp_claim_is_put_into_the_basic_scope(mappers, write):
    kc = FakeAdmin([], [], basic_mappers=mappers)
    assert provision.protect_sign_in_provider_claim(kc, REALM, check=True) == [
        "client scope basic: the mapper 'identity provider' (claim idp) is missing or changed"
    ]
    assert kc.mapper_writes == []
    assert provision.protect_sign_in_provider_claim(kc, REALM, check=False) == []
    assert kc.mapper_writes == [write]
    assert provision.protect_sign_in_provider_claim(kc, REALM, check=True) == []
    assert kc.mapper_writes == [write]
