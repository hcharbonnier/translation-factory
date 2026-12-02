"""Politique de traduction des noms propres, par oeuvre.

Colonnes additives, nullables :

- ``works.translation_policy`` : JSON ``{characters, organizations, places}``
  (valeurs ``auto|translate|keep|meaningful``). ``NULL`` = ``auto`` sur les
  trois categories : les oeuvres existantes ne changent pas de comportement.
- ``works.translation_policy_origin`` : id de l'oeuvre de reference quand la
  politique a ete heritee d'une serie (``NULL`` pour une politique locale).

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-03

"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0031"
down_revision = "0030"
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
