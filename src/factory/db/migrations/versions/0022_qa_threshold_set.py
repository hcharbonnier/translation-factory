"""`qa_results.threshold_set` — estampille du jeu de seuils (J2, plan §2.1).

Colonne nullable, sans backfill : `NULL` = ligne écrite avant cette migration.
Le `ThresholdSet` (`qa/thresholds.py`) est l'instantané publié des seuils qui
décident du routage et du score (poids MQM, seuil d'échec, confiance, seuil de
`minor`, unités de référence du score, seuils `generic_*`, seconde chance,
passes du juge, désaccord inter-passes) ; son identifiant horodaté
`ts-AAAA-MM-JJ-<empreinte>` est **la clé de comparaison**
des résultats QA : jamais de delta entre deux jeux de seuils, comme jamais
entre deux `score_version` (colonne voisine, migration 0021).

Parité avec `orm.py` (`QaResult.threshold_set`) qui porte la colonne en dev
SQLite (`create_all` + `SQLITE_COLUMN_PATCHES`) ; cette migration la crée sur
les bases PostgreSQL existantes.

Revision ID: 0022
Revises: 0021
Create Date: 2026-10-29

"""
import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "qa_results",
        sa.Column("threshold_set", sa.String(length=64), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("qa_results", "threshold_set")
