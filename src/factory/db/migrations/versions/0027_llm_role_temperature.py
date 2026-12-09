"""LLM roles: temperature per role (F-9, T11).

- `llm_roles.temperature`: sampling temperature of the role, nullable.
  `NULL` = role default (`roles.DEFAULT_ROLE_TEMPERATURES`: translator and
  second chance at 0.2, other roles at the historical behavior 0.0). No
  backfill: an earlier row has no explicit setting, never an
  invented value; the default is resolved on load.

Revision ID: 0027
Revises: 0026
Create Date: 2026-11-06

"""
import sqlalchemy as sa
from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("llm_roles") as batch:
        batch.add_column(sa.Column("temperature", sa.Float(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("llm_roles") as batch:
        batch.drop_column("temperature")
