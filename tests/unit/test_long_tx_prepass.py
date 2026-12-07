"""Regression: no SQLite write transaction may span an LLM/HTTP call.

The inventory found write transactions kept open across slow calls, so another
writer (``jobs``/``llm_calls``) waits for the 30 s busy timeout and then fails
with ``database is locked``. These tests use a real file-backed SQLite engine
with a short lock timeout and a **second session** that writes a ``jobs`` row
while the module under test performs its second slow call.

The second write is the probe: with the old long transaction it raises
``database is locked`` immediately; with the short transactions it succeeds.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from factory.config import Settings
from factory.db.orm import Base, Job, LlmBackend, LlmCall, LlmModel, TermDecision
from factory.db.orm import Entity as EntityRow
from factory.db.orm import Work as WorkRow
from factory.db.persist import save_work
from factory.evaluation import chapter_ab as chab_mod
from factory.evaluation import translator_ab as ab_mod
from factory.llm import catalog as catalog_mod
from factory.llm.client import LlmResponseError, Usage
from factory.models.bible import Bible, EntityType
from factory.models.ir import Chapter, Segment, Work
from factory.models.prepass import ChapterExtraction
from factory.prepass import pipeline as prepass_pipeline
from factory.prepass import reduce as reduce_mod
from factory.prepass import review as review_mod
from factory.prepass import summaries as summaries_mod
from factory.prepass.nomenclature import NomenclatureDecision
from factory.prepass.reduce import ResolvedEntity, entity_id
from factory.web.routers import llm as llm_router
from tests.helpers import build_stub_gateway, default_models, make_transport

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest_asyncio.fixture
async def lock_engine(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    """Real SQLite engine, WAL and a short lock timeout (fail fast in tests)."""
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'long-tx.db'}",
        connect_args={"timeout": 0.1},
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _pragmas(dbapi_connection: Any, _record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield engine
    finally:
        await engine.dispose()


def _factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def _seed_work_and_job(
    session_factory: async_sessionmaker[AsyncSession], work_id: str
) -> int:
    async with session_factory() as session:
        session.add(WorkRow(id=work_id, title="T"))
        session.add(Job(work_id=work_id, stage="prepass", status="running"))
        await session.commit()
    async with session_factory() as session:
        job = (await session.execute(select(Job))).scalars().one()
        return job.id


async def _write_job(
    session_factory: async_sessionmaker[AsyncSession], job_id: int, marker: str
) -> None:
    """Second writer: updates ``jobs.progress`` on its own connection."""
    async with session_factory() as other:
        job = await other.get(Job, job_id)
        assert job is not None
        job.progress = {"marker": marker}
        await other.commit()


def _text_transport(
    session_factory: async_sessionmaker[AsyncSession],
    job_id: int,
    *,
    trigger_index: int,
    text: str = "Bonjour.",
) -> Any:
    """Transport that writes from a second session on the trigger call."""
    calls = {"n": 0}

    async def transport(
        model: str, body: dict[str, Any]
    ) -> tuple[str, Usage, int, float]:
        index = calls["n"]
        calls["n"] += 1
        if index == trigger_index:
            await _write_job(session_factory, job_id, f"call-{index}")
        return text, Usage(input_tokens=10, output_tokens=5), 1, 0.0

    return transport


# --------------------------------------------------------------- prepass folds


async def test_fold_commits_nominal_call_before_repair(
    lock_engine: AsyncEngine, tmp_path: Path
) -> None:
    """The nominal fold row is committed before the repair HTTP call."""
    session_factory = _factory(lock_engine)
    work = Work(
        id="w-fold", title="T", chapters=[Chapter(index=1, char_count=10, segments=[])]
    )
    job_id = await _seed_work_and_job(session_factory, work.id)
    long_text = "Phrase. " * (summaries_mod.MAX_SUMMARY_CHARS // 4)
    calls = {"n": 0}

    async def transport(
        model: str, body: dict[str, Any]
    ) -> tuple[str, Usage, int, float]:
        index = calls["n"]
        calls["n"] += 1
        if index == 1:
            # Second writer during the repair call. Pre-fix the nominal
            # ``llm_calls`` row is still uncommitted -> database is locked.
            await _write_job(session_factory, job_id, "repair")
            summary = "Resume resserre."
        else:
            summary = long_text
        return (
            json.dumps({"summary": summary}),
            Usage(input_tokens=10, output_tokens=5),
            1,
            0.0,
        )

    gateway = build_stub_gateway(None, transport, tmp_path)
    async with session_factory() as session:
        await save_work(session, work)
        await summaries_mod.store_summary(
            session, work.id, "chapter", f"{work.id}.c0001", "Resume."
        )
        await session.commit()
        outcome = await summaries_mod.build_work_summary(
            gateway, session, work, prompt_version="v1", model="m"
        )
        await session.commit()

    assert outcome.summary == "Resume resserre."
    assert calls["n"] == 2
    async with session_factory() as session:
        job = await session.get(Job, job_id)
        assert job is not None
        assert job.progress == {"marker": "repair"}


# ------------------------------------------------------------ llm catalog refresh


async def test_refresh_catalog_commits_per_backend(
    lock_engine: AsyncEngine, tmp_path: Path, monkeypatch: Any
) -> None:
    """Backend N's upserts are committed before backend N+1's HTTP fetch."""
    session_factory = _factory(lock_engine)
    async with session_factory() as session:
        session.add(WorkRow(id="w-cat", title="T"))
        session.add(Job(work_id="w-cat", stage="prepass", status="running"))
        for index in (1, 2):
            session.add(
                LlmBackend(
                    id=f"bk{index}",
                    name=f"backend-{index}",
                    provider="openai",
                    base_url=f"http://backend-{index}",
                    protocol="openai_chat",
                    timeout_s=1.0,
                    enabled=True,
                )
            )
        await session.commit()
    async with session_factory() as session:
        job = (await session.execute(select(Job))).scalars().one()
        job_id = job.id

    calls = {"n": 0}

    async def fake_fetch(
        backend: LlmBackend, *, api_key: str | None = None, timeout_s: float = 30.0
    ) -> dict[str, Any]:
        index = calls["n"]
        calls["n"] += 1
        if index == 1:
            # Second writer during the second backend fetch. Pre-fix the first
            # backend's upserts are flushed but uncommitted -> locked.
            await _write_job(session_factory, job_id, "backend-2")
        return {"models": [f"stub-{backend.id}"], "details": {}, "latency_ms": 1}

    async def fake_dev(*, timeout_s: float = 15.0) -> dict[str, Any]:
        return {}

    monkeypatch.setattr(catalog_mod, "fetch_provider_models", fake_fetch)
    monkeypatch.setattr(catalog_mod, "fetch_models_dev", fake_dev)

    async with session_factory() as session:
        auth = SimpleNamespace(user=SimpleNamespace(id=1))
        results = await llm_router.refresh_catalog(auth=auth, session=session)
        await session.commit()

    assert [result.backend_id for result in results] == ["bk1", "bk2"]
    assert calls["n"] == 2
    async with session_factory() as session:
        job = await session.get(Job, job_id)
        assert job is not None
        assert job.progress == {"marker": "backend-2"}


# --------------------------------------------------------------- review progress


def _decision(zh: str, fr: str) -> NomenclatureDecision:
    entity = ResolvedEntity(
        canonical_form=zh,
        type=EntityType.CHARACTER,
        first_chapter=1,
        revealed_at_chapter=1,
        frequency=1,
        chapters=[1],
    )
    return NomenclatureDecision(
        entity=entity, target_form=fr, strategie="s", justification="j"
    )


async def test_review_progress_is_written_after_commit(
    lock_engine: AsyncEngine, tmp_path: Path
) -> None:
    """``jobs.progress`` is written after the corrections commit (no self-lock)."""
    session_factory = _factory(lock_engine)
    work = Work(id="w1", title="T")
    async with session_factory() as session:
        session.add(WorkRow(id=work.id, title="T", source_language="zh-s", target_language="fr"))
        await session.flush()
        session.add(EntityRow(id="w1.e1", work_id=work.id, type="character", canonical_form="w1.e1"))
        session.add(Job(work_id=work.id, stage="prepass", status="running"))
        await session.commit()
    async with session_factory() as session:
        job = (await session.execute(select(Job))).scalars().one()
        job_id = job.id

    def handler(model: str, body: dict[str, Any]) -> str:
        system = body["messages"][0]["content"]
        if "conseil" in system.lower() or "tranches" in system or "arbitre" in system:
            payload = json.loads(body["messages"][1]["content"].split(":\n", 1)[1])
            return json.dumps(
                {
                    "decisions": [
                        {
                            "entity_id": item["entity_id"],
                            "target_form": "Jia corrige",
                            "strategie": "translate",
                            "confidence": 0.9,
                            "justification": "ok",
                        }
                        for item in payload
                    ]
                }
            )
        return (
            '{"verdicts": [{"entity_id": "w1.e1", "agree": false, '
            '"proposed_target_form": "Jia bis", "reason": "ambigu"}]}'
        )

    gateway = build_stub_gateway(None, make_transport(handler), tmp_path)
    events: list[dict[str, Any]] = []

    async def progress(event: dict[str, Any]) -> None:
        events.append(dict(event))
        if event.get("message") == "persistance des corrections" and event.get("current") == 1:
            # Pre-fix this runs before ``session.commit()`` while the
            # ``term_decisions`` writes are flushed -> database is locked.
            await _write_job(session_factory, job_id, "corrections")

    async with session_factory() as session:
        outcome = await review_mod.review_decisions(
            gateway,
            session,
            work,
            [_decision("jia", "Jia")],
            prompt_version="v1",
            reviewer_model="m",
            council_model="m",
            progress=progress,
        )
        await session.commit()

    assert len(outcome.corrections) == 1
    assert events[-1]["message"] == "persistance des corrections"
    async with session_factory() as session:
        job = await session.get(Job, job_id)
        assert job is not None
        assert job.progress == {"marker": "corrections"}


# ------------------------------------------------------- evaluation A/B routes


def _segment(work_id: str, chapter_index: int) -> Segment:
    return Segment(
        id=f"{work_id}.c{chapter_index:04d}.s0001",
        chapter_index=chapter_index,
        index=0,
        source_text="Bonjour.",
        source_hash="hash",
        char_count=8,
    )


def _install_translator_ab_fakes(
    monkeypatch: Any,
    candidate: Any,
    chapter_segments: dict[int, list[str]],
) -> None:
    """Install the evaluation helpers, keeping the real gateway/journal path."""

    async def fake_context(
        session: AsyncSession, work: Any, bible: Any, alias_index: Any, window: Any, **kwargs: Any
    ) -> tuple[Any, Any, None]:
        return SimpleNamespace(chapter_index=window.chapter_index), candidate, None

    async def fake_scene(
        gateway: Any, session: AsyncSession, context: Any, **kwargs: Any
    ) -> object:
        await gateway.complete_text(
            session=session,
            role="analyst",
            messages=[{"role": "user", "content": "scene"}],
            idempotency_key=f"scene-{context.chapter_index}",
            prompt_version="v1",
        )
        return object()

    async def fake_translate(
        gateway: Any,
        session: AsyncSession,
        context: Any,
        scene: Any,
        **kwargs: Any,
    ) -> dict[str, str]:
        text, _call = await gateway.complete_text(
            session=session,
            role="translator",
            messages=[{"role": "user", "content": "translate"}],
            idempotency_key=f"translate-{context.chapter_index}",
            prompt_version="v1",
        )
        return {segment_id: text for segment_id in chapter_segments[context.chapter_index]}

    async def fake_fill(
        gateway: Any, session_factory: Any, rows: list[Any], **kwargs: Any
    ) -> list[Any]:
        return [replace(row, human="accepted") for row in rows]

    async def fake_bible(session: AsyncSession, work_id: str) -> Bible:
        return Bible(work_id=work_id, version=1)

    monkeypatch.setattr(ab_mod.persist, "load_bible", fake_bible)
    monkeypatch.setattr(ab_mod.translation_pipeline, "_build_window_context", fake_context)
    monkeypatch.setattr(ab_mod.scene_mod, "analyze_scene", fake_scene)
    monkeypatch.setattr(ab_mod.translator_mod, "translate_window", fake_translate)
    monkeypatch.setattr(ab_mod.proxy_annotation, "fill_candidates_proxy", fake_fill)


async def test_translator_ab_commits_scene_and_each_chapter(
    lock_engine: AsyncEngine, tmp_path: Path, monkeypatch: Any
) -> None:
    """Each chapter's scene and translation are committed before the next one."""
    session_factory = _factory(lock_engine)
    work = Work(
        id="w-ab",
        title="T",
        chapters=[
            Chapter(index=1, segments=[_segment("w-ab", 1)]),
            Chapter(index=2, segments=[_segment("w-ab", 2)]),
        ],
    )
    job_id = await _seed_work_and_job(session_factory, work.id)
    models = default_models()
    candidate = models.get("translator")
    chapter_segments = {
        chapter.index: [segment.id for segment in chapter.segments]
        for chapter in work.chapters
    }
    _install_translator_ab_fakes(monkeypatch, candidate, chapter_segments)

    # Chapter 1: scene (call 0), translation (call 1). Chapter 2: scene (call 2).
    # Pre-fix chapter 1's rows are uncommitted at call 2 -> database is locked.
    transport = _text_transport(session_factory, job_id, trigger_index=2)
    gateway = build_stub_gateway(
        None, transport, tmp_path, run_id="ab-test", models=models
    )
    settings = Settings(prompts_dir=REPO_ROOT / "prompts", artifacts_dir=tmp_path)
    game_rows = [
        {"segment_id": seg.id, "human": "accepted"}
        for seg in (_segment("w-ab", 1), _segment("w-ab", 2))
    ]

    async with session_factory() as session:
        report = await ab_mod.run_translator_ab(
            session,
            session_factory,
            work,
            gateway,
            settings,
            models,
            translator_model=candidate.model,
            game_rows=game_rows,
        )

    assert report.n == 2
    async with session_factory() as session:
        job = await session.get(Job, job_id)
        assert job is not None
        assert job.progress == {"marker": "call-2"}


