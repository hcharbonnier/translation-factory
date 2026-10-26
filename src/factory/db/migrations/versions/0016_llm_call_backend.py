"""Provenance multi-backend — `llm_calls.backend_id` et `runs.config_version`.

Le manifeste de run épingle la version de configuration utilisée (D-M12,
compteur applicatif D-M4) et chaque appel LLM dit quel backend l'a servi
(invariant 9, D-M1). Les anciens manifestes (avec `fallback`) restent lisibles.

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
    """`ADD COLUMN` idempotent — reprise après interruption (prepare_schema
    rejoue `alembic upgrade head` au démarrage de chaque service)."""
    bind = op.get_bind()
    existing = {col["name"] for col in sa.inspect(bind).get_columns(table)}
    if column.name not in existing:
        op.add_column(table, column)


def upgrade() -> None:
    _add_column_if_missing("llm_calls", sa.Column("backend_id", sa.String(length=64), nullable=True))
    # `llm_calls` est le journal **append-only** de chaque appel (invariant 9) :
    # un CREATE INDEX classique verrouille les INSERTs pendant toute la
    # construction. Concurrent sur PostgreSQL (no-op du flag ailleurs).
    with op.get_context().autocommit_block():
        # Un build interrompu laisse un index INVALIDE (ou un index valide non
        # tamponné dans `alembic_version`) qui ferait échouer la recréation —
        # on repart d'un état propre, l'upgrade reste rejouable.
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
