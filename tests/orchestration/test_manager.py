"""W2: job orchestration layer - pause/resume/stop/rerun/crash recovery."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import types
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.db.orm import Chapter, Job, LlmCall, Segment, Translation
from factory.orchestration.manager import (
    CLI_TRIGGERED_BY,
    InvalidJobState,
    JobManager,
    UnknownStage,
    _Gate,
)
from factory.orchestration.temporal import TemporalBridge


async def seed_work(session_factory: Any, work_id: str) -> None:
    """`works` row required by the `jobs.work_id` FK (as after ingestion)."""
    from factory.db.orm import Work as WorkRow

    async with session_factory() as session:
        session.add(
            WorkRow(id=work_id, title="T", source_language="zh-s", target_language="fr")
        )
        await session.commit()


def make_idempotent_stage(
    entered: list[asyncio.Event],
    executed: list[int],
    *,
    config: dict[str, Any] | None = None,
    hold_at: int | None = None,
    held: asyncio.Event | None = None,
    release: asyncio.Event | None = None,
) -> Any:
    """Simulated stage: one unit per index, registered with an idempotency key.

    Parity with the real pipelines: a unit already finalized (key present in
    the database) is skipped - this is what makes the resume duplicate-free after a crash or
    rerun. `hold_at`/`held`/`release`: deterministic synchronization of the test
    (the stage stops *after* the unit `hold_at`, while waiting for `release`).
    """
    cfg = config if config is not None else {}

    async def stage(ctx: Any) -> dict[str, Any]:
        units = int(ctx.params.get("units", len(entered)))
        for i in range(units):
            await ctx.checkpoint()
            entered[i].set()
            key = f"unit-{ctx.work_id}-{i}"
            async with ctx.session_factory() as session:
                # Parity with the LLM gateway: the idempotency key is
                # **consulted before** any work - an already finalized unit
                # is never redone (zero duplicates after resume or rerun).
                done = (
                    await session.execute(
                        select(LlmCall).where(LlmCall.idempotency_key == key)
                    )
                ).scalar_one_or_none()
                if done is None:
                    session.add(
                        LlmCall(
                            run_id=f"fake-{ctx.work_id}",
                            role="extractor",
                            model="stub",
                            idempotency_key=key,
                            status="ok",
                        )
                    )
                    await session.commit()
            executed.append(i)
            crash_after = cfg.get("crash_after")
            if crash_after is not None and i + 1 >= int(crash_after):
                raise RuntimeError("crash simulé")
            if hold_at is not None and i == hold_at and held is not None and release is not None:
                held.set()
                await release.wait()
        return {"units": units}

    return stage


async def unit_rows(session_factory: Any, work_id: str) -> tuple[int, int]:
    """(registered rows, distinct keys) - zero duplicates <=> equality."""
    async with session_factory() as session:
        rows = (
            (await session.execute(select(LlmCall).where(LlmCall.run_id == f"fake-{work_id}")))
            .scalars()
            .all()
        )
    keys = [r.idempotency_key for r in rows]
    return len(keys), len(set(keys))


class FakeTemporal(TemporalBridge):
    """Fake Temporal bridge: records the signals, immediate result.

    `hanging=True`: the workflow never finishes on its own - the
    cancellation (`stop`) is needed to lift the wait, like the real Temporal
    (`WorkflowHandle.result()` raises `CancelledError` on a cancelled workflow).
    """

    def __init__(self, *, hanging: bool = False) -> None:
        self.calls: list[tuple[str, str]] = []
        self._hanging = hanging
        self._canceled = asyncio.Event()

    async def start(self, workflow_id: str, work_id: str, params: dict[str, Any]) -> None:
        del work_id, params
        self.calls.append(("start", workflow_id))

    async def pause(self, workflow_id: str) -> None:
        self.calls.append(("pause", workflow_id))

    async def resume(self, workflow_id: str) -> None:
        self.calls.append(("resume", workflow_id))

    async def stop(self, workflow_id: str) -> None:
        self.calls.append(("stop", workflow_id))
        self._canceled.set()  # workflow cancellation

    async def result(self, workflow_id: str) -> dict[str, Any]:
        if self._hanging:
            await self._canceled.wait()  # cancelled workflow (or never finished)
            from temporalio.exceptions import CancelledError as TemporalCancelledError

            raise TemporalCancelledError("workflow annulé")
        return {"workflow": workflow_id, "segments": 12}


async def test_pause_resume_without_loss_or_duplication(engine) -> None:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-test")
    entered = [asyncio.Event() for _ in range(8)]
    executed: list[int] = []
    held, release = asyncio.Event(), asyncio.Event()
    manager = JobManager(
        session_factory,
        runners={"prepass": make_idempotent_stage(entered, executed, hold_at=3, held=held, release=release)},
        poll_interval=0.05,
    )

    job = await manager.start("w-test", "prepass", params={"units": 8}, triggered_by="admin")
    await asyncio.wait_for(held.wait(), timeout=15)  # unit 3 finished, stage waiting
    paused = await manager.pause(job.id)
    assert paused.status == "paused"
    release.set()
    await asyncio.sleep(0.3)  # the flag is consulted at the next unit
    assert executed == [0, 1, 2, 3]  # no unit cut, no duplicate resume

    resumed = await manager.resume(job.id)
    assert resumed.status == "running"
    await asyncio.wait_for(manager.wait(job.id), timeout=15)

    done = await manager.get(job.id)
    assert done.status == "done"
    assert done.result == {"units": 8, "model_switches": 0}
    assert await unit_rows(session_factory, "w-test") == (8, 8)


async def test_stop_interrupts_current_unit_and_rerun_completes(engine) -> None:
    """The stop cuts the unit in progress (hard stop); the rerun completes without duplicates."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-stop")
    entered = [asyncio.Event() for _ in range(6)]
    executed: list[int] = []
    held, release = asyncio.Event(), asyncio.Event()
    manager = JobManager(
        session_factory,
        runners={"prepass": make_idempotent_stage(entered, executed, hold_at=2, held=held, release=release)},
        poll_interval=0.05,
    )

    job = await manager.start("w-stop", "prepass", params={"units": 6})
    await asyncio.wait_for(held.wait(), timeout=15)
    stopped = await manager.stop(job.id)
    assert stopped.status == "canceled"
    release.set()
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    assert (await manager.get(job.id)).status == "canceled"
    # The unit in progress is interrupted: no unit starts after the stop.
    assert executed == [0, 1, 2], "l'arrêt a coupé l'unité en cours"

    rerun = await manager.rerun(job.id, triggered_by="admin")
    assert rerun.id != job.id
    assert rerun.stage == "prepass"
    await asyncio.wait_for(manager.wait(rerun.id), timeout=15)
    assert (await manager.get(rerun.id)).status == "done"
    assert await unit_rows(session_factory, "w-stop") == (6, 6)


