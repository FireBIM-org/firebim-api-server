import logging
from contextlib import asynccontextmanager
from typing import Any

from botocore.exceptions import ClientError
from fastapi import FastAPI

from app.api.admin import router as admin_router
from app.api.admin_apps import router as admin_apps_router
from app.api.admin_organizations import router as admin_organizations_router
from app.api.authorized_apps import router as authorized_apps_router
from app.api.build_info import router as build_info_router
from app.api.checks import public_router as checks_public_router
from app.api.checks import router as checks_router
from app.api.demo import router as demo_router
from app.api.developer import router as developer_router
from app.api.graphs import public_router as graph_public_router
from app.api.graphs import router as graph_router
from app.api.health import router as health_router
from app.api.ids import router as ids_router
from app.api.lexicon import router as lexicon_router
from app.api.models import router as models_router
from app.api.ontologies import router as ontologies_router
from app.api.rulebuilder import router as rulebuilder_router
from app.api.rules import public_router as rules_public_router
from app.api.rules import router as rules_router
from app.auth.router import router as auth_router
from app.auth.token_identity import verify_token_subject
from app.core.body_limit import BodySizeLimitMiddleware
from app.core.config import settings
from app.core.cors import RegisteredOriginsCORSMiddleware
from app.core.errors import install_error_handlers
from app.core.log_config import configure_logging
from app.core.metrics import register_usage_gauges
from app.core.openapi_errors import add_error_responses
from app.core.rate_limit import EXEMPT_PATHS, RateLimitMiddleware
from app.core.request_id import RequestIdMiddleware
from app.core.s3 import BUCKET_NAME, s3_client
from app.core.security_headers import SecurityHeadersMiddleware
from app.core.telemetry import (
    API_SERVICE_NAME,
    init_telemetry,
    instrument_fastapi_app,
    service_name_for,
)
from app.models.database import init_db
from app.storage.demo_content_bootstrap import bootstrap_default_demo_content
from app.storage.ontology_bootstrap import bootstrap_default_ontologies
from app.storage.ontology_repository import OntologyRepository
from app.storage.reconcile import start_startup_reconcile

logger = logging.getLogger(__name__)
configure_logging(service_name_for(API_SERVICE_NAME))


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    logger.info("Database tables created successfully")
    # run_migrations()

    try:
        s3_client.head_bucket(Bucket=BUCKET_NAME)
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "404":
            if settings.S3_ENDPOINT_URL:
                # Only auto-create buckets for S3-compatible services (e.g. the local SeaweedFS)
                s3_client.create_bucket(Bucket=BUCKET_NAME)
            else:
                raise RuntimeError(
                    f"S3 bucket '{BUCKET_NAME}' does not exist. "
                    "When using external S3, buckets must be pre-provisioned."
                ) from exc
        else:
            raise

    if settings.STORAGE_RECONCILE_ON_STARTUP:
        # Best effort and non-blocking; a pg advisory lock keeps replicas from listing the bucket twice.
        start_startup_reconcile()

    if settings.ENVIRONMENT == "local":
        seeded_ontologies = bootstrap_default_ontologies(OntologyRepository())
        logger.info(
            "Ontology bootstrap completed: %d of %d published or updated",
            sum(1 for result in seeded_ontologies if result["seeded"]),
            len(seeded_ontologies),
        )
        if settings.SEED_DEMO_CONTENT:
            seeded_demo_content = bootstrap_default_demo_content()
            logger.info("Demo content bootstrap completed: %d graphs and rules published", len(seeded_demo_content))
        else:
            logger.info("Demo content bootstrap skipped (SEED_DEMO_CONTENT=false)")

    yield


def api_docs_urls(enabled: bool) -> dict[str, str | None]:
    """FastAPI docs/schema URLs; all None when ENABLE_API_DOCS is off."""
    if not enabled:
        return {"docs_url": None, "redoc_url": None, "openapi_url": None}
    return {"docs_url": "/docs", "redoc_url": "/redoc", "openapi_url": "/openapi.json"}


