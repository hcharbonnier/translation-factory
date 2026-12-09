"""Unit tests: invalidation by hash (M4, invariant 6)."""

from __future__ import annotations

import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from factory.audit.invalidation import find_stale_chapters, invalidate_stale, mark_stale
from factory.context.alias_index import AliasIndex
from factory.db import persist
from factory.db.orm import Base, Translation
from factory.llm.roles import RoleConfig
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
    """No stale chapter if the bible has not changed."""
    await _setup(db)
    bible = _make_bible()
    index = AliasIndex([("林黛玉", "e1")])
    async with db() as session:
        stale = await find_stale_chapters(
            session, "w1", bible, index, RoleConfig(model="model-x"), "v1"
        )
    assert stale == []


async def test_mark_stale_marks_translations(db) -> None:
    """mark_stale marks the final translations as stale and purges their QA."""
    await _setup(db)
    from factory.db.orm import QaResult, Translation

    translation_ids: list[int] = []
    async with db() as session:
        for i, (seg_id, _ch) in enumerate([("w1.c0001.p00001", 1), ("w1.c0002.p00001", 2)]):
            translation = Translation(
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
            session.add(translation)
            await session.flush()
            translation_ids.append(translation.id)
            session.add(
                QaResult(
                    translation_id=translation.id,
                    kind="deterministic",
                    checks=[],
                    verdict="accepted",
                )
            )
        await session.commit()

        count = await mark_stale(db(), "w1", [1, 2])
        assert count == 2

    async with db() as session:
        from sqlalchemy import func, select

        rows = (await session.execute(select(Translation))).scalars().all()
        assert all(r.status == "stale" for r in rows)
        qa_on_stale = (
            await session.execute(
                select(func.count(QaResult.id)).where(
                    QaResult.translation_id.in_(translation_ids)
                )
            )
        ).scalar_one()
        assert qa_on_stale == 0, "un verdict ne reste jamais rattaché à une ligne stale"
        # W6: the chapters switch to `stale` (visible re-translation queue).
        from factory.db.orm import Chapter

        statuses = dict((await session.execute(select(Chapter.index, Chapter.status))).all())
        assert statuses == {1: "stale", 2: "stale"}


async def test_invalidate_stale_empty_when_no_translations(db) -> None:
    """invalidate_stale returns empty if there is no translation."""
    await _setup(db)
    bible = _make_bible()
    index = AliasIndex([("林黛玉", "e1")])
    async with db() as session:
        stale = await invalidate_stale(session, "w1", bible, index, RoleConfig(model="model-x"), "v1")
    assert stale == []


async def test_no_false_stale_for_hard_window(db) -> None:
    """C2.2: hard window -> same entries on both sides, no phantom stale.

    Trap: if `_recompute_hash` recomputed with the base spec while the
    translation used the escalated spec, everything would appear stale
    permanently (mass invalidation).
    """
    from factory.context.assembler import Continuity, Window, assemble_context, effective_translator
    from factory.db.orm import Translation
    from factory.models.bible import SegmentRisk

    await _setup(db)
    work = _make_work()
    bible = _make_bible()
    bible.risks = [
        SegmentRisk(segment_id="w1.c0001.p00001", note="jeu de mots", chapter_index=1)
    ]
    index = AliasIndex([("林黛玉", "e1")])
    cfg = RoleConfig(model="model-x")

    window = Window(work_id="w1", chapter_index=1, segments=tuple(work.chapters[0].segments))
    eff_cfg, effort = effective_translator(cfg, window, bible)
    assert effort == "high", "note de risque persistée → fenêtre dure"
    context = assemble_context(
        window=window,
        bible=bible,
        alias_index=index,
        arc=work.arcs[0],
        arc_summary=None,
        continuity=Continuity(),
        translator_model=eff_cfg.spec,
        prompt_version="v1",
    )
    async with db() as session:
        session.add(
            Translation(
                segment_id="w1.c0001.p00001",
                attempt=1,
                texte="Lin Daiyu se réveilla.",
                context_hash=context.context_hash,
                idempotency_key="k-hard",
                model=eff_cfg.spec,
                prompt_version="v1",
                bible_version=bible.version,
                status="accepted",
            )
        )
        await session.commit()

    async with db() as session:
        stale = await find_stale_chapters(session, "w1", bible, index, cfg, "v1")
    assert stale == [], "mêmes entrées → le chapitre dur n'est pas stale"


async def test_no_false_stale_with_work_summary(db) -> None:
    """Translation/invalidation parity: the work summary enters both
    fingerprints - no phantom stale when its version does not change."""
    from factory.context.assembler import Continuity, Window, assemble_context
    from factory.db.orm import Translation
    from factory.models.bible import Summary

    await _setup(db)
    work = _make_work()
    bible = _make_bible()
    bible.summaries.append(
        Summary(work_id="w1", scope="work", ref_id="w1", text="résumé global", version=1)
    )
    index = AliasIndex([("林黛玉", "e1")])
    cfg = RoleConfig(model="model-x")

    window = Window(work_id="w1", chapter_index=1, segments=tuple(work.chapters[0].segments))
    context = assemble_context(
        window=window,
        bible=bible,
        alias_index=index,
        arc=work.arcs[0],
        arc_summary=None,
        continuity=Continuity(),
        translator_model=cfg.spec,
        prompt_version="v1",
    )
    assert "WORK SUMMARY" in context.blocks[0]
    async with db() as session:
        session.add(
            Translation(
                segment_id="w1.c0001.p00001",
                attempt=1,
                texte="Lin Daiyu se réveilla.",
                context_hash=context.context_hash,
                idempotency_key="k-work-summary",
                model=cfg.spec,
                prompt_version="v1",
                bible_version=bible.version,
                status="accepted",
            )
        )
        await session.commit()

    async with db() as session:
        stale = await find_stale_chapters(session, "w1", bible, index, cfg, "v1")
    assert stale == [], "mêmes refs/versions → pas de stale fantôme"


async def test_work_summary_version_bump_marks_chapters_stale(db) -> None:
    """Invariant 6: a new version of the work summary re-invalidates the chapter."""
    from factory.context.assembler import Continuity, Window, assemble_context
    from factory.db.orm import Translation
    from factory.models.bible import Summary

    await _setup(db)
    work = _make_work()
    bible = _make_bible()
    bible.summaries.append(
        Summary(work_id="w1", scope="work", ref_id="w1", text="résumé global", version=1)
    )
    index = AliasIndex([("林黛玉", "e1")])
    cfg = RoleConfig(model="model-x")

    window = Window(work_id="w1", chapter_index=1, segments=tuple(work.chapters[0].segments))
    context = assemble_context(
        window=window,
        bible=bible,
        alias_index=index,
        arc=work.arcs[0],
        arc_summary=None,
        continuity=Continuity(),
        translator_model=cfg.spec,
        prompt_version="v1",
    )
    async with db() as session:
        session.add(
            Translation(
                segment_id="w1.c0001.p00001",
                attempt=1,
                texte="Lin Daiyu se réveilla.",
                context_hash=context.context_hash,
                idempotency_key="k-work-summary-v1",
                model=cfg.spec,
                prompt_version="v1",
                bible_version=bible.version,
                status="accepted",
            )
        )
        await session.commit()

    bible.summaries.append(
        Summary(work_id="w1", scope="work", ref_id="w1", text="résumé global corrigé", version=2)
    )
    async with db() as session:
        stale = await find_stale_chapters(session, "w1", bible, index, cfg, "v1")
    assert stale == [1], "résumé d'œuvre v1→v2 → chapitre périmé"


async def test_hard_window_stale_when_stored_with_base_spec(db) -> None:
    """C2.2: the hard key differs from the low pass - stored in the DB, it must
    be invalidated (the escalated spec enters the `context_hash`, invariant 6)."""
    from factory.context.assembler import Continuity, Window, assemble_context
    from factory.db.orm import Translation
    from factory.models.bible import SegmentRisk

    await _setup(db)
    work = _make_work()
    bible = _make_bible()
    bible.risks = [
        SegmentRisk(segment_id="w1.c0001.p00001", note="jeu de mots", chapter_index=1)
    ]
    index = AliasIndex([("林黛玉", "e1")])
    cfg = RoleConfig(model="model-x")

    window = Window(work_id="w1", chapter_index=1, segments=tuple(work.chapters[0].segments))
    context = assemble_context(
        window=window,
        bible=bible,
        alias_index=index,
        arc=work.arcs[0],
        arc_summary=None,
        continuity=Continuity(),
        translator_model=cfg.spec,
        prompt_version="v1",
    )
    async with db() as session:
        session.add(
            Translation(
                segment_id="w1.c0001.p00001",
                attempt=1,
                texte="Lin Daiyu se réveilla.",
                context_hash=context.context_hash,
                idempotency_key="k-base",
                model=cfg.spec,
                prompt_version="v1",
                bible_version=bible.version,
                status="accepted",
            )
        )
        await session.commit()

    async with db() as session:
        stale = await find_stale_chapters(session, "w1", bible, index, cfg, "v1")
    assert stale == [1], "passe basse stockée sur fenêtre dure → stale"


async def test_stale_detects_mixed_hashes_in_chapter(db) -> None:
    """BF-11: mixed hashes in a chapter are detected.

    Scenario: targeted re-translation of a single segment under a new hash
    (with a higher `attempt`) leaves its sibling at the old hash - the
    invalidation compares **all** current hashes of the chapter, not only the
    most recent one (which masked the obsolete segments).
    """
    from factory.context.assembler import Continuity, Window, assemble_context
    from factory.db.orm import Translation

    work = Work(
        id="w1",
        title="Test",
        chapters=[
            Chapter(
                index=1,
                segments=[
                    Segment(
                        id="w1.c0001.p00001", chapter_index=1, index=0,
                        source_text="林黛玉醒来。",
                        source_hash=source_hash("林黛玉醒来。"),
                        char_count=6, type=SegmentType.NARRATION,
                    ),
                    Segment(
                        id="w1.c0001.p00002", chapter_index=1, index=1,
                        source_text="他睁开眼睛。",
                        source_hash=source_hash("他睁开眼睛。"),
                        char_count=6, type=SegmentType.NARRATION,
                    ),
                ],
            ),
        ],
        arcs=[Arc(index=0, chapter_start=1, chapter_end=1)],
    )
    async with db() as session:
        await persist.save_work(session, work)

    bible = _make_bible()
    index = AliasIndex([("林黛玉", "e1")])
    cfg = RoleConfig(model="model-x")
    window = Window(work_id="w1", chapter_index=1, segments=tuple(work.chapters[0].segments))
    context = assemble_context(
        window=window,
        bible=bible,
        alias_index=index,
        arc=work.arcs[0],
        arc_summary=None,
        continuity=Continuity(),
        translator_model=cfg.spec,
        prompt_version="v1",
    )
    async with db() as session:
        # The older sibling keeps the old hash (not re-translated).
        session.add(
            Translation(
                segment_id="w1.c0001.p00001",
                attempt=1,
                texte="ancienne",
                context_hash="hash-perime",
                idempotency_key="k-old",
                model="model-x",
                prompt_version="v1",
                bible_version=1,
                status="accepted",
            )
        )
        # Targeted re-translation: recomputed hash, higher `attempt`.
        session.add(
            Translation(
                segment_id="w1.c0001.p00002",
                attempt=2,
                texte="nouvelle",
                context_hash=context.context_hash,
                idempotency_key="k-new",
                model="model-x",
                prompt_version="v1",
                bible_version=1,
                status="accepted",
            )
        )
        await session.commit()

    async with db() as session:
        stale = await find_stale_chapters(session, "w1", bible, index, cfg, "v1")
    assert stale == [1], "un segment frère à l'ancien hash rend le chapitre périmé"


# --- F-7: replay of translation windows (`context_hash` groups) -------


def _three_segment_work() -> Work:
    return Work(
        id="w1",
        title="Test",
        chapters=[
            Chapter(
                index=1,
                segments=[
                    Segment(
                        id=f"w1.c0001.p{i:05d}", chapter_index=1, index=i,
                        source_text=f"林黛玉{i}。",
                        source_hash=source_hash(f"林黛玉{i}。"),
                        char_count=5, type=SegmentType.NARRATION,
                    )
                    for i in range(3)
                ],
            ),
        ],
        arcs=[Arc(index=0, chapter_start=1, chapter_end=1)],
    )


async def test_fresh_with_subwindow_hashes(db) -> None:
    """F-7: rows carrying their sub-window hashes are not stale.

    Each `context_hash` group is replayed as a translation window: the
    intra-chapter continuity (F-7) is reproducible from the sibling rows.
    """
    from factory.audit.invalidation import rebuild_window_context

    work = _three_segment_work()
    async with db() as session:
        await persist.save_work(session, work)
    bible = _make_bible()
    index = AliasIndex([("林黛玉", "e1")])
    cfg = RoleConfig(model="model-x")

    async with db() as session:
        loaded = await persist.load_work(session, "w1")
        assert loaded is not None
        chapter = loaded.chapters[0]
        # Two sub-windows: [p0, p1] then [p2] (with the continuity of p0-p1).
        units = ([chapter.segments[0], chapter.segments[1]], [chapter.segments[2]])
        for unit in units:
            context, _eff_cfg, _effort = await rebuild_window_context(
                session, loaded, bible, index, chapter, unit, cfg, "v1"
            )
            for seg in unit:
                session.add(
                    Translation(
                        segment_id=seg.id,
                        attempt=1,
                        texte=f"T({seg.id})",
                        context_hash=context.context_hash,
                        idempotency_key=f"k-{seg.id}",
                        model=cfg.spec,
                        prompt_version="v1",
                        bible_version=1,
                        status="accepted",
                    )
                )
            await session.commit()
        stale = await find_stale_chapters(session, "w1", bible, index, cfg, "v1")
    assert stale == [], "sous-fenêtres reproductibles → pas de stale fantôme"


async def test_stale_when_subwindow_hash_wrong(db) -> None:
    """F-7: a sub-window whose hash does not replay makes the chapter stale."""
    from factory.audit.invalidation import rebuild_window_context

    work = _three_segment_work()
    async with db() as session:
        await persist.save_work(session, work)
    bible = _make_bible()
    index = AliasIndex([("林黛玉", "e1")])
    cfg = RoleConfig(model="model-x")

    async with db() as session:
        loaded = await persist.load_work(session, "w1")
        assert loaded is not None
        chapter = loaded.chapters[0]
        context, _eff_cfg, _effort = await rebuild_window_context(
            session, loaded, bible, index, chapter, chapter.segments[:2], cfg, "v1"
        )
        session.add(
            Translation(
                segment_id=chapter.segments[0].id,
                attempt=1,
                texte="T",
                context_hash=context.context_hash,
                idempotency_key="k-0",
                model=cfg.spec,
                prompt_version="v1",
                bible_version=1,
                status="accepted",
            )
        )
        session.add(
            Translation(
                segment_id=chapter.segments[1].id,
                attempt=1,
                texte="T",
                context_hash="hash-corrumpu",
                idempotency_key="k-1",
                model=cfg.spec,
                prompt_version="v1",
                bible_version=1,
                status="accepted",
            )
        )
        await session.commit()
        stale = await find_stale_chapters(session, "w1", bible, index, cfg, "v1")
    assert stale == [1]


async def test_retranslate_style_partial_rows_accepted(db) -> None:
    """Targeted re-translation: partial rows under the **whole chapter** hash -
    the replay accepts this form too (no phantom stale, `retranslate_segments`)."""
    from factory.audit.invalidation import rebuild_window_context

    work = _three_segment_work()
    async with db() as session:
        await persist.save_work(session, work)
    bible = _make_bible()
    index = AliasIndex([("林黛玉", "e1")])
    cfg = RoleConfig(model="model-x")

    async with db() as session:
        loaded = await persist.load_work(session, "w1")
        assert loaded is not None
        chapter = loaded.chapters[0]
        context, _eff_cfg, _effort = await rebuild_window_context(
            session, loaded, bible, index, chapter, chapter.segments, cfg, "v1"
        )
        # Only two segments carry rows (targeted re-translation).
        for seg in chapter.segments[:2]:
            session.add(
                Translation(
                    segment_id=seg.id,
                    attempt=2,
                    texte=f"T({seg.id})",
                    context_hash=context.context_hash,
                    idempotency_key=f"k-{seg.id}",
                    model=cfg.spec,
                    prompt_version="v1",
                    bible_version=1,
                    status="accepted",
                )
            )
        await session.commit()
        stale = await find_stale_chapters(session, "w1", bible, index, cfg, "v1")
    assert stale == [], "hash « chapitre entier » sur lignes partielles → accepté"


async def test_no_stale_when_row_has_empty_context_hash(db) -> None:
    """F-7: a row without provenance (empty `context_hash`) never invalidates the chapter.

    Human edit of a never-translated segment: the final row carries an empty
    hash, not replayable - treated as "nothing to verify", not as a window to
    reproduce (phantom stale + machine re-translation of the edit).
    """
    from factory.audit.invalidation import rebuild_window_context

    work = _three_segment_work()
    async with db() as session:
        await persist.save_work(session, work)
    bible = _make_bible()
    index = AliasIndex([("林黛玉", "e1")])
    cfg = RoleConfig(model="model-x")

    async with db() as session:
        loaded = await persist.load_work(session, "w1")
        assert loaded is not None
        chapter = loaded.chapters[0]
        context, _eff_cfg, _effort = await rebuild_window_context(
            session, loaded, bible, index, chapter, chapter.segments, cfg, "v1"
        )
        for seg in chapter.segments[:2]:
            session.add(
                Translation(
                    segment_id=seg.id,
                    attempt=1,
                    texte=f"T({seg.id})",
                    context_hash=context.context_hash,
                    idempotency_key=f"k-{seg.id}",
                    model=cfg.spec,
                    prompt_version="v1",
                    bible_version=1,
                    status="accepted",
                )
            )
        # Human edit of a never-translated segment: empty hash.
        session.add(
            Translation(
                segment_id=chapter.segments[2].id,
                attempt=1,
                texte="Édition humaine",
                context_hash="",
                idempotency_key="k-human",
                model="human",
                prompt_version="v1",
                bible_version=1,
                status="accepted",
            )
        )
        await session.commit()
        stale = await find_stale_chapters(session, "w1", bible, index, cfg, "v1")
    assert stale == [], "hash vide = rien à rejouer, jamais un stale fantôme"


# --- F-7: repair window choice (replayable form) -----------------


async def test_repair_window_keeps_group_form_when_stored_hash_reproduces(db) -> None:
    """The group hash is reproduced by the group: the window stays the group."""
    from factory.audit.invalidation import rebuild_window_context
    from factory.translation.pipeline import _repair_window_context

    work = _three_segment_work()
    async with db() as session:
        await persist.save_work(session, work)
    bible = _make_bible()
    index = AliasIndex([("林黛玉", "e1")])
    cfg = RoleConfig(model="model-x")

    async with db() as session:
        loaded = await persist.load_work(session, "w1")
        assert loaded is not None
        chapter = loaded.chapters[0]
        group = list(chapter.segments[:2])
        group_ctx, _eff_cfg, _effort = await rebuild_window_context(
            session, loaded, bible, index, chapter, group, cfg, "v1"
        )
        context, _eff_cfg, _effort = await _repair_window_context(
            session, loaded, bible, index, chapter, group, group_ctx.context_hash, cfg, "v1"
        )
    assert tuple(context.window.segments) == tuple(group)
    assert context.context_hash == group_ctx.context_hash


async def test_repair_window_falls_back_to_chapter_form_for_chapter_hash(db) -> None:
    """Partial rows under the whole-chapter hash: the window is the chapter.

    After re-translating part of the group, the published row must stay
    replayable (whole-chapter form accepted by `find_stale_chapters`) -
    otherwise the re-formed group reproduces nothing: phantom stale.
    """
    from factory.audit.invalidation import rebuild_window_context
    from factory.translation.pipeline import _repair_window_context

    work = _three_segment_work()
    async with db() as session:
        await persist.save_work(session, work)
    bible = _make_bible()
    index = AliasIndex([("林黛玉", "e1")])
    cfg = RoleConfig(model="model-x")

    async with db() as session:
        loaded = await persist.load_work(session, "w1")
        assert loaded is not None
        chapter = loaded.chapters[0]
        whole_ctx, _eff_cfg, _effort = await rebuild_window_context(
            session, loaded, bible, index, chapter, chapter.segments, cfg, "v1"
        )
        group = list(chapter.segments[:2])
        context, _eff_cfg, _effort = await _repair_window_context(
            session, loaded, bible, index, chapter, group, whole_ctx.context_hash, cfg, "v1"
        )
    assert tuple(context.window.segments) == tuple(chapter.segments)
    assert context.context_hash == whole_ctx.context_hash


async def test_repair_window_without_provenance_uses_chapter_window(db) -> None:
    """Targets without provenance (empty hash): whole-chapter fallback (old behavior)."""
    from factory.translation.pipeline import _repair_window_context

    work = _three_segment_work()
    async with db() as session:
        await persist.save_work(session, work)
    bible = _make_bible()
    index = AliasIndex([("林黛玉", "e1")])
    cfg = RoleConfig(model="model-x")

    async with db() as session:
        loaded = await persist.load_work(session, "w1")
        assert loaded is not None
        chapter = loaded.chapters[0]
        context, _eff_cfg, _effort = await _repair_window_context(
            session, loaded, bible, index, chapter, [chapter.segments[0]], None, cfg, "v1"
        )
    assert tuple(context.window.segments) == tuple(chapter.segments)


async def test_repair_window_keeps_group_form_when_context_changed(db) -> None:
    """No form reproduces the stored hash: the group form is used.

    The chapter is then legitimately stale (context really changed).
    """
    from factory.audit.invalidation import rebuild_window_context
    from factory.translation.pipeline import _repair_window_context

    work = _three_segment_work()
    async with db() as session:
        await persist.save_work(session, work)
    bible = _make_bible()
    index = AliasIndex([("林黛玉", "e1")])
    cfg = RoleConfig(model="model-x")

    async with db() as session:
        loaded = await persist.load_work(session, "w1")
        assert loaded is not None
        chapter = loaded.chapters[0]
        group = list(chapter.segments[:2])
        group_ctx, _eff_cfg, _effort = await rebuild_window_context(
            session, loaded, bible, index, chapter, group, cfg, "v1"
        )
        context, _eff_cfg, _effort = await _repair_window_context(
            session, loaded, bible, index, chapter, group, "hash-périmé", cfg, "v1"
        )
    assert tuple(context.window.segments) == tuple(group)
    assert context.context_hash == group_ctx.context_hash


async def test_rebuild_window_context_applies_measurement_policy(db) -> None:
    """The invalidation replay covers measurements like the assembly."""
    from factory.audit.invalidation import rebuild_window_context
    from factory.translation_policy import default_measurements

    work = _three_segment_work()
    async with db() as session:
        await persist.save_work(session, work)
    bible = _make_bible()
    index = AliasIndex([])
    cfg = RoleConfig(model="model-x")

    async with db() as session:
        loaded = await persist.load_work(session, "w1")
        assert loaded is not None
        chapter = loaded.chapters[0]
        group = list(chapter.segments[:2])
        default_ctx, _eff_cfg, _effort = await rebuild_window_context(
            session, loaded, bible, index, chapter, group, cfg, "v1"
        )
        loaded.translation_policy = {"measurements": default_measurements()}
        explicit_default_ctx, _eff_cfg, _effort = await rebuild_window_context(
            session, loaded, bible, index, chapter, group, cfg, "v1"
        )
        loaded.translation_policy = {"measurements": {"distance": "metric"}}
        metric_ctx, _eff_cfg, _effort = await rebuild_window_context(
            session, loaded, bible, index, chapter, group, cfg, "v1"
        )

    assert default_ctx.measurement_block == ""
    assert explicit_default_ctx.measurement_block == ""
    assert explicit_default_ctx.stable_prefix == default_ctx.stable_prefix
    assert explicit_default_ctx.context_hash == default_ctx.context_hash
    assert metric_ctx.measurement_block
    assert metric_ctx.measurement_block in metric_ctx.stable_prefix
    assert default_ctx.context_hash != metric_ctx.context_hash

