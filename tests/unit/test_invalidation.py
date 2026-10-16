"""Unit tests : invalidation par hash (M4, invariant 6)."""

from __future__ import annotations

import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from factory.audit.invalidation import find_stale_chapters, invalidate_stale, mark_stale
from factory.context.alias_index import AliasIndex
from factory.db import persist
from factory.db.orm import Base
from factory.models.bible import Alias, Bible, Entity, EntityType, TermDecision
from factory.models.ir import Arc, Chapter, Segment, SegmentType, Work, source_hash


@pytest_asyncio.fixture
async def db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


def _make_work() -> Work:
    segments_c1 = [
        Segment(
            id="w1.c0001.p00001", chapter_index=1, index=0,
            source_text="林黛玉醒来。", source_hash=source_hash("林黛玉醒来。"),
            char_count=6, type=SegmentType.NARRATION,
        ),
    ]
    segments_c2 = [
        Segment(
            id="w1.c0002.p00001", chapter_index=2, index=0,
            source_text="他来到洛阳城。", source_hash=source_hash("他来到洛阳城。"),
            char_count=7, type=SegmentType.NARRATION,
        ),
    ]
    return Work(
        id="w1",
        title="Test",
        chapters=[
            Chapter(index=1, segments=segments_c1),
            Chapter(index=2, segments=segments_c2),
        ],
        arcs=[Arc(index=0, chapter_start=1, chapter_end=2)],
    )


def _make_bible() -> Bible:
    return Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(id="e1", work_id="w1", type=EntityType.CHARACTER, canonical_form="林黛玉"),
        ],
        aliases=[Alias(entity_id="e1", alias_form="林黛玉", frequency=5)],
        decisions=[
            TermDecision(id="d1", entity_id="e1", target_form="Lin Daiyu", version=1),
        ],
    )


async def _setup(db: async_sessionmaker[AsyncSession]) -> None:
    work = _make_work()
    async with db() as session:
        await persist.save_work(session, work)


async def test_no_stale_when_bible_unchanged(db) -> None:
    """Pas de chapitre stale si la bible n'a pas changé."""
    await _setup(db)
    bible = _make_bible()
    index = AliasIndex([("林黛玉", "e1")])
    async with db() as session:
        stale = await find_stale_chapters(
            session, "w1", bible, index, "model-x", "v1"
        )
    assert stale == []


async def test_mark_stale_marks_translations(db) -> None:
    """mark_stale marque les traductions finales comme stale."""
    await _setup(db)
    from factory.db.orm import Translation

    async with db() as session:
        for i, (seg_id, _ch) in enumerate([("w1.c0001.p00001", 1), ("w1.c0002.p00001", 2)]):
            session.add(
                Translation(
                    segment_id=seg_id,
                    attempt=1,
                    texte="traduction",
                    context_hash="hash1",
                    idempotency_key=f"key-{i}",
                    model="m",
                    prompt_version="v1",
                    bible_version=1,
                    status="accepted",
                )
            )
        await session.commit()

        count = await mark_stale(db(), "w1", [1, 2])
        assert count == 2

    async with db() as session:
        from sqlalchemy import select

        rows = (await session.execute(select(Translation))).scalars().all()
        assert all(r.status == "stale" for r in rows)


async def test_invalidate_stale_empty_when_no_translations(db) -> None:
    """invalidate_stale retourne vide si aucune traduction."""
    await _setup(db)
    bible = _make_bible()
    index = AliasIndex([("林黛玉", "e1")])
    async with db() as session:
        stale = await invalidate_stale(session, "w1", bible, index, "model-x", "v1")
    assert stale == []