async def test_stop_aborts_in_flight_request_and_launches_no_more(engine) -> None:
    """Hard stop: the in-flight request is abandoned, nothing is relaunched afterwards.

    Regression: the stop was cooperative (flag read between two units) - the
    in-flight LLM requests continued and the following units (repairs)
    were still launched after the stop.
    """
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-hard")
    started = asyncio.Event()
    interrupted = asyncio.Event()
    launched: list[int] = []

    async def stage(ctx: Any) -> dict[str, Any]:
        for i in range(5):
            await ctx.checkpoint()
            launched.append(i)
            started.set()
            try:
                await asyncio.sleep(30)  # "LLM request" in progress
            except asyncio.CancelledError:
                interrupted.set()
                raise
        return {"units": 5}

    manager = JobManager(session_factory, runners={"prepass": stage}, poll_interval=0.05)
    job = await manager.start("w-hard", "prepass", params={"units": 5})
    await asyncio.wait_for(started.wait(), timeout=15)
    await manager.stop(job.id)
    await asyncio.wait_for(interrupted.wait(), timeout=5)
    await asyncio.sleep(0.2)
    assert launched == [0], "aucune unité ne doit démarrer après l'arrêt"
    final = await manager.get(job.id)
    assert final.status == "canceled", "l'arrêt n'est pas un échec"
    assert not final.error


async def test_stop_active_stops_conflicting_job_and_starts(engine) -> None:
    """`stop_active` ("stop and launch"): the conflicting job is stopped, the new execution starts.

    The work already done is kept (idempotency, invariant 6): the finalized
    units are not redone in duplicate, only the in-flight call is lost.
    """
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-takeover")
    entered = [asyncio.Event() for _ in range(4)]
    executed: list[int] = []
    held, release = asyncio.Event(), asyncio.Event()
    manager = JobManager(
        session_factory,
        runners={
            "prepass": make_idempotent_stage(
                entered, executed, hold_at=1, held=held, release=release
            )
        },
        poll_interval=0.05,
    )

    first = await manager.start("w-takeover", "prepass", params={"units": 4})
    await asyncio.wait_for(held.wait(), timeout=15)

    second = await manager.start(
        "w-takeover", "prepass", params={"units": 4}, stop_active=True, stop_job_ids=[first.id]
    )
    assert second.id != first.id
    assert (await manager.get(first.id)).status == "canceled"
    release.set()
    await asyncio.wait_for(manager.wait(second.id), timeout=15)

    assert (await manager.get(second.id)).status == "done"
    assert executed == [0, 1, 0, 1, 2, 3], "la reprise retouche les unités déjà finalisées"
    assert await unit_rows(session_factory, "w-takeover") == (4, 4)


async def test_stop_active_refuses_external_job_and_stops_nothing(engine) -> None:
    """A job executed by another process (CLI) keeps the lock: explicit refusal.

    Its stop is cooperative (next checkpoint): starting behind
    the stop would let two executions write in parallel. Refusal **before** any
    stop - nothing is killed, nothing is launched.
    """
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-ext")
    async with session_factory() as session:
        cli_job = Job(
            work_id="w-ext",
            stage="prepass",
            status="running",
            params={},
            triggered_by=CLI_TRIGGERED_BY,
        )
        session.add(cli_job)
        await session.commit()
        await session.refresh(cli_job)
        cli_id = cli_job.id

    started: list[int] = []

    async def stage(ctx: Any) -> dict[str, Any]:
        del ctx
        started.append(1)
        return {}

    manager = JobManager(session_factory, runners={"prepass": stage}, poll_interval=0.05)
    with pytest.raises(InvalidJobState, match="autre processus"):
        await manager.start(
            "w-ext", "prepass", params={}, stop_active=True, stop_job_ids=[cli_id]
        )

    async with session_factory() as session:
        row = await session.get(Job, cli_id)
        assert row is not None
        assert row.status == "running", "le job externe ne doit pas être arrêté"
    assert started == []


def _hold_stage(held: asyncio.Event, release: asyncio.Event) -> Any:
    """Stage held at entry: the stop (task cancellation) finishes it."""

    async def stage(ctx: Any) -> dict[str, Any]:
        del ctx
        held.set()
        await release.wait()
        return {}

    return stage


