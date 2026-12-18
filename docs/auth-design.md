# FireBIM authentication and authorization design

Written in December 2026 together with the implementation.

## Summary

FireBIM replaces Authentik with Keycloak as its single OAuth 2.0 and OpenID Connect (OIDC) authorization server. The API becomes a plain resource server. Every client, including the official web app, uses the same standard flows that third-party developers use.

| Area | Decision |
| --- | --- |
| Authorization server | Keycloak 26.8 (Java, Apache 2.0, CNCF) at `auth.firebim.org`, with staging at `auth.staging.firebim.org` |
| API | `api.firebim.org` accepts only short-lived JWT access tokens issued by Keycloak |
| Sign-in | Email and password, Google, Microsoft, GitHub, generic OIDC providers, and a company's own identity provider |
| Flows at launch | Authorization Code with PKCE, Device Authorization, Client Credentials (secret or key pair) |
| Official web app | A public client that calls the API directly from the browser, with no server-side session or proxy |
| Third-party apps | Self-service registration with limits; manual approval lifts them |
| First-party-only functions | Guarded by a scope that only the official web client can obtain, and only after a one-time code |
| Company login | Keycloak Organizations; each company is onboarded manually, with an OIDC identity provider |
| Migration from Authentik | The existing users are recreated in Keycloak and keep their passwords |
| Not built now | Workload identity federation, self-service company onboarding, personal access tokens, API keys, an SDK |

Keycloak was chosen after a review of open-source alternatives in December 2026; see "Why Keycloak".

## Goals and requirements

One authorization server and one API serve the official frontend, third-party frontends, desktop software and scripts. The design treats this as a fresh build, so the cost of moving off Authentik is not a constraint.

**Goals**

- `app.firebim.org` is the official frontend.
- Users and third parties reach `api.firebim.org` from scripts and existing libraries.
- Third parties build their own web frontends on the API.
- Third parties build desktop apps and desktop-app plugins on the API.
- Third-party developers register apps themselves, with limits, and can apply for approval.

**Strict requirements**

- High availability on Kubernetes.
- Free and open-source software, with no commercial licence needed for any required feature.
- Standardized security best practice throughout, with no workarounds.
- A developer interface that feels familiar: standard protocols only.

**Preferences**

- A stateless official frontend.
- Browser calls go straight to the API, not through a proxy on `app.firebim.org`.

### Why Keycloak

Keycloak is the one open-source product found that meets every strict requirement:

- every required feature without a commercial licence;
- a consent screen and custom scopes for third-party apps;
- the device flow and client authentication with a key pair;
- DPoP;
- sign-in through a company's own identity provider, routed by email domain;
- high availability on PostgreSQL, with no quorum of its own.

A review of open-source alternatives in December 2026 came to that result. Keycloak was then built as a prototype of this design before the implementation.

## Architecture

Keycloak is the only place credentials are entered, and the API server is a resource server that trusts only Keycloak's tokens.

```mermaid
flowchart TB
  subgraph clients["Clients"]
    web["Official web app<br/>app.firebim.org"]
    third["Third-party sites<br/>web frontends"]
    desktop["Desktop apps<br/>and app plugins"]
    scripts["Scripts and CI<br/>service accounts"]
  end
  kc["<b>Keycloak · auth.firebim.org</b><br/>Login, consent and token issuing<br/>Clients, scopes and organizations<br/>Runs as two or more replicas"]
  api["<b>API server · api.firebim.org</b><br/>Accepts only Keycloak access tokens<br/>Checks scopes, roles and memberships<br/>Owns app registration and approval"]
  idp["<b>Sign-in sources</b><br/>Google, Microsoft, GitHub, other OIDC<br/>Company identity providers"]
  pg[("<b>PostgreSQL</b><br/>Stores API data and Keycloak data")]

  clients -->|"1. Sign in and get tokens"| kc
  clients -->|"2. Call with an access token"| api
  api -->|"fetches keys, manages apps"| kc
  kc -->|"Federated sign-in"| idp
  kc --> pg
  api --> pg
```

Clients sign in at Keycloak and then call the API with the access token. The API server never sees a password or a long-lived secret. The availability of both Keycloak and the API server depends on PostgreSQL.

## Clients and OAuth flows

Each kind of client uses one standard flow, and a developer needs only the issuer URL, a client ID and the scope names to integrate.

| Client | Flow | Client type | Token acts as |
| --- | --- | --- | --- |
| Official web app | Authorization Code with PKCE | Public | The user |
| Third-party frontend in the browser | Authorization Code with PKCE | Public | The user |
| Third-party web app with a backend | Authorization Code with PKCE | Confidential | The user |
| Desktop app or plugin | Authorization Code with PKCE on a loopback redirect (RFC 8252); Device Authorization as fallback | Public | The user |
| Script on the user's own machine | A cached login from the browser or device flow | Public | The user |
| Headless or SSH session | Device Authorization (RFC 8628) | Public | The user |
| Unattended script or server | Client Credentials with a secret or a key pair (`private_key_jwt`, RFC 7523) | Confidential | A service account |
| CI job or Kubernetes workload (deferred) | Client Credentials with an externally issued token as the client assertion | Confidential | A service account |

