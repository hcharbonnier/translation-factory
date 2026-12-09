"""Multi-backend provenance - `llm_calls.backend_id` and `runs.config_version`.

The run manifest pins the configuration version used (D-M12,
application counter D-M4) and each LLM call says which backend served it
(invariant 9, D-M1). The old manifests (with `fallback`) stay readable.

Revision ID: 0016
Revises: 0015
Create Date: 2026-10-25

"""
from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def _add_column_if_missing(table: str, column: sa.Column[Any]) -> None:
    """Idempotent `ADD COLUMN` - resume after interruption (prepare_schema
    replays `alembic upgrade head` at the startup of each service)."""
    bind = op.get_bind()
    existing = {col["name"] for col in sa.inspect(bind).get_columns(table)}
    if column.name not in existing:
        op.add_column(table, column)


def upgrade() -> None:
    _add_column_if_missing("llm_calls", sa.Column("backend_id", sa.String(length=64), nullable=True))
    # `llm_calls` is the **append-only** log of each call (invariant 9):
    # a classic CREATE INDEX locks the INSERTs during the whole
    # build. Concurrent on PostgreSQL (no-op of the flag elsewhere).
    with op.get_context().autocommit_block():
        # An interrupted build leaves an INVALID index (or a valid index not
        # stamped in `alembic_version`) that would make the recreation fail -
        # we start from a clean state, the upgrade stays replayable.
        op.drop_index(
            "ix_llm_calls_backend_id",
            table_name="llm_calls",
            if_exists=True,
            postgresql_concurrently=True,
        )
        op.create_index(
            "ix_llm_calls_backend_id",
            "llm_calls",
            ["backend_id"],
            unique=False,
            postgresql_concurrently=True,
        )
    _add_column_if_missing("runs", sa.Column("config_version", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("runs", "config_version")
    with op.get_context().autocommit_block():
        op.drop_index(
            "ix_llm_calls_backend_id", table_name="llm_calls", if_exists=True, postgresql_concurrently=True
        )
    op.drop_column("llm_calls", "backend_id")
