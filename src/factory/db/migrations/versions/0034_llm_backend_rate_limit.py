"""Debit LLM par backend : surcharge optionnelle du reglage global.

Colonne **nullable** sur `llm_backends.rate_limit_per_second` :
- `NULL` : herite du reglage global `llm_rate_limit_per_second` ;
- `0` : illimite pour ce backend ;
- `> 0` : intervalle minimal strict entre deux emissions (appels par seconde).

Aucun backfill : les backends existants heritent du global. Migration additive
et reversible ; SQLite (mode dev) comme PostgreSQL.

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
