"""Pipeline complet : **séquence de jobs ordinaires** pilotée par un coordinateur.

Le job `pipeline` ne fait plus tourner les étapes en processus : il crée, une
étape à la fois, un job ordinaire (même ligne `jobs`, même progression, même
SSE) et attend son état final. Les sauts « déjà fait et valide » restent
identiques à l'ancienne chaîne (`pipeline_plan` / `pipeline_stage_skip_reason`),
recalculés depuis la base juste avant chaque étape.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.config import Settings
from factory.db.orm import Chapter, Job, Run, Segment, Translation
from factory.db.orm import Work as WorkRow
from factory.orchestration.manager import (
    SEQUENCE_MARKER,
    InvalidJobState,
    JobManager,
)
from factory.orchestration.stages import (
    StageContext,
    _export_params_key,
    _translation_has_stale_window,
    _work_inputs_stamp,
    pipeline_plan,
    run_pipeline_stage,
)
from tests.helpers import default_models


async def seed_work(session_factory: Any, work_id: str, *, chapters: int = 1) -> None:
    async with session_factory() as session:
        session.add(
            WorkRow(id=work_id, title="T", source_language="zh-s", target_language="fr")
        )
        for index in range(1, chapters + 1):
            session.add(
                Chapter(id=f"{work_id}.c{index:04d}", work_id=work_id, index=index, status="ingested")
            )
        await session.commit()


async def seed_translated_chapter(
    session_factory: Any, work_id: str, *, status: str = "translated"
) -> None:
    """Œuvre avec un chapitre traduit : un segment avec traduction finale (`accepted`)."""
    async with session_factory() as session:
        session.add(
            WorkRow(id=work_id, title="T", source_language="zh-s", target_language="fr")
        )
        session.add(
            Chapter(id=f"{work_id}.c0001", work_id=work_id, index=1, status=status, segment_count=1)
        )
        session.add(
            Segment(
                id=f"{work_id}.c0001.s0001",
                chapter_id=f"{work_id}.c0001",
                index=1,
                source_text="源",
                source_hash="h",
                char_count=1,
            )
        )
        await session.commit()
    async with session_factory() as session:
        session.add(
            Translation(
                segment_id=f"{work_id}.c0001.s0001",
                attempt=1,
                texte="source",
                context_hash="c",
                idempotency_key="k1",
                status="accepted",
            )
        )
        await session.commit()


async def seed_frozen_prepass(
    session_factory: Any,
    work_id: str,
    *,
    finished_at: datetime | None = None,
    coverage: list[int] | None = None,
) -> None:
    """Manifeste de gel de pré-passe (`_freeze`, fin de pré-passe réussie)."""
    async with session_factory() as session:
        if coverage is None:
            coverage = sorted(
                (
                    await session.execute(
                        select(Chapter.index).where(Chapter.work_id == work_id)
                    )
                ).scalars()
            )
        session.add(
            Run(
                id=f"prepass-{work_id}#1",
                status="frozen",
                finished_at=finished_at or datetime.now(UTC),
                coverage=coverage,
            )
        )
        await session.commit()


async def seed_done_job(
    session_factory: Any, work_id: str, stage: str, result: dict[str, Any]
) -> None:
    async with session_factory() as session:
        session.add(
            Job(work_id=work_id, stage=stage, status="done", params={}, result=result)
        )
        await session.commit()


def make_stage(
    name: str,
    calls: list[tuple[str, dict[str, Any]]],
    *,
    fail: bool = False,
    hold_at: str | None = None,
    held: asyncio.Event | None = None,
    release: asyncio.Event | None = None,
    side_effect: Any = None,
) -> Any:
    """Étape factice : journalise `(nom, params reçus)` et peut échouer ou attendre."""

    async def stage(ctx: Any) -> dict[str, Any]:
        calls.append((name, dict(ctx.params)))
        await ctx.checkpoint()
        if name == hold_at and held is not None and release is not None:
            held.set()
            await release.wait()
        if side_effect is not None:
            await side_effect()
        if fail:
            raise RuntimeError(f"panne simulée ({name})")
        return {name: True}

    return stage


def make_manager(
    session_factory: Any,
    stages: dict[str, Any],
    *,
    temporal: Any = None,
) -> JobManager:
    runners = {"pipeline": run_pipeline_stage, **stages}
    return JobManager(
        session_factory, runners=runners, temporal=temporal, poll_interval=0.05
    )


def named(stages: dict[str, Any], calls: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    return {name: make_stage(name, calls) for name in stages}


async def sequence_children(manager: JobManager, coordinator_id: int) -> list[Job]:
    """Jobs créés par la séquence (ids postérieurs au coordinateur)."""
    jobs = await manager.list_jobs((await manager.get(coordinator_id)).work_id)
    return [
        job for job in jobs if job.id > coordinator_id and job.stage != "pipeline"
    ]


async def test_sequence_creates_ordinary_child_jobs_in_order_with_per_stage_params(
    engine,
) -> None:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-chain", chapters=2)
    calls: list[tuple[str, dict[str, Any]]] = []
    manager = make_manager(
        session_factory,
        named(("ingest", "prepass", "translate", "audit", "export"), calls),
    )

    job = await manager.start_sequence(
        "w-chain",
        params={
            "prepass": {"concurrency": 2},
            "translate": {"only_chapters": [1]},
            "export": {"glossary": False},
            "force": True,
        },
        triggered_by="admin",
    )
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    done = await manager.get(job.id)

    assert done.status == "done"
    # L'œuvre a déjà des chapitres : `ingest` (destructrice) n'est jamais rejouée ;
    # `force` neutralise les sauts — les quatre étapes de production tournent.
    assert [name for name, _ in calls] == ["prepass", "translate", "audit", "export"]
    params = dict(calls)
    assert params["prepass"] == {"concurrency": 2}
    assert params["translate"] == {"only_chapters": [1], "force": True}
    assert params["export"] == {"glossary": False}
    assert params["audit"] == {}

    # Chaque étape est un job ordinaire, dans l'ordre, avec ses paramètres.
    children = await sequence_children(manager, job.id)
    assert [child.stage for child in children] == [
        "prepass",
        "translate",
        "audit",
        "export",
    ]
    assert [child.params for child in children] == [
        params["prepass"],
        params["translate"],
        params["audit"],
        params["export"],
    ]
    assert all(child.status == "done" for child in children)

    assert done.result is not None
    assert done.result["sequence"] is True
    assert done.result["work_id"] == "w-chain"
    assert done.result["steps"] == 4
    assert done.result["completed"] == "prepass → translate → audit → export"
    assert done.result["skipped"] == "ingest"
    assert set(done.result["results"]) == {"prepass", "translate", "audit", "export"}
    assert done.result["children"]["prepass"] == children[0].id


async def test_sequence_runs_ingest_when_work_has_no_chapter(engine) -> None:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-empty", chapters=0)
    calls: list[tuple[str, dict[str, Any]]] = []

    async def ingest_output() -> None:
        # Parité avec la vraie ingestion : l'IR naît avec des chapitres `ingested`.
        async with session_factory() as session:
            session.add(
                Chapter(id="w-empty.c0001", work_id="w-empty", index=1, status="ingested")
            )
            await session.commit()

    manager = make_manager(
        session_factory,
        {
            **named(("prepass", "translate", "audit", "export"), calls),
            "ingest": make_stage("ingest", calls, side_effect=ingest_output),
        },
    )

    job = await manager.start_sequence("w-empty", params={})
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    done = await manager.get(job.id)

    assert done.status == "done"
    assert [name for name, _ in calls] == ["ingest", "prepass", "translate", "audit", "export"]
    assert done.result is not None
    assert done.result["completed"] == "ingest → prepass → translate → audit → export"
    assert "skipped" not in done.result


async def test_sequence_stops_at_first_error_and_reports_the_stage(engine) -> None:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-fail")
    calls: list[tuple[str, dict[str, Any]]] = []
    manager = make_manager(
        session_factory,
        {
            **named(("prepass", "audit", "export"), calls),
            "translate": make_stage("translate", calls, fail=True),
        },
    )

    job = await manager.start_sequence("w-fail", params={})
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    failed = await manager.get(job.id)

    assert failed.status == "failed"
    assert [name for name, _ in calls] == ["prepass", "translate"]
    assert "translate" in (failed.error or "")
    assert "panne simulée" in (failed.error or "")
    # Aucune étape ultérieure ne démarre — aucun job enfant créé après l'échec.
    children = await sequence_children(manager, job.id)
    assert [child.stage for child in children] == ["prepass", "translate"]


async def test_sequence_skips_steps_done_and_valid(engine) -> None:
    """Tout est déjà fait et valide → la séquence n'exécute rien (aucune reprise à zéro)."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_translated_chapter(session_factory, "w-done")
    await seed_frozen_prepass(session_factory, "w-done")
    async with session_factory() as session:
        audit_stamp = await _work_inputs_stamp(session, "w-done")
        export_stamp = await _work_inputs_stamp(
            session, "w-done", params_key=_export_params_key({})
        )
    await seed_done_job(session_factory, "w-done", "audit", {"inputs": audit_stamp})
    await seed_done_job(session_factory, "w-done", "export", {"inputs": export_stamp})

    calls: list[tuple[str, dict[str, Any]]] = []
    manager = make_manager(
        session_factory,
        named(("ingest", "prepass", "translate", "audit", "export"), calls),
    )

    job = await manager.start_sequence("w-done", params={})
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    done = await manager.get(job.id)

    assert done.status == "done"
    assert calls == []
    assert await sequence_children(manager, job.id) == []
    assert done.result is not None
    assert done.result["steps"] == 0
    assert "completed" not in done.result
    assert done.result["skipped"] == "ingest, prepass, translate, audit, export"


