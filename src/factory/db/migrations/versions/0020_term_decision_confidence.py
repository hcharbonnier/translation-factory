"""`term_decisions.confidence` - declared confidence of editorial naming (N5).

Nullable column, no backfill (entity naming N5, decisions D-N1...D-N9 of `docs/plan.md` section 4.2):
the confidence declared by the `namer` role (`NomenclatureDecision.confidence`,
risk-based routing of the N3 review) now lives **in a column** rather than
serialized in the justification - the webui sorts and filters on it, and the
provenance readers stay simple. `None`: mechanical decision
(`auteur="nomenclature"`), council correction or human edit - never
routed on confidence.

Resume: the rows written before this migration carry the confidence as
a structured marker in the justification ("Confidence: 0.75.") ;
`prepass/naming.py::_confidence_from_justification` re-reads it as long as the
column is `NULL` - no re-decision, no loss of provenance.

Parity with `orm.py` (`TermDecision.confidence`) which carries the column in SQLite
dev (`create_all`); this migration creates it on the existing PostgreSQL
databases.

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
