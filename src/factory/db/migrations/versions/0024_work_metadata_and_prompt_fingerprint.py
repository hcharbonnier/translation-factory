"""Métadonnées d'œuvre traduites + empreinte de prompt sur les traductions (J4).

- `work_metadata` : étape « métadonnées » (E-4) — forme cible du titre et de
  l'auteur pour l'export DC. Append-only, dernière ligne par champ fait foi.
- `translations.prompt_fingerprint` : empreinte de contenu du prompt effectif
  (invariant 6, plan §2.3) — l'écran de relecture signale « produit par une
  version antérieure du prompt ». Nullable, sans backfill (les lignes
  antérieures ont une provenance non tracée, jamais inventée).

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