async def test_chapter_ab_commits_scene_before_translation(
    lock_engine: AsyncEngine, tmp_path: Path, monkeypatch: Any
) -> None:
    """The scene row is committed before the chapter translation HTTP call."""
    session_factory = _factory(lock_engine)
    segment = _segment("w-chab", 1)
    work = Work(id="w-chab", title="T", chapters=[Chapter(index=1, segments=[segment])])
    job_id = await _seed_work_and_job(session_factory, work.id)
    models = default_models()
    candidate = models.get("translator")

    async def fake_context(
        session: AsyncSession, work: Any, bible: Any, alias_index: Any, window: Any, **kwargs: Any
    ) -> tuple[Any, Any, None]:
        return SimpleNamespace(chapter_index=window.chapter_index), candidate, None

    async def fake_scene(
        gateway: Any, session: AsyncSession, context: Any, **kwargs: Any
    ) -> object:
        await gateway.complete_text(
            session=session,
            role="analyst",
            messages=[{"role": "user", "content": "scene"}],
            idempotency_key=f"scene-{context.chapter_index}",
            prompt_version="v1",
        )
        return object()

    def fake_messages(context: Any, scene: Any, prompt: str, target_language: str) -> list[dict[str, str]]:
        return [{"role": "user", "content": "translate"}]

    def fake_key(context: Any, *args: Any, **kwargs: Any) -> str:
        return f"chapter-{context.chapter_index}"

    def fake_align(*args: Any, **kwargs: Any) -> Any:
        raise ValueError("stub alignment failure")

    async def fake_bible(session: AsyncSession, work_id: str) -> Bible:
        return Bible(work_id=work_id, version=1)

    def fake_format(*args: Any, **kwargs: Any) -> tuple[str, str, str, str, str | None]:
        return ("scene", "chapter", "", "", None)

    monkeypatch.setattr(chab_mod.persist, "load_bible", fake_bible)
    monkeypatch.setattr(chab_mod.translation_pipeline, "_build_window_context", fake_context)
    monkeypatch.setattr(chab_mod.translation_pipeline, "_format_prompts", fake_format)
    monkeypatch.setattr(chab_mod.scene_mod, "analyze_scene", fake_scene)
    monkeypatch.setattr(chab_mod.scene_mod, "load_scene_prompt", lambda *a, **k: "scene")
    monkeypatch.setattr(chab_mod, "load_variant_prompt", lambda *a, **k: "chapter")
    monkeypatch.setattr(chab_mod, "build_chapter_messages", fake_messages)
    monkeypatch.setattr(chab_mod.translator_mod, "translation_key", fake_key)
    monkeypatch.setattr(chab_mod, "align_paragraphs", fake_align)

    # Scene (call 0) then translation (call 1). Pre-fix the scene row is
    # uncommitted at call 1 -> database is locked.
    transport = _text_transport(session_factory, job_id, trigger_index=1)
    gateway = build_stub_gateway(None, transport, tmp_path, run_id="chab-test", models=models)
    settings = Settings(prompts_dir=REPO_ROOT / "prompts", artifacts_dir=tmp_path)

    async with session_factory() as session:
        report = await chab_mod.run_chapter_ab(
            session,
            session_factory,
            work,
            gateway,
            settings,
            models,
            translator_model=candidate.model,
            game_rows=[{"segment_id": segment.id, "human": "accepted"}],
            prompt_file=tmp_path / "chapter.md",
        )

    assert report.chapter_errors
    async with session_factory() as session:
        job = await session.get(Job, job_id)
        assert job is not None
        assert job.progress == {"marker": "call-1"}