async def test_stop_active_stops_every_confirmed_conflict(engine, monkeypatch) -> None:
    """`stop_active` stops **all** confirmed conflicts - not only the first.

    The test targets the multi-conflict stop, not the matrix: since G-1
    (`audit` writes translations) no production pair is compatible,
    so the former `audit` + `translate` pair is restored **locally** to
    be able to place two active jobs, then `pipeline` locks both of
    them.
    """
    from factory.orchestration.manager import STAGE_CONFLICTS

    monkeypatch.setitem(
        STAGE_CONFLICTS, "audit", frozenset({"ingest", "audit", "pipeline"})
    )
    monkeypatch.setitem(
        STAGE_CONFLICTS,
        "translate",
        frozenset({"ingest", "prepass", "rename", "translate", "export", "bench", "pipeline"}),
    )
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-multi")
    held_a, held_b = asyncio.Event(), asyncio.Event()
    release = asyncio.Event()  # never set: the stops cut the wait

    async def quick(ctx: Any) -> dict[str, Any]:
        del ctx
        return {}

    manager = JobManager(
        session_factory,
        runners={
            "ingest": quick,
            "prepass": quick,
            "export": quick,
            "audit": _hold_stage(held_a, release),
            "translate": _hold_stage(held_b, release),
            "pipeline": quick,
        },
        poll_interval=0.05,
    )
    first = await manager.start("w-multi", "audit", params={})
    second = await manager.start("w-multi", "translate", params={})
    await asyncio.wait_for(held_a.wait(), timeout=15)
    await asyncio.wait_for(held_b.wait(), timeout=15)

    job = await manager.start(
        "w-multi",
        "pipeline",
        params={},
        stop_active=True,
        stop_job_ids=[first.id, second.id],
    )
    # Both conflicts are cut; `release` unblocks the stages of the
    # sequence that reuse the same fake executables.
    release.set()
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    assert (await manager.get(job.id)).status == "done"
    assert (await manager.get(first.id)).status == "canceled"
    assert (await manager.get(second.id)).status == "canceled"


async def test_stop_active_refuses_unconfirmed_conflicts(engine, monkeypatch) -> None:
    """The stop is bound to **confirmed** jobs (`stop_job_ids`): never a silent stop.

    A conflict that appeared between the display and the confirmation (or not named in the
    dialog) is not stopped - explicit refusal **before** any stop. Same
    local compatible pair as the previous test (G-1 matrix).
    """
    from factory.orchestration.manager import STAGE_CONFLICTS

    monkeypatch.setitem(
        STAGE_CONFLICTS, "audit", frozenset({"ingest", "audit", "pipeline"})
    )
    monkeypatch.setitem(
        STAGE_CONFLICTS,
        "translate",
        frozenset({"ingest", "prepass", "rename", "translate", "export", "bench", "pipeline"}),
    )
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-bind")
    held_a, held_b = asyncio.Event(), asyncio.Event()
    release = asyncio.Event()

    async def quick(ctx: Any) -> dict[str, Any]:
        del ctx
        return {}

    manager = JobManager(
        session_factory,
        runners={
            "audit": _hold_stage(held_a, release),
            "translate": _hold_stage(held_b, release),
            "pipeline": quick,
        },
        poll_interval=0.05,
    )
    first = await manager.start("w-bind", "audit", params={})
    second = await manager.start("w-bind", "translate", params={})
    await asyncio.wait_for(held_a.wait(), timeout=15)
    await asyncio.wait_for(held_b.wait(), timeout=15)

    with pytest.raises(InvalidJobState, match="stop_job_ids"):
        await manager.start("w-bind", "pipeline", params={}, stop_active=True)
    with pytest.raises(InvalidJobState, match="non confirmé"):
        await manager.start(
            "w-bind", "pipeline", params={}, stop_active=True, stop_job_ids=[first.id]
        )

    assert (await manager.get(first.id)).status == "running", "rien n'a été arrêté"
    assert (await manager.get(second.id)).status == "running", "rien n'a été arrêté"

    for job_id in (first.id, second.id):
        await manager.stop(job_id)
        await asyncio.wait_for(manager.wait(job_id), timeout=15)


async def test_stop_active_skips_conflict_finished_before_its_stop(
    engine, monkeypatch
) -> None:
    """A conflict finished during the takeover does not make the launch fail.

    The all-or-nothing contract applies **before** the first stop; past this point,
    an already finished conflict is skipped - never partial stops followed by a
    launch failure.
    """
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-race")
    entered = [asyncio.Event() for _ in range(2)]
    executed: list[int] = []
    held, release = asyncio.Event(), asyncio.Event()
    manager = JobManager(
        session_factory,
        runners={
            "prepass": make_idempotent_stage(
                entered, executed, hold_at=0, held=held, release=release
            )
        },
        poll_interval=0.05,
    )
    conflicted = await manager.start("w-race", "prepass", params={"units": 2})
    await asyncio.wait_for(held.wait(), timeout=15)

    real_stop = manager.stop
    finished_early = False

    async def flaky_stop(job_id: int, *, force: bool = False) -> Job:
        nonlocal finished_early
        if job_id == conflicted.id and not finished_early:
            finished_early = True
            # "Done" just before its stop: `stop` would raise InvalidJobState.
            async with session_factory() as session:
                row = await session.get(Job, job_id)
                assert row is not None
                row.status = "done"
                await session.commit()
            raise InvalidJobState(f"job {job_id} déjà terminé")
        return await real_stop(job_id, force=force)

    monkeypatch.setattr(manager, "stop", flaky_stop)
    replacement = await manager.start(
        "w-race", "prepass", params={"units": 2}, stop_active=True, stop_job_ids=[conflicted.id]
    )
    release.set()
    await asyncio.wait_for(manager.wait(replacement.id), timeout=15)
    await asyncio.wait_for(manager.wait(conflicted.id), timeout=15)
    assert (await manager.get(replacement.id)).status == "done"


