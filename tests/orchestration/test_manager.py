"""W2 : couche d'orchestration des jobs — pause/reprise/arrêt/relance/crash recovery."""

from __future__ import annotations

import asyncio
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
)
from factory.orchestration.temporal import TemporalBridge


async def seed_work(session_factory: Any, work_id: str) -> None:
    """Ligne `works` exigée par la FK `jobs.work_id` (comme après ingestion)."""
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
    """Étape simulée : une unité par index, inscrite avec une clé d'idempotence.

    Parité avec les pipelines réels : une unité déjà finalisée (clé présente en
    base) est sautée — c'est ce qui rend la reprise sans doublon après crash ou
    relance. `hold_at`/`held`/`release` : synchronisation déterministe du test
    (l'étape s'arrête *après* l'unité `hold_at`, en attendant `release`).
    """
    cfg = config if config is not None else {}

    async def stage(ctx: Any) -> dict[str, Any]:
        units = int(ctx.params.get("units", len(entered)))
        for i in range(units):
            await ctx.checkpoint()
            entered[i].set()
            key = f"unit-{ctx.work_id}-{i}"
            async with ctx.session_factory() as session:
                # Parité avec la passerelle LLM : la clé d'idempotence est
                # **consultée avant** tout travail — une unité déjà finalisée
                # n'est jamais refaite (zéro doublon après reprise ou relance).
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
    """(lignes inscrites, clés distinctes) — zéro doublon ⇔ égalité."""
    async with session_factory() as session:
        rows = (
            (await session.execute(select(LlmCall).where(LlmCall.run_id == f"fake-{work_id}")))
            .scalars()
            .all()
        )
    keys = [r.idempotency_key for r in rows]
    return len(keys), len(set(keys))


class FakeTemporal(TemporalBridge):
    """Pont Temporal factice : enregistre les signaux, résultat immédiat.

    `hanging=True` : le workflow ne se termine jamais tout seul — il faut
    l'annulation (`stop`) pour lever l'attente, comme le vrai Temporal
    (`WorkflowHandle.result()` lève `CancelledError` sur un workflow annulé).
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
        self._canceled.set()  # annulation du workflow

    async def result(self, workflow_id: str) -> dict[str, Any]:
        if self._hanging:
            await self._canceled.wait()  # workflow annulé (ou jamais terminé)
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
    await asyncio.wait_for(held.wait(), timeout=15)  # unité 3 terminée, étape en attente
    paused = await manager.pause(job.id)
    assert paused.status == "paused"
    release.set()
    await asyncio.sleep(0.3)  # le drapeau est consulté à l'unité suivante
    assert executed == [0, 1, 2, 3]  # aucune unité coupée, aucune reprise en doublon

    resumed = await manager.resume(job.id)
    assert resumed.status == "running"
    await asyncio.wait_for(manager.wait(job.id), timeout=15)

    done = await manager.get(job.id)
    assert done.status == "done"
    assert done.result == {"units": 8}
    assert await unit_rows(session_factory, "w-test") == (8, 8)


async def test_stop_interrupts_current_unit_and_rerun_completes(engine) -> None:
    """L'arrêt coupe l'unité en cours (arrêt dur) ; la relance termine sans doublon."""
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
    # L'unité en cours est interrompue : aucune unité ne démarre après l'arrêt.
    assert executed == [0, 1, 2], "l'arrêt a coupé l'unité en cours"

    rerun = await manager.rerun(job.id, triggered_by="admin")
    assert rerun.id != job.id
    assert rerun.stage == "prepass"
    await asyncio.wait_for(manager.wait(rerun.id), timeout=15)
    assert (await manager.get(rerun.id)).status == "done"
    assert await unit_rows(session_factory, "w-stop") == (6, 6)


async def test_stop_aborts_in_flight_request_and_launches_no_more(engine) -> None:
    """Arrêt dur : la requête en vol est abandonnée, rien n'est relancé après.

    Régression : l'arrêt était coopératif (drapeau lu entre deux unités) — les
    requêtes LLM en vol continuaient et les unités suivantes (réparations)
    étaient encore lancées après l'arrêt.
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
                await asyncio.sleep(30)  # « requête LLM » en cours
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

    # Redémarrage : un job orphelin (processus tué) est marqué échec, relançable.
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

    # Relance : les unités déjà finalisées ne sont pas refaites (clé d'idempotence).
    cfg["crash_after"] = None
    rerun = await manager.rerun(job.id)
    await asyncio.wait_for(manager.wait(rerun.id), timeout=15)
    assert (await manager.get(rerun.id)).status == "done"
    assert await unit_rows(session_factory, "w-crash") == (5, 5)


