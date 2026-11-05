"""Pré-passe v2 (J5) : genre, marqueurs de personne, homonymes, faits bornés.

- `entities.gender` + `entities.gender_from_chapter` : genre réduit (vote
  majoritaire pondéré par les preuves, C-2) et chapitre d'entrée du régime
  courant (une transition explicite l'emporte à date).
- `entities.disambiguator` : discriminant d'homonyme (D-4).
- `entities.alias_of` + `entities.alias_of_from_chapter` : lien d'alias **daté**
  (D-4) — la date de la fusion est le chapitre de révélation de l'identité,
  jamais la première occurrence de la surface.
- `person_markers` : marqueurs de personne append-only (C-2) — genre observé
  (votes), auto-désignations, honorifiques.
- `character_facts.supersedes_ids` / `.statut` / `.camp` (D-5) : fold de faits
  (remplacement d'un lot, contradictions) et facettes structurées de la fiche.

Nullable, sans backfill : les lignes antérieures ont un genre non décidé et une
provenance non tracée, jamais inventée.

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