async def test_external_stop_is_two_phase_and_holds_the_lock(engine) -> None:
    """Stop of a job from another process: request (`stopping`), lock kept.

    The effect (next checkpoint of the executor) releases the lock
    alone - otherwise the next launch would write in parallel with the old
    process. A second stop with `force` closes the row (dead process).
    """
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-2phase")
    async with session_factory() as session:
        cli_job = Job(
            work_id="w-2phase",
            stage="prepass",
            status="running",
            params={},
            triggered_by=CLI_TRIGGERED_BY,
        )
        session.add(cli_job)
        await session.commit()
        await session.refresh(cli_job)
        cli_id = cli_job.id

    async def quick(ctx: Any) -> dict[str, Any]:
        del ctx
        return {}

    manager = JobManager(session_factory, runners={"prepass": quick}, poll_interval=0.05)

    stopping = await manager.stop(cli_id)
    assert stopping.status == "stopping"
    assert stopping.finished_at is None, "la fin n'est pas posée tant que l'exécutant n'a pas pris en compte"

    with pytest.raises(InvalidJobState, match="autre processus"):
        await manager.start(
            "w-2phase", "prepass", params={}, stop_active=True, stop_job_ids=[cli_id]
        )
    with pytest.raises(InvalidJobState, match="en cours"):
        await manager.start("w-2phase", "prepass", params={})

    with pytest.raises(InvalidJobState, match="déjà demandé"):
        await manager.stop(cli_id)

    forced = await manager.stop(cli_id, force=True)
    assert forced.status == "canceled"
    assert forced.finished_at is not None

    started = await manager.start("w-2phase", "prepass", params={})
    await asyncio.wait_for(manager.wait(started.id), timeout=15)
    assert (await manager.get(started.id)).status == "done"


async def test_crash_then_recover_and_rerun_is_idempotent(engine) -> None:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-crash")
    entered = [asyncio.Event() for _ in range(5)]
    executed: list[int] = []
    cfg: dict[str, Any] = {"crash_after": 2}
    manager = JobManager(
        session_factory,
        runners={"prepass": make_idempotent_stage(entered, executed, config=cfg)},
        poll_interval=0.05,
    )

    job = await manager.start("w-crash", "prepass", params={"units": 5})
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    failed = await manager.get(job.id)
    assert failed.status == "failed"
    assert "crash simulé" in (failed.error or "")
    assert await unit_rows(session_factory, "w-crash") == (2, 2)

    # Restart: an orphan job (killed process) is marked failed, rerunnable.
    async with session_factory() as session:
        orphan = Job(work_id="w-crash", stage="prepass", status="running", params={})
        session.add(orphan)
        await session.commit()
        orphan_id = orphan.id
    recovered = await manager.recover()
    assert orphan_id in recovered
    async with session_factory() as session:
        row = await session.get(Job, orphan_id)
    assert row is not None and row.status == "failed"

    # Rerun: already finalized units are not redone (idempotency key).
    cfg["crash_after"] = None
    rerun = await manager.rerun(job.id)
    await asyncio.wait_for(manager.wait(rerun.id), timeout=15)
    assert (await manager.get(rerun.id)).status == "done"
    assert await unit_rows(session_factory, "w-crash") == (5, 5)


async def test_recover_does_not_reclaim_cli_jobs(engine) -> None:
    """`recover()` does not reclaim jobs executed by the CLI (another process).

    A CLI job may be in progress: marking it failed would suggest a stop
    and reopen the "stage already in progress" lock (double execution). An
    orphan job of this process is still recovered.
    """
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-recover")
    async with session_factory() as session:
        cli_job = Job(
            work_id="w-recover", stage="prepass", status="running", triggered_by=CLI_TRIGGERED_BY
        )
        web_job = Job(work_id="w-recover", stage="translate", status="running", triggered_by="admin")
        session.add_all([cli_job, web_job])
        await session.commit()
        cli_id, web_id = cli_job.id, web_job.id

    recovered = await JobManager(session_factory, poll_interval=0.05).recover()
    assert recovered == [web_id], "seul le job orphelin de ce processus est repris"
    async with session_factory() as session:
        assert (await session.get(Job, cli_id)).status == "running"
        assert (await session.get(Job, web_id)).status == "failed"


async def test_state_machine_errors(engine) -> None:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-sm")
    entered = [asyncio.Event() for _ in range(2)]
    executed: list[int] = []
    manager = JobManager(
        session_factory,
        runners={"prepass": make_idempotent_stage(entered, executed)},
        poll_interval=0.05,
    )

    with pytest.raises(UnknownStage):
        await manager.start("w-sm", "unknown-stage")

    job = await manager.start("w-sm", "prepass", params={"units": 2})
    with pytest.raises(InvalidJobState):
        await manager.start("w-sm", "prepass", params={"units": 2})
    await asyncio.wait_for(manager.wait(job.id), timeout=15)

    with pytest.raises(InvalidJobState):
        await manager.pause(job.id)
    with pytest.raises(InvalidJobState):
        await manager.resume(job.id)
    with pytest.raises(InvalidJobState):
        await manager.stop(job.id)

    rerun = await manager.rerun(job.id, force=True)
    assert rerun.params is not None and rerun.params.get("force") is True
    await asyncio.wait_for(manager.wait(rerun.id), timeout=15)
    assert (await manager.get(rerun.id)).status == "done"


