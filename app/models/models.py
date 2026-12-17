import uuid
from datetime import UTC, datetime
from typing import Optional

from sqlalchemy import JSON, BigInteger, ForeignKey, Integer, UniqueConstraint
from sqlmodel import Column, DateTime, Field, Relationship, SQLModel


class User(SQLModel, table=True):
    __tablename__ = "users"

    id: str = Field(default_factory=lambda: str(uuid.uuid4()), primary_key=True)
    # The authorization server's subject (token ``sub``) for this user; tokens are matched to users by it.
    subject: str | None = Field(default=None, unique=True, nullable=True, index=True)
    # The subject Authentik issued before the move to Keycloak; kept for rollback until Authentik is removed.
    authentik_sub: str | None = Field(default=None, unique=True, nullable=True, index=True)
    username: str = Field(unique=True, nullable=False)
    email: str = Field(nullable=False)
    is_active: bool = Field(default=True)
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False)
    )
    updated_at: datetime = Field(sa_column=Column(DateTime(timezone=True), onupdate=lambda: datetime.now(UTC)))


class IfcModel(SQLModel, table=True):
    __tablename__ = "ifc_models"

    id: str = Field(default_factory=lambda: str(uuid.uuid4()), primary_key=True)
    filename: str = Field(nullable=False)
    s3_key: str = Field(nullable=False)
    user_id: str = Field(nullable=False)
    processed: bool = Field(default=False)
    task_id: str | None = Field(nullable=True)
    result_key: str | None = Field(nullable=True)
    processing_status: str = Field(default="pending", nullable=False)
    # bytes of the uploaded file; null for files uploaded before sizes were stored and not yet backfilled
    # (scripts/backfill_file_sizes.py)
    size_bytes: int | None = Field(default=None, sa_column=Column(BigInteger, nullable=True))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False)
    )
    updated_at: datetime = Field(sa_column=Column(DateTime(timezone=True), onupdate=lambda: datetime.now(UTC)))


class IdsFile(SQLModel, table=True):
    __tablename__ = "ids_files"

    id: str = Field(default_factory=lambda: str(uuid.uuid4()), primary_key=True)
    filename: str = Field(nullable=False)
    s3_key: str = Field(nullable=False)
    user_id: str = Field(nullable=False)
    # bytes of the uploaded file; null for files uploaded before sizes were stored and not yet backfilled
    # (scripts/backfill_file_sizes.py)
    size_bytes: int | None = Field(default=None, sa_column=Column(BigInteger, nullable=True))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False)
    )
    updated_at: datetime = Field(sa_column=Column(DateTime(timezone=True), onupdate=lambda: datetime.now(UTC)))


class CheckResult(SQLModel, table=True):
    __tablename__ = "check_results"

    id: str = Field(default_factory=lambda: str(uuid.uuid4()), primary_key=True)
    ifc_model_id: str = Field(sa_column=Column(ForeignKey("ifc_models.id", ondelete="CASCADE"), nullable=False))
    ids_id: str = Field(foreign_key="ids_files.id", nullable=False)
    task_id: str | None = Field(nullable=True)
    result_key: str | None = Field(nullable=True)
    result_json: str | None = Field(nullable=True, description="Store the result as JSON string")
    status: str = Field(default="pending", nullable=False, description="'pending', 'processing', 'completed', 'failed'")
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False)
    )
    updated_at: datetime = Field(sa_column=Column(DateTime(timezone=True), onupdate=lambda: datetime.now(UTC)))


class IfcEntity(SQLModel, table=True):
    __tablename__ = "ifc_entities"
    __table_args__ = (UniqueConstraint("id", "model_id", name="uq_ifcentity_id_model_id"),)

    global_id: str = Field(primary_key=True)
    id: str = Field(index=True)
    model_id: str = Field(sa_column=Column(ForeignKey("ifc_models.id", ondelete="CASCADE"), nullable=False, index=True))
    parent_id: str | None = Field(
        default=None,
        sa_column=Column(ForeignKey("ifc_entities.global_id", ondelete="CASCADE"), index=True, nullable=True),
    )
    type: str = Field(nullable=False, index=True)
    name: str | None = Field(default=None, nullable=True)
    attributes: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False, server_default="{}"))

    parent: Optional["IfcEntity"] = Relationship(
        back_populates="children", sa_relationship_kwargs={"remote_side": "IfcEntity.global_id"}
    )
    children: list["IfcEntity"] = Relationship(back_populates="parent")
    properties: list["IfcProperty"] = Relationship(back_populates="entity")
    quantities: list["IfcQuantity"] = Relationship(back_populates="entity")


