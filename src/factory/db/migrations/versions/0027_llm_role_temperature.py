"""Rôles LLM : température par rôle (F-9, T11).

- `llm_roles.temperature` : température d'échantillonnage du rôle, nullable.
  `NULL` = défaut du rôle (`roles.DEFAULT_ROLE_TEMPERATURES` : traducteur et
  seconde chance à 0,2, autres rôles au comportement historique 0,0). Aucun
  backfill : une ligne antérieure n'a pas de réglage explicite, jamais une
  valeur inventée ; le défaut est résolu au chargement.

Revision ID: 0027
Revises: 0026
Create Date: 2026-11-06

"""
import sqlalchemy as sa
from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("llm_roles") as batch:
        batch.add_column(sa.Column("temperature", sa.Float(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("llm_roles") as batch:
        batch.drop_column("temperature")
