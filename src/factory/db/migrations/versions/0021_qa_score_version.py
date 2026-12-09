"""`qa_results.score_version` - version of the scoring protocol (batch B-2).

Nullable column, no backfill (`docs/plan.md` section 2.1, 4.3 and 8): the MQM score
normalized by the source volume (`qa/routing.SCORE_VERSION`, `"mqm1-window"`) is
**not comparable** to the historical scores (mixture confidence x severity).
`NULL` = score written before this migration; the readers
("original vs proposal" comparisons, webui, probes) compare only
scores of **the same** `score_version`. The per-segment scores (batch B-3)
will carry their own version - never a comparison between granularities.

Parity with `orm.py` (`QaResult.score_version`) which carries the column in SQLite
dev (`create_all` + `SQLITE_COLUMN_PATCHES`); this migration creates it on
the existing PostgreSQL databases.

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
