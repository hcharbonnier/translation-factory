"""M6 : `entity_relations` et `segment_risks` (C2.2, consommation B3).

Les relations entre entités et les notes de risque du pré-passe étaient
extraites puis jetées : elles sont maintenant persistées, versionnées et
append-only (invariant 9). `entity_relations` référence les entités résolues
(subject/object) ; `segment_risks` référence les segments par ID stable
(invariant 1). Les deux alimentent la bible (`persist.load_bible`), le bloc
`REPÈRES DE TRADUCTION` du contexte et les refs du `context_hash` (invariant 6).

Revision ID: 0006
Revises: 0005
Create Date: 2026-10-18

"""
import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "entity_relations",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("subject_id", sa.String(length=40), sa.ForeignKey("entities.id"), nullable=False),
        sa.Column("object_id", sa.String(length=40), sa.ForeignKey("entities.id"), nullable=False),
        sa.Column("relation", sa.String(length=256), nullable=False),
        sa.Column("evidence", sa.Text(), nullable=True),
        sa.Column("from_chapter", sa.Integer(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("auteur", sa.String(length=16), nullable=False, server_default="prepass"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "subject_id", "object_id", "version", name="uq_entity_relation_pair_version"
        ),
    )
    op.create_index("ix_entity_relations_subject_id", "entity_relations", ["subject_id"])
    op.create_index("ix_entity_relations_object_id", "entity_relations", ["object_id"])

    op.create_table(
        "segment_risks",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("segment_id", sa.String(length=56), sa.ForeignKey("segments.id"), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("chapter_index", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("auteur", sa.String(length=16), nullable=False, server_default="prepass"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("segment_id", "version", name="uq_segment_risk_segment_version"),
    )
    op.create_index("ix_segment_risks_segment_id", "segment_risks", ["segment_id"])


def downgrade() -> None:
    op.drop_index("ix_segment_risks_segment_id", "segment_risks")
    op.drop_table("segment_risks")
    op.drop_index("ix_entity_relations_object_id", "entity_relations")
    op.drop_index("ix_entity_relations_subject_id", "entity_relations")
    op.drop_table("entity_relations")
