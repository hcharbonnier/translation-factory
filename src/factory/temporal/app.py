"""Worker Temporal (M3) : dépendances + enregistrement des workflows et activités.

`run_worker` est le point d'entrée du conteneur `worker` (docker-compose) :
il initialise le conteneur de dépendances (base, modèles, passerelle LLM), se
connecte à Temporal et poll le task queue. Les activités sont sans état et
idempotentes ; la reprise après crash est assurée par Temporal + l'idempotence.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio.client import Client
from temporalio.worker import Worker

from factory.config import Settings, get_settings
from factory.db.bootstrap import resolve_effective_settings
from factory.db.engine import make_engine, make_session_factory, session_scope
from factory.llm.affinity import ModelAffinityGate
from factory.llm.client import LlmGateway
from factory.llm.config_store import effective_models, effective_settings
from factory.llm.factory import build_gateway
from factory.llm.rate_limit import RateLimitRegistry
from factory.logging import configure_logging
from factory.temporal import deps as deps_mod
from factory.temporal.activities.audit import (
    arc_audit_activity,
    delta_discovery_activity,
    invalidate_activity,
    seam_activity,
)
from factory.temporal.activities.export import export_activity
from factory.temporal.activities.translation import (
    budget_status_activity,
    summarize_activity,
    translate_chapter_activity,
    work_metadata_activity,
)
from factory.temporal.arc_workflow import ArcWorkflow
from factory.temporal.book_workflow import BookWorkflow
from factory.temporal.chapter_workflow import ChapterWorkflow

TASK_QUEUE = "translation-factory"

WORKFLOWS = [BookWorkflow, ArcWorkflow, ChapterWorkflow]
ACTIVITIES: list[Callable[..., Any]] = [
    translate_chapter_activity,
    budget_status_activity,
    summarize_activity,
    work_metadata_activity,
    seam_activity,
    arc_audit_activity,
    delta_discovery_activity,
    invalidate_activity,
    export_activity,
]


def build_worker(client: Client, settings: Settings, engine: AsyncEngine | None = None) -> Worker:
    """Construit le worker : initialise les dépendances et enregistre les workflows/activités."""
    # Le moteur est fourni par `run_worker` (dimensionne depuis les reglages
    # effectifs) ; le repli garde `build_worker` utilisable seul (tests).
    engine = engine if engine is not None else make_engine(settings)
    sessions = make_session_factory(engine)
    # Plafond de requêtes concurrentes vers le backend : un seul limiteur pour tout
    # le worker, partagé par les passerelles des activités (construites par appel —
    # sinon chaque activité aurait son propre plafond, pas un plafond global).
    # Dérivé des réglages **effectifs** (base avant `.env`) à la première
    # activité, puis épinglé pour le worker. Porte d'affinité (O2) : même
    # plafond, les requêtes d'un même modèle se suivent.
    llm_limiter: ModelAffinityGate | None = None
    # Debit d'emissions (appels/s, par backend) : un seul registre pour tout le
    # worker, partage par les passerelles des activites (construites par appel).
    # Portee **processus-local** : aucun limiteur distribue.
    llm_rate_limiters = RateLimitRegistry()

    async def make_gateway(run_id: str) -> LlmGateway:
        nonlocal llm_limiter
        # Config de rôles **et** réglages résolus à la construction (base,
        # D-M1/D-M23/D-M29) : jamais de copie périmée au fil des
        # activités ; `app_settings` prime sur `.env`.
        async with session_scope(sessions) as session:
            models = await effective_models(session)
            effective = await effective_settings(session, settings)
        if llm_limiter is None and effective.llm_max_concurrency > 0:
            llm_limiter = ModelAffinityGate(effective.llm_max_concurrency)
        return build_gateway(
            effective,
            models,
            sessions,
            run_id=run_id,
            limiter=llm_limiter,
            rate_limiters=llm_rate_limiters,
        )

    deps_mod.init_deps(
        deps_mod.Deps(
            settings=settings,
            sessions=sessions,
            gateway_factory=make_gateway,
        )
    )
    return Worker(
        client,
        task_queue=TASK_QUEUE,
        workflows=WORKFLOWS,
        activities=ACTIVITIES,
    )


async def run_worker() -> None:
    """Boucle du worker : connecte à Temporal et poll le task queue (jusqu'à arrêt)."""
    # Configurer tot depuis `.env` rend visibles les logs d'amorcage
    # (migrations PostgreSQL) ; le niveau effectif (base) est reapplique apres
    # resolution.
    base = get_settings()
    configure_logging(base.log_level)
    # Les reglages effectifs (base avant `.env`, D-M23) resolvent le pool et les
    # valeurs lues par les activites ; le bootstrap prepare le schema
    # (idempotent) avant que le moteur reel ne soit cree. L'instantane effectif
    # est porte par `deps.settings` ; chaque activite re-resout par-dessus via
    # `effective_settings`, donc les changements DB ulterieurs s'appliquent
    # (seule une cle retiree de la base garderait l'instantane).
    settings = await resolve_effective_settings(base)
    configure_logging(settings.log_level)
    engine = make_engine(settings)
    client = await Client.connect(settings.temporal_address)
    worker = build_worker(client, settings, engine=engine)
    try:
        await worker.run()
    finally:
        await engine.dispose()
