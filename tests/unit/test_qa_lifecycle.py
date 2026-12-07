"""Cycle de vie des `qa_results` : un verdict ne survit pas à sa traduction.

Constat w007 : des QA d'anciennes tentatives (`stale` / `superseded`)
remontaient dans les lectures et les agrégats, produisant des warnings `names`
sur des segments dont le texte final était correct. Règle unique vérifiée ici :
la suppression accompagne toute supersession, et la QA d'une ligne finale
courante n'est jamais supprimée par erreur.
"""

from __future__ import annotations

import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from factory.db import persist
from factory.db.orm import (
    Base,
    Chapter,
    QaResult,
    Segment,
    Translation,
    Work,
)


@pytest_asyncio.fixture
async def db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


async def _seed_segments(session: AsyncSession) -> None:
    session.add(Work(id="w1", title="Test", source_language="zh-s", target_language="fr"))
    session.add(Chapter(id="w1.c0001", work_id="w1", index=1, status="translated"))
    session.add_all(
        [
            Segment(
                id=f"w1.c0001.p0000{i}",
                chapter_id="w1.c0001",
                index=i,
                source_text="source",
                source_hash=f"h{i}",
                char_count=6,
            )
            for i in range(2)
        ]
    )
    await session.flush()


def _translation(segment_id: str, *, attempt: int = 1, status: str = "accepted") -> Translation:
    return Translation(
        segment_id=segment_id,
        attempt=attempt,
        texte="traduction",
        context_hash="ctx",
        idempotency_key=f"{segment_id}:{attempt}",
        model="translator",
        prompt_version="v1",
        bible_version=1,
        status=status,
    )


def _qa(translation_id: int, *, kind: str = "deterministic") -> QaResult:
    return QaResult(
        translation_id=translation_id,
        kind=kind,
        checks=[] if kind == "deterministic" else {},
        verdict="accepted",
    )


async def test_supersede_open_translations_deletes_qa_of_replaced_row(db) -> None:
    async with db() as session:
        await _seed_segments(session)
        replaced = _translation("w1.c0001.p00000")
        kept = _translation("w1.c0001.p00001")
        session.add_all([replaced, kept])
        await session.flush()
        session.add_all(
            [
                _qa(replaced.id),
                _qa(replaced.id, kind="judge"),
                _qa(kept.id),
                _qa(kept.id, kind="judge"),
            ]
        )
        await session.commit()

        count = await persist.supersede_open_translations(session, "w1.c0001.p00000")
        await session.commit()

        assert count == 1
        replaced_row = await session.get(Translation, replaced.id)
        kept_row = await session.get(Translation, kept.id)
        assert replaced_row is not None and replaced_row.status == "superseded"
        assert kept_row is not None and kept_row.status == "accepted"
        replaced_qa = (
            await session.execute(
                select(QaResult).where(QaResult.translation_id == replaced.id)
            )
        ).scalars().all()
        kept_qa = (
            await session.execute(select(QaResult).where(QaResult.translation_id == kept.id))
        ).scalars().all()
        assert replaced_qa == []
        assert {q.kind for q in kept_qa} == {"deterministic", "judge"}


async def test_supersede_is_idempotent_and_never_touches_final_qa(db) -> None:
    async with db() as session:
        await _seed_segments(session)
        replaced = _translation("w1.c0001.p00000")
        kept = _translation("w1.c0001.p00001")
        session.add_all([replaced, kept])
        await session.flush()
        session.add_all([_qa(replaced.id), _qa(kept.id)])
        await session.commit()

        assert await persist.supersede_open_translations(session, "w1.c0001.p00000") == 1
        assert await persist.supersede_open_translations(session, "w1.c0001.p00000") == 0
        await session.commit()

        kept_qa = (
            await session.execute(select(QaResult).where(QaResult.translation_id == kept.id))
        ).scalars().all()
        assert len(kept_qa) == 1, "la ligne finale conservée garde sa QA"


async def test_qa_rows_for_translation_excludes_stale_and_superseded(db) -> None:
    async with db() as session:
        await _seed_segments(session)
        final = _translation("w1.c0001.p00000", attempt=2, status="flagged")
        stale = _translation("w1.c0001.p00000", attempt=1, status="stale")
        superseded = _translation("w1.c0001.p00001", attempt=1, status="superseded")
        session.add_all([final, stale, superseded])
        await session.flush()
        session.add_all(
            [
                _qa(final.id),
                _qa(stale.id),
                _qa(superseded.id),
            ]
        )
        await session.commit()

        assert await persist.qa_rows_for_translation(session, stale) == []
        assert await persist.qa_rows_for_translation(session, superseded) == []
        final_qa = await persist.qa_rows_for_translation(session, final)
        assert [q.translation_id for q in final_qa] == [final.id]


async def test_qa_rows_for_translation_never_mixes_contexts(db) -> None:
    """Une fenetre rejouee sous un nouveau contexte ne remonte pas l'ancienne QA."""
    async with db() as session:
        await _seed_segments(session)
        old = _translation("w1.c0001.p00000", attempt=1, status="flagged")
        old.context_hash = "ctx-old"
        new = _translation("w1.c0001.p00000", attempt=2, status="flagged")
        new.context_hash = "ctx-new"
        session.add_all([old, new])
        await session.flush()
        session.add(_qa(old.id))
        await session.commit()

        assert await persist.qa_rows_for_translation(session, new) == []
        old_qa = await persist.qa_rows_for_translation(session, old)
        assert [q.translation_id for q in old_qa] == [old.id]