class IfcProperty(SQLModel, table=True):
    __tablename__ = "ifc_properties"

    id: str = Field(default_factory=lambda: str(uuid.uuid4()), primary_key=True)
    entity_id: str = Field(
        sa_column=Column(ForeignKey("ifc_entities.global_id", ondelete="CASCADE"), nullable=False, index=True)
    )
    property_set_name: str = Field(nullable=False, index=True)
    property_name: str = Field(nullable=False, index=True)
    value: str = Field(nullable=False)
    value_type: str = Field(nullable=False)

    entity: "IfcEntity" = Relationship(back_populates="properties")


class IfcQuantity(SQLModel, table=True):
    __tablename__ = "ifc_quantities"

    id: str = Field(default_factory=lambda: str(uuid.uuid4()), primary_key=True)
    entity_id: str = Field(
        sa_column=Column(ForeignKey("ifc_entities.global_id", ondelete="CASCADE"), nullable=False, index=True)
    )
    quantity_set_name: str = Field(nullable=False, index=True)
    quantity_name: str = Field(nullable=False, index=True)
    value: str = Field(nullable=False)
    value_type: str = Field(nullable=False)

    entity: "IfcEntity" = Relationship(back_populates="quantities")


# Storage accounting (app/storage/quota.py). New tables only: they are created by create_all at startup.


class StorageUsage(SQLModel, table=True):
    """Bucket-wide byte and object counters; a single row with ``scope='global'``."""

    __tablename__ = "storage_usage"

    scope: str = Field(default="global", primary_key=True)
    used_bytes: int = Field(default=0, sa_column=Column(BigInteger, nullable=False, default=0))
    object_count: int = Field(default=0, sa_column=Column(BigInteger, nullable=False, default=0))
    updated_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    last_reconciled_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))


class StorageUsageUser(SQLModel, table=True):
    """Bytes and objects attributed to one user (IFC/IDS uploads, worker results, user-scoped JSON, sync jobs)."""

    __tablename__ = "storage_usage_user"

    user_id: str = Field(primary_key=True)
    used_bytes: int = Field(default=0, sa_column=Column(BigInteger, nullable=False, default=0))
    object_count: int = Field(default=0, sa_column=Column(BigInteger, nullable=False, default=0))
    updated_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))


class StorageUsagePrefix(SQLModel, table=True):
    """Bytes and objects per top-level key prefix (``models``, ``graphs``, ..., ``other``)."""

    __tablename__ = "storage_usage_prefix"

    prefix: str = Field(primary_key=True)
    used_bytes: int = Field(default=0, sa_column=Column(BigInteger, nullable=False, default=0))
    object_count: int = Field(default=0, sa_column=Column(BigInteger, nullable=False, default=0))


class UserActivity(SQLModel, table=True):
    """When a user was last seen by the API (updated at most every few minutes per user)."""

    __tablename__ = "user_activity"

    user_id: str = Field(primary_key=True)
    last_seen_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False)
    )


# App registry (app/api/developer.py): third-party apps and service accounts registered through the API, whose
# clients the API creates in the authorization server. Owners are a local user id or an authorization-server
# organization id (owner_type "user" / "organization").


