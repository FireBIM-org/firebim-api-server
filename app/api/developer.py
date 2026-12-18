"""Developer endpoints: register and manage third-party apps and service accounts (docs/auth-design.md,
"Third-party developer programme"). The API owns registration and approval and creates the clients in the
authorization server.

All routes need a user signed in through an official client (the developer page lives in the web app); apps and
service accounts owned by an organization need its organization-admin role (an API role, granted by platform admins)
and membership of the organization in the authorization server, or a platform admin session.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Response, status
from sqlmodel import Session, or_, select

from app.auth import app_registry as registry
from app.auth.authz_server_admin import AuthServerAdmin, get_auth_server_admin
from app.auth.jwt import get_current_principal
from app.auth.principal import Principal, provision_service_account_user
from app.core.config import settings
from app.core.errors import ApiError
from app.models.database import get_db
from app.models.models import OAuthApp, ServiceAccount
from app.schemas.developer import (
    App,
    AppCreate,
    AppCreated,
    ApprovalRequest,
    AppUpdate,
    ClientSecret,
    Organization,
    Scope,
    ServiceAccountCreate,
    ServiceAccountCreated,
    ServiceAccountKeys,
)
from app.schemas.developer import ServiceAccount as ServiceAccountSchema

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/developer", tags=["developer"])


async def get_developer(principal: Principal = Depends(get_current_principal)) -> Principal:
    registry.require_developer(principal)
    return principal


def app_response(app: OAuthApp, user_count: int) -> App:
    return App(
        id=app.id,
        client_id=app.client_id,
        name=app.name,
        description=app.description,
        client_type=app.client_type,
        redirect_uris=list(app.redirect_uris or []),
        web_origins=list(app.web_origins or []),
        post_logout_redirect_uris=list(app.post_logout_redirect_uris or []),
        device_flow=app.device_flow,
        scopes=list(app.scopes or []),
        approved_scopes=list(app.approved_scopes or []),
        status=app.status,
        verified=app.verified,
        review_version=app.review_version,
        user_count=user_count,
        user_cap=None if app.verified else settings.UNAPPROVED_APP_USER_CAP,
        owner_type=app.owner_type,
        owner_id=app.owner_id,
        homepage_url=app.homepage_url,
        privacy_policy_url=app.privacy_policy_url,
        logo_url=app.logo_url,
        support_contact=app.support_contact,
        security_contact=app.security_contact,
        scope_justifications=dict(app.scope_justifications or {}),
        review_note=app.review_note,
        created_at=app.created_at,
        updated_at=app.updated_at,
    )


def service_account_response(account: ServiceAccount) -> ServiceAccountSchema:
    return ServiceAccountSchema(
        id=account.id,
        client_id=account.client_id,
        name=account.name,
        owner_type=account.owner_type,
        owner_id=account.owner_id,
        auth_method=account.auth_method,
        scopes=list(account.scopes or []),
        status=account.status,
        key_ids=list(account.key_ids or []),
        created_at=account.created_at,
    )


async def _load_app(db: Session, admin: AuthServerAdmin, principal: Principal, app_id: str) -> OAuthApp:
    app = db.get(OAuthApp, app_id)
    if app is None:
        raise ApiError(404, "App not found", "NOT_FOUND")
    try:
        await registry.require_owner_access(db, admin, principal, app.owner_type, app.owner_id)
    except ApiError as exc:
        if exc.status_code == 404:
            raise ApiError(404, "App not found", "NOT_FOUND") from None
        raise
    return app


async def _load_service_account(
    db: Session, admin: AuthServerAdmin, principal: Principal, sa_id: str
) -> ServiceAccount:
    account = db.get(ServiceAccount, sa_id)
    if account is None:
        raise ApiError(404, "Service account not found", "NOT_FOUND")
    try:
        await registry.require_owner_access(db, admin, principal, account.owner_type, account.owner_id)
    except ApiError as exc:
        if exc.status_code == 404:
            raise ApiError(404, "Service account not found", "NOT_FOUND") from None
        raise
    return account


# --- scopes and organizations -----------------------------------------------------------------------------------------


@router.get("/scopes", response_model=list[Scope])
async def list_scopes(
    _principal: Principal = Depends(get_developer), admin: AuthServerAdmin = Depends(get_auth_server_admin)
) -> list[Scope]:
    """The API scopes apps and service accounts can ask for, with their tier. First-party scopes are listed so the
    page can explain them, but they cannot be assigned."""
    scopes = await registry.tiered_scopes(admin)
    return [
        Scope(name=scope.name, description=scope.description, tier=scope.tier)
        for scope in sorted(scopes.values(), key=lambda item: item.name)
        if scope.tier in (registry.OPEN, registry.APPROVAL, registry.FIRST_PARTY)
    ]


@router.get("/organizations", response_model=list[Organization])
async def list_organizations(
    principal: Principal = Depends(get_developer),
    db: Session = Depends(get_db),
    admin: AuthServerAdmin = Depends(get_auth_server_admin),
) -> list[Organization]:
    """The caller's organizations (membership in the authorization server) and whether they administer each."""
    organizations = await registry.call(admin.user_organizations(principal.subject))
    admin_of = registry.org_admin_ids(db, principal.user.id)
    return [
        Organization(
            id=org["id"], name=org.get("name") or org["id"], alias=org.get("alias"), is_org_admin=org["id"] in admin_of
        )
        for org in organizations
        if org.get("id")
    ]