DOCS_SIGN_IN_INTRO = (
    "**Try the API on this page:** press **Authorize**, then **Authorize** under *FireBIMSignIn*, and sign in with "
    "your FireBIM account. *Try it out* then sends requests as you, on your own data.\n\n"
    "To call the API from your own code, register an app or a service account on the developer page of the FireBIM "
    "web app."
)


def docs_sign_in_settings(client_id: str) -> dict[str, Any]:
    """The /docs sign-in (app/auth/jwt.py, docs_sign_in_scheme): Swagger UI's OAuth settings and the page's intro.
    Nothing without a client id."""
    if not client_id:
        return {}
    return {
        "description": DOCS_SIGN_IN_INTRO,
        "swagger_ui_init_oauth": {
            "clientId": client_id,
            "usePkceWithAuthorizationCodeGrant": True,
            "appName": "FireBIM API",
        },
    }


app = FastAPI(
    title="FireBIM API",
    lifespan=lifespan,
    **api_docs_urls(settings.ENABLE_API_DOCS),
    **docs_sign_in_settings(settings.API_DOCS_CLIENT_ID),
)
install_error_handlers(app)

# No-op unless OTEL_EXPORTER_OTLP_ENDPOINT is set. Must run before the app serves (the middleware stack is built then).
if init_telemetry(API_SERVICE_NAME):
    instrument_fastapi_app(app)
    register_usage_gauges()

app.include_router(auth_router)
app.include_router(build_info_router)
app.include_router(graph_public_router)
app.include_router(graph_router)
app.include_router(models_router)
app.include_router(ids_router)
app.include_router(lexicon_router)
app.include_router(ontologies_router)
app.include_router(rulebuilder_router)
app.include_router(rules_public_router)
app.include_router(rules_router)
app.include_router(checks_public_router)
app.include_router(checks_router)
app.include_router(health_router)
app.include_router(admin_router)
app.include_router(admin_apps_router)
app.include_router(admin_organizations_router)
app.include_router(developer_router)
app.include_router(demo_router)
app.include_router(authorized_apps_router)


def _openapi_with_error_responses() -> dict:
    """FastAPI's schema plus the error responses produced outside the route handlers (app/core/openapi_errors.py)."""
    if app.openapi_schema is None:
        app.openapi_schema = add_error_responses(FastAPI.openapi(app), rate_limit_exempt_paths=EXEMPT_PATHS)
    return app.openapi_schema


app.openapi = _openapi_with_error_responses

origins = settings.all_cors_origins

if settings.ENVIRONMENT == "local":
    origins.extend(
        [
            "http://localhost",
            "https://localhost",
            "http://localhost:80",
            "https://localhost:443",
            "http://localhost:3000",
            "https://localhost:3000",
        ]
    )

logger.info("CORS origins: %s", origins)

# Middleware added later wraps the ones added earlier. Resulting order, outermost first:
# security headers -> request id -> CORS -> rate limit -> body size limit -> routes.
# Rate limiting sits inside CORS so browsers can read 429 responses; the body limit only runs for admitted requests.
app.add_middleware(
    BodySizeLimitMiddleware,
    max_json_body_bytes=settings.MAX_JSON_BODY_BYTES,
    max_upload_bytes=settings.MAX_UPLOAD_BYTES,
)
app.add_middleware(
    RateLimitMiddleware,
    enabled=settings.RATE_LIMIT_ENABLED,
    default=settings.RATE_LIMIT_DEFAULT,
    expensive=settings.RATE_LIMIT_EXPENSIVE,
    anon=settings.RATE_LIMIT_ANON,
    trusted_proxy_cidrs=settings.trusted_proxy_cidrs,
    token_verifier=verify_token_subject,
)
# The configured origins plus the web origins of registered third-party apps (app/core/cors.py).
app.add_middleware(RegisteredOriginsCORSMiddleware, static_origins=origins)


app.add_middleware(RequestIdMiddleware)


app.add_middleware(SecurityHeadersMiddleware)
