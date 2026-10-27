"""`term_decisions.confidence` — confiance déclarée du nommage éditorial (N5).

Colonne nullable, sans backfill (nommage des entités N5, décisions D-N1…D-N9 de `docs/plan.md` §4.2) :
la confiance déclarée par le rôle `namer` (`NomenclatureDecision.confidence`,
routage par risque de la revue N3) vit désormais **en colonne** plutôt que
sérialisée dans la justification — la webui trie et filtre dessus, et les
lecteurs de provenance restent simples. `None` : décision mécanique
(`auteur="nomenclature"`), correction du conseil ou édition humaine — jamais
routée sur la confiance.

Reprise : les lignes écrites avant cette migration portent la confiance sous
forme de marqueur structuré dans la justification (« Confiance : 0.75. ») ;
`prepass/naming.py::_confidence_from_justification` la relit tant que la
colonne est `NULL` — pas de re-tranchement, pas de perte de provenance.

Parité avec `orm.py` (`TermDecision.confidence`) qui porte la colonne en dev
SQLite (`create_all`) ; cette migration la crée sur les bases PostgreSQL
existante.

Revision ID: 0020
Revises: 0019
Create Date: 2026-10-27

"""
import sqlalchemy as sa
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "term_decisions",
        sa.Column("confidence", sa.Float(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("term_decisions", "confidence")
