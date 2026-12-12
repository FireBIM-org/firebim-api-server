"""ASGI middleware giving every request an id: in log lines, on the request span and in the X-Request-ID header."""

from __future__ import annotations

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.observability import request_id_from_header, reset_request_id, set_request_id
from app.core.telemetry import set_request_id_attribute


class RequestIdMiddleware:
    """Plain ASGI rather than ``BaseHTTPMiddleware``: the id stays set for the whole request, including while the
    response is being sent, which is when uvicorn writes its access log line. ``request.state.request_id`` holds it for
    the error handlers (app/core/errors.py)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = request_id_from_header(Headers(scope=scope).get("x-request-id"))
        scope.setdefault("state", {})["request_id"] = request_id
        set_request_id_attribute(request_id)

        async def send_with_request_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        token = set_request_id(request_id)
        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            reset_request_id(token)


__all__ = ["RequestIdMiddleware"]
