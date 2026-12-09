"""Persistence of removed paratext (E-5/E-5b): `chapter_author_notes`, trace.

Nothing is deleted without a trace: author notes and translator/editor credits
removed at ingestion go into `chapter_author_notes` with their cause
(`rule` | `repeated-header`) and live again through `load_work`.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db import persist
from factory.db.orm import ChapterAuthorNote as ChapterAuthorNoteRow
from factory.ingestion import report as report_mod
from factory.ingestion.parser import ParsedWork, RawChapter
from factory.ingestion.pipeline import build_ir
from factory.models.ir import AuthorNote, Chapter, Segment, Work

CREDIT_EN = "Translator:\u00a0Strivon, Ash\u00a0\u00a0Editor:\u00a0Geoffrey_, Lancent"
CREDIT_STRUCTURAL = "Courtesy of the translation team."


def _work() -> Work:
    chapter = Chapter(
        index=1,
        char_count=11,
        segments=[
            Segment(
                id="wpar.c0001.p00001",
                chapter_index=1,
                index=1,
                source_text="Lake Rusty.",
                source_hash="h" * 64,
                char_count=11,
            )
        ],
        author_notes=[
            AuthorNote(chapter_index=1, text=CREDIT_EN, cause="rule"),
            AuthorNote(
                chapter_index=1,
                text=CREDIT_STRUCTURAL,
                cause="repeated-header",
            ),
        ],
    )
    return Work(id="wpar", title="Test", chapters=[chapter])


async def test_save_and_load_roundtrips_paratext_with_cause(session: AsyncSession) -> None:
    await persist.save_work(session, _work())
    loaded = await persist.load_work(session, "wpar")
    assert loaded is not None
    notes = loaded.chapters[0].author_notes
    assert [(n.text, n.cause) for n in notes] == [
        (CREDIT_EN, "rule"),
        (CREDIT_STRUCTURAL, "repeated-header"),
    ]


async def test_resave_purges_paratext(session: AsyncSession) -> None:
    await persist.save_work(session, _work())
    trimmed = _work()
    trimmed.chapters[0].author_notes = [
        AuthorNote(chapter_index=1, text=CREDIT_EN, cause="rule")
    ]
    await persist.save_work(session, trimmed)
    rows = (
        (await session.execute(select(ChapterAuthorNoteRow))).scalars().all()
    )
    assert [(r.text, r.cause) for r in rows] == [(CREDIT_EN, "rule")]


async def test_build_ir_traces_rule_and_repeated_paratext() -> None:
    parsed = ParsedWork(
        title="Forty test",
        author=None,
        language="en",
        chapters=[
            RawChapter(index=i, title=None, text=f"{CREDIT_EN}\nStory beat {i}.")
            for i in range(1, 21)
        ],
    )
    work = await build_ir(parsed, "wcred", "en")
    assert all(CREDIT_EN not in seg.source_text for c in work.chapters for seg in c.segments)
    assert all(seg.source_text.startswith("Story beat") for c in work.chapters for seg in c.segments)
    assert all(
        [(n.text, n.cause) for n in c.author_notes] == [(CREDIT_EN, "rule")]
        for c in work.chapters
    )


async def test_build_ir_traces_structural_paratext() -> None:
    parsed = ParsedWork(
        title="Other credits",
        author=None,
        language="other",
        chapters=[
            RawChapter(index=i, title=None, text=f"{CREDIT_STRUCTURAL}\nStory beat {i}.")
            for i in range(1, 21)
        ],
    )
    work = await build_ir(parsed, "wstruct", "other")
    assert all(CREDIT_STRUCTURAL not in seg.source_text for c in work.chapters for seg in c.segments)
    assert all(
        [(n.text, n.cause) for n in c.author_notes] == [(CREDIT_STRUCTURAL, "repeated-header")]
        for c in work.chapters
    )


async def test_report_carries_paratext_for_human_review() -> None:
    parsed = ParsedWork(
        title="Forty test",
        author=None,
        language="en",
        chapters=[
            RawChapter(index=i, title=None, text=f"{CREDIT_EN}\nStory beat {i}.")
            for i in range(1, 3)
        ],
    )
    work = await build_ir(parsed, "wrep", "en")
    rep = report_mod.build_report("wrep", work.chapters)
    assert len(rep.paratext) == 2
    assert {note.cause for note in rep.paratext} == {"rule"}
    assert "paratexte retiré" in rep.summary()
