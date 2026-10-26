"""Invalidation par hash (M4, invariant 6).

À chaque changement de bible (nouvelle décision, nouvelle version), les segments
dépendants sont invalidés : recalcul du `context_hash`, marquage `stale`, file de
re-traduction priorisée. L'invalidation est déterministe et idempotente : la
cascade (chapitre N → N+1 via `last_translated`) est gérée naturellement car les
traductions `stale` ne sont plus considérées comme finales.
"""

from __future__ import annotations

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from factory.context.alias_index import AliasIndex
from factory.context.assembler import (
    Continuity,
    Window,
    arc_summary_for,
    assemble_context,
    effective_translator,
)
from factory.db import persist
from factory.db.orm import Chapter, Segment, Translation
from factory.llm.roles import RoleConfig
from factory.models.bible import Bible
from factory.models.ir import Work

FINAL_STATUSES = ("accepted", "flagged")
LAST_LINES_LIMIT = 3


async def _prev_summary(
    bible: Bible, work_id: str, chapter_index: int
) -> tuple[str | None, int | None, str | None]:
    if chapter_index <= 1:
        return None, None, None
    prev_id = f"{work_id}.c{chapter_index - 1:04d}"
    for s in bible.summaries:
        if s.scope == "chapter" and s.ref_id == prev_id:
            return s.ref_id, s.version, s.text
    return None, None, None