async def test_temporal_bridge_start_and_result(engine) -> None:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-temp")
    bridge = FakeTemporal()
    manager = JobManager(session_factory, temporal=bridge, poll_interval=0.05)

    job = await manager.start("w-temp", "translate", params={"temporal": True})
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    done = await manager.get(job.id)
    assert done.status == "done"
    assert done.workflow_id == "book-w-temp"
    assert done.result == {"workflow": "book-w-temp", "segments": 12}
    assert ("start", "book-w-temp") in bridge.calls


async def test_temporal_pause_resume_stop_signals(engine) -> None:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-sig")
    bridge = FakeTemporal(hanging=True)
    manager = JobManager(session_factory, temporal=bridge, poll_interval=0.05)

    job = await manager.start("w-sig", "translate", params={"temporal": True})
    await asyncio.sleep(0.1)  # the workflow starts and stays in progress

    assert (await manager.pause(job.id)).status == "paused"
    assert (await manager.resume(job.id)).status == "running"
    assert (await manager.stop(job.id)).status == "canceled"
    assert ("pause", "book-w-sig") in bridge.calls
    assert ("resume", "book-w-sig") in bridge.calls
    assert ("stop", "book-w-sig") in bridge.calls
    # The workflow cancellation ends the job as `canceled` (not `failed`).
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    assert (await manager.get(job.id)).status == "canceled"


async def test_temporal_progress_polled_from_db(engine) -> None:
    """W6 fine: the durable mode broadcasts progress (database re-read)."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-tp")
    async with session_factory() as session:
        session.add(Chapter(id="w-tp.c0001", work_id="w-tp", index=1, status="ingested"))
        session.add(
            Segment(
                id="w-tp.c0001.p00001",
                chapter_id="w-tp.c0001",
                index=1,
                source_text="a",
                source_hash="h1",
                char_count=1,
            )
        )
        session.add(Chapter(id="w-tp.c0002", work_id="w-tp", index=2, status="ingested"))
        session.add(
            Segment(
                id="w-tp.c0002.p00001",
                chapter_id="w-tp.c0002",
                index=1,
                source_text="b",
                source_hash="h2",
                char_count=1,
            )
        )
        await session.commit()
        session.add(
            Translation(
                segment_id="w-tp.c0001.p00001",
                attempt=1,
                texte="a",
                context_hash="h1",
                idempotency_key="k1",
                model="m",
                prompt_version="v1",
                bible_version=1,
                status="accepted",
            )
        )
        await session.commit()

    bridge = FakeTemporal(hanging=True)
    manager = JobManager(session_factory, temporal=bridge, poll_interval=0.05)
    job = await manager.start("w-tp", "translate", params={"temporal": True})
    await asyncio.sleep(1.2)  # first re-read (cadence >= 0.5 s)

    running = await manager.get(job.id)
    assert running.progress is not None
    assert running.progress["phase"] == "traduction"
    assert running.progress["current"] == 1  # chapter 1 finalized
    assert running.progress["total"] == 2
    assert running.progress["message"] == "via Temporal"

    task = manager._tasks.get(job.id)
    if task is not None:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


async def test_llm_limiter_shared_across_gateways(engine) -> None:
    """LLM cap: a **shared** semaphore, never derived per gateway.

    Without sharing, each job doubled the cap (`FACTORY_LLM_MAX_CONCURRENCY`).
    """
    from factory.config import get_settings

    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    settings = get_settings().model_copy(update={"llm_max_concurrency": 2})
    manager = JobManager(session_factory, settings=settings, poll_interval=0.05)
    first = await manager.gateway("prepass-w1")
    second = await manager.gateway("translate-w1")
    assert first.limiter is not None
    assert first.limiter is second.limiter
    assert manager.llm_limiter is first.limiter

    unlimited = JobManager(
        session_factory,
        settings=get_settings().model_copy(update={"llm_max_concurrency": 0}),
        poll_interval=0.05,
    )
    assert (await unlimited.gateway("prepass-w1")).limiter is None, "0 = illimité"


async def test_rate_limit_registry_shared_across_gateways(engine) -> None:
    """LLM rate: a registry **shared** by all the gateways of the process."""
    from factory.config import get_settings

    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    settings = get_settings().model_copy(update={"llm_rate_limit_per_second": 2.0})
    manager = JobManager(session_factory, settings=settings, poll_interval=0.05)
    first = await manager.gateway("prepass-w1")
    second = await manager.gateway("translate-w1")
    assert first.rate_limiters is second.rate_limiters
    assert first.rate_limiters is manager.rate_limiters
    assert first.rate_limit_per_second == 2.0


async def test_progress_persisted_and_emitted(engine) -> None:
    """Stage progress: persisted on the job + broadcast over SSE (W6)."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-prog")

    async def stage(ctx: Any) -> dict[str, Any]:
        await ctx.progress({"phase": "map", "current": 1, "total": 3, "message": "c0001"})
        await ctx.checkpoint()
        await ctx.progress({"phase": "map", "current": 3, "total": 3})
        return {"ok": True}

    manager = JobManager(
        session_factory, runners={"prepass": stage}, poll_interval=0.05
    )
    queue = manager.bus.subscribe("w-prog")
    job = await manager.start("w-prog", "prepass", params={})
    await asyncio.wait_for(manager.wait(job.id), timeout=15)

    done = await manager.get(job.id)
    assert done.status == "done"
    # The last progress survives the job (readable on reload).
    assert done.progress == {"phase": "map", "current": 3, "total": 3}

    kinds = []
    while not queue.empty():
        event = queue.get_nowait()
        if event.get("kind") == "job.progress" and "phase" in event:
            kinds.append(event)
    assert len(kinds) == 2
    assert kinds[0]["message"] == "c0001"
    assert kinds[1]["current"] == 3


