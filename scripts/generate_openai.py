from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from format_openapi import canonical

ROOT_DIR = Path(__file__).resolve().parent.parent


def _set_default_env(name: str, value: str) -> None:
    os.environ.setdefault(name, value)


def _bootstrap_schema_generation_env() -> None:
    # Minimal settings required for importing app.main without real local secrets.
    _set_default_env("POSTGRES_HOST", "localhost")
    _set_default_env("POSTGRES_PORT", "5432")
    _set_default_env("POSTGRES_USER", "postgres")
    _set_default_env("POSTGRES_PASSWORD", "postgres")
    _set_default_env("POSTGRES_DB", "firebim")
    _set_default_env("S3_ENDPOINT_URL", "http://localhost:9000")
    _set_default_env("S3_BUCKET_NAME", "firebim")
    _set_default_env("S3_ACCESS_KEY_ID", "test-access-key")
    _set_default_env("S3_SECRET_ACCESS_KEY", "test-secret-key")
    _set_default_env("S3_REGION", "us-east-1")
    _set_default_env("CELERY_BROKER_URL", "amqp://firebim:firebim@rabbitmq:5672/firebim")
    _set_default_env("CELERY_RESULT_BACKEND", "rpc://")
    _set_default_env("OIDC_ISSUER_URL", "http://localhost:8080/realms/firebim")


def main() -> int:
    sys.path.append(str(ROOT_DIR))
    os.chdir(ROOT_DIR)
    _bootstrap_schema_generation_env()

    from app.main import app

    print("Generating OpenAPI schema...")
    openapi_schema = app.openapi()

    # The canonical form (scripts/format_openapi.py), which the webapp's copy of the spec keeps.
    (ROOT_DIR / "openapi.json").write_text(canonical(json.dumps(openapi_schema)), encoding="utf-8")

    print("OpenAPI schema generated and saved to openapi.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
