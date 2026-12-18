"""Who is calling: the principal resolved from a verified access token.

Three kinds (docs/auth-design.md, "Scopes, principals and first-party-only functions"):

- ``user``: a person signed in through any client. Their local ``users`` row is found by the token's ``sub``
  (``users.subject``) and created on first use.
- ``personal_service_account``: a service account owned by a user. It acts as that user (their data, their
  permissions) and stops working when the owner is deactivated.
- ``organization_service_account``: a service account owned by an organization. It has only roles assigned to it
  explicitly, owns data through its own local user row, and survives people leaving.

Service accounts are recognised through the API's own registry (``service_accounts.subject`` is the authorization
server's service-account user id, the ``sub`` of its tokens). A client-credentials token (it carries ``client_id``)
whose subject is not registered is refused, as is any token whose client (``azp``) is a suspended app or service
account, or a third-party client the registry does not know. Routes look at the principal and its scopes, never at
raw token claims.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.core.config import settings
from app.core.errors import ApiError
from app.models.models import OAuthApp, OAuthAppUser, ServiceAccount, User

logger = logging.getLogger(__name__)


class PrincipalKind(StrEnum):
    USER = "user"
    PERSONAL_SERVICE_ACCOUNT = "personal_service_account"
    ORGANIZATION_SERVICE_ACCOUNT = "organization_service_account"


@dataclass(frozen=True)
class Principal:
    kind: PrincipalKind
    # The local user whose data this principal acts on (the owner, for a personal service account).
    user: User
    # The token's ``sub``.
    subject: str
    # The client the token was issued to (``azp``).
    client_id: str | None
    scopes: frozenset[str] = field(default_factory=frozenset)
    # Group names (users only); service accounts get roles only through explicit assignment.
    groups: frozenset[str] = field(default_factory=frozenset)
    acr: str | None = None
    organization_id: str | None = None
    service_account_id: str | None = None
    app_id: str | None = None
    # How the token was presented ("Bearer" or "DPoP"), for the WWW-Authenticate challenge of a refusal.
    token_scheme: str = "Bearer"

    @property
    def is_user(self) -> bool:
        return self.kind is PrincipalKind.USER

    @property
    def is_service_account(self) -> bool:
        return not self.is_user

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes


def _scopes(claims: dict[str, Any]) -> frozenset[str]:
    value = claims.get("scope")
    return frozenset(value.split()) if isinstance(value, str) else frozenset()


def _groups(claims: dict[str, Any]) -> frozenset[str]:
    value = claims.get("groups")
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list | tuple):
        return frozenset()
    # Full group paths ("/firebim-admins") and plain names both count by their name.
    return frozenset(str(group).lstrip("/") for group in value if group)


def _forbidden(detail: str, code: str) -> ApiError:
    return ApiError(403, detail, code)


SUSPENDED = "suspended"


def _service_account_principal(db: Session, account: ServiceAccount, claims: dict[str, Any]) -> Principal:
    client_id = claims.get("azp") or claims.get("client_id")
    if client_id and client_id != account.client_id:
        raise _forbidden("This token's client is not the registered client of its service account", "CLIENT_MISMATCH")
    if account.status == SUSPENDED:
        raise _forbidden("This service account is suspended", "CLIENT_SUSPENDED")
    scopes = _scopes(claims)
    if account.owner_type == "user":
        owner = db.get(User, account.owner_id)
        if owner is None or not owner.is_active:
            raise _forbidden("The owner of this service account is not active", "OWNER_INACTIVE")
        return Principal(
            kind=PrincipalKind.PERSONAL_SERVICE_ACCOUNT,
            user=owner,
            subject=account.subject,
            client_id=account.client_id,
            scopes=scopes,
            acr=None,
            service_account_id=account.id,
        )
    user = db.get(User, account.user_id) if account.user_id else None
    if user is None:
        user = provision_service_account_user(db, account)
    return Principal(
        kind=PrincipalKind.ORGANIZATION_SERVICE_ACCOUNT,
        user=user,
        subject=account.subject,
        client_id=account.client_id,
        scopes=scopes,
        organization_id=account.owner_id,
        service_account_id=account.id,
    )


def provision_service_account_user(db: Session, account: ServiceAccount, *, commit: bool = True) -> User:
    """The local user row through which an organization service account owns its data (created if missing). With
    ``commit`` False both rows are only flushed, for a caller that commits them together."""
    user = db.exec(select(User).where(User.subject == account.subject)).first()
    if user is None:
        user = User(subject=account.subject, username=f"service-account-{account.client_id}", email="", is_active=True)
        db.add(user)
        db.flush()
    account.user_id = user.id
    db.add(account)
    if not commit:
        db.flush()
        return user
    db.commit()
    db.refresh(user)
    return user


def _find_or_provision_user(db: Session, claims: dict[str, Any]) -> User:
    subject = claims["sub"]
    user = db.exec(select(User).where(User.subject == subject)).first()
    email = claims.get("email")
    username = claims.get("preferred_username")
    if user is None:
        user = User(subject=subject, username=username or subject, email=email or "", is_active=True)
        db.add(user)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            # Another request provisioned the same subject just now, or the username belongs to an existing user
            # that was never given this subject (an Authentik user the migration did not map).
            user = db.exec(select(User).where(User.subject == subject)).first()
            if user is None:
                logger.warning("A new subject's username %r is taken by an unlinked local user", username)
                raise ApiError(
                    409,
                    "A FireBIM account with this username exists but is not linked to this sign-in",
                    "ACCOUNT_NOT_LINKED",
                ) from None
            return user
        db.refresh(user)
        return user
    # Keep the local profile in sync with the authorization server's claims. The copy is cosmetic, so authentication
    # never fails over it: a username that another local user holds is left as it was.
    updated = False
    if email and user.email != email:
        user.email = email
        updated = True
    if username and user.username != username:
        if db.exec(select(User.id).where(User.username == username, User.id != user.id)).first() is None:
            user.username = username
            updated = True
        else:
            _report_username_conflict(user.id, username)
    if updated:
        try:
            db.commit()
        except IntegrityError:
            # Taken by another user between the check and the commit.
            db.rollback()
            _report_username_conflict(user.id, username)
        db.refresh(user)
    return user


_reported_username_conflicts: set[str] = set()


def _report_username_conflict(user_id: str, username: str | None) -> None:
    """Warn once per process and user that the token's username belongs to another local user."""
    if user_id in _reported_username_conflicts:
        return
    _reported_username_conflicts.add(user_id)
    logger.warning("User %s keeps its local username: %r belongs to another local user", user_id, username)


