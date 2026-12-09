"""Explicit confirmation of the translation policy, per work.

**Nullable** column on `works.translation_policy_confirmed_at`:

- `NULL`: the policy has never been confirmed by a user; the
  pre-pass reminds to define it before launching (warning on the webui side).
- UTC timestamp: each successful `PUT /works/{id}/translation-policy` sets the
  current date, an explicit user action. Recording the
  default values is enough: a confirmed default policy triggers
  no warning.

The confirmation is **metadata**: it is not part of the policy JSON,
of the policy fingerprint, of the pre-pass naming fingerprint
nor of the translation `context_hash`. It therefore invalidates nothing. No backfill:
the existing works stay unconfirmed until their next
save.

Series inheritance never copies this date: a child volume starts
unconfirmed so that the user re-reads and validates its settings (the policy
decisions themselves continue to be inherited).

Additive and reversible migration; SQLite (dev mode) as PostgreSQL.

Revision ID: 0035
Revises: 0034
Create Date: 2026-12-05

"""
import sqlalchemy as sa
from alembic import op

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("works") as batch:
        batch.add_column(
            sa.Column(
                "translation_policy_confirmed_at",
                sa.DateTime(timezone=True),
                nullable=True,
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("works") as batch:
        batch.drop_column("translation_policy_confirmed_at")
