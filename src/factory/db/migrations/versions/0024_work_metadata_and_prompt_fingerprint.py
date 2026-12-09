"""Translated work metadata + prompt fingerprint on translations (J4).

- `work_metadata`: "metadata" stage (E-4) - target form of the title and the
  author for the DC export. Append-only, the last row per field prevails.
- `translations.prompt_fingerprint`: content fingerprint of the effective prompt
  (invariant 6, plan section 2.3) - the review screen signals "produced by an
  earlier version of the prompt". Nullable, no backfill (the earlier
  rows have an untracked provenance, never invented).

Revision ID: 0024
Revises: 0023
Create Date: 2026-11-04

"""
import sqlalchemy as sa
from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "work_metadata",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("work_id", sa.String(length=32), nullable=False),
        sa.Column("field", sa.String(length=16), nullable=False),
        sa.Column("source_text", sa.String(length=1024), nullable=False),
        sa.Column("target_text", sa.String(length=1024), nullable=False),
        sa.Column("model", sa.String(length=256), nullable=False, server_default=""),
        sa.Column("prompt_version", sa.String(length=32), nullable=False, server_default=""),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(["work_id"], ["works.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_work_metadata_work_id", "work_metadata", ["work_id"], unique=False)
    with op.batch_alter_table("translations") as batch:
        batch.add_column(
            sa.Column("prompt_fingerprint", sa.String(length=64), nullable=True)
        )


def downgrade() -> None:
    with op.batch_alter_table("translations") as batch:
        batch.drop_column("prompt_fingerprint")
    op.drop_index("ix_work_metadata_work_id", table_name="work_metadata")
    op.drop_table("work_metadata")
