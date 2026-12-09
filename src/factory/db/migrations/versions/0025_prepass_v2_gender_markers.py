"""Pre-pass v2 (J5): gender, person markers, homonyms, bounded facts.

- `entities.gender` + `entities.gender_from_chapter`: reduced gender (majority
  vote weighted by evidence, C-2) and entry chapter of the current
  regime (an explicit transition prevails as of a date).
- `entities.disambiguator`: homonym discriminator (D-4).
- `entities.alias_of` + `entities.alias_of_from_chapter`: **dated** alias link
  (D-4) - the merge date is the chapter of identity reveal,
  never the first occurrence of the surface.
- `person_markers`: append-only person markers (C-2) - observed gender
  (votes), self-references, honorifics.
- `character_facts.supersedes_ids` / `.statut` / `.camp` (D-5): fact fold
  (replacement of a batch, contradictions) and structured facets of the sheet.

Nullable, no backfill: the earlier rows have an undecided gender and an
untracked provenance, never invented.

Revision ID: 0025
Revises: 0024
Create Date: 2026-11-04

"""
import sqlalchemy as sa
from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("entities") as batch:
        batch.add_column(sa.Column("gender", sa.String(length=16), nullable=True))
        batch.add_column(sa.Column("gender_from_chapter", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("disambiguator", sa.String(length=128), nullable=True))
        batch.add_column(sa.Column("alias_of", sa.String(length=40), nullable=True))
        batch.add_column(sa.Column("alias_of_from_chapter", sa.Integer(), nullable=True))
    with op.batch_alter_table("character_facts") as batch:
        batch.add_column(sa.Column("supersedes_ids", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("statut", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("camp", sa.String(length=128), nullable=True))
    op.create_table(
        "person_markers",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("entity_id", sa.String(length=40), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("form", sa.String(length=256), nullable=False),
        sa.Column("chapter", sa.Integer(), nullable=False),
        sa.Column("gender", sa.String(length=16), nullable=True),
        sa.Column("register", sa.String(length=64), nullable=True),
        sa.Column("peer_entity_id", sa.String(length=40), nullable=True),
        sa.Column("evidence", sa.Text(), nullable=False, server_default=""),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("auteur", sa.String(length=16), nullable=False, server_default="prepass"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("origin_work_id", sa.String(length=32), nullable=True),
        sa.Column("origin_ref_id", sa.String(length=64), nullable=True),
        sa.ForeignKeyConstraint(["entity_id"], ["entities.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "entity_id", "kind", "form", "chapter", "version", name="uq_person_marker_obs"
        ),
    )
    op.create_index("ix_person_markers_entity_id", "person_markers", ["entity_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_person_markers_entity_id", table_name="person_markers")
    op.drop_table("person_markers")
    with op.batch_alter_table("character_facts") as batch:
        batch.drop_column("camp")
        batch.drop_column("statut")
        batch.drop_column("supersedes_ids")
    with op.batch_alter_table("entities") as batch:
        batch.drop_column("alias_of_from_chapter")
        batch.drop_column("alias_of")
        batch.drop_column("disambiguator")
        batch.drop_column("gender_from_chapter")
        batch.drop_column("gender")