async def test_sequence_skips_are_recomputed_after_each_child(engine) -> None:
    """L'audit est recalcule **apres** la traduction (entrées changées)."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_translated_chapter(session_factory, "w-edit")
    await seed_frozen_prepass(session_factory, "w-edit")
    async with session_factory() as session:
        audit_stamp = await _work_inputs_stamp(session, "w-edit")
    await seed_done_job(session_factory, "w-edit", "audit", {"inputs": audit_stamp})

    async with session_factory() as session:
        session.add(
            Translation(
                segment_id="w-edit.c0001.s0001",
                attempt=2,
                texte="édité",
                context_hash="c",
                idempotency_key="human:w-edit.c0001.s0001:2",
                model="human",
                status="accepted",
            )
        )
        await session.commit()

    calls: list[tuple[str, dict[str, Any]]] = []
    manager = make_manager(
        session_factory,
        {
            **named(("prepass", "translate", "export"), calls),
            "audit": make_stage("audit", calls),
        },
    )

    job = await manager.start_sequence("w-edit", params={})
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    done = await manager.get(job.id)

    assert done.status == "done"
    assert [name for name, _ in calls] == ["audit", "export"]
    assert done.result is not None
    assert "prepass, translate" in done.result["skipped"]


async def test_sequence_rederives_prepass_after_reingestion(engine) -> None:
    """Un manifeste de gel antérieur au remplacement d'IR ne couvre plus le texte."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-reingest")
    await seed_frozen_prepass(
        session_factory,
        "w-reingest",
        finished_at=datetime.now(UTC) - timedelta(days=1),
    )
    calls: list[tuple[str, dict[str, Any]]] = []
    manager = make_manager(
        session_factory,
        named(("prepass", "translate", "audit", "export"), calls),
    )

    job = await manager.start_sequence(
        "w-reingest", params={"translate": {"force": True}}
    )
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    done = await manager.get(job.id)

    assert done.status == "done"
    assert [name for name, _ in calls] == ["prepass", "translate", "audit", "export"]


