# Keycloak realm configuration

The `firebim` realm as code, for every environment: docker-compose, the local cluster, staging and production.

| Path | What |
| --- | --- |
| `realm.yaml` | The realm for every environment: settings, scopes and their tiers, the official web client, the API's admin client and its permissions, flows, client policies, social sign-in |
| `local.yaml` | Local development only: test users and the mock company identity provider. Never apply it to staging or production |
| `provision.py` | Applies the files through the Admin REST API. Idempotent: run it again after every change |
| `themes/firebim/` | The login, account and welcome themes, built into the Keycloak image |

Keycloak version: 26.8.x, the stock image with no extensions.

## Keycloak image

`docker/keycloak/Dockerfile` builds the image every environment runs: the stock image (version in its
`KEYCLOAK_VERSION`), the login, account and welcome themes, and the build options applied ahead of time: PostgreSQL,
the health and metrics endpoints, user event metrics, and SAML identity providers switched off ("SAML identity
providers" below). Build it from the repository root:

```bash
docker build -f docker/keycloak/Dockerfile -t firebim-keycloak .
```

Its default command is `start --optimized`. It needs the database (`KC_DB_URL`, `KC_DB_USERNAME`, `KC_DB_PASSWORD`),
its public URL (`KC_HOSTNAME`) and, behind a proxy that ends TLS, `KC_HTTP_ENABLED=true` and `KC_PROXY_HEADERS`.
`KC_HOSTNAME_BACKCHANNEL_DYNAMIC=true` lets the API and provisioning use an internal URL while the issuer stays
public. CI publishes it as `ghcr.io/firebim-org/firebim-api-server/keycloak`, tagged like the API image
(`sha-<commit>`). docker-compose builds the same image and runs it with `start-dev`, with the themes mounted so changes
show without a rebuild.

The management port (9000) serves `/health/*` and `/metrics`. `/metrics` includes `keycloak_user_events_total` with
the labels `realm`, `event` and `error`, for example failed sign-ins as `event="login"` with
`error="invalid_user_credentials"`. The counters are per instance and reset at a restart. Switching user event metrics
on is a build option; which events are counted (`KC_EVENT_METRICS_USER_EVENTS`, default all) and which extra labels
are added (`KC_EVENT_METRICS_USER_TAGS`, default `realm`) are run-time options. Do not add `clientId` or `idp`: each
adds a label value per app or provider.

## Provisioning

```bash
KC_URL=https://auth.staging.firebim.org KC_ADMIN_USER=... KC_ADMIN_PASSWORD=... \
FIREBIM_WEB_URL=https://app.staging.firebim.org AUTH_SERVER_ADMIN_CLIENT_SECRET=... \
SMTP_HOST=... SMTP_FROM=... SMTP_USER=... SMTP_PASSWORD=... \
uv run keycloak/provision.py keycloak/realm.yaml
```

`--check` instead changes nothing and only checks the company identity providers ("Company identity providers"
below) and the `idp` mapper ("Sessions"). `uv run` reads the script's own dependencies (httpx, PyYAML) from its header, so it needs no project
environment. docker-compose runs it as the one-shot service `keycloak-provision`, with `local.yaml` added.

In a cluster, provisioning and the scheduled check run as Kubernetes Jobs from the API image, which carries
`provision.py` and `realm.yaml` (not `local.yaml`) and their dependencies, with the same variables:

```bash
python keycloak/provision.py keycloak/realm.yaml
python keycloak/provision.py --check keycloak/realm.yaml
```

Anything the files do not name is left alone, with two exceptions that the files own completely: the fine-grained
admin permissions and the client policies. A user's password is set only when provisioning creates the user.

| Variable | Required | Meaning |
| --- | --- | --- |
| `KC_URL` | yes | Keycloak's base URL as the script reaches it |
| `KC_ADMIN_USER`, `KC_ADMIN_PASSWORD` | one pair | An administrator of the master realm |
| `KC_ADMIN_CLIENT_ID`, `KC_ADMIN_CLIENT_SECRET` | one pair | Or a master-realm admin service account |
| `FIREBIM_WEB_URL` | yes | Origin of the official web app; its redirect URI is `<origin>/auth/callback` |
| `FIREBIM_API_URL` | no | Origin of the API. When set, the client `firebim-api-docs` is created for the sign-in button of `<origin>/docs` ("Sign-in on the API documentation" below) |
| `AUTH_SERVER_ADMIN_CLIENT_SECRET` | yes | Secret of `firebim-api-admin`; the API needs the same value |
| `SMTP_HOST`, `SMTP_FROM` | yes | Mail for verification and password reset |
| `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_AUTH`, `SMTP_STARTTLS`, `SMTP_SSL`, `SMTP_FROM_DISPLAY_NAME` | no | Defaults: `587`, empty, empty, `true`, `true`, `false`, `FireBIM` |
| `REALM_DISPLAY_NAME` | no | Default `FireBIM` |
| `GOOGLE_CLIENT_ID`/`_SECRET`, `MICROSOFT_CLIENT_ID`/`_SECRET`, `GITHUB_CLIENT_ID`/`_SECRET` | no | Each social sign-in is created once its client id is set |
| `LOCAL_USER_PASSWORD` | `local.yaml` | Password of the test users `admin@firebim.test`, `dev@firebim.test` and `bob@acme.test` |
| `LOCAL_ADMIN_OTP_SECRET` | no | A fixed TOTP secret (raw text) for the admin, for scripts; without it the admin enrols an authenticator app at the first step-up |
| `MOCK_IDP_URL`, `MOCK_IDP_INTERNAL_URL`, `MOCK_IDP_CLIENT_ID`, `MOCK_IDP_CLIENT_SECRET` | no | The mock company identity provider (a Dex issuer) and organization `acme` with domain `acme.test`; created only when `MOCK_IDP_URL` is set |

## Sessions

Access tokens last 5 minutes. A sign-in session lasts 30 days from its last use and at most 60 days; refresh tokens
live within it, so `refresh_expires_in` is 30 days. "Remember me" is offered on the address page, and the
remember-me lifetimes are left unset, so a remembered session has the same 30/60 days. What it changes is the
browser cookie. Tested on 26.8.3 in headless Chrome:

- **Ticked:** `KEYCLOAK_IDENTITY` lasts 60 days, so a browser restart keeps the sign-in (`prompt=none` still returns a
  code). `KEYCLOAK_REMEMBER_ME`, lasting 365 days, keeps the address to fill in the address page next time.
- **Not ticked:** `KEYCLOAK_IDENTITY` is a session cookie, and after a browser restart `prompt=none` answers
  `login_required`.
- **Company users:** they see the box only when they type their address on Keycloak's page. A request with
  `login_hint` goes straight to the company's provider and shows no box. The choice is kept from the second company
  sign-in on. The first one, which creates or links the account, ends with a session cookie even when the box was
  ticked.
- **Admin scope:** a remembered session does not change it: the one-time code is still asked on every request for it.

Provisioning adds a mapper to Keycloak's built-in client scope `basic`. It puts the identity provider the session was
signed in with into every client's access tokens as `idp`, and `provision.py --check` fails without it. The API uses
it to limit the age of a company sign-in (README, "Company sign-ins expire after a day"). Apps therefore see the alias
of a company's provider. No consent line is added, and apps already approved are not asked again (tested).

## Admin scope and multi-factor authentication

Keycloak issues `firebim:admin` only after the one-time code, by configuration alone. The client policy
`firebim-admin-scope-needs-mfa` matches an authorization request that asks for the scope and runs the flow
`firebim admin sign-in`: the session cookie or the password, then always the one-time code. Tokens then carry
`acr: "mfa"`. Verified on 26.8.3: a request for the scope without the code, with a forged `acr_values=pwd` or with an
essential `acr` claim of `pwd` is asked for the code; a refresh cannot add the scope; `prompt=none` with the scope
answers `login_required`. A signed-in user is asked only for the code, unless the request also carries
`acr_values=mfa`, `prompt=login` or `max_age`: then Keycloak asks for the password too. Clients therefore ask for the
scope alone. The code is asked on every request for the scope, because a flow selected by a policy is
labelled with the policy's level whether or not it reached it, so the flow cannot skip the code on a recent one. The
API still checks `acr` (`ADMIN_REQUIRED_ACR=mfa`) as a second line.

An account without a one-time code is refused by `firebim admin sign-in` with the message `firebimAdminCodeMissing`,
instead of being offered to set one up: otherwise whoever holds an administrator's password could enrol their own
device at the first visit to the admin pages (tested: Keycloak offers the setup there). Administrators set up the code
at an ordinary sign-in instead, through the required action "Configure OTP".

### Adding an administrator

1. The person has an account and signs in once (or is created without a password and resets it).
2. In the admin console, Users → the user → Groups: join `firebim-admins`. On the Details tab, add the required user
   action **Configure OTP** (`CONFIGURE_TOTP`), unless they already have a one-time code under Credentials.
3. At their next ordinary sign-in Keycloak makes them set up an authenticator app; after that the admin pages work.

`local.yaml` (`require_otp`) and the Authentik migration script do step 2 for the administrators they create. If the
group is joined without the required action, the admin pages refuse the account until someone adds it. A stricter
option, not configured: a condition in the browser flow that asks members of `firebim-admins` for the code at every
sign-in (a group attribute and `conditional-user-attribute` with group attributes), which also enrols them at the
first sign-in after they join.

## The API's admin client

`firebim-api-admin` is the service account the API uses for the Admin REST API. Its realm-management roles are only
`query-clients`, `query-users`, `query-groups` and `query-organizations`, which open the listings without granting
access to anything. What it may see and change comes from fine-grained admin permissions v2 (`admin_permissions` in
`realm.yaml`):

| Permission | Grants | Needed for |
| --- | --- | --- |
| `api-manage-clients` | view, manage on all clients | Creating, changing, disabling and deleting third-party apps and service accounts, their scopes, secrets and keys |
| `api-not-manage-official-clients` | denies manage on `firebim-web`, `firebim-api-admin` and the built-in clients | Keeps the official and built-in clients out of reach: changing them or reading their secrets is refused |
| `api-manage-users` | view, manage on all users | Company onboarding (finding accounts at a domain, removing a password) and the user lookups of the developer endpoints |
| `api-not-manage-admins` | denies manage on members of `firebim-admins` | It can never change an administrator's account |
| `api-manage-organizations` | view, manage on all organizations | Organization membership for the developer endpoints and company onboarding |

Checked on 26.8.3 against the running realm: it is refused (403) changing `firebim-web`, reading its secret,
changing an administrator's email, adding anyone to `firebim-admins`, mapping realm-management roles, adding protocol
mappers, listing identity providers and changing the realm's default scopes.

What it can still do: change the realm's client scopes (fine-grained permissions have no client-scope resource type,
and client management includes them), and change or delete any third-party client and any non-admin user. Adding
administrators to `firebim-admins` therefore needs a realm administrator (see the Authentik migration in the main
README).

