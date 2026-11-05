"""Assemblage et rendu (J6) : niveau d'appel, rôle narratif.

- `address_matrix.niveau` (P9) : niveau de registre de la matrice d'appel
  **dirigée** (familier | neutre | respectueux | honorifique), au-delà du T-V.
- `entities.role` (D-8) : rôle narratif réduit (protagonist | antagonist |
  secondary | mention) — heuristique de priorité du noyau de bible.

Nullable, sans backfill : les lignes antérieures ont un niveau non observé et
un rôle non tracé, jamais inventés.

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
