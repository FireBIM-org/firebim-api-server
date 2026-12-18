"""CORS for the configured origins plus the web origins of registered third-party apps.

Two Starlette CORSMiddleware instances share the work:

- the configured origins (BACKEND_CORS_ORIGINS, the official web app) keep ``allow_credentials`` as before;
- the web origins of registered apps that are not suspended, read from ``oauth_apps`` and cached for
  REGISTERED_ORIGINS_TTL_SECONDS, get CORS without credentials. Third-party frontends send their access token in the
  Authorization header (Bearer or DPoP), never cookies, so they need no credentialed CORS, and leaving it off means
  a registered origin can never make the browser send cookies to the API.

A request whose Origin is not a configured origin triggers at most one database read per TTL (in the threadpool);
a request from an unknown origin gets no CORS headers (its preflight fails).
Both instances allow every request header, including ``DPoP``, and expose EXPOSE_HEADERS, so a browser client can
read why a token or DPoP proof was refused (``WWW-Authenticate``), when to retry (``Retry-After``) and a DPoP nonce
should the API ever require one (``DPoP-Nonce``).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger(__name__)

REGISTERED_ORIGINS_TTL_SECONDS = 30.0
# After a failed read, try again this soon (the last known origins stay in use meanwhile).
REGISTERED_ORIGINS_RETRY_SECONDS = 5.0
EXPOSE_HEADERS = ("WWW-Authenticate", "Retry-After", "X-Request-ID", "DPoP-Nonce")


def load_registered_origins() -> set[str]:
    """Web origins of every registered app that is not suspended."""
    from app.models import database
    from app.models.models import OAuthApp

    with Session(database.engine) as session:
        rows = session.execute(select(OAuthApp.web_origins).where(OAuthApp.status != "suspended")).scalars()
        return {str(origin).rstrip("/") for origins in rows for origin in (origins or [])}


class RegisteredOriginsCORSMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        static_origins: Iterable[str],
        loader: Callable[[], set[str]] = load_registered_origins,
        ttl_seconds: float = REGISTERED_ORIGINS_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.app = app
        self.static_origins = frozenset(origin.rstrip("/") for origin in static_origins)
        self.static = CORSMiddleware(
            app,
            allow_origins=sorted(self.static_origins),
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=EXPOSE_HEADERS,
        )
        self.loader = loader
        self.ttl_seconds = ttl_seconds
        self.clock = clock
        self.registered: frozenset[str] = frozenset()
        self.registered_cors = self._registered_cors(self.registered)
        self.expires_at = 0.0

    def _registered_cors(self, origins: frozenset[str]) -> CORSMiddleware:
        return CORSMiddleware(
            self.app,
            allow_origins=sorted(origins),
            allow_credentials=False,
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=EXPOSE_HEADERS,
        )

    async def registered_origins(self) -> frozenset[str]:
        if self.clock() >= self.expires_at:
            try:
                origins = frozenset(await run_in_threadpool(self.loader))
                self.expires_at = self.clock() + self.ttl_seconds
            except Exception:
                logger.warning("Could not read the registered apps' web origins for CORS", exc_info=True)
                origins = self.registered
                self.expires_at = self.clock() + REGISTERED_ORIGINS_RETRY_SECONDS
            if origins != self.registered:
                self.registered = origins
                self.registered_cors = self._registered_cors(origins)
        return self.registered

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            origin = Headers(scope=scope).get("origin")
            if origin is not None and origin not in self.static_origins and origin in await self.registered_origins():
                await self.registered_cors(scope, receive, send)
                return
        await self.static(scope, receive, send)

    def invalidate(self) -> None:
        """Read the registered origins again on the next cross-origin request."""
        self.expires_at = 0.0


__all__ = ["EXPOSE_HEADERS", "RegisteredOriginsCORSMiddleware", "load_registered_origins"]
