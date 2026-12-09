"""`works.job_lock_seq` + `runs.coverage` - job lock and pre-pass coverage.

Two bug-fix columns (report `docs/rapport-bug-fixes.md`):

- `works.job_lock_seq` (BF-05): counter incremented **inside the transaction** of
  each job creation. The resulting row lock atomizes the critical
  section "conflict check + job insertion" between processes, on
  PostgreSQL as on SQLite. No business logic reads this value.
- `runs.coverage` (BF-03): chapter coverage of the pre-pass manifest
  (sorted list of indexes). A manifest without coverage (`NULL`, predating this
  migration) is never taken for a complete pre-pass: the "already done"
  requires a coverage sufficient for the requested run.

Parity with `orm.py` (`Work.job_lock_seq`, `Run.coverage`) which carries the
columns in SQLite dev (`create_all`); this migration creates them on the existing
PostgreSQL databases.

Revision ID: 0019
Revises: 0018
Create Date: 2026-10-26

"""
import sqlalchemy as sa
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "works",
        sa.Column("job_lock_seq", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "runs",
        sa.Column("coverage", sa.JSON(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("runs", "coverage")
    op.drop_column("works", "job_lock_seq")
