"""LLM rate per backend: optional override of the global setting.

**Nullable** column on `llm_backends.rate_limit_per_second`:
- `NULL`: inherits the global setting `llm_rate_limit_per_second`;
- `0`: unlimited for this backend;
- `> 0`: strict minimum interval between two emissions (calls per second).

No backfill: the existing backends inherit from the global. Additive
and reversible migration; SQLite (dev mode) as PostgreSQL.

Revision ID: 0034
Revises: 0033
Create Date: 2026-12-05

"""
import sqlalchemy as sa
from alembic import op

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("llm_backends") as batch:
        batch.add_column(sa.Column("rate_limit_per_second", sa.Float(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("llm_backends") as batch:
        batch.drop_column("rate_limit_per_second")
