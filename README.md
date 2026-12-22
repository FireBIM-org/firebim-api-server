# FireBIM API server
[![Build & Push Image](https://github.com/FireBIM-org/firebim-api-server/actions/workflows/build-image.yml/badge.svg)](https://github.com/FireBIM-org/firebim-api-server/actions/workflows/build-image.yml)
[![CI](https://github.com/FireBIM-org/firebim-api-server/actions/workflows/ci.yml/badge.svg)](https://github.com/FireBIM-org/firebim-api-server/actions/workflows/ci.yml)

This repository is solely for API-specific code for deployment to a server.
FireBIM business logic does **not** belong in this repository.
This repository depends on other FireBIM repositories for the logic. `firebim-api-server` is intentionally thin on its own.

## Prerequisites

- **Python 3.12** or higher
- **UV** package manager ([installation guide](https://docs.astral.sh/uv/))
- **Docker**

## Getting started (using Docker Compose)

1. Clone the repository
2. Copy `.env.example` to `.env`
3. Start all services:

```bash
make up-build
```

4. Wait for the API to become ready before using the UI.

The API container can be `Up` before the FastAPI app is actually ready to serve requests.
On a real cold start, local startup can take around 1-2 minutes because the app:
- initializes the database
- checks or creates the S3 bucket
- publishes the bundled ontologies (including the IFC-scale ones) into S3-backed graph storage
- publishes the demo graphs and demo rules, unless `SEED_DEMO_CONTENT=false`

The ontology and demo seeding only runs with `ENVIRONMENT=local` (the default).

Good readiness checks are:

```bash
docker compose logs --tail=200 api
```

Wait until you see:

```text
Application startup complete.
```

Or use:

```bash
curl http://localhost:8000/readyz
curl http://localhost:8000/health
```

`GET /livez` (process is serving, no dependency checks) and `GET /readyz` (database and S3 reachable) are meant
for Kubernetes liveness and readiness probes. `GET /health` additionally checks Celery and the authorization server
(its OIDC discovery document, reported as `auth_server`) and is meant
for humans and blackbox monitoring, not for probes. The checks run concurrently and each gives up after 2.5 s, so
all three endpoints answer within about 2.5 s even when a dependency hangs.

5. Access the services:
- Backend API: http://localhost:8000
- Swagger UI: http://localhost:8000/docs
- Keycloak: http://localhost:8180, realm `firebim` (issuer `http://localhost:8180/realms/firebim`). The admin console
  is http://localhost:8180/admin (`admin` / `admin`, master realm). `keycloak-provision` applies `keycloak/realm.yaml`
  and `keycloak/local.yaml` at every `up`; re-run it after changing them: `docker compose run --rm keycloak-provision`.
  Test users (password `Firebim-Local-1`, or `LOCAL_USER_PASSWORD`): `admin@firebim.test` (administrator),
  `dev@firebim.test` and `bob@acme.test`. The admin pages ask for a one-time code: the admin sets up an authenticator
  app at the first one, or set `LOCAL_ADMIN_OTP_SECRET` before the first `up` for a fixed secret.
  The official web client `firebim-web` is registered for the web app at `FIREBIM_WEB_URL` (`http://localhost:3000`).
  Keycloak runs from the image every environment uses (`docker/keycloak/Dockerfile`, in development mode here), which
  switches SAML identity providers off; see `keycloak/README.md`.
- RabbitMQ Management: http://localhost:15672 (`firebim` / `firebim`)
- S3 (SeaweedFS): http://localhost:8333 (`firebim-local` / `firebim-local-secret` from `.env.example`)
- SeaweedFS Admin UI: http://localhost:12535 and Filer UI with the stored files:
  http://localhost:8888/buckets/firebim/ (both without login, so only on localhost)
- Mailpit (email UI): http://localhost:8025

## Local development notes

- The included Docker Compose setup is for local development only.
- Local mode and production mode are intentionally not the same: only local mode seeds ontologies and demo content at startup.
- `docker compose ps` only tells you that the container is running, not that the FastAPI app has completed startup.
  If `localhost:8000` closes the connection, wait for `Application startup complete.` in the API log (see step 4) before assuming startup failed.
- RabbitMQ runs as its own `rabbitmq` user. If it exits with `.erlang.cookie: eacces` (a volume left over from an
  older start, mostly with Podman), remove its volume once: `docker compose rm -sf rabbitmq && docker volume rm
  firebim-api-server_rabbitmq_data`.

### Local S3 storage (SeaweedFS)

The compose stack uses [SeaweedFS](https://github.com/seaweedfs/seaweedfs) (service `s3`, `weed mini`) as its
S3-compatible storage. It replaced MinIO in December 2026: MinIO stopped publishing its community Docker images, so
`minio/minio` could no longer be pulled and the stack did not start. SeaweedFS is Apache-2.0 licensed, runs as a
single container and covers everything the API uses (objects, listings, multipart uploads, creating the bucket).
Deployed environments use external S3 and are not affected.

If you created your `.env` before the switch, update the S3 settings to the new defaults from `.env.example`:

```bash
S3_ENDPOINT_URL=http://s3:8333
S3_ACCESS_KEY_ID=firebim-local
S3_SECRET_ACCESS_KEY=firebim-local-secret
```

Files stored in the old MinIO volume are not migrated (the API creates the bucket and seeds the demo content again
at startup; uploaded models have to be uploaded again). Remove the old volume with
`docker volume rm firebim-api-server_minio_data`.

### Keycloak data

Local Keycloak data lives in the `keycloak` database of the compose PostgreSQL and is disposable: provisioning
recreates the realm, its clients and the test users. To start over, drop the database and start again (the FireBIM
database is kept):

```bash
docker compose stop keycloak
docker compose exec postgres psql -U postgres -d firebim -c "DROP DATABASE keycloak" -c "CREATE DATABASE keycloak OWNER keycloak"
docker compose up -d
```

A `postgres_data` volume from the Authentik era has no `keycloak` database or user: create them once with
`docker compose exec -T postgres bash < docker/initdb/01-create-keycloak-db.sh`, or recreate the volume. The old
`authentik` database is no longer used.

### Database migrations

Only the Alembic migrations in `alembic/versions/` make the database schema. The API does not create tables, and it
refuses to start on a database that lacks migrations it needs ("The database is at revision ... but this code needs
..."). Docker Compose runs them in the `migrate` service before the API and the worker start. When you run the API
outside Compose, run them yourself:

```bash
make migrate   # uv run alembic upgrade head
```

To change the schema, change the models in `app/models/models.py`, then generate a revision and read it before
committing (autogenerate misses some changes, such as renames, which it writes as a drop and an add):

```bash
uv run alembic revision --autogenerate -m "Add the thing"
```

CI's Migrations job fails when the models and the schema the migrations make differ, and when a downgrade fails.
`tests/test_alembic_heads.py` fails when two revisions share a parent: point the newer one's `down_revision` at the
other.

Deployments run `alembic upgrade head` as a Job before each rollout (firebim-deploy). Pods of the previous release keep
serving against the new schema until the rollout finishes, so a revision must keep the previous release working: add
columns nullable or with a server default, and drop or rename them only in a later release that no longer uses them.

The migrations start at the baseline `5b7e1c9d2a34`, the whole schema as staging and production had it. A local
database made before then by the API's former `create_all` either has no `alembic_version` table or one at a revision
that no longer exists. If its schema is current, stamp it with `uv run alembic stamp --purge 5b7e1c9d2a34` and upgrade;
otherwise recreate it (`docker compose down -v` removes all local data).

### Updating `openapi.json`

Do not edit `openapi.json` manually.

To update `openapi.json` run:

```bash
make openapi
```

Always run this before committing if making changes to the API. CI regenerates the file and fails if it differs from the committed one.

### Lint and format

To lint and format all Python code run:

```bash
make format
```

Always run this before committing.

### Full local verification

To run the same checks as CI in a Linux container, run:

```bash
docker run --rm -v ${PWD}:/app -w /app -e UV_PROJECT_ENVIRONMENT=/tmp/venv \
  ghcr.io/astral-sh/uv:python3.13-bookworm-slim \
  sh -lc "uv sync --frozen && uv run ruff format --check . && uv run ruff check . && uv run pytest -q"
```

`UV_PROJECT_ENVIRONMENT` keeps the container's virtualenv out of your local `.venv`, and `--frozen` stops `uv` from rewriting `uv.lock`.
The tests need no running services: they use an in-memory SQLite database and mock S3, Celery and the authorization
server.

## Syncing ontologies from a public registry

Ontology releases (FBO core, the national FBO modules, the FBO → IFC mapping, and the IFC/RIR reference
ontologies) are published on https://firebim.org/documentation/ontologies/ as versioned, credential-free
static files with a JSON index. This API can pull them into its own ontology store:

| Endpoint | Auth | Purpose |
| --- | --- | --- |
| `GET /ontologies` | no | Discover every ontology family/country currently published in this API |
| `GET /ontologies/sync/source` | no | Default registry URL (`ONTOLOGY_REGISTRY_URL`) |
| `POST /ontologies/sync/preview` | yes | Fetch the index and report per version: `publish`, `update`, `current` or `skip` – publishes nothing |
| `POST /ontologies/sync` | yes | Publish every version that is missing locally (and, with `overwrite: true`, versions whose content or status changed) |

Request body (all fields optional):

```json
{
  "source_url": "https://firebim.org/documentation/ontologies/index.json",
  "families": ["fbo"],
  "countries": ["dk", "core"],
  "selections": ["fbo/dk/2026.09.04"],
  "include_unlisted": true,
  "latest_only": false,
  "overwrite": false,
  "dry_run": false
}
```

Synced versions land in the same place as manually published ones
(`GET /ontologies/{family}/{country}/versions`, newest first). Content integrity is verified against the
registry's `sha256` before publishing. To sync from another site, point `source_url` at any index that
follows the same format (see `app/ontologies/registry_sync.py` for the schema); relative `ttl_url`s are
resolved against the index's `base_url`.

A user-supplied `source_url` (anything other than `ONTOLOGY_REGISTRY_URL`) and every URL its index lists are
only fetched from public http(s) hosts: URLs with credentials, and hosts that resolve to private, loopback,
link-local or other internal addresses, are refused with 400, and each redirect hop is checked again. The request
goes to an address that passed the check rather than to the hostname, so a second DNS answer (DNS rebinding)
cannot point it at an internal host, and proxy settings from the environment are ignored. Set
`ONTOLOGY_SYNC_ALLOWED_HOSTS` (comma list, `.example.org` matches subdomains) to restrict the hosts further.
Fetches from such sources are also bounded: a response larger than `ONTOLOGY_SYNC_MAX_FETCH_BYTES` (50 MiB) is
abandoned, and `ONTOLOGY_SYNC_TIMEOUT_SECONDS` is the deadline for each whole fetch, redirects included.

## Authentication, limits and hardening

`/graphs`, `/rules` and `/checks` require an access token (except their `/health` probes), like `/ifc-models`,
`/ids-files`, `/rulebuilder` and the write endpoints of `/ontologies` and `/lexicon`. `/graphs` only lists and
samples the IFC models of the current user. `GET /livez`, `/readyz`, `/health` and `/build-info` are public.

The design behind this section, with the reasons and the alternatives that were considered, is in
[docs/auth-design.md](docs/auth-design.md).

### Access tokens, principals and scopes

The API is a resource server for one OpenID Connect authorization server (Keycloak). It accepts only that server's
JWT access tokens (`app/auth/oidc.py`): signed with RS256, ES256 or PS256 by a key from the JWKS that discovery at
`OIDC_INTERNAL_URL` names (endpoint paths are re-based onto that origin, so keys can come from an in-cluster URL),
with `iss` = `OIDC_ISSUER_URL`, `aud` containing `OIDC_AUDIENCE`, and not expired (with 10 seconds of leeway for
clock differences on `exp`, `iat` and `nbf`). Tokens bound to a key with DPoP
(RFC 9449, a `cnf.jkt` claim) must be sent as `Authorization: DPoP <token>` with a `DPoP` proof header whose `htu`
is `API_PUBLIC_URL` plus the request path (`app/auth/dpop.py`); other tokens as `Authorization: Bearer <token>`.
Each accepted proof is recorded in the table `dpop_proofs` until it expires (`app/auth/dpop_replay.py`), so every
API replica refuses a proof that any replica has seen. A refused token gets 401 with `WWW-Authenticate` challenges for
both schemes; a missing scope gets 403 with the challenge on the scheme the token came with. When the signing keys
cannot be fetched the answer is 503 `AUTH_SERVER_UNAVAILABLE` with `Retry-After`, not 401: the token is not at fault,
and a client should retry rather than sign the user in again.

#### Company sign-ins expire after a day

A user who signs in through a company's identity provider keeps a Keycloak session of up to 30 days idle, and an
app's offline tokens up to 60 days, which would outlast their removal at the company. In every client's access
tokens, the claim `idp` names the identity provider the session was signed in with, and `auth_time` gives when. Both
come from Keycloak's built-in client scope `basic`, to which `keycloak/provision.py` adds the `idp` mapper, and which
every client has: without it a user token has no `sub`, and the API refuses it. When `idp` is a company's provider (any alias not in `SOCIAL_IDENTITY_PROVIDERS`) and the sign-in is older than
`COMPANY_SIGN_IN_MAX_AGE_SECONDS` (default 86400; 0 = off), every authenticated route answers 401 `REAUTH_REQUIRED`,
before any other check (`app/auth/sign_in_age.py`). A token with `idp` but no usable `auth_time` gets the same answer.
The answer follows RFC 9470:

```
WWW-Authenticate: DPoP error="insufficient_user_authentication", error_description="A more recent sign-in through your company is required", max_age="86400"
{"detail": "...", "code": "REAUTH_REQUIRED", "max_age": 86400}
```

A refresh does not help, because it keeps `auth_time`. The client authorizes again in a top-level page with
`max_age=<max_age>` and `login_hint=<the user's address>`; the web app does so without the admin scope. While the user is still signed
in at the company, that passes through the company's provider with no page and keeps the Keycloak session; the old
refresh token then also yields tokens with the new `auth_time`. Once the company has removed the user, the sign-in
fails there. Tested on 26.8.3:

- with `prompt=none`, a request with `max_age` past the limit always answers `login_required`, with or without the
  Keycloak and company cookies;
- a request for the admin scope with `max_age` asks for a password, which a company user does not have. Sign in again
  first, then step up;
- without `login_hint`, a request with `max_age` shows the password page with the address filled in. A company user
  gets through only with "Restart login" and the address typed again;
- the device flow ignores `max_age`, `prompt` and `login_hint`, so a device sign-in keeps the browser session's
  `auth_time`. After a fresh sign-in in the same browser, for example in the web app, a device sign-in is accepted
  again;
- an offline token takes the new `auth_time` while the online session it came from is alive, but a Keycloak restart
  restores the one it was issued with. Plan on authorizing again for a new offline token.

Service accounts (client credentials) and password and social sign-ins are not limited. Every client's tokens show
the alias of the company's provider in `idp`.

`get_current_user` (`app/auth/jwt.py`) resolves a principal (`app/auth/principal.py`) and routes check it, never raw
claims:

| Principal | Recognised by | Acts on | Refused when |
| --- | --- | --- | --- |
| `user` | `users.subject` = token `sub` (created on first use) | their own data | the client (`azp`) is a suspended or unregistered third-party app (`CLIENT_SUSPENDED`, `UNREGISTERED_CLIENT`), or an unapproved app is at its user cap (`APP_USER_CAP_REACHED`) |
| `personal_service_account` | `service_accounts.subject` = token `sub` | its owner's data and permissions | suspended, or the owner is inactive in the API or disabled in Keycloak (`OWNER_INACTIVE`; checked through the Admin REST API, remembered for 60 seconds, 503 `AUTH_SERVER_UNAVAILABLE` when Keycloak cannot be asked) |
| `organization_service_account` | `service_accounts.subject` = token `sub` | its own user row; only roles assigned to it | suspended |

A client-credentials token (it carries `client_id`) whose subject is not a registered service account is refused
(`UNREGISTERED_SERVICE_ACCOUNT`). Clients in `OFFICIAL_CLIENT_IDS` need no registration.

Every authenticated route needs the scope of its router (`app/auth/scopes.py`), or 403 `INSUFFICIENT_SCOPE`:

| Routes | Read (GET, and POSTs that only compute or read) | Write |
| --- | --- | --- |
| `/ifc-models`, `/ids-files` | `models:read` | `models:write` |
| `/rules`, `/rulebuilder`, `/graphs` | `rules:read` (the graphs of IFC models also `models:read`) | `rules:write` |
| `/checks` | `checks:run` | `checks:run` |
| `/ontologies`, `/lexicon` (authenticated routes) | `ontologies:read` | `ontologies:write` |
| `GET /demo/approved` | `demo:approved` | |

Every scope is in the open tier except `demo:approved`, the only approval-tier scope: a read-only demonstration that
an approved app (and the official web app) can obtain and an unapproved one cannot, so that third-party examples can
exercise the approval path. The tiers live in Keycloak (`keycloak/realm.yaml`).

`/users/me` returns the user with `is_admin` (in `ADMIN_GROUP`), `admin_session` (this token passes the admin checks)
and the token's `scopes`. `GET /users/me/authorized-apps` lists the third-party apps the user approved on the consent
screen, with the scopes they hold in plain words; `DELETE /users/me/authorized-apps/{client_id}` withdraws the
approval and revokes the app's offline tokens. Both are for the official web app only (403 `FIRST_PARTY_ONLY`).
An administrator's account is out of the API's reach in Keycloak, so for them the withdrawal answers 403
`USE_ACCOUNT_CONSOLE` with the address of Keycloak's account console, where they withdraw it themselves.

| Setting | Default | Effect |
| --- | --- | --- |
| `OIDC_ISSUER_URL` | `https://auth.firebim.org/realms/firebim` | Required `iss` |
| `OIDC_INTERNAL_URL` | empty (= issuer) | Where discovery and the JWKS are fetched |
| `OIDC_AUDIENCE` | `api.firebim.org` | Required in `aud` |
| `OIDC_ADMIN_SCOPE` | `firebim:admin` | Scope admin endpoints require |
| `ADMIN_GROUP` | `firebim-admins` | Group (token `groups` claim) admin endpoints require |
| `ADMIN_REQUIRED_ACR` | `mfa` | Comma list of `acr` values admin endpoints accept (step-up); empty = no check |
| `API_PUBLIC_URL` | empty (= the request URL) | Public base URL of the API (scheme and host), for the DPoP `htu` check |
| `OFFICIAL_CLIENT_IDS` | `firebim-web` | First-party clients: no registration, no user cap, may use `/developer` |
| `UNAPPROVED_APP_USER_CAP` | `25` | Distinct users an unapproved app may have |
| `AUTH_SERVER_ADMIN_URL`, `AUTH_SERVER_TOKEN_URL` | empty | The realm's Admin REST API base and token endpoint |
| `AUTH_SERVER_ADMIN_CLIENT_ID`, `AUTH_SERVER_ADMIN_CLIENT_SECRET` | `firebim-api-admin`, empty | Client credentials of the admin service account |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM` | empty, `587`, empty, empty, empty | Mail to users whom company onboarding moved. Requires `SMTP_HOST` and `SMTP_FROM`. |
| `SMTP_STARTTLS`, `SMTP_SSL` | `true`, `false` | Use STARTTLS on port 587. For implicit TLS on port 465 set `SMTP_STARTTLS=false` and `SMTP_SSL=true`. Disable both only for local testing. |

### Developer endpoints

**For app developers: company sign-ins last a day.** When a user signed in through their company's sign-in, the API
accepts their tokens for `COMPANY_SIGN_IN_MAX_AGE_SECONDS` (24 hours) after that sign-in, whatever the app. After
that every call answers 401 `REAUTH_REQUIRED` with `WWW-Authenticate: Bearer error="insufficient_user_authentication",
max_age="86400"` (or the `DPoP` scheme). Refreshing the token does not help, offline tokens included. Send the user
through the authorization request again with `max_age` from the challenge and `login_hint` set to their address (the
`email` claim). While they are still signed in at their company, this shows no page. Device-flow and other unattended
apps cannot do that on their own: for automation, use a service account (client credentials), which is not limited.

`/developer` (tag `developer`) is the API side of the developer page in the web app; it accepts only users signed in
through an official client. The API creates and changes the clients in Keycloak through its Admin REST API, all calls
in `app/auth/authz_server_admin.py`, as the service account `AUTH_SERVER_ADMIN_CLIENT_ID`. Its permissions are
fine-grained admin permissions in Keycloak: it may manage third-party clients, non-admin users and organizations,
and cannot change the official web client, the built-in clients or an administrator's account
(`keycloak/README.md` lists each permission and why it is needed). Since Keycloak 26.8 the Admin REST API accepts
only tokens with the built-in `kc-admin-api` client scope, which the API requests.

| Route | Does |
| --- | --- |
| `GET /developer/scopes` | API scopes with their tier (`open`, `approval`, `first-party`) |
| `GET/POST /developer/apps`, `GET/PATCH/DELETE /developer/apps/{id}` | Register and manage apps (public or confidential, redirect URIs, web origins, device flow, scopes) |
| `POST /developer/apps/{id}/secret` | Rotate a confidential app's secret (shown once; the old one stops working, approval and consents stay); 409 `PUBLIC_CLIENT` for public apps |
| `POST /developer/apps/{id}/approval-request` | Ask for review (justification per approval-tier scope, homepage, privacy policy, contacts, terms) |
| `GET/POST /developer/service-accounts`, `GET/DELETE /developer/service-accounts/{id}` | Service accounts with a client secret or `private_key_jwt` keys |
| `POST /developer/service-accounts/{id}/keys`, `.../secret` | Replace the public keys; rotate the secret (shown once) |
| `GET /developer/organizations` | The caller's organizations and whether they administer them |
| `GET /admin/apps?status=`, `POST /admin/apps/{id}/approve\|reject\|suspend\|unsuspend` | Review queue and decisions (admins) |
| `POST /admin/service-accounts/{id}/suspend\|unsuspend` | Suspend service accounts (admins) |
| `PUT/DELETE /admin/organizations/{org}/admins/{user}` | Grant or revoke the API's organization admin role (admins) |
| `POST /admin/organizations/{org}/onboarding` `{"dry_run": bool}` | Company onboarding (admins, see below) |

Rules: unapproved apps hold only open-tier scopes (assigned as optional client scopes, so the consent screen lists
them, with the `OIDC_AUDIENCE` scope as default), show the "unverified" warning (`firebim.verified=false`) and are
capped at `UNAPPROVED_APP_USER_CAP` users. Approval adds the approval-tier scopes granted and lifts both. Review:

- **What can be approved:** only a submitted, complete request (terms, homepage, privacy policy, support and security
  contacts), and only with a justification for every approval-tier scope granted.
- **Stale decisions:** every change of a reviewed field, a request and a decision changes the app's `review_version`.
  `approve` and `reject` name the version the reviewer looked at; a stale one gets 409 `STALE_REVIEW`.
- **Material changes:** a change of name, logo, homepage, privacy policy, redirect, post-logout or web origin URIs
  makes an approved app unverified again until a new review: the warning and the cap return, and its approval-tier
  scopes leave the client. The approved set stays recorded.
  - Users who consented keep their consent and their sessions.
  - New authorizations no longer get the approval-tier scopes. Tokens already issued keep them for at most their 5
    minutes.
- **New approval-tier scopes:** an approval-tier scope added later takes effect only after a new request and review;
  until then an approved app keeps what was approved.

First-party scopes are never assignable.

**Redirect URIs** are exact (no wildcards) and use HTTPS or loopback HTTP:

- Loopback HTTP serves native apps and apps under development.
- An approved confidential app runs on a server and uses HTTPS only: approval is refused (409 `LOOPBACK_REDIRECT`)
  while it has a loopback HTTP redirect or post-logout URI. Adding one later is a material change: the app becomes
  unverified until it is reviewed again.
- Public clients keep loopback HTTP, because native apps need it.

Web origins must be origins of redirect URIs, and confidential apps have none.

Suspension disables the client, and the API refuses its tokens at once. CORS allows `BACKEND_CORS_ORIGINS` plus the
web origins of registered apps that are not suspended (without credentials).

### Company onboarding

An administrator onboards a company in Keycloak, following "Onboarding a company" in `keycloak/README.md`: an
organization with its verified domains, linked to the company's identity provider, each domain routed to it, and
then a provisioning run (or `provision.py --check`), which restricts the provider to those domains; without that
restriction a company's provider could sign in to accounts at other domains. Accounts that
registered with a password before that keep signing in with their password, because Keycloak sends an address to the
company's provider only for accounts without one. `POST /admin/organizations/{org}/onboarding` moves them: for every
account with a verified address at a domain that routes to a provider it adds an unmanaged membership (deleting the
organization later keeps the account), removes the password and emails the user. At the next sign-in the user is
sent to the company's provider, and the first-login flow links the provider's account to the existing one without
further screens, so the user keeps their data. `dry_run` (the default) lists the accounts and the changes and makes
none. Accounts with an unverified address and administrators' accounts are reported, not changed.

### Moving users from Authentik

The database must be up to date with the migrations, which add `users.subject` (see
[Database migrations](#database-migrations); deployments run them before each rollout). Then, with an Authentik export
(a JSON list of `{username, email, is_active, is_admin, name, authentik_sub, password}`, each optional field a string or null):

- `name`: Authentik's full name.
- `authentik_sub`: the subject Authentik put in tokens.
- `password`: Authentik's stored password exactly as it is, Django's `algorithm$iterations$salt$hash`.

```bash
uv run python scripts/migrate_authentik_users.py export.json --dry-run
uv run python scripts/migrate_authentik_users.py export.json
```

It first plans every user and writes nothing, in Keycloak or the database, while the plan has a conflict; the run then
exits 1 and lists the conflicts:

- The API's user is the row with the export's `authentik_sub` (`users.authentik_sub`), or without one the row with its
  username.
- Its Keycloak account is the one the row is already linked to (from an earlier run). Otherwise it is an account whose
  username or address matches, reused only if it has the same address, verified, and no other API user is linked to
  it. Otherwise a new account is created.
- Conflicts:
  - a match with another or an unverified address;
  - matches of two different accounts;
  - an API user linked to another account;
  - two export rows on one account or one API user;
  - duplicates in the export.
- Settle each conflict by fixing the export or Keycloak, or in a resolutions file passed as `--resolutions`: a JSON
  object from export username to the Keycloak user id to link, or `"skip"`. Later runs with the same file honour it.

With a clean plan, it creates each user in Keycloak, or reuses the planned account, and adds active admins to
`ADMIN_GROUP` (an inactive one gets no admin rights). It sets `users.subject` and prints the users to email in two
lists: those who sign in with their existing password, and those who choose "Forgot password". A rerun after a
complete or partial run changes nothing already done.

**Passwords:**

- **Carried over:** a Django `pbkdf2_sha256` hash, at any iteration count, becomes the new account's password, as an
  imported Keycloak `pbkdf2-sha256` credential with the same iterations, the salt string's bytes in base64 and the
  32-byte key. The user signs in with the password they had.
- **Not carried over:** no password, an unusable one (starting with `!`) or another algorithm. Each is listed per user,
  and that user takes the "Forgot password" path.
- **Never written:** a reused account never gets a password from the export, and a rerun never overwrites one. An
  account the script created with a carried-over password and that is still unverified is recognised on a rerun by
  that password's algorithm and iteration count.
- **No hash is shown:** the script never prints or logs a hash, also not in errors.
It sets the first and last name from `name`, split at the last space as Keycloak splits a single name from an
identity provider (`Maria dos Santos`: first name `Maria dos`, last name `Santos`); a one-word name is the first name
only. A reused account gets the names only if it has neither, so a name already in Keycloak is never overwritten.
`authentik_sub` stays for rollback. `scripts/fixtures/authentik-export.example.json` is a made-up example. Run it with
the credentials of a temporary client that has `realm-admin` (`AUTH_SERVER_ADMIN_CLIENT_ID`/`_SECRET`): the API's own
admin client may not add anyone to `ADMIN_GROUP`.

What a moved user sees (tested on 26.8.3):

- **With a carried-over password:** the address page, then the password page with their old password. Because nothing
  has proven the address, the account is created unverified, so "Email verification" follows: a "Verify email" mail,
  whose link signs them in. An administrator then sets up the one-time code.
  - On that first sign-in Keycloak re-hashes the password with the realm's own algorithm (argon2 in 26.8).
  - A wrong password is refused and counted by the brute-force protection, as for any account.
- **Without one:** the account's address counts as verified, because the reset mail proves it and nobody can sign in
  before that. "Forgot password" sends one mail, "Reset password"; its link opens "Update password", and after it
  they are signed in.
- **Missing names:** the realm's user profile requires a first and a last name. A user without both is shown "Update
  account information", after the password or the verification, with any first name already filled in. A user with a
  full name sees no such page. The summary lists the users without a last name.
- **Reused accounts** keep their state. One reused through the resolutions file with an unverified address is first
  asked to verify it, which is a second mail, before "Update password".

In a cluster, run the script as a Kubernetes Job from the API image, which carries it, with the API's environment,
that client's credentials and the export mounted (for example at `/export`):

```bash
python scripts/migrate_authentik_users.py /export/export.json --dry-run
```

### Limits and hardening

| Setting | Default | Effect |
| --- | --- | --- |
| `MAX_UPLOAD_BYTES` | `524288000` (500 MiB) | Max multipart upload to `POST /ifc-models` / `POST /ids-files`, and max `POST /ifc-models/{id}/data-payload` body → 413 `PAYLOAD_TOO_LARGE` |
| `MAX_JSON_BODY_BYTES` | `52428800` (50 MiB) | Max size of any other request body, whatever its `Content-Type` → 413 `PAYLOAD_TOO_LARGE` |
| `RATE_LIMIT_ENABLED` | `true` | In-memory, per-process rate limiting |
| `RATE_LIMIT_DEFAULT` | `300/minute` | Per user (verified token `sub`), all routes |
| `RATE_LIMIT_EXPENSIVE` | `20/minute` | Per user, in addition, on uploads, data payloads, check runs (except `run-diagnostic`), publish, sync and conversions |
| `RATE_LIMIT_ANON` | `60/minute` | Per client IP for requests without a token or with a token that does not verify |
| `TRUSTED_PROXY_CIDRS` | `10.42.0.0/16,10.43.0.0/16,127.0.0.1/32` | Peers whose `X-Forwarded-For` is honoured |
| `ENABLE_API_DOCS` | `true` | Serve `/docs`, `/redoc` and `/openapi.json` |
| `ONTOLOGY_SYNC_ALLOWED_HOSTS` | empty | Optional host allowlist for user-supplied sync sources |
| `ONTOLOGY_SYNC_MAX_FETCH_BYTES` | `52428800` (50 MiB) | Largest response accepted from a user-supplied sync source |
| `CHECK_CACHE_MAX_ENTRIES` | `32` | Graphs kept in the in-process check execution cache (LRU) |
| `CELERY_TASK_TIME_LIMIT` / `CELERY_TASK_SOFT_TIME_LIMIT` | `1680` / `1500` | Worker task time limits in seconds; keep the hard limit below RabbitMQ's `consumer_timeout` (default 30 min) |
| `STORAGE_HARD_LIMIT_BYTES`, `STORAGE_USER_QUOTA_BYTES`, `STORAGE_WARN_RATIO` | `1 TB`, `0`, `0.8` | Bucket storage caps (see below) |
| `STORAGE_RECONCILE_ON_STARTUP` | `true` | Reconcile the storage counters once at startup if they never were |

Rate-limited responses are 429 `{"detail": ..., "code": "RATE_LIMITED"}` with `Retry-After`,
`X-RateLimit-Limit` and `X-RateLimit-Remaining`. The rate limiter checks an access token's signature, issuer,
audience and expiry against the authorization server's JWKS (cached), for the Bearer and the DPoP scheme, and keys the
limits on its `sub`, so refreshing a token does not reset the budget; a request whose token does not verify is limited per client IP like an anonymous one, even on public routes.

Celery tasks are acknowledged when they finish (one message per worker at a time). A task whose worker process dies
is failed rather than requeued, and the IFC tasks refuse a redelivered message (the whole worker died while running
it), so an IFC that crashes the worker cannot loop through the queue. Because of the late acknowledgement, a task
that runs longer than RabbitMQ's `consumer_timeout` (30 min by default) would be redelivered while still running:
keep `CELERY_TASK_TIME_LIMIT` below it, or raise `consumer_timeout` in the broker configuration first. Unexpected errors return a generic
500 `{"detail": "Internal server error", "request_id": ...}`; the exception is logged with the same request id.

### Storage cap and usage accounting

Every write to the bucket (IFC/IDS uploads, graphs, user-scoped JSON documents, ontology manifests and sync jobs,
worker results) first reserves its bytes in the `storage_usage` tables with an atomic conditional update
(`app/storage/quota.py`); deletes give them back. A write that would take the bucket past
`STORAGE_HARD_LIMIT_BYTES` is refused before anything reaches S3 with 507
`{"detail": ..., "code": "STORAGE_LIMIT_EXCEEDED"}`, or `USER_QUOTA_EXCEEDED` when `STORAGE_USER_QUOTA_BYTES` is set
and the user's attributed objects would exceed it. If the accounting database is unreachable the write is refused
with 503 `STORAGE_ACCOUNTING_UNAVAILABLE` (the cap fails closed). Graphs, ontology manifests and `checks/*` results
are global; uploads, worker results of a model, user-scoped JSON and sync jobs count towards their owner.

New code that writes to the bucket must go through `quota.account_write(...)` (or `delete_object_accounted` /
`record_delete` for deletes). Uploads that bypass the API, such as presigned PUT URLs, must call
`quota.reserve_upload(key, size, user_id=...)` *before* the URL is issued (sign it with the same `ContentLength`) and
`reservation.release()` when the upload is abandoned.

The counters are recomputed from a bucket listing by `python -m app.storage.reconcile`, which prints the resulting
storage summary as JSON (exit 0; 1 on failure; 2 when another reconcile holds the lock). Deployments run it as a
CronJob; the API also runs it once in the background at startup while the counters have never been reconciled.
Writes made while the bucket is being listed are carried over (counted once, or twice if the listing also saw them),
and a reservation released after a reconcile is not subtracted again. Uploads already in flight when a reconcile
starts that finish after the listing passed their key are missing until the next reconcile, so the cap can be
exceeded by at most the bytes in flight at that moment.

### Admin API

`/admin` (tag `admin`) serves the webapp's admin dashboard; every route answers 403
`{"detail": ..., "code": "FORBIDDEN"}` to non-admins:

| Route | Returns |
| --- | --- |
| `GET /admin/overview` | User counts (total, active, new in 7/30 days, seen in 7 days), IFC/IDS counts by processing state, `StorageSummary` |
| `GET /admin/users?search=&limit=50&offset=0&sort=created_at\|last_seen_at\|storage_bytes\|username&order=desc\|asc` | `{items: AdminUser[], total}`; `search` matches username or email (case-insensitive), `limit` ≤ 200 |
| `GET /admin/users/{user_id}` | `AdminUserDetail`: the user, their 10 newest IFC models and IDS files, and a live per-prefix listing of their objects (at most 200 prefixes or 15 s; `storage_by_prefix_complete` is false when it stopped early) |
| `PATCH /admin/users/{user_id}` `{"is_active": bool}` | `AdminUser`. The one offboarding action: also disables (or enables) the Keycloak account, so the user cannot sign in, and their personal service accounts stop. Deactivating yourself is 400 `CANNOT_DEACTIVATE_SELF`; an administrator's account, which the API may not change in Keycloak, is 409 `ADMIN_ACCOUNT` until they are removed from `ADMIN_GROUP` there |
| `GET /admin/storage?top=10` | `StorageSummary` plus `top_users` |
| `POST /admin/storage/reconcile` | Reconciles synchronously and returns `StorageSummary` (409 `RECONCILE_IN_PROGRESS`, 502 `RECONCILE_FAILED`); rate limited as an expensive route. A large bucket can take longer than the webapp proxy waits (120 s): the reconcile still finishes, and until then a retry answers 409. Prefer `python -m app.storage.reconcile` or the CronJob for big buckets |
| `GET /admin/system` | Build info, environment, database/S3/Celery/authorization server checks and the configured limits |

Admin routes need all of: a user (not a service account) in `ADMIN_GROUP` (403 `FORBIDDEN`), a token with
`OIDC_ADMIN_SCOPE`, which Keycloak grants only to the official web client and only after the one-time code (403
`ADMIN_SCOPE_REQUIRED`), and one of the `ADMIN_REQUIRED_ACR` values (`mfa`; 403 `STEP_UP_REQUIRED`), a second check
of the same step-up. The web app uses the codes to sign in again with the scope. To make someone an admin, add them
to the group in Keycloak and have them set up a one-time code (`keycloak/README.md`, "Adding an administrator"); it
takes effect with their next access token.

`AdminUser.is_admin` is the group membership this API process last saw for that user (when they called `/users/me`
or an admin route), and `null` until then. `last_seen_at` comes from `user_activity`, written at most once per 5 minutes
per user and process from the authentication dependency (failures are logged, never returned).

## Telemetry and logs

The API (`firebim-api`) and the Celery worker (`firebim-worker`) export OpenTelemetry traces and metrics over
OTLP/HTTP (`app/core/telemetry.py`). Telemetry is off unless `OTEL_EXPORTER_OTLP_ENDPOINT` is set, so tests and local
runs export nothing. When it is on, FastAPI requests, SQLAlchemy, botocore (S3), httpx, requests and Celery are
traced. Requests to exactly `/livez`, `/readyz`, `/health` and `/metrics` (and to `OTEL_PYTHON_FASTAPI_EXCLUDED_URLS`) create
no spans at all, not even for the database and S3 calls they make, and neither do the usage-gauge queries. A task's
trace continues the request that queued it, and server spans carry the request's `X-Request-ID` as
`firebim.request_id`. An incoming `X-Request-ID` is kept only if it is 1-128 characters from `A-Z a-z 0-9 . _ : -`;
otherwise the API generates a UUID. The worker starts telemetry in each pool process (`worker_process_init`).

| Variable | Example / default | Effect |
| --- | --- | --- |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | unset (in the clusters `http://alloy.monitoring.svc.cluster.local:4318`) | OTLP/HTTP collector; unset = telemetry off |
| `OTEL_EXPORTER_OTLP_PROTOCOL` | `http/protobuf` | Only `http/protobuf` is supported |
| `OTEL_SERVICE_NAME` | `firebim-api` / `firebim-worker` | Overrides the built-in service name (also the `service` field of JSON logs) |
| `OTEL_RESOURCE_ATTRIBUTES` | `deployment.environment=staging,k8s.cluster.name=firebim-staging` | Extra resource attributes; `deployment.environment` defaults to `ENVIRONMENT`, `service.version` to `GIT_COMMIT` |
| `OTEL_TRACES_SAMPLER` / `OTEL_TRACES_SAMPLER_ARG` | `parentbased_traceidratio` / `0.2` | Trace sampling (SDK default: every trace) |
| `OTEL_SDK_DISABLED` | `false` | `true` turns telemetry off even with an endpoint |
| `OTEL_PYTHON_FASTAPI_EXCLUDED_URLS` | unset | More URL regexes not to trace, added to the probe paths |
| `LOG_FORMAT` | `json` in staging/production, `text` otherwise | `json`: one JSON object per line on stdout |

Metrics are exported every 30 s. Besides the standard HTTP server metrics (`http.server.request.duration`, stable
semantic conventions) the API reports `firebim.ratelimit.rejected{route_class}`, `firebim.storage.rejected{reason}`
and the gauges `firebim.storage.used`, `.limit`, `.objects`, `firebim.storage.prefix.used{prefix}` and
`firebim.users{state=total|active_7d}` (`app/core/metrics.py`). The gauges read the storage accounting tables, cached
for 60 s and reloaded in the background, so an export queries the database at most once a minute and never waits for it. Every API replica reports the same database-wide gauge values: aggregate them with `max()` across instances, never `sum()`. The worker reports
`firebim.celery.tasks{task,state}` and the histogram `firebim.celery.task.duration{task,state}` (seconds). A task
whose pool process is killed (hard time limit, out of memory) is not counted.

JSON log lines have `timestamp`, `level`, `logger`, `message`, `trace_id`, `span_id` and `service`, plus `trace_sampled`
(whether that trace was exported) inside a span and `request_id` during a request (uvicorn's access lines included) and any `extra=` fields. Uvicorn's and Celery's own logs
use the same format.

## Validating RuleBuilder ontology terms

`POST /lexicon/catalog/rule-term-validation` validates the non-empty `target_class` and
`property_path` values in one or more rules against a caller-selected ontology set. Validation is
exact and kind-aware: target classes must resolve to declared classes, and property paths must
resolve to declared properties. The response includes a flattened issue list plus per-node and
per-field results, making it suitable for both live editor feedback and an imported-rule overview.

The endpoint accepts the same `rule`, `rules`, `rule_id`, and `rule_ids` alternatives as the rule
ontology similarity endpoint. Empty fields are left to the existing rule completeness validation.

## Deployment

This repository can be deployed for self-hosting, or you can use one of the official API endpoints.

The official deployment is available at:
- [api.firebim.org](https://api.firebim.org/docs)
- [api.staging.firebim.org](https://api.staging.firebim.org)

### Production

**Important:** Docker Compose files in this repository are only intended for local development.
Do not use the included compose files for production deployment.
