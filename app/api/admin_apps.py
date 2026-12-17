"""Admin review of third-party apps, suspension of apps and service accounts, and organization admin roles.

Same guard as the rest of /admin (app/auth/admin.py): admin group, admin scope and, when configured, step-up.
Approval grants a set of approval-tier scopes and marks the client verified (``firebim.verified=true``), which lifts
the user cap and removes the "unverified" warning from the consent screen. Only a complete, submitted request is
approved, and every decision names the app's review_version the reviewer looked at. Suspension disables the client in
the authorization server and the API refuses the access tokens it already issued (app/auth/principal.py).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Response, status
from sqlmodel import Session, select

from app.api.developer import app_response, service_account_response
from app.auth import app_registry as registry
from app.auth.admin import require_admin
from app.auth.authz_server_admin import ATTR_VERIFIED, AuthServerAdmin, get_auth_server_admin
from app.auth.jwt import get_current_principal
from app.auth.principal import Principal
from app.core.errors import ApiError
from app.models.database import get_db
from app.models.models import OAuthApp, OrganizationAdmin, ServiceAccount, User
from app.schemas.developer import App, AppApproval, AppRejection, AppStatus, SuspensionNote
from app.schemas.developer import ServiceAccount as ServiceAccountSchema

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])


def _app(db: Session, app_id: str) -> OAuthApp:
    app = db.get(OAuthApp, app_id)
    if app is None:
        raise ApiError(404, "App not found", "NOT_FOUND")
    return app


def _current(app: OAuthApp, review_version: int) -> None:
    if app.status != registry.PENDING:
        raise ApiError(409, "Only a submitted request can be decided", "NOT_PENDING")
    if review_version != app.review_version:
        raise ApiError(
            409,
            f"The app changed since this review began (version {review_version}, now {app.review_version}); "
            "look at it again",
            "STALE_REVIEW",
        )


def _save(db: Session, app: OAuthApp) -> App:
    app.updated_at = registry.now()
    db.add(app)
    db.commit()
    db.refresh(app)
    return app_response(app, registry.app_user_count(db, app.id))


@router.get("/apps", response_model=list[App])
async def list_apps(db: Session = Depends(get_db), app_status: AppStatus | None = Query(None, alias="status")):
    """Every registered app, oldest first; ``status=pending`` is the review queue."""
    statement = select(OAuthApp).order_by(OAuthApp.created_at)
    if app_status is not None:
        statement = statement.where(OAuthApp.status == app_status)
    apps = db.exec(statement).all()
    counts = registry.app_user_counts(db, [app.id for app in apps])
    return [app_response(app, counts.get(app.id, 0)) for app in apps]


@router.post("/apps/{app_id}/approve", response_model=App)
async def approve_app(
    app_id: str,
    payload: AppApproval,
    db: Session = Depends(get_db),
    admin: AuthServerAdmin = Depends(get_auth_server_admin),
) -> App:
    """Approve the app's submitted request with these approval-tier scopes: each must be one the app asks for and
    justified in the request, and the request must be complete (terms, homepage, privacy policy, contacts)."""
    app = _app(db, app_id)
    if app.status == registry.SUSPENDED:
        raise ApiError(409, "Lift the suspension before approving", "APP_SUSPENDED")
    _current(app, payload.review_version)
    gaps = registry.submission_gaps(app)
    if gaps:
        raise ApiError(409, f"The approval request is incomplete: {', '.join(gaps)}", "INCOMPLETE_REQUEST")
    local = registry.development_redirects(app)
    if local:
        raise ApiError(
            409,
            f"An approved confidential app uses HTTPS only; remove the loopback HTTP URIs first: {', '.join(local)}",
            "LOOPBACK_REDIRECT",
        )
    tiers = await registry.tiered_scopes(admin)
    granted = list(dict.fromkeys(payload.scopes))
    for name in granted:
        scope = tiers.get(name)
        if scope is None or scope.tier != registry.APPROVAL:
            raise ApiError(422, f"{name} is not an approval-tier scope", "NOT_AN_APPROVAL_SCOPE")
        if name not in (app.scopes or []):
            raise ApiError(422, f"The app does not ask for {name}", "SCOPE_NOT_REQUESTED")
        if not (app.scope_justifications or {}).get(name):
            raise ApiError(422, f"The request has no justification for {name}", "JUSTIFICATION_MISSING")
    app.approved_scopes = granted
    app.status = registry.APPROVED
    app.verified = True
    app.review_note = payload.note
    app.review_version += 1
    await registry.call(admin.update_client_attributes(app.server_client_id, {ATTR_VERIFIED: "true"}))
    await registry.sync_app_scopes(admin, app, tiers)
    return _save(db, app)


@router.post("/apps/{app_id}/reject", response_model=App)
async def reject_app(
    app_id: str,
    payload: AppRejection,
    db: Session = Depends(get_db),
    admin: AuthServerAdmin = Depends(get_auth_server_admin),
) -> App:
    """Reject the pending review. An app approved before keeps its earlier approval, and the approval-tier scopes it
    asked for in this review are dropped from its request."""
    app = _app(db, app_id)
    _current(app, payload.review_version)
    app.review_note = payload.note
    app.review_version += 1
    if app.verified:
        tiers = await registry.tiered_scopes(admin)
        approved = set(app.approved_scopes or [])
        app.scopes = [
            name
            for name in app.scopes or []
            if name in approved or (name in tiers and tiers[name].tier != registry.APPROVAL)
        ]
        app.status = registry.APPROVED
    else:
        app.status = registry.REJECTED
    return _save(db, app)


@router.post("/apps/{app_id}/suspend", response_model=App)
async def suspend_app(
    app_id: str,
    payload: SuspensionNote | None = None,
    db: Session = Depends(get_db),
    admin: AuthServerAdmin = Depends(get_auth_server_admin),
) -> App:
    """Disable the app's client; the API refuses its tokens at once."""
    app = _app(db, app_id)
    if app.status != registry.SUSPENDED:
        app.status_before_suspension = app.status
        app.status = registry.SUSPENDED
    if payload is not None and payload.note:
        app.review_note = payload.note
    await registry.call(admin.set_client_enabled(app.server_client_id, False))
    return _save(db, app)


