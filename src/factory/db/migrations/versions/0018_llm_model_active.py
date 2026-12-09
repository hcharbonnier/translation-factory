"""`llm_models.active` - model added to the instance vs catalog candidate.

A catalog scan (`POST .../models/refresh`) records the provider's models
as **candidates** (`active = FALSE`): they feed the "Models" screen
without being offered to the roles. Only an explicit admin choice
(manual entry or "Add" button) sets a model to `active = TRUE`.

Only the historical manual entries (`source = 'manual'`) were
explicit choices: the rows imported in bulk by a refresh (`source =
'provider'`) remain candidates until their addition.

Parity with `orm.py` (`LlmModel.active`) which carries the column in SQLite dev
(`create_all`); this migration creates it on the existing PostgreSQL databases.

Revision ID: 0018
Revises: 0017
Create Date: 2026-10-26

"""
import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "llm_models",
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.execute("UPDATE llm_models SET active = TRUE WHERE source = 'manual'")


def downgrade() -> None:
    op.drop_column("llm_models", "active")