A desktop app registers its loopback redirect without a port, for example `http://127.0.0.1/callback/`, and may then listen on any free port.

### Token rules

- **Access tokens:** JWTs with a lifetime of 5 minutes and the audience `api.firebim.org`. The API allows 10 seconds of clock skew.
- **Refresh tokens:** rotated with reuse detection for every client. A refresh token used twice revokes the whole chain. RFC 9700 requires rotation or DPoP (RFC 9449) for public clients.
- **DPoP:** required for the official web client, which binds its access and refresh tokens to a key in the browser. Third-party clients are not required to use it and may send plain bearer tokens. Keycloak supports DPoP officially from 26.4 and can require it per client.
- **Replay protection:** the API accepts each DPoP proof once. Accepted proofs are recorded in a PostgreSQL table shared by all API replicas, which costs one database write per request that carries a proof.
- **Browser sessions:** a sign-in at Keycloak lasts 30 days without use and 60 days in total. Access tokens stay at 5 minutes. The web app stops renewing tokens on a tab nobody uses, so an open tab does not count as use.
- **"Remember me":** on. The box is on the address page. Ticked, Keycloak's cookie lasts 60 days and a browser restart keeps the sign-in; not ticked, the cookie ends with the browser, whatever time the session has left.
- **Company users and "Remember me":** a company user who goes straight to their provider does not see the box. After a browser restart they pass through their provider again, which shows no page while they are signed in there.
- **Cached logins:** the `offline_access` scope lets a login outlive the browser session, for up to 30 days without use and 60 days in total. Any registered app may request it. For a company user the sign-in age rule shortens this to 24 hours; see "Sign-in age for company users".
- **Consent:** third-party clients always show a consent screen.
- **Withdrawal:** a user sees the apps they have approved, and withdraws them, on a page in the official web app. Withdrawal removes the consent and the app's cached logins. An access token already issued keeps working until it expires, at most 5 minutes later.
- **Keycloak unreachable:** when the API cannot fetch Keycloak's signing keys it answers 503 `AUTH_SERVER_UNAVAILABLE` with `Retry-After`, not 401. Clients keep their tokens and try again.

### Workload identity federation

Deferred. Nothing is built or tested for it, and the developer examples say only that it is planned.

A CI job or workload presents a token from its own platform in place of a client secret, so nothing is stored or rotated. Keycloak 26.6 supports this for assertions from external OIDC providers and Kubernetes service accounts. SPIFFE remains a preview feature.

Setup is an identity provider in the realm that acts as the trust relationship, and a client that references its external ID. The external token must carry `iss`, `sub` and the Keycloak realm URL as `aud`. Keycloak's own material names no CI system, so GitHub Actions needs a test before it is promised.

### Libraries developers already have

| Platform | Libraries |
| --- | --- |
| Python | Authlib, `requests-oauthlib` |
| Browser | `oidc-client-ts`, `oauth4webapi` |
| .NET, for example Revit plugins | `Duende.IdentityModel.OidcClient`, the current name of `IdentityModel.OidcClient` |
| Native apps generally | AppAuth |

Worked examples with Authlib, `oidc-client-ts` and the .NET library are in the `firebim-examples` repository; see "Developer documentation".

## Scopes, principals and first-party-only functions

Scopes limit what a client may do, and the API server decides what a principal may see. Keycloak owns the first, and the API server owns the second.

### Principals

| Principal | Owned by | Permissions | Stops working when |
| --- | --- | --- | --- |
| User | Themselves | Their own roles and memberships | The user is disabled |
| Personal service account | A user | Inherited from the owner | The owner is deactivated |
| Organization service account | An organization | Roles assigned explicitly | The organization removes it; it survives people leaving |

Organization service accounts are the ones intended for CI.

### Scope tiers

Every scope carries one of three tiers from day one, so restricting a scope later is a data change.

| Tier | Who can obtain it | At launch |
| --- | --- | --- |
| Open | Any registered client | `models:read`, `models:write`, `rules:read`, `rules:write`, `checks:run`, `ontologies:read`, `ontologies:write` |
| Approval-required | Approved third-party apps and the official client | `demo:approved` only, a dummy scope |
| First-party-only | The official web client | `firebim:admin` |

- **Where the tier lives:** an attribute on the scope in Keycloak. The API server reads it to decide what an app may register and be approved for.
- **The dummy scope:** no real scope needs approval yet. `demo:approved` guards one endpoint, `GET /demo/approved`, which reads nothing. It lets the approval path be built, tested and shown in the examples.
- **A refused scope:** Keycloak answers a request for a scope the client does not hold with `invalid_scope`, which fails the whole sign-in. Its error text lists every requested scope, not the refused one.

### First-party-only functions

Admin endpoints require three things: the admin scope, membership of the Keycloak group `firebim-admins`, and a token that records a sign-in with a one-time code. Keycloak grants the scope only to the official web client, through Authorization Code, on its exact redirect URI.

- **What this guarantees:** no third-party app obtains the scope, even with user consent. Tokens from device flow, client credentials and workload federation never carry it.
- **Never granted to:** desktop, device-flow or service-account clients, because any local program can impersonate a public native client.

