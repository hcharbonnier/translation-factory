"""W6 : `users.theme` — préférence de thème webui (dark/light) par compte.

La préférence suit l'utilisateur (« session utilisateur ») ; `None` = suivre
le navigateur (`localStorage` puis `prefers-color-scheme`). La webui la miroire
dans `localStorage` pour l'appliquer avant login et sur les navigateurs neufs.

Revision ID: 0012
Revises: 0011
Create Date: 2026-10-20

"""
import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("theme", sa.String(length=8), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "theme")
