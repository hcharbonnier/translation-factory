"""W6: `users.theme` - webui theme preference (dark/light) per account.

The preference follows the user ("user session"); `None` = follow
the browser (`localStorage` then `prefers-color-scheme`). The webui mirrors it
in `localStorage` to apply it before login and on new browsers.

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
