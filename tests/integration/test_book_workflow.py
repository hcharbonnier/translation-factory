"""Integration: Temporal workflows (M3).

Five tests: completion, continue-as-new, resume after worker crash,
activity idempotency (retry without re-calling the LLM), stop by budget signal.
SQLite file database (activities open concurrent sessions).
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import json
import pkgutil
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest
import pytest_asyncio
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from temporalio import activity
from temporalio.client import Client, WorkflowHandle
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker
from temporalio.worker.workflow_sandbox import SandboxedWorkflowRunner

import factory.temporal.activities as activities_pkg
from factory.config import Settings
from factory.db.engine import session_scope
from factory.db.orm import Base, Chapter, Segment, Translation
from factory.ingestion import pipeline
from factory.llm.client import Transport, Usage
from factory.prepass import pipeline as prepass_pipeline
from factory.temporal import deps as deps_mod
from factory.temporal.activities.audit import (
    arc_audit_activity,
    delta_discovery_activity,
    invalidate_activity,
    seam_activity,
)
from factory.temporal.activities.translation import (
    BookSummary,
    budget_status_activity,
    summarize_activity,
    translate_chapter_activity,
    work_metadata_activity,
)
from factory.temporal.app import ACTIVITIES, WORKFLOWS
from factory.temporal.book_workflow import ArcInfo, BookWorkflow
from factory.temporal.deps import get_deps
from factory.translation.pipeline import ChapterResult, resume_stabilization_order, translate_chapter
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
    # --- Translation (M3): unique markers, to check BEFORE "style guide".
    #     "style guide" also appears in scene.md and translate.md, which would
    #     otherwise divert scene/translation calls to the guide branch. ---
    if "literary translator" in system:
        window_block = user.split("== SOURCE WINDOW")[1]
        translations = []
        for match in re.finditer(r"\[(w1\.c\d+\.p\d+)(?:\|[^\]]+)?\]\s*(.+)", window_block):
            seg_id, source = match.group(1), match.group(2).strip()
            if seg_id.endswith(".p00000"):
                # `title` segment (E-4): distinct translation - otherwise `check_loops`
                # flags the title/body repetition and the window goes to second chance.
                fr = "Titre."
            elif "林黛玉" in source:
                fr = "Lin Daiyu."
            elif "洛阳城" in source:
                fr = "Luoyang (ville)"
            else:
                fr = "Il vint."
            translations.append({"id": seg_id, "target": fr})
        return json.dumps({"translations": translations}, ensure_ascii=False)
    if "Scene analysis" in system:
        return json.dumps(
            {"register": "martial", "speakers": [], "implicits": [], "references": [], "risk_segments": []},
            ensure_ascii=False,
        )
    if "bilingual proofreader" in system:
        return json.dumps({"issues": [], "confidence": 0.9, "notes": "ok"}, ensure_ascii=False)
    if "Targeted repair" in system:
        seg_ids = re.findall(r"\[(w1\.c\d+\.p\d+)\]", user)
        return json.dumps(
            {"translations": [{"id": sid, "target": "Lin Daiyu."} for sid in seg_ids]},
            ensure_ascii=False,
        )
    # --- Delta sweep (D-9): before "extractor" (the delta prompt also contains
    #     "extractor" in its preamble). Empty discoveries: the delta
    #     does not alter the translation scenarios, only the call counter
    #     (+1 sweep per chapter of the batch) accounts for it. ---
    if "Delta sweep" in system:
        return json.dumps({"entities": []}, ensure_ascii=False)
    # --- Pre-pass (M1) ---
    if "extractor" in system:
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
    if "style guide" in system:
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
    if "independent reviewer" in system:
        return json.dumps({"verdicts": []}, ensure_ascii=False)
    if "translation council" in system:
        return json.dumps({"target_form": "X", "justification": "ok"}, ensure_ascii=False)
    if "ambiguous entity" in system:
        return json.dumps({"type": "character", "reason": "ok"}, ensure_ascii=False)
    if "synthesis summary" in system:
        return json.dumps({"summary": "Résumé de synthèse."}, ensure_ascii=False)
    if "editorial metadata" in system:
        return json.dumps({"title": "Le Réveil", "author": "Cao Xueqin"}, ensure_ascii=False)
    if "namer" in system:
        payload = json.loads(user)
        decisions = []
        for e in payload["entites_a_trancher"]:
            candidates = e.get("formes_mecaniques_candidates") or []
            decisions.append(
                {
                    "entity_id": e["entity_id"],
                    "strategie": "transliterate" if candidates else "keep",
                    "target_form": candidates[0] if candidates else e["canonical_form"],
                    "confidence": 0.9,
                    "justification": "Décision de test.",
                }
            )
        return json.dumps({"decisions": decisions}, ensure_ascii=False)
    raise AssertionError(f"prompt inattendu : {system[:60]}")


def _settings(artifacts_dir: Path) -> Settings:
    # G-2: the LLM style audit is covered by the dedicated tests; the
    # orchestration scenarios count calls, so it is turned off here.
    return Settings(
        prompts_dir=REPO_ROOT / "prompts",
        artifacts_dir=artifacts_dir,
        style_audit_enabled=False,
    )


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


def _chapter_segment_ids(chapter_index: int) -> Any:
    """Subquery of the segments of a chapter of the test work `w1`."""
    return (
        select(Segment.id)
        .join(Chapter, Segment.chapter_id == Chapter.id)
        .where(Chapter.work_id == "w1", Chapter.index == chapter_index)
    )


async def _chapter_row_count(
    session_factory: async_sessionmaker[AsyncSession], chapter_index: int
) -> int:
    """All the `translations` rows of a chapter (history included)."""
    async with session_factory() as session:
        return int(
            (
                await session.execute(
                    select(func.count(Translation.id)).where(
                        Translation.segment_id.in_(_chapter_segment_ids(chapter_index))
                    )
                )
            ).scalar_one()
        )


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
    """SQLite file database + ingestion + pre-pass (outside Temporal)."""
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
    """Temporal time-skipping + deps (without worker; the test manages the worker)."""
    tmp_path, session_factory = db_setup
    counter: dict[str, int] = {"n": 0}
    _init_deps(session_factory, tmp_path, counter)
    env = await WorkflowEnvironment.start_time_skipping()
    yield env.client, counter, tmp_path, session_factory
    await env.shutdown()


# --- Tests ---

async def test_book_workflow_completes(temporal_env) -> None:
    """4 arcs (1 chapter each), concurrency=4: normal completion."""
    client, counter, tmp_path, session_factory = temporal_env
    worker = _make_worker(
        client, [translate_chapter_activity, budget_status_activity, summarize_activity,
                 seam_activity, arc_audit_activity, delta_discovery_activity,
                 invalidate_activity, work_metadata_activity]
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
        # The resume fixed point revalidates the seams that the parallelism left
        # on the source; the exact counter of the first run thus depends
        # on the interleaving. The precise property is the stable resume:
        # the second full run produces no additional LLM call.
        calls_after_first = counter["n"]
        again = await client.start_workflow(
            BookWorkflow.run,
            args=["w1", arcs, 4, False, 0],
            id="book-w1-again",
            task_queue=TASK_QUEUE,
        )
        await again.result()
    assert result.total_segments == 12
    assert result.total_accepted + result.total_flagged == 12
    assert calls_after_first >= 25
    assert counter["n"] == calls_after_first, "reprise stable : zero appel LLM"


async def test_seam_chapters_excluded_from_parallel_arcs(temporal_env) -> None:
    """F1: the first chapter of a non-initial arc is not translated in parallel.

    Chapters 1-2 (arc 0), 3-4 (arc 1) with concurrency 2. Chapter 3 (seam)
    is excluded from the arc child workflow and only appears in the ordered
    seam activities; the final result remains complete and a second run
    produces no LLM call (idempotent fixed point).
    """
    client, counter, _tmp_path, session_factory = temporal_env
    translate_starts: list[int] = []
    seam_starts: list[int] = []

    @activity.defn(name="translate_chapter_activity")
    async def recording_translate(
        work_id: str, chapter_index: int, force: bool = False
    ) -> ChapterResult:
        translate_starts.append(chapter_index)
        return await translate_chapter_activity(work_id, chapter_index, force)

    @activity.defn(name="seam_activity")
    async def recording_seam(work_id: str, chapter_indices: list[int]) -> list[ChapterResult]:
        seam_starts.extend(chapter_indices)
        return await seam_activity(work_id, chapter_indices)

    worker = _make_worker(
        client,
        [
            recording_translate,
            budget_status_activity,
            summarize_activity,
            recording_seam,
            arc_audit_activity,
            delta_discovery_activity,
            invalidate_activity,
            work_metadata_activity,
        ],
    )
    async with worker:
        arcs = [
            ArcInfo(arc_id="w1.a00", arc_index=0, chapter_indices=[1, 2]),
            ArcInfo(arc_id="w1.a01", arc_index=1, chapter_indices=[3, 4]),
        ]
        handle = await client.start_workflow(
            BookWorkflow.run,
            args=["w1", arcs, 2, False, 2],
            id="book-w1",
            task_queue=TASK_QUEUE,
        )
        result = cast(BookSummary, await handle.result())
        calls_after_first = counter["n"]
        again = await client.start_workflow(
            BookWorkflow.run,
            args=["w1", arcs, 2, False, 2],
            id="book-w1-again",
            task_queue=TASK_QUEUE,
        )
        await again.result()

    assert result.total_segments == 12
    assert await _final_count(session_factory, "w1") == 12
    assert 3 not in translate_starts, "la couture 3 ne passe pas par l'arc parallele"
    assert 4 in translate_starts
    assert 3 in seam_starts
    assert counter["n"] == calls_after_first, "reprise stable : zero appel LLM"


async def test_continue_as_new(temporal_env) -> None:
    """4 arcs, concurrency=2: 2 batches, 1 continue-as-new."""
    client, counter, tmp_path, session_factory = temporal_env
    worker = _make_worker(
        client, [translate_chapter_activity, budget_status_activity, summarize_activity,
                 seam_activity, arc_audit_activity, delta_discovery_activity,
                 invalidate_activity, work_metadata_activity]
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
        calls_after_first = counter["n"]
        again = await client.start_workflow(
            BookWorkflow.run,
            args=["w1", arcs, 2, False, 0],
            id="book-w1-again",
            task_queue=TASK_QUEUE,
        )
        await again.result()
    assert result.total_segments == 12
    assert calls_after_first >= 25
    assert counter["n"] == calls_after_first, "reprise stable apres continue-as-new : zero appel"


async def test_worker_crash_recovery_no_duplicates(db_setup) -> None:
    """Worker crash at the gate: resume without duplicate (start_local)."""
    tmp_path, session_factory = db_setup
    counter: dict[str, int] = {"n": 0}
    _init_deps(session_factory, tmp_path, counter)
    env = await WorkflowEnvironment.start_local()
    try:
        activities = [translate_chapter_activity, budget_status_activity, summarize_activity,
                      seam_activity, arc_audit_activity, delta_discovery_activity,
                 invalidate_activity, work_metadata_activity]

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

        # Worker 1 crash.
        await worker1.shutdown()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await wt1

        # Worker 2.
        worker2 = _make_worker(env.client, activities)
        wt2 = asyncio.create_task(worker2.run())
        await asyncio.sleep(1.0)

        await handle.signal("resume")
        result = cast(BookSummary, await asyncio.wait_for(handle.result(), timeout=60))

        assert result.total_segments == 6
        assert counter["n"] == 13  # 2 chapters x 5 calls + 2 delta sweeps + metadata
        assert await _final_count(session_factory, "w1") == 6

        await worker2.shutdown()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await wt2
    finally:
        await env.shutdown()


async def test_activity_idempotent_on_retry(temporal_env) -> None:
    """Flaky activity: retry without re-calling the LLM (idempotency)."""
    client, counter, tmp_path, session_factory = temporal_env
    flaky_state: dict[str, bool] = {"failed": False}

    @activity.defn(name="translate_chapter_activity")
    async def flaky_translate(work_id: str, chapter_index: int, force: bool = False) -> ChapterResult:
        del force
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

    worker = _make_worker(
        client, [flaky_translate, budget_status_activity, summarize_activity,
                 seam_activity, arc_audit_activity, delta_discovery_activity, invalidate_activity,
                 work_metadata_activity]
    )
    async with worker:
        arcs = [ArcInfo(arc_id="w1.a00", arc_index=0, chapter_indices=[1])]
        handle = await client.start_workflow(
            BookWorkflow.run,
            args=["w1", arcs, 1, False, 0],
            id="book-w1",
            task_queue=TASK_QUEUE,
        )
        result = cast(BookSummary, await handle.result())
    assert result.total_segments == 3
    assert counter["n"] == 7  # not 13: the retry does not re-call the LLM (+ delta sweep + metadata)
    assert await _final_count(session_factory, "w1") == 3


async def test_budget_stop_signal(db_setup) -> None:
    """Stop signal at the gate: the workflow fails, only chapter 1 is translated.

    `start_local()` (and not time-skipping): time-skipping treats the `BudgetStopped`
    exception raised at the gate as a *retryable* task failure, which makes
    the workflow loop in replay instead of concluding it.
    """
    tmp_path, session_factory = db_setup
    counter: dict[str, int] = {"n": 0}
    _init_deps(session_factory, tmp_path, counter)
    env = await WorkflowEnvironment.start_local()
    try:
        worker = _make_worker(
            env.client, [translate_chapter_activity, budget_status_activity, summarize_activity,
                         seam_activity, arc_audit_activity, delta_discovery_activity,
                 invalidate_activity, work_metadata_activity]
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
        assert counter["n"] == 5  # only chapter 1 (5 calls) - no metadata (failure)
        assert await _final_count(session_factory, "w1") == 3
    finally:
        await env.shutdown()


async def _wait_until_paused(handle: WorkflowHandle) -> None:
    for _ in range(200):
        try:
            state = cast(dict[str, object], await handle.query("state"))
            if state.get("paused"):
                return
        except Exception:
            pass
        await asyncio.sleep(0.05)
    raise TimeoutError("pause non prise en compte par le workflow")


async def test_pause_between_batches_stops_new_arcs(db_setup) -> None:
    """BF-01: pause between two batches (`gate=False`) - no new batch starts.

    The signal is sent **during** batch 1; at the batch boundary, the pause
    blocks everything: no additional activity is launched before `resume`
    (assertion on the activities actually executed, not only the signals
    emitted - the old behavior kept translating and billing).
    """
    tmp_path, session_factory = db_setup
    counter: dict[str, int] = {"n": 0}
    _init_deps(session_factory, tmp_path, counter)
    env = await WorkflowEnvironment.start_local()
    try:
        starts: list[int] = []
        first_started = asyncio.Event()
        release_first = asyncio.Event()

        @activity.defn(name="translate_chapter_activity")
        async def counting_translate(
            work_id: str, chapter_index: int, force: bool = False
        ) -> ChapterResult:
            del force
            starts.append(chapter_index)
            if chapter_index == 1:
                first_started.set()
                await release_first.wait()
            deps = get_deps()
            async with session_scope(deps.sessions) as session:
                gateway = await deps.gateway_factory(f"translate-{work_id}")
                return await translate_chapter(
                    session, work_id, chapter_index,
                    gateway=gateway, settings=deps.settings, models=gateway.models,
                    session_factory=deps.sessions,
                )

        worker = _make_worker(
            env.client,
            [counting_translate, budget_status_activity, summarize_activity,
             seam_activity, arc_audit_activity, delta_discovery_activity,
                 invalidate_activity, work_metadata_activity],
        )
        async with worker:
            arcs = [
                ArcInfo(arc_id="w1.a00", arc_index=0, chapter_indices=[1]),
                ArcInfo(arc_id="w1.a01", arc_index=1, chapter_indices=[2]),
                ArcInfo(arc_id="w1.a02", arc_index=2, chapter_indices=[3]),
            ]
            handle = await env.client.start_workflow(
                BookWorkflow.run,
                args=["w1", arcs, 1, False, 0],
                id="book-w1",
                task_queue=TASK_QUEUE,
            )
            await asyncio.wait_for(first_started.wait(), timeout=30)
            await handle.signal("pause")
            await _wait_until_paused(handle)
            release_first.set()

            # Batch boundary: the pause blocks - no following chapter starts.
            await asyncio.sleep(1.0)
            assert starts == [1], "aucun nouveau lot d'arcs pendant la pause"
            assert await _final_count(session_factory, "w1") == 3

            await handle.signal("resume")
            result = cast(BookSummary, await asyncio.wait_for(handle.result(), timeout=90))
        assert result.total_segments == 9
        # F1: chapters 2 and 3 are seams (non-initial arcs) and no longer
        # go through the parallel arc activity; the resume fixed point
        # translates them via `seam_activity`. No new arc started during
        # the pause (only chapter 1 of the initial arc was launched).
        assert starts == [1]
        assert counter["n"] == 19  # 3 chapters x 5 calls + 3 delta sweeps + metadata
    finally:
        await env.shutdown()


async def test_pause_between_seams_blocks_the_next_activity(temporal_env) -> None:
    """BF-01: a pause during a seam blocks the following seam.

    The first three arcs have `arc_index > 0` and fit in the first batch:
    three seams are thus chained without a batch boundary between them. The
    fourth is sewn after the last batch (A-4), once the pause is lifted.
    """
    client, _counter, _tmp_path, _session_factory = temporal_env
    first_started, release_first = asyncio.Event(), asyncio.Event()
    starts: list[int] = []

    @activity.defn(name="seam_activity")
    async def blocking_seam(work_id: str, chapter_indices: list[int]) -> list[ChapterResult]:
        del work_id
        starts.append(chapter_indices[0])
        if len(starts) == 1:
            first_started.set()
            await asyncio.wait_for(release_first.wait(), timeout=30)
        return []

    worker = _make_worker(
        client,
        [
            translate_chapter_activity,
            budget_status_activity,
            summarize_activity,
            blocking_seam,
            arc_audit_activity,
            delta_discovery_activity,
            invalidate_activity,
            work_metadata_activity,
        ],
    )
    async with worker:
        arcs = [
            ArcInfo(arc_id=f"w1.a{i:02d}", arc_index=i, chapter_indices=[i])
            for i in (1, 2, 3, 4)
        ]
        handle = await client.start_workflow(
            BookWorkflow.run,
            args=["w1", arcs, 3, False, 1],
            id="book-w1",
            task_queue=TASK_QUEUE,
        )
        await asyncio.wait_for(first_started.wait(), timeout=30)
        await handle.signal("pause")
        release_first.set()

        # The first seam finishes, then the workflow reaches the pause
        # boundary before the second - never two seams during a pause.
        await _wait_for_gate(handle)
        assert starts == [1]

        await handle.signal("resume")
        await asyncio.wait_for(handle.result(), timeout=90)
    # Batch seams, then resume fixed point (CLI harmonization): the
    # complete plan [1, 2, 3, 4] is replayed a second time at closing.
    assert starts == [1, 2, 3, 4, 1, 2, 3, 4]


async def test_last_batch_seam_stabilizes_cascade(temporal_env) -> None:
    """The last (and only) batch is sewn, then the cascade is bounded by the arc."""
    client, _counter, _tmp_path, _session_factory = temporal_env
    starts: list[int] = []

    @activity.defn(name="seam_activity")
    async def recording_seam(work_id: str, chapter_indices: list[int]) -> list[ChapterResult]:
        del work_id
        chapter_index = chapter_indices[0]
        starts.append(chapter_index)
        return [
            ChapterResult(
                chapter_index=chapter_index,
                segment_count=0,
                skipped=chapter_index != 2,
            )
        ]

    worker = _make_worker(
        client,
        [
            translate_chapter_activity,
            budget_status_activity,
            summarize_activity,
            recording_seam,
            arc_audit_activity,
            delta_discovery_activity,
            invalidate_activity,
            work_metadata_activity,
        ],
    )
    async with worker:
        arcs = [
            ArcInfo(arc_id="w1.a00", arc_index=0, chapter_indices=[1]),
            ArcInfo(arc_id="w1.a01", arc_index=1, chapter_indices=[2, 3]),
        ]
        handle = await client.start_workflow(
            BookWorkflow.run,
            args=["w1", arcs, 2, False, 1],
            id="book-w1",
            task_queue=TASK_QUEUE,
        )
        await handle.result()

    # Cascade bounded in the batch seam, then resume fixed point that
    # revalidates the complete plan [1, 2, 3] (harmonization with the CLI).
    assert starts == [2, 3, 1, 2, 3]


async def test_resume_stabilizes_segment_marked_stale_during_pause(db_setup) -> None:
    """Resume: a `stale` segment that appeared during a pause is re-translated.

    Temporal does not replay an already finished arc activity. Without the resume
    fixed point, chapter 1 would stay `stale` until the audit; with it, the
    complete plan is revalidated as in `run_translation` (same rule).
    """
    tmp_path, session_factory = db_setup
    counter: dict[str, int] = {"n": 0}
    _init_deps(session_factory, tmp_path, counter)
    env = await WorkflowEnvironment.start_local()
    try:
        worker = _make_worker(
            env.client,
            [
                translate_chapter_activity,
                budget_status_activity,
                summarize_activity,
                seam_activity,
                arc_audit_activity,
                delta_discovery_activity,
                invalidate_activity,
                work_metadata_activity,
            ],
        )
        async with worker:
            arcs = [
                ArcInfo(arc_id="w1.a00", arc_index=0, chapter_indices=[1]),
                ArcInfo(arc_id="w1.a01", arc_index=1, chapter_indices=[2]),
                ArcInfo(arc_id="w1.a02", arc_index=2, chapter_indices=[3]),
            ]
            handle = await env.client.start_workflow(
                BookWorkflow.run,
                args=["w1", arcs, 2, True, 0],
                id="book-w1",
                task_queue=TASK_QUEUE,
            )
            # Batch [ch1, ch2] finished: the second half remains to be done.
            await _wait_for_gate(handle)
            async with session_factory() as session:
                await session.execute(
                    update(Translation)
                    .where(
                        Translation.segment_id.in_(_chapter_segment_ids(1)),
                        Translation.status.in_(("accepted", "flagged")),
                    )
                    .values(status="stale")
                )
                await session.commit()
            calls_before = counter["n"]

            await handle.signal("resume")
            result = cast(BookSummary, await asyncio.wait_for(handle.result(), timeout=90))
            calls_after_resume = counter["n"]
            rows_after_resume = await _chapter_row_count(session_factory, 1)
            # Idempotency: a stable resume produces no new call.
            again = await env.client.start_workflow(
                BookWorkflow.run,
                args=["w1", arcs, 2, False, 0],
                id="book-w1-again",
                task_queue=TASK_QUEUE,
            )
            await asyncio.wait_for(again.result(), timeout=90)
    finally:
        await env.shutdown()

    assert result.total_segments == 9
    assert counter["n"] > calls_before, "le chapitre stale doit etre re-traduit"
    assert counter["n"] == calls_after_resume, "seconde reprise : zero appel LLM"
    assert await _chapter_row_count(session_factory, 1) == rows_after_resume
    async with session_factory() as session:
        stale = (
            await session.execute(
                select(func.count(Translation.id)).where(
                    Translation.segment_id.in_(_chapter_segment_ids(1)),
                    Translation.status == "stale",
                )
            )
        ).scalar_one()
        finals = (
            await session.execute(
                select(func.count(func.distinct(Translation.segment_id))).where(
                    Translation.segment_id.in_(_chapter_segment_ids(1)),
                    Translation.status.in_(("accepted", "flagged")),
                )
            )
        ).scalar_one()
    assert stale == 0, "la ligne stale est reprise (meme cle : statut republie)"
    assert finals == 3, "une ligne finale courante par segment du chapitre 1"


async def test_resume_resews_seam_after_upstream_change(db_setup) -> None:
    """Resume: a seam whose upstream changed during the pause is resewn.

    Chapter 1 (arc 0) and chapters 2-3 (arc 1) are finished; the published text
    of chapter 1 is modified, which changes the continuity (`window_tail`) of
    chapter 2. Its seam is not marked `stale` in the database: only the resume
    fixed point revalidates its `context_hash` and re-translates it.
    """
    tmp_path, session_factory = db_setup
    counter: dict[str, int] = {"n": 0}
    _init_deps(session_factory, tmp_path, counter)
    env = await WorkflowEnvironment.start_local()
    try:
        worker = _make_worker(
            env.client,
            [
                translate_chapter_activity,
                budget_status_activity,
                summarize_activity,
                seam_activity,
                arc_audit_activity,
                delta_discovery_activity,
                invalidate_activity,
                work_metadata_activity,
            ],
        )
        async with worker:
            arcs = [
                ArcInfo(arc_id="w1.a00", arc_index=0, chapter_indices=[1]),
                ArcInfo(arc_id="w1.a01", arc_index=1, chapter_indices=[2, 3]),
                ArcInfo(arc_id="w1.a02", arc_index=2, chapter_indices=[4]),
            ]
            handle = await env.client.start_workflow(
                BookWorkflow.run,
                args=["w1", arcs, 1, True, 0],
                id="book-w1",
                task_queue=TASK_QUEUE,
            )
            await _wait_for_gate(handle)  # batch 1: chapter 1
            await handle.signal("resume")
            await _wait_for_gate(handle)  # batch 2: chapters 2-3
            async with session_factory() as session:
                rows = (
                    await session.execute(
                        select(Translation).where(
                            Translation.segment_id.in_(_chapter_segment_ids(1)),
                            Translation.status.in_(("accepted", "flagged")),
                        )
                    )
                ).scalars().all()
                for row in rows:
                    row.texte = f"{row.texte} (revision)"
                await session.commit()
            calls_before = counter["n"]

            await handle.signal("resume")
            result = cast(BookSummary, await asyncio.wait_for(handle.result(), timeout=90))
            calls_after_resume = counter["n"]
            rows_after_resume = await _chapter_row_count(session_factory, 2)
            # Idempotency: the resewn seam no longer moves on the next run.
            again = await env.client.start_workflow(
                BookWorkflow.run,
                args=["w1", arcs, 1, False, 0],
                id="book-w1-again",
                task_queue=TASK_QUEUE,
            )
            await asyncio.wait_for(again.result(), timeout=90)
    finally:
        await env.shutdown()

    assert result.total_segments == 12
    assert counter["n"] > calls_before, "la couture perimee doit etre re-traduite"
    assert counter["n"] == calls_after_resume, "seconde reprise : zero appel LLM"
    assert await _chapter_row_count(session_factory, 2) == rows_after_resume


async def test_resume_fixpoint_is_idempotent(temporal_env) -> None:
    """Two complete resumes: same plan, no duplicated work.

    The second run replays all the arc activities, but the fixed point
    (`_is_finalized`) skips each chapter: no LLM call, no row
    added. The resume plan is deterministic (`resume_stabilization_order`).
    """
    client, counter, _tmp_path, session_factory = temporal_env
    arcs = [
        ArcInfo(arc_id=f"w1.a{i:02d}", arc_index=i, chapter_indices=[i + 1])
        for i in range(4)
    ]
    worker = _make_worker(
        client,
        [
            translate_chapter_activity,
            budget_status_activity,
            summarize_activity,
            seam_activity,
            arc_audit_activity,
            delta_discovery_activity,
            invalidate_activity,
            work_metadata_activity,
        ],
    )
    async with worker:
        first = await client.start_workflow(
            BookWorkflow.run,
            args=["w1", arcs, 4, False, 1],
            id="book-w1",
            task_queue=TASK_QUEUE,
        )
        result = cast(BookSummary, await first.result())
        assert result.total_segments == 12
        calls_after_first = counter["n"]
        rows_after_first = await _final_count(session_factory, "w1")

        again = await client.start_workflow(
            BookWorkflow.run,
            args=["w1", arcs, 4, False, 1],
            id="book-w1-again",
            task_queue=TASK_QUEUE,
        )
        result2 = cast(BookSummary, await again.result())
    assert result2.total_segments == 12
    assert counter["n"] == calls_after_first, "reprise idempotente : aucun appel LLM"
    assert await _final_count(session_factory, "w1") == rows_after_first

    plan = resume_stabilization_order([4, 2, 1, 3])
    assert plan == [1, 2, 3, 4]
    assert resume_stabilization_order(plan) == plan


async def test_only_chapters_scope_limits_activities(temporal_env) -> None:
    """BF-02: `only_chapters` limited to the activities **actually** launched.

    The requested scope is carried down to the workflow arcs (filtering by
    `build_arcs`): a run limited to chapter 2 translates only chapter 2.
    """
    client, counter, tmp_path, session_factory = temporal_env
    starts: list[int] = []

    @activity.defn(name="translate_chapter_activity")
    async def counting_translate(
        work_id: str, chapter_index: int, force: bool = False
    ) -> ChapterResult:
        starts.append(chapter_index)
        result = await translate_chapter_activity(work_id, chapter_index, force)
        return result

    worker = _make_worker(
        client, [counting_translate, budget_status_activity, summarize_activity,
                 seam_activity, arc_audit_activity, delta_discovery_activity,
                 invalidate_activity, work_metadata_activity]
    )
    async with worker:
        # What `build_arcs(work, {"only_chapters": [2]})` produces: arc 0
        # restricted to chapter 2, arc 1 with no remaining chapter (removed).
        arcs = [ArcInfo(arc_id="w1.a00", arc_index=0, chapter_indices=[2])]
        handle = await client.start_workflow(
            BookWorkflow.run,
            args=["w1", arcs, 1, False, 0],
            id="book-w1",
            task_queue=TASK_QUEUE,
        )
        result = cast(BookSummary, await handle.result())
    assert starts == [2]
    assert result.total_segments == 3
    assert await _final_count(session_factory, "w1") == 3
    assert counter["n"] == 7  # only one chapter translated (+ delta sweep + metadata)


async def test_force_retranslates_finalized_chapters(db_setup) -> None:
    """BF-02: `force` re-translates finalized chapters (same semantics as local).

    Without `force`, a finalized chapter is skipped (idempotency, no LLM call);
    with `force`, new attempts are published - QA and routing included.
    """
    tmp_path, session_factory = db_setup
    counter: dict[str, int] = {"n": 0}
    _init_deps(session_factory, tmp_path, counter)

    first = await translate_chapter_activity("w1", 1)
    assert not first.skipped
    n1 = counter["n"]
    assert n1 == 5

    again = await translate_chapter_activity("w1", 1)
    assert again.skipped
    assert counter["n"] == n1, "sans force : aucun appel LLM pour un chapitre finalisé"

    forced = await translate_chapter_activity("w1", 1, True)
    assert not forced.skipped
    assert counter["n"] > n1, "force : re-traduction réelle, appels LLM journalisés"

    async with session_factory() as session:
        rows = (
            (
                await session.execute(
                    select(Translation)
                    .join(Segment, Translation.segment_id == Segment.id)
                    .join(Chapter, Segment.chapter_id == Chapter.id)
                    .where(Chapter.work_id == "w1", Chapter.index == 1)
                )
            )
            .scalars()
            .all()
        )
    assert max(r.attempt for r in rows) == 2, "force : nouvelles tentatives publiées"


def test_all_defined_activities_registered_on_worker() -> None:
    """Every defined activity is registered on the production worker.

    A workflow that schedules an activity missing from `ACTIVITIES` fails in
    production ("not registered") while the tests pass - their workers
    are built by hand.
    """
    registered = set(ACTIVITIES)
    for info in pkgutil.iter_modules(activities_pkg.__path__):
        module = importlib.import_module(f"{activities_pkg.__name__}.{info.name}")
        for obj in vars(module).values():
            if getattr(obj, "__temporal_activity_definition", None) is not None:
                name = getattr(obj, "__name__", obj)
                assert obj in registered, f"activité non enregistrée sur le worker : {name}"
