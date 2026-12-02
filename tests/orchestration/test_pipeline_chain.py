"""Pipeline complet (`stage.pipeline`) : enchaînement, arrêt à la première erreur,
**jamais de reprise à zéro** (étape déjà faite et valide = sautée).

La chaîne est un job comme les autres (pause/reprise/arrêt, progression, relance)
qui exécute les étapes de production dans l'ordre (`PIPELINE_STAGES`), n'enchaîne
pas après un échec et ne ré-exécute jamais une étape dont la sortie est déjà en
place et toujours valide.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.db.orm import Chapter, Job, Run, Segment, Translation
from factory.db.orm import Work as WorkRow
from factory.orchestration.manager import InvalidJobState, JobManager
from factory.orchestration.stages import (
    _export_params_key,
    _translation_has_stale_window,
    _work_inputs_stamp,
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
    """Manifeste de gel de pré-passe (`_freeze`, fin de pré-passe réussie).

    Couverture (BF-03) : par défaut **tous** les chapitres de l'œuvre
    (pré-passe complète) ; `coverage` explicite pour une pré-passe
    échantillonnée (pilote), qui n'est jamais « déjà faite » pour un run plus
    large.
    """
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


def make_manager(session_factory: Any, stages: dict[str, Any]) -> JobManager:
    runners = {"pipeline": run_pipeline_stage, **stages}
    return JobManager(session_factory, runners=runners, poll_interval=0.05)


def named(stages: dict[str, Any], calls: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    return {name: make_stage(name, calls) for name in stages}


async def test_pipeline_chains_stages_in_order_with_per_stage_params(engine) -> None:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-chain", chapters=2)
    calls: list[tuple[str, dict[str, Any]]] = []
    manager = make_manager(
        session_factory,
        named(("ingest", "prepass", "translate", "audit", "export"), calls),
    )

    job = await manager.start(
        "w-chain",
        "pipeline",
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
    assert done.result is not None
    assert done.result["work_id"] == "w-chain"
    assert done.result["steps"] == 4
    assert done.result["completed"] == "prepass → translate → audit → export"
    assert done.result["skipped"] == "ingest"
    assert set(done.result["results"]) == {"prepass", "translate", "audit", "export"}


async def test_pipeline_runs_ingest_when_work_has_no_chapter(engine) -> None:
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

    job = await manager.start("w-empty", "pipeline", params={})
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    done = await manager.get(job.id)

    assert done.status == "done"
    assert [name for name, _ in calls] == ["ingest", "prepass", "translate", "audit", "export"]
    assert done.result is not None
    assert done.result["completed"] == "ingest → prepass → translate → audit → export"
    assert "skipped" not in done.result


async def test_pipeline_stops_at_first_error_and_reports_the_stage(engine) -> None:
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

    job = await manager.start("w-fail", "pipeline", params={})
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    failed = await manager.get(job.id)

    assert failed.status == "failed"
    assert [name for name, _ in calls] == ["prepass", "translate"]
    assert "translate" in (failed.error or "")
    assert "panne simulée" in (failed.error or "")


async def test_pipeline_stop_interrupts_the_chain(engine) -> None:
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

    job = await manager.start("w-stop", "pipeline", params={})
    await asyncio.wait_for(held.wait(), timeout=15)
    stopped = await manager.stop(job.id)
    release.set()
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    final = await manager.get(job.id)

    assert stopped.status == "canceled"
    assert final.status == "canceled"
    assert not final.error
    assert [name for name, _ in calls] == ["prepass", "translate"]


async def test_pipeline_rejects_durable_translate_option(engine) -> None:
    """Le mode durable ne s'applique pas à un enchaînement local : refus explicite."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-temporal")
    calls: list[tuple[str, dict[str, Any]]] = []
    manager = make_manager(
        session_factory,
        named(("ingest", "prepass", "translate", "audit", "export"), calls),
    )

    job = await manager.start("w-temporal", "pipeline", params={"translate": {"temporal": True}})
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    failed = await manager.get(job.id)

    assert failed.status == "failed"
    assert calls == []
    assert "durable" in (failed.error or "")


async def test_pipeline_and_member_stages_are_mutually_exclusive(engine) -> None:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-lock")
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

    # Une étape de production en cours interdit le pipeline complet.
    stage_job = await manager.start("w-lock", "translate", params={})
    await asyncio.wait_for(held.wait(), timeout=15)
    with pytest.raises(InvalidJobState):
        await manager.start("w-lock", "pipeline", params={})
    await manager.stop(stage_job.id)
    release.set()
    await asyncio.wait_for(manager.wait(stage_job.id), timeout=15)

    # Et réciproquement : le pipeline en cours verrouille ses étapes.
    held.clear()
    pipeline_job = await manager.start("w-lock", "pipeline", params={})
    await asyncio.wait_for(held.wait(), timeout=15)
    with pytest.raises(InvalidJobState):
        await manager.start("w-lock", "translate", params={})
    await manager.stop(pipeline_job.id)
    release.set()
    await asyncio.wait_for(manager.wait(pipeline_job.id), timeout=15)


