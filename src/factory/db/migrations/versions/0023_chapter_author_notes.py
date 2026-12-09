"""Paratext removed at ingestion (E-5/E-5b): trace with cause.

`chapter_author_notes`: nothing is deleted without a trace - the author notes and
the translator/editor paratext removed at ingestion are kept there with
their cause (`rule` = profile rule, `repeated-header` = structural fallback).
Human review via the ingestion report.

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