### Step-up for the admin scope

Keycloak refuses to issue the admin scope without a one-time code, and the API server checks the token for the same thing as a second line.

- **How:** a client policy in the realm sends every request for the admin scope through a sign-in flow that always asks for the code. It is configuration only, with no custom extension.
- **Ordinary sign-in:** it never carries the admin scope. The web app asks for the scope when an administrator opens an admin page, and Keycloak then shows only the code form.
- **No reuse window:** the code is asked on every request for the scope. The admin token lives in the page's memory, so an administrator enters the code again after each reload. A reuse window would need a custom extension.
- **Administrators without a code:** refused at the admin pages, with no offer to set one up there. Otherwise whoever holds the password could enrol their own device.
- **Enrolment:** happens at an ordinary sign-in, once the account is marked as required to set up a code. Provisioning, the migration script and the procedure for adding an administrator all set that mark.
- **Trap found:** labelling the normal sign-in flow as the multi-factor level makes Keycloak record a multi-factor sign-in in the token without asking for the code. The admin flow therefore asks for the code itself.

### Rule for API code

Routes check a resolved principal and its granted scopes, never raw token claims. Users and service accounts are already two kinds of principal, so this is needed regardless of any later token type.

## Company login

A company signs in with its own identity provider through Keycloak Organizations, and a FireBIM administrator onboards each company by hand.

- Each company is an organization with its email domains and one linked identity provider, over OIDC. SAML providers are not supported yet; see "Restricting a provider to its own domains".
- A user who enters an address at a company domain is sent to that company's identity provider. This works when the domain is typed in upper case too.
- Keycloak holds identity and organization membership. The API server holds roles and permissions inside the organization.
- A person who registers with a company address before the company is onboarded is an ordinary user with a password. Onboarding moves them; nothing happens automatically.

### Onboarding steps

1. The company supplies its email domains and the details of its OIDC identity provider.
2. The administrator confirms the company controls each domain, for example with a DNS record.
3. The administrator creates the identity provider and the organization in Keycloak's admin console, marks each domain verified and routes it to the provider.
4. The administrator runs the provisioning script, which restricts the provider to the organization's verified domains, and confirms that its check mode passes.
5. A company user completes a test login.
6. Only then, the administrator moves staff who registered with a password earlier; see "Moving staff who already have a password".

Step 4 is repeated whenever the organization's verified domains change. The full procedure is in `keycloak/README.md` in the API server repository.

### Restricting a provider to its own domains

Keycloak trusts the email address a company's provider sends, and nothing in Keycloak by itself ties that address to the company's own domains.

Each company provider is therefore restricted by configuration:

- Keycloak refuses a sign-in unless the `email` in the provider's ID token is at one of the organization's verified domains. The refusal comes before any account is created or linked.
- Keycloak takes the address from the ID token only. Otherwise a provider could send its own domain in the ID token and another address through the userinfo endpoint, which the check does not see.
- The provisioning script applies both settings to every provider linked to an organization in the live realm, including one created by hand. Its check mode changes nothing and fails when a provider is not restricted; it should run on a schedule against staging and production.

**SAML:** the settings exist for OIDC providers only. SAML identity providers are therefore switched off in the Keycloak image: Keycloak refuses to create one and the admin console does not offer the type. The provisioning script also fails for an enabled SAML provider linked to an organization. A SAML company cannot be onboarded until an equivalent restriction is built and tested.

### Moving staff who already have a password

Keycloak never redirects a user who has a password to the company's provider. An onboarding endpoint in the API, for administrators only, moves such users.

- **What it does:** for each verified domain of the organization that is routed to a provider, it finds the accounts with a verified address at that domain. It removes the password, adds the organization membership and emails the user. It runs as a dry run unless told otherwise.
- **The next sign-in:** the user is sent to the company's provider and lands in the same account with all their data, with no confirmation screen or email.
- **Membership type:** moved users become unmanaged members, so their account survives if the organization is deleted. Users created through the provider become managed members.
- **What it leaves alone:** accounts with an unverified address, which may belong to someone else, and administrators' accounts, which the API's Keycloak account may not change.
- **Review profile page:** a user sees Keycloak's "review profile" page once when the provider sends no given or family name.

### Self-service later

Self-service onboarding is deferred and does not change the design. Delegated organization administration arrived in Keycloak 26.7, but a test on the prototype showed that a delegated administrator cannot configure an identity provider. Self-service therefore needs a page in the web app that calls Keycloak's admin API through the API server.

A self-service page must keep the proof of domain control.

### Removing a user

When a company removes someone at its identity provider, new sign-ins fail at once. Two things end the access they already have:

- **The sign-in age rule:** a sign-in through a company's provider is accepted for 24 hours; see below. After that the user has to pass through the company's provider again, which refuses them.
- **Deactivating the user in FireBIM:** the admin page's Deactivate also disables the Keycloak account and stops the user's personal service accounts. Tokens are no longer renewed, so access ends when the current access token expires, at most 5 minutes later.

