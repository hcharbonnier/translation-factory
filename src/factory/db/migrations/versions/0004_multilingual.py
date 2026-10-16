"""M0' : généralisation multilingue — renommages + ``target_language``.

- ``works.language`` → ``works.source_language`` ; ajout de ``works.target_language``
  (défaut ``fr``, backfill des œuvres existantes — l'historique du dépôt est zh→fr).
- ``entities.canonical_zh`` → ``entities.canonical_form``
- ``aliases.forme_zh`` → ``aliases.alias_form``
- ``term_decisions.traduction_fr`` → ``term_decisions.target_form``

Renommage Alembic (``op.alter_column(..., new_column_name=...)``) : les données sont
conservées. Réversible.

Revision ID: 0004
Revises: 0003
Create Date: 2026-10-16

"""
import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # works : renommage language → source_language + ajout target_language (défaut fr).
    op.alter_column("works", "language", new_column_name="source_language")
    op.alter_column("works", "source_language", type_=sa.String(length=16), existing_type=sa.String(length=8))
    op.add_column(
        "works",
        sa.Column("target_language", sa.String(length=16), nullable=False, server_default="fr"),
    )
    # Backfill : les œuvres déjà ingérées n'avaient pas de langue cible (historique zh→fr).
    op.execute("UPDATE works SET target_language = 'fr' WHERE target_language IS NULL")

    # entities / aliases / term_decisions : renommages (données conservées).
    op.alter_column("entities", "canonical_zh", new_column_name="canonical_form")
    op.alter_column("aliases", "forme_zh", new_column_name="alias_form")
    op.alter_column("term_decisions", "traduction_fr", new_column_name="target_form")


def downgrade() -> None:
    op.alter_column("term_decisions", "target_form", new_column_name="traduction_fr")
    op.alter_column("aliases", "alias_form", new_column_name="forme_zh")
    op.alter_column("entities", "canonical_form", new_column_name="canonical_zh")
    op.drop_column("works", "target_language")
    op.alter_column("works", "source_language", type_=sa.String(length=8), existing_type=sa.String(length=16))
    op.alter_column("works", "source_language", new_column_name="language")
