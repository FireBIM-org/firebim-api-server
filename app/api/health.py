import asyncio
import logging

import httpx
from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import text

from app.auth.oidc import internal_base_url
from app.core.s3 import BUCKET_NAME, s3_client
from app.models.database import engine
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    """Body of /health and /readyz (documentation only: the routes return it as a JSONResponse)."""

    # "ok", or "degraded" with status 503
    status: str
    # each dependency check's result: "ok", "error" or "no workers responding"
    checks: dict[str, str]


# 200 when every check passes, 503 with the same body when one fails.
HEALTH_RESPONSES: dict[int | str, dict] = {
    200: {"model": HealthResponse},
    503: {"model": HealthResponse, "description": "Service Unavailable"},
}

# Every dependency check gives up after this many seconds. The checks run concurrently, so /health and /readyz
# answer within about this long even when a dependency hangs.
CHECK_TIMEOUT_SECONDS = 2.5
# How long the Celery check waits for the first worker to answer a ping. The ping returns as soon as one
# worker replies; only "no worker at all" waits the full time.
CELERY_PING_TIMEOUT_SECONDS = 2.0


async def _run_check(func):
    return await asyncio.wait_for(asyncio.to_thread(func), timeout=CHECK_TIMEOUT_SECONDS)


def _check_db_sync() -> None:
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))


async def _db_check() -> tuple[str, str, bool]:
    try:
        await _run_check(_check_db_sync)
        return "database", "ok", True
    except Exception as e:
        logger.error("Health check database error: %r", e)
        return "database", "error", False


async def _s3_check() -> tuple[str, str, bool]:
    try:
        await _run_check(lambda: s3_client.head_bucket(Bucket=BUCKET_NAME))
        return "s3", "ok", True
    except Exception as e:
        logger.error("Health check S3 error: %r", e)
        return "s3", "error", False


def _ping_celery_workers() -> list:
    # limit=1: stop collecting replies at the first worker instead of waiting out the timeout for more.
    return celery_app.control.ping(timeout=CELERY_PING_TIMEOUT_SECONDS, limit=1)


async def _celery_check() -> tuple[str, str, bool]:
    try:
        result = await _run_check(_ping_celery_workers)
        if result:
            return "celery", "ok", True
        return "celery", "no workers responding", False
    except Exception as e:
        logger.error("Health check Celery error: %r", e)
        return "celery", "error", False


async def _fetch_auth_server_discovery() -> None:
    # The authorization server's discovery document, from the internal URL the API fetches its keys from.
    async with httpx.AsyncClient() as client:
        resp = await client.get(
            f"{internal_base_url()}/.well-known/openid-configuration", timeout=CHECK_TIMEOUT_SECONDS
        )
        resp.raise_for_status()


async def _auth_server_check() -> tuple[str, str, bool]:
    try:
        # httpx applies its timeout per connect/read step; bound the whole request.
        await asyncio.wait_for(_fetch_auth_server_discovery(), timeout=CHECK_TIMEOUT_SECONDS)
        return "auth_server", "ok", True
    except Exception as e:
        logger.error("Health check authorization server error: %r", e)
        return "auth_server", "error", False


async def dependency_checks() -> list[tuple[str, str, bool]]:
    """``(name, status, ok)`` for the database, S3, Celery and the authorization server, run concurrently and each
    bounded by ``CHECK_TIMEOUT_SECONDS`` (/health, /admin/system)."""
    return list(await asyncio.gather(_db_check(), _s3_check(), _celery_check(), _auth_server_check()))


def _aggregate(results: list[tuple[str, str, bool]] | tuple[tuple[str, str, bool], ...]) -> JSONResponse:
    checks: dict[str, str] = {}
    healthy = True
    for name, check_status, is_ok in results:
        checks[name] = check_status
        if not is_ok:
            healthy = False

    return JSONResponse(
        content={"status": "ok" if healthy else "degraded", "checks": checks},
        status_code=200 if healthy else 503,
    )


@router.get("/livez")
async def livez() -> dict[str, str]:
    """Liveness: answers while the process serves requests. Checks no dependencies."""
    return {"status": "ok"}


@router.get("/readyz", responses=HEALTH_RESPONSES)
async def readyz() -> JSONResponse:
    """Readiness: the database and object storage are reachable. The authorization server and Celery are deliberately
    excluded, so an outage there does not take the API out of rotation."""
    return _aggregate(await asyncio.gather(_db_check(), _s3_check()))


@router.get("/health", responses=HEALTH_RESPONSES)
async def health() -> JSONResponse:
    return _aggregate(await dependency_checks())