# --- apps -------------------------------------------------------------------------------------------------------------


@router.get("/apps", response_model=list[App])
async def list_apps(
    principal: Principal = Depends(get_developer),
    db: Session = Depends(get_db),
    admin: AuthServerAdmin = Depends(get_auth_server_admin),
) -> list[App]:
    """Apps owned by the caller or by organizations the caller administers."""
    organizations = await registry.manageable_organizations(db, admin, principal)
    conditions = [(OAuthApp.owner_type == "user") & (OAuthApp.owner_id == principal.user.id)]
    if organizations:
        conditions.append((OAuthApp.owner_type == "organization") & OAuthApp.owner_id.in_(organizations))
    apps = db.exec(select(OAuthApp).where(or_(*conditions)).order_by(OAuthApp.created_at)).all()
    counts = registry.app_user_counts(db, [app.id for app in apps])
    return [app_response(app, counts.get(app.id, 0)) for app in apps]


@router.post("/apps", response_model=AppCreated, status_code=status.HTTP_201_CREATED)
async def create_app(
    payload: AppCreate,
    principal: Principal = Depends(get_developer),
    db: Session = Depends(get_db),
    admin: AuthServerAdmin = Depends(get_auth_server_admin),
) -> AppCreated:
    """Register an app. It starts unapproved: open-tier scopes only, a user cap and an "unverified" consent screen."""
    owner_type, owner_id = registry.resolve_owner(payload.owner, principal)
    await registry.require_owner_access(db, admin, principal, owner_type, owner_id)
    name = registry.check_app_name(payload.name, principal)
    redirects, origins, logouts = registry.check_app_uris(
        client_type=payload.client_type,
        redirect_uris=payload.redirect_uris,
        web_origins=payload.web_origins,
        post_logout_redirect_uris=payload.post_logout_redirect_uris,
        device_flow=payload.device_flow,
    )
    tiers = await registry.tiered_scopes(admin)
    scopes = registry.check_requested_scopes(payload.scopes, tiers, allow_approval=True)
    app = OAuthApp(
        client_id=registry.new_client_id("app"),
        name=name,
        description=payload.description,
        client_type=payload.client_type,
        redirect_uris=redirects,
        web_origins=origins,
        post_logout_redirect_uris=logouts,
        device_flow=payload.device_flow,
        scopes=scopes,
        approved_scopes=[],
        status=registry.UNAPPROVED,
        verified=False,
        owner_type=owner_type,
        owner_id=owner_id,
        created_by=principal.user.id,
        homepage_url=registry.check_optional_url(payload.homepage_url, registry.APP_URL_FIELDS["homepage_url"]),
        privacy_policy_url=registry.check_optional_url(
            payload.privacy_policy_url, registry.APP_URL_FIELDS["privacy_policy_url"]
        ),
        logo_url=registry.check_optional_url(payload.logo_url, registry.APP_URL_FIELDS["logo_url"]),
        support_contact=payload.support_contact,
        created_at=registry.now(),
    )
    app.server_client_id = await registry.call(admin.create_client(registry.app_client_spec(app)))
    try:
        await registry.sync_app_scopes(admin, app, tiers)
        secret = None
        if app.client_type == "confidential":
            secret = await registry.call(admin.get_client_secret(app.server_client_id))
        db.add(app)
        db.commit()
        db.refresh(app)
    except Exception:
        db.rollback()
        logger.warning("Registering app %s failed; deleting its client again", app.client_id)
        await _delete_client_quietly(admin, app.server_client_id)
        raise
    return AppCreated(**app_response(app, 0).model_dump(), client_secret=secret)


