"""`works.job_lock_seq` + `runs.coverage` — verrou de jobs et couverture de pré-passe.

Deux colonnes de correction de bugs (rapport `docs/rapport-bug-fixes.md`) :

- `works.job_lock_seq` (BF-05) : compteur incrémenté **dans la transaction** de
  création de chaque job. Le verrou de ligne qui en résulte atomise la section
  critique « contrôle des conflits + insertion du job » entre processus, sur
  PostgreSQL comme sur SQLite. Aucune logique métier ne lit cette valeur.
- `runs.coverage` (BF-03) : couverture de chapitres du manifeste de pré-passe
  (liste triée d'index). Un manifeste sans couverture (`NULL`, antérieur à cette
  migration) n'est jamais pris pour une pré-passe complète : le « déjà fait »
  exige une couverture qui suffit au run demandé.

Parité avec `orm.py` (`Work.job_lock_seq`, `Run.coverage`) qui porte les
colonnes en dev SQLite (`create_all`) ; cette migration les crée sur les bases
PostgreSQL existantes.

Revision ID: 0019
Revises: 0018
Create Date: 2026-10-26

"""
import sqlalchemy as sa
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "works",
        sa.Column("job_lock_seq", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "runs",
        sa.Column("coverage", sa.JSON(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("runs", "coverage")
    op.drop_column("works", "job_lock_seq")