# ------------------------------------------------------- prepass reduction persist


async def test_persist_reduction_commits_between_families(
    lock_engine: AsyncEngine, monkeypatch: Any
) -> None:
    """Each persistence family is committed before the next one starts."""
    session_factory = _factory(lock_engine)
    work = Work(id="w-red", title="T")
    job_id = await _seed_work_and_job(session_factory, work.id)
    entities = [
        ResolvedEntity(
            canonical_form="jia",
            type=EntityType.CHARACTER,
            first_chapter=1,
            revealed_at_chapter=1,
            frequency=1,
            chapters=[1],
            aliases={"jia": [1]},
        )
    ]
    real_persist_facts = reduce_mod.persist_facts

    async def slow_persist_facts(
        session: AsyncSession,
        work: Any,
        extractions: dict[int, ChapterExtraction],
        entities: list[ResolvedEntity],
    ) -> None:
        # Second writer at the start of family 2: family 1 must be committed.
        await _write_job(session_factory, job_id, "facts")
        await real_persist_facts(session, work, extractions, entities)

    monkeypatch.setattr(reduce_mod, "persist_facts", slow_persist_facts)

    async with session_factory() as session:
        await prepass_pipeline._persist_reduction(session, work, entities, {})

    async with session_factory() as session:
        job = await session.get(Job, job_id)
        assert job is not None
        assert job.progress == {"marker": "facts"}
        # Family 1 (entities) is durably committed.
        row = await session.get(EntityRow, entity_id(work.id, "jia"))
        assert row is not None

