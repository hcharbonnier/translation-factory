"""W2 : couche d'orchestration des jobs — pause/reprise/arrêt/relance/crash recovery."""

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
    assert done.result == {"units": 8, "model_switches": 0}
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


async def test_stop_active_stops_conflicting_job_and_starts(engine) -> None:
    """`stop_active` (« arrêter et lancer ») : le job conflictuel est arrêté, la nouvelle exécution part.

    Le travail déjà fait est conservé (idempotence, invariant 6) : les unités
    finalisées ne sont pas refaites en doublon, seul l'appel en vol est perdu.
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
    """Un job exécuté par un autre processus (CLI) garde le verrou : refus explicite.

    Son arrêt est coopératif (prochain point de contrôle) : le démarrage derrière
    l'arrêt laisserait deux exécutions écrire en parallèle. Refus **avant** tout
    arrêt — rien n'est tué, rien n'est lancé.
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
    """Étape tenue à l'entrée : l'arrêt (annulation de tâche) la termine."""

    async def stage(ctx: Any) -> dict[str, Any]:
        del ctx
        held.set()
        await release.wait()
        return {}

    return stage


async def test_stop_active_stops_every_confirmed_conflict(engine, monkeypatch) -> None:
    """`stop_active` arrête **tous** les conflits confirmés — pas seulement le premier.

    Le test porte sur l'arrêt multi-conflits, pas sur la matrice : depuis G-1
    (`audit` écrit des traductions) aucune paire de production n'est compatible,
    on rétablit donc **localement** l'ancienne paire `audit` + `translate` pour
    pouvoir placer deux jobs actifs, puis `pipeline` les verrouille toutes les
    deux.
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
    release = asyncio.Event()  # jamais levé : les arrêts coupent l'attente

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
    # Les deux conflits sont coupés ; `release` débloque les étapes de la
    # séquence qui réutilisent les mêmes exécutables factices.
    release.set()
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    assert (await manager.get(job.id)).status == "done"
    assert (await manager.get(first.id)).status == "canceled"
    assert (await manager.get(second.id)).status == "canceled"


async def test_stop_active_refuses_unconfirmed_conflicts(engine, monkeypatch) -> None:
    """L'arrêt est lié aux jobs **confirmés** (`stop_job_ids`) : jamais d'arrêt silencieux.

    Un conflit apparu entre l'affichage et la confirmation (ou non nommé dans le
    dialogue) n'est pas arrêté — refus explicite **avant** tout arrêt. Même
    paire compatible locale que le test précédent (matrice G-1).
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
    """Un conflit terminé pendant la prise de contrôle ne fait pas échouer le lancement.

    Le contrat tout-ou-rien porte **avant** le premier arrêt ; passé ce point,
    un conflit déjà terminé est sauté — jamais d'arrêts partiels suivis d'un
    échec du lancement.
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
            # « Fini » juste avant son arrêt : `stop` lèverait InvalidJobState.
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
    """Arrêt d'un job d'un autre processus : demande (`stopping`), verrou gardé.

    La prise d'effet (prochain point de contrôle de l'exécutant) libère seule le
    verrou — sinon le lancement suivant écrirait en parallèle de l'ancien
    processus. Un second arrêt avec `force` ferme la ligne (processus mort).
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
    """Debit LLM : un registre **partage** par toutes les passerelles du processus."""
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


