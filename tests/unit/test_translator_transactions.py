"""Regression: translation LLM calls never hold a SQLite writer lock.

The translation helpers journal every LLM call in `llm_calls` with a flush.
When a helper runs a second LLM call (missing-segment retry, divided window,
AI proposal retry) before the caller commits, the flushed row keeps the SQLite
write lock for the whole second call and other writers fail with
`database is locked` after the busy timeout.

These tests use a real SQLite file with a short lock timeout. A fake gateway
journals one row per call (like the real gateway) and, on the second call,
opens a separate session that updates a `jobs` row and counts the committed
`llm_calls`: the write must succeed and the first call must already be
visible before the retry is emitted.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest_asyncio
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from factory.context.alias_index import AliasIndex
from factory.context.assembler import (
    AssembledContext,
    Continuity,
    Window,
    assemble_context,
)
from factory.db.orm import Base, Job, LlmCall, Work
from factory.llm.client import LlmTruncatedError
from factory.models.bible import Bible
from factory.models.ir import Segment, SegmentType, source_hash
from factory.models.translation import SceneAnalysis, TranslationItem, TranslationOutput
from factory.translation import translator as translator_mod


def _seg(index: int) -> Segment:
    source = f"Source {index}."
    return Segment(
        id=f"w1.c0001.p{index:05d}",
        chapter_index=1,
        index=index,
        source_text=source,
        source_hash=source_hash(source),
        char_count=len(source),
        type=SegmentType.NARRATION,
    )


def _assembled(segments: list[Segment]) -> AssembledContext:
    window = Window(work_id="w1", chapter_index=1, segments=tuple(segments))
    return assemble_context(
        window=window,
        bible=Bible(work_id="w1", version=1),
        alias_index=AliasIndex([]),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )


def _window_ids(messages: list[dict[str, str]]) -> list[str]:
    """Segment IDs actually carried by the window block of a translate call."""
    content = messages[-1]["content"]
    return list(dict.fromkeys(re.findall(r"\[(w1\.c\d+\.p\d+)\|", content)))


class ProbeGateway:
    """Gateway stub: journals `llm_calls` and probes the DB on given calls.

    `probe_before` lists call indexes that first open a second session, update
    the seeded `jobs` row and count the visible `llm_calls`. With a writer lock
    still held by the caller, the update raises `database is locked` (short
    timeout); after a commit it succeeds and the count proves the previous call
    is visible before the retry is emitted.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        job_id: int,
        *,
        probe_before: set[int] | None = None,
        truncate_at: int | None = None,
        returns: list[list[str] | None] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._job_id = job_id
        self._probe_before = probe_before or set()
        self._truncate_at = truncate_at
        self._returns = returns
        self.calls = 0
        self.keys: list[str] = []
        self.visible_counts: list[int] = []

    async def complete_resilient(
        self,
        *,
        session: AsyncSession,
        plan: Any,
        schema: type[Any],
        prompt_version: str | None = None,
        replays: Any = (),
        bible_version: int | None = None,
        call_context: Any = None,
        **_kwargs: Any,
    ) -> tuple[TranslationOutput, LlmCall]:
        index = self.calls
        self.calls += 1
        self.keys.append(plan.key)
        if index in self._probe_before:
            async with self._session_factory() as other:
                job = await other.get(Job, self._job_id)
                assert job is not None
                job.progress = {"probe": index}
                await other.commit()
                count = (
                    await other.execute(select(func.count()).select_from(LlmCall))
                ).scalar_one()
            self.visible_counts.append(count)
        ids = _window_ids(plan.messages)
        truncate = self._truncate_at == index
        call = LlmCall(
            role=plan.role,
            model="stub-model",
            prompt_version=prompt_version,
            idempotency_key=plan.key,
            status="error" if truncate else "ok",
        )
        session.add(call)
        await session.flush()
        if truncate:
            raise LlmTruncatedError("tronque")
        wanted = ids
        if self._returns is not None and index < len(self._returns):
            override = self._returns[index]
            if override is not None:
                wanted = override
        return (
            TranslationOutput(
                translations=[
                    TranslationItem(id=segment_id, target=f"T({segment_id})")
                    for segment_id in wanted
                ]
            ),
            call,
        )


