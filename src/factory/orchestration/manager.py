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
from factory.llm.client import LlmGateway
from factory.llm.config_store import effective_models, effective_settings
from factory.llm.factory import build_gateway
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

ACTIVE_STATUSES = ("pending", "running", "paused", "stopping")
FINAL_STATUSES = ("done", "failed", "canceled")
STAGES = tuple(REGISTRY.keys())

# Arrêt **demandé** d'un job exécuté par un autre processus : le drapeau est
# persisté, l'exécutant s'y soumet à son prochain point de contrôle. L'état
# reste actif (le verrou est conservé) jusqu'à cette prise d'effet — sinon un
# lancement suivant s'exécuterait en parallèle de l'ancien processus. Un second
# `stop(force=True)` ferme la ligne (processus exécutant mort).
STOPPING_STATUS = "stopping"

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
        self._gateway_factory: GatewayFactory | None = gateway_factory
        # Plafond LLM **partagé** par toutes les passerelles du processus
        # (`llm_max_concurrency` des réglages **effectifs** — base avant `.env`,
        # 0 = illimité) : un sémaphore dérivé par passerelle laisserait chaque
        # job doubler le plafond (parité avec le `llm_limiter` partagé du worker
        # Temporal). Dérivé à la première construction de passerelle puis
        # épinglé pour le processus — la valeur admin est prise en compte, elle
        # ne crée pas un plafond par passerelle. Porte d'affinité (O2) : même
        # plafond, les requêtes d'un même modèle se suivent.
        self._llm_limiter: Limiter | None = None
        self._llm_limiter_ready = False

    @property
    def bus(self) -> EventBus:
        return self._bus

    @property
    def llm_limiter(self) -> Limiter | None:
        """Borne partagée du plafond LLM (None = illimité, ou pas encore dérivée)."""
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

    def _lock_conflicts(self, stage: str, active: list[Job]) -> list[Job]:
        """Jobs actifs qui verrouillent le lancement de `stage` (D-W3).

        Le pipeline complet enchaîne les étapes de production : jamais deux
        exécutions concurrentes d'une même étape sur la même œuvre (double
        coût LLM, écritures concurrentes), ni le pipeline à côté d'une étape
        qu'il va lui-même exécuter.
        """
        conflicts = [job for job in active if job.stage == stage]
        if stage == "pipeline":
            conflicts += [job for job in active if job.stage in PIPELINE_STAGES]
        elif stage in PIPELINE_STAGES:
            conflicts += [job for job in active if job.stage == "pipeline"]
        return conflicts

    async def lock_conflicts_for(self, work_id: str, stage: str) -> list[Job]:
        """Tous les jobs actifs qui verrouillent le lancement de `stage`.

        Source de vérité unique du verrou : l'interface prépare ses dialogues
        ici (et non par des listes dupliquées côté client).
        """
        if stage not in self._runners:
            raise UnknownStage(f"étape inconnue : {stage}")
        active = [job for job in await self.list_jobs(work_id) if job.status in ACTIVE_STATUSES]
        return self._lock_conflicts(stage, active)

    def is_hard_stoppable(self, job_id: int) -> bool:
        """Un job de ce processus est arrêté en dur ; un job externe, coopératif."""
        return job_id in self._tasks

    def _raise_locked(self, stage: str, conflicts: list[Job]) -> None:
        for job in conflicts:
            if job.stage == stage:
                raise InvalidJobState(f"étape `{stage}` déjà en cours (job {job.id})")
        job = conflicts[0]
        if stage == "pipeline":
            raise InvalidJobState(
                f"étape `{job.stage}` déjà en cours (job {job.id}) : "
                "le pipeline complet attend sa fin ou son arrêt"
            )
        raise InvalidJobState(
            f"pipeline complet en cours (job {job.id}) : "
            "attendre sa fin ou l'arrêter"
        )

    async def start(
        self,
        work_id: str,
        stage: str,
        *,
        params: dict[str, Any] | None = None,
        triggered_by: str | None = None,
        stop_active: bool = False,
        stop_job_ids: list[int] | None = None,
    ) -> Job:
        """Lance une étape ; `stop_active` arrête d'abord les jobs conflictuels.

        `stop_active` (opt-in, confirmé par l'interface) : les jobs actifs qui
        verrouillent le lancement sont **arrêtés** (arrêt dur, comme `stop()`) et
        l'étape démarre ensuite — le travail déjà fait et payé est conservé et
        repris (idempotence, invariant 6), seul l'appel LLM en vol est perdu.

        L'arrêt n'est autorisé que sur les jobs **confirmés** (`stop_job_ids`,
        l'ensemble exact des conflits vus par l'opérateur) : un job conflictuel
        apparu entre-temps n'est jamais arrêté sans confirmation — refus explicite
        **avant** tout arrêt, rien n'est arrêté ni lancé. Un job exécuté par un
        autre processus (la CLI) ne peut pas être arrêté en dur : son arrêt est
        coopératif (prochain point de contrôle) et il garde le verrou — même
        refus sans effet de bord.
        """
        if stage not in self._runners:
            raise UnknownStage(f"étape inconnue : {stage}")
        active = [job for job in await self.list_jobs(work_id) if job.status in ACTIVE_STATUSES]
        conflicts = self._lock_conflicts(stage, active)
        if conflicts:
            if not stop_active:
                self._raise_locked(stage, conflicts)
            confirmed = set(stop_job_ids or ())
            if not confirmed:
                raise InvalidJobState(
                    "stop_job_ids requis avec stop_active : confirmez les jobs à arrêter"
                )
            unconfirmed = [job for job in conflicts if job.id not in confirmed]
            if unconfirmed:
                listed = ", ".join(f"{job.id} ({job.stage})" for job in unconfirmed)
                raise InvalidJobState(
                    f"job(s) conflictuel(s) non confirmé(s) : {listed} — "
                    "revalidez l'arrêt et le lancement"
                )
            for job in conflicts:
                if not self.is_hard_stoppable(job.id):
                    raise InvalidJobState(
                        f"job {job.id} ({job.stage}) exécuté par un autre processus : "
                        "son arrêt est coopératif — arrêtez-le et attendez son "
                        "point de contrôle avant de relancer"
                    )
            for job in conflicts:
                try:
                    await self.stop(job.id)
                except InvalidJobState:
                    # Terminé entre l'instantané et son arrêt : rien à arrêter.
                    # On continue — jamais d'arrêt partiel suivi d'un échec.
                    continue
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

    async def stop(self, job_id: int, *, force: bool = False) -> Job:
        """Arrêt **dur** d'une étape : le travail en cours est interrompu.

        La pause est coopérative (aucune unité de travail n'est coupée en plein
        milieu) ; l'arrêt, lui, doit couper le travail : les requêtes LLM en vol
        sont abandonnées et aucune nouvelle n'est lancée.

        - exécuteur local : la tâche d'exécution est annulée (`asyncio`) — la
          coroutine de l'étape, ses unités parallèles et leurs requêtes HTTP en
          vol sont interrompues ;
        - mode durable : le workflow Temporal est annulé — Temporal annule les
          activités en cours, donc leurs requêtes LLM ;
        - job lancé par un autre processus : **arrêt demandé** (`stopping`) —
          l'exécutant s'y soumet à son prochain point de contrôle et pose
          l'état final. Le verrou est conservé jusqu'à cette prise d'effet :
          un lancement suivant s'exécute sinon en parallèle de l'ancien
          processus (écritures concurrentes). Un second arrêt avec `force`
          ferme la ligne immédiatement (processus exécutant mort).

        Le travail déjà validé (chapitres finalisés) est conservé : la reprise
        repart de la première unité non finalisée (idempotence, invariant 6).
        """
        job = await self.get(job_id)
        if job.status == STOPPING_STATUS:
            if not force:
                raise InvalidJobState(
                    f"arrêt déjà demandé (job {job_id}) : effectif à son prochain "
                    "point de contrôle — `force` pour fermer la ligne sans attendre"
                )
            await self._update(job_id, status="canceled", finished=True)
            await self._emit(job.work_id, {"kind": "job.stopped", "job_id": job_id, "stage": job.stage})
            return await self.get(job_id)
        if job.status not in ACTIVE_STATUSES:
            raise InvalidJobState(f"job {job_id} déjà terminé ({job.status})")
        if self._uses_temporal(job.stage, job.params) and self._temporal is not None:
            await self._update(job_id, status="canceled")
            await self._temporal.stop(self._workflow_id(job))
        else:
            task = self._tasks.get(job_id)
            if task is not None:
                await self._update(job_id, status="canceled")
                task.cancel()
                # La tâche pose elle-même l'état final (`canceled` + `finished_at`)
                # — sauf si elle n'a jamais démarré : on ferme alors la ligne.
                await asyncio.sleep(0)
                if task.done():
                    await self._update(job_id, status="canceled", finished=True)
            else:
                # Exécution dans un autre processus (CLI, autre worker) : seul
                # l'exécutant peut confirmer la fin — le verrou reste posé.
                await self._update(job_id, status=STOPPING_STATUS)
        await self._emit(job.work_id, {"kind": "job.stopped", "job_id": job_id, "stage": job.stage})
        return await self.get(job_id)

    async def rerun(
        self,
        job_id: int,
        *,
        force: bool = False,
        triggered_by: str | None = None,
        stop_active: bool = False,
        stop_job_ids: list[int] | None = None,
    ) -> Job:
        job = await self.get(job_id)
        if job.status in ACTIVE_STATUSES:
            raise InvalidJobState(f"job {job_id} encore en cours ({job.status})")
        params = dict(job.params or {})
        if force:
            params["force"] = True
        return await self.start(
            job.work_id,
            job.stage,
            params=params,
            triggered_by=triggered_by,
            stop_active=stop_active,
            stop_job_ids=stop_job_ids,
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

    async def gateway(self, run_id: str) -> LlmGateway:
        """Passerelle du run : config de rôles **résolue à la construction**.

        La config est relue à chaque construction (fin d'activité, §12) : un
        changement d'admin entre deux jobs est pris sans redémarrage ; le run
        garde ensuite sa copie (épinglage de fait, D-M12). Les réglages
        d'application viennent aussi de la base (D-M23 : `app_settings` prime
        sur `.env`).
        """
        if self._gateway_factory is not None:
            return await self._gateway_factory(run_id)
        async with self._session_factory() as session:
            models = await effective_models(session)
            settings = await effective_settings(session, self._settings)
        if not self._llm_limiter_ready:
            # Plafond dérivé des réglages effectifs (base avant `.env`) : la
            # valeur admin s'applique AU plafond partagé, pas par passerelle.
            self._llm_limiter_ready = True
            if settings.llm_max_concurrency > 0:
                self._llm_limiter = ModelAffinityGate(settings.llm_max_concurrency)
        return build_gateway(
            settings,
            models,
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
            async with self._session_factory() as session:
                job_settings = await effective_settings(session, self._settings)
            ctx = StageContext(
                work_id=work_id,
                params=params,
                session_factory=self._session_factory,
                settings=job_settings,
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
            # `stopping` : arrêt demandé par un autre processus — l'exécutant s'y
            # soumet ici, à son point de contrôle, et pose l'état final.
            if status in ("canceled", STOPPING_STATUS):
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
