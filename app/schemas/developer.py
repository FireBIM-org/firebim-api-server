"""Request and response models of the developer endpoints (app/api/developer.py) and the app review
(app/api/admin_apps.py)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

AppStatus = Literal["unapproved", "pending", "approved", "rejected", "suspended"]
ServiceAccountStatus = Literal["active", "suspended"]
ScopeTier = Literal["open", "approval", "first-party"]

MAX_URIS = 10
MAX_SCOPES = 32


class UserOwner(BaseModel):
    """Owned by the calling user."""

    type: Literal["user"]


class OrganizationOwner(BaseModel):
    """Owned by an organization of the authorization server; the caller must administer it."""

    type: Literal["organization"]
    organization_id: str = Field(min_length=1, max_length=64)


Owner = Annotated[UserOwner | OrganizationOwner, Field(discriminator="type")]


class Scope(BaseModel):
    name: str
    description: str
    # open: any registered client; approval: approved apps only; first-party: the official web client only.
    tier: ScopeTier


class AppCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=1000)
    # public: browser or native app without a secret (PKCE); confidential: web app with a backend that keeps a secret.
    client_type: Literal["public", "confidential"]
    # Exact URIs, no wildcards. HTTPS, except loopback URIs such as http://127.0.0.1:8765/callback or
    # http://localhost:5000/callback (native apps, and server-side apps under development).
    redirect_uris: list[str] = Field(default_factory=list, max_length=MAX_URIS)
    # Origins allowed to call the API from a browser (public apps); each must be the origin of a redirect URI.
    web_origins: list[str] = Field(default_factory=list, max_length=MAX_URIS)
    post_logout_redirect_uris: list[str] = Field(default_factory=list, max_length=MAX_URIS)
    # Device Authorization Grant (RFC 8628) for apps without a browser.
    device_flow: bool = False
    # Open and approval-tier scopes; approval-tier ones are only granted after review.
    scopes: list[str] = Field(default_factory=list, max_length=MAX_SCOPES)
    homepage_url: str | None = Field(default=None, max_length=500)
    privacy_policy_url: str | None = Field(default=None, max_length=500)
    logo_url: str | None = Field(default=None, max_length=500)
    support_contact: str | None = Field(default=None, max_length=200)
    owner: Owner = Field(default_factory=lambda: UserOwner(type="user"))


class AppUpdate(BaseModel):
    """Fields to change; omitted fields stay as they are."""

    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=1000)
    redirect_uris: list[str] | None = Field(default=None, max_length=MAX_URIS)
    web_origins: list[str] | None = Field(default=None, max_length=MAX_URIS)
    post_logout_redirect_uris: list[str] | None = Field(default=None, max_length=MAX_URIS)
    device_flow: bool | None = None
    # An approval-tier scope that was not approved takes effect only after an approval request and a review.
    scopes: list[str] | None = Field(default=None, max_length=MAX_SCOPES)
    homepage_url: str | None = Field(default=None, max_length=500)
    privacy_policy_url: str | None = Field(default=None, max_length=500)
    logo_url: str | None = Field(default=None, max_length=500)
    support_contact: str | None = Field(default=None, max_length=200)


class App(BaseModel):
    id: str
    client_id: str
    name: str
    description: str | None
    client_type: Literal["public", "confidential"]
    redirect_uris: list[str]
    web_origins: list[str]
    post_logout_redirect_uris: list[str]
    device_flow: bool
    # Scopes the developer asked for.
    scopes: list[str]
    # Approval-tier scopes granted in review.
    approved_scopes: list[str]
    status: AppStatus
    # Approved, and not changed materially since: no "unverified" warning on the consent screen, no user cap, and the
    # approved scopes are in effect.
    verified: bool
    # Changes with every change of a reviewed field, a submitted request and a decision; approve and reject name it.
    review_version: int
    user_count: int
    # Users an unverified app may have; null once approved.
    user_cap: int | None
    owner_type: Literal["user", "organization"]
    owner_id: str
    homepage_url: str | None
    privacy_policy_url: str | None
    logo_url: str | None
    support_contact: str | None
    # From the latest approval request, for the reviewer.
    security_contact: str | None = None
    scope_justifications: dict[str, str] = {}
    review_note: str | None
    created_at: datetime
    updated_at: datetime | None


class AppCreated(App):
    # Shown once, for confidential apps; null for public apps.
    client_secret: str | None


class ApprovalRequest(BaseModel):
    # One sentence per approval-tier scope the app asks for.
    scope_justifications: dict[str, Annotated[str, Field(min_length=1, max_length=500)]] = Field(default_factory=dict)
    homepage_url: str = Field(min_length=1, max_length=500)
    privacy_policy_url: str = Field(min_length=1, max_length=500)
    support_contact: str = Field(min_length=1, max_length=200)
    security_contact: str = Field(min_length=1, max_length=200)
    accepts_terms: Literal[True]


class Jwks(BaseModel):
    """A JSON Web Key Set with the service account's public keys."""

    keys: list[dict[str, Any]] = Field(min_length=1, max_length=5)


class ServiceAccountCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    owner: Owner = Field(default_factory=lambda: UserOwner(type="user"))
    # client_secret: client_secret_basic/post; private_key_jwt: signed client assertions (RFC 7523) with these keys.
    auth_method: Literal["client_secret", "private_key_jwt"]
    jwks: Jwks | None = None
    # Open-tier scopes, granted to every token of the service account.
    scopes: list[str] = Field(default_factory=list, max_length=MAX_SCOPES)


class ServiceAccountKeys(BaseModel):
    jwks: Jwks


class ServiceAccount(BaseModel):
    id: str
    client_id: str
    name: str
    owner_type: Literal["user", "organization"]
    owner_id: str
    auth_method: Literal["client_secret", "private_key_jwt"]
    scopes: list[str]
    status: ServiceAccountStatus
    key_ids: list[str]
    created_at: datetime


class ServiceAccountCreated(ServiceAccount):
    # Shown once, for auth_method client_secret; null otherwise.
    client_secret: str | None


class ClientSecret(BaseModel):
    client_secret: str


class Organization(BaseModel):
    id: str
    name: str
    alias: str | None
    # The caller holds the API's organization admin role: may manage the organization's apps and service accounts.
    is_org_admin: bool


class AppApproval(BaseModel):
    # The app's review_version the reviewer looked at; a stale one gets 409 STALE_REVIEW.
    review_version: int
    # The approval-tier scopes granted (the full set; previously granted ones not listed are withdrawn).
    scopes: list[str] = Field(default_factory=list, max_length=MAX_SCOPES)
    note: str | None = Field(default=None, max_length=2000)


class AppRejection(BaseModel):
    # The app's review_version the reviewer looked at; a stale one gets 409 STALE_REVIEW.
    review_version: int
    note: str = Field(min_length=1, max_length=2000)


class SuspensionNote(BaseModel):
    note: str | None = Field(default=None, max_length=2000)


__all__ = [
    "App",
    "AppApproval",
    "AppCreate",
    "AppCreated",
    "AppRejection",
    "AppStatus",
    "AppUpdate",
    "ApprovalRequest",
    "ClientSecret",
    "Jwks",
    "Organization",
    "OrganizationOwner",
    "Owner",
    "Scope",
    "ServiceAccount",
    "ServiceAccountCreate",
    "ServiceAccountCreated",
    "ServiceAccountKeys",
    "SuspensionNote",
    "UserOwner",
]