@router.post("/apps/{app_id}/unsuspend", response_model=App)
async def unsuspend_app(
    app_id: str, db: Session = Depends(get_db), admin: AuthServerAdmin = Depends(get_auth_server_admin)
) -> App:
    app = _app(db, app_id)
    if app.status != registry.SUSPENDED:
        raise ApiError(409, "The app is not suspended", "NOT_SUSPENDED")
    await registry.call(admin.set_client_enabled(app.server_client_id, True))
    app.status = app.status_before_suspension or (registry.APPROVED if app.verified else registry.UNAPPROVED)
    app.status_before_suspension = None
    return _save(db, app)


def _service_account(db: Session, sa_id: str) -> ServiceAccount:
    account = db.get(ServiceAccount, sa_id)
    if account is None:
        raise ApiError(404, "Service account not found", "NOT_FOUND")
    return account


async def _set_service_account_status(
    db: Session, admin: AuthServerAdmin, account: ServiceAccount, new_status: str
) -> ServiceAccountSchema:
    await registry.call(admin.set_client_enabled(account.server_client_id, new_status == registry.ACTIVE))
    account.status = new_status
    account.updated_at = registry.now()
    db.add(account)
    db.commit()
    db.refresh(account)
    return service_account_response(account)


@router.post("/service-accounts/{sa_id}/suspend", response_model=ServiceAccountSchema)
async def suspend_service_account(
    sa_id: str,
    _payload: SuspensionNote | None = None,
    db: Session = Depends(get_db),
    admin: AuthServerAdmin = Depends(get_auth_server_admin),
) -> ServiceAccountSchema:
    """Disable the service account's client; the API refuses its tokens at once."""
    return await _set_service_account_status(db, admin, _service_account(db, sa_id), registry.SUSPENDED)


@router.post("/service-accounts/{sa_id}/unsuspend", response_model=ServiceAccountSchema)
async def unsuspend_service_account(
    sa_id: str, db: Session = Depends(get_db), admin: AuthServerAdmin = Depends(get_auth_server_admin)
) -> ServiceAccountSchema:
    return await _set_service_account_status(db, admin, _service_account(db, sa_id), registry.ACTIVE)


@router.put("/organizations/{org_id}/admins/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def grant_organization_admin(
    org_id: str,
    user_id: str,
    principal: Principal = Depends(get_current_principal),
    db: Session = Depends(get_db),
    admin: AuthServerAdmin = Depends(get_auth_server_admin),
) -> Response:
    """Give a member of the organization (local user id) the API's organization admin role."""
    user = db.get(User, user_id)
    if user is None:
        raise ApiError(404, "User not found", "NOT_FOUND")
    if await registry.call(admin.get_organization(org_id)) is None:
        raise ApiError(404, "Organization not found", "NOT_FOUND")
    if not user.subject or not await registry.call(admin.is_organization_member(org_id, user.subject)):
        raise ApiError(409, "The user is not a member of this organization", "NOT_ORG_MEMBER")
    if db.get(OrganizationAdmin, (org_id, user_id)) is None:
        db.add(OrganizationAdmin(organization_id=org_id, user_id=user_id, granted_by=principal.user.id))
        db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/organizations/{org_id}/admins/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_organization_admin(org_id: str, user_id: str, db: Session = Depends(get_db)) -> Response:
    grant = db.get(OrganizationAdmin, (org_id, user_id))
    if grant is not None:
        db.delete(grant)
        db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
