"""Index `translations.model` - impact previews and config drift (section 7.4, D-M24).

`role_impact` and `get_config_drift` filter/group on `translations.model`
(the largest table): without an index, each admin preview is a full
scan. `CREATE INDEX CONCURRENTLY`: build without locking the
writes (table continuously filled during a run).

Parity with `orm.py` (`Translation.model`, `index=True`) which carries the index in
SQLite dev (`create_all`); this migration creates it on the existing
PostgreSQL databases.

"""

from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        # An interrupted build leaves an INVALID index (or a valid index not
        # stamped in `alembic_version`) that would make the recreation fail -
        # we start from a clean state, the upgrade stays replayable (prepare_schema
        # replays it at the startup of each service).
        op.drop_index(
            "ix_translations_model",
            table_name="translations",
            if_exists=True,
            postgresql_concurrently=True,
        )
        op.create_index(
            "ix_translations_model",
            "translations",
            ["model"],
            unique=False,
            postgresql_concurrently=True,
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.drop_index(
            "ix_translations_model", table_name="translations", if_exists=True, postgresql_concurrently=True
        )
