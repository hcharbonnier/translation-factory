"""Provenance des appels LLM : unite de travail et passe de juge.

Colonnes **nullables**, sans backfill : les appels existants restent lisibles
avec une provenance inconnue. Elles permettent d'attribuer latence et qualite
d'un appel a son job, son chapitre, sa fenetre et, pour le juge, a sa passe et
son lot. Aucune ne porte de texte brut ni de secret.

Migration additive et reversible ; SQLite (mode dev) comme PostgreSQL.

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-03

"""
import sqlalchemy as sa
from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("llm_calls") as batch:
        batch.add_column(sa.Column("job_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("chapter_id", sa.String(length=40), nullable=True))
        batch.add_column(sa.Column("window_id", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("pass_index", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("judge_passes", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("batch_index", sa.Integer(), nullable=True))
        batch.add_column(
            sa.Column("hard_window_reason", sa.String(length=64), nullable=True)
        )


def downgrade() -> None:
    with op.batch_alter_table("llm_calls") as batch:
        batch.drop_column("hard_window_reason")
        batch.drop_column("batch_index")
        batch.drop_column("judge_passes")
        batch.drop_column("pass_index")
        batch.drop_column("window_id")
        batch.drop_column("chapter_id")
        batch.drop_column("job_id")
