"""The id of the request being handled, for log lines (``app.core.log_config``) and the ``X-Request-ID`` header."""

from __future__ import annotations

import re
import uuid
from contextvars import ContextVar, Token

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)

# An incoming X-Request-ID is kept only when it is short and plain (UUIDs and similar ids); it ends up in spans, log
# lines and the response header, so anything else is replaced by a fresh UUID.
_REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9._:-]{1,128}")


def request_id_from_header(value: str | None) -> str:
    """The client's request id when it is safe to propagate, else a new UUID."""
    if value and _REQUEST_ID_PATTERN.fullmatch(value):
        return value
    return str(uuid.uuid4())


def set_request_id(request_id: str) -> Token[str | None]:
    return request_id_var.set(request_id)


def reset_request_id(token: Token[str | None]) -> None:
    request_id_var.reset(token)


def get_request_id() -> str | None:
    return request_id_var.get()
