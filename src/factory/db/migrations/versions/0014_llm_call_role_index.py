"""Role index on `llm_calls`: filter by role without a sequential scan.

`_translation_stats` filters `role` (second-chance spec roots, per
work run) and `GET /api/llm-calls/detail` also filters by role; the
column had no index while the table grows with each LLM call.

Revision ID: 0014
Revises: 0013
Create Date: 2026-10-23

"""
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_llm_calls_role", "llm_calls", ["role"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_llm_calls_role", table_name="llm_calls")
