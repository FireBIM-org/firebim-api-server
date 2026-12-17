# Stage 1: Build
FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim AS builder

ARG APT_CACHE_BUSTER
# Install curl for healthchecks
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copy dependency files
COPY pyproject.toml uv.lock ./

# Install dependencies
RUN uv sync --package firebim-api-server --no-dev

# Stage 2: Runtime
# Must use the same Python minor version as the builder stage and .python-version:
# the virtualenv is copied over and only works with the interpreter it was built for.
FROM python:3.13-slim-bookworm AS runtime

ARG APT_CACHE_BUSTER
# Patch OS-level vulnerabilities (CVE-2026-28390: libssl3/openssl)
RUN apt-get update && apt-get upgrade -y --no-install-recommends && rm -rf /var/lib/apt/lists/*

# The app runs from /app/.venv. Remove the base image's system pip: it is unused
# at runtime and its vendored packages are flagged by the image scan.
RUN python -m pip uninstall -y pip

WORKDIR /app

# Copy the virtual environment from builder
COPY --from=builder /app/.venv /app/.venv

# Copy application code
COPY app/ /app/app/
COPY alembic/ /app/alembic/
COPY alembic.ini /app
# Realm provisioning and the Authentik user migration, run as Kubernetes Jobs with this image's interpreter
COPY keycloak/provision.py keycloak/realm.yaml /app/keycloak/
COPY scripts/migrate_authentik_users.py /app/scripts/

# Add a non-root user to run the app
RUN addgroup --system --gid 1001 appgroup && \
    adduser --system --uid 1001 appuser

ENV PATH="/app/.venv/bin:$PATH"

ARG GIT_BRANCH=unknown
ARG GIT_COMMIT=unknown
ARG BUILD_TIME=unknown
ENV GIT_BRANCH=$GIT_BRANCH \
    GIT_COMMIT=$GIT_COMMIT \
    BUILD_TIME=$BUILD_TIME

# Switch to non-root user
USER appuser

# Expose the port that FastAPI will run on
EXPOSE 8000

# Command to run the application
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
