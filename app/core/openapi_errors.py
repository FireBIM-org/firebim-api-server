"""Error responses in the OpenAPI schema.

Most error responses are produced outside the route handlers: by the auth dependencies, the rate limiter, the body
size limit and the storage cap. FastAPI does not know them, so ``add_error_responses`` adds them to the generated
schema by rule. Clients generated from ``openapi.json`` then see the errors a route can return, their bodies and
the headers that come with them.

Error bodies:
- ``ApiError``: ``{"detail": "<message>", "code": "<ApiErrorCode>"}``. ``code`` is absent on plain HTTP errors
  (``HTTPException``), and some errors add fields of their own, so clients must ignore fields they don't know.
- FastAPI's ``HTTPValidationError`` for a request that does not match the schema: ``{"detail": [<error>, ...]}``.
  Routes that manage apps and service accounts can also answer 422 with an ``ApiError`` (a string ``detail`` and a
  ``code``), so their 422 is either shape.

The shared responses live in ``components/responses`` and operations refer to them. A response that a route declares
itself is kept; one without a body gets the ``ApiError`` body.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

ERROR_SCHEMA = "ApiError"
ERROR_CODE_SCHEMA = "ApiErrorCode"
VALIDATION_SCHEMA = "HTTPValidationError"
VALIDATION_OR_API_ERROR_SCHEMA = "ValidationOrApiError"

# Every `code` the API sends: ApiError raise sites, its subclasses and factories, and the JSON bodies of the
# middlewares. tests/test_openapi_errors.py scans app/ and fails when this list and the code disagree.
ERROR_CODES: tuple[str, ...] = (
    "ACCOUNT_NOT_LINKED",
    "ADMIN_ACCOUNT",
    "ADMIN_SCOPE_REQUIRED",
    "ALREADY_APPROVED",
    "APPROVAL_SCOPE",
    "APP_SUSPENDED",
    "APP_USER_CAP_REACHED",
    "AUTH_SERVER_CONFLICT",
    "AUTH_SERVER_FORBIDDEN",
    "AUTH_SERVER_NOT_CONFIGURED",
    "AUTH_SERVER_NOT_FOUND",
    "AUTH_SERVER_REJECTED",
    "AUTH_SERVER_UNAVAILABLE",
    "CANNOT_DEACTIVATE_SELF",
    "CLIENT_MISMATCH",
    "CLIENT_SUSPENDED",
    "CLIENT_TYPE_MISMATCH",
    "CONFUSABLE_NAME",
    "FIRST_PARTY_ONLY",
    "FIRST_PARTY_SCOPE",
    "FORBIDDEN",
    "INACTIVE_USER",
    "INCOMPLETE_REQUEST",
    "INSUFFICIENT_SCOPE",
    "INVALID_CLIENT_METADATA",
    "INVALID_JWKS",
    "JUSTIFICATION_MISSING",
    "JUSTIFICATION_REQUIRED",
    "LOOPBACK_REDIRECT",
    "NOT_AN_APPROVAL_SCOPE",
    "NOT_FOUND",
    "NOT_ORG_ADMIN",
    "NOT_ORG_MEMBER",
    "NOT_PENDING",
    "NOT_SUSPENDED",
    "NO_ROUTED_DOMAIN",
    "OWNER_INACTIVE",
    "PAYLOAD_TOO_LARGE",
    "PUBLIC_CLIENT",
    "RATE_LIMITED",
    "REAUTH_REQUIRED",
    "RECONCILE_FAILED",
    "RECONCILE_IN_PROGRESS",
    "SCOPE_NOT_REQUESTED",
    "STALE_REVIEW",
    "STEP_UP_REQUIRED",
    "STORAGE_ACCOUNTING_UNAVAILABLE",
    "STORAGE_LIMIT_EXCEEDED",
    "UNAUTHORIZED",
    "UNKNOWN_SCOPE",
    "UNREGISTERED_CLIENT",
    "UNREGISTERED_SERVICE_ACCOUNT",
    "USER_QUOTA_EXCEEDED",
    "USE_ACCOUNT_CONSOLE",
    "WRONG_AUTH_METHOD",
)

WRITE_METHODS = frozenset({"post", "put", "patch"})
# Routes that manage apps, service accounts and organizations in the authorization server. They answer domain errors
# (404, 409, and on changes a 422 with a code) and the authorization server's own failures (502, 503).
APP_MANAGEMENT_PREFIXES = (
    "/developer",
    "/admin/apps",
    "/admin/service-accounts",
    "/admin/organizations",
    "/users/me/authorized-apps",
)
# Writes under these prefixes change only the database or the authorization server, never accounted storage.
NO_STORAGE_PREFIXES = ("/admin", "/users", "/auth", "/developer", "/demo")

_HEADER_RETRY_AFTER = {
    "description": "Seconds to wait before trying again",
    "schema": {"type": "integer"},
}
_HEADER_WWW_AUTHENTICATE = {
    "description": (
        "The challenge for the Bearer and DPoP schemes (RFC 6750, RFC 9449), with `error` set on the scheme the "
        "client used, for example `invalid_token`, `invalid_dpop_proof` or `insufficient_scope`"
    ),
    "schema": {"type": "string"},
}


def _ref(name: str) -> dict[str, Any]:
    return {"$ref": f"#/components/responses/{name}"}


def _body(schema_name: str) -> dict[str, Any]:
    return {"application/json": {"schema": {"$ref": f"#/components/schemas/{schema_name}"}}}


def error_response(description: str, headers: dict[str, Any] | None = None) -> dict[str, Any]:
    """An OpenAPI response with the shared error body."""
    response: dict[str, Any] = {"description": description, "content": _body(ERROR_SCHEMA)}
    if headers:
        response["headers"] = headers
    return response


RESPONSES: dict[str, dict[str, Any]] = {
    "Unauthorized": error_response(
        "Missing, invalid or expired access token or DPoP proof (`UNAUTHORIZED`): renew the token or sign in again. "
        "`REAUTH_REQUIRED`: the company sign-in is older than the API allows; renewing the token does not help, sign "
        "in through the company again within `max_age` seconds (also in the body). RFC 9470 challenge in "
        "`WWW-Authenticate`.",
        {"WWW-Authenticate": {**_HEADER_WWW_AUTHENTICATE, "required": True}},
    ),
    "Forbidden": error_response(
        "The token may not do this: a missing scope (`INSUFFICIENT_SCOPE`, with `WWW-Authenticate`), a suspended or "
        "unregistered client or service account, an inactive owner, the user cap of an unreviewed app "
        "(`APP_USER_CAP_REACHED`), or a code specific to the operation.",
        {"WWW-Authenticate": _HEADER_WWW_AUTHENTICATE},
    ),
    "NotFound": error_response("Not found (`NOT_FOUND` or `AUTH_SERVER_NOT_FOUND`)"),
    "Conflict": error_response(
        "`ACCOUNT_NOT_LINKED`: the sign-in is not linked to its FireBIM account, retrying does not help. Other codes "
        "are specific to the operation."
    ),
    "PayloadTooLarge": error_response("Request body too large (`PAYLOAD_TOO_LARGE`)"),
    "RateLimited": error_response(
        "Rate limit exceeded (`RATE_LIMITED`); retry after `Retry-After` seconds",
        {
            "Retry-After": {**_HEADER_RETRY_AFTER, "required": True},
            "X-RateLimit-Limit": {"description": "Requests allowed in the window", "schema": {"type": "integer"}},
            "X-RateLimit-Remaining": {"description": "Requests left in the window", "schema": {"type": "integer"}},
        },
    ),
    "ValidationOrApiError": {
        "description": (
            "The request does not match the schema (`HTTPValidationError`, `detail` is a list), or the API refused "
            "its content (`ApiError`, `detail` is a string and `code` says why)"
        ),
        "content": _body(VALIDATION_OR_API_ERROR_SCHEMA),
    },
    "BadGateway": error_response(
        "The authorization server refused the API's request (`AUTH_SERVER_FORBIDDEN`), or another upstream failed"
    ),
    "ServiceUnavailable": error_response(
        "Not done, retry later: the authorization server cannot be reached (`AUTH_SERVER_UNAVAILABLE`) or is not "
        "configured (`AUTH_SERVER_NOT_CONFIGURED`), or storage accounting is unavailable "
        "(`STORAGE_ACCOUNTING_UNAVAILABLE`). `Retry-After`, when set, says how long to wait.",
        {"Retry-After": _HEADER_RETRY_AFTER},
    ),
    "InsufficientStorage": error_response(
        "Storage limit or user quota reached (`STORAGE_LIMIT_EXCEEDED`, `USER_QUOTA_EXCEEDED`); nothing was written"
    ),
}


def _schemas() -> dict[str, dict[str, Any]]:
    return {
        ERROR_CODE_SCHEMA: {
            "type": "string",
            "enum": list(ERROR_CODES),
            "title": ERROR_CODE_SCHEMA,
            "description": "Machine-readable error code of an `ApiError`. New codes may be added.",
        },
        ERROR_SCHEMA: {
            "type": "object",
            "title": ERROR_SCHEMA,
            "required": ["detail"],
            "properties": {
                "detail": {"type": "string", "title": "Detail", "description": "Human-readable message"},
                "code": {"$ref": f"#/components/schemas/{ERROR_CODE_SCHEMA}"},
            },
            "additionalProperties": True,
            "description": (
                "Error body of the API. `code` is set on the errors listed in `ApiErrorCode`; some errors add fields "
                "of their own."
            ),
        },
        VALIDATION_OR_API_ERROR_SCHEMA: {
            "title": VALIDATION_OR_API_ERROR_SCHEMA,
            "anyOf": [
                {"$ref": f"#/components/schemas/{VALIDATION_SCHEMA}"},
                {"$ref": f"#/components/schemas/{ERROR_SCHEMA}"},
            ],
            "description": "A 422 body: FastAPI's validation error, or an `ApiError` with a string `detail`.",
        },
    }


def _is_fastapi_validation_response(response: dict[str, Any]) -> bool:
    schema = response.get("content", {}).get("application/json", {}).get("schema", {})
    return schema.get("$ref") == f"#/components/schemas/{VALIDATION_SCHEMA}"


def add_error_responses(schema: dict[str, Any], *, rate_limit_exempt_paths: Iterable[str] = ()) -> dict[str, Any]:
    """Add the shared error schemas and responses and, by rule, the error responses of every operation.

    Returns ``schema`` (changed in place)."""
    components = schema.setdefault("components", {})
    schemas = components.setdefault("schemas", {})
    schemas.update(_schemas())
    schemas.setdefault(
        VALIDATION_SCHEMA,
        {
            "type": "object",
            "title": VALIDATION_SCHEMA,
            "properties": {"detail": {"type": "array", "items": {"type": "object"}, "title": "Detail"}},
        },
    )
    components.setdefault("responses", {}).update(RESPONSES)

    exempt = set(rate_limit_exempt_paths)
    for path, operations in schema.get("paths", {}).items():
        manages_apps = path.startswith(APP_MANAGEMENT_PREFIXES)
        for method, operation in operations.items():
            if not isinstance(operation, dict) or "responses" not in operation:
                continue
            responses: dict[str, Any] = operation["responses"]
            # A route's own error response without a body carries the shared one.
            for status, response in responses.items():
                if status[:1] in ("4", "5") and "$ref" not in response and "content" not in response:
                    response["content"] = _body(ERROR_SCHEMA)

            add = responses.setdefault
            authenticated = bool(operation.get("security"))
            writes = method in WRITE_METHODS
            if authenticated:
                add("401", _ref("Unauthorized"))
                add("403", _ref("Forbidden"))
                add("409", _ref("Conflict"))
                add("503", _ref("ServiceUnavailable"))
            if manages_apps:
                add("404", _ref("NotFound"))
                add("502", _ref("BadGateway"))
                add("503", _ref("ServiceUnavailable"))
                # Their domain 422s (invalid metadata, a scope the app did not ask for, a request the authorization
                # server rejected) come from changes, never from reads.
                if method != "get" and ("422" not in responses or _is_fastapi_validation_response(responses["422"])):
                    responses["422"] = _ref("ValidationOrApiError")
            if writes:
                add("413", _ref("PayloadTooLarge"))
                if authenticated and not path.startswith(NO_STORAGE_PREFIXES):
                    add("507", _ref("InsufficientStorage"))
                    add("503", _ref("ServiceUnavailable"))
            if path not in exempt:
                add("429", _ref("RateLimited"))
            operation["responses"] = dict(sorted(responses.items()))
    return schema


__all__ = ["ERROR_CODES", "RESPONSES", "add_error_responses", "error_response"]
