"""Index `translations.model` — aperçus d'impact et drift de config (§7.4, D-M24).

`role_impact` et `get_config_drift` filtrent/groupent sur `translations.model`
(la plus grosse table) : sans index, chaque aperçu admin est un parcours
complet. `CREATE INDEX CONCURRENTLY` : construction sans verrouiller les
écritures (table remplie en continu pendant un run).

Parité avec `orm.py` (`Translation.model`, `index=True`) qui porte l'index en
dev SQLite (`create_all`) ; cette migration le crée sur les bases PostgreSQL
existantes.

"""

from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        # Un build interrompu laisse un index INVALIDE (ou un index valide non
        # tamponné dans `alembic_version`) qui ferait échouer la recréation —
        # on repart d'un état propre, l'upgrade reste rejouable (prepare_schema
        # le rejoue au démarrage de chaque service).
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