async def test_recover_does_not_reclaim_cli_jobs(engine) -> None:
    """`recover()` ne réclame pas les jobs exécutés par la CLI (autre processus).

    Un job CLI peut être en cours : le marquer en échec ferait croire à un arrêt
    et rouvrirait le verrou « étape déjà en cours » (double exécution). Un job
    orphelin de ce processus reste lui repris.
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
    await asyncio.sleep(0.1)  # le workflow démarre et reste en cours

    assert (await manager.pause(job.id)).status == "paused"
    assert (await manager.resume(job.id)).status == "running"
    assert (await manager.stop(job.id)).status == "canceled"
    assert ("pause", "book-w-sig") in bridge.calls
    assert ("resume", "book-w-sig") in bridge.calls
    assert ("stop", "book-w-sig") in bridge.calls
    # L'annulation du workflow termine le job en `canceled` (pas `failed`).
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    assert (await manager.get(job.id)).status == "canceled"


async def test_temporal_progress_polled_from_db(engine) -> None:
    """W6 fine : le mode durable diffuse la progression (relecture de la base)."""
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
    await asyncio.sleep(1.2)  # première relecture (cadence ≥ 0,5 s)

    running = await manager.get(job.id)
    assert running.progress is not None
    assert running.progress["phase"] == "traduction"
    assert running.progress["current"] == 1  # chapitre 1 finalisé
    assert running.progress["total"] == 2
    assert running.progress["message"] == "via Temporal"

    task = manager._tasks.get(job.id)
    if task is not None:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


async def test_llm_limiter_shared_across_gateways(engine) -> None:
    """Plafond LLM : un sémaphore **partagé**, jamais dérivé par passerelle.

    Sans partage, chaque job doublait le plafond (`FACTORY_LLM_MAX_CONCURRENCY`).
    """
    from factory.config import get_settings

    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    settings = get_settings().model_copy(update={"llm_max_concurrency": 2})
    manager = JobManager(session_factory, settings=settings, poll_interval=0.05)
    first = manager.gateway("prepass-w1")
    second = manager.gateway("translate-w1")
    assert first.limiter is not None
    assert first.limiter is second.limiter
    assert manager.llm_limiter is first.limiter

    unlimited = JobManager(
        session_factory,
        settings=get_settings().model_copy(update={"llm_max_concurrency": 0}),
        poll_interval=0.05,
    )
    assert unlimited.gateway("prepass-w1").limiter is None, "0 = illimité"


async def test_progress_persisted_and_emitted(engine) -> None:
    """Progression d'une étape : persistée sur le job + diffusée en SSE (W6)."""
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
    # La dernière progression survit au job (consultable au rechargement).
    assert done.progress == {"phase": "map", "current": 3, "total": 3}

    kinds = []
    while not queue.empty():
        event = queue.get_nowait()
        if event.get("kind") == "job.progress" and "phase" in event:
            kinds.append(event)
    assert len(kinds) == 2
    assert kinds[0]["message"] == "c0001"
    assert kinds[1]["current"] == 3


async def test_gate_raises_job_canceled(engine) -> None:
    """Arrêt coopératif : le drapeau persisté est pris en compte à l'unité suivante.

    Cas du job lancé par un autre processus (pas de tâche locale à annuler) :
    c'est la lecture du statut qui arrête l'étape, entre deux unités.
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
    # Le statut est posé directement en base : on simule un arrêt demandé par
    # un autre processus (pas d'annulation de tâche possible ici).
    async with session_factory() as session:
        row = await session.get(Job, job.id)
        assert row is not None
        row.status = "canceled"
        await session.commit()
    release.set()
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    assert (await manager.get(job.id)).status == "canceled"
    assert executed == [0]  # l'unité 1 n'a jamais commencé