# ------------------------------------------------- review progress failure path


async def test_review_progress_failure_after_commit_keeps_corrections(
    lock_engine: AsyncEngine, tmp_path: Path
) -> None:
    """A progress write failure after commit must not roll back corrections."""
    session_factory = _factory(lock_engine)
    work = Work(id="w1", title="T")
    async with session_factory() as session:
        session.add(
            WorkRow(
                id=work.id,
                title="T",
                source_language="zh-s",
                target_language="fr",
            )
        )
        await session.flush()
        session.add(
            EntityRow(
                id="w1.e1",
                work_id=work.id,
                type="character",
                canonical_form="w1.e1",
            )
        )
        session.add(Job(work_id=work.id, stage="prepass", status="running"))
        await session.commit()

    def handler(model: str, body: dict[str, Any]) -> str:
        system = body["messages"][0]["content"]
        if "conseil" in system.lower() or "tranches" in system or "arbitre" in system:
            payload = json.loads(body["messages"][1]["content"].split(":\n", 1)[1])
            return json.dumps(
                {
                    "decisions": [
                        {
                            "entity_id": item["entity_id"],
                            "target_form": "Jia corrige",
                            "strategie": "translate",
                            "confidence": 0.9,
                            "justification": "ok",
                        }
                        for item in payload
                    ]
                }
            )
        return (
            '{"verdicts": [{"entity_id": "w1.e1", "agree": false, '
            '"proposed_target_form": "Jia bis", "reason": "ambigu"}]}'
        )

    gateway = build_stub_gateway(None, make_transport(handler), tmp_path)

    async def progress(event: dict[str, Any]) -> None:
        if event.get("message") == "persistance des corrections" and event.get("current") == 1:
            raise RuntimeError("progress write failed")

    with pytest.raises(RuntimeError, match="progress write failed"):
        async with session_factory() as session:
            await review_mod.review_decisions(
                gateway,
                session,
                work,
                [_decision("jia", "Jia")],
                prompt_version="v1",
                reviewer_model="m",
                council_model="m",
                progress=progress,
            )

    async with session_factory() as session:
        rows = (
            await session.execute(
                select(TermDecision).where(TermDecision.entity_id == "w1.e1")
            )
        ).scalars().all()
        assert any(row.target_form == "Jia corrige" for row in rows)