@pytest_asyncio.fixture
async def lock_engine(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    """Real SQLite file, WAL and short busy timeout (fast failure in tests)."""
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'translator-lock.db'}",
        connect_args={"timeout": 0.1},
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _pragmas(dbapi_connection: Any, _record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield engine
    finally:
        await engine.dispose()


async def _seed_job(session_factory: async_sessionmaker[AsyncSession]) -> int:
    async with session_factory() as session:
        session.add(Work(id="w1", title="Oeuvre"))
        await session.commit()
    async with session_factory() as session:
        job = Job(work_id="w1", stage="translate", status="running")
        session.add(job)
        await session.commit()
        await session.refresh(job)
        return job.id


async def test_missing_segment_retry_commits_before_second_call(
    lock_engine: AsyncEngine,
) -> None:
    """The first translate call is committed before the missing-segment retry."""
    session_factory = async_sessionmaker(lock_engine, expire_on_commit=False)
    job_id = await _seed_job(session_factory)
    segments = [_seg(0), _seg(1)]
    context = _assembled(segments)
    gateway = ProbeGateway(
        session_factory,
        job_id,
        probe_before={1},
        returns=[[segments[0].id], None],
    )

    async with session_factory() as session:
        result = await translator_mod.translate_window(
            gateway,  # type: ignore[arg-type]
            session,
            context,
            SceneAnalysis(),
            translate_prompt="PROMPT",
            prompt_version="v1",
            analyst_model="m/analyst",
            translator_model="m/translator",
        )

    assert result == {segment.id: f"T({segment.id})" for segment in segments}
    assert gateway.calls == 2
    assert gateway.visible_counts == [1]


async def test_divided_window_commits_each_part(lock_engine: AsyncEngine) -> None:
    """Each divided part is committed before the next part's LLM call."""
    session_factory = async_sessionmaker(lock_engine, expire_on_commit=False)
    job_id = await _seed_job(session_factory)
    segments = [_seg(index) for index in range(4)]
    context = _assembled(segments)
    gateway = ProbeGateway(
        session_factory,
        job_id,
        probe_before={1, 2},
        truncate_at=0,
    )

    async with session_factory() as session:
        result = await translator_mod.translate_window(
            gateway,  # type: ignore[arg-type]
            session,
            context,
            SceneAnalysis(),
            translate_prompt="PROMPT",
            prompt_version="v1",
            analyst_model="m/analyst",
            translator_model="m/translator",
        )

    assert result == {segment.id: f"T({segment.id})" for segment in segments}
    assert gateway.calls == 3
    # Part 1 sees the committed truncated attempt (1), part 2 sees part 1 (2).
    assert gateway.visible_counts == [1, 2]


async def test_ai_proposal_retry_commits_before_second_call(
    lock_engine: AsyncEngine,
) -> None:
    """The AI proposal call is committed before its missing-segment retry."""
    session_factory = async_sessionmaker(lock_engine, expire_on_commit=False)
    job_id = await _seed_job(session_factory)
    segment = _seg(0)
    context = _assembled([segment])
    gateway = ProbeGateway(
        session_factory,
        job_id,
        probe_before={1},
        returns=[[], None],
    )

    async with session_factory() as session:
        text, _call = await translator_mod.translate_segment_proposal(
            gateway,  # type: ignore[arg-type]
            session,
            context,
            SceneAnalysis(),
            key="proposal-key",
            translate_prompt="PROMPT",
            prompt_version="v1",
            analyst_model="m/analyst",
            translator_model="m/translator",
        )

    assert text == f"T({segment.id})"
    assert gateway.calls == 2
    assert gateway.visible_counts == [1]
