"""Continuité N-1 partagée par traduction et invalidation (A-1).

Le chapitre précédent est résolu par **ordre dans l'œuvre**, jamais par format
d'ID : œuvres partielles et identifiants non séquentiels suivent le même chemin.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import Chapter as ChapterRow
from factory.db.orm import Segment, Translation
from factory.models.bible import Bible
from factory.models.ir import Chapter, Work

FINAL_TRANSLATION_STATUSES = ("accepted", "flagged")


def previous_chapter(work: Work, chapter_index: int) -> Chapter | None:
    ordered = sorted(work.chapters, key=lambda chapter: chapter.index)
    for position, chapter in enumerate(ordered):
        if chapter.index == chapter_index:
            return ordered[position - 1] if position > 0 else None
    return None


async def _previous_chapter_row(
    session: AsyncSession, work: Work, chapter_index: int
) -> ChapterRow | None:
    previous = previous_chapter(work, chapter_index)
    if previous is None:
        return None
    return (
        await session.execute(
            select(ChapterRow).where(
                ChapterRow.work_id == work.id,
                ChapterRow.index == previous.index,
            )
        )
    ).scalar_one_or_none()


async def previous_summary(
    session: AsyncSession, bible: Bible, work: Work, chapter_index: int
) -> tuple[str | None, int | None, str | None]:
    """Dernier résumé du chapitre précédent : ``(ref, version, texte)``."""
    previous = await _previous_chapter_row(session, work, chapter_index)
    if previous is None:
        return None, None, None
    candidates = [
        summary
        for summary in bible.summaries
        if summary.scope == "chapter" and summary.ref_id == previous.id
    ]
    if not candidates:
        return None, None, None
    summary = max(candidates, key=lambda item: item.version)
    return summary.ref_id, summary.version, summary.text


async def last_translated(
    session: AsyncSession, work: Work, chapter_index: int, limit: int
) -> list[tuple[str, str]]:
    """Derniers segments du chapitre précédent, traduits si disponibles."""
    previous = await _previous_chapter_row(session, work, chapter_index)
    if previous is None:
        return []
    segments = (
        (
            await session.execute(
                select(Segment)
                .where(Segment.chapter_id == previous.id)
                .order_by(Segment.index.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    result: list[tuple[str, str]] = []
    for segment in reversed(segments):
        translation = (
            (
                await session.execute(
                    select(Translation)
                    .where(
                        Translation.segment_id == segment.id,
                        Translation.status.in_(FINAL_TRANSLATION_STATUSES),
                    )
                    .order_by(Translation.attempt.desc(), Translation.id.desc())
                )
            )
            .scalars()
            .first()
        )
        result.append(
            (segment.id, translation.texte if translation is not None else segment.source_text)
        )
    return result
