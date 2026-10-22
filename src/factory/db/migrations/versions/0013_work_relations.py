"""Série littéraire : relations entre œuvres + provenance inter-œuvres (héritage).

- `work_relations` : une œuvre déclare sa relation à une œuvre existante
  (`sequel` suite directe | `same_universe` même univers, pas une suite |
  `prequel`) — socle pour traduire une série livre par livre en garantissant la
  continuité du lexique et en réutilisant le résumé de l'œuvre précédente ;
- `origin_work_id` / `origin_ref_id` sur les 7 familles de bible (entities,
  aliases, term_decisions, character_facts, entity_relations, address_matrix,
  style_guide) : provenance des lignes copiées depuis la bible d'une œuvre
  antérieure (`auteur="inherited"`). Pas de FK (comme `supersedes_id`) : la
  provenance survit à la purge de la source ; l'intégrité est portée par le
  code (append-only).

Revision ID: 0013
Revises: 0012
Create Date: 2026-10-21

"""
import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

_ORIGIN_TABLES = (
    "entities",
    "aliases",
    "term_decisions",
    "character_facts",
    "entity_relations",
    "address_matrix",
    "style_guide",
)


def upgrade() -> None:
    op.create_table(
        "work_relations",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("work_id", sa.String(length=32), nullable=False),
        sa.Column("related_work_id", sa.String(length=32), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["work_id"], ["works.id"]),
        sa.ForeignKeyConstraint(["related_work_id"], ["works.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("work_id", "related_work_id", "kind", name="uq_work_relation_triple"),
    )
    op.create_index("ix_work_relations_work_id", "work_relations", ["work_id"], unique=False)
    op.create_index(
        "ix_work_relations_related_work_id", "work_relations", ["related_work_id"], unique=False
    )
    for table in _ORIGIN_TABLES:
        op.add_column(table, sa.Column("origin_work_id", sa.String(length=32), nullable=True))
        op.add_column(table, sa.Column("origin_ref_id", sa.String(length=64), nullable=True))


def downgrade() -> None:
    for table in reversed(_ORIGIN_TABLES):
        op.drop_column(table, "origin_ref_id")
        op.drop_column(table, "origin_work_id")
    op.drop_index("ix_work_relations_related_work_id", table_name="work_relations")
    op.drop_index("ix_work_relations_work_id", table_name="work_relations")
    op.drop_table("work_relations")
