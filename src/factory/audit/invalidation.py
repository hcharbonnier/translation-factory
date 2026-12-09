"""Invalidation by hash (M4, invariant 6).

On every bible change (new decision, new version), the dependent segments are
invalidated: recomputation of the `context_hash`, `stale` marking, prioritized
re-translation queue. Invalidation is deterministic and idempotent: the cascade
(chapter N -> N+1 via `last_translated`) is handled naturally because `stale`
translations are no longer considered final.

F-7: the check replays the **translation windows** as they arrived in the
database -- the `context_hash` groups (sub-windows, divisions, targeted
re-translations) -- rebuilding for each the same context as at production
(uniform continuity `window_tail`, difficulty of the whole chapter). A hash is
therefore reproducible from its content, whatever the partition; two window
forms are accepted: the segment group itself (F-7 windows) and the whole
chapter (old rows and targeted re-translations of `retranslate_segments`).
Segments without provenance (no final row, or empty hash) have nothing to
replay: they never invalidate the chapter.
"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from factory.context.alias_index import AliasIndex
from factory.context.assembler import (
    AssembledContext,
    Continuity,
    Window,
    arc_summary_for,
    assemble_context,
    effective_translator,
)
from factory.context.continuity import (
    current_final_rows,
    previous_summary,
    window_form_candidates,
    window_groups,
    window_tail,
)
from factory.db import persist
from factory.db.orm import Chapter as ChapterRow
from factory.db.orm import Segment, Translation
from factory.db.orm import Work as WorkRow
from factory.llm.roles import RoleConfig
from factory.models.bible import Bible
from factory.models.ir import Chapter, Work
from factory.models.ir import Segment as IrSegment

FINAL_STATUSES = ("accepted", "flagged")
LAST_LINES_LIMIT = 3
# Bounds the `IN` clauses of the non-batched invalidation (very large works).
STALE_CHAPTER_CHUNK = 500


async def rebuild_window_context(
    session: AsyncSession,
    work: Work,
    bible: Bible,
    alias_index: AliasIndex,
    chapter: Chapter,
    segments: Sequence[IrSegment],
    translator_cfg: RoleConfig,
    prompt_version: str,
    *,
    effort_window: Window | None = None,
    prev_summary: tuple[str | None, int | None, str | None] | None = None,
) -> tuple[AssembledContext, RoleConfig, str | None]:
    """Assemble the context of a translation window (F-7, exact replay).

    **Single implementation** of the assembly: production
    (`_build_window_context`) and the invalidation replay go through here -- any
    divergence would make the stored hashes irreproducible (invariant 6).
    Continuity by uniform rule (`window_tail`), difficulty of the whole chapter
    (C2.2: effective spec, escalated by `effective_translator` if the window is
    difficult -- otherwise hard chapters would appear stale permanently), arc
    and summaries up to date. `effort_window` carries the difficulty computation
    when it differs from the translated window; `prev_summary` precomputes the
    previous chapter summary (scoped to the chapter, replayed by each group of
    the same chapter). Returns `(context, effective spec, effort)`.
    """
    if not segments:
        raise ValueError("fenêtre vide : rien à rejouer")
    window = Window(work_id=work.id, chapter_index=chapter.index, segments=tuple(segments))
    arc = next(
        (a for a in work.arcs if a.chapter_start <= chapter.index <= a.chapter_end), None
    )
    # D-7: the previous arc seeds the arc by its end state (invariant 8) --
    # derived from the bible, never from the translations of the previous arc.
    prev_arc = None
    if arc is not None:
        prev_arc = max(
            (a for a in work.arcs if a.chapter_end < arc.chapter_start),
            key=lambda a: a.chapter_end,
            default=None,
        )
    arc_sum = arc_summary_for(bible, work.id, arc)
    if prev_summary is not None:
        prev_ref, prev_version, prev_text = prev_summary
    else:
        prev_ref, prev_version, prev_text = await previous_summary(
            session, bible, work, chapter.index
        )
    last_translated = await window_tail(
        session, work, chapter, segments[0].index, LAST_LINES_LIMIT
    )
    continuity = Continuity(
        prev_summary_ref=prev_ref,
        prev_summary_version=prev_version,
        prev_summary_text=prev_text,
        last_translated=tuple(last_translated),
    )
    if effort_window is None:
        effort_window = Window(
            work_id=work.id, chapter_index=chapter.index, segments=tuple(chapter.segments)
        )
    eff_cfg, effort = effective_translator(translator_cfg, effort_window, bible)
    context = assemble_context(
        window=window,
        bible=bible,
        alias_index=alias_index,
        arc=arc,
        arc_summary=arc_sum,
        continuity=continuity,
        translator_model=eff_cfg.spec,
        prompt_version=prompt_version,
        prev_arc=prev_arc,
        target_language=work.target_language,
        translation_policy=work.translation_policy,
    )
    return context, eff_cfg, effort


async def find_stale_chapters(
    session: AsyncSession,
    work_id: str,
    bible: Bible,
    alias_index: AliasIndex,
    translator_cfg: RoleConfig,
    prompt_version: str,
    *,
    chapter_indices: Sequence[int] | None = None,
) -> list[int]:
    """Return the chapter indices whose `context_hash` changed.

    `chapter_indices` restricts the check to a known scope (delta D-9: only the
    windows containing a new form can change) -- without it, all translated
    chapters are replayed.

    The queue of translated chapters is probed **before** any loading: without a
    final translation, nothing to compare, and the whole novel never pays the
    trip into memory (R7) -- only the recomputed chapters are loaded.
    """
    if chapter_indices is not None:
        scope = sorted({int(index) for index in chapter_indices})
        if not scope:
            return []
    else:
        scope = None
    query = (
        select(ChapterRow.index)
        .join(Segment, ChapterRow.id == Segment.chapter_id)
        .join(Translation, Segment.id == Translation.segment_id)
        .where(
            ChapterRow.work_id == work_id,
            Translation.status.in_(FINAL_STATUSES),
        )
        .group_by(ChapterRow.index)
        .order_by(ChapterRow.index)
    )
    if scope is not None:
        query = query.where(ChapterRow.index.in_(scope))
    rows = (await session.execute(query)).scalars().all()
    if not rows:
        return []

    work = await persist.load_work(session, work_id, chapter_indices=set(rows))
    if work is None:
        return []

    stale: list[int] = []
    for chapter_index in rows:
        chapter = next((c for c in work.chapters if c.index == chapter_index), None)
        if chapter is None:
            continue
        # Windows actually produced (F-7): the `context_hash` groups of the
        # **current** final rows (BF-11: a targeted re-translation may publish a
        # segment under a new hash while leaving its siblings under the old one
        # -- a single hash would hide obsolete segments). Each group is replayed
        # as a translation window: the chapter is up to date only if **each**
        # window reproduces its hash, from its own segments or from the whole
        # chapter (old rows of a single block, targeted re-translations of
        # `retranslate_segments`). The `None` group (without provenance: missing
        # final row or empty hash -- human edit without a prior attempt) has
        # nothing to replay: it never invalidates the chapter.
        current = await current_final_rows(session, chapter.segments)
        if not current:
            continue
        groups = window_groups(chapter.segments, current)
        # The previous chapter summary is scoped to the chapter: computed once,
        # replayed by each group.
        prev = await previous_summary(session, bible, work, chapter.index)
        fresh = True
        for context_hash, segments in groups.items():
            if context_hash is None:
                continue
            matched = False
            for window_segments in window_form_candidates(chapter, segments):
                context, _eff_cfg, _effort = await rebuild_window_context(
                    session,
                    work,
                    bible,
                    alias_index,
                    chapter,
                    window_segments,
                    translator_cfg,
                    prompt_version,
                    prev_summary=prev,
                )
                if context.context_hash == context_hash:
                    matched = True
                    break
            if not matched:
                fresh = False
                break
        if not fresh:
            stale.append(chapter_index)

    return stale


async def _mark_chapter_stale(session: AsyncSession, work_id: str, chapter_index: int) -> int:
    """Mark the final translations of a chapter as `stale` (without commit)."""
    chapter_id = f"{work_id}.c{chapter_index:04d}"
    target_segments = select(Segment.id).where(Segment.chapter_id == chapter_id)
    stale_ids = (
        (
            await session.execute(
                select(Translation.id).where(
                    Translation.status.in_(FINAL_STATUSES),
                    Translation.segment_id.in_(target_segments),
                )
            )
        )
        .scalars()
        .all()
    )
    n = len(stale_ids)
    if n:
        # UPDATE by subquery (no giant `IN` clause): the QA purge below already
        # bounds its variable batches.
        await session.execute(
            update(Translation)
            .where(
                Translation.status.in_(FINAL_STATUSES),
                Translation.segment_id.in_(target_segments),
            )
            .values(status="stale")
        )
        # A verdict never remains attached to an invalidated row: the text it
        # described is no longer current (single rule, finding w007).
        await persist.delete_qa_for_translations(session, stale_ids)
        # W6: the chapter counter reflects the re-translation queue.
        await session.execute(
            update(ChapterRow).where(ChapterRow.id == chapter_id).values(status="stale")
        )
    return int(n)


async def _mark_chapters_stale_chunk(
    session: AsyncSession, work_id: str, chapter_indices: list[int]
) -> int:
    """Mark a batch of chapters in one transaction (without commit).

    The batch is bounded by `STALE_CHAPTER_CHUNK` to avoid a giant `IN` clause
    (SQLite/PostgreSQL variable limit on very large works).
    """
    chapter_ids = [f"{work_id}.c{int(ci):04d}" for ci in chapter_indices]
    target_segments = select(Segment.id).where(Segment.chapter_id.in_(chapter_ids))
    stale_ids = (
        (
            await session.execute(
                select(Translation.id).where(
                    Translation.status.in_(FINAL_STATUSES),
                    Translation.segment_id.in_(target_segments),
                )
            )
        )
        .scalars()
        .all()
    )
    n = len(stale_ids)
    if n:
        # Chapters to mark: computed **before** the translation UPDATE
        # (afterwards, no row is final anymore).
        chapters_with_final = (
            (
                await session.execute(
                    select(Segment.chapter_id)
                    .join(Translation, Translation.segment_id == Segment.id)
                    .where(
                        Translation.status.in_(FINAL_STATUSES),
                        Segment.chapter_id.in_(chapter_ids),
                    )
                    .distinct()
                )
            )
            .scalars()
            .all()
        )
        await session.execute(
            update(Translation)
            .where(
                Translation.status.in_(FINAL_STATUSES),
                Translation.segment_id.in_(target_segments),
            )
            .values(status="stale")
        )
        # The verdicts of the invalidated rows no longer describe the current text.
        await persist.delete_qa_for_translations(session, stale_ids)
        # Only chapters that had final rows switch to `stale` (same semantics
        # as the historical loop, without false marking).
        await session.execute(
            update(ChapterRow)
            .where(ChapterRow.id.in_(chapters_with_final))
            .values(status="stale")
        )
    return int(n)


async def mark_stale(
    session: AsyncSession,
    work_id: str,
    chapter_indices: list[int],
    *,
    batch_commit: bool = True,
    lock_work: bool = False,
) -> int:
    """Mark the final translations of the chapters as `stale`.

    By default (`batch_commit=True`), each chapter is committed separately: the
    SQLite write lock is released between two chapters and a crash leaves a
    `stale` prefix (idempotent resume: rows already `stale` are no longer final
    and the others remain to be marked). Passing `batch_commit=False` makes a
    single atomic transaction with the caller (useful when bible writes must
    stay in the same transaction); the chapters are then processed in bounded
    batches to avoid a giant `IN` clause. `lock_work` re-acquires the `works`
    row lock at each batch to serialize writes with job creation.
    """
    if not chapter_indices:
        return 0
    indices = sorted({int(index) for index in chapter_indices})
    if batch_commit:
        count = 0
        for ci in indices:
            if lock_work:
                await session.execute(
                    update(WorkRow)
                    .where(WorkRow.id == work_id)
                    .values(job_lock_seq=WorkRow.job_lock_seq + 1)
                )
            count += await _mark_chapter_stale(session, work_id, ci)
            await session.commit()
        return count

    count = 0
    for start in range(0, len(indices), STALE_CHAPTER_CHUNK):
        count += await _mark_chapters_stale_chunk(
            session, work_id, indices[start : start + STALE_CHAPTER_CHUNK]
        )
    await session.flush()
    return count


async def mark_segments_stale(
    session: AsyncSession,
    work_id: str,
    chapter_index: int,
    segment_ids: Sequence[str],
) -> int:
    """**Targeted** invalidation of segments (G-1): only their final rows
    switch to `stale`, never the whole chapter.

    Used by the audit loop before the targeted re-translation: the other
    segments of the chapter keep their final row and their windows (`F-7`) --
    a chapter invalidation would drop all the windows of the chapter and
    re-translate much more than the observed discrepancies. The chapter switches
    to `stale` to reflect the queue; `sync_chapter_status` resets it after
    publication.

    The `qa_results` of the invalidated rows are deleted: a verdict must never
    remain attached to a `stale` translation (finding w002: 42 rows). The
    re-translation republishes a QA pair on the new final row; the other
    segments of the window resolve it by `context_hash`
    (`persist.qa_rows_for_translation`).
    """
    targets = sorted({str(segment_id) for segment_id in segment_ids})
    if not targets:
        return 0
    chapter_id = f"{work_id}.c{chapter_index:04d}"
    stale_ids = (
        (
            await session.execute(
                select(Translation.id).where(
                    Translation.status.in_(FINAL_STATUSES),
                    Translation.segment_id.in_(targets),
                )
            )
        )
        .scalars()
        .all()
    )
    count = len(stale_ids)
    if not count:
        return 0
    await session.execute(
        update(Translation)
        .where(Translation.id.in_(stale_ids))
        .values(status="stale")
    )
    # The verdict attached to a replaced row has no current text anymore:
    # deleting it avoids an orphan QA on a `stale` translation.
    await persist.delete_qa_for_translations(session, stale_ids)
    await session.execute(
        update(ChapterRow).where(ChapterRow.id == chapter_id).values(status="stale")
    )
    await session.flush()
    return count


async def invalidate_stale(
    session: AsyncSession,
    work_id: str,
    bible: Bible,
    alias_index: AliasIndex,
    translator_cfg: RoleConfig,
    prompt_version: str,
    *,
    chapter_indices: Sequence[int] | None = None,
    batch_commit: bool = False,
    lock_work: bool = False,
) -> list[int]:
    """Find and mark stale chapters. Return the prioritized re-translation queue.

    `batch_commit` / `lock_work` are passed to `mark_stale` (see its
    docstring); by default the marking remains atomic with the caller.
    """
    stale = await find_stale_chapters(
        session,
        work_id,
        bible,
        alias_index,
        translator_cfg,
        prompt_version,
        chapter_indices=chapter_indices,
    )
    if stale:
        await mark_stale(
            session,
            work_id,
            stale,
            batch_commit=batch_commit,
            lock_work=lock_work,
        )
    return stale
