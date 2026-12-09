"""Audit history: composite index `(work_id, round, id)`.

The audit view reads the rounds persisted per work, sorted `round DESC, id`
(`GET /works/{id}/audit/history`), and the webui polls it during a job. Without
an index covering the filter and the sort, Postgres sorts the whole history of the work
on each request.

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-01

"""
from alembic import op

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_audit_findings_work_round",
        "audit_findings",
        ["work_id", "round", "id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_audit_findings_work_round", table_name="audit_findings")