@pytest.mark.parametrize("flag", ["canceled", "stopping"])
async def test_gate_raises_job_canceled(engine, flag: str) -> None:
    """Arrêt coopératif : le drapeau persisté est pris en compte à l'unité suivante.

    Cas du job lancé par un autre processus (pas de tâche locale à annuler) :
    c'est la lecture du statut qui arrête l'étape, entre deux unités. `stopping`
    est le drapeau posé par un arrêt demandé depuis un autre processus ; l'étape
    pose ensuite l'état final `canceled`.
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
        row.status = flag
        await session.commit()
    release.set()
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    assert (await manager.get(job.id)).status == "canceled"
    assert executed == [0]  # l'unité 1 n'a jamais commencé


# --------------------------------------- BF-05 : matrice de conflits + verrou atomique


async def test_conflict_matrix_refuses_unsafe_stage_pairs(engine) -> None:
    """BF-05 : pré-passe+traduction, pré-passe+audit et traduction+export sont incompatibles.

    La matrice de dépendances est explicite et sûre : par défaut tout est
    incompatible (doubles exécutions, bible en cours de modification pendant une
    traduction, export d'un état partiellement traduit). Depuis G-1, l'audit
    n'est plus une lecture seule (sa boucle fermée écrit des traductions) :
    aucune paire d'étapes de production n'est déclarée compatible.
    """
    from factory.orchestration.manager import STAGE_CONFLICTS

    # Symétrie de la matrice (BF-05) : un conflit déclaré dans un seul sens
    # serait un verrou asymétrique — une direction accepterait ce que l'autre
    # refuse. Le test détecte toute édition partielle de la matrice.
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

    # Traduction pendant une pré-passe : la bible est en cours de modification.
    with pytest.raises(InvalidJobState, match="incompatible"):
        await manager.start("w-matrix", "translate", params={})
    # Export pendant une pré-passe : glossaire figé, pas d'état partiel.
    with pytest.raises(InvalidJobState, match="incompatible"):
        await manager.start("w-matrix", "export", params={})
    # G-1 : l'audit écrit des traductions — il est verrouillé comme `translate`.
    with pytest.raises(InvalidJobState, match="incompatible"):
        await manager.start("w-matrix", "audit", params={})
    # Deux lancements de la même étape : un seul job accepté.
    with pytest.raises(InvalidJobState, match="déjà en cours"):
        await manager.start("w-matrix", "prepass", params={})

    await manager.stop(prepass_job.id)
    release.set()
    await asyncio.wait_for(manager.wait(prepass_job.id), timeout=15)


async def test_conflict_matrix_refuses_translate_during_export(engine) -> None:
    """BF-05 : `translate` et `export` ne tournent jamais ensemble."""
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
    """BF-05 : deux managers partageant la base — un seul job accepté.

    L'acquisition est **atomique** (verrou de ligne dans la transaction de
    création) : le second lancement voit le job du premier et est refusé — jamais
    deux exécutions concurrentes, même entre processus distincts.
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


# ------------------------------------------- BF-07 : finalisation vs état demandé


async def test_finalization_honors_pending_pause(engine) -> None:
    """BF-07 : jamais un `done` qui écrase une pause en fin d'étape.

    La pause est demandée pendant la dernière unité : la finalisation revérifie
    l'état demandé et laisse le job `paused` (jamais `done`). `resume()` relance
    l'étape — idempotente, elle ne refait rien — qui pose alors `done`.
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
    # L'étape se termine pendant la pause : le job reste `paused`.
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
    """BF-07 : la pause peut arriver après la revérification, jamais après `done`.

    Le point d'injection est exactement l'appel de finalisation : la pause est
    commitée avant le `UPDATE ... WHERE status='running'`. Celui-ci doit alors
    refuser la transition et laisser le job en pause, sans bilan de succès.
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

    # La reprise n'injecte plus de pause : l'étape idempotente peut finir.
    monkeypatch.setattr(manager, "_finish_done", original_finish)
    await manager.resume(job.id)
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    assert (await manager.get(job.id)).status == "done"


# ------------------------------- progression : persistance au mieux, jamais fatale


async def test_gate_progress_swallows_db_errors_and_still_emits() -> None:
    """`jobs.progress` ne tue jamais le job (contrat de `_watch_temporal_progress`).

    Régression pilote J1 : une transaction d'écriture ouverte sur une autre
    connexion SQLite rend l'UPDATE `jobs` impossible (`database is locked`) —
    la progression est alors perdue, jamais le job.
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
    """Un echec de progression est journalise une fois, sans casser le job."""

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
    """Chemin nominal : le payload survit au rechargement (colonne `jobs.progress`)."""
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
    """F4 : des evenements concurrents ne font jamais reculer la jauge globale.

    L'ordre d'arrivee peut etre inverse (unites paralleles). La valeur persistee
    ne descend jamais sous le maximum stocke pour le meme job/stage ; les
    changements de phase et de tache restent ecrits (detail de sous-etape).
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
    # Arrivee retardataire d'une unite demarree avant : jauge plus basse, mais
    # tache/phase differente -> la sous-etape est ecrite, la jauge est clampee.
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
    # Legacy sans `overall` : la jauge legacy ne recule pas non plus.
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
    """Verrou SQLite réel : l'UPDATE de progression attend la transaction ouverte.

    Une session détient le verrou d'écriture (flush sans commit) pendant que la
    progression s'écrit sur une connexion distincte — le timeout de verrou
    (`make_engine`) fait patienter l'UPDATE au lieu de lever `database is locked`.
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
