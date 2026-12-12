"""The OpenAPI schema declares the error responses that are produced outside the route handlers (#178)."""

import json
import re
from pathlib import Path

import pytest

from app.core.openapi_errors import ERROR_CODES, add_error_responses
from app.core.rate_limit import EXEMPT_PATHS
from app.main import app

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def schema() -> dict:
    return app.openapi()


def _responses(schema: dict, method: str, path: str) -> dict:
    return schema["paths"][path][method]["responses"]


def _ref(response: dict) -> str:
    return response["content"]["application/json"]["schema"]["$ref"]


def test_shared_error_schema(schema):
    components = schema["components"]["schemas"]
    assert components["ApiError"]["required"] == ["detail"]
    assert components["ApiError"]["properties"]["code"] == {"$ref": "#/components/schemas/ApiErrorCode"}
    assert components["ApiErrorCode"]["enum"] == list(ERROR_CODES)


def test_authenticated_upload_declares_auth_size_rate_and_storage_errors(schema):
    responses = _responses(schema, "post", "/ifc-models")
    for status in ("401", "413", "429", "503", "507"):
        assert _ref(responses[status]) == "#/components/schemas/ApiError", status
    assert set(responses["429"]["headers"]) == {"Retry-After", "X-RateLimit-Limit", "X-RateLimit-Remaining"}


def test_reads_and_probes(schema):
    reads = _responses(schema, "get", "/ifc-models")
    assert "401" in reads and "429" in reads
    assert not {"413", "503", "507"} & set(reads)  # no body, no storage write
    for path in EXEMPT_PATHS:
        for operation in schema["paths"].get(path, {}).values():
            assert "429" not in operation["responses"], path  # the rate limiter exempts probes and docs
            assert "401" not in operation["responses"], path


def test_admin_routes(schema):
    patch = _responses(schema, "patch", "/admin/users/{user_id}")
    assert {"400", "401", "403", "404", "413", "429"} <= set(patch)
    assert not {"503", "507"} & set(patch)  # admin writes touch only the database
    reconcile = _responses(schema, "post", "/admin/storage/reconcile")
    assert _ref(reconcile["409"]) == _ref(reconcile["502"]) == "#/components/schemas/ApiError"


def test_routes_keep_their_own_responses():
    schema = {
        "paths": {
            "/x": {
                "post": {
                    "security": [{"HTTPBearer": []}],
                    "responses": {"503": {"description": "own"}, "200": {"description": "ok"}},
                }
            }
        }
    }
    add_error_responses(schema)
    assert schema["paths"]["/x"]["post"]["responses"]["503"] == {"description": "own"}
    assert {"401", "413", "429", "507"} <= set(schema["paths"]["/x"]["post"]["responses"])


def test_every_error_code_raised_by_the_api_is_declared():
    patterns = [
        re.compile(r"""ApiError\(\s*\d+\s*,[^)]*?,\s*["']([A-Z][A-Z_]{3,})["']"""),  # ApiError(400, "...", "CODE")
        re.compile(r"""__init__\(\s*\d+\s*,\s*\w+\s*,\s*["']([A-Z][A-Z_]{3,})["']"""),  # subclasses
        re.compile(r"""["']code["']\s*:\s*["']([A-Z][A-Z_]{3,})["']"""),  # {"code": "CODE"} bodies
        re.compile(r"""\bcode\s*=\s*["']([A-Z][A-Z_]{3,})["']"""),  # code="CODE"
    ]
    found = set()
    for source in (ROOT / "app").rglob("*.py"):
        if source.name == "openapi_errors.py":
            continue
        text = source.read_text(encoding="utf-8")
        for pattern in patterns:
            found.update(pattern.findall(text))
    assert found, "the scan found no codes; the patterns no longer match the code"
    assert found <= set(ERROR_CODES), f"add to ERROR_CODES: {sorted(found - set(ERROR_CODES))}"


def test_committed_openapi_json_is_current(schema):
    committed = json.loads((ROOT / "openapi.json").read_text(encoding="utf-8"))
    assert committed == json.loads(json.dumps(schema)), "run `make openapi` and commit openapi.json"
