"""Paratexte retiré à l'ingestion (E-5/E-5b) : trace avec cause.

`chapter_author_notes` : rien n'est supprimé sans trace — les notes d'auteur et
le paratexte de traducteur/éditeur retirés à l'ingestion y sont conservés avec
leur cause (`rule` = règle de profil, `repeated-header` = repli structurel).
Revue humaine via le rapport d'ingestion.

Revision ID: 0023
Revises: 0022
Create Date: 2026-11-04

"""
import sqlalchemy as sa
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "chapter_author_notes",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("chapter_id", sa.String(length=40), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("cause", sa.String(length=24), nullable=False),
        sa.ForeignKeyConstraint(["chapter_id"], ["chapters.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_chapter_author_notes_chapter_id",
        "chapter_author_notes",
        ["chapter_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_chapter_author_notes_chapter_id", table_name="chapter_author_notes")
    op.drop_table("chapter_author_notes")