@pytest.mark.parametrize("flag", ["canceled", "stopping"])
async def test_gate_raises_job_canceled(engine, flag: str) -> None:
    """Cooperative stop: the persisted flag is taken into account at the next unit.

    Case of the job launched by another process (no local task to cancel):
    it is the status read that stops the stage, between two units. `stopping`
    is the flag set by a stop requested from another process; the stage
    then sets the final state `canceled`.
    """
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-gate")
    entered = [asyncio.Event() for _ in range(3)]
    executed: list[int] = []
    held, release = asyncio.Event(), asyncio.Event()
    manager = JobManager(
        session_factory,
        runners={"prepass": make_idempotent_stage(entered, executed, hold_at=0, held=held, release=release)},
        poll_interval=0.05,
    )
    job = await manager.start("w-gate", "prepass", params={"units": 3})
    await asyncio.wait_for(held.wait(), timeout=15)
    # The status is set directly in the database: a stop requested by
    # another process is simulated (no task cancellation possible here).
    async with session_factory() as session:
        row = await session.get(Job, job.id)
        assert row is not None
        row.status = flag
        await session.commit()
    release.set()
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    assert (await manager.get(job.id)).status == "canceled"
    assert executed == [0]  # unit 1 never started


# --------------------------------------- BF-05: conflict matrix + atomic lock


async def test_conflict_matrix_refuses_unsafe_stage_pairs(engine) -> None:
    """BF-05: prepass+translate, prepass+audit and translate+export are incompatible.

    The dependency matrix is explicit and safe: by default everything is
    incompatible (double executions, bible being modified during a
    translation, export of a partially translated state). Since G-1, the audit
    is no longer read-only (its closed loop writes translations):
    no production stage pair is declared compatible.
    """
    from factory.orchestration.manager import STAGE_CONFLICTS

    # Matrix symmetry (BF-05): a conflict declared in one direction only
    # would be an asymmetric lock - one direction would accept what the other
    # refuses. The test detects any partial edit of the matrix.
    for stage, incompatible in STAGE_CONFLICTS.items():
        for other in incompatible:
            assert other in STAGE_CONFLICTS, f"{other} hors matrice (conflit de {stage})"
            assert stage in STAGE_CONFLICTS[other], f"conflit asymétrique : {stage} ↔ {other}"
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-matrix")
    held, release = asyncio.Event(), asyncio.Event()
    manager = JobManager(
        session_factory,
        runners={
            "prepass": _hold_stage(held, release),
            "translate": _hold_stage(held, release),
            "export": _hold_stage(held, release),
            "audit": _hold_stage(held, release),
        },
        poll_interval=0.05,
    )
    prepass_job = await manager.start("w-matrix", "prepass", params={})
    await asyncio.wait_for(held.wait(), timeout=15)

    # Translation during a prepass: the bible is being modified.
    with pytest.raises(InvalidJobState, match="incompatible"):
        await manager.start("w-matrix", "translate", params={})
    # Export during a prepass: frozen glossary, no partial state.
    with pytest.raises(InvalidJobState, match="incompatible"):
        await manager.start("w-matrix", "export", params={})
    # G-1: the audit writes translations - it is locked like `translate`.
    with pytest.raises(InvalidJobState, match="incompatible"):
        await manager.start("w-matrix", "audit", params={})
    # Two launches of the same stage: a single job accepted.
    with pytest.raises(InvalidJobState, match="déjà en cours"):
        await manager.start("w-matrix", "prepass", params={})

    await manager.stop(prepass_job.id)
    release.set()
    await asyncio.wait_for(manager.wait(prepass_job.id), timeout=15)


