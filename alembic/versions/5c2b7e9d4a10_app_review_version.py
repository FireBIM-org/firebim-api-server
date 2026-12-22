"""The review version of third-party apps, so a stale review decision is refused

Revision ID: 5c2b7e9d4a10
Revises: 3f8a2d6c1e47
Create Date: 2026-12-18 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "5c2b7e9d4a10"
down_revision: str | None = "3f8a2d6c1e47"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns("oauth_apps")}


def upgrade() -> None:
    if "review_version" not in _columns():
        op.add_column("oauth_apps", sa.Column("review_version", sa.Integer(), nullable=False, server_default="0"))


def downgrade() -> None:
    if "review_version" in _columns():
        op.drop_column("oauth_apps", "review_version")