async def _delete_client_quietly(admin: AuthServerAdmin, client_uuid: str | None) -> None:
    if not client_uuid:
        return
    try:
        await admin.delete_client(client_uuid)
    except Exception:
        logger.exception("Could not delete client %s from the authorization server", client_uuid)


@router.get("/apps/{app_id}", response_model=App)
async def get_app(
    app_id: str,
    principal: Principal = Depends(get_developer),
    db: Session = Depends(get_db),
    admin: AuthServerAdmin = Depends(get_auth_server_admin),
) -> App:
    app = await _load_app(db, admin, principal, app_id)
    return app_response(app, registry.app_user_count(db, app.id))


@router.patch("/apps/{app_id}", response_model=App)
async def update_app(
    app_id: str,
    payload: AppUpdate,
    principal: Principal = Depends(get_developer),
    db: Session = Depends(get_db),
    admin: AuthServerAdmin = Depends(get_auth_server_admin),
) -> App:
    """Change an app. A change of where users are sent or what they are shown (name, logo, homepage, privacy policy,
    redirect, post-logout or web origin URIs) makes a verified app unverified until it is reviewed again: the warning
    and the user cap return and its approval-tier scopes stop. An approval-tier scope beyond those approved takes
    effect only after an approval request and a review. Every change of a reviewed field changes review_version."""
    app = await _load_app(db, admin, principal, app_id)
    if app.status == registry.SUSPENDED:
        raise ApiError(409, "A suspended app cannot be changed", "APP_SUSPENDED")
    before = registry.reviewed_values(app)
    changes = payload.model_dump(exclude_unset=True)
    if "name" in changes and changes["name"] is not None:
        app.name = registry.check_app_name(changes["name"], principal)
    uri_fields = ("redirect_uris", "web_origins", "post_logout_redirect_uris")
    if any(name in changes for name in (*uri_fields, "device_flow")):
        current = {name: changes[name] or [] if name in changes else getattr(app, name) for name in uri_fields}
        device_flow = app.device_flow if changes.get("device_flow") is None else bool(changes["device_flow"])
        redirects, origins, logouts = registry.check_app_uris(
            client_type=app.client_type, device_flow=device_flow, **current
        )
        app.redirect_uris, app.web_origins, app.post_logout_redirect_uris = redirects, origins, logouts
        app.device_flow = device_flow
    for name in ("description", "support_contact"):
        if name in changes:
            setattr(app, name, changes[name])
    for name, what in registry.APP_URL_FIELDS.items():
        if name in changes:
            setattr(app, name, registry.check_optional_url(changes[name], what))
    tiers = await registry.tiered_scopes(admin)
    if changes.get("scopes") is not None:
        app.scopes = registry.check_requested_scopes(changes["scopes"], tiers, allow_approval=True)
    registry.note_changes(app, before)
    app.updated_at = registry.now()
    await registry.call(admin.update_client(app.server_client_id, registry.app_client_spec(app)))
    await registry.sync_app_scopes(admin, app, tiers)
    db.add(app)
    db.commit()
    db.refresh(app)
    return app_response(app, registry.app_user_count(db, app.id))


@router.delete("/apps/{app_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_app(
    app_id: str,
    principal: Principal = Depends(get_developer),
    db: Session = Depends(get_db),
    admin: AuthServerAdmin = Depends(get_auth_server_admin),
) -> Response:
    """Delete the app and its client; its tokens stop working."""
    app = await _load_app(db, admin, principal, app_id)
    if app.server_client_id:
        await registry.call(admin.delete_client(app.server_client_id))
    db.delete(app)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/apps/{app_id}/secret", response_model=ClientSecret)
async def rotate_app_secret(
    app_id: str,
    principal: Principal = Depends(get_developer),
    db: Session = Depends(get_db),
    admin: AuthServerAdmin = Depends(get_auth_server_admin),
) -> ClientSecret:
    """Issue a new client secret for a confidential app; the old one stops working at once. Shown once. The app keeps
    its approval and its users' consent."""
    app = await _load_app(db, admin, principal, app_id)
    if app.client_type != "confidential":
        raise ApiError(409, "A public app has no client secret", "PUBLIC_CLIENT")
    return ClientSecret(client_secret=await registry.call(admin.rotate_client_secret(app.server_client_id)))