def _registered_app(db: Session, client_id: str | None) -> OAuthApp | None:
    """The registered third-party app for ``client_id``; 403 for unknown or suspended third-party clients."""
    if client_id and client_id in settings.official_client_ids:
        return None
    # The sign-in of /docs is FireBIM's own, like the official clients, but it is not first-party (it gets no DPoP).
    if client_id and client_id == settings.API_DOCS_CLIENT_ID:
        return None
    app = db.exec(select(OAuthApp).where(OAuthApp.client_id == client_id)).first() if client_id else None
    if app is None:
        raise _forbidden("This token's client is not a registered FireBIM app", "UNREGISTERED_CLIENT")
    if app.status == SUSPENDED:
        raise _forbidden("This app is suspended", "CLIENT_SUSPENDED")
    return app


def record_app_user(db: Session, app: OAuthApp, user_id: str) -> bool:
    """Count ``user_id`` as a user of ``app`` (True when newly recorded); 403 APP_USER_CAP_REACHED when an unverified
    app is full."""
    if db.get(OAuthAppUser, (app.id, user_id)) is not None:
        return False
    # Approval (verified) lifts the cap; an approved app back in review for new scopes keeps it lifted.
    if not app.verified:
        # Admission is serialized per app: the app's row stays locked until the commit below, so two new users
        # cannot both take the last place.
        db.exec(select(OAuthApp.id).where(OAuthApp.id == app.id).with_for_update()).one()
        if _app_user_recorded(db, app.id, user_id):
            db.rollback()
            return False
        cap = settings.UNAPPROVED_APP_USER_CAP
        count = db.exec(select(func.count()).select_from(OAuthAppUser).where(OAuthAppUser.app_id == app.id)).one()
        if count >= cap:
            db.rollback()
            raise _forbidden(
                f"This app has not been approved yet and already has its maximum of {cap} users",
                "APP_USER_CAP_REACHED",
            )
    db.add(OAuthAppUser(app_id=app.id, user_id=user_id, first_seen_at=datetime.now(UTC)))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if not _app_user_recorded(db, app.id, user_id):
            raise
        return False  # the same user was recorded concurrently by another request
    return True


def _app_user_recorded(db: Session, app_id: str, user_id: str) -> bool:
    query = select(OAuthAppUser.user_id).where(OAuthAppUser.app_id == app_id, OAuthAppUser.user_id == user_id)
    return db.exec(query).first() is not None


def resolve_principal(db: Session, claims: dict[str, Any], *, token_scheme: str = "Bearer") -> Principal:
    """The principal for verified access-token ``claims`` presented with ``token_scheme``; ApiError 403 when the token
    must be refused."""
    subject = claims["sub"]
    account = db.exec(select(ServiceAccount).where(ServiceAccount.subject == subject)).first()
    if account is not None:
        return replace(_service_account_principal(db, account, claims), token_scheme=token_scheme)
    if "client_id" in claims:
        # A client-credentials token: only service accounts registered through the API are accepted.
        raise _forbidden("This service account is not registered with FireBIM", "UNREGISTERED_SERVICE_ACCOUNT")
    client_id = claims.get("azp")
    app = _registered_app(db, client_id)
    user = _find_or_provision_user(db, claims)
    if app is not None:
        record_app_user(db, app, user.id)
        # A commit or rollback there expires the user; load it before get_current_user closes the session.
        db.refresh(user)
    acr = claims.get("acr")
    return Principal(
        kind=PrincipalKind.USER,
        user=user,
        subject=subject,
        client_id=client_id,
        scopes=_scopes(claims),
        groups=_groups(claims),
        acr=str(acr) if acr is not None else None,
        app_id=app.id if app is not None else None,
        token_scheme=token_scheme,
    )


__all__ = ["Principal", "PrincipalKind", "provision_service_account_user", "record_app_user", "resolve_principal"]
