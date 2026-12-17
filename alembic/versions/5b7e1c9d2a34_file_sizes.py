"""Store the size of uploaded IFC models and IDS files

Revision ID: 5b7e1c9d2a34
Revises: 3f8a2d6c1e47
Create Date: 2026-12-17 20:00:00.000000

The API also creates missing tables with create_all at startup, so a new database may have the columns already.
Existing rows keep a null size until scripts/backfill_file_sizes.py reads it from object storage.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '5b7e1c9d2a34'
down_revision: Union[str, None] = '3f8a2d6c1e47'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLES = ('ifc_models', 'ids_files')


def _has_column(table: str, column: str) -> bool:
    return any(c['name'] == column for c in sa.inspect(op.get_bind()).get_columns(table))


def upgrade() -> None:
    for table in TABLES:
        if not _has_column(table, 'size_bytes'):
            op.add_column(table, sa.Column('size_bytes', sa.BigInteger(), nullable=True))


def downgrade() -> None:
    for table in TABLES:
        if _has_column(table, 'size_bytes'):
            op.drop_column(table, 'size_bytes')
