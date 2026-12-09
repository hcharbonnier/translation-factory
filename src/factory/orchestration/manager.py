"""Job manager (D-W3): launch, pause, resume, stop, relaunch.

- Cooperative pause (local executor): the flag persisted on the `jobs` row
  is consulted between two work units -- never in the middle of a unit;
- Resume: the stage resumes at the next unfinished unit, the pipelines'
  idempotency keys guaranteeing zero duplicates;
- Relaunch: new `jobs` row (append-only, invariant 9) on the same stage;
- Durable translation: BookWorkflow signals via `TemporalBridge`.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import and_, func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.config import Settings, get_settings
from factory.db.orm import Chapter, Job, Segment, Translation, Work, utcnow
from factory.llm.affinity import Limiter, ModelAffinityGate
from factory.llm.client import LlmGateway
from factory.llm.config_store import effective_models, effective_settings
from factory.llm.factory import build_gateway
from factory.llm.model_switches import collect_model_switches
from factory.llm.rate_limit import RateLimitRegistry
from factory.orchestration import guards
from factory.orchestration.errors import JobCanceled
from factory.orchestration.events import EventBus
from factory.orchestration.progress import counter, progress_event
from factory.orchestration.stages import (
    REGISTRY,
    GatewayFactory,
    StageContext,
    StageRunner,
    pipeline_plan,
    pipeline_stage_skip_reason,
)
from factory.orchestration.temporal import TemporalBridge

ACTIVE_STATUSES = ("pending", "running", "paused", "stopping")
FINAL_STATUSES = ("done", "failed", "canceled")
STAGES = tuple(REGISTRY.keys())

logger = logging.getLogger(__name__)

# Stage dependencies (BF-05): symmetric closure of **incompatibilities**.
# Everything not declared compatible is incompatible -- two concurrent
# executions on the same work are therefore refused by default (double
# executions, bible being modified during a translation, export of a
# partially translated state). Since G-1, `audit` is no longer read-only
# (its closed loop invalidates and re-translates segments): it is locked
# like the other production stages. An unknown stage is treated as
# incompatible with everything.
#
# **Single-set derived** matrix: no literal copy per stage --
# a partial edit of the copies would create an asymmetric lock (one direction
# accepted, the reverse refused). A future genuinely safe pair declares itself as
# a literal exception, **in both directions** (the lock is read from the entry
# of the launched stage only).
_ALL_STAGES: frozenset[str] = frozenset(STAGES)
STAGE_CONFLICTS: dict[str, frozenset[str]] = {stage: _ALL_STAGES for stage in STAGES}

# **Requested** stop of a job executed by another process: the flag is
# persisted, the executor submits to it at its next checkpoint. The state
# remains active (the lock is kept) until it takes effect -- otherwise a
# following launch would run in parallel with the old process. A second
# `stop(force=True)` closes the row (executing process dead).
STOPPING_STATUS = "stopping"

# Origin of a job executed **outside** this process (the CLI). A job launched by the
# CLI lives in the CLI process and may be running: `recover()` does not claim
# it -- marking it failed would look like a stop and reopen the
# "stage already running" lock (double execution). A dead CLI job remains visible and
# **stoppable** from the webui (`/jobs/{id}/stop`, persisted flag taken into
# account at the next checkpoint of the CLI process).
CLI_TRIGGERED_BY = "cli"

# Sequence coordinator: the `pipeline` row remains an ordinary visible job,
# but it no longer executes the stages in-process -- it creates them one by one
# as ordinary jobs (same `jobs` rows, same progress, same SSE).
# The marker in `jobs.params` distinguishes a coordinator from an old
# `pipeline` job (before the sequence) without a new column or migration.
SEQUENCE_STAGE = "pipeline"
SEQUENCE_MARKER = "__sequence__"


class JobError(Exception):
    pass


class UnknownStage(JobError):
    pass


class InvalidJobState(JobError):
    pass


def _is_workflow_cancelled(exc: BaseException) -> bool:
    """The Temporal workflow was cancelled (operator stop) -- not an error.

    `temporalio.exceptions.CancelledError` is raised by `WorkflowHandle.result()`
    when the workflow was cancelled; the import is local so as not to load the
    Temporal SDK in paths that do not use it.
    """
    from temporalio.exceptions import CancelledError as TemporalCancelledError

    return isinstance(exc, TemporalCancelledError)


# `JobCanceled` is imported from `factory.orchestration.errors` (re-exported
# here for compatibility): the phase pipelines recognize it without an import
# cycle -- a cancellation is never a chapter failure.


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
        # LLM ceiling **shared** by all gateways of the process
        # (`llm_max_concurrency` of the **effective** settings -- DB before `.env`,
        # 0 = unlimited): a semaphore derived per gateway would let each
        # job double the ceiling (parity with the worker's shared `llm_limiter`
        # Temporal). Derived on the first gateway construction then
        # pinned for the process -- the admin value is taken into account, it
        # does not create a ceiling per gateway. Affinity gate (O2): same
        # ceiling, requests for the same model follow each other.
        self._llm_limiter: Limiter | None = None
        self._llm_limiter_ready = False
        # LLM emission rate (calls/s, per backend): a single registry for
        # all gateways of the process, like `_llm_limiter`. **Process-local**
        # scope (no distributed limiter); the Temporal worker has
        # its own registry, shared between its activities.
        self._rate_limiters = RateLimitRegistry()
        # Current child of a sequence (coordinator id -> job id): bounds the
        # pause/stop proxy and avoids waiting for a job that is not its own.
        self._sequence_children: dict[int, int] = {}

    @staticmethod
    def _is_sequence_job(job: Job) -> bool:
        """Sequence coordinator (`pipeline` created by `start_sequence`)."""
        return job.stage == SEQUENCE_STAGE and bool(
            (job.params or {}).get(SEQUENCE_MARKER)
        )

    @property
    def bus(self) -> EventBus:
        return self._bus

    @property
    def llm_limiter(self) -> Limiter | None:
        """Shared bound of the LLM ceiling (None = unlimited, or not yet derived)."""
        return self._llm_limiter

    @property
    def rate_limiters(self) -> RateLimitRegistry:
        """Rate registry shared by the gateways of the process."""
        return self._rate_limiters

    @property
    def settings(self) -> Settings:
        return self._settings

    @property
    def temporal(self) -> TemporalBridge | None:
        """Configured Temporal bridge (None = local execution) -- system health."""
        return self._temporal

    # ------------------------------------------------------------------- state

    async def get(self, job_id: int) -> Job:
        async with self._session_factory() as session:
            job = await session.get(Job, job_id)
            # Explicit commit even on read: a close without commit would do
            # an implicit rollback -- destructive when sessions share a
            # connection (SQLite StaticPool in tests) and another request has
            # writes in progress.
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

    def _lock_conflicts(
        self, stage: str, active: list[Job], *, ignore_job_id: int | None = None
    ) -> list[Job]:
        """Active jobs that lock the launch of `stage` (BF-05).

        Dependency matrix `STAGE_CONFLICTS`: a stage incompatible with
        `stage` (or unknown) locks it. Since G-1, `audit` is no longer
        read-only: it writes translations (closed loop), so it is
        locked like `translate`.

        `ignore_job_id` is **exactly** the sequence coordinator that creates
        its own child: that single job is ignored, never a stage or another
        job. A manual launch ignores nothing and is therefore still refused during a
        sequence; a second coordinator is still refused (`pipeline` conflict).
        """
        conflicts: list[Job] = []
        for job in active:
            if ignore_job_id is not None and job.id == ignore_job_id:
                continue
            incompatible = STAGE_CONFLICTS.get(stage)
            if incompatible is None or job.stage not in STAGE_CONFLICTS:
                # Unknown stage on either side: by default, conflict.
                conflicts.append(job)
            elif job.stage in incompatible:
                conflicts.append(job)
        return conflicts

    async def lock_conflicts_for(self, work_id: str, stage: str) -> list[Job]:
        """All active jobs that lock the launch of `stage`.

        Single source of truth for the lock: the interface prepares its dialogs
        here (and not through duplicated lists on the client side).
        """
        if stage not in self._runners:
            raise UnknownStage(f"étape inconnue : {stage}")
        active = [job for job in await self.list_jobs(work_id) if job.status in ACTIVE_STATUSES]
        return self._lock_conflicts(stage, active)

    def is_hard_stoppable(self, job_id: int) -> bool:
        """A job of this process is hard-stopped; an external job is cooperative."""
        return job_id in self._tasks

    def _raise_locked(self, stage: str, conflicts: list[Job]) -> None:
        for job in conflicts:
            if job.stage == stage:
                raise InvalidJobState(f"étape `{stage}` déjà en cours (job {job.id})")
        job = conflicts[0]
        raise InvalidJobState(
            f"étape `{job.stage}` déjà en cours (job {job.id}) : "
            f"elle est incompatible avec `{stage}` sur cette œuvre — attendre sa fin "
            "ou l'arrêter"
        )

    async def ensure_launch_allowed(
        self,
        session: AsyncSession,
        work_id: str,
        stage: str,
        *,
        ignore_job_id: int | None = None,
    ) -> None:
        """Centralized execution guard (BF-06): archiving, budget, active jobs.

        Applied by `start()` **and** by any entry point that writes
        translations outside a job (review, direct exports): the same
        rules whatever button is used in the UI. `ignore_job_id` is used
        only by the sequence coordinator to let its child through.
        """
        work_row = await session.get(Work, work_id)
        if work_row is None:
            raise JobError(f"œuvre introuvable : {work_id}")
        if work_row.archived_at is not None:
            raise InvalidJobState(
                f"œuvre archivée : aucune étape sur `{work_id}` (ré-importer pour relancer)"
            )
        if stage in guards.LLM_STAGES:
            budget_state, _ = await guards.operator_state(session)
            if budget_state != "running":
                raise InvalidJobState(
                    f"budget en état `{budget_state}` : reprendre le budget avant de lancer"
                )
        active_rows = (
            (
                await session.execute(
                    select(Job).where(
                        Job.work_id == work_id, Job.status.in_(ACTIVE_STATUSES)
                    )
                )
            )
            .scalars()
            .all()
        )
        conflicts = self._lock_conflicts(stage, list(active_rows), ignore_job_id=ignore_job_id)
        if conflicts:
            self._raise_locked(stage, conflicts)

    async def _create_job_locked(
        self,
        work_id: str,
        stage: str,
        params: dict[str, Any] | None,
        triggered_by: str | None,
        *,
        parent_job_id: int | None = None,
    ) -> int:
        """Create the job in the atomic critical section (BF-05).

        The row lock on `works` (`job_lock_seq` incremented) is taken
        **before** any read of active jobs, in the same transaction as
        the insert: two processes creating a job for the same work are
        serialized by the database, the second sees the first's job and has its own
        refused -- never two concurrent executions, even between
        managers or distinct processes sharing the database.

        `parent_job_id` (sequence) is the **only** job ignored in the conflict
        check: its own coordinator. Any other active job -- and any
        manual launch -- keeps the normal rules.
        """
        async with self._session_factory() as session:
            locked = cast(
                "CursorResult[Any]",
                await session.execute(
                    update(Work)
                    .where(Work.id == work_id)
                    .values(job_lock_seq=Work.job_lock_seq + 1)
                ),
            )
            if locked.rowcount:
                work_row = await session.get(Work, work_id)
                if work_row is not None and work_row.archived_at is not None:
                    raise InvalidJobState(
                        f"œuvre archivée : aucune étape sur `{work_id}` "
                        "(ré-importer pour relancer)"
                    )
                if stage in guards.LLM_STAGES:
                    budget_state, _ = await guards.operator_state(session)
                    if budget_state != "running":
                        raise InvalidJobState(
                            f"budget en état `{budget_state}` : "
                            "reprendre le budget avant de lancer"
                        )
            # Work absent: nothing to lock -- the job is still created
            # so that the failure is traced by the job itself (CLI behavior).
            # Conflicts, however, remain checked before insertion (BF-05).
            active = (
                (await session.execute(
                    select(Job).where(Job.work_id == work_id, Job.status.in_(ACTIVE_STATUSES))
                ))
                .scalars()
                .all()
            )
            # The parent id is **internal**: it must designate the sequence coordinator
            # of this work. A caller cannot use it to
            # bypass a conflict with another job.
            if parent_job_id is not None:
                parent = await session.get(Job, parent_job_id)
                if (
                    parent is None
                    or parent.work_id != work_id
                    or parent.stage != SEQUENCE_STAGE
                    or not self._is_sequence_job(parent)
                ):
                    raise InvalidJobState(
                        "parent_job_id doit désigner le coordinateur de séquence "
                        f"de l'œuvre `{work_id}`"
                    )
            conflicts = self._lock_conflicts(stage, list(active), ignore_job_id=parent_job_id)
            if conflicts:
                self._raise_locked(stage, conflicts)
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
            return job.id

    async def _stop_active_conflicts(
        self,
        work_id: str,
        stage: str,
        stop_job_ids: list[int] | None,
    ) -> None:
        """Stop the **confirmed** conflicting jobs before a launch (BF-05).

        Taking control happens outside the lock (it stops jobs --
        several transactions); creation then rechecks conflicts
        in its own critical section.
        """
        active = [job for job in await self.list_jobs(work_id) if job.status in ACTIVE_STATUSES]
        conflicts = self._lock_conflicts(stage, active)
        if not conflicts:
            return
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
                # Finished between the snapshot and its stop: nothing to stop.
                # Continue -- never a partial stop followed by a failure.
                continue

    async def start(
        self,
        work_id: str,
        stage: str,
        *,
        params: dict[str, Any] | None = None,
        triggered_by: str | None = None,
        stop_active: bool = False,
        stop_job_ids: list[int] | None = None,
        parent_job_id: int | None = None,
    ) -> Job:
        """Launch a stage; `stop_active` first stops the conflicting jobs.

        The `pipeline` stage is **the sequence coordinator**: it routes to
        `start_sequence` (no in-process execution, the API and the CLI
        share the same behavior). Ordinary stages remain ordinary jobs.

        `stop_active` (opt-in, confirmed by the interface): the active jobs that
        lock the launch are **stopped** (hard stop, like `stop()`) and
        the stage then starts -- the work already done and paid for is kept and
        resumed (idempotency, invariant 6), only the in-flight LLM call is lost.

        The stop is only allowed on **confirmed** jobs (`stop_job_ids`,
        the exact set of conflicts seen by the operator): a conflicting job
        that appeared in the meantime is never stopped without confirmation -- explicit refusal
        **before** any stop, nothing is stopped or launched. A job executed by another
        process (the CLI) cannot be hard-stopped: its stop is
        cooperative (next checkpoint) and it keeps the lock -- same
        refusal without side effect.

        `parent_job_id` is reserved for the sequence coordinator that creates its
        own child: that single job is ignored in the conflict check.
        A manual launch ignores nothing.

        Job creation goes through `_create_job_locked`: check of the guards
        (archiving, budget) and of conflicts **in the same transaction** as
        the insert (BF-05/BF-06).
        """
        if stage == SEQUENCE_STAGE:
            return await self.start_sequence(
                work_id,
                params=params,
                triggered_by=triggered_by,
                stop_active=stop_active,
                stop_job_ids=stop_job_ids,
            )
        if stage not in self._runners:
            raise UnknownStage(f"étape inconnue : {stage}")
        if stop_active:
            await self._stop_active_conflicts(work_id, stage, stop_job_ids)
        job_id = await self._create_job_locked(
            work_id, stage, params, triggered_by, parent_job_id=parent_job_id
        )
        job = await self.get(job_id)
        self._launch(job)
        await self._emit(work_id, {"kind": "job.created", "job_id": job_id, "stage": stage})
        return await self.get(job_id)

    async def start_sequence(
        self,
        work_id: str,
        *,
        params: dict[str, Any] | None = None,
        triggered_by: str | None = None,
        stop_active: bool = False,
        stop_job_ids: list[int] | None = None,
    ) -> Job:
        """Launch the pipeline as a **sequence of ordinary jobs**.

        The coordinator (`jobs.stage = 'pipeline'`, sequence marker) is
        created atomically: at most one active sequence per work (the `pipeline`
        conflict applies). It then creates, **one stage at a time**, an ordinary job
        via `start(..., parent_job_id=coordinator)` with the nested
        parameters of that stage. Each child is visible and
        progresses like a manual launch; the sequence waits for its final state
        (`done`/`failed`/`canceled`) before the next stage. It never launches
        two stages in parallel.

        Skips are **identical** to the former `run_pipeline_stage`: plan
        recomputed from the DB and `pipeline_stage_skip_reason` evaluated just
        before each stage. A failure/stop of a child stops the sequence and
        marks the coordinator `failed`/`canceled` with the faulty stage.

        `translate` is an ordinary job: `temporal` is **accepted** there (the
        coordinator simply waits for its final `jobs` row), instead of the
        refusal of the former in-process chain.
        """
        if stop_active:
            await self._stop_active_conflicts(work_id, SEQUENCE_STAGE, stop_job_ids)
        coordinator_params = dict(params or {})
        coordinator_params[SEQUENCE_MARKER] = True
        job_id = await self._create_job_locked(
            work_id, SEQUENCE_STAGE, coordinator_params, triggered_by
        )
        task = asyncio.create_task(self._run_sequence(job_id))
        self._tasks[job_id] = task
        await self._emit(
            work_id, {"kind": "job.created", "job_id": job_id, "stage": SEQUENCE_STAGE}
        )
        return await self.get(job_id)

    async def pause(self, job_id: int) -> Job:
        job = await self.get(job_id)
        if self._is_sequence_job(job):
            # The coordinator does not work: the pause is carried by the coordinator
            # state (no next stage starts) and relayed to the
            # current child, which stops at its next checkpoint.
            await self._transition_status(job_id, "paused", expected=("running",))
            child_id = await self._sequence_current_child(job_id)
            if child_id is not None:
                await self._pause_sequence_child(child_id)
                # A concurrent resume may have put the coordinator back
                # `running` in the meantime: do not leave the child paused
                # behind an active coordinator.
                if (await self.get(job_id)).status == "running":
                    with contextlib.suppress(InvalidJobState):
                        await self.resume(child_id)
            await self._emit(
                job.work_id, {"kind": "job.paused", "job_id": job_id, "stage": job.stage}
            )
            return await self.get(job_id)
        # Conditional transition: if `done` was committed between the read and
        # this request, the pause fails instead of reopening a finished job. In
        # the other direction, `_finish_done` can no longer overwrite this `paused` (BF-07).
        # `pending` is accepted: a pause requested before the executor starts
        # prevents that start (see `_mark_running`).
        job = await self._transition_status(job_id, "paused", expected=("pending", "running"))
        if (
            self._uses_temporal(job.stage, job.params)
            and self._temporal is not None
            and job.workflow_id is not None
        ):
            await self._temporal.pause(self._workflow_id(job))
        # Otherwise the workflow was never launched: the pause blocks its departure.
        await self._emit(job.work_id, {"kind": "job.paused", "job_id": job_id, "stage": job.stage})
        return await self.get(job_id)

    async def resume(self, job_id: int) -> Job:
        job = await self.get(job_id)
        if self._is_sequence_job(job):
            # A paused sequence keeps its task alive (it waits between
            # two stages or on the current child): the resume first restarts
            # the child, then the coordinator continues.
            if job_id not in self._tasks:
                raise InvalidJobState(
                    "séquence interrompue (aucune tâche active) : relancer le pipeline"
                )
            await self._transition_status(job_id, "running", expected=("paused",))
            child_id = await self._sequence_current_child(job_id)
            if child_id is not None:
                with contextlib.suppress(InvalidJobState):
                    await self.resume(child_id)
                # A concurrent pause may have put the coordinator back
                # `paused`: the child must follow, not run alone.
                if (await self.get(job_id)).status == "paused":
                    await self._pause_sequence_child(child_id)
            await self._emit(
                job.work_id, {"kind": "job.resumed", "job_id": job_id, "stage": job.stage}
            )
            return await self.get(job_id)
        # Only one resumer can cross `paused -> running`: two concurrent
        # requests must never launch two local tasks.
        job = await self._transition_status(job_id, "running", expected=("paused",))
        if self._uses_temporal(job.stage, job.params) and self._temporal is not None:
            stashed = await self._clear_completed_result(job_id)
            if stashed is not None:
                # Workflow finished during the pause: set `done` without
                # restarting it (a `start` on the same workflow would fail).
                finished = await self._finish_done(job_id, stashed)
                if finished is None:
                    # A concurrent pause/cancel won: put the
                    # report back for the next resume.
                    await self._stash_completed_result(job_id, stashed)
                    return await self.get(job_id)
                await self._emit(
                    job.work_id,
                    {
                        "kind": "job.done",
                        "job_id": job_id,
                        "stage": job.stage,
                        "result": stashed,
                    },
                )
                return await self.get(job_id)
            if job.workflow_id is None:
                # Workflow never launched (pause before `start`): restart the
                # watch if none remains. A still-alive watch
                # will observe the `running` state through its own retry.
                if job_id not in self._tasks:
                    task = asyncio.create_task(self._run_temporal(job_id))
                    self._tasks[job_id] = task
            elif job_id in self._tasks:
                await self._temporal.resume(self._workflow_id(job))
            else:
                # Workflow launched but no watch: wait for its result
                # without restarting an already started workflow.
                task = asyncio.create_task(
                    self._run_temporal(job_id, start_workflow=False)
                )
                self._tasks[job_id] = task
        elif job_id not in self._tasks:
            # The stage finished during the pause (end of the last unit,
            # BF-07): the resume restarts the stage -- idempotent, it redoes
            # no already finalized unit and sets `done`.
            self._launch_local(job_id)
        await self._emit(job.work_id, {"kind": "job.resumed", "job_id": job_id, "stage": job.stage})
        return await self.get(job_id)

    async def stop(self, job_id: int, *, force: bool = False) -> Job:
        """**Hard** stop of a stage: the work in progress is interrupted.

        Pause is cooperative (no work unit is cut mid-way);
        stop, however, must cut the work: in-flight LLM requests
        are abandoned and no new one is started.

        - local executor: the execution task is cancelled (`asyncio`) -- the
          stage coroutine, its parallel units and their in-flight HTTP requests
          are interrupted;
        - durable mode: the Temporal workflow is cancelled -- Temporal cancels the
          running activities, hence their LLM requests;
        - job launched by another process: **stop requested** (`stopping`) --
          the executor submits to it at its next checkpoint and sets
          the final state. The lock is kept until it takes effect:
          a following launch would otherwise run in parallel with the old
          process (concurrent writes). A second stop with `force`
          closes the row immediately (executing process dead).

        Already validated work (finalized chapters) is kept: the resume
        restarts from the first unfinished unit (idempotency, invariant 6).
        """
        job = await self.get(job_id)
        if self._is_sequence_job(job):
            return await self._stop_sequence(job, force=force)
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
            # Cancel also the local watch task: it prevents a
            # `temporal.start` still pending from resurrecting the row.
            task = self._tasks.get(job_id)
            if task is not None and not task.done():
                task.cancel()
            await self._temporal.stop(self._workflow_id(job))
        else:
            task = self._tasks.get(job_id)
            if task is not None:
                await self._update(job_id, status="canceled")
                task.cancel()
                # The task sets the final state itself (`canceled` + `finished_at`)
                # -- unless it never started: the row is then closed.
                await asyncio.sleep(0)
                if task.done():
                    await self._update(job_id, status="canceled", finished=True)
            else:
                if job.triggered_by != CLI_TRIGGERED_BY:
                    # No local task for a job of this process: the stage is
                    # already out of execution (pause at end of stage, BF-07) -- direct
                    # closure, nobody would take over to confirm.
                    await self._update(job_id, status="canceled", finished=True)
                else:
                    # Execution in another process (CLI): only the executor
                    # can confirm the end -- the lock remains held.
                    await self._update(job_id, status=STOPPING_STATUS)
        await self._emit(job.work_id, {"kind": "job.stopped", "job_id": job_id, "stage": job.stage})
        return await self.get(job_id)

    # -------------------------------------------------------- pipeline sequence

    async def _sequence_current_child(self, coordinator_id: int) -> int | None:
        """Current child of the sequence (memory, then persisted fallback)."""
        child = self._sequence_children.get(coordinator_id)
        if child is not None:
            return child
        job = await self.get(coordinator_id)
        seq = (job.progress or {}).get("sequence") or {}
        raw = seq.get("current_child")
        if raw is None:
            return None
        try:
            return int(raw)
        except (TypeError, ValueError):
            return None

    async def _pause_sequence_child(self, child_id: int) -> None:
        """Pause the current child, including if it has not started yet.

        `pause` accepts `pending`: the executor does not start (or does not launch
        its workflow) as long as the row remains `paused`. A race with a
        concurrent resume is caught by the state checks of
        `_run_local`/`_run_temporal`.
        """
        with contextlib.suppress(InvalidJobState):
            await self.pause(child_id)

    async def _stop_sequence(self, job: Job, *, force: bool) -> Job:
        """Stop of a sequence: stop the current child, forbid the next one.

        The coordinator task is **not** cancelled: it observes the `canceled`
        state at its next wait point and stops. A `start()` in
        progress thus buys its child then checks the coordinator state and stops it
        immediately -- never an orphan child.
        """
        coordinator_id = job.id
        if job.status == STOPPING_STATUS:
            if not force:
                raise InvalidJobState(
                    f"arrêt déjà demandé (job {coordinator_id}) : effectif à son prochain "
                    "point de contrôle — `force` pour fermer la ligne sans attendre"
                )
            await self._update(coordinator_id, status="canceled", finished=True)
            await self._emit(
                job.work_id,
                {"kind": "job.stopped", "job_id": coordinator_id, "stage": SEQUENCE_STAGE},
            )
            return await self.get(coordinator_id)
        if job.status not in ACTIVE_STATUSES:
            raise InvalidJobState(f"job {coordinator_id} déjà terminé ({job.status})")
        # 1) Close the coordinator **first**, conditionally: the sequence
        #    task can no longer start the next stage and a concurrent `done`
        #    is never overwritten as `canceled`.
        canceled = await self._cancel_sequence(coordinator_id)
        if not canceled:
            current = await self.get(coordinator_id)
            if current.status in FINAL_STATUSES:
                raise InvalidJobState(
                    f"job {coordinator_id} déjà terminé ({current.status})"
                )
        # 2) Stop the current child on a best-effort basis: a stop failure must not
        #    prevent the coordinator from being closed, but the child must not
        #    remain active (fallback closure + cancellation of the local task).
        child_id = await self._sequence_current_child(coordinator_id)
        if child_id is not None:
            await self._stop_sequence_child(coordinator_id, child_id, force=force)
        await self._emit(
            job.work_id,
            {"kind": "job.stopped", "job_id": coordinator_id, "stage": SEQUENCE_STAGE},
        )
        return await self.get(coordinator_id)

    async def _cancel_sequence(self, coordinator_id: int) -> bool:
        """Close an active coordinator as `canceled` (atomic transition)."""
        async with self._session_factory() as session:
            changed = cast(
                "CursorResult[Any]",
                await session.execute(
                    update(Job)
                    .where(
                        Job.id == coordinator_id,
                        Job.status.in_(ACTIVE_STATUSES),
                    )
                    .values(status="canceled", finished_at=utcnow())
                ),
            )
            await session.commit()
        return changed.rowcount == 1

    async def _stop_sequence_child(
        self, coordinator_id: int, child_id: int, *, force: bool
    ) -> None:
        """Best-effort stop of the current child, without blocking the closure."""
        try:
            await self.stop(child_id, force=force)
            return
        except InvalidJobState:
            return
        except Exception as exc:  # noqa: BLE001 -- the stop must not mask the state
            logger.warning(
                "séquence %s : arrêt de l'enfant %s impossible : %s: %s",
                coordinator_id,
                child_id,
                type(exc).__name__,
                str(exc)[:200],
            )
        # Fallback closure: the child row must not remain active.
        with contextlib.suppress(Exception):
            current = await self.get(child_id)
            if current.status in ACTIVE_STATUSES:
                await self._update(child_id, status="canceled", finished=True)
        task = self._tasks.get(child_id)
        if task is not None and not task.done():
            task.cancel()

    async def _begin_sequence(self, coordinator_id: int) -> bool:
        """Move the coordinator `pending -> running` (atomic transition)."""
        return await self._mark_running(coordinator_id, allowed=("pending",))

    async def _mark_running(
        self, job_id: int, *, allowed: tuple[str, ...] = ("pending", "running")
    ) -> bool:
        """Move a job to `running` only if it is still in `allowed`.

        The race with `pause`/`stop` is decided by the database: a job already
        `paused`/`canceled`/`stopping` cannot be "resurrected" by the
        start of its executor (nor by a `_run_temporal` about to launch
        a workflow). `started_at` is set only once (resume included).
        """
        async with self._session_factory() as session:
            changed = cast(
                "CursorResult[Any]",
                await session.execute(
                    update(Job)
                    .where(Job.id == job_id, Job.status.in_(allowed))
                    .values(
                        status="running",
                        started_at=func.coalesce(Job.started_at, utcnow()),
                    )
                ),
            )
            await session.commit()
        return changed.rowcount == 1

    async def _await_sequence_running(self, coordinator_id: int) -> str:
        """Wait for a pause to end; return the current state (`running` = continue)."""
        while True:
            job = await self.get(coordinator_id)
            if job.status == "paused":
                await asyncio.sleep(self._poll_interval)
                continue
            return job.status

    async def _sequence_settings(self) -> Settings:
        async with self._session_factory() as session:
            settings = cast(Settings, await effective_settings(session, self._settings))
            await session.commit()
        return settings

    async def _write_sequence_progress(
        self,
        coordinator_id: int,
        *,
        stages: list[str],
        index: int,
        completed: list[str],
        skipped: list[str],
        children: dict[str, int],
        current_stage: str | None = None,
        current_child: int | None = None,
        message: str = "",
    ) -> None:
        """Persist the sequence progress (survives reload).

        Persistence is **best-effort**: a progress indicator must
        never make the sequence fail (same contract as `_Gate.progress`).
        """
        try:
            async with self._session_factory() as session:
                job = await session.get(Job, coordinator_id)
                if job is None:
                    return
                progress = dict(job.progress or {})
                progress["sequence"] = {
                    "stages": list(stages),
                    "index": index,
                    "total": len(stages),
                    "current_stage": current_stage,
                    "current_child": current_child,
                    "completed": list(completed),
                    "skipped": list(skipped),
                    "children": dict(children),
                }
                progress["phase"] = "sequence"
                progress["current"] = index
                progress["total"] = len(stages)
                if message:
                    progress["message"] = message
                job.progress = progress
                await session.commit()
        except Exception as exc:  # noqa: BLE001 -- non-blocking progress
            logger.warning(
                "séquence %s : écriture de progression échouée : %s: %s",
                coordinator_id,
                type(exc).__name__,
                str(exc)[:200],
            )

    async def _wait_child_final(self, child_id: int) -> Job:
        """Wait for the child's final state (local or durable task)."""
        missing_polls = 0
        while True:
            job = await self.get(child_id)
            if job.status in FINAL_STATUSES:
                return job
            if child_id in self._tasks:
                missing_polls = 0
                await self.wait(child_id)
                continue
            # No local task: a paused child waits for a resume (we
            # wait without consuming CPU); a `running` child without a task
            # is a lost execution -- no point blocking the sequence.
            if job.status == "paused":
                await asyncio.sleep(self._poll_interval)
                continue
            missing_polls += 1
            if missing_polls >= 20:
                raise RuntimeError(
                    f"tâche de l'enfant {child_id} perdue (état {job.status})"
                )
            await asyncio.sleep(self._poll_interval)

    async def _run_sequence(self, coordinator_id: int) -> None:
        """Execute the sequence: one ordinary job per stage, strictly in series.

        The plan of candidate stages is frozen at start (ingestion is
        included only for an empty work), but the **skip reason** of each
        stage is recomputed from the DB just before its launch -- the
        audit/export inputs depend on the translation that just ran.
        """
        job = await self.get(coordinator_id)
        work_id = job.work_id
        triggered_by = job.triggered_by
        params = dict(job.params or {})
        params.pop(SEQUENCE_MARKER, None)
        stages: list[str] = []
        executed: list[str] = []
        skipped: list[str] = []
        children: dict[str, int] = {}
        results: dict[str, dict[str, Any]] = {}
        model_switches = 0
        model_drift: list[Any] = []
        index = 0
        try:
            plan = await pipeline_plan(self._session_factory, work_id, params)
            stages = list(plan.stages)
            skipped = list(plan.skipped)
            total = len(stages)
            if not await self._begin_sequence(coordinator_id):
                return
            await self._emit(
                work_id,
                {
                    "kind": "job.started",
                    "job_id": coordinator_id,
                    "stage": SEQUENCE_STAGE,
                },
            )
            missing = [stage for stage in stages if stage not in self._runners]
            if missing:
                raise ValueError(
                    f"étape(s) indisponible(s) dans le pipeline : {', '.join(missing)}"
                )
            settings = await self._sequence_settings()
            await self._write_sequence_progress(
                coordinator_id,
                stages=stages,
                index=index,
                completed=executed,
                skipped=skipped,
                children=children,
            )
            while index < total:
                status = await self._await_sequence_running(coordinator_id)
                if status != "running":
                    return
                stage = stages[index]
                # Plan recomputed **at the stage**: chapters, freeze manifest,
                # pending translation/seam, audit/export fingerprints.
                fresh = await pipeline_plan(self._session_factory, work_id, params)
                reason = await pipeline_stage_skip_reason(
                    fresh, self._session_factory, stage, settings=settings
                )
                if reason is not None:
                    skipped.append(stage)
                    index += 1
                    await self._write_sequence_progress(
                        coordinator_id,
                        stages=stages,
                        index=index,
                        completed=executed,
                        skipped=skipped,
                        children=children,
                        message=f"{stage} sautée — {reason}",
                    )
                    await self._emit(
                        work_id,
                        {
                            "kind": "job.progress",
                            "job_id": coordinator_id,
                            "stage": SEQUENCE_STAGE,
                            "message": f"{stage} sautée — {reason}",
                        },
                    )
                    continue
                child = await self.start(
                    work_id,
                    stage,
                    params=fresh.stage_params(stage),
                    triggered_by=triggered_by,
                    parent_job_id=coordinator_id,
                )
                self._sequence_children[coordinator_id] = child.id
                await self._write_sequence_progress(
                    coordinator_id,
                    stages=stages,
                    index=index,
                    completed=executed,
                    skipped=skipped,
                    children=children,
                    current_stage=stage,
                    current_child=child.id,
                    message=f"{stage} en cours",
                )
                # Pause/stop race with child creation: the coordinator
                # state may have changed during `start()`. We stop or
                # pause **the child that was just created**.
                coordinator = await self.get(coordinator_id)
                if coordinator.status in ("canceled", STOPPING_STATUS):
                    await self._stop_sequence_child(coordinator_id, child.id, force=True)
                    return
                if coordinator.status == "paused":
                    await self._pause_sequence_child(child.id)
                    # A concurrent resume may have put the coordinator back
                    # `running`: the child must not remain paused.
                    if (await self.get(coordinator_id)).status == "running":
                        with contextlib.suppress(InvalidJobState):
                            await self.resume(child.id)
                final_child = await self._wait_child_final(child.id)
                self._sequence_children.pop(coordinator_id, None)
                if final_child.status == "done":
                    executed.append(stage)
                    children[stage] = final_child.id
                    results[stage] = {"job_id": final_child.id, "status": "done"}
                    child_result = final_child.result or {}
                    with contextlib.suppress(TypeError, ValueError):
                        model_switches += int(
                            child_result.get("model_switches") or 0
                        )
                    drift = child_result.get("model_drift")
                    if isinstance(drift, list):
                        model_drift.extend(drift)
                    index += 1
                    await self._write_sequence_progress(
                        coordinator_id,
                        stages=stages,
                        index=index,
                        completed=executed,
                        skipped=skipped,
                        children=children,
                        message=f"{stage} terminée",
                    )
                    continue
                current = await self.get(coordinator_id)
                if current.status in ("canceled", STOPPING_STATUS):
                    return
                if final_child.status == "failed":
                    message = f"pipeline interrompu à l'étape `{stage}` : " + (
                        final_child.error or "échec inconnu"
                    )
                    await self._finish(coordinator_id, "failed", error=message)
                    await self._emit(
                        work_id,
                        {
                            "kind": "job.failed",
                            "job_id": coordinator_id,
                            "stage": SEQUENCE_STAGE,
                            "error": message,
                        },
                    )
                else:
                    await self._finish(coordinator_id, "canceled")
                    await self._emit(
                        work_id,
                        {
                            "kind": "job.canceled",
                            "job_id": coordinator_id,
                            "stage": SEQUENCE_STAGE,
                        },
                    )
                return
            summary: dict[str, Any] = {
                "work_id": work_id,
                "steps": len(executed),
                "sequence": True,
                "results": results,
                "children": dict(children),
                "model_switches": model_switches,
            }
            if model_drift:
                summary["model_drift"] = model_drift
            # Cross-job metric: one tracker over every child call, ordered
            # together, so a model change between two stages of the sequence is
            # still one switch of the run. Fail-open, like the per-job metric.
            if children:
                try:
                    async with self._session_factory() as switch_session:
                        switch_report = await collect_model_switches(
                            switch_session, job_ids=list(children.values())
                        )
                except Exception:
                    logger.warning(
                        "sequence effective model switch metric skipped: "
                        "llm_calls unreadable",
                        exc_info=True,
                    )
                else:
                    summary = {**summary, **switch_report.result_fields()}
            if executed:
                summary["completed"] = " → ".join(executed)
            if skipped:
                summary["skipped"] = ", ".join(skipped)
            # The pause/cancel requested during the last stage is authoritative.
            while True:
                status = await self._await_sequence_running(coordinator_id)
                if status != "running":
                    return
                finished = await self._finish_done(coordinator_id, summary)
                if finished is not None:
                    await self._emit(
                        work_id,
                        {
                            "kind": "job.done",
                            "job_id": coordinator_id,
                            "stage": SEQUENCE_STAGE,
                            "result": summary,
                        },
                    )
                    return
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 -- a failed sequence is traced
            current = await self.get(coordinator_id)
            # An error during the wait must not leave the child active
            # behind a closed coordinator (locked work).
            with contextlib.suppress(Exception):
                active_child = await self._sequence_current_child(coordinator_id)
                if active_child is not None:
                    await self._stop_sequence_child(
                        coordinator_id, active_child, force=True
                    )
                else:
                    # `start()` may have created the child then failed before
                    # returning it: any active job after the coordinator is a
                    # child of this sequence (manual launches are
                    # refused during the sequence).
                    for row in await self.list_jobs(work_id):
                        if (
                            row.id > coordinator_id
                            and row.status in ACTIVE_STATUSES
                        ):
                            await self._stop_sequence_child(
                                coordinator_id, row.id, force=True
                            )
            if current.status in ("canceled", STOPPING_STATUS):
                return
            message = str(exc) or exc.__class__.__name__
            await self._finish(coordinator_id, "failed", error=f"séquence interrompue : {message}")
            await self._emit(
                work_id,
                {
                    "kind": "job.failed",
                    "job_id": coordinator_id,
                    "stage": SEQUENCE_STAGE,
                    "error": message,
                },
            )
        finally:
            if self._tasks.get(coordinator_id) is asyncio.current_task():
                self._tasks.pop(coordinator_id, None)
            self._sequence_children.pop(coordinator_id, None)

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
        """Wait for the end of the current execution (tests, CLI).

        A stopped job (`stop`) ends with the cancellation of its task: it is
        not a wait error, the function returns normally.
        """
        task = self._tasks.get(job_id)
        if task is not None:
            try:
                await task
            except asyncio.CancelledError:
                # The task was cancelled (stop): expected end. If it is
                # the caller that was cancelled, we propagate.
                if not task.cancelled():
                    raise

    async def recover(self) -> list[int]:
        """Restart: orphan jobs **of this process** are marked failed.

        A job whose execution lives in another process is not an orphan:
        jobs launched by the CLI (`CLI_TRIGGERED_BY`) are ignored -- they may
        be running. An active job that nobody handles anymore (local executor
        dead without `stop`) remains visible and stoppable from the webui.

        A **durable** job (Temporal) is a special case: its local task
        disappeared with the process, but the workflow keeps running in the
        Temporal server. Marking it failed without cancelling it would leave an
        active execution writing after the restart and block the resume;
        each orphan workflow is therefore **cancelled** before closing the
        rows (cancellation failures are logged, never ignored, and the
        row is still closed so as not to block the work).

        An interrupted sequence is marked failed with its current stage and
        its active children are **also** closed (they are in the same list):
        no orphan child remains active, and the work is immediately
        re-launchable (already finished stages remain skipped by the plan).
        """
        # 1) Snapshot of active rows whose task this process does not have.
        #    CLI jobs remain out of scope (another process may be alive).
        pending: list[tuple[int, str | None, bool, str | None]] = []
        async with self._session_factory() as session:
            rows = (
                (await session.execute(select(Job).where(Job.status.in_(ACTIVE_STATUSES))))
                .scalars()
                .all()
            )
            for row in rows:
                if row.id in self._tasks or row.triggered_by == CLI_TRIGGERED_BY:
                    continue
                seq = (row.progress or {}).get("sequence") or {}
                pending.append(
                    (row.id, row.workflow_id, self._is_sequence_job(row), seq.get("current_stage"))
                )

        # 2) Cancellation of durable workflows **outside the transaction** (network call).
        if self._temporal is not None:
            for job_id, workflow_id, _is_sequence, _stage in pending:
                if not workflow_id:
                    continue
                try:
                    await self._temporal.stop(str(workflow_id))
                except Exception as exc:  # noqa: BLE001 -- recovery must not fail
                    logger.warning(
                        "recover: annulation du workflow %s (job %s) impossible : %s: %s",
                        workflow_id,
                        job_id,
                        type(exc).__name__,
                        str(exc)[:200],
                    )

        # 3) Closing of the rows (re-read: the state may have moved in the meantime).
        recovered: list[int] = []
        async with self._session_factory() as session:
            for job_id, _workflow_id, is_sequence, stage in pending:
                fresh = await session.get(Job, job_id)
                if (
                    fresh is None
                    or fresh.status not in ACTIVE_STATUSES
                    or fresh.id in self._tasks
                ):
                    continue
                if fresh.triggered_by == CLI_TRIGGERED_BY:
                    continue
                fresh.status = "failed"
                if is_sequence:
                    suffix = f" à l'étape `{stage}`" if stage else ""
                    fresh.error = (
                        f"séquence interrompue{suffix} (redémarrage de l'application)"
                    )
                else:
                    fresh.error = "interrompu (redémarrage de l'application)"
                fresh.finished_at = utcnow()
                recovered.append(fresh.id)
            await session.commit()
        return recovered

    # -------------------------------------------------------------- execution

    def _uses_temporal(self, stage: str, params: dict[str, Any] | None) -> bool:
        return stage == "translate" and bool((params or {}).get("temporal"))

    def _workflow_id(self, job: Job) -> str:
        return str(job.workflow_id or f"book-{job.work_id}")

    def _launch(self, job: Job) -> None:
        """Start the execution task (local or durable) of the created job."""
        if self._uses_temporal(job.stage, job.params):
            task = asyncio.create_task(self._run_temporal(job.id))
        else:
            task = asyncio.create_task(self._run_local(job.id))
        self._tasks[job.id] = task

    def _launch_local(self, job_id: int) -> None:
        """Restart the local execution of a job (resume after pause, BF-07)."""
        task = asyncio.create_task(self._run_local(job_id))
        self._tasks[job_id] = task

    async def gateway(self, run_id: str) -> LlmGateway:
        """Run gateway: role config **resolved at build time**.

        The config is re-read on each construction (end of activity, section 12): an
        admin change between two jobs is taken without restart; the run
        then keeps its copy (de facto pinning, D-M12). The application settings
        also come from the DB (D-M23: `app_settings` takes precedence
        over `.env`).
        """
        if self._gateway_factory is not None:
            return await self._gateway_factory(run_id)
        async with self._session_factory() as session:
            models = await effective_models(session)
            settings = await effective_settings(session, self._settings)
        if not self._llm_limiter_ready:
            # Ceiling derived from the effective settings (DB before `.env`): the
            # admin value applies TO the shared ceiling, not per gateway.
            self._llm_limiter_ready = True
            if settings.llm_max_concurrency > 0:
                self._llm_limiter = ModelAffinityGate(settings.llm_max_concurrency)
        return build_gateway(
            settings,
            models,
            self._session_factory,
            run_id=run_id,
            limiter=self._llm_limiter,
            rate_limiters=self._rate_limiters,
        )

    async def _run_local(self, job_id: int) -> None:
        job = await self.get(job_id)
        stage = job.stage
        work_id = job.work_id
        params = dict(job.params or {})
        try:
            started = await self._mark_running(job_id)
            if not started and (await self.get(job_id)).status == "running":
                # A resume may have run between the failure and now: retry.
                started = await self._mark_running(job_id)
            if not started:
                # Stop/pause committed before the start: the executor does not
                # resurrect the row (BF-07).
                return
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
                run_models = await effective_models(session)
                await session.commit()
            model_guard = guards.ModelDriftGuard(guards.role_specs(run_models))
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
                model_guard=model_guard,
            )
            summary = await self._runners[stage](ctx)
            await model_guard.check(self._session_factory)
            if model_guard.divergences:
                summary = {**summary, "model_drift": model_guard.divergences}
            summary = {**summary, "model_switches": model_guard.model_switches}
            # Metric of effective model changes observed in `llm_calls` for
            # this job. Fail-open: an unreadable provenance journal must never
            # fail a run that already succeeded.
            try:
                async with self._session_factory() as switch_session:
                    switch_report = await collect_model_switches(
                        switch_session, job_id=job_id
                    )
            except Exception:
                logger.warning(
                    "effective model switch metric skipped: llm_calls unreadable",
                    exc_info=True,
                )
            else:
                summary = {**summary, **switch_report.result_fields()}
            # Finalization (BF-07): the state requested during the last unit is
            # authoritative -- never a `done` that would overwrite an ongoing stop or pause.
            current = (await self.get(job_id)).status
            if current in ("canceled", STOPPING_STATUS):
                await self._finish(job_id, "canceled")
                await self._emit(
                    work_id, {"kind": "job.canceled", "job_id": job_id, "stage": stage}
                )
                return
            if current == "paused":
                # The pause arrived while the last unit was finishing:
                # the job remains `paused` -- `resume()` will restart the stage (idempotent,
                # nothing is redone) which will set `done`.
                return
            finished = await self._finish_done(job_id, summary)
            if finished is None:
                # A pause/cancel won the atomic transition: its state
                # and its events remain unchanged, no `job.done` is emitted.
                return
            await self._emit(
                work_id,
                {"kind": "job.done", "job_id": job_id, "stage": stage, "result": summary},
            )
        except JobCanceled:
            await self._finish(job_id, "canceled")
            await self._emit(work_id, {"kind": "job.canceled", "job_id": job_id, "stage": stage})
        except asyncio.CancelledError:
            # Hard stop (`stop`): the task was cancelled -- in-flight LLM requests
            # are abandoned and the stage does not restart. The final state is
            # `canceled` (not `failed`: it is not an error).
            await self._finish(job_id, "canceled")
            await self._emit(work_id, {"kind": "job.canceled", "job_id": job_id, "stage": stage})
            raise
        except Exception as exc:  # noqa: BLE001 -- any stage error is traced on the job
            message = str(exc) or exc.__class__.__name__
            await self._finish(job_id, "failed", error=message)
            await self._emit(
                work_id,
                {"kind": "job.failed", "job_id": job_id, "stage": stage, "error": message},
            )
        finally:
            if self._tasks.get(job_id) is asyncio.current_task():
                self._tasks.pop(job_id, None)

    async def _run_temporal(self, job_id: int, *, start_workflow: bool = True) -> None:
        job = await self.get(job_id)
        work_id = job.work_id
        stage = job.stage
        if self._temporal is None:
            await self._finish(job_id, "failed", error="pont Temporal non configuré")
            return
        workflow_id = self._workflow_id(job)
        try:
            if start_workflow:
                # The race with pause/stop is decided before launching the
                # workflow: a row already `paused`/`canceled` must never
                # start (nor resurrect) a Temporal workflow.
                started = await self._mark_running(job_id)
                if not started and (await self.get(job_id)).status == "running":
                    started = await self._mark_running(job_id)
                if not started:
                    return
                if not await self._set_workflow_id(job_id, workflow_id):
                    return
                await self._emit(
                    work_id,
                    {
                        "kind": "job.started",
                        "job_id": job_id,
                        "stage": stage,
                        "workflow_id": workflow_id,
                    },
                )
                # Last check before the irreversible effect.
                if (await self.get(job_id)).status != "running":
                    return
                await self._temporal.start(workflow_id, work_id, dict(job.params or {}))
            elif (await self.get(job_id)).status != "running":
                # Resume of an already launched workflow: only a running row
                # can wait for its result.
                return
            # Durable-mode progress (fine W6): the workflow does not emit
            # `progress` events -- the loop re-reads the progress from the DB and
            # persists it on the job (like the local path).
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
            finished = await self._finish_done(job_id, summary)
            if finished is None:
                # Pause arrived while the last unit was finishing: the
                # result is kept so that `resume` sets `done` without
                # restarting an already finished workflow.
                if (await self.get(job_id)).status == "paused":
                    await self._stash_completed_result(job_id, summary)
                return
            await self._emit(
                work_id,
                {"kind": "job.done", "job_id": job_id, "stage": stage, "result": summary},
            )
        except Exception as exc:  # noqa: BLE001
            if _is_workflow_cancelled(exc):
                # Hard stop: the workflow was cancelled (Temporal cancels the
                # running activities, hence their LLM requests).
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
            if self._tasks.get(job_id) is asyncio.current_task():
                self._tasks.pop(job_id, None)

    async def _translated_chapters(self, work_id: str) -> tuple[int, int]:
        """(finalized chapters, total chapters) -- re-read of the source of truth.

        A chapter is finalized when all its segments have a final
        translation (`accepted`/`flagged`); scale of the durable progress.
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
        """Broadcast the durable translation progress until the workflow ends."""
        try:
            while True:
                await asyncio.sleep(max(self._poll_interval, 0.5))
                done, total = await self._translated_chapters(work_id)
                await gate.progress(
                    progress_event(
                        "traduction",
                        done,
                        total,
                        "via Temporal",
                        overall=counter(done, total, "chapters", "translate"),
                        task=counter(done, total, "chapters", "translation"),
                    )
                )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 -- progress must never make the job fail
            return

    # --------------------------------------------------------------- persistence

    async def _transition_status(self, job_id: int, status: str, *, expected: tuple[str, ...]) -> Job:
        """Conditional SQL transition, without concurrent read/write.

        The filter on the source state is applied in the `UPDATE` itself:
        two controllers therefore cannot validate the same transition on the
        basis of an already stale state (BF-07/BF-12).
        """
        async with self._session_factory() as session:
            changed = cast(
                "CursorResult[Any]",
                await session.execute(
                    update(Job)
                    .where(Job.id == job_id, Job.status.in_(expected))
                    .values(status=status)
                ),
            )
            await session.commit()
            if changed.rowcount != 1:
                current = await session.get(Job, job_id)
                if current is None:
                    raise JobError(f"job introuvable : {job_id}")
                raise InvalidJobState(
                    f"transition {expected} → {status} refusée pour job {job_id} "
                    f"(état courant : {current.status})"
                )
        return await self.get(job_id)

    async def _finish_done(self, job_id: int, result: dict[str, Any]) -> Job | None:
        """Move to `done` only if the job is still `running`.

        A pause or a stop committed after the last unit is therefore authoritative;
        no success report is written on this requested state (BF-07).
        """
        async with self._session_factory() as session:
            changed = cast(
                "CursorResult[Any]",
                await session.execute(
                    update(Job)
                    .where(Job.id == job_id, Job.status == "running")
                    .values(
                        status="done",
                        result=result,
                        error=None,
                        finished_at=utcnow(),
                    )
                ),
            )
            await session.commit()
            if changed.rowcount != 1:
                return None
        return await self.get(job_id)

    async def _set_workflow_id(self, job_id: int, workflow_id: str) -> bool:
        """Record the workflow identifier only if the row is `running`."""
        async with self._session_factory() as session:
            changed = cast(
                "CursorResult[Any]",
                await session.execute(
                    update(Job)
                    .where(Job.id == job_id, Job.status == "running")
                    .values(workflow_id=workflow_id)
                ),
            )
            await session.commit()
        return changed.rowcount == 1

    async def _stash_completed_result(
        self, job_id: int, result: dict[str, Any]
    ) -> None:
        """Keep the report of a workflow finished during a pause."""
        async with self._session_factory() as session:
            job = await session.get(Job, job_id)
            if job is None:
                return
            progress = dict(job.progress or {})
            progress["completed_result"] = result
            job.progress = progress
            await session.commit()

    async def _clear_completed_result(self, job_id: int) -> dict[str, Any] | None:
        """Remove and return the kept report (resume of an already finished workflow)."""
        async with self._session_factory() as session:
            job = await session.get(Job, job_id)
            if job is None:
                return None
            progress = dict(job.progress or {})
            if "completed_result" not in progress:
                return None
            result = progress.pop("completed_result")
            job.progress = progress
            await session.commit()
        return result if isinstance(result, dict) else None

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


def _progress_current(value: Any) -> int | None:
    """Tolerated progress integer (int, whole float, numeric string)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _monotone_progress(stored: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """Clamp a progress so that the global gauge never goes back.

    Compare only events of the same job/stage (the job is already
    identified by the call; different `overall` labels are not
    comparable). Phase/task changes remain allowed: only the
    counter value is clamped. Equal or higher value: unchanged write
    (last write wins, historical behavior).
    """
    if not isinstance(stored, dict):
        return payload
    stored_overall = stored.get("overall")
    if not isinstance(stored_overall, dict):
        stored_overall = None
    new_overall = payload.get("overall")
    if not isinstance(new_overall, dict):
        new_overall = None
    stored_stage = stored_overall.get("label") if stored_overall is not None else None
    new_stage = new_overall.get("label") if new_overall is not None else None
    if stored_stage is not None and new_stage is not None and stored_stage != new_stage:
        return payload

    if new_overall is not None:
        new_current = _progress_current(new_overall.get("current"))
        stored_current = _progress_current(
            stored_overall.get("current") if stored_overall is not None else stored.get("current")
        )
        if (
            new_current is not None
            and stored_current is not None
            and new_current < stored_current
        ):
            payload = dict(payload)
            payload["overall"] = {**new_overall, "current": stored_current}
        return payload

    # Legacy event without `overall`: the comparison is on the legacy
    # `current` (same units) and only for the same phase. A phase
    # change (sub-stage) legitimately resets its own counter.
    if stored.get("phase") != payload.get("phase"):
        return payload
    new_current = _progress_current(payload.get("current"))
    stored_current = _progress_current(stored.get("current"))
    if (
        new_current is not None
        and stored_current is not None
        and new_current < stored_current
    ):
        payload = dict(payload)
        payload["current"] = stored_current
    return payload


class _Gate:
    """Cooperative pause: consulted between two work units (D-W3)."""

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
        self._progress_warning_logged = False

    async def _status(self) -> str:
        async with self._session_factory() as session:
            job = await session.get(Job, self._job_id)
            await session.commit()
        return job.status if job is not None else "canceled"

    async def wait(self) -> None:
        while True:
            status = await self._status()
            # `stopping`: stop requested by another process -- the executor submits to it
            # here, at its checkpoint, and sets the final state.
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
        """Progress of a stage: persisted on the job + broadcast over SSE.

        The `jobs.progress` column survives a page reload (SSE
        events are ephemeral) -- standard payload:
        `{phase, current, total, message}`.

        Persistence is **best-effort**: an open write transaction
        on another connection (SQLite serializes writes) must never
        make the job fail for a progress indicator -- same contract
        as `_watch_temporal_progress`. The first failure is logged as
        `warning` (once per gate, no spam) to make the lock
        contention visible; subsequent ones remain silent.
        """
        payload = dict(event)
        payload.setdefault("kind", "job.progress")
        payload["job_id"] = self._job_id
        try:
            async with self._session_factory() as session:
                job = await session.get(Job, self._job_id)
                if job is not None:
                    # F4: the global gauge never goes back under concurrent
                    # writes; phase/task changes pass.
                    payload = _monotone_progress(job.progress, payload)
                    job.progress = {
                        key: payload[key]
                        for key in ("phase", "current", "total", "message", "overall", "task")
                        if key in payload
                    }
                    await session.commit()
        except Exception as exc:  # noqa: BLE001 - progress must never make the job fail
            if not self._progress_warning_logged:
                self._progress_warning_logged = True
                logger.warning(
                    "job %s: progress write failed (further failures suppressed): %s: %s",
                    self._job_id,
                    type(exc).__name__,
                    str(exc)[:200],
                )
        await self._emit(self._work_id, payload)