async def test_conflict_matrix_refuses_translate_during_export(engine) -> None:
    """BF-05: `translate` and `export` never run together."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-matrix2")
    held, release = asyncio.Event(), asyncio.Event()
    manager = JobManager(
        session_factory,
        runners={
            "export": _hold_stage(held, release),
            "translate": _hold_stage(held, release),
        },
        poll_interval=0.05,
    )
    export_job = await manager.start("w-matrix2", "export", params={})
    await asyncio.wait_for(held.wait(), timeout=15)
    with pytest.raises(InvalidJobState, match="incompatible"):
        await manager.start("w-matrix2", "translate", params={})
    await manager.stop(export_job.id)
    release.set()
    await asyncio.wait_for(manager.wait(export_job.id), timeout=15)


async def test_two_managers_same_db_accept_a_single_job(engine) -> None:
    """BF-05: two managers sharing the database - a single job accepted.

    The acquisition is **atomic** (row lock in the creation transaction):
    the second launch sees the first job and is refused - never
    two concurrent executions, even between distinct processes.
    """
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-atomic")
    held, release = asyncio.Event(), asyncio.Event()
    runner = _hold_stage(held, release)
    m1 = JobManager(session_factory, runners={"translate": runner}, poll_interval=0.05)
    m2 = JobManager(session_factory, runners={"translate": runner}, poll_interval=0.05)

    results = await asyncio.gather(
        m1.start("w-atomic", "translate", params={}),
        m2.start("w-atomic", "translate", params={}),
        return_exceptions=True,
    )
    accepted = [r for r in results if isinstance(r, Job)]
    refused = [r for r in results if isinstance(r, InvalidJobState)]
    assert len(accepted) == 1, results
    assert len(refused) == 1, results

    release.set()
    owner = m1 if not isinstance(results[0], Exception) else m2
    await asyncio.wait_for(owner.wait(accepted[0].id), timeout=15)
    assert (await m1.get(accepted[0].id)).status == "done"


# ------------------------------------------- BF-07: finalization vs requested state


async def test_finalization_honors_pending_pause(engine) -> None:
    """BF-07: never a `done` that overwrites a pause at the end of the stage.

    The pause is requested during the last unit: the finalization rechecks
    the requested state and leaves the job `paused` (never `done`). `resume()` relaunches
    the stage - idempotent, it redoes nothing - which then sets `done`.
    """
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-pause-end")
    held, release = asyncio.Event(), asyncio.Event()
    runs: list[int] = []

    async def stage(ctx: Any) -> dict[str, Any]:
        del ctx
        runs.append(1)
        held.set()
        await release.wait()
        return {"units": 1}

    manager = JobManager(session_factory, runners={"audit": stage}, poll_interval=0.05)
    job = await manager.start("w-pause-end", "audit", params={})
    await asyncio.wait_for(held.wait(), timeout=15)
    await manager.pause(job.id)
    release.set()
    # The stage finishes during the pause: the job stays `paused`.
    await asyncio.sleep(0.3)
    paused = await manager.get(job.id)
    assert paused.status == "paused"
    assert paused.result is None, "jamais de bilan `done` posé sur une pause en cours"

    resumed = await manager.resume(job.id)
    assert resumed.status == "running"
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    assert (await manager.get(job.id)).status == "done"
    assert len(runs) == 2, "la reprise relance l'étape (idempotente) qui pose `done`"


async def test_done_cannot_overwrite_concurrent_pause(engine, monkeypatch) -> None:
    """BF-07: the pause can arrive after the recheck, never after `done`.

    The injection point is exactly the finalization call: the pause is
    committed before the `UPDATE ... WHERE status='running'`. The latter must then
    refuse the transition and leave the job paused, without a success report.
    """
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-pause-race")

    async def quick(ctx: Any) -> dict[str, Any]:
        del ctx
        return {"ok": True}

    manager = JobManager(session_factory, runners={"audit": quick}, poll_interval=0.05)
    original_finish = manager._finish_done

    async def pause_before_finish(job_id: int, result: dict[str, Any]) -> Any:
        paused = await manager.pause(job_id)
        assert paused.status == "paused"
        return await original_finish(job_id, result)

    monkeypatch.setattr(manager, "_finish_done", pause_before_finish)
    job = await manager.start("w-pause-race", "audit", params={})
    await asyncio.wait_for(manager.wait(job.id), timeout=15)

    paused = await manager.get(job.id)
    assert paused.status == "paused"
    assert paused.result is None

    # The resume no longer injects a pause: the idempotent stage can finish.
    monkeypatch.setattr(manager, "_finish_done", original_finish)
    await manager.resume(job.id)
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    assert (await manager.get(job.id)).status == "done"


# ------------------------------- progress: best-effort persistence, never fatal


async def test_gate_progress_swallows_db_errors_and_still_emits() -> None:
    """`jobs.progress` never kills the job (contract of `_watch_temporal_progress`).

    Pilot regression J1: an open write transaction on another
    SQLite connection makes the `jobs` UPDATE impossible (`database is locked`) -
    progress is then lost, never the job.
    """

    class _BrokenSession:
        async def __aenter__(self) -> _BrokenSession:
            return self

        async def __aexit__(self, *exc: object) -> bool:
            return False

        async def get(self, _model: object, _ident: object) -> object:
            return types.SimpleNamespace(progress=None)

        async def commit(self) -> None:
            raise sqlite3.OperationalError("database is locked")

    emitted: list[dict[str, Any]] = []

    async def _emit(work_id: str, event: dict[str, Any]) -> None:
        del work_id
        emitted.append(event)

    gate = _Gate(lambda: _BrokenSession(), 1, "w-test", _emit, poll_interval=0.05)
    await gate.progress({"phase": "réduction", "current": 1, "total": 1})
    assert emitted == [
        {"phase": "réduction", "current": 1, "total": 1, "kind": "job.progress", "job_id": 1}
    ]


async def test_gate_progress_logs_lock_failure_once(caplog) -> None:
    """A progress failure is logged once, without breaking the job."""

    class _BrokenSession:
        async def __aenter__(self) -> _BrokenSession:
            return self

        async def __aexit__(self, *exc: object) -> bool:
            return False

        async def get(self, _model: object, _ident: object) -> object:
            return types.SimpleNamespace(progress=None)

        async def commit(self) -> None:
            raise sqlite3.OperationalError("database is locked")

    emitted: list[dict[str, Any]] = []

    async def _emit(work_id: str, event: dict[str, Any]) -> None:
        del work_id
        emitted.append(event)

    gate = _Gate(lambda: _BrokenSession(), 7, "w-test", _emit, poll_interval=0.05)
    with caplog.at_level(logging.WARNING, logger="factory.orchestration.manager"):
        await gate.progress({"phase": "map", "current": 1, "total": 2})
        await gate.progress({"phase": "map", "current": 2, "total": 2})

    warnings = [
        record
        for record in caplog.records
        if record.levelno == logging.WARNING and record.name == "factory.orchestration.manager"
    ]
    assert len(warnings) == 1, "un seul avertissement par porte (pas de spam)"
    assert "database is locked" in warnings[0].getMessage()
    assert len(emitted) == 2, "les evenements SSE restent emis malgre l'echec"


async def test_gate_progress_persists_payload_column(engine) -> None:
    """Nominal path: the payload survives the reload (`jobs.progress` column)."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-prog")
    async with session_factory() as session:
        job = Job(work_id="w-prog", stage="prepass", status="running")
        session.add(job)
        await session.commit()
        job_id = job.id

    emitted: list[dict[str, Any]] = []

    async def _emit(work_id: str, event: dict[str, Any]) -> None:
        del work_id
        emitted.append(event)

    gate = _Gate(session_factory, job_id, "w-prog", _emit, poll_interval=0.05)
    await gate.progress({"phase": "gel", "current": 1, "total": 1, "message": "gel de la bible v0"})

    async with session_factory() as session:
        row = await session.get(Job, job_id)
        assert row is not None
        assert row.progress == {
            "phase": "gel",
            "current": 1,
            "total": 1,
            "message": "gel de la bible v0",
        }
    assert len(emitted) == 1
    assert emitted[0]["kind"] == "job.progress"


