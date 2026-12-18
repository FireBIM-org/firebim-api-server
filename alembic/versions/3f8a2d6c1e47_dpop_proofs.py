"""DPoP proofs accepted by any API replica, for shared replay detection

Revision ID: 3f8a2d6c1e47
Revises: 7c1e4f2a9b10
Create Date: 2026-12-16 23:30:00.000000

The API also creates missing tables with create_all at startup, so the table may exist already.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '3f8a2d6c1e47'
down_revision: Union[str, None] = '7c1e4f2a9b10'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table('dpop_proofs'):
        op.create_table(
            'dpop_proofs',
            sa.Column('key', sa.String(), nullable=False),
            sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint('key'),
        )
        op.create_index('ix_dpop_proofs_expires_at', 'dpop_proofs', ['expires_at'])


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table('dpop_proofs'):
        op.drop_table('dpop_proofs')