async def test_sequence_retranslates_stale_chapters(engine) -> None:
    """Chapitre `stale` (invalidation) : la traduction reste à faire malgré les finales."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_translated_chapter(session_factory, "w-stale", status="stale")
    await seed_frozen_prepass(session_factory, "w-stale")
    calls: list[tuple[str, dict[str, Any]]] = []
    manager = make_manager(
        session_factory,
        {
            **named(("prepass", "audit", "export"), calls),
            "translate": make_stage("translate", calls),
        },
    )

    job = await manager.start_sequence("w-stale", params={})
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    done = await manager.get(job.id)

    assert done.status == "done"
    assert [name for name, _ in calls] == ["translate", "audit", "export"]
    assert done.result is not None
    assert "prepass" in done.result["skipped"]


async def test_sequence_rejects_partial_prepass_coverage(engine) -> None:
    """BF-03 : une pré-passe échantillonnée (pilote) n'est jamais « déjà faite »."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-partial", chapters=3)
    await seed_frozen_prepass(session_factory, "w-partial", coverage=[1])
    calls: list[tuple[str, dict[str, Any]]] = []
    manager = make_manager(
        session_factory, named(("prepass", "translate", "audit", "export"), calls)
    )

    job = await manager.start_sequence("w-partial", params={})
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    done = await manager.get(job.id)

    assert done.status == "done"
    assert [name for name, _ in calls] == ["prepass", "translate", "audit", "export"]


