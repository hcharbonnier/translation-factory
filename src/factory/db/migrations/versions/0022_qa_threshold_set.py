"""`qa_results.threshold_set` - stamp of the threshold set (J2, plan section 2.1).

Nullable column, no backfill: `NULL` = row written before this migration.
The `ThresholdSet` (`qa/thresholds.py`) is the published snapshot of the thresholds that
decide routing and score (MQM weights, failure threshold, confidence, `minor`
threshold, score reference units, `generic_*` thresholds, second chance,
judge passes, inter-pass disagreement); its timestamped identifier
`ts-YYYY-MM-DD-<fingerprint>` is **the comparison key**
of the QA results: never a delta between two threshold sets, as never
between two `score_version` (neighboring column, migration 0021).

Parity with `orm.py` (`QaResult.threshold_set`) which carries the column in SQLite
dev (`create_all` + `SQLITE_COLUMN_PATCHES`); this migration creates it on
the existing PostgreSQL databases.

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
