"""Continuité N-1 par ordre de chapitre, indépendante du format des IDs (A-1)."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from factory.context.continuity import last_translated, previous_summary
from factory.db.orm import Chapter as ChapterRow
from factory.db.orm import Segment as SegmentRow
from factory.db.orm import Translation as TranslationRow
from factory.db.orm import Work as WorkRow
from factory.models.bible import Bible, Summary
from factory.models.ir import Chapter, Work


def _work() -> Work:
    return Work(
        id="w1",
        title="T",
        chapters=[
            Chapter(index=10, title="A"),
            Chapter(index=20, title="B"),
            Chapter(index=30, title="C"),
        ],
    )


async def test_previous_summary_uses_chapter_order_and_latest_version(
    session: AsyncSession,
) -> None:
    bible = Bible(
        work_id="w1",
        version=1,
        summaries=[
            Summary(work_id="w1", scope="chapter", ref_id="chap-b", text="ancien", version=1),
            Summary(work_id="w1", scope="chapter", ref_id="chap-b", text="courant", version=2),
        ],
    )

    session.add(WorkRow(id="w1", title="T", source_language="en", target_language="fr"))
    await session.flush()
    session.add(ChapterRow(id="chap-b", work_id="w1", index=20, title="B", segment_count=0))
    await session.flush()

    assert await previous_summary(session, bible, _work(), 30) == ("chap-b", 2, "courant")
    assert await previous_summary(session, bible, _work(), 10) == (None, None, None)


async def test_last_translated_uses_previous_chapter_id_not_an_id_pattern(
    session: AsyncSession,
) -> None:
    session.add(WorkRow(id="w1", title="T", source_language="en", target_language="fr"))
    await session.flush()
    session.add(ChapterRow(id="chap-a", work_id="w1", index=10, title="A", segment_count=1))
    await session.flush()
    session.add(
        SegmentRow(
            id="segment-a",
            chapter_id="chap-a",
            index=1,
            source_text="source",
            source_hash="h" * 64,
            char_count=6,
            type="narration",
        )
    )
    await session.flush()
    session.add(
        TranslationRow(
            segment_id="segment-a",
            attempt=1,
            model="m",
            texte="traduit",
            context_hash="ctx",
            status="accepted",
            idempotency_key="line-a",
        )
    )
    await session.flush()

    assert await last_translated(session, _work(), 20, 3) == [("segment-a", "traduit", True)]
