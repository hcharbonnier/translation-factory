"""Persistance longue : commits par lot et reprise (SQLite reel).

Regression : `save_work` inserait toute l'oeuvre (purge + arcs + chapitres +
segments) dans une seule transaction, et les resets admin supprimaient tous les
`llm_calls` en un bloc. Sur SQLite le verrou d'ecriture etait tenu pendant toute
l'operation, bloquant les autres ecrivains.

Ces tests utilisent une vraie base SQLite fichier avec un delai de verrou court
(0.1 s) : une seconde session ecrit pendant l'operation et doit reussir.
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

from factory.db import persist
from factory.db.orm import Base, Chapter, LlmCall
from factory.db.orm import Work as WorkRow
from factory.models.ir import Chapter as IrChapter
from factory.models.ir import Segment, SegmentType, Work, source_hash


class CommitHookSession:
    """Session proxy : execute un hook apres chaque commit reussi."""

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
    """Engine SQLite reel, WAL et delai de verrou court (echec rapide en test)."""
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'persist-lock.db'}",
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


def _work(chapters: int = 4) -> Work:
    items: list[IrChapter] = []
    for index in range(1, chapters + 1):
        text = f"chapter {index} source"
        items.append(
            IrChapter(
                index=index,
                segments=[
                    Segment(
                        id=f"w-long.c{index:04d}.p00001",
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
    return Work(id="w-long", title="Long", source_sha256="a" * 64, chapters=items)


async def test_save_work_commits_per_chapter_and_releases_lock(
    lock_engine: AsyncEngine,
) -> None:
    session_factory = async_sessionmaker(lock_engine, expire_on_commit=False)
    observed: list[int] = []

    async def hook(commit_index: int) -> None:
        # Commit 1 = purge/fiche/arcs ; commit 2 = premier chapitre.
        if commit_index != 2:
            return
        async with session_factory() as other:
            committed = (
                await other.execute(select(func.count()).select_from(Chapter))
            ).scalar_one()
            assert committed == 1, "seul le premier chapitre est deja commite"
            # Ecriture concurrente : le verrou doit etre relache entre deux lots.
            other.add(LlmCall(role="probe", model="stub", status="ok"))
            await other.commit()
        observed.append(committed)

    async with session_factory() as raw:
        hooked = CommitHookSession(raw, hook)
        await persist.save_work(cast(AsyncSession, hooked), _work(4))

    assert observed == [1]
    assert hooked.commits >= 2, "au moins la fiche puis un chapitre"
    async with session_factory() as session:
        indexes = (
            (await session.execute(select(Chapter.index).order_by(Chapter.index)))
            .scalars()
            .all()
        )
        work = await session.get(WorkRow, "w-long")
    assert indexes == [1, 2, 3, 4]
    assert work is not None
    assert work.source_sha256 == "a" * 64


async def test_save_work_failure_keeps_committed_chapters_and_marks_incomplete(
    lock_engine: AsyncEngine,
) -> None:
    session_factory = async_sessionmaker(lock_engine, expire_on_commit=False)

    async def hook(commit_index: int) -> None:
        # Commit 3 = deuxieme chapitre (deja commite) : la panne survient apres.
        if commit_index == 3:
            raise RuntimeError("panne simulee")

    async with session_factory() as raw:
        hooked = CommitHookSession(raw, hook)
        with pytest.raises(RuntimeError, match="panne simulee"):
            await persist.save_work(cast(AsyncSession, hooked), _work(4))

    async with session_factory() as session:
        indexes = (
            (await session.execute(select(Chapter.index).order_by(Chapter.index)))
            .scalars()
            .all()
        )
        work = await session.get(WorkRow, "w-long")
    # Prefixe commite, chapitre courant annule, import non marque complet.
    assert indexes == [1, 2]
    assert work is not None
    assert work.source_sha256 is None, "une ingestion interrompue n'est pas complete"

    async with session_factory() as session:
        await persist.save_work(session, _work(4))

    async with session_factory() as session:
        indexes = (
            (await session.execute(select(Chapter.index).order_by(Chapter.index)))
            .scalars()
            .all()
        )
        work = await session.get(WorkRow, "w-long")
    assert indexes == [1, 2, 3, 4], "la re-ingestion est idempotente et complete"
    assert work is not None
    assert work.source_sha256 == "a" * 64


async def test_delete_llm_calls_batches_and_lets_a_concurrent_writer(
    lock_engine: AsyncEngine,
) -> None:
    session_factory = async_sessionmaker(lock_engine, expire_on_commit=False)
    async with session_factory() as session:
        session.add_all(
            [LlmCall(role="bulk", model="stub", status="ok") for _ in range(250)]
        )
        await session.commit()

    observed: list[int] = []

    async def hook(commit_index: int) -> None:
        if commit_index != 1:
            return
        async with session_factory() as other:
            remaining = (
                await other.execute(select(func.count()).select_from(LlmCall))
            ).scalar_one()
            assert remaining == 150, "le premier lot de 100 est parti"
            # Insertion concurrente apres le premier lot : verrou relache.
            other.add(LlmCall(role="late", model="stub", status="ok"))
            await other.commit()
        observed.append(remaining)

    async with session_factory() as raw:
        hooked = CommitHookSession(raw, hook)
        deleted = await persist.delete_llm_calls(cast(AsyncSession, hooked), batch_size=100)

    assert deleted == 250
    assert observed == [150]
    async with session_factory() as session:
        roles = (await session.execute(select(LlmCall.role))).scalars().all()
    assert roles == ["late"], "un appel insere apres le debut n'est pas poursuivi"


async def test_delete_llm_calls_respects_the_condition(lock_engine: AsyncEngine) -> None:
    session_factory = async_sessionmaker(lock_engine, expire_on_commit=False)
    async with session_factory() as session:
        session.add_all(
            [LlmCall(role="a", model="stub", status="ok", run_id="translate-w1") for _ in range(3)]
            + [LlmCall(role="b", model="stub", status="ok", run_id="translate-w2") for _ in range(2)]
        )
        await session.commit()

    async with session_factory() as session:
        deleted = await persist.delete_llm_calls(
            session, LlmCall.run_id == "translate-w1", batch_size=2
        )

    assert deleted == 3
    async with session_factory() as session:
        roles = (await session.execute(select(LlmCall.role).order_by(LlmCall.id))).scalars().all()
    assert roles == ["b", "b"]