async def test_sequence_accepts_coverage_matching_restricted_run(engine) -> None:
    """BF-03 : la couverture existante suffit pour le **run demandé** : pré-passe sautée."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-restrict", chapters=3)
    await seed_frozen_prepass(session_factory, "w-restrict", coverage=[1])
    calls: list[tuple[str, dict[str, Any]]] = []
    manager = make_manager(
        session_factory, named(("prepass", "translate", "audit", "export"), calls)
    )

    job = await manager.start_sequence(
        "w-restrict", params={"translate": {"only_chapters": [1]}}
    )
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    done = await manager.get(job.id)

    assert done.status == "done"
    assert [name for name, _ in calls] == ["translate", "audit", "export"]


async def test_second_sequence_is_refused_while_one_is_active(engine) -> None:
    """Au plus une séquence active par œuvre (le coordinateur verrouille `pipeline`)."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-one")
    calls: list[tuple[str, dict[str, Any]]] = []
    held, release = asyncio.Event(), asyncio.Event()
    manager = make_manager(
        session_factory,
        {
            **named(("translate", "audit", "export"), calls),
            "prepass": make_stage("prepass", calls, hold_at="prepass", held=held, release=release),
        },
    )

    job = await manager.start_sequence("w-one", params={})
    await asyncio.wait_for(held.wait(), timeout=15)
    with pytest.raises(InvalidJobState):
        await manager.start_sequence("w-one", params={})
    with pytest.raises(InvalidJobState):
        await manager.start("w-one", "pipeline", params={})

    await manager.stop(job.id)
    release.set()
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    assert (await manager.get(job.id)).status == "canceled"


async def test_manual_stage_refused_during_sequence_and_own_child_allowed(
    engine,
) -> None:
    """Le lancement manuel reste confiné ; seul l'enfant du coordinateur passe."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-lock")
    calls: list[tuple[str, dict[str, Any]]] = []
    held, release = asyncio.Event(), asyncio.Event()
    manager = make_manager(
        session_factory,
        {
            **named(("translate", "audit", "export"), calls),
            "prepass": make_stage("prepass", calls, hold_at="prepass", held=held, release=release),
        },
    )

    job = await manager.start_sequence("w-lock", params={})
    await asyncio.wait_for(held.wait(), timeout=15)

    children = await sequence_children(manager, job.id)
    assert [child.stage for child in children] == ["prepass"]
    assert children[0].status == "running"

    with pytest.raises(InvalidJobState):
        await manager.start("w-lock", "translate", params={})

    await manager.stop(job.id)
    release.set()
    await asyncio.wait_for(manager.wait(job.id), timeout=15)


async def test_parent_job_id_must_be_a_sequence_coordinator_of_the_same_work(
    engine,
) -> None:
    """L'id parent interne ne permet pas de contourner un conflit inter-œuvres."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-parent")
    await seed_work(session_factory, "w-other")
    async with session_factory() as session:
        other_coordinator = Job(
            work_id="w-other",
            stage="pipeline",
            status="running",
            params={SEQUENCE_MARKER: True},
        )
        plain_job = Job(work_id="w-parent", stage="prepass", status="running", params={})
        session.add_all([other_coordinator, plain_job])
        await session.commit()
        other_id, plain_id = other_coordinator.id, plain_job.id

    calls: list[tuple[str, dict[str, Any]]] = []
    manager = make_manager(
        session_factory, named(("prepass", "translate", "audit", "export"), calls)
    )
    with pytest.raises(InvalidJobState):
        await manager.start("w-parent", "translate", params={}, parent_job_id=other_id)
    with pytest.raises(InvalidJobState):
        await manager.start("w-parent", "translate", params={}, parent_job_id=plain_id)
    assert calls == []


