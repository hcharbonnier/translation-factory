"""Continuité N-1 partagée par traduction et invalidation (A-1).

Le chapitre précédent est résolu par **ordre dans l'œuvre**, jamais par format
d'ID : œuvres partielles et identifiants non séquentiels suivent le même chemin.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import Chapter as ChapterRow
from factory.db.orm import Segment, Translation
from factory.models.bible import Bible
from factory.models.ir import Chapter, Work
from factory.models.ir import Segment as IrSegment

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
) -> list[tuple[str, str, bool]]:
    """Derniers segments du chapitre précédent `(id, texte, traduit)`.

    F-8 : le drapeau `traduit` distingue le verbatim d'une traduction réelle du
    repli sur la source (chapitre précédent non traduit — arcs parallèles) : le
    bloc de continuité étiquette « source non traduite » au lieu de faire
    passer une source pour une traduction.
    """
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
    result: list[tuple[str, str, bool]] = []
    for segment in reversed(segments):
        result.append((segment.id, *(await final_text(session, segment))))
    return result


async def final_text(session: AsyncSession, segment: Segment | IrSegment) -> tuple[str, bool]:
    """Texte final d'un segment `(texte, traduit)` ; repli sur la source.

    Le repli retourne `traduit=False` (jamais une source présentée comme une
    traduction — F-8, invariant 3).
    """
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
    if translation is not None:
        return translation.texte, True
    return segment.source_text, False


def latest_final_by_segment(rows: Iterable[Translation]) -> dict[str, Translation]:
    """Ligne finale **courante** par segment : `attempt` décroissant puis `id` décroissant.

    Règle de sélection unique partagée par la relecture, la re-traduction ciblée
    et l'invalidation (F-7) — jamais deux implémentations qui divergeraient sur
    la ligne « courante ».
    """
    best: dict[str, Translation] = {}
    for row in rows:
        current = best.get(row.segment_id)
        if current is None or (row.attempt, row.id) > (current.attempt, current.id):
            best[row.segment_id] = row
    return best


async def current_final_rows(
    session: AsyncSession, segments: Sequence[IrSegment | Segment]
) -> dict[str, Translation]:
    """Lignes finales **courantes** par segment (tentative la plus haute), en une requête.

    Les segments sans ligne finale sont absents du mapping.
    """
    segment_ids = [segment.id for segment in segments]
    if not segment_ids:
        return {}
    rows = (
        (
            await session.execute(
                select(Translation)
                .where(
                    Translation.segment_id.in_(segment_ids),
                    Translation.status.in_(FINAL_TRANSLATION_STATUSES),
                )
            )
        )
        .scalars()
        .all()
    )
    return latest_final_by_segment(rows)


def window_groups(
    segments: Sequence[IrSegment], current: Mapping[str, Translation]
) -> dict[str | None, list[IrSegment]]:
    """Fenêtres F-7 : segments groupés par `context_hash` de leur ligne finale courante.

    Une fenêtre de traduction réellement produite = les segments partageant le
    hash publié par leur ligne courante. Clé `None` : pas de provenance à
    rejouer (aucune ligne finale, ou hash vide — édition humaine sans tentative
    antérieure) ; politique par consommateur : neutre pour l'invalidation,
    chapitre entier pour la re-traduction ciblée.
    """
    groups: dict[str | None, list[IrSegment]] = {}
    for segment in sorted(segments, key=lambda item: item.index):
        row = current.get(segment.id)
        key = (row.context_hash or None) if row is not None else None
        groups.setdefault(key, []).append(segment)
    return groups


def window_form_candidates(
    chapter: Chapter, group_segments: Sequence[IrSegment]
) -> tuple[tuple[IrSegment, ...], ...]:
    """Formes de fenêtre d'un groupe (F-7) : le groupe lui-même, puis le chapitre entier.

    Le chapitre entier n'est candidat que s'il diffère du groupe (anciennes
    lignes d'un seul bloc, re-traductions ciblées). Partagé par la **production**
    (`_repair_window_context` : ordre de préférence) et le **replay**
    (`find_stale_chapters` : toute forme acceptée) — jamais de dérive entre ce
    qui est produit et ce qui est rejouable (invariant 6).
    """
    group = tuple(group_segments)
    whole = tuple(chapter.segments)
    return (group,) if group == whole else (group, whole)


async def window_tail(
    session: AsyncSession,
    work: Work,
    chapter: Chapter,
    first_segment_index: int,
    limit: int = 3,
) -> list[tuple[str, str, bool]]:
    """Continuité intra-chapitre d'une fenêtre (F-7) : les segments qui précèdent.

    Règle **uniforme** (traduction comme replay d'invalidation) : les `limit`
    derniers segments **avant** la fenêtre, dans l'ordre du chapitre, avec leur
    traduction finale `(id, texte, traduit)` (repli source signalé — F-8) — le
    chevauchement de continuité intra-chapitre. Fenêtre en tête de chapitre →
    la queue du chapitre précédent (`last_translated`) : le comportement
    historique est retrouvé à l'identique.
    """
    preceding = [
        segment
        for segment in sorted(chapter.segments, key=lambda item: item.index)
        if segment.index < first_segment_index
    ]
    if not preceding:
        return await last_translated(session, work, chapter.index, limit)
    tail = preceding[-limit:]
    return [(segment.id, *(await final_text(session, segment))) for segment in tail]
