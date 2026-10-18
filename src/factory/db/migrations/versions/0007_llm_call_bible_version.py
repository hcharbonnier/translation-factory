"""M7 : `llm_calls.bible_version` (invariant 2/9).

Chaque appel LLM doit être journalisé avec la version de bible effective
(rôle, modèle, version de prompt, **version de bible**, coût, latence). La
colonne est nullable : les appels hors bible (pré-passe amont, calibrage,
sondes) n'en portent pas.

Revision ID: 0007
Revises: 0006
Create Date: 2026-10-18

"""
import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("llm_calls", sa.Column("bible_version", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("llm_calls", "bible_version")