# -------------------------------------------------- catalog failure / rerun


async def test_refresh_catalog_failing_backend_commits_nothing_and_keeps_earlier(
    lock_engine: AsyncEngine, monkeypatch: Any
) -> None:
    """A failing backend commits nothing; the earlier backend stays committed."""
    session_factory = _factory(lock_engine)
    async with session_factory() as session:
        session.add(WorkRow(id="w-cat-fail", title="T"))
        session.add(Job(work_id="w-cat-fail", stage="prepass", status="running"))
        for index in (1, 2):
            session.add(
                LlmBackend(
                    id=f"bk{index}",
                    name=f"backend-{index}",
                    provider="openai",
                    base_url=f"http://backend-{index}",
                    protocol="openai_chat",
                    timeout_s=1.0,
                    enabled=True,
                )
            )
        await session.commit()
    async with session_factory() as session:
        job = (await session.execute(select(Job))).scalars().one()
        job_id = job.id

    calls = {"n": 0}

    async def fake_fetch(
        backend: LlmBackend, *, api_key: str | None = None, timeout_s: float = 30.0
    ) -> dict[str, Any]:
        index = calls["n"]
        calls["n"] += 1
        if index == 1:
            # Second writer during the failing backend fetch: backend 1 must
            # already be committed (no pending write across this HTTP call).
            await _write_job(session_factory, job_id, "backend-2-fetch")
            raise catalog_mod.CatalogError("backend 2 unreachable")
        return {"models": [f"stub-{backend.id}"], "details": {}, "latency_ms": 1}

    async def fake_dev(*, timeout_s: float = 15.0) -> dict[str, Any]:
        return {}

    monkeypatch.setattr(catalog_mod, "fetch_provider_models", fake_fetch)
    monkeypatch.setattr(catalog_mod, "fetch_models_dev", fake_dev)

    async with session_factory() as session:
        auth = SimpleNamespace(user=SimpleNamespace(id=1))
        results = await llm_router.refresh_catalog(auth=auth, session=session)
        await session.commit()

    assert [result.backend_id for result in results] == ["bk1"]
    async with session_factory() as session:
        models = (await session.execute(select(LlmModel))).scalars().all()
        assert {model.backend_id for model in models} == {"bk1"}
        job = await session.get(Job, job_id)
        assert job is not None
        assert job.progress == {"marker": "backend-2-fetch"}