Deactivate an account, never delete it. A deleted account that signs in again gets a new Keycloak ID, and the API refuses it with `ACCOUNT_NOT_LINKED`. The repair is described under "What ties a user to their data".

### Sign-in age for company users

A user who signed in through a company's identity provider must have signed in there within the last 24 hours, whichever client they use.

- **Why:** Keycloak has no session lifetime per identity provider, and FireBIM asks the company's provider only at sign-in. Without the rule a session of up to 60 days would outlast a removal at the company.
- **How the API knows:** every access token carries the identity provider the session was signed in with (claim `idp`) next to `auth_time`, which keeps its value when a token is renewed. The claim comes from Keycloak's built-in `basic` scope, which also supplies the subject, so no client can be without it. A third-party app's token therefore shows the alias of the user's company provider.
- **The refusal:** 401 in the form of RFC 9470, with `error="insufficient_user_authentication"` and `max_age` in the challenge, and the code `REAUTH_REQUIRED` in the body. Renewing the token does not help.
- **What a client does:** it sends the user through sign-in again with `max_age` from the challenge and the user's address as `login_hint`. While the user is still signed in at the company, this shows no page. Without the hint Keycloak shows a password page, which a company user cannot pass.
- **The official web app:** on a page in use it shows a dialog and signs in again in a new tab, so the work on the page is kept. On a fresh load it redirects.
- **Cached logins:** for a company user a login kept with `offline_access` works for 24 hours, and then the app has to authorize again.
- **Device flow:** its request cannot ask for a fresh sign-in. A company user first signs in again in the same browser, for example by opening the web app, and then repeats the device sign-in.
- **Not affected:** sign-ins with a password or a social provider, and service accounts. Unattended automation uses a service account.
- **Setting:** `COMPANY_SIGN_IN_MAX_AGE_SECONDS` in the API, 86400 by default; 0 switches the rule off.

### Documented limits

These come from Keycloak's Server Administration Guide and release notes for 26.8.

- **Users with an existing password:** such a user "is not automatically redirected to the identity provider but asked to authenticate using their credentials". The onboarding endpoint above is the step that moves them.
- **One organization per domain:** "A domain cannot be shared across organizations in the same realm."
- **Organization data in tokens:** it is included only when the client requests the `organization` scope.
- **Authorization policies:** Keycloak's own policies work at realm level, not per organization. The design already keeps roles and permissions inside an organization in the API server.
- **Still changing:** 26.8 moved routing from the identity provider to each domain and added identity providers shared between organizations. Each minor upgrade needs a read of the Organizations release notes.

The 26.8 changes cover two earlier community reports: that one identity provider could serve only one organization, and that several domains per provider caused problems. A third report, that login failed when a user typed the domain in upper case, does not hold on 26.8.3: the local cluster's checks sign in with an upper-case domain.

## Third-party developer programme

Developers register apps themselves on a developer page and get limited access at once. A manual review by a FireBIM administrator lifts the limits.

### Registration

- The developer page lives in the official web app. The API server creates the client in Keycloak through the supported Admin REST API, using a narrowly scoped service account.
- Every app has an accountable owner, a user or an organization. Anonymous dynamic client registration (RFC 7591) therefore stays off. Two of Keycloak's High-severity advisories in 2026 are in dynamic client registration, which supports keeping it off.
- The developer chooses the client type, the redirect URIs and the scopes.
- Redirect URIs must use HTTPS, or HTTP on a loopback address. Wildcards, fragments and private-use schemes are refused. Loopback HTTP is allowed for confidential apps too, for server-side apps under development; an approved confidential app must use HTTPS only.
- The same page creates service accounts and registers their keys.
- **Owner field:** an organization the user belongs to but does not administer is listed as a locked option that cannot be chosen, with the reason. Organization admin is granted by a FireBIM administrator through the API (`PUT /admin/organizations/{org_id}/admins/{user_id}`); there is no page for it yet.
- A confidential app's secret can be replaced; the old one stops working at once. Replacing a service account's keys replaces all of them, so a rollover means registering the old and new key together first.

### The API's account in Keycloak

The service account the API uses for the Admin REST API is limited by Keycloak's fine-grained admin permissions.

- **It can:** create, change and delete third-party apps and service accounts, manage users who are not administrators, and manage organization membership.
- **It cannot:** change the official clients or read their secrets, change an administrator's account, add anyone to the admin group, read identity provider settings or change the realm's default scopes. Each refusal was checked against a running realm.
- **Consequences:** an administrator withdraws their own app approvals in Keycloak's account console, and adding an administrator needs a realm administrator.

### Tiers

| | Unapproved app | Approved app |
| --- | --- | --- |
| Scopes | Open tier only | Open tier, plus the approval-required scopes granted in review |
| Users | Capped at 25 by default; configurable | No cap |
| Consent screen | Shows an "unverified" warning | No warning |

### Where each limit is enforced

| Limit | Enforced by |
| --- | --- |
| Scopes | Keycloak, through the scopes assigned to each client |
| Unverified warning | Keycloak's login theme, reading an attribute on the client; one template of the theme is overridden for it |
| User cap | The API server, counting distinct users per client and refusing a new user's calls with `APP_USER_CAP_REACHED`; no built-in cap was found in Keycloak |