async def test_stop_cancels_current_child_and_prevents_next(engine) -> None:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-stop")
    calls: list[tuple[str, dict[str, Any]]] = []
    held, release = asyncio.Event(), asyncio.Event()
    manager = make_manager(
        session_factory,
        {
            **named(("prepass", "audit", "export"), calls),
            "translate": make_stage(
                "translate", calls, hold_at="translate", held=held, release=release
            ),
        },
    )

    job = await manager.start_sequence("w-stop", params={})
    await asyncio.wait_for(held.wait(), timeout=15)
    stopped = await manager.stop(job.id)
    release.set()
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    final = await manager.get(job.id)

    assert stopped.status == "canceled"
    assert final.status == "canceled"
    assert not final.error
    assert [name for name, _ in calls] == ["prepass", "translate"]
    children = await sequence_children(manager, job.id)
    assert [child.stage for child in children] == ["prepass", "translate"]
    assert next(child for child in children if child.stage == "translate").status == "canceled"


async def test_pause_and_resume_proxy_to_the_current_child(engine) -> None:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-pause")
    calls: list[tuple[str, dict[str, Any]]] = []
    held, release = asyncio.Event(), asyncio.Event()
    manager = make_manager(
        session_factory,
        {
            **named(("prepass", "audit", "export"), calls),
            "translate": make_stage(
                "translate", calls, hold_at="translate", held=held, release=release
            ),
        },
    )

    job = await manager.start_sequence("w-pause", params={})
    await asyncio.wait_for(held.wait(), timeout=15)
    paused = await manager.pause(job.id)
    child = next(
        child
        for child in await sequence_children(manager, job.id)
        if child.stage == "translate"
    )
    assert paused.status == "paused"
    assert (await manager.get(child.id)).status == "paused"

    resumed = await manager.resume(job.id)
    assert resumed.status == "running"
    assert (await manager.get(child.id)).status == "running"
    # La tâche de l'enfant est restée vivante : la reprise ne la rejoue pas.
    assert [name for name, _ in calls] == ["prepass", "translate"]

    release.set()
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    assert (await manager.get(job.id)).status == "done"
    assert [name for name, _ in calls] == ["prepass", "translate", "audit", "export"]


async def test_recovery_fails_active_sequence_without_stranding_child(engine) -> None:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-recover")
    async with session_factory() as session:
        coordinator = Job(
            work_id="w-recover",
            stage="pipeline",
            status="running",
            params={SEQUENCE_MARKER: True},
            progress={"sequence": {"current_stage": "prepass", "current_child": 2}},
        )
        child = Job(work_id="w-recover", stage="prepass", status="running", params={})
        session.add_all([coordinator, child])
        await session.commit()
        coordinator_id, child_id = coordinator.id, child.id

    calls: list[tuple[str, dict[str, Any]]] = []
    manager = make_manager(
        session_factory, named(("prepass", "translate", "audit", "export"), calls)
    )

    recovered = await manager.recover()
    assert set(recovered) == {coordinator_id, child_id}
    assert (await manager.get(coordinator_id)).status == "failed"
    assert "séquence interrompue" in ((await manager.get(coordinator_id)).error or "")
    assert (await manager.get(child_id)).status == "failed"
    assert not [
        job for job in await manager.list_jobs("w-recover") if job.status in ("pending", "running")
    ]

    # L'œuvre reste immédiatement re-lançable.
    job = await manager.start_sequence("w-recover", params={})
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    assert (await manager.get(job.id)).status == "done"


