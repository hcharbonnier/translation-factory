"""Audit fermé (G-1) : signalements persistés par ronde.

`audit_findings` conserve, pour chaque ronde de la boucle audit → correction
ciblée → ré-audit, le type, le segment et le statut du signalement
(`reported`, `repaired`, `remaining`). Append-only : une ronde n'écrase jamais
la précédente (invariant 9). Aucun backfill — les audits antérieurs n'étaient
pas persistés.

Revision ID: 0028
Revises: 0027
Create Date: 2026-11-06

"""
import sqlalchemy as sa
from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "audit_findings",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("work_id", sa.String(length=32), nullable=False),
        sa.Column("round", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False),
        sa.Column("entity_id", sa.String(length=40), nullable=True),
        sa.Column("segment_id", sa.String(length=56), nullable=True),
        sa.Column("details", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["work_id"], ["works.id"]),
        sa.ForeignKeyConstraint(["segment_id"], ["segments.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_audit_findings_work_id", "audit_findings", ["work_id"], unique=False
    )
    op.create_index(
        "ix_audit_findings_segment_id", "audit_findings", ["segment_id"], unique=False
    )
    op.create_index("ix_audit_findings_status", "audit_findings", ["status"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_audit_findings_status", table_name="audit_findings")
    op.drop_index("ix_audit_findings_segment_id", table_name="audit_findings")
    op.drop_index("ix_audit_findings_work_id", table_name="audit_findings")
    op.drop_table("audit_findings")