async def test_refresh_catalog_rerun_is_idempotent(
    lock_engine: AsyncEngine, monkeypatch: Any
) -> None:
    """A second refresh reuses the existing rows instead of duplicating them."""
    session_factory = _factory(lock_engine)
    await _seed_work_and_job(session_factory, "w-cat-rerun")
    async with session_factory() as session:
        session.add(
            LlmBackend(
                id="bk1",
                name="backend-1",
                provider="openai",
                base_url="http://backend-1",
                protocol="openai_chat",
                timeout_s=1.0,
                enabled=True,
            )
        )
        await session.commit()

    async def fake_fetch(
        backend: LlmBackend, *, api_key: str | None = None, timeout_s: float = 30.0
    ) -> dict[str, Any]:
        return {"models": ["stub-model"], "details": {}, "latency_ms": 1}

    async def fake_dev(*, timeout_s: float = 15.0) -> dict[str, Any]:
        return {}

    monkeypatch.setattr(catalog_mod, "fetch_provider_models", fake_fetch)
    monkeypatch.setattr(catalog_mod, "fetch_models_dev", fake_dev)

    async with session_factory() as session:
        auth = SimpleNamespace(user=SimpleNamespace(id=1))
        first = await llm_router.refresh_catalog(auth=auth, session=session)
        await session.commit()
    async with session_factory() as session:
        auth = SimpleNamespace(user=SimpleNamespace(id=1))
        second = await llm_router.refresh_catalog(auth=auth, session=session)
        await session.commit()

    assert [result.discovered for result in first] == [1]
    assert [result.discovered for result in second] == [0]
    async with session_factory() as session:
        models = (await session.execute(select(LlmModel))).scalars().all()
        assert len(models) == 1