## Company identity providers

A company's identity provider is trusted for the email address it sends (`trustEmail`): Keycloak links an existing
account with that address, or creates one, from whatever the provider asserts. Nothing in Keycloak ties that address
to the domains of the provider's organization. Its organization checks decide membership only, and the profile
validator refuses only a domain that belongs to no organization: tested on 26.8.3, an address at another company's
domain passes. Unrestricted, a compromised or malicious company provider could sign in to any account without a
password at any domain, or create accounts at other companies' domains that it keeps controlling.

Each company provider is therefore restricted, by configuration, to its organization's verified domains:

| Provider setting | Value | Why |
| --- | --- | --- |
| Verify essential claim (`filteredByClaim`) | on | Keycloak refuses an ID token without the claim below, before it creates or links any account |
| Essential claim (`claimFilterName`) | `email` | |
| Essential claim value (`claimFilterValue`) | `(?i)[^@\s]+@(acme\.test\|acme\.example)`: the organization's verified domains, matched in full | |
| Disable user info (`disableUserInfo`) | on | Otherwise Keycloak takes the email from userinfo, which the filter does not check: a provider could put its own domain in the ID token and another address in userinfo (tested: that took over the other account) |
| First login flow | `firebim company first login` | Links an existing account at the company's domains without further screens |
| Pass login_hint (`loginHint`) | on | The address the user gave FireBIM (typed, or the web app's `login_hint`) is filled in on the company's sign-in page. It goes to the provider Keycloak sends the user to, normally the one their address's domain is routed to |

Every provisioning run sets all six on every identity provider linked to an organization **in the live realm**,
including one created by hand in the admin console, from the verified domains of its organizations, and logs what it
changed. It fails, naming the provider, for an enabled linked provider it cannot restrict: a SAML provider (these
settings are OpenID Connect ones; see "SAML identity providers" below), or one whose organizations have no verified
domain. A disabled provider is skipped. The provider must send `email` in its ID token
(OpenID Connect providers commonly do).

`provision.py --check keycloak/realm.yaml` changes nothing and exits non-zero when a linked provider lacks any of
the six (it reports them as "not restricted"), for example after a domain was added or a setting changed by hand. It needs only `KC_URL` and the
admin credentials; run it on a schedule against staging and production.

The API's onboarding endpoint cannot check this itself: its narrowed admin client may not read identity provider
settings (403), and granting that would widen it. The procedure below covers it.

### Onboarding a company

1. The company supplies its email domains and the details of its OpenID Connect provider (issuer, client id and
   secret for FireBIM's redirect URI `https://<Keycloak>/realms/firebim/broker/<alias>/endpoint`).
2. Confirm the company controls each domain, for example with a DNS record.
3. In the admin console, Identity providers → OpenID Connect: create the provider (alias e.g. `acme`), with
   "Trust email" on and "Hide on login page" on.
4. Organizations → create the organization; on Domains add each domain, mark it verified, and route it to the
   provider (Identity provider routing, Auto redirect on). On Identity providers link the provider (auto membership
   on, membership type Managed).
5. Run provisioning, or at least `provision.py --check keycloak/realm.yaml`. Provisioning restricts the new provider;
   confirm the output lists `identity provider <alias> restricted to <its domains>` and that a following `--check`
   passes. Do not go on while it fails.
6. A company user completes a test sign-in through the provider.
7. Only then move the accounts that registered with a password before:
   `POST /admin/organizations/{id}/onboarding` with `{"dry_run": true}`, review the list, then `{"dry_run": false}`.

When the organization's verified domains change later, repeat step 5.

Tested on 26.8.3 with a mock provider for company A (`acme.test`) that can assert any address, signing in straight at
the provider (`kc_idp_hint`):

| Provider of A asserts | Without the restriction | With it |
| --- | --- | --- |
| An account at company B's domain, moved by B's onboarding (no password) | Linked silently: takeover | Refused |
| An account at a public mail domain without a password | Refused at the profile review (domain of no organization) | Refused |
| An account with a password, wrong password | Refused | Refused |
| An account with a password, right password | Linked to A's provider | Refused |
| An unregistered address at B's domain | Account created, verified, and linked to A | Refused, nothing created |
| `eve@acme.test.beta.test` | (not run) | Refused |
| A's own domain: a moved account, a new account, upper-case domain | Linked, created, created | Linked, created, created |

A refused user sees the message `federatedIdentityUnmatchedEssentialClaimMessage` of the login theme. The flow
`firebim company first login` itself is safe only behind this restriction: never use it for social sign-in.

### SAML identity providers

The Keycloak image switches the SAML identity provider type off (`spi-identity_provider--saml--enabled=false` in its
`keycloak.conf`, a build option). The restriction above exists only for OpenID Connect providers, and provisioning
can only refuse a SAML provider at its next run, so until then a SAML provider created in the admin console would be
unrestricted, open to the takeovers in the table above. With the type off, Keycloak refuses to create one ("Invalid
identity provider id [saml]") and does not offer the type in the admin console; one created before stays in the
database but cannot sign anyone in, and can be deleted. Verified on 26.8.3. SAML clients, where Keycloak is the
identity provider for an application, are a separate provider type and still work; FireBIM has none. Provisioning
still fails for an enabled SAML provider linked to an organization, as a second line.

Switch the type on again only when a restriction of SAML providers to their organization's verified domains exists,
provisioning applies it and `--check` checks it, and it passes the takeover cases above with a SAML provider.

## Sign-in on the API documentation

The API's interactive documentation (Swagger UI at `<API>/docs`) has a sign-in button, so people can try the API with
their own account. It is the public client `firebim-api-docs`, which provisioning creates when `FIREBIM_API_URL` is
set. The API shows the button when `API_DOCS_CLIENT_ID=firebim-api-docs`; set both, or neither.

- **Flow:** authorization code with PKCE, redirect only to `<API>/docs/oauth2-redirect`, no consent screen.
- **Plain bearer tokens:** Swagger UI cannot make DPoP proofs. The tokens can therefore be copied into curl or a
  script, like a third-party app's.
- **Not first-party:** the open-tier scopes only. No `firebim:admin`, no `groups`, no `offline_access`, and it is
  not in the API's `OFFICIAL_CLIENT_IDS`, so the developer and authorized-apps endpoints answer `FIRST_PARTY_ONLY`.
  The API needs no app registration for it and sets no user cap.
- **Tokens last 15 minutes** (`access.token.lifespan`), and the client gets no refresh tokens, because Swagger UI
  does not use them. After that, requests answer 401: log out in the Authorize dialog and authorize again. While the
  Keycloak session lasts, that is one click.
- **The API's admin client cannot change it**, like the official clients (permission `api-not-manage-docs-client`).
  Removing `FIREBIM_API_URL` later leaves the client in place but drops that permission: delete the client in the
  admin console as well.
- **Company users** signing in after their 24 hours have passed get 401 `REAUTH_REQUIRED` from the API, because Swagger
  UI does not ask the company's provider for a fresh sign-in. Signing in to the web app first renews it.

## Themes

`themes/firebim/login` extends `keycloak.v2` (PatternFly 5) with `css/firebim.css` (logo, orange `#ea580c`, slate
`#334e6a`, light background) and the FireBIM favicon, and overrides one template, `login-oauth-grant.ftl`, for the
"unverified app" warning on the consent screen.

`themes/firebim/account` is the account console (`/realms/firebim/account`, where users change their password and
two-factor sign-in and withdraw apps): `keycloak.v3` (PatternFly 5) with the FireBIM logo, favicon, page title and
orange, and no template overrides. Opened with `?referrer=firebim-web`, as the web app's links do, the console shows
Keycloak's own "Back to FireBIM" link in its header, which leads to the client's home URL (`baseUrl`,
`<FIREBIM_WEB_URL>/`). Keycloak checks the referrer against the client, so the link cannot be pointed elsewhere.
Tested on 26.8.3: the link stays while moving between the console's pages.

`themes/firebim/welcome` is what `auth.<domain>/` shows: the FireBIM logo and a "Sign in" button to the account
console. The stock welcome page redirects to the admin console once an admin exists, and `/admin` is not published on
`auth.<domain>`, so visitors saw an error. The Dockerfile selects the theme (`spi-theme--welcome-theme=firebim` in
`keycloak.conf`). It extends the stock `keycloak` welcome theme with `redirectToAdmin=false`, keeps its PatternFly 5
styles and leaves out the form for creating the first admin: every environment creates that one with
`KC_BOOTSTRAP_ADMIN_*` or `bootstrap-admin`. Tested on 26.8.3 with `start --optimized` and an existing admin.

Keycloak 27 (March 2027) moves the login pages to PatternFly 6 and breaks custom themes: port the login theme's
`firebim.css` and `login-oauth-grant.ftl` then, and check the account theme's `firebim.css`, which sets PatternFly 5
variables.
