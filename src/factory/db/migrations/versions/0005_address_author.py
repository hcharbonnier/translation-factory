"""M5'': `address_matrix.auteur` - provenance of the address rule.

The address matrix is now filled by the pre-pass (`prepass`) then
editable through the webui (`human`); provenance is mandatory (invariant 9,
append-only). Default `prepass` for existing rows.

Revision ID: 0005
Revises: 0004
Create Date: 2026-10-18

"""
import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "address_matrix",
        sa.Column("auteur", sa.String(length=16), nullable=False, server_default="prepass"),
    )


def downgrade() -> None:
    op.drop_column("address_matrix", "auteur")
