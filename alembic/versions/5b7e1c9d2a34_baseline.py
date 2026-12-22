"""Baseline: the whole schema, as staging and production have it at 5b7e1c9d2a34

Replaces the revisions 9fc4fdbbb203 to 5b7e1c9d2a34. They were written on top of tables made by create_all, which no
longer runs, so they could not build a database from empty. This keeps the id of the old head: databases stamped there
(staging and production) need nothing. Generated from the models; its catalog matched both deployed databases apart
from the drift that 8e2f4c6a1b3d fixes.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "5b7e1c9d2a34"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "dpop_proofs",
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("key"),
    )
    op.create_index(op.f("ix_dpop_proofs_expires_at"), "dpop_proofs", ["expires_at"], unique=False)
    op.create_table(
        "ids_files",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("filename", sa.String(), nullable=False),
        sa.Column("s3_key", sa.String(), nullable=False),
        sa.Column("user_id", sa.String(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "ifc_models",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("filename", sa.String(), nullable=False),
        sa.Column("s3_key", sa.String(), nullable=False),
        sa.Column("user_id", sa.String(), nullable=False),
        sa.Column("processed", sa.Boolean(), nullable=False),
        sa.Column("task_id", sa.String(), nullable=True),
        sa.Column("result_key", sa.String(), nullable=True),
        sa.Column("processing_status", sa.String(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "oauth_apps",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("client_id", sa.String(), nullable=False),
        sa.Column("server_client_id", sa.String(), nullable=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("description", sa.String(), nullable=True),
        sa.Column("client_type", sa.String(), nullable=False),
        sa.Column("redirect_uris", sa.JSON(), nullable=False),
        sa.Column("web_origins", sa.JSON(), nullable=False),
        sa.Column("post_logout_redirect_uris", sa.JSON(), nullable=False),
        sa.Column("device_flow", sa.Boolean(), nullable=False),
        sa.Column("scopes", sa.JSON(), nullable=False),
        sa.Column("approved_scopes", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("status_before_suspension", sa.String(), nullable=True),
        sa.Column("verified", sa.Boolean(), nullable=False),
        sa.Column("review_version", sa.Integer(), server_default="0", nullable=False),
        sa.Column("owner_type", sa.String(), nullable=False),
        sa.Column("owner_id", sa.String(), nullable=False),
        sa.Column("created_by", sa.String(), nullable=True),
        sa.Column("homepage_url", sa.String(), nullable=True),
        sa.Column("privacy_policy_url", sa.String(), nullable=True),
        sa.Column("logo_url", sa.String(), nullable=True),
        sa.Column("support_contact", sa.String(), nullable=True),
        sa.Column("security_contact", sa.String(), nullable=True),
        sa.Column("scope_justifications", sa.JSON(), nullable=False),
        sa.Column("terms_accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_note", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_oauth_apps_client_id"), "oauth_apps", ["client_id"], unique=True)
    op.create_index(op.f("ix_oauth_apps_owner_id"), "oauth_apps", ["owner_id"], unique=False)
    op.create_index(op.f("ix_oauth_apps_status"), "oauth_apps", ["status"], unique=False)
    op.create_table(
        "organization_admins",
        sa.Column("organization_id", sa.String(), nullable=False),
        sa.Column("user_id", sa.String(), nullable=False),
        sa.Column("granted_by", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("organization_id", "user_id"),
    )
    op.create_table(
        "service_accounts",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("client_id", sa.String(), nullable=False),
        sa.Column("server_client_id", sa.String(), nullable=True),
        sa.Column("subject", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("owner_type", sa.String(), nullable=False),
        sa.Column("owner_id", sa.String(), nullable=False),
        sa.Column("user_id", sa.String(), nullable=True),
        sa.Column("created_by", sa.String(), nullable=True),
        sa.Column("auth_method", sa.String(), nullable=False),
        sa.Column("scopes", sa.JSON(), nullable=False),
        sa.Column("key_ids", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_service_accounts_client_id"), "service_accounts", ["client_id"], unique=True)
    op.create_index(op.f("ix_service_accounts_owner_id"), "service_accounts", ["owner_id"], unique=False)
    op.create_index(op.f("ix_service_accounts_subject"), "service_accounts", ["subject"], unique=True)
    op.create_table(
        "storage_usage",
        sa.Column("scope", sa.String(), nullable=False),
        sa.Column("used_bytes", sa.BigInteger(), nullable=False),
        sa.Column("object_count", sa.BigInteger(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_reconciled_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("scope"),
    )
    op.create_table(
        "storage_usage_prefix",
        sa.Column("prefix", sa.String(), nullable=False),
        sa.Column("used_bytes", sa.BigInteger(), nullable=False),
        sa.Column("object_count", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("prefix"),
    )
    op.create_table(
        "storage_usage_user",
        sa.Column("user_id", sa.String(), nullable=False),
        sa.Column("used_bytes", sa.BigInteger(), nullable=False),
        sa.Column("object_count", sa.BigInteger(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("user_id"),
    )
    op.create_table(
        "user_activity",
        sa.Column("user_id", sa.String(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("user_id"),
    )
    op.create_table(
        "users",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("subject", sa.String(), nullable=True),
        sa.Column("authentik_sub", sa.String(), nullable=True),
        sa.Column("username", sa.String(), nullable=False),
        sa.Column("email", sa.String(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("username"),
    )
    op.create_index(op.f("ix_users_authentik_sub"), "users", ["authentik_sub"], unique=True)
    op.create_index(op.f("ix_users_subject"), "users", ["subject"], unique=True)
    op.create_table(
        "check_results",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("ifc_model_id", sa.String(), nullable=False),
        sa.Column("ids_id", sa.String(), nullable=False),
        sa.Column("task_id", sa.String(), nullable=True),
        sa.Column("result_key", sa.String(), nullable=True),
        sa.Column("result_json", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["ids_id"],
            ["ids_files.id"],
        ),
        sa.ForeignKeyConstraint(["ifc_model_id"], ["ifc_models.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "ifc_entities",
        sa.Column("global_id", sa.String(), nullable=False),
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("model_id", sa.String(), nullable=False),
        sa.Column("parent_id", sa.String(), nullable=True),
        sa.Column("type", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=True),
        sa.Column("attributes", sa.JSON(), server_default="{}", nullable=False),
        sa.ForeignKeyConstraint(["model_id"], ["ifc_models.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["parent_id"], ["ifc_entities.global_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("global_id"),
        sa.UniqueConstraint("id", "model_id", name="uq_ifcentity_id_model_id"),
    )
    op.create_index(op.f("ix_ifc_entities_id"), "ifc_entities", ["id"], unique=False)
    op.create_index(op.f("ix_ifc_entities_model_id"), "ifc_entities", ["model_id"], unique=False)
    op.create_index(op.f("ix_ifc_entities_parent_id"), "ifc_entities", ["parent_id"], unique=False)
    op.create_index(op.f("ix_ifc_entities_type"), "ifc_entities", ["type"], unique=False)
    op.create_table(
        "oauth_app_users",
        sa.Column("app_id", sa.String(), nullable=False),
        sa.Column("user_id", sa.String(), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["app_id"], ["oauth_apps.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("app_id", "user_id"),
    )
    op.create_table(
        "ifc_properties",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("entity_id", sa.String(), nullable=False),
        sa.Column("property_set_name", sa.String(), nullable=False),
        sa.Column("property_name", sa.String(), nullable=False),
        sa.Column("value", sa.String(), nullable=False),
        sa.Column("value_type", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(["entity_id"], ["ifc_entities.global_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_ifc_properties_entity_id"), "ifc_properties", ["entity_id"], unique=False)
    op.create_index(op.f("ix_ifc_properties_property_name"), "ifc_properties", ["property_name"], unique=False)
    op.create_index(op.f("ix_ifc_properties_property_set_name"), "ifc_properties", ["property_set_name"], unique=False)
    op.create_table(
        "ifc_quantities",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("entity_id", sa.String(), nullable=False),
        sa.Column("quantity_set_name", sa.String(), nullable=False),
        sa.Column("quantity_name", sa.String(), nullable=False),
        sa.Column("value", sa.String(), nullable=False),
        sa.Column("value_type", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(["entity_id"], ["ifc_entities.global_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_ifc_quantities_entity_id"), "ifc_quantities", ["entity_id"], unique=False)
    op.create_index(op.f("ix_ifc_quantities_quantity_name"), "ifc_quantities", ["quantity_name"], unique=False)
    op.create_index(op.f("ix_ifc_quantities_quantity_set_name"), "ifc_quantities", ["quantity_set_name"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_ifc_quantities_quantity_set_name"), table_name="ifc_quantities")
    op.drop_index(op.f("ix_ifc_quantities_quantity_name"), table_name="ifc_quantities")
    op.drop_index(op.f("ix_ifc_quantities_entity_id"), table_name="ifc_quantities")
    op.drop_table("ifc_quantities")
    op.drop_index(op.f("ix_ifc_properties_property_set_name"), table_name="ifc_properties")
    op.drop_index(op.f("ix_ifc_properties_property_name"), table_name="ifc_properties")
    op.drop_index(op.f("ix_ifc_properties_entity_id"), table_name="ifc_properties")
    op.drop_table("ifc_properties")
    op.drop_table("oauth_app_users")
    op.drop_index(op.f("ix_ifc_entities_type"), table_name="ifc_entities")
    op.drop_index(op.f("ix_ifc_entities_parent_id"), table_name="ifc_entities")
    op.drop_index(op.f("ix_ifc_entities_model_id"), table_name="ifc_entities")
    op.drop_index(op.f("ix_ifc_entities_id"), table_name="ifc_entities")
    op.drop_table("ifc_entities")
    op.drop_table("check_results")
    op.drop_index(op.f("ix_users_subject"), table_name="users")
    op.drop_index(op.f("ix_users_authentik_sub"), table_name="users")
    op.drop_table("users")
    op.drop_table("user_activity")
    op.drop_table("storage_usage_user")
    op.drop_table("storage_usage_prefix")
    op.drop_table("storage_usage")
    op.drop_index(op.f("ix_service_accounts_subject"), table_name="service_accounts")
    op.drop_index(op.f("ix_service_accounts_owner_id"), table_name="service_accounts")
    op.drop_index(op.f("ix_service_accounts_client_id"), table_name="service_accounts")
    op.drop_table("service_accounts")
    op.drop_table("organization_admins")
    op.drop_index(op.f("ix_oauth_apps_status"), table_name="oauth_apps")
    op.drop_index(op.f("ix_oauth_apps_owner_id"), table_name="oauth_apps")
    op.drop_index(op.f("ix_oauth_apps_client_id"), table_name="oauth_apps")
    op.drop_table("oauth_apps")
    op.drop_table("ifc_models")
    op.drop_table("ids_files")
    op.drop_index(op.f("ix_dpop_proofs_expires_at"), table_name="dpop_proofs")
    op.drop_table("dpop_proofs")
