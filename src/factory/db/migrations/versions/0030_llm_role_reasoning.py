"""LLM roles: thinking / effort / budget carried by the role (operator decision).

The reasoning mode (`thinking`, `reasoning_effort`, `reasoning_budget`)
is no longer a setting of the **model** but of the **role** that assigns it: two roles
sharing the same model can now think differently.

- `llm_roles.thinking`, `llm_roles.reasoning_effort`,
  `llm_roles.reasoning_budget`: nullable columns; `NULL` = no explicit
  setting (the provider keeps its default).
- Backfill **once**: each existing role row copies the values
  of its currently assigned model, to preserve exactly the previous
  behavior. The legacy columns of `llm_models` remain in place (deprecated,
  never read by the resolution): the migration is additive and reversible.

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-02

"""
import sqlalchemy as sa
from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None

#: Single model -> role copy (correlated subquery, standard SQL, valid for
#: SQLite as for PostgreSQL). The model is identified by its stable backend and
#: its name; an orphan assignment stays `NULL`, never invented.
_BACKFILL_ROLE_FROM_MODEL = sa.text(
    "UPDATE llm_roles SET "
    " thinking = ("
    "  SELECT m.thinking FROM llm_models m"
    "  WHERE m.backend_id = llm_roles.backend_id"
    "  AND m.model_name = llm_roles.model"
    " ),"
    " reasoning_effort = ("
    "  SELECT m.reasoning_effort FROM llm_models m"
    "  WHERE m.backend_id = llm_roles.backend_id"
    "  AND m.model_name = llm_roles.model"
    " ),"
    " reasoning_budget = ("
    "  SELECT m.reasoning_budget FROM llm_models m"
    "  WHERE m.backend_id = llm_roles.backend_id"
    "  AND m.model_name = llm_roles.model"
    " )"
)


def upgrade() -> None:
    with op.batch_alter_table("llm_roles") as batch:
        batch.add_column(sa.Column("thinking", sa.Boolean(), nullable=True))
        batch.add_column(sa.Column("reasoning_effort", sa.String(length=16), nullable=True))
        batch.add_column(sa.Column("reasoning_budget", sa.Integer(), nullable=True))
    op.execute(_BACKFILL_ROLE_FROM_MODEL)


def downgrade() -> None:
    with op.batch_alter_table("llm_roles") as batch:
        batch.drop_column("reasoning_budget")
        batch.drop_column("reasoning_effort")
        batch.drop_column("thinking")
