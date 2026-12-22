"""Bring the deployed databases in line with the models

- check_results.ifc_model_id gets ON DELETE CASCADE, which the model declares. The table was made by create_all
  before the model had it, and create_all never alters a table, so deleting an IFC model that has check results
  failed with a foreign key violation on staging and production.
- users.hashed_password, left over on staging from before sign-in moved to the authorization server, is dropped.
  The models have no such column and it held no values.

Both steps are no-ops on a database made by the baseline.

Revision ID: 8e2f4c6a1b3d
Revises: 5b7e1c9d2a34
Create Date: 2026-12-22 20:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "8e2f4c6a1b3d"
down_revision: str | None = "5b7e1c9d2a34"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CHECK_RESULTS_FK = "check_results_ifc_model_id_fkey"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    fk = next((fk for fk in inspector.get_foreign_keys("check_results") if fk["name"] == CHECK_RESULTS_FK), None)
    if fk is None or fk["options"].get("ondelete") != "CASCADE":
        if fk is not None:
            op.drop_constraint(CHECK_RESULTS_FK, "check_results", type_="foreignkey")
        op.create_foreign_key(
            CHECK_RESULTS_FK, "check_results", "ifc_models", ["ifc_model_id"], ["id"], ondelete="CASCADE"
        )
    if "hashed_password" in {column["name"] for column in inspector.get_columns("users")}:
        op.drop_column("users", "hashed_password")


def downgrade() -> None:
    # The baseline already has the cascade and no hashed_password, so there is nothing to undo.
    pass