@router.post("/apps/{app_id}/approval-request", response_model=App)
async def request_approval(
    app_id: str,
    payload: ApprovalRequest,
    principal: Principal = Depends(get_developer),
    db: Session = Depends(get_db),
    admin: AuthServerAdmin = Depends(get_auth_server_admin),
) -> App:
    """Ask for review. Each approval-tier scope the app asks for needs a one-sentence justification, unless one was
    given in an earlier request. An approved app asks again for approval-tier scopes added since."""
    app = await _load_app(db, admin, principal, app_id)
    if app.status == registry.SUSPENDED:
        raise ApiError(409, "A suspended app cannot ask for approval", "APP_SUSPENDED")
    tiers = await registry.tiered_scopes(admin)
    approval_scopes = [name for name in app.scopes or [] if name in tiers and tiers[name].tier == registry.APPROVAL]
    approved = set(app.approved_scopes or []) if app.verified else set()
    if app.status == registry.APPROVED and not set(approval_scopes) - approved:
        raise ApiError(409, "The app is approved; ask for more scopes to start a new review", "ALREADY_APPROVED")
    earlier = dict(app.scope_justifications or {})
    needing = sorted(name for name in approval_scopes if name not in approved)
    missing = [
        name for name in needing if not (payload.scope_justifications.get(name) or "").strip() and not earlier.get(name)
    ]
    if missing:
        raise ApiError(422, f"Justify each scope that needs approval: {', '.join(missing)}", "JUSTIFICATION_REQUIRED")
    app.homepage_url = registry.check_uri(
        payload.homepage_url, allow_loopback_http=False, what=registry.APP_URL_FIELDS["homepage_url"]
    )
    app.privacy_policy_url = registry.check_uri(
        payload.privacy_policy_url, allow_loopback_http=False, what=registry.APP_URL_FIELDS["privacy_policy_url"]
    )
    app.support_contact = payload.support_contact
    app.security_contact = payload.security_contact
    app.scope_justifications = {
        name: (payload.scope_justifications.get(name) or "").strip() or earlier[name]
        for name in approval_scopes
        if (payload.scope_justifications.get(name) or "").strip() or earlier.get(name)
    }
    app.terms_accepted_at = registry.now()
    app.status = registry.PENDING
    app.review_note = None
    app.review_version += 1
    app.updated_at = registry.now()
    await registry.call(admin.update_client(app.server_client_id, registry.app_client_spec(app)))
    db.add(app)
    db.commit()
    db.refresh(app)
    return app_response(app, registry.app_user_count(db, app.id))


# --- service accounts ------------------------------------------------------------------------------------------------


@router.get("/service-accounts", response_model=list[ServiceAccountSchema])
async def list_service_accounts(
    principal: Principal = Depends(get_developer),
    db: Session = Depends(get_db),
    admin: AuthServerAdmin = Depends(get_auth_server_admin),
) -> list[ServiceAccountSchema]:
    """Service accounts owned by the caller or by organizations the caller administers."""
    organizations = await registry.manageable_organizations(db, admin, principal)
    conditions = [(ServiceAccount.owner_type == "user") & (ServiceAccount.owner_id == principal.user.id)]
    if organizations:
        conditions.append((ServiceAccount.owner_type == "organization") & ServiceAccount.owner_id.in_(organizations))
    accounts = db.exec(select(ServiceAccount).where(or_(*conditions)).order_by(ServiceAccount.created_at)).all()
    return [service_account_response(account) for account in accounts]