async def test_gate_progress_keeps_global_gauge_monotonic(engine) -> None:
    """F4: concurrent events never make the global gauge go backwards.

    The arrival order can be reversed (parallel units). The persisted value
    never drops below the maximum stored for the same job/stage; the
    phase and task changes are still written (sub-stage detail).
    """
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-monotone")
    async with session_factory() as session:
        job = Job(work_id="w-monotone", stage="translate", status="running")
        session.add(job)
        await session.commit()
        job_id = job.id

    emitted: list[dict[str, Any]] = []

    async def _emit(work_id: str, event: dict[str, Any]) -> None:
        del work_id
        emitted.append(event)

    gate = _Gate(session_factory, job_id, "w-monotone", _emit, poll_interval=0.05)
    await gate.progress(
        {
            "phase": "traduction",
            "current": 2,
            "total": 4,
            "overall": {"current": 5, "total": 9, "unit": "segments", "label": "translate"},
            "task": {"current": 2, "total": 4, "unit": "chapters", "label": "translation"},
        }
    )
    # Late arrival of a unit started earlier: lower gauge, but
    # different task/phase -> the sub-stage is written, the gauge is clamped.
    await gate.progress(
        {
            "phase": "couture",
            "current": 1,
            "total": 4,
            "overall": {"current": 3, "total": 9, "unit": "segments", "label": "translate"},
            "task": {"current": 1, "total": 4, "unit": "chapters", "label": "seam"},
        }
    )
    async with session_factory() as session:
        row = await session.get(Job, job_id)
        assert row is not None
        assert row.progress["phase"] == "couture"
        assert row.progress["overall"]["current"] == 5
        assert row.progress["task"] == {
            "current": 1,
            "total": 4,
            "unit": "chapters",
            "label": "seam",
        }
    # Valeur superieure : dernier ecrit gagne.
    await gate.progress(
        {
            "phase": "couture",
            "current": 3,
            "total": 4,
            "overall": {"current": 7, "total": 9, "unit": "segments", "label": "translate"},
            "task": {"current": 3, "total": 4, "unit": "chapters", "label": "seam"},
        }
    )
    # Legacy without `overall`: the legacy gauge does not go backwards either.
    await gate.progress({"phase": "traduction", "current": 3, "total": 4})
    await gate.progress({"phase": "traduction", "current": 1, "total": 4})

    async with session_factory() as session:
        row = await session.get(Job, job_id)
        assert row is not None
        assert row.progress["phase"] == "traduction"
        assert row.progress["current"] == 3

    overall_values = [int(event["overall"]["current"]) for event in emitted if "overall" in event]
    assert overall_values == [5, 5, 7]
    legacy_values = [int(event["current"]) for event in emitted if "overall" not in event]
    assert legacy_values == [3, 3]


async def test_gate_progress_outlives_a_concurrent_write_lock(tmp_path) -> None:
    """Real SQLite lock: the progress UPDATE waits for the open transaction.

    A session holds the write lock (flush without commit) while
    progress is written on a distinct connection - the lock timeout
    (`make_engine`) makes the UPDATE wait instead of raising `database is locked`.
    """
    from factory.db.engine import ensure_schema, make_engine
    from factory.db.orm import Work as WorkRow

    engine = make_engine(url=f"sqlite+aiosqlite:///{tmp_path / 'pilot.db'}")
    try:
        await ensure_schema(engine)
        session_factory = async_sessionmaker(engine, expire_on_commit=False)
        async with session_factory() as session:
            session.add(
                WorkRow(id="w-lock", title="T", source_language="zh-s", target_language="fr")
            )
            session.add(Job(work_id="w-lock", stage="prepass", status="running"))
            await session.commit()
        async with session_factory() as session:
            job_id = (await session.execute(select(Job.id))).scalar_one()

        emitted: list[dict[str, Any]] = []

        async def _emit(work_id: str, event: dict[str, Any]) -> None:
            del work_id
            emitted.append(event)

        gate = _Gate(session_factory, job_id, "w-lock", _emit, poll_interval=0.05)

        async with session_factory() as session:
            row = await session.get(Job, job_id)
            assert row is not None
            row.progress = {"phase": "avant"}
            await session.flush()

            async def _release_soon() -> None:
                await asyncio.sleep(0.2)
                await session.commit()

            release = asyncio.create_task(_release_soon())
            await gate.progress({"phase": "après", "current": 1, "total": 1})
            await release

        async with session_factory() as session:
            row = await session.get(Job, job_id)
            assert row is not None
            assert row.progress == {"phase": "après", "current": 1, "total": 1}
        assert len(emitted) == 1
    finally:
        await engine.dispose()