async def test_pipeline_skips_steps_done_and_valid(engine) -> None:
    """Tout est déjà fait et valide → la chaîne n'exécute rien (aucune reprise à zéro)."""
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

    job = await manager.start("w-done", "pipeline", params={})
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    done = await manager.get(job.id)

    assert done.status == "done"
    assert calls == []
    assert done.result is not None
    assert done.result["steps"] == 0
    assert "completed" not in done.result
    assert done.result["skipped"] == "ingest, prepass, translate, audit, export"


async def test_pipeline_rederives_prepass_after_reingestion(engine) -> None:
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
        {
            **named(("translate", "audit", "export"), calls),
            "prepass": make_stage("prepass", calls),
        },
    )

    job = await manager.start("w-reingest", "pipeline", params={"translate": {"force": True}})
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    done = await manager.get(job.id)

    assert done.status == "done"
    assert [name for name, _ in calls] == ["prepass", "translate", "audit", "export"]


async def test_pipeline_reruns_audit_when_inputs_change(engine) -> None:
    """Nouvelle traduction depuis le dernier audit → l'audit redevient à faire."""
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

    job = await manager.start("w-edit", "pipeline", params={})
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    done = await manager.get(job.id)

    assert done.status == "done"
    assert [name for name, _ in calls] == ["audit", "export"]
    assert done.result is not None
    assert "prepass, translate" in done.result["skipped"]


async def test_translation_stale_window_detected_for_seam(engine) -> None:
    """Une couture dont le hash ne se rejoue plus n'est jamais « a jour ».

    Complement de `_translation_pending` : un chapitre finalise sans marque
    `stale` mais dont le `context_hash` ne se reproduit plus (amont change
    pendant une reprise) doit empecher le saut de l'etape de traduction.
    """
    from factory.config import Settings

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


async def test_pipeline_runs_translate_when_only_context_hash_is_stale(
    engine, monkeypatch
) -> None:
    """Un hash perime sans marque `stale` ne fait jamais sauter la traduction.

    Le chapitre est `translated` et toutes ses lignes sont finales : le controle
    bon marche (`_translation_pending`) ne voit rien. Seul le rejeu du
    `context_hash` detecte la couture perimee ; l'etape doit alors s'executer.
    """
    async def fake_models(session: Any) -> Any:
        del session
        return default_models()

    monkeypatch.setattr(
        "factory.orchestration.stages.effective_models", fake_models
    )
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_translated_chapter(session_factory, "w-seam")
    await seed_frozen_prepass(session_factory, "w-seam")
    calls: list[tuple[str, dict[str, Any]]] = []
    manager = make_manager(
        session_factory,
        named(("ingest", "prepass", "translate", "audit", "export"), calls),
    )

    job = await manager.start("w-seam", "pipeline", params={})
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    done = await manager.get(job.id)

    assert done.status == "done"
    assert [name for name, _ in calls] == ["translate", "audit", "export"]
    assert done.result is not None
    assert "ingest, prepass" in done.result["skipped"]


async def test_pipeline_retranslates_stale_chapters(engine) -> None:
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

    job = await manager.start("w-stale", "pipeline", params={})
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    done = await manager.get(job.id)

    assert done.status == "done"
    assert [name for name, _ in calls] == ["translate", "audit", "export"]
    assert done.result is not None
    assert "prepass" in done.result["skipped"]


async def test_pipeline_rejects_partial_prepass_coverage(engine) -> None:
    """BF-03 : une pré-passe échantillonnée (pilote) n'est jamais « déjà faite ».

    Scénario du rapport : pré-passe pilote sur un sous-ensemble, puis pipeline
    complet — la couverture manquante doit être extraite et la bible complète
    gelée **avant** la traduction, jamais une traduction avec une bible partielle.
    """
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-partial", chapters=3)
    await seed_frozen_prepass(session_factory, "w-partial", coverage=[1])
    calls: list[tuple[str, dict[str, Any]]] = []
    manager = make_manager(
        session_factory, named(("prepass", "translate", "audit", "export"), calls)
    )

    job = await manager.start("w-partial", "pipeline", params={})
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    done = await manager.get(job.id)

    assert done.status == "done"
    assert [name for name, _ in calls] == ["prepass", "translate", "audit", "export"]


async def test_pipeline_accepts_coverage_matching_restricted_run(engine) -> None:
    """BF-03 : la couverture existante suffit pour le **run demandé** : la pré-passe est sautée."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed_work(session_factory, "w-restrict", chapters=3)
    await seed_frozen_prepass(session_factory, "w-restrict", coverage=[1])
    calls: list[tuple[str, dict[str, Any]]] = []
    manager = make_manager(
        session_factory, named(("prepass", "translate", "audit", "export"), calls)
    )

    job = await manager.start(
        "w-restrict", "pipeline", params={"translate": {"only_chapters": [1]}}
    )
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    done = await manager.get(job.id)

    assert done.status == "done"
    assert [name for name, _ in calls] == ["translate", "audit", "export"]
