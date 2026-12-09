"""Source usage examples of an entity (occurrences) - read-only (W3/W6).

The matching is that of invariant 3: Aho-Corasick on the entity's alias table,
never an approximate search or `segment_terms` (which only covers the already
translated windows). A sweep of the work's `segments.source_text` is prefiltered
by the entity's most frequent forms (SQL `contains`, bounded), then confirmed by
the automaton - the prefilter never decides on its own, it only avoids loading
the whole corpus.

**Alias dates**: when the found surface carries a `from_chapter`/`to_chapter`
range in the alias table, the range applies: an occurrence outside the range is
ignored. The canonical form without a dated alias line remains valid over the
whole work. This is the choice retained here: a missing example is preferred
over an example attributed to an entity before it bears that name in the narrative.

Bound: a single occurrence per segment (the first in the text), `total`
capped at `OCCURRENCE_TOTAL_CAP` (announced by `truncated`), lines read
capped at `OCCURRENCE_SCAN_CAP` (same signal), paginated results
(`limit`/`offset`) and capped per chapter (`per_chapter`). No write,
no excerpt log.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.context.alias_index import AliasIndex
from factory.db.orm import Chapter, Segment, Translation
from factory.db.persist import FINAL_STATUSES
from factory.models.bible import Bible

#: Number of forms retained for the SQL prefilter (the most frequent).
OCCURRENCE_SCAN_FORMS = 32

#: Cap of the announced `total`: the count stops at this bound and
#: `truncated` signals it (bounded endpoint, never an infinite full scan).
OCCURRENCE_TOTAL_CAP = 1000

#: Cap of prefiltered lines read: bounds the cost of a sweep where the
#: SQL prefilter matches widely but the automaton, the alias dates or
#: `per_chapter` reject. `truncated` signals the early stop.
OCCURRENCE_SCAN_CAP = 20000

#: Number of segments read per SQL batch (bounds the sweep memory).
_OCCURRENCE_BATCH = 200


@dataclass(frozen=True)
class Occurrence:
    """A source occurrence, anchored in its excerpt (read-only)."""

    segment_id: str
    chapter_index: int
    chapter_title: str | None
    segment_index: int
    form: str
    excerpt: str
    match_start: int
    match_end: int
    translation_text: str | None
    translation_status: str | None


@dataclass(frozen=True)
class OccurrencePage:
    """Occurrence page + bounds (`total`/`truncated`)."""

    entity_id: str
    canonical_form: str
    total: int
    truncated: bool
    limit: int
    offset: int
    items: list[Occurrence]


def _alias_forms(
    bible: Bible, entity_id: str, canonical_form: str
) -> tuple[list[str], dict[str, tuple[int | None, int | None]]]:
    """Bounded search forms (canonical included) and validity ranges.

    The alias lines are sorted by decreasing version: the most recent version of
    a surface fixes its range. The canonical form always remains in
    the prefilter, even if its frequency is low (it is the entity's anchor).
    """
    rows = sorted(
        (a for a in bible.aliases if a.entity_id == entity_id),
        key=lambda a: (a.alias_form, -a.version),
    )
    frequency: dict[str, int] = {}
    dates: dict[str, tuple[int | None, int | None]] = {}
    for row in rows:
        if row.alias_form in dates:
            continue
        dates[row.alias_form] = (row.from_chapter, row.to_chapter)
        frequency[row.alias_form] = max(frequency.get(row.alias_form, 0), row.frequency)

    ranked = sorted(frequency.items(), key=lambda item: (-item[1], item[0]))
    forms = [form for form, _ in ranked[:OCCURRENCE_SCAN_FORMS]]
    if canonical_form not in forms:
        forms = forms[: OCCURRENCE_SCAN_FORMS - 1] + [canonical_form]
    forms = list(dict.fromkeys(form for form in forms if form))
    return forms, dates


def _valid_at(
    dates: dict[str, tuple[int | None, int | None]], form: str, chapter: int
) -> bool:
    """Is the surface valid at the given chapter (alias range if dated)."""
    window = dates.get(form)
    if window is None:
        return True
    from_chapter, to_chapter = window
    return not (
        (from_chapter is not None and chapter < from_chapter)
        or (to_chapter is not None and chapter > to_chapter)
    )


def _centered_excerpt(
    text: str, start: int, end: int, max_chars: int
) -> tuple[str, int, int]:
    """Excerpt centered on the match, anchors relative to the excerpt.

    The excerpt always contains the whole form (`excerpt[match_start:match_end]
    == form`); if `max_chars` is shorter than the form, the excerpt is the form
    alone. The context budget is split on both sides of the match, then
    shifted at the edges to fill the window.
    """
    length = end - start
    target = max(max_chars, length)
    left = (target - length) // 2
    excerpt_start = max(0, start - left)
    excerpt_end = min(len(text), excerpt_start + target)
    excerpt_start = max(0, excerpt_end - target)
    excerpt = text[excerpt_start:excerpt_end]
    return excerpt, start - excerpt_start, end - excerpt_start


async def find_occurrences(
    session: AsyncSession,
    work_id: str,
    source_language: str,
    bible: Bible,
    entity_id: str,
    *,
    limit: int = 20,
    offset: int = 0,
    per_chapter: int = 3,
    max_chars: int = 240,
) -> OccurrencePage:
    """Source usage examples of an entity (read-only, bounded).

    See the module: bounded prefilter, Aho-Corasick confirmation, alias dates,
    one occurrence per segment, order `(chapter, segment, position)`.
    """
    entity = next((e for e in bible.entities if e.id == entity_id), None)
    if entity is None:
        return OccurrencePage(entity_id, "", 0, False, limit, offset, [])

    forms, dates = _alias_forms(bible, entity_id, entity.canonical_form)
    if not forms:
        return OccurrencePage(entity_id, entity.canonical_form, 0, False, limit, offset, [])

    index = AliasIndex(
        [(form, entity_id) for form in forms],
        source_language=source_language,
    )
    work_segments = (
        select(Segment.id)
        .join(Chapter, Segment.chapter_id == Chapter.id)
        .where(Chapter.work_id == work_id)
    )
    current_tr = (
        select(
            Translation.segment_id,
            Translation.texte,
            Translation.status,
            func.row_number()
            .over(
                partition_by=Translation.segment_id,
                order_by=(Translation.attempt.desc(), Translation.id.desc()),
            )
            .label("rn"),
        )
        .where(
            Translation.status.in_(FINAL_STATUSES),
            Translation.segment_id.in_(work_segments),
        )
        .subquery()
    )
    latest_tr = (
        select(
            current_tr.c.segment_id.label("tr_segment_id"),
            current_tr.c.texte.label("tr_texte"),
            current_tr.c.status.label("tr_status"),
        )
        .where(current_tr.c.rn == 1)
        .subquery()
    )
    criterion = or_(
        *(Segment.source_text.contains(form, autoescape=True) for form in forms)
    )
    base = (
        select(
            Segment.id.label("segment_id"),
            Segment.index.label("segment_index"),
            Segment.source_text.label("source_text"),
            Chapter.index.label("chapter_index"),
            Chapter.title.label("chapter_title"),
            latest_tr.c.tr_texte.label("tr_texte"),
            latest_tr.c.tr_status.label("tr_status"),
        )
        .select_from(Segment)
        .join(Chapter, Segment.chapter_id == Chapter.id)
        .outerjoin(latest_tr, latest_tr.c.tr_segment_id == Segment.id)
        .where(Chapter.work_id == work_id, criterion)
        .order_by(Chapter.index, Segment.index, Segment.id)
    )

    items: list[Occurrence] = []
    total = 0
    truncated = False
    per_chapter_counts: dict[int, int] = {}
    scanned = 0
    while True:
        # Hard bound: beyond the cap, a one-line probe distinguishes a
        # complete stop from an early stop (never read one more batch).
        if scanned >= OCCURRENCE_SCAN_CAP:
            more = (
                await session.execute(base.limit(1).offset(scanned))
            ).first()
            truncated = more is not None
            break
        batch = min(_OCCURRENCE_BATCH, OCCURRENCE_SCAN_CAP - scanned)
        rows = (await session.execute(base.limit(batch).offset(scanned))).all()
        if not rows:
            break
        scanned += len(rows)
        for row in rows:
            text = str(row.source_text)
            chapter_index = int(row.chapter_index)
            matches = sorted(
                (m for m in index.iter_matches(text) if m.entity_id == entity_id),
                key=lambda m: (m.start, m.end),
            )
            chosen = next(
                (
                    m
                    for m in matches
                    if _valid_at(dates, m.form, chapter_index)
                ),
                None,
            )
            if chosen is None:
                continue
            if per_chapter_counts.get(chapter_index, 0) >= per_chapter:
                continue
            per_chapter_counts[chapter_index] = per_chapter_counts.get(chapter_index, 0) + 1
            total += 1
            if total > OCCURRENCE_TOTAL_CAP:
                total = OCCURRENCE_TOTAL_CAP
                truncated = True
                break
            if total <= offset or len(items) >= limit:
                continue
            excerpt, match_start, match_end = _centered_excerpt(
                text, chosen.start, chosen.end, max_chars
            )
            items.append(
                Occurrence(
                    segment_id=str(row.segment_id),
                    chapter_index=chapter_index,
                    chapter_title=(
                        str(row.chapter_title) if row.chapter_title is not None else None
                    ),
                    segment_index=int(row.segment_index),
                    form=chosen.form,
                    excerpt=excerpt,
                    match_start=match_start,
                    match_end=match_end,
                    translation_text=(
                        row.tr_texte if row.tr_texte is not None else None
                    ),
                    translation_status=(
                        row.tr_status if row.tr_status is not None else None
                    ),
                )
            )
        if truncated or len(rows) < batch:
            break

    return OccurrencePage(
        entity_id=entity_id,
        canonical_form=entity.canonical_form,
        total=total,
        truncated=truncated,
        limit=limit,
        offset=offset,
        items=items,
    )
