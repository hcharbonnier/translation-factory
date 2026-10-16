"""M1 : bible (entities, aliases, term_decisions, character_facts, address_matrix,
style_guide, summaries)

Revision ID: 0002
Revises: 0001
Create Date: 2026-10-15

"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "entities",
        sa.Column("id", sa.String(length=40), primary_key=True),
        sa.Column("work_id", sa.String(length=32), sa.ForeignKey("works.id"), nullable=False),
        sa.Column("type", sa.String(length=16), nullable=False),
        sa.Column("canonical_zh", sa.String(length=256), nullable=False),
        sa.Column("first_chapter", sa.Integer()),
        sa.Column("revealed_at_chapter", sa.Integer()),
    )
    op.create_index("ix_entities_work_id", "entities", ["work_id"])

    op.create_table(
        "aliases",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("entity_id", sa.String(length=40), sa.ForeignKey("entities.id"), nullable=False),
        sa.Column("forme_zh", sa.String(length=256), nullable=False),
        sa.Column("from_chapter", sa.Integer()),
        sa.Column("to_chapter", sa.Integer()),
        sa.Column("frequency", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index("ix_aliases_entity_id", "aliases", ["entity_id"])

    op.create_table(
        "term_decisions",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("entity_id", sa.String(length=40), sa.ForeignKey("entities.id"), nullable=False),
        sa.Column("traduction_fr", sa.String(length=512), nullable=False),
        sa.Column("strategie", sa.String(length=256)),
        sa.Column("justification", sa.Text()),
        sa.Column("valid_from_chapter", sa.Integer()),
        sa.Column("valid_to_chapter", sa.Integer()),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("auteur", sa.String(length=32), nullable=False, server_default="nomenclature"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("entity_id", "version", name="uq_term_decisions_entity_version"),
    )
    op.create_index("ix_term_decisions_entity_id", "term_decisions", ["entity_id"])

    op.create_table(
        "character_facts",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("entity_id", sa.String(length=40), sa.ForeignKey("entities.id"), nullable=False),
        sa.Column("fact", sa.Text(), nullable=False),
        sa.Column("revealed_at_chapter", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_character_facts_entity_id", "character_facts", ["entity_id"])

    op.create_table(
        "address_matrix",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("entity_a", sa.String(length=40), sa.ForeignKey("entities.id"), nullable=False),
        sa.Column("entity_b", sa.String(length=40), sa.ForeignKey("entities.id"), nullable=False),
        sa.Column("form", sa.String(length=8), nullable=False),
        sa.Column("from_chapter", sa.Integer()),
        sa.Column("to_chapter", sa.Integer()),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("entity_a", "entity_b", "version", name="uq_address_pair_version"),
    )
    op.create_index("ix_address_matrix_entity_a", "address_matrix", ["entity_a"])
    op.create_index("ix_address_matrix_entity_b", "address_matrix", ["entity_b"])

    op.create_table(
        "style_guide",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("work_id", sa.String(length=32), sa.ForeignKey("works.id"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("content", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("work_id", "version", name="uq_style_guide_work_version"),
    )
    op.create_index("ix_style_guide_work_id", "style_guide", ["work_id"])

    op.create_table(
        "summaries",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("work_id", sa.String(length=32), sa.ForeignKey("works.id"), nullable=False),
        sa.Column("scope", sa.String(length=16), nullable=False),
        sa.Column("ref_id", sa.String(length=56), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("work_id", "scope", "ref_id", "version", name="uq_summary_scope_version"),
    )
    op.create_index("ix_summaries_work_id", "summaries", ["work_id"])


def downgrade() -> None:
    op.drop_index("ix_summaries_work_id", table_name="summaries")
    op.drop_table("summaries")
    op.drop_index("ix_style_guide_work_id", table_name="style_guide")
    op.drop_table("style_guide")
    op.drop_index("ix_address_matrix_entity_b", table_name="address_matrix")
    op.drop_index("ix_address_matrix_entity_a", table_name="address_matrix")
    op.drop_table("address_matrix")
    op.drop_index("ix_character_facts_entity_id", table_name="character_facts")
    op.drop_table("character_facts")
    op.drop_index("ix_term_decisions_entity_id", table_name="term_decisions")
    op.drop_table("term_decisions")
    op.drop_index("ix_aliases_entity_id", table_name="aliases")
    op.drop_table("aliases")
    op.drop_index("ix_entities_work_id", table_name="entities")
    op.drop_table("entities")
