"""W2: `jobs.result` - execution summary of a step (traceability, invariant 9).

The plan (section 3) did not provide a result column on `jobs`; it avoids
losing the summary of a step (e.g. "bible v2 frozen: 8 entities") once the
ephemeral SSE events have dissipated.

Revision ID: 0009
Revises: 0008
Create Date: 2026-10-18

"""
import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("result", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("jobs", "result")