### What approval involves

Approval is a form and a manual review, modelled on Google's OAuth verification but kept light. No security audit or penetration test is required.

- **Developer identity:** a verified email address. Organizations also prove domain ownership with a DNS record, and redirect URIs must sit on that domain.
- **App presentation:** name, logo, homepage, privacy policy and support contact. The name and logo must not be confusable with FireBIM or another brand.
- **Scope justification:** one sentence per approval-required scope.
- **Technical checks:** HTTPS redirect URIs without wildcards, the correct client type, and no secret embedded in a browser or desktop app.
- **Developer terms:** acceptance of the API terms, and a security contact.

As built, the approval request collects the homepage, privacy policy, support contact, security contact, a justification per scope and acceptance of the terms. An administrator reviews it in a queue in the web app. The DNS proof for organizations and the check of name and logo are manual steps for the reviewer; nothing automates them.

### After approval

- Approval covers a specific set of scopes. Adding scopes later triggers a new review.
- A change to a reviewed detail of an approved app (name, logo, homepage, privacy policy, redirect URIs, web origins) makes it unverified again until it is reviewed.
- Any app can be suspended. Suspension disables the client and revokes its tokens.

### What users see

- **Consent screen:** the app's name, the "unverified" warning for an unapproved app, and each scope in plain words. Technical scopes such as "User roles" are not listed.
- **Apps you have approved:** a page in the official web app lists each app with its scopes and the date of approval, and lets the user withdraw it. The app then has to ask for consent again.

## Official web frontend

The official web app holds its own tokens in the browser and calls `api.firebim.org` directly. This replaces the current next-auth session and the `/api/proxy` route, and makes the web tier stateless.

### Where this sits in the standard

RFC 10017 (BCP 212, August 2026) describes three patterns "in decreasing order of security": a backend-for-frontend, a token-mediating backend, and a browser-based OAuth client. This design uses the third.

The RFC says the backend-for-frontend is "strongly recommended for business applications, sensitive applications, and applications that handle personal data". The direct pattern is therefore a described and permitted pattern, but not the RFC's recommendation for an application like FireBIM. FireBIM uses the direct pattern for now, because switching later is cheap.

Two things favour the direct pattern. It meets the preferences for a stateless frontend and direct API calls. Third-party browser frontends use it regardless, so the API has to be safe under it.

### Switching to a backend-for-frontend later

The switch is contained to the web app and one Keycloak setting. The API server and every third-party client stay as they are.

| Part | Change |
| --- | --- |
| Keycloak | The official client becomes confidential |
| Official web app | Server-side login, a session cookie and a proxy route return, in the same shape as today's next-auth and `/api/proxy` |
| API server | None |
| Third-party clients | None |

Two conditions keep the switch cheap:

- All API calls go through one client module, today `src/utils/api-client.ts`, and all token handling through one auth module.
- The web app keeps a server runtime and is not moved to static-only hosting.

### Requirements for the browser client

- Authorization Code with PKCE and exact redirect URI matching.
- Refresh tokens rotated with reuse detection or bound with DPoP. The official client does both.
- Tokens kept in memory, not in `localStorage`.
- A DPoP key that cannot be exported from the browser.

### As built

The web app uses `oidc-client-ts` 3.5 and meets every requirement above.

- **Tokens:** held in the page's memory only. The DPoP key is stored in IndexedDB as a key the browser will not export.
- **Reload:** tokens are gone after a reload. The app gets new ones from the Keycloak session through a hidden frame, without a visible redirect.
- **One refresh at a time:** the library's own renewal timer is off, and every renewal goes through a single path. Two renewals at once would send one rotating refresh token twice, which Keycloak treats as theft and answers by ending the session.
- **Network failures:** only a definite refusal from Keycloak signs the user out. A timeout, a lost connection or a server error keeps the tokens, and the next request tries again.
- **Idle tabs:** tokens are renewed only while the user has used the tab within the last 15 minutes. On a tab nobody uses, renewals and the requests that need a new token wait for the next real input, so a page that polls does not keep the session alive. When the user comes back, the tab renews with its refresh token for as long as the Keycloak session lives.
- **What counts as use:** pointer, keyboard, wheel and touch input, clicks, form input, paste, drop, and the tab or window coming back into view. A pointer resting over content that updates does not count. An IFC upload counts as use while it runs, so a long upload cannot stall half-way.
- **When a session ends under a signed-in page:** the page stays as it is under a dialog, "Your session has ended", and its requests wait. "Sign in again" is a plain link that opens Keycloak's sign-in in a new tab; afterwards the page continues with new tokens bound to the same DPoP key, and the waiting requests go out. Unsaved work is kept, including the rule builder's canvas.
- **How the new tab hands the sign-in back:** the page prepares the authorization request ahead, so the link has a real address. Keycloak returns the tab to the callback page, which passes the response to the original page over a `BroadcastChannel` named after the request. The original page exchanges the code. The tab then closes itself, or says "You are signed in" and that it can be closed when the browser does not let it close (after a middle click or Ctrl/Cmd+click).
- **Why a link and not a popup window:** a link the user clicks is never blocked, and it needs no fallback. The popup built first needed "Sign in in this tab" for blocked popups, which loses the work; both are removed.
- **The address as a hint:** the request carries the previous user's address as `login_hint`, and the dialog shows it. A password user lands on the password page; a company user goes straight to the company's provider, and sees no page at all while still signed in there. Keycloak passes the address on to the company's provider.
- **The other paths out of that dialog:**
  - "Use another account" is a quiet second link without the hint. Keycloak's own "Restart login" keeps the hint, so it cannot serve for this.
  - A different user signing in gets a freshly loaded app at the dashboard; the waiting requests are dropped.
  - If the original page is closed or reloaded before the sign-in finishes, the tab becomes the app at the dashboard.
  - The links are prepared again every ten minutes, and the last three rounds stay valid.
