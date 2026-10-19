"""W6 : `jobs.progress` — indicateur de progression des étapes (temps réel).

Événements `job.progress` déjà éphémères (SSE) ; la colonne rend la progression
consultable au rechargement de la page (`{phase, current, total, message}`).

Revision ID: 0011
Revises: 0010
Create Date: 2026-10-18

"""
import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("progress", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("jobs", "progress")