# ------------------------------------------- evaluation A/B partial progress


async def test_translator_ab_failure_keeps_earlier_chapters_and_resume_reuses_cache(
    lock_engine: AsyncEngine, tmp_path: Path, monkeypatch: Any
) -> None:
    """Chapter 1 stays committed on a later failure; resume reuses its calls."""
    session_factory = _factory(lock_engine)
    work = Work(
        id="w-ab-resume",
        title="T",
        chapters=[
            Chapter(index=1, segments=[_segment("w-ab-resume", 1)]),
            Chapter(index=2, segments=[_segment("w-ab-resume", 2)]),
        ],
    )
    await _seed_work_and_job(session_factory, work.id)
    models = default_models()
    candidate = models.get("translator")
    chapter_segments = {
        chapter.index: [segment.id for segment in chapter.segments]
        for chapter in work.chapters
    }
    _install_translator_ab_fakes(monkeypatch, candidate, chapter_segments)
    settings = Settings(prompts_dir=REPO_ROOT / "prompts", artifacts_dir=tmp_path)
    game_rows = [
        {"segment_id": seg.id, "human": "accepted"}
        for seg in (_segment("w-ab-resume", 1), _segment("w-ab-resume", 2))
    ]

    failing_calls = {"n": 0}

    async def failing_transport(
        model: str, body: dict[str, Any]
    ) -> tuple[str, Usage, int, float]:
        index = failing_calls["n"]
        failing_calls["n"] += 1
        if index == 2:
            raise RuntimeError("transport down")
        return "Bonjour.", Usage(input_tokens=10, output_tokens=5), 1, 0.0

    failing_gateway = build_stub_gateway(
        None, failing_transport, tmp_path, run_id="ab-resume", models=models
    )
    with pytest.raises(LlmResponseError):
        async with session_factory() as session:
            await ab_mod.run_translator_ab(
                session,
                session_factory,
                work,
                failing_gateway,
                settings,
                models,
                translator_model=candidate.model,
                game_rows=game_rows,
            )

    async with session_factory() as session:
        rows = (
            await session.execute(select(LlmCall).where(LlmCall.run_id == "ab-resume"))
        ).scalars().all()
        ok_keys = {row.idempotency_key for row in rows if row.status == "ok"}
    assert {"scene-1", "translate-1"} <= ok_keys

    resumed_calls = {"n": 0}

    async def resumed_transport(
        model: str, body: dict[str, Any]
    ) -> tuple[str, Usage, int, float]:
        resumed_calls["n"] += 1
        return "Bonjour.", Usage(input_tokens=10, output_tokens=5), 1, 0.0

    resumed_gateway = build_stub_gateway(
        None, resumed_transport, tmp_path, run_id="ab-resume", models=models
    )
    async with session_factory() as session:
        report = await ab_mod.run_translator_ab(
            session,
            session_factory,
            work,
            resumed_gateway,
            settings,
            models,
            translator_model=candidate.model,
            game_rows=game_rows,
        )

    assert report.n == 2
    # Only chapter 2 (scene + translation) hits the transport on resume.
    assert resumed_calls["n"] == 2
