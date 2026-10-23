"""Index de rôle sur `llm_calls` : filtre par rôle sans balayage séquentiel.

`_translation_stats` filtre `role` (racines de spec de la seconde chance, par
run d'œuvre) et `GET /api/llm-calls/detail` filtre également par rôle ; la
colonne était sans index alors que la table croît à chaque appel LLM.

Revision ID: 0014
Revises: 0013
Create Date: 2026-10-23

"""
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_llm_calls_role", "llm_calls", ["role"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_llm_calls_role", table_name="llm_calls")
