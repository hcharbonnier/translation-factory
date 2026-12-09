"""Proper-name translation policy, per work.

Additive, nullable columns:

- ``works.translation_policy``: JSON ``{characters, organizations, places}``
  (values ``auto|translate|keep|meaningful``). ``NULL`` = ``auto`` on the
  three categories: the existing works do not change behavior.
- ``works.translation_policy_origin``: id of the reference work when the
  policy was inherited from a series (``NULL`` for a local policy).

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-03

"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("works") as batch:
        batch.add_column(
            sa.Column(
                "translation_policy",
                JSONB().with_variant(sa.JSON(), "sqlite"),
                nullable=True,
            )
        )
        batch.add_column(
            sa.Column("translation_policy_origin", sa.String(length=64), nullable=True)
        )


def downgrade() -> None:
    with op.batch_alter_table("works") as batch:
        batch.drop_column("translation_policy_origin")
        batch.drop_column("translation_policy")