class FakeTemporal:
    """Pont Temporal minimal : `translate` durable se termine immédiatement."""

    def __init__(self) -> None:
        self.params: dict[str, Any] | None = None
        self.started: list[str] = []
        self.stopped: list[str] = []

    async def start(self, workflow_id: str, work_id: str, params: dict[str, Any]) -> None:
        del work_id
        self.started.append(workflow_id)
        self.params = dict(params)

    async def pause(self, workflow_id: str) -> None:
        del workflow_id

    async def resume(self, workflow_id: str) -> None:
        del workflow_id

    async def stop(self, workflow_id: str) -> None:
        self.stopped.append(workflow_id)

    async def result(self, workflow_id: str) -> dict[str, Any]:
        return {"work_id": workflow_id, "temporal": True}

    async def probe(self) -> Any:
        return None


async def test_recovery_cancels_temporal_child_workflow(engine) -> None:
    """Un enfant durable ne doit pas survivre au redémarrage sous une ligne failed."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-rec-temp")
    async with session_factory() as session:
        coordinator = Job(
            work_id="w-rec-temp",
            stage="pipeline",
            status="running",
            triggered_by="admin",
            params={SEQUENCE_MARKER: True},
            progress={"sequence": {"current_stage": "translate"}},
        )
        child = Job(
            work_id="w-rec-temp",
            stage="translate",
            status="running",
            triggered_by="admin",
            params={"temporal": True},
            workflow_id="book-w-rec-temp",
        )
        session.add_all([coordinator, child])
        await session.commit()
        coordinator_id, child_id = coordinator.id, child.id

    calls: list[tuple[str, dict[str, Any]]] = []
    bridge = FakeTemporal()
    manager = make_manager(
        session_factory,
        named(("prepass", "translate", "audit", "export"), calls),
        temporal=bridge,
    )

    recovered = await manager.recover()
    assert set(recovered) == {coordinator_id, child_id}
    # Le workflow Temporal est annulé **avant** la fermeture de la ligne.
    assert bridge.stopped == ["book-w-rec-temp"]
    assert (await manager.get(coordinator_id)).status == "failed"
    assert (await manager.get(child_id)).status == "failed"
    assert not [
        job
        for job in await manager.list_jobs("w-rec-temp")
        if job.status in ("pending", "running", "paused", "stopping")
    ]

    # L'œuvre reste immédiatement re-lançable (l'ancien enfant est fermé).
    job = await manager.start_sequence(
        "w-rec-temp", params={"translate": {"force": True}}
    )
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    assert (await manager.get(job.id)).status == "done"


async def test_stop_during_in_flight_child_creation_cancels_the_child(
    engine, monkeypatch
) -> None:
    """Un arrêt commité pendant `start()` ferme l'enfant créé : aucun orphelin."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-race-start")
    calls: list[tuple[str, dict[str, Any]]] = []
    held, release = asyncio.Event(), asyncio.Event()
    manager = make_manager(
        session_factory,
        {
            **named(("translate", "audit", "export"), calls),
            "prepass": make_stage("prepass", calls, hold_at="prepass", held=held, release=release),
        },
    )
    real_start = manager.start
    raced = False

    async def racing_start(work_id: str, stage: str, **kwargs: Any) -> Job:
        nonlocal raced
        child = await real_start(work_id, stage, **kwargs)
        parent = kwargs.get("parent_job_id")
        if parent is not None and not raced:
            raced = True
            # Simule l'arrêt du coordinateur commité pendant l'attente de `start()`.
            await manager._update(parent, status="canceled", finished=True)
        return child

    monkeypatch.setattr(manager, "start", racing_start)
    job = await manager.start_sequence("w-race-start", params={})
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    release.set()

    assert (await manager.get(job.id)).status == "canceled"
    children = await sequence_children(manager, job.id)
    assert [child.stage for child in children] == ["prepass"]
    assert children[0].status == "canceled"


def make_direct_ctx(
    session_factory: Any,
    work_id: str,
    params: dict[str, Any],
    runners: dict[str, Any],
    tmp_path: Any,
) -> StageContext:
    async def gateway_factory(run_id: str) -> Any:
        raise AssertionError(f"passerelle non utilisée : {run_id}")

    return StageContext(
        work_id=work_id,
        params=params,
        session_factory=session_factory,
        settings=Settings(artifacts_dir=str(tmp_path)),
        gateway_factory=gateway_factory,
        runners=runners,
    )


