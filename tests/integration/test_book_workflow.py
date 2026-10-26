"""Intégration : workflows Temporal (M3).

Cinq tests : complétion, continue-as-new, reprise après crash du worker,
idempotence d'activité (retry sans re-appel LLM), arrêt par signal de budget.
Base SQLite fichier (les activités ouvrent des sessions concurrentes).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from temporalio import activity
from temporalio.client import Client, WorkflowHandle
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker
from temporalio.worker.workflow_sandbox import SandboxedWorkflowRunner

from factory.config import Settings
from factory.db.engine import session_scope
from factory.db.orm import Base, Chapter, Segment, Translation
from factory.ingestion import pipeline
from factory.llm.client import Transport, Usage
from factory.prepass import pipeline as prepass_pipeline
from factory.temporal import deps as deps_mod
from factory.temporal.activities.audit import (
    arc_audit_activity,
    invalidate_activity,
    seam_activity,
)
from factory.temporal.activities.translation import (
    BookSummary,
    budget_status_activity,
    summarize_activity,
    translate_chapter_activity,
)
from factory.temporal.app import WORKFLOWS
from factory.temporal.book_workflow import ArcInfo, BookWorkflow
from factory.temporal.deps import get_deps
from factory.translation.pipeline import ChapterResult, translate_chapter
from tests.helpers import build_stub_gateway, default_models, make_transport

REPO_ROOT = Path(__file__).resolve().parents[2]
TASK_QUEUE = "tq"

WORK = """第一章 醒来
他睁开眼睛。
"你醒了。"林黛玉说。
第二章 入城
他来到洛阳城。
林黛玉在等他。
第三章 修炼
林黛玉开始修炼。
他感到力量增长。
第四章 出关
他离开了洛阳城。
林黛玉在门口等他。
"""


def _handler(model: str, body: dict[str, Any]) -> str:
    system = body["messages"][0]["content"]
    user = body["messages"][1]["content"]
    # --- Traduction (M3) : marqueurs uniques, à vérifier AVANT « guide de style ».
    #     « guide de style » apparaît aussi dans scene.md et translate.md, ce qui
    #     détournerait sinon les appels scène/traduction vers la branche guide. ---
    if "traducteur littéraire" in system:
        window_block = user.split("== FENÊTRE SOURCE")[1]
        translations = []
        for match in re.finditer(r"\[(w1\.c\d+\.p\d+)\]\s*(.+)", window_block):
            seg_id, source = match.group(1), match.group(2).strip()
            if "林黛玉" in source:
                fr = "Lin Daiyu."
            elif "洛阳城" in source:
                fr = "Luoyang (ville)"
            else:
                fr = "Il vint."
            translations.append({"id": seg_id, "target": fr})
        return json.dumps({"translations": translations}, ensure_ascii=False)
    if "Analyse de scène" in system:
        return json.dumps(
            {"register": "martial", "speakers": [], "implicits": [], "references": [], "risk_segments": []},
            ensure_ascii=False,
        )
    if "correcteur bilingue" in system:
        return json.dumps({"issues": [], "confidence": 0.9, "notes": "ok"}, ensure_ascii=False)
    if "Réparation ciblée" in system:
        seg_ids = re.findall(r"\[(w1\.c\d+\.p\d+)\]", user)
        return json.dumps(
            {"translations": [{"id": sid, "target": "Lin Daiyu."} for sid in seg_ids]},
            ensure_ascii=False,
        )
    # --- Pré-passe (M1) ---
    if "extracteur" in system:
        return json.dumps(
            {
                "entities": [
                    {"form": "林黛玉", "type": "character", "role": "protagonist"},
                    {"form": "洛阳城", "type": "place", "role": "mention"},
                ],
                "register": {"dominant": "martial", "notes": ""},
                "summary": "Résumé du chapitre.",
                "risks": [],
            },
            ensure_ascii=False,
        )
    if "guide de style" in system:
        return json.dumps(
            {
                "voice": "3e personne",
                "tense": "passé",
                "register_by_scene": {"dialogue": "vivant"},
                "chengyu": "sens",
                "poetry": "vers",
                "onomatopoeia": "adaptées",
                "system_messages": "crochets",
            },
            ensure_ascii=False,
        )
    if "relecteur" in system:
        return json.dumps({"verdicts": []}, ensure_ascii=False)
    if "conseil" in system:
        return json.dumps({"target_form": "X", "justification": "ok"}, ensure_ascii=False)
    if "entité ambiguë" in system:
        return json.dumps({"type": "character", "reason": "ok"}, ensure_ascii=False)
    if "résumé de synthèse" in system:
        return json.dumps({"summary": "Résumé de synthèse."}, ensure_ascii=False)
    raise AssertionError(f"prompt inattendu : {system[:60]}")


def _settings(artifacts_dir: Path) -> Settings:
    return Settings(prompts_dir=REPO_ROOT / "prompts", artifacts_dir=artifacts_dir)


def make_counting_transport(
    handler: Callable[[str, dict[str, Any]], str], counter: dict[str, int]
) -> Transport:
    async def transport(model: str, body: dict[str, Any]) -> tuple[str, Usage, int, float]:
        counter["n"] += 1
        return handler(model, body), Usage(input_tokens=10, output_tokens=5), 1, 0.0
    return transport


async def _ingest_and_prepass(
    session_factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    async with session_factory() as session:
        path = tmp_path / "w.txt"
        path.write_text(WORK, encoding="utf-8")
        work, rep = await pipeline.ingest_file(session, path, work_id="w1")
        assert not rep.fatal
        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="prepass-w1"
        )
        await prepass_pipeline.run_prepass(
            session, session_factory, work, gateway, _settings(tmp_path), default_models(), concurrency=2
        )
        await session.commit()


async def _final_count(
    session_factory: async_sessionmaker[AsyncSession], work_id: str
) -> int:
    async with session_factory() as session:
        rows = (
            await session.execute(
                select(Translation)
                .join(Segment, Translation.segment_id == Segment.id)
                .join(Chapter, Segment.chapter_id == Chapter.id)
                .where(Chapter.work_id == work_id, Translation.status.in_(("accepted", "flagged")))
            )
        ).scalars().all()
        return len(rows)


async def _wait_for_gate(handle: WorkflowHandle) -> None:
    for _ in range(200):
        try:
            state = cast(dict[str, object], await handle.query("state"))
            if state.get("at_gate"):
                return
        except Exception:
            pass
        await asyncio.sleep(0.05)
    raise TimeoutError("gate non atteint")


def _make_worker(client: Client, activities: list[Any]) -> Worker:
    restrictions = SandboxedWorkflowRunner().restrictions.with_passthrough_modules(
        "httpx", "httpx.*", "sqlalchemy", "sqlalchemy.*", "urllib", "urllib.*",
        "pydantic", "pydantic.*", "pydantic_settings", "pydantic_settings.*",
        "ahocorasick", "ahocorasick.*", "factory", "factory.*",
    )
    return Worker(
        client,
        task_queue=TASK_QUEUE,
        workflows=WORKFLOWS,
        activities=activities,
        workflow_runner=SandboxedWorkflowRunner(restrictions=restrictions),
    )


def _init_deps(
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    counter: dict[str, int],
) -> None:
    async def make_gateway(run_id: str) -> Any:
        return build_stub_gateway(
            None, make_counting_transport(_handler, counter), tmp_path / "art", run_id=run_id
        )

    deps_mod.init_deps(
        deps_mod.Deps(
            settings=_settings(tmp_path / "art"),
            sessions=session_factory,
            gateway_factory=make_gateway,
        )
    )


# --- Fixtures ---

@pytest_asyncio.fixture
async def db_setup(tmp_path: Path):
    """Base SQLite fichier + ingestion + pré-passe (hors Temporal)."""
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
        connect_args={"timeout": 30},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)
    yield tmp_path, session_factory
    await engine.dispose()


@pytest_asyncio.fixture
async def temporal_env(db_setup):
    """Temporal time-skipping + deps (sans worker ; le test gère le worker)."""
    tmp_path, session_factory = db_setup
    counter: dict[str, int] = {"n": 0}
    _init_deps(session_factory, tmp_path, counter)
    env = await WorkflowEnvironment.start_time_skipping()
    yield env.client, counter, tmp_path, session_factory
    await env.shutdown()


# --- Tests ---

async def test_book_workflow_completes(temporal_env) -> None:
    """4 arcs (1 chapitre chacun), concurrency=4 : complétion normale."""
    client, counter, tmp_path, session_factory = temporal_env
    worker = _make_worker(
        client, [translate_chapter_activity, budget_status_activity, summarize_activity,
                 seam_activity, arc_audit_activity, invalidate_activity]
    )
    async with worker:
        arcs = [
            ArcInfo(arc_id=f"w1.a{i:02d}", arc_index=i, chapter_indices=[i + 1])
            for i in range(4)
        ]
        handle = await client.start_workflow(
            BookWorkflow.run,
            args=["w1", arcs, 4, False, 0],
            id="book-w1",
            task_queue=TASK_QUEUE,
        )
        result = cast(BookSummary, await handle.result())
    assert result.total_segments == 8
    assert result.total_accepted + result.total_flagged == 8
    assert counter["n"] == 20  # 5 appels/chapitre (scène + traduction + 3 passes de juge)


async def test_continue_as_new(temporal_env) -> None:
    """4 arcs, concurrency=2 : 2 lots, 1 continue-as-new."""
    client, counter, tmp_path, session_factory = temporal_env
    worker = _make_worker(
        client, [translate_chapter_activity, budget_status_activity, summarize_activity,
                 seam_activity, arc_audit_activity, invalidate_activity]
    )
    async with worker:
        arcs = [
            ArcInfo(arc_id=f"w1.a{i:02d}", arc_index=i, chapter_indices=[i + 1])
            for i in range(4)
        ]
        handle = await client.start_workflow(
            BookWorkflow.run,
            args=["w1", arcs, 2, False, 0],
            id="book-w1",
            task_queue=TASK_QUEUE,
        )
        result = cast(BookSummary, await handle.result())
    assert result.total_segments == 8
    assert counter["n"] == 20


async def test_worker_crash_recovery_no_duplicates(db_setup) -> None:
    """Crash du worker au gate : reprise sans doublon (start_local)."""
    tmp_path, session_factory = db_setup
    counter: dict[str, int] = {"n": 0}
    _init_deps(session_factory, tmp_path, counter)
    env = await WorkflowEnvironment.start_local()
    try:
        activities = [translate_chapter_activity, budget_status_activity, summarize_activity,
                      seam_activity, arc_audit_activity, invalidate_activity]

        worker1 = _make_worker(env.client, activities)
        wt1 = asyncio.create_task(worker1.run())
        await asyncio.sleep(0.5)

        arcs = [
            ArcInfo(arc_id="w1.a00", arc_index=0, chapter_indices=[1]),
            ArcInfo(arc_id="w1.a01", arc_index=1, chapter_indices=[2]),
        ]
        handle = await env.client.start_workflow(
            BookWorkflow.run,
            args=["w1", arcs, 1, True, 0],
            id="book-w1",
            task_queue=TASK_QUEUE,
        )

        await _wait_for_gate(handle)

        # Crash du worker 1.
        await worker1.shutdown()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await wt1

        # Worker 2.
        worker2 = _make_worker(env.client, activities)
        wt2 = asyncio.create_task(worker2.run())
        await asyncio.sleep(1.0)

        await handle.signal("resume")
        result = cast(BookSummary, await asyncio.wait_for(handle.result(), timeout=60))

        assert result.total_segments == 4
        assert counter["n"] == 10
        assert await _final_count(session_factory, "w1") == 4

        await worker2.shutdown()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await wt2
    finally:
        await env.shutdown()


async def test_activity_idempotent_on_retry(temporal_env) -> None:
    """Activité flaky : retry sans re-appel LLM (idempotence)."""
    client, counter, tmp_path, session_factory = temporal_env
    flaky_state: dict[str, bool] = {"failed": False}

    @activity.defn(name="translate_chapter_activity")
    async def flaky_translate(work_id: str, chapter_index: int) -> ChapterResult:
        deps = get_deps()
        async with session_scope(deps.sessions) as session:
            gateway = await deps.gateway_factory(f"translate-{work_id}")
            result = await translate_chapter(
                session, work_id, chapter_index,
                gateway=gateway, settings=deps.settings, models=gateway.models,
            )
        if not flaky_state["failed"]:
            flaky_state["failed"] = True
            raise RuntimeError("crash simulé après commit")
        return result

    worker = _make_worker(client, [flaky_translate, budget_status_activity, summarize_activity,
                                   seam_activity, arc_audit_activity, invalidate_activity])
    async with worker:
        arcs = [ArcInfo(arc_id="w1.a00", arc_index=0, chapter_indices=[1])]
        handle = await client.start_workflow(
            BookWorkflow.run,
            args=["w1", arcs, 1, False, 0],
            id="book-w1",
            task_queue=TASK_QUEUE,
        )
        result = cast(BookSummary, await handle.result())
    assert result.total_segments == 2
    assert counter["n"] == 5  # pas 10 : le retry ne re-appelle pas le LLM
    assert await _final_count(session_factory, "w1") == 2


async def test_budget_stop_signal(db_setup) -> None:
    """Signal stop au gate : le workflow échoue, seul le chapitre 1 est traduit.

    `start_local()` (et non time-skipping) : le time-skipping traite l'exception
    `BudgetStopped` levée au gate comme un échec de tâche *réessayable*, ce qui fait
    tourner le workflow en boucle de replay au lieu de le conclure.
    """
    tmp_path, session_factory = db_setup
    counter: dict[str, int] = {"n": 0}
    _init_deps(session_factory, tmp_path, counter)
    env = await WorkflowEnvironment.start_local()
    try:
        worker = _make_worker(
            env.client, [translate_chapter_activity, budget_status_activity, summarize_activity,
                         seam_activity, arc_audit_activity, invalidate_activity]
        )
        async with worker:
            arcs = [
                ArcInfo(arc_id="w1.a00", arc_index=0, chapter_indices=[1]),
                ArcInfo(arc_id="w1.a01", arc_index=1, chapter_indices=[2]),
            ]
            handle = await env.client.start_workflow(
                BookWorkflow.run,
                args=["w1", arcs, 1, True, 0],
                id="book-w1",
                task_queue=TASK_QUEUE,
            )
            await _wait_for_gate(handle)
            await handle.signal("stop")
            with pytest.raises(Exception) as exc_info:
                await asyncio.wait_for(handle.result(), timeout=60)
        assert "run stoppé" in str(exc_info.value.cause)
        assert counter["n"] == 5  # seul le chapitre 1 (5 appels)
        assert await _final_count(session_factory, "w1") == 2
    finally:
        await env.shutdown()
