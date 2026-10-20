"""Worker Temporal (M3) : dépendances + enregistrement des workflows et activités.

`run_worker` est le point d'entrée du conteneur `worker` (docker-compose) :
il initialise le conteneur de dépendances (base, modèles, passerelle LLM), se
connecte à Temporal et poll le task queue. Les activités sont sans état et
idempotentes ; la reprise après crash est assurée par Temporal + l'idempotence.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from temporalio.client import Client
from temporalio.worker import Worker

from factory.config import Settings, get_settings
from factory.db.engine import make_engine, make_session_factory
from factory.db.migrate import prepare_schema
from factory.llm.affinity import ModelAffinityGate
from factory.llm.factory import build_gateway
from factory.llm.roles import load_models
from factory.temporal import deps as deps_mod
from factory.temporal.activities.audit import (
    arc_audit_activity,
    invalidate_activity,
    seam_activity,
)
from factory.temporal.activities.export import export_activity
from factory.temporal.activities.translation import (
    budget_status_activity,
    summarize_activity,
    translate_chapter_activity,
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
    seam_activity,
    arc_audit_activity,
    invalidate_activity,
    export_activity,
]


def build_worker(client: Client, settings: Settings) -> Worker:
    """Construit le worker : initialise les dépendances et enregistre les workflows/activités."""
    engine = make_engine(settings)
    sessions = make_session_factory(engine)
    models = load_models(settings.models_file)
    # Plafond de requêtes concurrentes vers le backend : un seul limiteur pour tout
    # le worker, partagé par les passerelles des activités (construites par appel —
    # sinon chaque activité aurait son propre plafond, pas un plafond global).
    # Porte d'affinité (O2) : même plafond, les requêtes d'un même modèle se suivent.
    llm_limiter = (
        ModelAffinityGate(settings.llm_max_concurrency)
        if settings.llm_max_concurrency > 0
        else None
    )
    deps_mod.init_deps(
        deps_mod.Deps(
            settings=settings,
            models=models,
            sessions=sessions,
            gateway_factory=lambda run_id: build_gateway(
                settings, models, sessions, run_id=run_id, limiter=llm_limiter
            ),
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
    settings = get_settings()
    engine = make_engine(settings)
    # SQLite (dev) : create_all ; PostgreSQL : Alembic — le worker ne doit jamais
    # tourner avec un schéma en retard sur le code.
    await prepare_schema(engine, settings)
    client = await Client.connect(settings.temporal_address)
    worker = build_worker(client, settings)
    try:
        await worker.run()
    finally:
        await engine.dispose()