- **Other behaviour:**
  - An administrator on an admin page gets ordinary tokens from the tab, and the page then redirects for the one-time code. Unsaved input on that admin page is lost unless the page keeps it in the address, as the user search does.
  - A visit without a session and an explicit sign-out go by redirect as before.
- **Content Security Policy:** enforced, with a fresh nonce per request and no inline or evaluated scripts. Every page is therefore rendered on the server per request, which needs the server runtime that a later backend-for-frontend would also need.
- **One image for every environment:** the four settings the browser needs (the app, API and issuer addresses and the client ID) are filled in when the container starts.
- **Both conditions for a later switch hold:** API calls go through `src/utils/api-client.ts`, and token handling through `src/lib/auth/`.

### What DPoP covers

DPoP binds the official client's tokens to a key that the browser will not export. A token that leaks from storage, logs or the network, or that a script copies out of the page, is useless without that key. DPoP does not protect against script that runs inside the page itself; the defences below are for that.

### Defences against cross-site scripting

- A strict Content Security Policy.
- Careful dependency hygiene.
- Access tokens of 5 minutes.
- Refresh rotation with reuse detection.
- Step-up multi-factor authentication for the admin scope.

## What is built

Most of the work was Keycloak configuration plus a developer page; the API server keeps its existing shape of one authentication dependency.

### Keycloak

- Two or more replicas on the existing PostgreSQL cluster. Keycloak needs no quorum of its own and keeps sessions in the database, so its availability follows the database. On the local cluster a signed-in session survived the deletion of each of two replicas in turn.
- Realm configuration kept as code in `keycloak/` in the API server repository: clients, scopes, sign-in flows, client policies and admin permissions. A provisioning script applies it through the Admin REST API and can be run again safely. Addresses and secrets come from the environment, so one set of files serves local, staging and production.
- A real company's organization and identity provider are created in the admin console during onboarding, not in the files. The provisioning script then restricts the provider; see "Company login".
- Sign-in sources: email and password with email verification, plus Google, Microsoft, GitHub and generic OIDC providers. Each social provider is created only once its credentials are set.
- Client settings: consent for third-party clients, DPoP, and the scopes each client may request.
- A login theme with the FireBIM logo and colours, including the "unverified" warning on the consent screen. It is one stylesheet and one overridden template on top of Keycloak's stock theme.
- A Keycloak image built from the API server repository: the stock image, the theme and the build options applied ahead of time, with SAML identity providers off and metrics for user events on. CI publishes it next to the API and worker images, and every environment runs it.
- The API image carries the provisioning script, the realm file and the migration script, so provisioning, its scheduled check and the migration run as jobs inside a cluster.
- No custom Java extension is used anywhere.

### Operating Keycloak

- **Version:** start on 26.8.x, which is supported until 30 September 2027. The implementation is built and tested on 26.8.3.
- **Patching:** apply patch releases within days. The ten most recent advisories, from June to November 2026, include one Critical and seven High. Patch releases roll out without downtime; other upgrades cause downtime.
- **Keycloak 27:** it is scheduled for March 2027. It breaks custom login themes, removes deprecated Admin REST API fields and removes the "Full scope allowed" switch. The login theme and the API server's admin calls are therefore built against the non-deprecated 26.8 surface, and "Full scope allowed" is off on every client. The port is the theme's stylesheet, its one template and its properties file, estimated at about a day. Keycloak 27 also removes the `--optimized` start flag, which the local cluster's image uses.
- **Pod placement:** Keycloak's default spread setting is `ScheduleAnyway`, which lets both replicas land on one node. It needs setting explicitly.

### API server

- Token validation points at Keycloak's issuer and keys, and checks audience and scopes.
- The single authentication dependency, `get_current_user` in `app/auth/jwt.py`, is followed by one that resolves a principal: a user, a personal service account or an organization service account. Every route checks the principal's scopes.
- The rate limiter's separate verifier in `app/auth/token_identity.py` follows the same change.
- New endpoints manage apps, service accounts, keys, secrets, approval state and suspension through Keycloak's admin API.
- The user cap for unapproved apps.
- Cross-origin access for the origins of registered third-party frontends.
- DPoP validation with the shared replay table.
- Endpoints for the apps a user has approved, for company onboarding, and the dummy `GET /demo/approved`.
- A script that migrates the Authentik users.
- Outgoing email for the onboarding notice, through new optional SMTP settings.
- The local docker-compose stack runs Keycloak in place of Authentik.

