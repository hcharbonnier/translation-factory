"""Gestionnaire de jobs (D-W3) : lancement, pause, reprise, arrêt, relance.

- Pause coopérative (exécuteur local) : le drapeau persisté sur la ligne `jobs`
  est consulté entre deux unités de travail — jamais en plein milieu d'une unité ;
- Reprise : l'étape reprend à l'unité suivante non finalisée, les clés
  d'idempotence des pipelines garantissant zéro doublon ;
- Relance : nouvelle ligne `jobs` (append-only, invariant 9) sur la même étape ;
- Traduction durable : signaux du BookWorkflow via `TemporalBridge`.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.config import Settings, get_settings
from factory.db.orm import Chapter, Job, Segment, Translation, utcnow
from factory.llm.affinity import Limiter, ModelAffinityGate
from factory.llm.factory import build_gateway
from factory.llm.gateway import LlmGateway
from factory.llm.roles import load_models
from factory.orchestration.errors import JobCanceled
from factory.orchestration.events import EventBus
from factory.orchestration.stages import (
    PIPELINE_STAGES,
    REGISTRY,
    GatewayFactory,
    StageContext,
    StageRunner,
)
from factory.orchestration.temporal import TemporalBridge

ACTIVE_STATUSES = ("pending", "running", "paused")
FINAL_STATUSES = ("done", "failed", "canceled")
STAGES = tuple(REGISTRY.keys())

# Origine d'un job exécuté **hors** de ce processus (la CLI). Un job lancé par la
# CLI vit dans le processus CLI et peut être en cours : `recover()` ne le réclame
# pas — le marquer en échec ferait croire à un arrêt et rouvrirait le verrou
# « étape déjà en cours » (double exécution). Un job CLI mort reste visible et
# **arrêtable** depuis la webui (`/jobs/{id}/stop`, drapeau persisté pris en
# compte au prochain checkpoint du processus CLI).
CLI_TRIGGERED_BY = "cli"


class JobError(Exception):
    pass


class UnknownStage(JobError):
    pass


class InvalidJobState(JobError):
    pass


def _is_workflow_cancelled(exc: BaseException) -> bool:
    """Le workflow Temporal a été annulé (arrêt opérateur) — pas une erreur.

    `temporalio.exceptions.CancelledError` est levée par `WorkflowHandle.result()`
    quand le workflow a été annulé ; l'import est local pour ne pas charger le
    SDK Temporal dans les chemins qui ne l'utilisent pas.
    """
    from temporalio.exceptions import CancelledError as TemporalCancelledError

    return isinstance(exc, TemporalCancelledError)


# `JobCanceled` est importée depuis `factory.orchestration.errors` (re-exportée
# ici pour compatibilité) : les pipelines de phases la reconnaissent sans cycle
# d'imports — une annulation n'est jamais un échec de chapitre.


class JobManager:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        settings: Settings | None = None,
        runners: dict[str, StageRunner] | None = None,
        temporal: TemporalBridge | None = None,
        bus: EventBus | None = None,
        gateway_factory: GatewayFactory | None = None,
        poll_interval: float = 0.25,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings or get_settings()
        self._runners = dict(REGISTRY if runners is None else runners)
        self._temporal = temporal
        self._bus = bus if bus is not None else EventBus()
        self._poll_interval = poll_interval
        self._tasks: dict[int, asyncio.Task[None]] = {}
        self._models: Any = None
        self._gateway_factory: GatewayFactory | None = gateway_factory
        # Plafond LLM **partagé** par toutes les passerelles du processus
        # (`FACTORY_LLM_MAX_CONCURRENCY`, 0 = illimité) : un sémaphore dérivé par
        # passerelle laisserait chaque job doubler le plafond (parité avec le
        # `llm_limiter` partagé du worker Temporal). Porte d'affinité (O2) :
        # même plafond, les requêtes d'un même modèle se suivent.
        self._llm_limiter: Limiter | None = (
            ModelAffinityGate(self._settings.llm_max_concurrency)
            if self._settings.llm_max_concurrency > 0
            else None
        )

    @property
    def bus(self) -> EventBus:
        return self._bus

    @property
    def llm_limiter(self) -> Limiter | None:
        """Borne partagée du plafond LLM (None = illimité)."""
        return self._llm_limiter

    @property
    def settings(self) -> Settings:
        return self._settings

    @property
    def temporal(self) -> TemporalBridge | None:
        """Pont Temporal configuré (None = exécution locale) — santé système."""
        return self._temporal

    # ------------------------------------------------------------------ état

    async def get(self, job_id: int) -> Job:
        async with self._session_factory() as session:
            job = await session.get(Job, job_id)
            # Commit explicite même en lecture : une fermeture sans commit ferait
            # un rollback implicite — destructeur quand les sessions partagent une
            # connexion (SQLite StaticPool des tests) et qu'une autre requête a des
            # écritures en cours.
            await session.commit()
        if job is None:
            raise JobError(f"job introuvable : {job_id}")
        return job

    async def list_jobs(self, work_id: str) -> list[Job]:
        async with self._session_factory() as session:
            rows = (
                (await session.execute(select(Job).where(Job.work_id == work_id).order_by(Job.id)))
                .scalars()
                .all()
            )
            await session.commit()
        return list(rows)

    async def latest_by_stage(self, work_id: str) -> dict[str, Job]:
        return {job.stage: job for job in await self.list_jobs(work_id)}

    # ------------------------------------------------------------- cycle de vie

    async def start(
        self,
        work_id: str,
        stage: str,
        *,
        params: dict[str, Any] | None = None,
        triggered_by: str | None = None,
    ) -> Job:
        if stage not in self._runners:
            raise UnknownStage(f"étape inconnue : {stage}")
        active = [job for job in await self.list_jobs(work_id) if job.status in ACTIVE_STATUSES]
        for job in active:
            if job.stage == stage:
                raise InvalidJobState(f"étape `{stage}` déjà en cours (job {job.id})")
        # Le pipeline complet enchaîne les étapes de production : jamais deux
        # exécutions concurrentes d'une même étape sur la même œuvre (double
        # coût LLM, écritures concurrentes).
        if stage == "pipeline":
            for job in active:
                if job.stage in PIPELINE_STAGES:
                    raise InvalidJobState(
                        f"étape `{job.stage}` déjà en cours (job {job.id}) : "
                        "le pipeline complet attend sa fin ou son arrêt"
                    )
        elif stage in PIPELINE_STAGES:
            for job in active:
                if job.stage == "pipeline":
                    raise InvalidJobState(
                        f"pipeline complet en cours (job {job.id}) : "
                        "attendre sa fin ou l'arrêter"
                    )
        async with self._session_factory() as session:
            job = Job(
                work_id=work_id,
                stage=stage,
                status="pending",
                params=dict(params or {}),
                triggered_by=triggered_by,
            )
            session.add(job)
            await session.commit()
            await session.refresh(job)
            job_id = job.id
        if self._uses_temporal(stage, job.params):
            task = asyncio.create_task(self._run_temporal(job_id))
        else:
            task = asyncio.create_task(self._run_local(job_id))
        self._tasks[job_id] = task
        await self._emit(work_id, {"kind": "job.created", "job_id": job_id, "stage": stage})
        return await self.get(job_id)

    async def pause(self, job_id: int) -> Job:
        job = await self.get(job_id)
        if job.status != "running":
            raise InvalidJobState(f"job {job_id} non en cours ({job.status})")
        await self._update(job_id, status="paused")
        if self._uses_temporal(job.stage, job.params) and self._temporal is not None:
            await self._temporal.pause(self._workflow_id(job))
        await self._emit(job.work_id, {"kind": "job.paused", "job_id": job_id, "stage": job.stage})
        return await self.get(job_id)

    async def resume(self, job_id: int) -> Job:
        job = await self.get(job_id)
        if job.status != "paused":
            raise InvalidJobState(f"job {job_id} non en pause ({job.status})")
        await self._update(job_id, status="running")
        if self._uses_temporal(job.stage, job.params) and self._temporal is not None:
            await self._temporal.resume(self._workflow_id(job))
        await self._emit(job.work_id, {"kind": "job.resumed", "job_id": job_id, "stage": job.stage})
        return await self.get(job_id)

    async def stop(self, job_id: int) -> Job:
        """Arrêt **dur** d'une étape : le travail en cours est interrompu.

        La pause est coopérative (aucune unité de travail n'est coupée en plein
        milieu) ; l'arrêt, lui, doit couper le travail : les requêtes LLM en vol
        sont abandonnées et aucune nouvelle n'est lancée.

        - exécuteur local : la tâche d'exécution est annulée (`asyncio`) — la
          coroutine de l'étape, ses unités parallèles et leurs requêtes HTTP en
          vol sont interrompues ;
        - mode durable : le workflow Temporal est annulé — Temporal annule les
          activités en cours, donc leurs requêtes LLM ;
        - job lancé par un autre processus : le drapeau persisté est pris en
          compte au prochain checkpoint (arrêt coopératif, entre deux unités).

        Le travail déjà validé (chapitres finalisés) est conservé : la reprise
        repart de la première unité non finalisée (idempotence, invariant 6).
        """
        job = await self.get(job_id)
        if job.status not in ACTIVE_STATUSES:
            raise InvalidJobState(f"job {job_id} déjà terminé ({job.status})")
        await self._update(job_id, status="canceled")
        if self._uses_temporal(job.stage, job.params) and self._temporal is not None:
            await self._temporal.stop(self._workflow_id(job))
        else:
            task = self._tasks.get(job_id)
            if task is not None:
                task.cancel()
                # La tâche pose elle-même l'état final (`canceled` + `finished_at`)
                # — sauf si elle n'a jamais démarré : on ferme alors la ligne.
                await asyncio.sleep(0)
                if task.done():
                    await self._update(job_id, status="canceled", finished=True)
            else:
                await self._update(job_id, status="canceled", finished=True)
        await self._emit(job.work_id, {"kind": "job.stopped", "job_id": job_id, "stage": job.stage})
        return await self.get(job_id)

    async def rerun(self, job_id: int, *, force: bool = False, triggered_by: str | None = None) -> Job:
        job = await self.get(job_id)
        if job.status in ACTIVE_STATUSES:
            raise InvalidJobState(f"job {job_id} encore en cours ({job.status})")
        params = dict(job.params or {})
        if force:
            params["force"] = True
        return await self.start(
            job.work_id, job.stage, params=params, triggered_by=triggered_by
        )

    async def wait(self, job_id: int) -> None:
        """Attend la fin de l'exécution en cours (tests, CLI).

        Un job arrêté (`stop`) se termine par l'annulation de sa tâche : ce n'est
        pas une erreur d'attente, la fonction revient normalement.
        """
        task = self._tasks.get(job_id)
        if task is not None:
            try:
                await task
            except asyncio.CancelledError:
                # La tâche a été annulée (arrêt) : fin attendue. Si c'est
                # l'appelant qui a été annulé, on propage.
                if not task.cancelled():
                    raise

    async def recover(self) -> list[int]:
        """Redémarrage : les jobs orphelins **de ce processus** sont marqués en échec.

        Un job dont l'exécution vit dans un autre processus n'est pas orphelin :
        les jobs lancés par la CLI (`CLI_TRIGGERED_BY`) sont ignorés — ils peuvent
        être en cours. Un job actif dont plus personne ne s'occupe (exécuteur
        local mort sans `stop`) reste visible et arrêtable depuis la webui.
        """
        recovered: list[int] = []
        async with self._session_factory() as session:
            rows = (
                (await session.execute(select(Job).where(Job.status.in_(ACTIVE_STATUSES))))
                .scalars()
                .all()
            )
            for row in rows:
                if row.id in self._tasks:
                    continue
                if row.triggered_by == CLI_TRIGGERED_BY:
                    continue
                row.status = "failed"
                row.error = "interrompu (redémarrage de l'application)"
                row.finished_at = utcnow()
                recovered.append(row.id)
            await session.commit()
        return recovered

    # ------------------------------------------------------------- exécution

    def _uses_temporal(self, stage: str, params: dict[str, Any] | None) -> bool:
        return stage == "translate" and bool((params or {}).get("temporal"))

    def _workflow_id(self, job: Job) -> str:
        return str(job.workflow_id or f"book-{job.work_id}")

    def gateway(self, run_id: str) -> LlmGateway:
        if self._gateway_factory is not None:
            return self._gateway_factory(run_id)
        if self._models is None:
            self._models = load_models(self._settings.models_file)
        return build_gateway(
            self._settings,
            self._models,
            self._session_factory,
            run_id=run_id,
            limiter=self._llm_limiter,
        )

    async def _run_local(self, job_id: int) -> None:
        job = await self.get(job_id)
        stage = job.stage
        work_id = job.work_id
        params = dict(job.params or {})
        try:
            await self._update(job_id, status="running", started=True)
            await self._emit(
                work_id, {"kind": "job.started", "job_id": job_id, "stage": stage}
            )
            gate = _Gate(
                self._session_factory,
                job_id,
                work_id,
                self._emit,
                poll_interval=self._poll_interval,
            )
            ctx = StageContext(
                work_id=work_id,
                params=params,
                session_factory=self._session_factory,
                settings=self._settings,
                gateway_factory=self.gateway,
                checkpoint=gate.wait,
                progress=gate.progress,
                job_id=job_id,
                runners=self._runners,
            )
            summary = await self._runners[stage](ctx)
            await self._finish(job_id, "done", result=summary)
            await self._emit(
                work_id,
                {"kind": "job.done", "job_id": job_id, "stage": stage, "result": summary},
            )
        except JobCanceled:
            await self._finish(job_id, "canceled")
            await self._emit(work_id, {"kind": "job.canceled", "job_id": job_id, "stage": stage})
        except asyncio.CancelledError:
            # Arrêt dur (`stop`) : la tâche a été annulée — les requêtes LLM en
            # vol sont abandonnées et l'étape ne repart pas. L'état final est
            # `canceled` (pas `failed` : ce n'est pas une erreur).
            await self._finish(job_id, "canceled")
            await self._emit(work_id, {"kind": "job.canceled", "job_id": job_id, "stage": stage})
            raise
        except Exception as exc:  # noqa: BLE001 — toute erreur d'étape est tracée sur le job
            message = str(exc) or exc.__class__.__name__
            await self._finish(job_id, "failed", error=message)
            await self._emit(
                work_id,
                {"kind": "job.failed", "job_id": job_id, "stage": stage, "error": message},
            )
        finally:
            self._tasks.pop(job_id, None)

    async def _run_temporal(self, job_id: int) -> None:
        job = await self.get(job_id)
        work_id = job.work_id
        stage = job.stage
        if self._temporal is None:
            await self._finish(job_id, "failed", error="pont Temporal non configuré")
            return
        workflow_id = self._workflow_id(job)
        try:
            await self._update(job_id, status="running", started=True, workflow_id=workflow_id)
            await self._emit(
                work_id,
                {
                    "kind": "job.started",
                    "job_id": job_id,
                    "stage": stage,
                    "workflow_id": workflow_id,
                },
            )
            await self._temporal.start(workflow_id, work_id, dict(job.params or {}))
            # Progression du mode durable (W6 fine) : le workflow n'émet pas
            # d'événements `progress` — la boucle relit l'avancement en base et
            # le persiste sur le job (comme la voie locale).
            gate = _Gate(
                self._session_factory,
                job_id,
                work_id,
                self._emit,
                poll_interval=self._poll_interval,
            )
            watcher = asyncio.create_task(self._watch_temporal_progress(gate, work_id))
            try:
                summary = await self._temporal.result(workflow_id)
            finally:
                watcher.cancel()
            await self._finish(job_id, "done", result=summary)
            await self._emit(
                work_id,
                {"kind": "job.done", "job_id": job_id, "stage": stage, "result": summary},
            )
        except Exception as exc:  # noqa: BLE001
            if _is_workflow_cancelled(exc):
                # Arrêt dur : le workflow a été annulé (Temporal annule les
                # activités en cours, donc leurs requêtes LLM).
                await self._finish(job_id, "canceled")
                await self._emit(
                    work_id, {"kind": "job.canceled", "job_id": job_id, "stage": stage}
                )
                return
            message = str(exc) or exc.__class__.__name__
            await self._finish(job_id, "failed", error=message)
            await self._emit(
                work_id,
                {"kind": "job.failed", "job_id": job_id, "stage": stage, "error": message},
            )
        finally:
            self._tasks.pop(job_id, None)

    async def _translated_chapters(self, work_id: str) -> tuple[int, int]:
        """(chapitres finalisés, chapitres total) — relecture de la source de vérité.

        Un chapitre est finalisé quand tous ses segments ont une traduction
        finale (`accepted`/`flagged`) ; échelle de la progression durable.
        """
        async with self._session_factory() as session:
            rows = (
                (
                    await session.execute(
                        select(
                            Chapter.id,
                            func.count(Segment.id),
                            func.count(func.distinct(Translation.segment_id)),
                        )
                        .join(Segment, Segment.chapter_id == Chapter.id)
                        .outerjoin(
                            Translation,
                            and_(
                                Translation.segment_id == Segment.id,
                                Translation.status.in_(("accepted", "flagged")),
                            ),
                        )
                        .where(Chapter.work_id == work_id)
                        .group_by(Chapter.id)
                    )
                )
                .all()
            )
        done = sum(1 for _cid, n, m in rows if int(n) > 0 and int(m) >= int(n))
        return done, len(rows)

    async def _watch_temporal_progress(self, gate: _Gate, work_id: str) -> None:
        """Diffuse la progression de la traduction durable jusqu'à la fin du workflow."""
        try:
            while True:
                await asyncio.sleep(max(self._poll_interval, 0.5))
                done, total = await self._translated_chapters(work_id)
                await gate.progress(
                    {
                        "phase": "traduction",
                        "current": done,
                        "total": total,
                        "message": "via Temporal",
                    }
                )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — la progression ne doit jamais faire échouer le job
            return

    # --------------------------------------------------------------- persistance

    async def _update(
        self,
        job_id: int,
        *,
        status: str,
        started: bool = False,
        finished: bool = False,
        workflow_id: str | None = None,
    ) -> None:
        async with self._session_factory() as session:
            job = await session.get(Job, job_id)
            if job is None:
                return
            job.status = status
            if started:
                job.started_at = utcnow()
            if finished:
                job.finished_at = utcnow()
            if workflow_id is not None:
                job.workflow_id = workflow_id
            await session.commit()

    async def _finish(
        self,
        job_id: int,
        status: str,
        *,
        result: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        async with self._session_factory() as session:
            job = await session.get(Job, job_id)
            if job is None:
                return
            job.status = status
            job.result = result
            job.error = error
            job.finished_at = utcnow()
            await session.commit()

    async def _emit(self, work_id: str, event: dict[str, Any]) -> None:
        event = dict(event)
        event.setdefault("at", datetime.now(UTC).isoformat())
        await self._bus.publish(work_id, event)


class _Gate:
    """Pause coopérative : consulté entre deux unités de travail (D-W3)."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        job_id: int,
        work_id: str,
        emit: Any,
        *,
        poll_interval: float,
    ) -> None:
        self._session_factory = session_factory
        self._job_id = job_id
        self._work_id = work_id
        self._emit = emit
        self._poll_interval = poll_interval
        self.units = 0

    async def _status(self) -> str:
        async with self._session_factory() as session:
            job = await session.get(Job, self._job_id)
            await session.commit()
        return job.status if job is not None else "canceled"

    async def wait(self) -> None:
        while True:
            status = await self._status()
            if status == "canceled":
                raise JobCanceled()
            if status != "paused":
                self.units += 1
                await self._emit(
                    self._work_id,
                    {
                        "kind": "job.progress",
                        "job_id": self._job_id,
                        "unit": self.units,
                    },
                )
                return
            await asyncio.sleep(self._poll_interval)

    async def progress(self, event: dict[str, Any]) -> None:
        """Progression d'une étape : persistée sur le job + diffusée en SSE.

        La colonne `jobs.progress` survit au rechargement de la page (les
        événements SSE sont éphémères) — payload standard :
        `{phase, current, total, message}`.
        """
        payload = dict(event)
        payload.setdefault("kind", "job.progress")
        payload["job_id"] = self._job_id
        async with self._session_factory() as session:
            job = await session.get(Job, self._job_id)
            if job is not None:
                job.progress = {
                    key: payload[key]
                    for key in ("phase", "current", "total", "message")
                    if key in payload
                }
                await session.commit()
        await self._emit(self._work_id, payload)
