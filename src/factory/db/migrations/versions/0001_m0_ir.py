"""M0 : IR (works, arcs, chapters, segments)

Revision ID: 0001
Revises:
Create Date: 2026-10-15

"""
import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "works",
        sa.Column("id", sa.String(length=32), primary_key=True),
        sa.Column("title", sa.String(length=512), nullable=False),
        sa.Column("author", sa.String(length=256)),
        sa.Column("language", sa.String(length=8), nullable=False, server_default="zh-s"),
        sa.Column("source_file", sa.String(length=1024)),
        sa.Column("source_sha256", sa.String(length=64)),
        sa.Column("ingested_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "arcs",
        sa.Column("id", sa.String(length=40), primary_key=True),
        sa.Column("work_id", sa.String(length=32), sa.ForeignKey("works.id"), nullable=False),
        sa.Column("index", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=256)),
        sa.Column("chapter_start", sa.Integer(), nullable=False),
        sa.Column("chapter_end", sa.Integer(), nullable=False),
    )
    op.create_index("ix_arcs_work_id", "arcs", ["work_id"])
    op.create_table(
        "chapters",
        sa.Column("id", sa.String(length=40), primary_key=True),
        sa.Column("work_id", sa.String(length=32), sa.ForeignKey("works.id"), nullable=False),
        sa.Column("arc_id", sa.String(length=40), sa.ForeignKey("arcs.id")),
        sa.Column("index", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=512)),
        sa.Column("char_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("segment_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="ingested"),
    )
    op.create_index("ix_chapters_work_id", "chapters", ["work_id"])
    op.create_table(
        "segments",
        sa.Column("id", sa.String(length=56), primary_key=True),
        sa.Column("chapter_id", sa.String(length=40), sa.ForeignKey("chapters.id"), nullable=False),
        sa.Column("index", sa.Integer(), nullable=False),
        sa.Column("source_text", sa.Text(), nullable=False),
        sa.Column("source_hash", sa.String(length=64), nullable=False),
        sa.Column("char_count", sa.Integer(), nullable=False),
        sa.Column("type", sa.String(length=16), nullable=False, server_default="narration"),
        sa.Column("inline_tags", sa.Text()),
    )
    op.create_index("ix_segments_chapter_id", "segments", ["chapter_id"])
    op.create_index("ix_segments_source_hash", "segments", ["source_hash"])


def downgrade() -> None:
    op.drop_index("ix_segments_source_hash", table_name="segments")
    op.drop_index("ix_segments_chapter_id", table_name="segments")
    op.drop_table("segments")
    op.drop_index("ix_chapters_work_id", table_name="chapters")
    op.drop_table("chapters")
    op.drop_index("ix_arcs_work_id", table_name="arcs")
    op.drop_table("arcs")
    op.drop_table("works")
