"""LLM log: opt-in debug payloads (setting `llm_debug_payloads`).

**Nullable** columns, no backfill: nothing is written as long as the operator
does not enable the setting in "Settings". We store the request body
actually sent (JSON), the response text (or the error text), their
sizes in UTF-8 bytes and the reasoning levers used.

Additive and reversible migration; SQLite (dev mode) as PostgreSQL.

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-02

"""
import sqlalchemy as sa
from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("llm_calls") as batch:
        batch.add_column(sa.Column("request_payload", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("response_payload", sa.Text(), nullable=True))
        batch.add_column(sa.Column("request_bytes", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("response_bytes", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("thinking", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("llm_calls") as batch:
        batch.drop_column("thinking")
        batch.drop_column("response_bytes")
        batch.drop_column("request_bytes")
        batch.drop_column("response_payload")
        batch.drop_column("request_payload")
