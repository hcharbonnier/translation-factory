"""Historique d'audit : index composite `(work_id, round, id)`.

La vue d'audit lit les rondes persistées par œuvre, triées `round DESC, id`
(`GET /works/{id}/audit/history`), et la webui la sonde pendant un job. Sans
index couvrant le filtre et le tri, Postgres trie tout l'historique de l'œuvre
à chaque requête.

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
