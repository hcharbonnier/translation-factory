"""`qa_results.score_version` — version du protocole de score (lot B-2).

Colonne nullable, sans backfill (plan qualité `docs/plan-qualite-pipeline.md`
§6.1) : le score MQM normalisé par le volume source (`qa/routing.SCORE_VERSION`,
`"mqm1-window"`) n'est **pas comparable** aux scores historiques (mélange
confiance × gravité). `NULL` = score écrit avant cette migration ; les lecteurs
(comparaisons « original vs proposition », webui, sondes) comparent uniquement
des scores de **même** `score_version`. Les scores par segment (lot B-3)
porteront leur propre version — jamais de comparaison entre granularités.

Parité avec `orm.py` (`QaResult.score_version`) qui porte la colonne en dev
SQLite (`create_all` + `SQLITE_COLUMN_PATCHES`) ; cette migration la crée sur
les bases PostgreSQL existantes.

Revision ID: 0021
Revises: 0020
Create Date: 2026-10-27

"""
import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "qa_results",
        sa.Column("score_version", sa.String(length=32), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("qa_results", "score_version")
