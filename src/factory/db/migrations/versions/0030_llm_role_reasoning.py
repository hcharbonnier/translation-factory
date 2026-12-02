"""Roles LLM : thinking / effort / budget portes par le role (decision operateur).

Le mode de raisonnement (`thinking`, `reasoning_effort`, `reasoning_budget`)
n'est plus un reglage du **modele** mais du **role** qui l'affecte : deux roles
partageant le meme modele peuvent desormais penser differemment.

- `llm_roles.thinking`, `llm_roles.reasoning_effort`,
  `llm_roles.reasoning_budget` : colonnes nullables ; `NULL` = aucun reglage
  explicite (le provider garde son defaut).
- Backfill **une seule fois** : chaque ligne de role existante copie les valeurs
  de son modele actuellement affecte, pour preserver exactement le comportement
  anterieur. Les colonnes legacy de `llm_models` restent en place (depreciees,
  jamais lues par la resolution) : la migration est additive et reversible.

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

#: Copie unique modele -> role (sous-requete correlee, SQL standard, valable
#: SQLite comme PostgreSQL). Le modele est identifie par son backend stable et
#: son nom ; une affectation orpheline reste `NULL`, jamais inventee.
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
