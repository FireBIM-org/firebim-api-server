"""The OpenAPI schema declares the error responses that are produced outside the route handlers."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from app.core.openapi_errors import ERROR_CODES, add_error_responses
from app.core.rate_limit import EXEMPT_PATHS
from app.main import app

ROOT = Path(__file__).resolve().parent.parent
CODE = re.compile(r"^[A-Z][A-Z0-9_]{3,}$")


@pytest.fixture(scope="module")
def schema() -> dict:
    return app.openapi()


def _responses(schema: dict, method: str, path: str) -> dict:
    return schema["paths"][path][method]["responses"]


def _resolve(schema: dict, response: dict) -> dict:
    ref = response.get("$ref")
    if ref is None:
        return response
    return schema["components"]["responses"][ref.rsplit("/", 1)[1]]


def _body_ref(schema: dict, response: dict) -> str:
    return _resolve(schema, response)["content"]["application/json"]["schema"]["$ref"]


def test_shared_error_schemas(schema):
    schemas = schema["components"]["schemas"]
    assert schemas["ApiError"]["required"] == ["detail"]
    assert schemas["ApiError"]["properties"]["detail"]["type"] == "string"
    assert schemas["ApiError"]["properties"]["code"] == {"$ref": "#/components/schemas/ApiErrorCode"}
    assert schemas["ApiError"]["additionalProperties"] is True  # errors may carry fields of their own
    assert schemas["ApiErrorCode"]["enum"] == list(ERROR_CODES)
    assert [item["$ref"] for item in schemas["ValidationOrApiError"]["anyOf"]] == [
        "#/components/schemas/HTTPValidationError",
        "#/components/schemas/ApiError",
    ]


def test_auth_errors_and_their_headers(schema):
    responses = _responses(schema, "get", "/ifc-models")
    for status in ("401", "403", "409", "503"):
        assert _body_ref(schema, responses[status]) == "#/components/schemas/ApiError", status
    assert _resolve(schema, responses["401"])["headers"]["WWW-Authenticate"]["required"] is True
    assert "WWW-Authenticate" in _resolve(schema, responses["403"])["headers"]
    assert "Retry-After" in _resolve(schema, responses["503"])["headers"]
    assert "ACCOUNT_NOT_LINKED" in _resolve(schema, responses["409"])["description"]
    assert not {"413", "507"} & set(responses)  # a read sends no body and writes nothing


def test_authenticated_upload_declares_size_rate_and_storage_errors(schema):
    responses = _responses(schema, "post", "/ifc-models")
    for status in ("401", "413", "429", "503", "507"):
        assert _body_ref(schema, responses[status]) == "#/components/schemas/ApiError", status
    assert set(_resolve(schema, responses["429"])["headers"]) == {
        "Retry-After",
        "X-RateLimit-Limit",
        "X-RateLimit-Remaining",
    }


def test_app_management_writes_answer_either_422_shape(schema):
    for method, path in (("post", "/developer/apps"), ("patch", "/developer/apps/{app_id}")):
        responses = _responses(schema, method, path)
        assert _body_ref(schema, responses["422"]) == "#/components/schemas/ValidationOrApiError", path
        assert {"404", "409", "502", "503"} <= set(responses), path
        assert "507" not in responses, path  # app management writes no accounted storage
    # elsewhere a 422 is only FastAPI's validation error
    assert _body_ref(schema, _responses(schema, "post", "/ifc-models")["422"]) == (
        "#/components/schemas/HTTPValidationError"
    )


def test_probes_and_public_reads(schema):
    for path in EXEMPT_PATHS:
        for operation in schema["paths"].get(path, {}).values():
            assert "429" not in operation["responses"], path  # the rate limiter exempts probes and docs
            assert "401" not in operation["responses"], path
    public = _responses(schema, "get", "/ontologies")
    assert "429" in public and "401" not in public


def test_routes_keep_their_own_responses_and_get_the_error_body(schema):
    reconcile = _responses(schema, "post", "/admin/storage/reconcile")
    assert reconcile["409"]["description"] == "Another reconcile is running"
    assert _body_ref(schema, reconcile["409"]) == _body_ref(schema, reconcile["502"]) == "#/components/schemas/ApiError"
    # the health probes keep their own 503 body
    assert _body_ref(schema, _responses(schema, "get", "/readyz")["503"]) == "#/components/schemas/HealthResponse"


def test_rules_on_a_minimal_schema():
    schema = {
        "paths": {
            "/x": {
                "post": {
                    "security": [{"HTTPBearer": []}],
                    "responses": {"503": {"description": "own"}, "200": {"description": "ok"}},
                }
            },
            "/livez": {"get": {"responses": {"200": {"description": "ok"}}}},
        }
    }
    add_error_responses(schema, rate_limit_exempt_paths={"/livez"})
    post = schema["paths"]["/x"]["post"]["responses"]
    assert post["503"]["description"] == "own"
    assert {"401", "403", "409", "413", "429", "507"} <= set(post)
    assert list(post) == sorted(post)
    assert set(schema["paths"]["/livez"]["get"]["responses"]) == {"200"}


# --- every code the API sends is declared, and every declared code is sent ----------------------------------------


def _name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _codes_raised_in_app() -> set[str]:
    """Error codes in app/: arguments of ApiError, its subclasses and the functions that return one; module constants
    passed to them; their default arguments; and ``"code"`` keys of JSON bodies (the middlewares)."""
    trees = [ast.parse(path.read_text(encoding="utf-8")) for path in (ROOT / "app").rglob("*.py")]
    constants: dict[str, str] = {}
    factories = {"ApiError"}
    for tree in trees:
        for node in tree.body:
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
                value = node.value.value
                if isinstance(value, str) and CODE.match(value):
                    constants.update({t.id: value for t in node.targets if isinstance(t, ast.Name)})
        for node in ast.walk(tree):
            returns = getattr(node, "returns", None) if isinstance(node, ast.FunctionDef) else None
            if returns is not None and "ApiError" in ast.unparse(returns):
                factories.add(node.name)
    # subclasses of ApiError, and their subclasses, wherever they are defined
    classes = [node for tree in trees for node in ast.walk(tree) if isinstance(node, ast.ClassDef)]
    while new := {c.name for c in classes if c.name not in factories and any(_name(b) in factories for b in c.bases)}:
        factories |= new

    def code_of(arg: ast.expr) -> str | None:
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and CODE.match(arg.value):
            return arg.value
        if isinstance(arg, ast.Name):
            return constants.get(arg.id)
        return None

    found: set[str] = set()
    for tree in trees:
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                name = _name(node.func)
                super_init = name == "__init__" and isinstance(node.func, ast.Attribute)
                if name in factories or super_init:
                    args = [*node.args, *(keyword.value for keyword in node.keywords)]
                    found.update(code for code in map(code_of, args) if code)
            elif isinstance(node, ast.FunctionDef) and node.name in factories:
                found.update(code for code in map(code_of, node.args.defaults + node.args.kw_defaults) if code)
            elif isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values, strict=True):
                    if isinstance(key, ast.Constant) and key.value == "code" and (code := code_of(value)):
                        found.add(code)
    return found


def test_every_error_code_the_api_sends_is_declared_and_no_other():
    found = _codes_raised_in_app()
    assert len(found) > 20, "the scan found too few codes; it no longer matches how the code raises errors"
    assert not found - set(ERROR_CODES), f"add to ERROR_CODES: {sorted(found - set(ERROR_CODES))}"
    assert not set(ERROR_CODES) - found, f"no longer sent, remove from ERROR_CODES: {sorted(set(ERROR_CODES) - found)}"
