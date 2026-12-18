"""The DPoP target (htu): the request's public URI from the trusted origin and the raw path, compared in normal form."""

import pytest
from starlette.requests import Request

from app.auth.dpop import normalize_htu
from app.auth.jwt import request_url_for_dpop
from app.core.config import settings
from app.main import app
from tests.auth_helpers import API_URL, DPoPKey, issue_token, use_real_auth


@pytest.mark.parametrize(
    ("htu", "request_url"),
    [
        ("https://api.example/rules/Area%20A", "https://api.example/rules/Area%20A"),
        ("https://api.example/rules/Area A", "https://api.example/rules/Area%20A"),  # a client that did not encode
        ("https://api.example/rules/%c3%a4", "https://api.example/rules/%C3%A4"),  # lower-case hex digits
        ("https://api.example/rules/ä", "https://api.example/rules/%C3%A4"),  # non-ASCII, unencoded
        ("https://api.example/rules/%7Ea%2Db", "https://api.example/rules/~a-b"),  # encoded unreserved characters
        ("https://API.example:443/rules/x?page=2#top", "https://api.example/rules/x"),  # query and fragment dropped
    ],
)
def test_equivalent_targets_match(htu, request_url):
    assert normalize_htu(htu) == normalize_htu(request_url)


@pytest.mark.parametrize(
    ("htu", "request_url"),
    [
        ("https://api.example/rules/a/b", "https://api.example/rules/a%2Fb"),  # an encoded slash is not a slash
        ("https://api.example/rules/a%3Fb", "https://api.example/rules/a"),  # an encoded "?" is part of the path
        ("https://api.example/rules/Area%20A", "https://api.example/rules/Area%20B"),
    ],
)
def test_different_targets_do_not_match(htu, request_url):
    assert normalize_htu(htu) != normalize_htu(request_url)


def _request(path: str, raw_path: bytes | None, query: bytes = b"") -> Request:
    scope = {
        "type": "http",
        "method": "GET",
        "scheme": "http",
        "server": ("internal", 8000),
        "path": path,
        "query_string": query,
        "headers": [(b"host", b"internal:8000")],
    }
    if raw_path is not None:
        scope["raw_path"] = raw_path
    return Request(scope)


def test_the_target_uses_the_public_origin_and_the_raw_path(monkeypatch):
    monkeypatch.setattr(settings, "API_PUBLIC_URL", "https://api.example/")
    request = _request("/rules/a/b c", b"/rules/a%2Fb%20c", b"x=1")
    assert request_url_for_dpop(request) == "https://api.example/rules/a%2Fb%20c"


def test_without_a_raw_path_the_decoded_path_is_encoded_again(monkeypatch):
    monkeypatch.setattr(settings, "API_PUBLIC_URL", "")
    assert request_url_for_dpop(_request("/rules/Area A/ä", None)) == "http://internal:8000/rules/Area%20A/%C3%A4"


@pytest.mark.parametrize(
    "path",
    ["/ifc-models/Area%20A", "/ifc-models/%C3%A4", "/ifc-models/%c3%a4"],
    ids=["space", "non-ascii", "lower-hex"],
)
def test_a_proof_for_an_encoded_path_is_accepted(client, monkeypatch, path):
    use_real_auth(app, monkeypatch)
    key = DPoPKey()
    token = issue_token(cnf={"jkt": key.jkt})
    proof = key.proof("GET", f"{API_URL}{path}?page=1", token)
    response = client.get(f"{path}?page=1", headers={"Authorization": f"DPoP {token}", "DPoP": proof})
    # Past authentication: the model does not exist.
    assert response.status_code == 404, response.text