### Official web app

- `oidc-client-ts` replaces next-auth and the `/api/proxy` route.
- The developer page, the service-account page and the approval queue for administrators.
- An account menu with the "Apps you have approved" page and a link to Keycloak's account console.
- A strict Content Security Policy.
- A "Your session has ended" dialog with sign-in in a new tab, which keeps the page and its unsaved work.
- A page for a sign-in the API does not accept as linked, and a locked owner option for organizations the user does not administer.

### Developer documentation

Worked examples for each flow are in the `firebim-examples` repository, written with the standard libraries listed above. Nothing FireBIM-specific is required to call the API.

| Example | Flow | Language and library |
| --- | --- | --- |
| Browser frontend | Authorization Code with PKCE, public client | TypeScript, `oidc-client-ts` |
| Server-side web app | Authorization Code with PKCE, confidential client | Python, Flask and Authlib |
| Desktop app | Authorization Code with PKCE on a loopback redirect | C#, `Duende.IdentityModel.OidcClient` |
| Command-line tool | Device Authorization with a cached login, refresh and logout | Python, Authlib |
| Script with a secret | Client Credentials with a client secret | Python, Authlib |
| Script with a key pair | Client Credentials with `private_key_jwt` | Python, Authlib |

- Addresses come from the environment and default to production; the README gives the staging values.
- Each example handles an expired token and a refused scope, and the examples with a user also handle withdrawn consent.
- The examples only read from the API, so trying them uploads nothing.
- No secret is committed; the README has a step for registering an app.
- The examples use plain bearer tokens with rotated refresh tokens, not DPoP.
- The licence is MIT-0, which places no conditions on reuse whatever licence the API server gets.
- A workload identity federation example follows when that feature is built.

### What a deployment has to provide

- **Keycloak:** the image built from `docker/keycloak/Dockerfile`, with its own database. One replica is enough to run it; high availability takes two or more.
- **What is published:** only the realm's own paths and Keycloak's static resources. The admin console, the admin API and the master realm are not reachable from the internet.
- **Realm provisioning:** `keycloak/provision.py` runs from the API image after each deployment of the API, and its check mode runs regularly and raises an alert when it fails.
- **Headers on the auth hostname:** nothing in front of Keycloak may replace its `X-Frame-Options` header, or the account console hangs.
- **Database migrations:** the API only creates missing tables at startup, which does not add the subject column to an existing table. The migrations run before the new version starts.
- **Mail:** Keycloak sends the verification and "Forgot password" mails, so the mail settings have to be in place before cutover. The migration depends on them.
- **Monitoring:** the API's health check is named `auth_server`, where it was `authentik`.

## Migration from Authentik

The existing users are recreated in Keycloak by a script and keep all their data and their password. At the first sign-in Keycloak asks them to confirm their address.

### What ties a user to their data

- On `main` the API server matches a token to a row in its `users` table by the column `authentik_sub`, the subject Authentik issues. The new code matches on a neutral `subject` column.
- All other data points at the local `users.id`, which does not change.
- Migration therefore means giving each user row its new Keycloak subject before cutover.
- Without that mapping a returning user is treated as new, and the API refuses them with `ACCOUNT_NOT_LINKED` because the username is taken. The web app then shows one page, "This sign-in is not connected to your FireBIM account", with the address and "Sign out", and sends no further requests.
- The same happens after cutover if a Keycloak account is deleted and made again. The repair is to write the new Keycloak ID to the user's `subject`. To remove someone's access, disable the Keycloak account; do not delete it.

### Steps

1. Rehearse the whole procedure in staging, on `auth.staging.firebim.org`.
2. Export the users from Authentik: username, email, name, active flag, admin-group membership, the subject Authentik issued and the stored password hash. The file is handled as a secret and deleted after the migration.
3. A database migration adds the `subject` column to `users`. The old `authentik_sub` column becomes optional and stays until Authentik is removed.
4. The script `scripts/migrate_authentik_users.py` plans every user before it writes anything, and stops without writing on any conflict. It then creates each user in Keycloak through its admin API, with the password hash from Authentik, and writes the new Keycloak user ID to `subject`, matched by Authentik's subject or else by username. It has a dry-run mode and can be run again safely.
5. Admin access moves across: the script adds administrators to the Keycloak group `firebim-admins`, which reaches the API in the `groups` claim, and marks them to set up a one-time code at their first sign-in.
6. Cutover happens in a maintenance window. Authentik is taken off the hostname, Keycloak takes it over, and the new API server and web app are deployed. Everyone is signed out.
7. Each user gets a manual email. Those whose password was carried over sign in with it and confirm their address through one mail from Keycloak. The others choose "Forgot password" on the sign-in page, and completing the reset shows they control the address. The script prints both lists.
8. Authentik and its database are kept as a backup for a few weeks, then removed.

### What the implementation added

