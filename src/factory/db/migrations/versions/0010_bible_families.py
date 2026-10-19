"""W6 : édition complète de la bible + archivage d'œuvre (rapport de parité §4.3/§4.7).

- `aliases.version` / `aliases.auteur` : régime versionné partagé (invariants 2/6) ;
  les lignes `human` survivent à la re-dérivation du pré-passe ;
- `character_facts.auteur` + `character_facts.supersedes_id` : édition d'un fait =
  nouvelle ligne qui en remplace une ancienne (append-only, jamais d'écrasement) ;
- `style_guide.auteur` : provenance du guide de style (invariant 9) ;
- `works.archived_at` : archivage d'œuvre depuis la webui (`archive_path` du rapport).

Revision ID: 0010
Revises: 0009
Create Date: 2026-10-18

"""
import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "aliases",
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
    )
    op.add_column(
        "aliases",
        sa.Column("auteur", sa.String(length=16), nullable=False, server_default="prepass"),
    )
    op.add_column(
        "character_facts",
        sa.Column("auteur", sa.String(length=16), nullable=False, server_default="prepass"),
    )
    op.add_column(
        "character_facts",
        sa.Column("supersedes_id", sa.Integer(), nullable=True),
    )
    op.add_column(
        "style_guide",
        sa.Column("auteur", sa.String(length=16), nullable=False, server_default="prepass"),
    )
    op.add_column(
        "works",
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("works", "archived_at")
    op.drop_column("style_guide", "auteur")
    op.drop_column("character_facts", "supersedes_id")
    op.drop_column("character_facts", "auteur")
    op.drop_column("aliases", "auteur")
    op.drop_column("aliases", "version")
