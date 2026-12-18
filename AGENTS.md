# AGENTS.md — firebim-api-server

FastAPI backend and Celery worker for FireBIM. The frontend is in `firebim-webapp`.

Stack: Python 3.13 with `uv` (not pip or Poetry), PostgreSQL + Alembic, RabbitMQ, S3-compatible storage, Keycloak (OIDC; realm configuration in `keycloak/`, image `docker/keycloak/Dockerfile`).

## Commands

- `make install`: install all dependency groups
- `make dev`: API dev server with reload
- `make up-build`: full local stack in Docker Compose
- `make lint`, `make format`, `make test`: run before committing
- `make openapi`: regenerate `openapi.json` (see API contract below)
- `make migrate`: apply Alembic migrations

## Conventions

- Use type hints everywhere. Be explicit about sync and async boundaries.
- Shared models live in `app/models`. Don't duplicate them.
- Keep S3 document layouts stable; backups and migrations depend on them.

## API contract (`openapi.json`)

`openapi.json` is the contract `firebim-webapp` generates its API client from. It is generated, never edited by hand.

- After any change to routes, parameters, request/response schemas or their descriptions, run `make openapi` and commit the regenerated `openapi.json` in the same PR. CI fails if regenerating changes the file.
- `make openapi` writes the canonical form (`scripts/format_openapi.py`: 2-space indent, non-ASCII written as itself, trailing newline). The webapp keeps a byte-identical copy and checks it with the same script, so keep the two copies of that script the same.
- Say in the PR description that the API contract changed, so the webapp can pick it up.
- Error responses raised outside the route handlers (auth, rate limit, body limit, storage cap, app management) are added to the schema by rule in `app/core/openapi_errors.py`. Every error `code` the API sends must be in its `ERROR_CODES`, and only those; `tests/test_openapi_errors.py` scans `app/` and fails otherwise. Error bodies may carry extra fields, so add new fields rather than changing `detail` or `code`.
- The API contract workflow (`.github/workflows/api-contract.yml`) compares `openapi.json` with the base commit of the PR's test merge using oasdiff and fails on changes that break clients: a removed endpoint or field, a newly required parameter, a narrower or changed type. If the break is intended, add the `breaking-api-change` label and say in the PR description what clients must change. The label does not override a failure of oasdiff itself, such as an unreadable spec. The job summary lists every change.

## Local stack

- `docker-compose.yml` is for local development only. Local and production setups differ on purpose. Don't make them match unless asked.
- A cold start takes 1–2 minutes: the API initialises the database, checks S3 and bootstraps ontologies before serving.
  A container that is `Up` is not ready. Check `docker compose logs --tail=200 api` for `Application startup complete.`, then `http://localhost:8000/health`.
- When startup seems stuck, read the logs before changing code.

## Branches and pull requests

- Never commit to `main` directly. Branch from `main` and open a PR back to `main`.
- A repository ruleset only allows these branch names (lowercase kebab-case); pushes to any other name are rejected:
  - `feature/<description>`: all regular work, including fixes, chores and docs
  - `hotfix/<description>`: urgent fixes for a problem in production
- Reserved for automation; don't create them by hand: `release/*` (Create Release Branch workflow), `dependabot/*`, `copilot/*`.
- `feature/*` branches can't be force-pushed. Add commits instead of rebasing or amending pushed work.
- To fix a release, merge the fix to `main` first, then run the Backport Fix to Release workflow. Don't commit to `release/*` directly.
- PR titles use Conventional Commits (`feat: …`, `fix: …`, `chore: …`, `docs: …`). PRs are squash-merged, so the title becomes the commit on `main`.
- Merging needs passing required checks, a branch that is up to date with `main`, and code-owner approval for files in [.github/CODEOWNERS](.github/CODEOWNERS).
- Every merge to `main` is deployed to staging. Operations cuts production releases; don't create `v*` tags.

## Operations-owned files

These files are listed in [.github/CODEOWNERS](.github/CODEOWNERS) and need review from their owner:
`.github/workflows/`, `.github/dependabot.yml`, `docker/`, `.dockerignore`, `k8s/`, `app/api/health.py`, `app/auth/`, `keycloak/`, `app/api/developer.py`, `app/api/admin_apps.py`, `app/api/admin_organizations.py`, `app/api/authorized_apps.py`, `scripts/migrate_authentik_users.py`, `app/core/`, `app/main.py`, `scripts/generate_openapi.py`, `scripts/format_openapi.py`, `alembic.ini`, `docker-compose.yml`, `Makefile`.

- Change them only when the task requires it, and say so in the PR description.
- A new environment variable or service dependency affects production: add it to `.env.example` and call it out in the PR.
- Keep every endpoint in `app/api/health.py` fast, bounded by timeouts and free of side effects. Kubernetes probes and monitoring call them.
- Never commit secrets. Configuration comes from environment variables.
