"""Resolution des reglages effectifs avant de dimensionner le pool (D-M23).

`make_engine` dimensionne son pool depuis `llm_phase_concurrency` et
`arc_concurrency`. Ces valeurs vivent dans `app_settings` (la base prime sur
`.env`, D-M23), mais la base ne peut etre lue qu'une fois un moteur cree. Ce
module ferme la boucle : un moteur d'amorcage (pool par defaut, sans log de
demarrage) prepare le schema de facon idempotente (`app_settings` existe),
lit `effective_settings`, puis est toujours libere. Le moteur reel des services
longs (`web`, worker Temporal, jobs CLI) est ensuite cree depuis les reglages
resolus, donc le pool reflete la configuration administrative et non le seul
`.env`.

Le schema est prepare par `prepare_schema` : `create_all` en dev SQLite, Alembic
en PostgreSQL (idempotent). `_run_job` migre donc aussi le schema PostgreSQL au
demarrage, la ou l'ancien chemin appelait seulement `ensure_schema` (sans effet
hors SQLite) - le comportement rejoint celui de `web` et du worker.

Les commandes CLI ponctuelles (rejudge, A/B, repair-eval, etc.) ne creent ni
`JobManager` ni moteur long : elles passent leur `Settings` d'environnement aux
pipelines, donc leur concurrence et leur pool restent coherents et elles sont
hors de ce chemin.

Suppose une base persistante (fichier SQLite ou PostgreSQL) : un moteur
`:memory:` perdrait son schema entre l'amorcage et le moteur reel. Le pool est
dimensionne une seule fois au demarrage ; une hausse ulterieure de
`llm_phase_concurrency` en base prend effet pour la concurrence mais pas pour la
taille du pool avant redemarrage (les sessions excedentaires patientent jusqu'a
`pool_timeout`).
"""

from __future__ import annotations

from typing import cast

from factory.config import Settings, get_settings
from factory.db.engine import make_engine, make_session_factory, session_scope
from factory.db.migrate import prepare_schema
from factory.llm.config_store import effective_settings


async def resolve_effective_settings(settings: Settings | None = None) -> Settings:
    """Renvoie les reglages effectifs (base avant `.env`), schema prepare.

    Un moteur d'amorcage dedie prepare le schema (idempotent : `create_all` en
    dev SQLite, Alembic en PostgreSQL), lit `effective_settings`, puis est
    toujours libere - aucune connexion ne reste ouverte. Aucune ecriture hors
    preparation de schema, aucun changement de reglage. Sur une base neuve sans
    ligne `app_settings`, les valeurs de `settings` (donc `.env`) sont rendues
    telles quelles.
    """
    base = settings if settings is not None else get_settings()
    # Pool par defaut : l'amorcage ne sert qu'a preparer le schema et lire
    # quelques lignes ; le log de demarrage est reserve au moteur reel, qui
    # seul reflete le dimensionnement effectif.
    bootstrap = make_engine(base, log_pool_config=False)
    try:
        await prepare_schema(bootstrap, base)
        sessions = make_session_factory(bootstrap)
        async with session_scope(sessions) as session:
            return cast(Settings, await effective_settings(session, base))
    finally:
        await bootstrap.dispose()
