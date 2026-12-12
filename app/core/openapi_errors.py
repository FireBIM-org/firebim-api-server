"""Error responses in the OpenAPI schema.

Most error responses are produced outside the route handlers (the auth dependency, the rate limiter, the body size
limit, the storage cap), so FastAPI does not know them. ``add_error_responses`` adds them to the generated schema by
rule, so clients generated from ``openapi.json`` see every error a route can return and its body:
``{"detail": "...", "code": "<ApiErrorCode>"}`` (``code`` is absent on plain HTTP errors such as a 401 or 404).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

ERROR_SCHEMA = "ApiError"
ERROR_CODE_SCHEMA = "ApiErrorCode"

# Every `code` the API sends (app/core/errors.py ApiError subclasses and raise sites). Kept in sync by a test.
ERROR_CODES: tuple[str, ...] = (
    "RATE_LIMITED",
    "PAYLOAD_TOO_LARGE",
    "STORAGE_LIMIT_EXCEEDED",
    "USER_QUOTA_EXCEEDED",
    "STORAGE_ACCOUNTING_UNAVAILABLE",
    "FORBIDDEN",
    "CANNOT_DEACTIVATE_SELF",
    "RECONCILE_IN_PROGRESS",
    "RECONCILE_FAILED",
)

WRITE_METHODS = frozenset({"post", "put", "patch"})
# Writes under these prefixes change only the database, never accounted storage.
NO_STORAGE_PREFIXES = ("/admin", "/users", "/auth")


def error_response(description: str) -> dict[str, Any]:
    """An OpenAPI response with the shared error body."""
    return {
        "description": description,
        "content": {"application/json": {"schema": {"$ref": f"#/components/schemas/{ERROR_SCHEMA}"}}},
    }


def _rate_limited() -> dict[str, Any]:
    response = error_response("Rate limit exceeded (`RATE_LIMITED`); retry after `Retry-After` seconds")
    response["headers"] = {
        "Retry-After": {"description": "Seconds until a request is allowed again", "schema": {"type": "integer"}},
        "X-RateLimit-Limit": {"description": "Requests allowed in the window", "schema": {"type": "integer"}},
        "X-RateLimit-Remaining": {"description": "Requests left in the window", "schema": {"type": "integer"}},
    }
    return response


def add_error_responses(schema: dict[str, Any], *, rate_limit_exempt_paths: Iterable[str] = ()) -> dict[str, Any]:
    """Add the shared error schema and, by rule, the error responses of every operation. Responses a route declares
    itself are kept. Returns ``schema`` (changed in place)."""
    components = schema.setdefault("components", {}).setdefault("schemas", {})
    components[ERROR_CODE_SCHEMA] = {
        "type": "string",
        "enum": list(ERROR_CODES),
        "title": ERROR_CODE_SCHEMA,
        "description": "Machine-readable error code of an `ApiError`.",
    }
    components[ERROR_SCHEMA] = {
        "type": "object",
        "title": ERROR_SCHEMA,
        "required": ["detail"],
        "properties": {
            "detail": {"type": "string", "title": "Detail", "description": "Human-readable message"},
            "code": {"$ref": f"#/components/schemas/{ERROR_CODE_SCHEMA}"},
        },
        "description": "Error body of the API. `code` is set on the errors listed in `ApiErrorCode`.",
    }

    exempt = set(rate_limit_exempt_paths)
    for path, operations in schema.get("paths", {}).items():
        for method, operation in operations.items():
            if not isinstance(operation, dict) or "responses" not in operation:
                continue
            responses: dict[str, Any] = operation["responses"]
            add = responses.setdefault
            if operation.get("security"):
                add("401", error_response("Missing, invalid or expired bearer token"))
            if path.startswith("/admin"):
                add("403", error_response("The caller is not an admin (`FORBIDDEN`)"))
            if method in WRITE_METHODS:
                add("413", error_response("Request body too large (`PAYLOAD_TOO_LARGE`)"))
                if not path.startswith(NO_STORAGE_PREFIXES):
                    add(
                        "507",
                        error_response(
                            "Storage limit or user quota reached (`STORAGE_LIMIT_EXCEEDED`, "
                            "`USER_QUOTA_EXCEEDED`); nothing was written"
                        ),
                    )
                    add(
                        "503",
                        error_response(
                            "Storage accounting unavailable (`STORAGE_ACCOUNTING_UNAVAILABLE`); "
                            "the write was not attempted, retry later"
                        ),
                    )
            if path not in exempt:
                add("429", _rate_limited())
    return schema


__all__ = ["ERROR_CODES", "ERROR_SCHEMA", "add_error_responses", "error_response"]
