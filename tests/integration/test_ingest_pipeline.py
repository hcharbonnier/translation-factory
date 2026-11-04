"""Intégration : pipeline ingestion→persistance sur corpus miniature.

Critère M0 : 3 œuvres ingérées sans perte (alignement segment ↔ source),
tests d'alignement verts.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import Arc, Segment
from factory.db.orm import Chapter as ChapterRow
from factory.db.orm import Work as WorkRow
from factory.ingestion import cleaner, normalizer, pipeline

WORK_A = """第一章 醒来
他睁开眼睛，发现自己躺在一张陌生的床上。
"你醒了。"一个声音从门外传来。
【系统提示：任务一已完成，奖励铜币十枚。】
作者的话：感谢大家的支持，本章完。
求月票！
http://example.com/ads
第二章 离开
他推开门，走了出去。
"你要去哪？"她问。
他回头看了一眼，没有回答。
"""

WORK_B = """第一卷 风起
少年站在城门口，望着远方的山。
"此去经年，后会无期。"老者说。
少年拱手一礼，转身离去。
第一章 入城
城门缓缓打开，他走了进去。
街上人来人往，无人注意这个少年。
第二章 出城
他出了城门，回头望了一眼。
山还在，城已远。
第三章 归来
三年后，少年重回故地。
城门依旧，人事已非。
"""

WORK_C = """第三章 夜谈
夜色渐深，两人对坐饮茶。
"你可知，这城中藏着一个秘密。"
"什么秘密？"
"一个关于剑的秘密。"
第四章 剑
剑在月光下泛着寒光。
他握紧剑柄，深吸一口气。
"""


def _write(tmp_path: Path, name: str, content: str) -> Path:
    p = tmp_path / name
    p.write_text(content, encoding="utf-8")
    return p


@pytest.fixture
async def db_session(engine) -> AsyncSession:
    from sqlalchemy.ext.asyncio import async_sessionmaker

    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session


async def test_three_works_ingested_without_loss(db_session: AsyncSession, tmp_path: Path) -> None:
    files = {
        "a": _write(tmp_path, "a.txt", WORK_A),
        "b": _write(tmp_path, "b.txt", WORK_B),
        "c": _write(tmp_path, "c.txt", WORK_C),
    }
    contents = {"a": WORK_A, "b": WORK_B, "c": WORK_C}

    for key in ("a", "b", "c"):
        work, rep = await pipeline.ingest_file(db_session, files[key], work_id=f"w{key}")
        assert not rep.fatal
        assert work.id == f"w{key}"

    works = (await db_session.execute(select(WorkRow))).scalars().all()
    assert {w.id for w in works} == {"wa", "wb", "wc"}

    # Alignement : pour chaque chapitre, le texte source (normalisé + nettoyé)
    # est exactement la concaténation des segments — aucune perte.
    for key, content in contents.items():
        raw = pipeline.parse_text(content, title=key)
        for raw_ch in raw.chapters:
            cleaned, _notes = cleaner.clean(normalizer.normalize(raw_ch.text, "zh-s"))
            expected_lines = [line for line in cleaned.split("\n") if line.strip()]
            if raw_ch.title:
                # E-4 : le titre du chapitre est le segment `title` (index 0).
                expected_lines.insert(0, raw_ch.title.strip())
            chapter_id = f"w{key}.c{raw_ch.index:04d}"
            segments = (
                (
                    await db_session.execute(
                        select(Segment).where(Segment.chapter_id == chapter_id).order_by(Segment.index)
                    )
                )
                .scalars()
                .all()
            )
            assert [s.source_text for s in segments] == expected_lines, (
                f"alignement rompu pour {chapter_id}"
            )


async def test_ads_and_author_notes_removed(db_session: AsyncSession, tmp_path: Path) -> None:
    path = _write(tmp_path, "a.txt", WORK_A)
    await pipeline.ingest_file(db_session, path, work_id="wa")

    chapter1 = (
        (
            await db_session.execute(
                select(Segment).where(Segment.chapter_id == "wa.c0001").order_by(Segment.index)
            )
        )
        .scalars()
        .all()
    )
    texts = [s.source_text for s in chapter1]
    assert texts == [
        "醒来",  # segment `title` (E-4)
        "他睁开眼睛,发现自己躺在一张陌生的床上.",
        '"你醒了."一个声音从门外传来.',
        "【系统提示:任务一已完成,奖励铜币十枚.】",
    ]
    # La pub, le lien et la note d'auteur sont absents des segments.
    assert not any("月票" in t for t in texts)
    assert not any("example.com" in t for t in texts)
    assert not any("作者" in t for t in texts)


async def test_segment_types(db_session: AsyncSession, tmp_path: Path) -> None:
    path = _write(tmp_path, "a.txt", WORK_A)
    await pipeline.ingest_file(db_session, path, work_id="wa")

    segments = (
        (
            await db_session.execute(
                select(Segment).where(Segment.chapter_id == "wa.c0001").order_by(Segment.index)
            )
        )
        .scalars()
        .all()
    )
    assert [s.type for s in segments] == ["title", "narration", "dialogue", "system"]


async def test_arcs_created(db_session: AsyncSession, tmp_path: Path) -> None:
    path = _write(tmp_path, "b.txt", WORK_B)
    await pipeline.ingest_file(db_session, path, work_id="wb")

    arcs = (
        (await db_session.execute(select(Arc).where(Arc.work_id == "wb"))).scalars().all()
    )
    assert len(arcs) == 1
    assert arcs[0].chapter_start == 1
    assert arcs[0].chapter_end == 3


async def test_build_ir_wires_volume_boundaries() -> None:
    # L'ouverture de volume vue par le parser (volume_title) devient une
    # frontière d'arc nommée — jamais devinée sur les titres.
    from factory.ingestion.parser import ParsedWork, RawChapter

    raws = [RawChapter(index=i, title=f"第{i}章", text=f"正文{i}。") for i in range(1, 61)]
    raws[29].volume_title = "风起"
    work = await pipeline.build_ir(ParsedWork(title="t", author=None, chapters=raws), "wx", "zh-s")
    assert [(a.chapter_start, a.chapter_end, a.name) for a in work.arcs] == [
        (1, 29, None),
        (30, 60, "风起"),
    ]


async def test_reingest_is_idempotent(db_session: AsyncSession, tmp_path: Path) -> None:
    path = _write(tmp_path, "a.txt", WORK_A)
    await pipeline.ingest_file(db_session, path, work_id="wa")
    count_before = (await db_session.execute(select(func.count(Segment.id)))).scalar_one()

    await pipeline.ingest_file(db_session, path, work_id="wa")
    count_after = (await db_session.execute(select(func.count(Segment.id)))).scalar_one()

    assert count_before == count_after
    works = (await db_session.execute(select(WorkRow))).scalars().all()
    assert len(works) == 1


async def test_hole_stops_pipeline(db_session: AsyncSession, tmp_path: Path) -> None:
    from factory.ingestion.report import IngestionError

    path = _write(tmp_path, "hole.txt", "第一章 一\nA\n第三章 三\nC")
    with pytest.raises(IngestionError):
        await pipeline.ingest_file(db_session, path, work_id="wh")

    works = (await db_session.execute(select(WorkRow))).scalars().all()
    assert works == []


async def test_epub_language_survives_pipeline(db_session: AsyncSession, tmp_path: Path) -> None:
    # EPUB anglais déclaré « en » avec un hanzi résiduel : la langue vient de la
    # métadonnée DC:language (ParsedWork.language), PAS d'une re-détection par
    # script sur le texte des chapitres — qui répondrait « zh-s » et normaliserait
    # l'œuvre anglaise avec le profil chinois.
    from ebooklib import epub

    book = epub.EpubBook()
    book.set_identifier("stray-hanzi")
    book.set_title("Stray Hanzi")
    book.set_language("en")
    chapter = epub.EpubHtml(title="Chapter 1: Start", file_name="c1.xhtml", lang="en")
    chapter.content = (
        "<html><body><h1>Chapter 1: Start</h1>"
        "<p>English narration with a stray 回 gloss in the middle.</p></body></html>"
    )
    book.add_item(chapter)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = [chapter]
    book.toc = [chapter]

    path = tmp_path / "stray.epub"
    epub.write_epub(str(path), book, {})

    work, rep = await pipeline.ingest_file(db_session, path, work_id="we")

    assert not rep.fatal
    assert work.source_language == "en"
    assert [c.index for c in work.chapters] == [1]
    assert any(
        s.source_text.startswith("English narration") for s in work.chapters[0].segments
    )


async def test_counts_consistent(db_session: AsyncSession, tmp_path: Path) -> None:
    for key, content in (("a", WORK_A), ("b", WORK_B), ("c", WORK_C)):
        await pipeline.ingest_file(db_session, _write(tmp_path, f"{key}.txt", content), work_id=f"w{key}")

    chapters = (await db_session.execute(select(ChapterRow))).scalars().all()
    segments = (await db_session.execute(select(Segment))).scalars().all()
    assert len(chapters) == 7
    assert len(segments) == sum(c.segment_count for c in chapters)
    for chapter in chapters:
        chapter_segments = [s for s in segments if s.chapter_id == chapter.id]
        assert len(chapter_segments) == chapter.segment_count
        assert chapter.char_count == sum(s.char_count for s in chapter_segments)