class OAuthApp(SQLModel, table=True):
    """A third-party OAuth client (app) registered through the developer endpoints."""

    __tablename__ = "oauth_apps"

    id: str = Field(default_factory=lambda: str(uuid.uuid4()), primary_key=True)
    client_id: str = Field(unique=True, index=True, nullable=False)
    # The authorization server's internal id of the client (Keycloak: the client UUID).
    server_client_id: str | None = Field(default=None, nullable=True)
    name: str = Field(nullable=False)
    description: str | None = Field(default=None, nullable=True)
    client_type: str = Field(nullable=False)  # "public" | "confidential"
    redirect_uris: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False, default=list))
    web_origins: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False, default=list))
    post_logout_redirect_uris: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False, default=list))
    device_flow: bool = Field(default=False)
    # Scopes the developer asked for; approved_scopes are the approval-tier scopes granted in review.
    scopes: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False, default=list))
    approved_scopes: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False, default=list))
    # "unapproved" | "pending" | "approved" | "rejected" | "suspended"
    status: str = Field(default="unapproved", nullable=False, index=True)
    # The status to return to when a suspension is lifted.
    status_before_suspension: str | None = Field(default=None, nullable=True)
    verified: bool = Field(default=False)
    # Changes with every change of a reviewed field, a submitted request and a decision: a decision names the version
    # the reviewer looked at.
    review_version: int = Field(default=0, sa_column=Column(Integer, nullable=False, server_default="0"))
    owner_type: str = Field(nullable=False)
    owner_id: str = Field(nullable=False, index=True)
    created_by: str | None = Field(default=None, nullable=True)
    homepage_url: str | None = Field(default=None, nullable=True)
    privacy_policy_url: str | None = Field(default=None, nullable=True)
    logo_url: str | None = Field(default=None, nullable=True)
    support_contact: str | None = Field(default=None, nullable=True)
    security_contact: str | None = Field(default=None, nullable=True)
    scope_justifications: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False, default=dict))
    terms_accepted_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    review_note: str | None = Field(default=None, nullable=True)
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False),
    )
    updated_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), onupdate=lambda: datetime.now(UTC), nullable=True)
    )


class OAuthAppUser(SQLModel, table=True):
    """A user who has called the API through an app; counts towards the user cap of unapproved apps."""

    __tablename__ = "oauth_app_users"

    app_id: str = Field(sa_column=Column(ForeignKey("oauth_apps.id", ondelete="CASCADE"), primary_key=True))
    user_id: str = Field(primary_key=True)
    first_seen_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False),
    )


class ServiceAccount(SQLModel, table=True):
    """A confidential client used with the client credentials grant, owned by a user or an organization."""

    __tablename__ = "service_accounts"

    id: str = Field(default_factory=lambda: str(uuid.uuid4()), primary_key=True)
    client_id: str = Field(unique=True, index=True, nullable=False)
    server_client_id: str | None = Field(default=None, nullable=True)
    # The subject (``sub``) of the client's tokens: the authorization server's service-account user id.
    subject: str = Field(unique=True, index=True, nullable=False)
    name: str = Field(nullable=False)
    owner_type: str = Field(nullable=False)
    owner_id: str = Field(nullable=False, index=True)
    # Organization service accounts own their data through their own local user row; personal ones act as the owner.
    user_id: str | None = Field(default=None, nullable=True)
    created_by: str | None = Field(default=None, nullable=True)
    auth_method: str = Field(nullable=False)  # "client_secret" | "private_key_jwt"
    scopes: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False, default=list))
    key_ids: list = Field(default_factory=list, sa_column=Column(JSON, nullable=False, default=list))
    status: str = Field(default="active", nullable=False)  # "active" | "suspended"
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False),
    )
    updated_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), onupdate=lambda: datetime.now(UTC), nullable=True)
    )


class OrganizationAdmin(SQLModel, table=True):
    """The API-side ``org-admin`` role: may manage an organization's apps and service accounts.

    Membership of the organization itself lives in the authorization server."""

    __tablename__ = "organization_admins"

    organization_id: str = Field(primary_key=True)
    user_id: str = Field(primary_key=True)
    granted_by: str | None = Field(default=None, nullable=True)
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False),
    )


class DPoPProof(SQLModel, table=True):
    """A DPoP proof the API has accepted, kept until its acceptance window ends (app/auth/dpop_replay.py)."""

    __tablename__ = "dpop_proofs"

    # sha256 of the proof key's thumbprint and the proof's jti.
    key: str = Field(primary_key=True)
    expires_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False, index=True))
