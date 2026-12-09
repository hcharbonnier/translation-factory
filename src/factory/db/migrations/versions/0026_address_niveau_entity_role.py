"""Assembly and rendering (J6): address level, narrative role.

- `address_matrix.niveau` (P9): register level of the **directed** address
  matrix (familier | neutre | respectueux | honorifique), beyond T-V.
- `entities.role` (D-8): reduced narrative role (protagonist | antagonist |
  secondary | mention) - bible core priority heuristic.

Nullable, no backfill: the earlier rows have an unobserved level and
an untracked role, never invented.

Revision ID: 0026
Revises: 0025
Create Date: 2026-11-05

"""
import sqlalchemy as sa
from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("address_matrix") as batch:
        batch.add_column(sa.Column("niveau", sa.String(length=16), nullable=True))
    with op.batch_alter_table("entities") as batch:
        batch.add_column(sa.Column("role", sa.String(length=16), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("entities") as batch:
        batch.drop_column("role")
    with op.batch_alter_table("address_matrix") as batch:
        batch.drop_column("niveau")
