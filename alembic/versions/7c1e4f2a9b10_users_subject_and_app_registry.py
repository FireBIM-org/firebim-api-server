"""Neutral users.subject, optional authentik_sub, and the app registry tables

Revision ID: 7c1e4f2a9b10
Revises: d9553d63ba7d
Create Date: 2026-12-16 16:00:00.000000

Moving from Authentik to Keycloak: tokens are matched to users by the new ``users.subject`` (the authorization
server's ``sub``); ``authentik_sub`` becomes nullable and stays until Authentik is removed. The Authentik migration
script (scripts/migrate_authentik_users.py) fills ``subject`` for existing users, matched by username.

The new tables hold the apps and service accounts registered through the developer endpoints, the users of each app
(for the user cap of unapproved apps) and the API-side organization admin role.

The API also creates missing tables with create_all at startup (but never alters existing ones), so every step is
guarded and the upgrade is a no-op where a step has already happened.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '7c1e4f2a9b10'
down_revision: Union[str, None] = 'd9553d63ba7d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _inspector():
    return sa.inspect(op.get_bind())


def _has_table(name: str) -> bool:
    return _inspector().has_table(name)


def _columns(table: str) -> dict:
    return {column['name']: column for column in _inspector().get_columns(table)}


def _indexes(table: str) -> set:
    return {index['name'] for index in _inspector().get_indexes(table)}


def _timestamps():
    return [
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=True),
    ]


def upgrade() -> None:
    columns = _columns('users')
    if 'subject' not in columns:
        op.add_column('users', sa.Column('subject', sa.String(), nullable=True))
    if 'ix_users_subject' not in _indexes('users'):
        op.create_index('ix_users_subject', 'users', ['subject'], unique=True)
    if not columns['authentik_sub']['nullable']:
        with op.batch_alter_table('users') as batch:
            batch.alter_column('authentik_sub', existing_type=sa.String(), nullable=True)

    if not _has_table('oauth_apps'):
        op.create_table(
            'oauth_apps',
            sa.Column('id', sa.String(), nullable=False),
            sa.Column('client_id', sa.String(), nullable=False),
            sa.Column('server_client_id', sa.String(), nullable=True),
            sa.Column('name', sa.String(), nullable=False),
            sa.Column('description', sa.String(), nullable=True),
            sa.Column('client_type', sa.String(), nullable=False),
            sa.Column('redirect_uris', sa.JSON(), nullable=False),
            sa.Column('web_origins', sa.JSON(), nullable=False),
            sa.Column('post_logout_redirect_uris', sa.JSON(), nullable=False),
            sa.Column('device_flow', sa.Boolean(), nullable=False),
            sa.Column('scopes', sa.JSON(), nullable=False),
            sa.Column('approved_scopes', sa.JSON(), nullable=False),
            sa.Column('status', sa.String(), nullable=False),
            sa.Column('status_before_suspension', sa.String(), nullable=True),
            sa.Column('verified', sa.Boolean(), nullable=False),
            sa.Column('owner_type', sa.String(), nullable=False),
            sa.Column('owner_id', sa.String(), nullable=False),
            sa.Column('created_by', sa.String(), nullable=True),
            sa.Column('homepage_url', sa.String(), nullable=True),
            sa.Column('privacy_policy_url', sa.String(), nullable=True),
            sa.Column('logo_url', sa.String(), nullable=True),
            sa.Column('support_contact', sa.String(), nullable=True),
            sa.Column('security_contact', sa.String(), nullable=True),
            sa.Column('scope_justifications', sa.JSON(), nullable=False),
            sa.Column('terms_accepted_at', sa.DateTime(timezone=True), nullable=True),
            sa.Column('review_note', sa.String(), nullable=True),
            *_timestamps(),
            sa.PrimaryKeyConstraint('id'),
        )
        op.create_index('ix_oauth_apps_client_id', 'oauth_apps', ['client_id'], unique=True)
        op.create_index('ix_oauth_apps_status', 'oauth_apps', ['status'])
        op.create_index('ix_oauth_apps_owner_id', 'oauth_apps', ['owner_id'])
    if not _has_table('oauth_app_users'):
        op.create_table(
            'oauth_app_users',
            sa.Column('app_id', sa.String(), nullable=False),
            sa.Column('user_id', sa.String(), nullable=False),
            sa.Column('first_seen_at', sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(['app_id'], ['oauth_apps.id'], ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('app_id', 'user_id'),
        )
    if not _has_table('service_accounts'):
        op.create_table(
            'service_accounts',
            sa.Column('id', sa.String(), nullable=False),
            sa.Column('client_id', sa.String(), nullable=False),
            sa.Column('server_client_id', sa.String(), nullable=True),
            sa.Column('subject', sa.String(), nullable=False),
            sa.Column('name', sa.String(), nullable=False),
            sa.Column('owner_type', sa.String(), nullable=False),
            sa.Column('owner_id', sa.String(), nullable=False),
            sa.Column('user_id', sa.String(), nullable=True),
            sa.Column('created_by', sa.String(), nullable=True),
            sa.Column('auth_method', sa.String(), nullable=False),
            sa.Column('scopes', sa.JSON(), nullable=False),
            sa.Column('key_ids', sa.JSON(), nullable=False),
            sa.Column('status', sa.String(), nullable=False),
            *_timestamps(),
            sa.PrimaryKeyConstraint('id'),
        )
        op.create_index('ix_service_accounts_client_id', 'service_accounts', ['client_id'], unique=True)
        op.create_index('ix_service_accounts_subject', 'service_accounts', ['subject'], unique=True)
        op.create_index('ix_service_accounts_owner_id', 'service_accounts', ['owner_id'])
    if not _has_table('organization_admins'):
        op.create_table(
            'organization_admins',
            sa.Column('organization_id', sa.String(), nullable=False),
            sa.Column('user_id', sa.String(), nullable=False),
            sa.Column('granted_by', sa.String(), nullable=True),
            sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint('organization_id', 'user_id'),
        )


def downgrade() -> None:
    for name in ('organization_admins', 'service_accounts', 'oauth_app_users', 'oauth_apps'):
        if _has_table(name):
            op.drop_table(name)
    # authentik_sub stays nullable: users created after the move have none, so it cannot be made required again.
    if 'ix_users_subject' in _indexes('users'):
        op.drop_index('ix_users_subject', table_name='users')
    if 'subject' in _columns('users'):
        with op.batch_alter_table('users') as batch:
            batch.drop_column('subject')