async def test_in_process_runner_keeps_skip_semantics(engine, tmp_path) -> None:
    """Les appelants directs de `run_pipeline_stage` gardent les mêmes sauts."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_translated_chapter(session_factory, "w-direct-done")
    await seed_frozen_prepass(session_factory, "w-direct-done")
    async with session_factory() as session:
        audit_stamp = await _work_inputs_stamp(session, "w-direct-done")
        export_stamp = await _work_inputs_stamp(
            session, "w-direct-done", params_key=_export_params_key({})
        )
    await seed_done_job(session_factory, "w-direct-done", "audit", {"inputs": audit_stamp})
    await seed_done_job(session_factory, "w-direct-done", "export", {"inputs": export_stamp})

    calls: list[tuple[str, dict[str, Any]]] = []
    runners = named(("ingest", "prepass", "translate", "audit", "export"), calls)
    summary = await run_pipeline_stage(
        make_direct_ctx(session_factory, "w-direct-done", {}, runners, tmp_path)
    )

    assert calls == []
    assert summary["steps"] == 0
    assert summary["skipped"] == "ingest, prepass, translate, audit, export"
    assert "completed" not in summary


async def test_in_process_runner_keeps_fail_fast_semantics(engine, tmp_path) -> None:
    """Les appelants directs gardent l'arrêt à la première étape en échec."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-direct-fail")
    calls: list[tuple[str, dict[str, Any]]] = []
    runners = {
        **named(("translate", "audit", "export"), calls),
        "prepass": make_stage("prepass", calls, fail=True),
    }

    with pytest.raises(RuntimeError, match="prepass"):
        await run_pipeline_stage(
            make_direct_ctx(session_factory, "w-direct-fail", {}, runners, tmp_path)
        )

    assert [name for name, _ in calls] == ["prepass"]


async def test_sequence_accepts_temporal_translate_as_ordinary_child(engine) -> None:
    """La séquence accepte `translate.temporal` : elle attend la ligne finale du job."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-temporal")
    calls: list[tuple[str, dict[str, Any]]] = []
    bridge = FakeTemporal()
    manager = make_manager(
        session_factory,
        {
            **named(("prepass", "audit", "export"), calls),
            "translate": make_stage("translate", calls),
        },
        temporal=bridge,
    )

    job = await manager.start_sequence(
        "w-temporal", params={"translate": {"temporal": True}}
    )
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    done = await manager.get(job.id)

    assert done.status == "done"
    assert bridge.params == {"temporal": True}
    assert bridge.started == ["book-w-temporal"]
    assert [name for name, _ in calls] == ["prepass", "audit", "export"]
    translate = next(
        child
        for child in await sequence_children(manager, job.id)
        if child.stage == "translate"
    )
    assert translate.status == "done"
    assert translate.params == {"temporal": True}


async def test_temporal_runner_does_not_start_workflow_after_cancel(engine) -> None:
    """Une ligne déjà annulée ne peut pas lancer un workflow Temporal."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-temp-cancel")
    async with session_factory() as session:
        job = Job(
            work_id="w-temp-cancel",
            stage="translate",
            status="canceled",
            params={"temporal": True},
            workflow_id="book-w-temp-cancel",
        )
        session.add(job)
        await session.commit()
        job_id = job.id

    bridge = FakeTemporal()
    manager = make_manager(
        session_factory, named(("translate",), []), temporal=bridge
    )
    await manager._run_temporal(job_id)

    assert bridge.started == []
    assert (await manager.get(job_id)).status == "canceled"