async def _last_translated(
    session: AsyncSession, work_id: str, chapter_index: int, limit: int
) -> list[tuple[str, str]]:
    if chapter_index <= 1:
        return []
    chapter_id = f"{work_id}.c{chapter_index - 1:04d}"
    segments = (
        (
            await session.execute(
                select(Segment)
                .where(Segment.chapter_id == chapter_id)
                .order_by(Segment.index.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    result: list[tuple[str, str]] = []
    for seg in reversed(segments):
        trans = (
            (
                await session.execute(
                    select(Translation)
                    .where(
                        Translation.segment_id == seg.id,
                        Translation.status.in_(FINAL_STATUSES),
                    )
                    .order_by(Translation.attempt.desc())
                )
            )
            .scalars()
            .first()
        )
        if trans is not None:
            result.append((seg.id, trans.texte))
        else:
            result.append((seg.id, seg.source_text))
    return result


async def _recompute_hash(
    session: AsyncSession,
    work: Work,
    bible: Bible,
    alias_index: AliasIndex,
    chapter_index: int,
    translator_cfg: RoleConfig,
    prompt_version: str,
) -> str | None:
    """Recalcule le `context_hash` d'un chapitre (None si chapitre absent).

    Mêmes entrées qu'à la traduction (C2.2 : spec effectif du traducteur,
    escaladé par `effective_translator` si la fenêtre est difficile) — sinon les
    chapitres durs paraîtraient stale en permanence (invalidation de masse).
    """
    chapter = next((c for c in work.chapters if c.index == chapter_index), None)
    if chapter is None:
        return None
    window = Window(work_id=work.id, chapter_index=chapter_index, segments=tuple(chapter.segments))
    arc = next((a for a in work.arcs if a.chapter_start <= chapter_index <= a.chapter_end), None)
    arc_sum = arc_summary_for(bible, work.id, arc)
    prev_ref, prev_version, prev_text = await _prev_summary(bible, work.id, chapter_index)
    last_translated = await _last_translated(session, work.id, chapter_index, LAST_LINES_LIMIT)
    continuity = Continuity(
        prev_summary_ref=prev_ref,
        prev_summary_version=prev_version,
        prev_summary_text=prev_text,
        last_translated=tuple(last_translated),
    )
    eff_cfg, _effort = effective_translator(translator_cfg, window, bible)
    context = assemble_context(
        window=window,
        bible=bible,
        alias_index=alias_index,
        arc=arc,
        arc_summary=arc_sum,
        continuity=continuity,
        translator_model=eff_cfg.spec,
        prompt_version=prompt_version,
    )
    return context.context_hash


async def find_stale_chapters(
    session: AsyncSession,
    work_id: str,
    bible: Bible,
    alias_index: AliasIndex,
    translator_cfg: RoleConfig,
    prompt_version: str,
) -> list[int]:
    """Retourne les indices de chapitres dont le `context_hash` a changé.

    La file des chapitres traduits est sondée **avant** tout chargement : sans
    traduction finale, rien à comparer, et le roman entier ne paie jamais le
    voyage en mémoire (R7) — seuls les chapitres recomputés sont chargés.
    """
    rows = (
        (
            await session.execute(
                select(Chapter.index)
                .join(Segment, Chapter.id == Segment.chapter_id)
                .join(Translation, Segment.id == Translation.segment_id)
                .where(
                    Chapter.work_id == work_id,
                    Translation.status.in_(FINAL_STATUSES),
                )
                .group_by(Chapter.index)
                .order_by(Chapter.index)
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        return []

    work = await persist.load_work(session, work_id, chapter_indices=set(rows))
    if work is None:
        return []

    stale: list[int] = []
    for chapter_index in rows:
        # Tous les hash **courants** du chapitre (BF-11) : une re-traduction
        # ciblée peut publier un segment sous un hash nouveau tout en laissant
        # ses frères à l'ancien — un seul hash (celui de la ligne la plus récente)
        # masquerait les segments obsolètes. Le chapitre n'est à jour que si
        # **chaque** ligne finale porte le hash recomputé.
        stored_hashes = {
            str(h)
            for h in (
                await session.execute(
                    select(Translation.context_hash)
                    .join(Segment, Translation.segment_id == Segment.id)
                    .join(Chapter, Segment.chapter_id == Chapter.id)
                    .where(
                        Chapter.work_id == work_id,
                        Chapter.index == chapter_index,
                        Translation.status.in_(FINAL_STATUSES),
                    )
                )
            ).scalars()
            if h
        }
        if not stored_hashes:
            continue
        new_hash = await _recompute_hash(
            session, work, bible, alias_index, chapter_index, translator_cfg, prompt_version
        )
        if new_hash is not None and any(h != new_hash for h in stored_hashes):
            stale.append(chapter_index)

    return stale


async def mark_stale(
    session: AsyncSession,
    work_id: str,
    chapter_indices: list[int],
) -> int:
    """Marque les traductions finales des chapitres comme `stale`."""
    if not chapter_indices:
        return 0
    count = 0
    for ci in chapter_indices:
        chapter_id = f"{work_id}.c{ci:04d}"
        n = (
            (
                await session.execute(
                    select(func.count(Translation.id)).where(
                        Translation.status.in_(FINAL_STATUSES),
                        Translation.segment_id.in_(
                            select(Segment.id).where(Segment.chapter_id == chapter_id)
                        ),
                    )
                )
            )
            .scalar_one()
        )
        if n:
            await session.execute(
                update(Translation)
                .where(
                    Translation.status.in_(FINAL_STATUSES),
                    Translation.segment_id.in_(
                        select(Segment.id).where(Segment.chapter_id == chapter_id)
                    ),
                )
                .values(status="stale")
            )
            # W6 : le compteur de chapitres reflète la file de re-traduction.
            await session.execute(
                update(Chapter).where(Chapter.id == chapter_id).values(status="stale")
            )
            count += n
    await session.flush()
    return count


async def invalidate_stale(
    session: AsyncSession,
    work_id: str,
    bible: Bible,
    alias_index: AliasIndex,
    translator_cfg: RoleConfig,
    prompt_version: str,
) -> list[int]:
    """Trouve et marque les chapitres stale. Retourne la file priorisée de re-traduction."""
    stale = await find_stale_chapters(
        session, work_id, bible, alias_index, translator_cfg, prompt_version
    )
    if stale:
        await mark_stale(session, work_id, stale)
    return stale
