"""M7: `llm_calls.bible_version` (invariant 2/9).

Each LLM call must be logged with the effective bible version
(role, model, prompt version, **bible version**, cost, latency). The
column is nullable: calls outside the bible (upstream pre-pass, calibration,
probes) do not carry it.

Revision ID: 0007
Revises: 0006
Create Date: 2026-10-18

"""
import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("llm_calls", sa.Column("bible_version", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("llm_calls", "bible_version")
