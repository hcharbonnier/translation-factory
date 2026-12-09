"""Long invalidation: per-chapter commits and resume (real SQLite).

Regression: `mark_stale` looped over all chapters then only did a
`flush`, the final commit being left to the caller. On SQLite the write
lock was held during the whole loop. The `batch_commit` mode commits
each chapter and releases the lock; a failure leaves a `stale` prefix
that can be resumed idempotently.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any, cast

import pytest
import pytest_asyncio
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from factory.audit import invalidation
from factory.audit.invalidation import mark_stale
from factory.db import persist
from factory.db.orm import Base, Chapter, LlmCall, Translation
from factory.db.orm import Work as WorkRow
from factory.models.ir import Chapter as IrChapter
from factory.models.ir import Segment, SegmentType, Work, source_hash


class CommitHookSession:
    """Session proxy: runs a hook after each successful commit."""

    def __init__(
        self,
        session: AsyncSession,
        hook: Callable[[int], Awaitable[None]],
    ) -> None:
        self._session = session
        self._hook = hook
        self.commits = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self._session, name)

    async def commit(self) -> None:
        await self._session.commit()
        self.commits += 1
        await self._hook(self.commits)


@pytest_asyncio.fixture
async def lock_engine(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'invalidation-lock.db'}",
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


def _work(chapters: int = 3) -> Work:
    items: list[IrChapter] = []
    for index in range(1, chapters + 1):
        text = f"chapter {index} source"
        items.append(
            IrChapter(
                index=index,
                segments=[
                    Segment(
                        id=f"w-inv.c{index:04d}.p00001",
                        chapter_index=index,
                        index=0,
                        source_text=text,
                        source_hash=source_hash(text),
                        char_count=len(text),
                        type=SegmentType.NARRATION,
                    )
                ],
            )
        )
    return Work(id="w-inv", title="Inv", source_sha256="b" * 64, chapters=items)


async def _seed(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    chapters: int = 3,
    translated_chapters: tuple[int, ...] | None = None,
) -> None:
    translated = (
        tuple(range(1, chapters + 1))
        if translated_chapters is None
        else translated_chapters
    )
    async with session_factory() as session:
        await persist.save_work(session, _work(chapters))
        session.add_all(
            [
                Translation(
                    segment_id=f"w-inv.c{index:04d}.p00001",
                    attempt=1,
                    texte="traduction",
                    context_hash="hash",
                    idempotency_key=f"key-{index}",
                    model="stub",
                    prompt_version="v1",
                    bible_version=1,
                    status="accepted",
                )
                for index in translated
            ]
        )
        await session.commit()


async def test_mark_stale_commits_per_chapter_and_releases_lock(
    lock_engine: AsyncEngine,
) -> None:
    session_factory = async_sessionmaker(lock_engine, expire_on_commit=False)
    await _seed(session_factory)
    observed: list[int] = []

    async def hook(commit_index: int) -> None:
        if commit_index != 1:
            return
        async with session_factory() as other:
            stale = (
                await other.execute(
                    select(func.count())
                    .select_from(Translation)
                    .where(Translation.status == "stale")
                )
            ).scalar_one()
            assert stale == 1, "seul le premier chapitre est marque a ce commit"
            # Concurrent write: the lock must be released between chapters.
            other.add(LlmCall(role="probe", model="stub", status="ok"))
            await other.commit()
        observed.append(stale)

    async with session_factory() as raw:
        hooked = CommitHookSession(raw, hook)
        count = await mark_stale(
            cast(AsyncSession, hooked),
            "w-inv",
            [1, 2, 3],
            batch_commit=True,
            lock_work=True,
        )

    assert count == 3
    assert observed == [1]
    async with session_factory() as session:
        statuses = (
            (await session.execute(select(Translation.status))).scalars().all()
        )
        work = await session.get(WorkRow, "w-inv")
    assert statuses == ["stale", "stale", "stale"]
    assert work is not None
    assert work.job_lock_seq == 3, "le verrou oeuvre est re-acquis par lot"


async def test_mark_stale_partial_failure_resumes_idempotently(
    lock_engine: AsyncEngine,
) -> None:
    session_factory = async_sessionmaker(lock_engine, expire_on_commit=False)
    await _seed(session_factory)

    async def hook(commit_index: int) -> None:
        # Commit 2 = second chapter (already committed): failure after.
        if commit_index == 2:
            raise RuntimeError("panne simulee")

    async with session_factory() as raw:
        hooked = CommitHookSession(raw, hook)
        with pytest.raises(RuntimeError, match="panne simulee"):
            await mark_stale(
                cast(AsyncSession, hooked),
                "w-inv",
                [1, 2, 3],
                batch_commit=True,
            )

    async with session_factory() as session:
        statuses = (
            (await session.execute(select(Translation.status).order_by(Translation.id)))
            .scalars()
            .all()
        )
    assert statuses == ["stale", "stale", "accepted"]

    async with session_factory() as session:
        remaining = await mark_stale(session, "w-inv", [1, 2, 3], batch_commit=True)
    assert remaining == 1, "seul le chapitre encore final reste a marquer"

    async with session_factory() as session:
        statuses = (await session.execute(select(Translation.status))).scalars().all()
    assert statuses == ["stale", "stale", "stale"]


async def test_mark_stale_bulk_skips_chapters_without_final_rows(
    lock_engine: AsyncEngine,
) -> None:
    session_factory = async_sessionmaker(lock_engine, expire_on_commit=False)
    await _seed(session_factory, translated_chapters=(1, 3))

    async with session_factory() as session:
        count = await mark_stale(session, "w-inv", [1, 2, 3], batch_commit=False)
        await session.commit()

    assert count == 2
    async with session_factory() as session:
        statuses = dict(
            (await session.execute(select(Chapter.index, Chapter.status))).all()
        )
    assert statuses == {1: "stale", 2: "ingested", 3: "stale"}


async def test_mark_stale_bulk_chunks_large_work(
    lock_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The atomic path bounds the `IN` clauses by chapter batches."""
    monkeypatch.setattr(invalidation, "STALE_CHAPTER_CHUNK", 2)
    session_factory = async_sessionmaker(lock_engine, expire_on_commit=False)
    await _seed(session_factory, chapters=5)

    async with session_factory() as session:
        count = await mark_stale(
            session, "w-inv", [1, 2, 3, 4, 5], batch_commit=False
        )
        await session.commit()

    assert count == 5
    async with session_factory() as session:
        statuses = (await session.execute(select(Translation.status))).scalars().all()
    assert statuses == ["stale"] * 5


async def test_mark_stale_bulk_opt_out_does_not_commit(
    lock_engine: AsyncEngine,
) -> None:
    """`batch_commit=False` leaves the commit to the caller (atomicity)."""
    session_factory = async_sessionmaker(lock_engine, expire_on_commit=False)
    await _seed(session_factory, chapters=3)

    async with session_factory() as session:
        count = await mark_stale(session, "w-inv", [1, 2, 3], batch_commit=False)
        assert count == 3
        # Another connection does not see the uncommitted writes.
        async with session_factory() as other:
            statuses = (
                (await other.execute(select(Translation.status))).scalars().all()
            )
        assert statuses == ["accepted", "accepted", "accepted"]
        await session.commit()

    async with session_factory() as session:
        statuses = (await session.execute(select(Translation.status))).scalars().all()
    assert statuses == ["stale", "stale", "stale"]