- **A temporary Keycloak client for the script:** the API's own Keycloak account may not add anyone to the admin group, so the script runs with a temporary client that has realm-administrator rights. The client should be removed afterwards.
- **Usernames become email addresses:** Keycloak uses the email address as the username, and the API copies it at the user's first sign-in. Only display and the admin user list's search and sort use the username; data and ownership follow `users.id`.
- **Admin lists in configuration are gone:** the settings that listed admin subjects and emails are removed, so nothing there needs replacing.
- **Names are carried over:** Authentik holds one name field, and Keycloak wants a first and a last name. The script splits at the last space, which is the rule Keycloak itself applies to names from an identity provider. A one-word name becomes the first name only. An account that already exists in Keycloak gets a name only if it has neither.
- **A migrated user's first sign-in takes one mail:** Authentik did not verify addresses. An account with a carried-over password starts unverified, and Keycloak sends one verification mail at the first sign-in. An account without one starts verified and gets one reset mail, which proves the address. A user with a one-word name or none is asked for the missing part first.
- **Keycloak replaces the imported hash:** at the first sign-in it stores the password again in its own format.
- **Accounts that already exist in Keycloak:** the script reuses one only when its address matches and is verified, and it never writes a password to it. Anything else is a conflict that the operator settles before anything is written.

### How passwords are carried over

Authentik stores passwords as PBKDF2 with SHA-256, a format Keycloak can import as it is. Only that format is carried over. An account with another format, or without a usable password, takes the "Forgot password" path.

### Hostnames

| Environment | Hostname |
| --- | --- |
| Production | `auth.firebim.org` |
| Staging | `auth.staging.firebim.org` |

`auth.firebim.org` serves Authentik today, and Keycloak takes it over at cutover. The two systems do not run side by side in production. The issuer URL changes with the move, so tokens issued by Authentik are rejected automatically.

### Rollback

Until Authentik is removed, rollback is redeploying the previous API server and web app and pointing the hostname back. The old subject column is untouched, so existing users match again. Accounts created after cutover would not exist in Authentik.

## Deferred

Nothing deferred here blocks the launch design, and each item can be added later without changing what third parties integrate against.

| Item | Why not now | What adding it later takes |
| --- | --- | --- |
| Personal access tokens | Cached logins and service accounts cover scripts with standard flows. A long-lived token would bypass Keycloak. | A token table, create and revoke endpoints, a second branch in the API authentication dependency and the rate limiter, and a settings page. No Keycloak change. |
| API keys | The same mechanism as a personal access token with a different owner. | An owner column on that token table. |
| SDK | Standard OAuth libraries and the OpenAPI specification are enough. | A typed client generated from the OpenAPI specification. |
| Command-line tool | Not needed at launch; it would come before an SDK. | A small tool that wraps the login flows and prints a current access token. |
| Self-service company onboarding | Manual onboarding is enough to start. | A page in the web app and API endpoints that call Keycloak's admin API, including the proof of domain control. Delegated administration in Keycloak cannot configure an identity provider. |
| Workload identity federation | Deferred by decision. No test of a CI system has been run. | Keycloak configuration, a test with GitHub Actions tokens, and an example. |
| SCIM from a company's directory | Deferred by decision. The 24-hour sign-in age rule bounds lingering access without it. | Switching on Keycloak's SCIM server for the realm, after testing how it confines a company's access and how it handles deletes. |
| SAML company providers | The restriction that stops a provider asserting other domains exists for OIDC only, and SAML identity providers are switched off in the Keycloak image. A company that offers only SAML cannot be onboarded until then. | An equivalent restriction for SAML, tested with the same takeover cases, and the switch turned back on. |
| A reuse window for the admin one-time code | Keycloak's configuration asks for the code on every request for the admin scope. | A custom Keycloak extension, which the design otherwise avoids. |
| Backend-for-frontend for the official app | The direct pattern meets the preferences, and the switch is cheap. | See "Switching to a backend-for-frontend later". |

## Sources

The realm, the admin sign-in, the API's Keycloak account and company onboarding are documented in [keycloak/README.md](../keycloak/README.md).

Pages read:

- [Keycloak 26.6.0 released](https://www.keycloak.org/2026/04/keycloak-2660-released)
- [Federated client authentication - no more secrets](https://www.keycloak.org/2026/01/federated-client-authentication)
- [Official support for DPoP in Keycloak 26.4](https://www.keycloak.org/2025/10/dpop-support-26-4)
- [Fine-grained admin permissions for Organizations](https://www.keycloak.org/2026/05/org-fgap)
- [Keycloak 26.8.3 released](https://www.keycloak.org/2026/12/keycloak-2683-released)
- [Breaking changes in Keycloak 27](https://www.keycloak.org/2026/12/keycloak-27-breaking-changes)
- [Keycloak Server Administration Guide](https://www.keycloak.org/docs/latest/server_admin/index.html)
- [Keycloak release notes](https://www.keycloak.org/docs/latest/release_notes/index.html)
- [Keycloak security advisories](https://github.com/keycloak/keycloak/security/advisories)
- [Keycloak single-cluster high availability concepts](https://www.keycloak.org/high-availability/single-cluster/concepts)
- [RFC 10017, OAuth 2.0 for Browser-Based Applications](https://datatracker.ietf.org/doc/draft-ietf-oauth-browser-based-apps/)
