"""Temporal worker (M3): dependencies + registration of workflows and activities.

`run_worker` is the entry point of the `worker` container (docker-compose):
it initializes the dependency container (database, models, LLM gateway), connects
to Temporal and polls the task queue. Activities are stateless and
idempotent; crash recovery is ensured by Temporal + idempotency.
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
    """Build the worker: initialize dependencies and register workflows/activities."""
    # The engine is provided by `run_worker` (sized from the effective
    # settings); the fallback keeps `build_worker` usable on its own (tests).
    engine = engine if engine is not None else make_engine(settings)
    sessions = make_session_factory(engine)
    # Concurrent request ceiling toward the backend: a single limiter for the whole
    # worker, shared by the activity gateways (built per call -- otherwise each
    # activity would have its own ceiling, not a global one).
    # Derived from the **effective** settings (DB before `.env`) on the first
    # activity, then pinned for the worker. Affinity gate (O2): same
    # ceiling, requests for the same model follow each other.
    llm_limiter: ModelAffinityGate | None = None
    # Emission rate (calls/s, per backend): a single registry for the whole
    # worker, shared by the activity gateways (built per call).
    # **Process-local** scope: no distributed limiter.
    llm_rate_limiters = RateLimitRegistry()

    async def make_gateway(run_id: str) -> LlmGateway:
        nonlocal llm_limiter
        # Role config **and** settings resolved at build time (DB,
        # D-M1/D-M23/D-M29): never a stale copy across
        # activities; `app_settings` takes precedence over `.env`.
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
    """Worker loop: connect to Temporal and poll the task queue (until stop)."""
    # Configure early from `.env` so the bootstrap logs are visible
    # (PostgreSQL migrations); the effective level (DB) is reapplied after
    # resolution.
    base = get_settings()
    configure_logging(base.log_level)
    # The effective settings (DB before `.env`, D-M23) resolve the pool and the
    # values read by the activities; the bootstrap prepares the schema
    # (idempotent) before the real engine is created. The effective snapshot
    # is carried by `deps.settings`; each activity re-resolves over it via
    # `effective_settings`, so later DB changes apply
    # (only a key removed from the DB would keep the snapshot).
    settings = await resolve_effective_settings(base)
    configure_logging(settings.log_level)
    engine = make_engine(settings)
    client = await Client.connect(settings.temporal_address)
    worker = build_worker(client, settings, engine=engine)
    try:
        await worker.run()
    finally:
        await engine.dispose()