@router.post("/service-accounts", response_model=ServiceAccountCreated, status_code=status.HTTP_201_CREATED)
async def create_service_account(
    payload: ServiceAccountCreate,
    principal: Principal = Depends(get_developer),
    db: Session = Depends(get_db),
    admin: AuthServerAdmin = Depends(get_auth_server_admin),
) -> ServiceAccountCreated:
    """Create a service account (client credentials). A personal one acts as its owner; an organization's one has
    only the roles assigned to it and survives people leaving."""
    owner_type, owner_id = registry.resolve_owner(payload.owner, principal)
    await registry.require_owner_access(db, admin, principal, owner_type, owner_id)
    name = payload.name.strip()
    if not name:
        raise ApiError(422, "The name must not be empty", "INVALID_CLIENT_METADATA")
    jwks = payload.jwks.model_dump() if payload.jwks else None
    if payload.auth_method == "private_key_jwt":
        if jwks is None:
            raise ApiError(422, "private_key_jwt needs the public keys (jwks)", "INVALID_JWKS")
        key_ids = registry.check_jwks(jwks)
    else:
        if jwks is not None:
            raise ApiError(422, "Keys are only used with private_key_jwt", "INVALID_JWKS")
        key_ids = []
    tiers = await registry.tiered_scopes(admin)
    scopes = registry.check_requested_scopes(payload.scopes, tiers, allow_approval=False)
    account = ServiceAccount(
        client_id=registry.new_client_id("sa"),
        subject="",
        name=name,
        owner_type=owner_type,
        owner_id=owner_id,
        created_by=principal.user.id,
        auth_method=payload.auth_method,
        scopes=scopes,
        key_ids=key_ids,
        status=registry.ACTIVE,
        created_at=registry.now(),
    )
    account.server_client_id = await registry.call(
        admin.create_client(registry.service_account_client_spec(account, jwks))
    )
    try:
        await registry.sync_service_account_scopes(admin, account, tiers)
        account.subject = (await registry.call(admin.get_service_account_user(account.server_client_id)))["id"]
        secret = None
        if payload.auth_method == "client_secret":
            secret = await registry.call(admin.get_client_secret(account.server_client_id))
        db.add(account)
        if owner_type == "organization":
            # The account and its own local user are committed together, or neither is.
            provision_service_account_user(db, account, commit=False)
        db.commit()
        db.refresh(account)
    except Exception:
        db.rollback()
        logger.warning("Creating service account %s failed; deleting its client again", account.client_id)
        await _delete_client_quietly(admin, account.server_client_id)
        raise
    return ServiceAccountCreated(**service_account_response(account).model_dump(), client_secret=secret)


@router.get("/service-accounts/{sa_id}", response_model=ServiceAccountSchema)
async def get_service_account(
    sa_id: str,
    principal: Principal = Depends(get_developer),
    db: Session = Depends(get_db),
    admin: AuthServerAdmin = Depends(get_auth_server_admin),
) -> ServiceAccountSchema:
    return service_account_response(await _load_service_account(db, admin, principal, sa_id))


@router.post("/service-accounts/{sa_id}/keys", response_model=ServiceAccountSchema)
async def replace_service_account_keys(
    sa_id: str,
    payload: ServiceAccountKeys,
    principal: Principal = Depends(get_developer),
    db: Session = Depends(get_db),
    admin: AuthServerAdmin = Depends(get_auth_server_admin),
) -> ServiceAccountSchema:
    """Replace the public keys of a private_key_jwt service account (rotation: upload old and new, then new only)."""
    account = await _load_service_account(db, admin, principal, sa_id)
    if account.auth_method != "private_key_jwt":
        raise ApiError(409, "This service account authenticates with a client secret", "WRONG_AUTH_METHOD")
    jwks = payload.jwks.model_dump()
    account.key_ids = registry.check_jwks(jwks)
    account.updated_at = registry.now()
    await registry.call(
        admin.update_client(account.server_client_id, registry.service_account_client_spec(account, jwks))
    )
    db.add(account)
    db.commit()
    db.refresh(account)
    return service_account_response(account)


@router.post("/service-accounts/{sa_id}/secret", response_model=ClientSecret)
async def rotate_service_account_secret(
    sa_id: str,
    principal: Principal = Depends(get_developer),
    db: Session = Depends(get_db),
    admin: AuthServerAdmin = Depends(get_auth_server_admin),
) -> ClientSecret:
    """Issue a new client secret; the old one stops working at once. Shown once."""
    account = await _load_service_account(db, admin, principal, sa_id)
    if account.auth_method != "client_secret":
        raise ApiError(409, "This service account authenticates with private_key_jwt", "WRONG_AUTH_METHOD")
    return ClientSecret(client_secret=await registry.call(admin.rotate_client_secret(account.server_client_id)))


@router.delete("/service-accounts/{sa_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_service_account(
    sa_id: str,
    principal: Principal = Depends(get_developer),
    db: Session = Depends(get_db),
    admin: AuthServerAdmin = Depends(get_auth_server_admin),
) -> Response:
    account = await _load_service_account(db, admin, principal, sa_id)
    if account.server_client_id:
        await registry.call(admin.delete_client(account.server_client_id))
    db.delete(account)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