async def test_sequence_failure_stops_active_child(engine, monkeypatch) -> None:
    """Une erreur de la séquence ferme l'enfant actif (aucun orphelin)."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-seq-boom")
    calls: list[tuple[str, dict[str, Any]]] = []
    manager = make_manager(
        session_factory, named(("prepass", "translate", "audit", "export"), calls)
    )

    async def boom(child_id: int) -> Job:
        raise RuntimeError(f"panne de veille ({child_id})")

    monkeypatch.setattr(manager, "_wait_child_final", boom)
    job = await manager.start_sequence("w-seq-boom", params={})
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    failed = await manager.get(job.id)

    assert failed.status == "failed"
    assert "panne de veille" in (failed.error or "")
    children = await sequence_children(manager, job.id)
    assert len(children) == 1
    assert children[0].status == "canceled"
    assert not [
        row
        for row in await manager.list_jobs("w-seq-boom")
        if row.status in ("pending", "running", "paused", "stopping")
    ]


async def test_stop_sequence_does_not_overwrite_completed_coordinator(engine) -> None:
    """Un arrêt tardif ne réécrit jamais un coordinateur `done` en `canceled`."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-seq-done-stop")
    async with session_factory() as session:
        job = Job(
            work_id="w-seq-done-stop",
            stage="pipeline",
            status="done",
            params={SEQUENCE_MARKER: True},
            result={"steps": 0, "completed": ""},
        )
        session.add(job)
        await session.commit()
        job_id = job.id

    manager = make_manager(
        session_factory, named(("prepass", "translate", "audit", "export"), [])
    )
    with pytest.raises(InvalidJobState):
        await manager.stop(job_id)

    final = await manager.get(job_id)
    assert final.status == "done"
    assert final.result == {"steps": 0, "completed": ""}


async def test_paused_before_start_does_not_run_stage(engine) -> None:
    """Un job mis en pause avant le démarrage de sa tâche ne s'exécute pas."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-paused-start")
    calls: list[tuple[str, dict[str, Any]]] = []
    manager = make_manager(session_factory, named(("prepass",), calls))
    async with session_factory() as session:
        job = Job(
            work_id="w-paused-start",
            stage="prepass",
            status="paused",
            params={},
        )
        session.add(job)
        await session.commit()
        job_id = job.id

    await manager._run_local(job_id)

    assert calls == []
    assert (await manager.get(job_id)).status == "paused"


async def test_pipeline_plan_accepts_temporal_while_in_process_runner_refuses(
    engine, tmp_path
) -> None:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-plan-temporal")
    plan = await pipeline_plan(
        session_factory, "w-plan-temporal", {"translate": {"temporal": True}}
    )
    assert plan.translate_options == {"temporal": True}

    async def gateway_factory(run_id: str) -> Any:
        raise AssertionError(f"passerelle non utilisée : {run_id}")

    ctx = StageContext(
        work_id="w-plan-temporal",
        params={"translate": {"temporal": True}},
        session_factory=session_factory,
        settings=Settings(artifacts_dir=str(tmp_path)),
        gateway_factory=gateway_factory,
    )
    with pytest.raises(ValueError, match="durable"):
        await run_pipeline_stage(ctx)


async def test_translation_stale_window_detected_for_seam(engine) -> None:
    """Une couture dont le hash ne se rejoue plus n'est jamais « a jour »."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_translated_chapter(session_factory, "w-seam")
    async with session_factory() as session:
        assert await _translation_has_stale_window(
            session, "w-seam", models=default_models(), settings=Settings()
        )
    async with session_factory() as session:
        assert not await _translation_has_stale_window(
            session, "w-absent", models=default_models(), settings=Settings()
        )


async def test_sequence_runs_translate_when_only_context_hash_is_stale(
    engine, monkeypatch
) -> None:
    """Un hash périmé sans marque `stale` ne fait jamais sauter la traduction."""

    async def fake_models(session: Any) -> Any:
        del session
        return default_models()

    monkeypatch.setattr("factory.orchestration.stages.effective_models", fake_models)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_translated_chapter(session_factory, "w-seam")
    await seed_frozen_prepass(session_factory, "w-seam")
    calls: list[tuple[str, dict[str, Any]]] = []
    manager = make_manager(
        session_factory,
        named(("ingest", "prepass", "translate", "audit", "export"), calls),
    )

    job = await manager.start_sequence("w-seam", params={})
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    done = await manager.get(job.id)

    assert done.status == "done"
    assert [name for name, _ in calls] == ["translate", "audit", "export"]
    assert done.result is not None
    assert "ingest, prepass" in done.result["skipped"]
