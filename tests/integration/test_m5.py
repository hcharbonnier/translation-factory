"""M5 integration: EPUB export + bilingual JSONL from the IR.

Miniature pipeline with an LLM stub: ingestion -> pre-pass -> translation, then
rebuilding the EPUB. Checks the validity of the EPUB container, the TOC, the
typography applied to dialogue (French quotation marks), the glossary, and the
alignment JSONL (one object per translated segment). The export is idempotent.
"""

from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from factory.db import persist
from factory.db.orm import Base
from factory.db.orm import Work as WorkRow
from factory.export.epub import build_epub
from factory.ingestion import pipeline
from factory.prepass import pipeline as prepass_pipeline
from factory.translation.pipeline import translate_chapter
from tests.helpers import build_stub_gateway, default_models, make_transport

REPO_ROOT = Path(__file__).resolve().parents[2]

WORK = """第一章 醒来
他睁开眼睛。
"你醒了。"林黛玉说。
第二章 入城
他来到洛阳城。
林黛玉在等他。
第三章 修炼
林黛玉开始修炼。
"""


def _handler(model: str, body: dict[str, Any]) -> str:
    system = body["messages"][0]["content"]
    user = body["messages"][1]["content"]
    if "literary translator" in system:
        window_block = user.split("== SOURCE WINDOW")[1]
        translations = []
        for match in re.finditer(r"\[(w1\.c\d+\.p\d+)(?:\|[^\]]+)?\]\s*(.+)", window_block):
            seg_id, source = match.group(1), match.group(2).strip()
            if '"' in source or "「" in source:
                fr = '"Il est réveillé."'  # dialogue: straight quotes (typography in M5)
            elif "林黛玉" in source:
                fr = "Lin Daiyu."
            elif "洛阳城" in source:
                fr = "Luoyang (ville)"
            else:
                fr = "Il vint."
            translations.append({"id": seg_id, "target": fr})
        return json.dumps({"translations": translations}, ensure_ascii=False)
    if "Scene analysis" in system:
        return json.dumps(
            {"register": "martial", "speakers": [], "implicits": [], "references": [], "risk_segments": []},
            ensure_ascii=False,
        )
    if "bilingual proofreader" in system:
        return json.dumps({"issues": [], "confidence": 0.9, "notes": "ok"}, ensure_ascii=False)
    if "Targeted repair" in system:
        return json.dumps({"translations": []}, ensure_ascii=False)
    if "extractor" in system:
        return json.dumps(
            {
                "entities": [
                    {"form": "林黛玉", "type": "character", "role": "protagonist"},
                    {"form": "洛阳城", "type": "place", "role": "mention"},
                ],
                "register": {"dominant": "martial", "notes": ""},
                "summary": "Résumé du chapitre.",
                "risks": [],
            },
            ensure_ascii=False,
        )
    if "style guide" in system:
        return json.dumps(
            {
                "voice": "3e personne",
                "tense": "passé",
                "register_by_scene": {"dialogue": "vivant"},
                "chengyu": "sens",
                "poetry": "vers",
                "onomatopoeia": "adaptées",
                "system_messages": "crochets",
            },
            ensure_ascii=False,
        )
    if "independent reviewer" in system:
        return json.dumps({"verdicts": []}, ensure_ascii=False)
    if "translation council" in system:
        return json.dumps({"target_form": "X", "justification": "ok"}, ensure_ascii=False)
    if "ambiguous entity" in system:
        return json.dumps({"type": "character", "reason": "ok"}, ensure_ascii=False)
    if "synthesis summary" in system:
        return json.dumps({"summary": "Résumé de synthèse."}, ensure_ascii=False)
    if "namer" in system:
        payload = json.loads(user)
        decisions = []
        for e in payload["entites_a_trancher"]:
            candidates = e.get("formes_mecaniques_candidates") or []
            decisions.append(
                {
                    "entity_id": e["entity_id"],
                    "strategie": "transliterate" if candidates else "keep",
                    "target_form": candidates[0] if candidates else e["canonical_form"],
                    "confidence": 0.9,
                    "justification": "Décision de test.",
                }
            )
        return json.dumps({"decisions": decisions}, ensure_ascii=False)
    raise AssertionError(f"prompt inattendu : {system[:60]}")


def _settings(artifacts_dir: Path):
    from factory.config import Settings

    return Settings(prompts_dir=REPO_ROOT / "prompts", artifacts_dir=artifacts_dir)


@pytest_asyncio.fixture
async def db_setup(tmp_path: Path):
    """SQLite database + ingestion + pre-pass + sequential translation of the miniature work."""
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
        connect_args={"timeout": 30},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async with factory() as session:
        path = tmp_path / "w.txt"
        path.write_text(WORK, encoding="utf-8")
        work, rep = await pipeline.ingest_file(session, path, work_id="w1")
        assert not rep.fatal

        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="prepass-w1"
        )
        await prepass_pipeline.run_prepass(
            session, factory, work, gateway, _settings(tmp_path), default_models(), concurrency=2
        )
        await session.commit()

        work2 = await persist.load_work(session, "w1")
        assert work2 is not None
        gw = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="translate-w1"
        )
        settings = _settings(tmp_path)
        models = default_models()
        for ch in sorted(work2.chapters, key=lambda c: c.index):
            await translate_chapter(
                session, "w1", ch.index, gateway=gw, settings=settings, models=models
            )
            await session.commit()

    yield tmp_path, factory
    await engine.dispose()


async def test_export_epub_valid(db_setup) -> None:
    """The EPUB is a valid container, with TOC, dialogue typography and glossary."""
    tmp_path, factory = db_setup
    async with factory() as session:
        result = await build_epub(session, "w1", tmp_path / "export")

    assert result.epub_path.exists()
    assert result.chapter_count == 3
    assert result.segment_count == 8  # 5 body segments + 3 titles (E-4)

    with zipfile.ZipFile(result.epub_path) as z:
        names = z.namelist()
        assert "mimetype" in names
        assert z.read("mimetype") == b"application/epub+zip"

        def find(suffix: str) -> str:
            return next(n for n in names if n.endswith(suffix))

        assert find("chapter_0001.xhtml")
        assert find("chapter_0003.xhtml")
        assert find("glossaire.xhtml")
        nav = z.read(find("nav.xhtml")).decode("utf-8")
        assert "chapter_0001.xhtml" in nav and "chapter_0003.xhtml" in nav
        # Typography applied: the dialogue (straight quotes from the stub) becomes French quotes.
        ch1 = z.read(find("chapter_0001.xhtml")).decode("utf-8")
        assert "\u00ab" in ch1 and "\u00bb" in ch1
        assert "\u00ab\u00a0Il est réveillé.\u00a0\u00bb" in ch1
        # The glossary contains the bible terms (Chinese -> French).
        gloss = z.read(find("glossaire.xhtml")).decode("utf-8")
        assert "林黛玉" in gloss and "Lin Daiyu" in gloss
    # The normalized archive stays readable by ebooklib (mimetype, OPF, nav, NCX).
    from ebooklib import epub as ebooklib_epub

    parsed = ebooklib_epub.read_epub(str(result.epub_path))
    assert parsed.toc
    assert parsed.get_metadata("DC", "language")[0][0] == "fr"


async def test_export_jsonl_alignment(db_setup) -> None:
    """The bilingual JSONL contains one object per translated segment, source<->target aligned.

    E-7: each line carries the provenance of the published translation
    (`context_hash`, model, status, decision author)."""
    tmp_path, factory = db_setup
    async with factory() as session:
        result = await build_epub(session, "w1", tmp_path / "export")

    lines = [ln for ln in result.jsonl_path.read_text(encoding="utf-8").splitlines() if ln]
    assert len(lines) == 8  # 5 body segments + 3 titles (E-4)
    records = [json.loads(ln) for ln in lines]
    assert records == sorted(records, key=lambda r: (r["chapter"], r["segment"], r["id"]))
    for rec in records:
        assert set(rec) == {
            "schema", "id", "chapter", "segment", "type", "arc", "arc_name",
            "anchor", "source", "target", "context_hash", "model", "status", "author",
        }
        assert rec["schema"] == "translation-factory/export-jsonl/v1"
        assert rec["anchor"] == f"chapter_{rec['chapter']:04d}.xhtml#{rec['id']}"
        assert rec["source"] and rec["target"]
        assert rec["context_hash"]
        assert rec["model"]
        assert rec["status"] in ("accepted", "flagged")
        assert rec["author"] == "machine"
    # The dialogue of chapter 1 is typeset (French quotes) in the alignment.
    dialogue = next(r for r in records if r["id"] == "w1.c0001.p00002")
    assert dialogue["type"] == "dialogue"
    assert "\u00ab" in dialogue["target"] and "\u00bb" in dialogue["target"]
    # E-4: the titles are `title` segments (index 0), translated like the others.
    titles = [r for r in records if r["type"] == "title"]
    assert len(titles) == 3
    assert all(r["segment"] == 0 and r["id"].endswith(".p00000") for r in titles)
    assert all(r["target"] for r in titles)


async def test_export_jsonl_anchors_resolve(db_setup) -> None:
    """Each JSONL anchor points to a stable file and id of the EPUB."""
    tmp_path, factory = db_setup
    async with factory() as session:
        result = await build_epub(session, "w1", tmp_path / "export_anchors")

    records = [
        json.loads(line)
        for line in result.jsonl_path.read_text(encoding="utf-8").splitlines()
        if line
    ]
    with zipfile.ZipFile(result.epub_path) as z:
        names = z.namelist()
        for rec in records:
            file_name, anchor = rec["anchor"].split("#", 1)
            member = next(n for n in names if n.endswith(file_name))
            content = z.read(member).decode("utf-8")
            assert f'id="{anchor}"' in content
        ch1 = z.read(next(n for n in names if n.endswith("chapter_0001.xhtml"))).decode("utf-8")
    # Chapter and segment anchors: stable section + addressed paragraphs.
    assert 'id="chapter-0001"' in ch1
    assert 'id="w1.c0001.p00001"' in ch1
    assert 'id="w1.c0001.p00002"' in ch1


async def test_temporal_export_summary_exposes_artifact_ids(db_setup) -> None:
    """The Temporal activity exposes the same artifact identifiers as the webui."""
    from factory.llm.artifacts import artifact_id
    from factory.temporal import deps as deps_mod
    from factory.temporal.activities.export import ExportSummary, export_activity

    tmp_path, factory = db_setup
    artifacts_dir = tmp_path / "temporal-art"

    async def gateway_factory(run_id: str) -> Any:
        raise AssertionError(f"l'export ne doit pas appeler le LLM ({run_id})")

    deps_mod.init_deps(
        deps_mod.Deps(
            settings=_settings(artifacts_dir),
            sessions=factory,
            gateway_factory=gateway_factory,
        )
    )
    summary = await export_activity("w1")
    assert isinstance(summary, ExportSummary)
    assert summary.chapter_count >= 1
    assert summary.epub_artifact == artifact_id(summary.epub_path, artifacts_dir)
    assert summary.jsonl_artifact == artifact_id(summary.jsonl_path, artifacts_dir)
    assert summary.epub_artifact and summary.jsonl_artifact


async def test_export_title_segment_heading(db_setup) -> None:
    """E-4: the translated `title` segment becomes the chapter title (h1)."""
    tmp_path, factory = db_setup
    async with factory() as session:
        result = await build_epub(session, "w1", tmp_path / "export_titles")

    with zipfile.ZipFile(result.epub_path) as z:
        ch1 = z.read(
            next(n for n in z.namelist() if n.endswith("chapter_0001.xhtml"))
        ).decode("utf-8")
    # Translated title (stub) in h1, title case; never doubled as a paragraph
    # (the document's <title> carries the same heading, by design). The title id
    # is the stable ID of the `title` segment, anchor of the JSONL.
    assert '<h1 id="w1.c0001.p00000">Il Vint.</h1>' in ch1
    assert "<p>Il Vint.</p>" not in ch1


async def test_export_reimplants_inline_tags_after_escaping(db_setup) -> None:
    """Regression V11: the inventoried inline markup is reimplanted, the rest escaped.

    Known tags (nested and adjacent) become XHTML markup again; unknown
    tags stay escaped text, never interpreted.
    """
    from sqlalchemy import select

    from factory.db.orm import Segment as SegmentRow
    from factory.db.orm import Translation as TranslationRow

    tmp_path, factory = db_setup
    async with factory() as session:
        row = (
            await session.execute(
                select(TranslationRow)
                .join(SegmentRow, TranslationRow.segment_id == SegmentRow.id)
                .where(
                    TranslationRow.status.in_(("accepted", "flagged")),
                    SegmentRow.type != "title",
                )
                .order_by(TranslationRow.segment_id)
            )
        ).scalars().first()
        assert row is not None
        segment_id = row.segment_id
        row.texte = "<i><b>Un</b></i> <b>deux</b><br/>trois & <u>quatre</u>"
        await session.commit()
        result = await build_epub(session, "w1", tmp_path / "export_inline")

    with zipfile.ZipFile(result.epub_path) as z:
        xhtml = "\n".join(
            z.read(name).decode("utf-8")
            for name in z.namelist()
            if name.endswith(".xhtml")
        )
    assert (
        f'<p id="{segment_id}"><i><b>Un</b></i> <b>deux</b>'
        "<br/>trois &amp; &lt;u&gt;quatre&lt;/u&gt;</p>"
    ) in xhtml


async def test_export_refuses_title_only_work(db_setup) -> None:
    """A chapter whose only title is translated renders no content: refusal.

    The condition applies to the **rendered** chapters (at least one final body
    segment), not on the mere presence of title rows in the JSONL.
    """
    from sqlalchemy import delete, select

    from factory.db.orm import Segment as SegmentRow
    from factory.db.orm import Translation as TranslationRow
    from factory.export.epub import build_jsonl

    tmp_path, factory = db_setup
    out = tmp_path / "export_title_only"
    async with factory() as session:
        body_ids = (
            await session.execute(select(SegmentRow.id).where(SegmentRow.type != "title"))
        ).scalars().all()
        assert body_ids
        await session.execute(
            delete(TranslationRow).where(TranslationRow.segment_id.in_(body_ids))
        )
        await session.commit()
    async with factory() as session:
        with pytest.raises(ValueError, match="Translate"):
            await build_epub(session, "w1", out)
        with pytest.raises(ValueError, match="Translate"):
            await build_jsonl(session, "w1", out)
    assert not out.exists(), "l'echec ne cree meme pas le repertoire de sortie"
    assert not (out / "w1.epub").exists()
    assert not (out / "w1.jsonl").exists()


async def test_export_excludes_title_only_chapter_from_epub_and_jsonl(db_setup) -> None:
    """A title-only chapter is excluded from both outputs, not only from the EPUB."""
    from sqlalchemy import delete, select

    from factory.db.orm import Segment as SegmentRow
    from factory.db.orm import Translation as TranslationRow

    tmp_path, factory = db_setup
    async with factory() as session:
        body_ids = (
            (
                await session.execute(
                    select(SegmentRow.id).where(
                        SegmentRow.chapter_id == "w1.c0002",
                        SegmentRow.type != "title",
                    )
                )
            )
            .scalars()
            .all()
        )
        assert body_ids
        await session.execute(
            delete(TranslationRow).where(TranslationRow.segment_id.in_(body_ids))
        )
        await session.commit()
        result = await build_epub(session, "w1", tmp_path / "export_title_only_chapter")

    assert result.chapter_count == 2
    assert result.segment_count == 5
    with zipfile.ZipFile(result.epub_path) as z:
        assert not any(n.endswith("chapter_0002.xhtml") for n in z.namelist())
    records = [
        json.loads(line)
        for line in result.jsonl_path.read_text(encoding="utf-8").splitlines()
        if line
    ]
    assert {record["chapter"] for record in records} == {1, 3}
    assert all(record["chapter"] != 2 for record in records)


async def test_export_toc_hierarchical(db_setup) -> None:
    """E-7: the EPUB TOC is hierarchical - one named section per arc."""
    from sqlalchemy import select

    from factory.db.orm import Arc as ArcRow

    tmp_path, factory = db_setup
    async with factory() as session:
        arc_rows = (
            (await session.execute(select(ArcRow).where(ArcRow.work_id == "w1"))).scalars().all()
        )
        assert arc_rows
        arc_rows[0].name = "Volume 1 \u2014 Premi\u00e8re partie"
        arc_rows[0].chapter_end = 2
        session.add(
            ArcRow(
                id="w1.a02",
                work_id="w1",
                index=2,
                name="Volume 2 \u2014 La mont\u00e9e",
                chapter_start=3,
                chapter_end=3,
            )
        )
        await session.commit()
        result = await build_epub(session, "w1", tmp_path / "export_arcs")

    with zipfile.ZipFile(result.epub_path) as z:
        nav = z.read(next(n for n in z.namelist() if n.endswith("nav.xhtml"))).decode("utf-8")
    assert "Volume 1 \u2014 Premi\u00e8re partie" in nav
    assert "Volume 2 \u2014 La mont\u00e9e" in nav
    assert "chapter_0001.xhtml#chapter-0001" in nav
    assert "chapter_0003.xhtml#chapter-0003" in nav
    # Nested structure: the chapters follow their section in the nav.
    assert nav.index("Volume 1") < nav.index("chapter_0001.xhtml")
    assert nav.index("Volume 2") < nav.index("chapter_0003.xhtml")
    # Two levels: the arc section contains an ordered list of chapters.
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(nav, "html.parser")
    top = soup.find("nav").find("ol")
    assert top is not None
    items = top.find_all("li", recursive=False)
    volume1 = next(li for li in items if "Volume 1" in li.get_text())
    volume2 = next(li for li in items if "Volume 2" in li.get_text())
    assert volume1.find("ol") is not None and volume2.find("ol") is not None
    assert volume1.find("a", href="chapter_0001.xhtml#chapter-0001") is not None
    assert volume2.find("a", href="chapter_0003.xhtml#chapter-0003") is not None

    with zipfile.ZipFile(result.epub_path) as z:
        names = z.namelist()
        ncx = z.read(next(n for n in names if n.endswith("toc.ncx"))).decode("utf-8")
        assert "chapter_0001.xhtml#chapter-0001" in ncx
        assert "chapter_0003.xhtml#chapter-0003" in ncx
        assert ncx.index("Volume 1") < ncx.index("chapter_0001.xhtml")
        ncx_soup = BeautifulSoup(ncx, "xml")
        outer = ncx_soup.find("navMap").find("navPoint", recursive=False)
        assert outer is not None
        assert outer.find("navPoint") is not None, "le NCX imbrique les chapitres sous l'arc"
        # No duplicate id in an XHTML document (addressable anchors).
        for name in names:
            if not name.endswith(".xhtml"):
                continue
            doc = BeautifulSoup(z.read(name).decode("utf-8"), "html.parser")
            ids = [tag["id"] for tag in doc.find_all(id=True)]
            assert len(ids) == len(set(ids)), name
        # Every navigation link (nav and NCX) resolves its anchor.
        for href in re.findall(r'href="([^"]+)"', nav) + re.findall(r'src="([^"]+)"', ncx):
            if "#" not in href:
                continue
            file_name, fragment = href.split("#", 1)
            member = next(n for n in names if n.endswith(file_name))
            content = z.read(member).decode("utf-8")
            assert f'id="{fragment}"' in content, href


async def test_export_toc_chapters_outside_arcs_stay_top_level(db_setup) -> None:
    """Chapters outside any arc range stay at the first level."""
    from bs4 import BeautifulSoup
    from sqlalchemy import select

    from factory.db.orm import Arc as ArcRow

    tmp_path, factory = db_setup
    async with factory() as session:
        arc = (
            (await session.execute(select(ArcRow).where(ArcRow.work_id == "w1")))
            .scalars()
            .first()
        )
        assert arc is not None
        arc.name = "Arc central"
        arc.chapter_start = 2
        arc.chapter_end = 2
        await session.commit()
        result = await build_epub(session, "w1", tmp_path / "export_missing_arcs")

    with zipfile.ZipFile(result.epub_path) as z:
        nav = z.read(next(n for n in z.namelist() if n.endswith("nav.xhtml"))).decode("utf-8")
    soup = BeautifulSoup(nav, "html.parser")
    top = soup.find("nav").find("ol")
    assert top is not None
    items = top.find_all("li", recursive=False)
    assert len(items) == 4
    assert items[0].find("a", href="chapter_0001.xhtml#chapter-0001") is not None
    assert items[0].find("ol") is None
    assert items[1].find("span", string="Arc central") is not None
    assert items[1].find("ol") is not None
    assert items[2].find("a", href="chapter_0003.xhtml#chapter-0003") is not None
    assert items[2].find("ol") is None
    assert items[3].find("a", href="glossaire.xhtml#glossary") is not None


async def test_export_toc_escapes_special_characters(db_setup) -> None:
    """A hostile arc name is escaped in the nav and the NCX, never interpreted."""
    from bs4 import BeautifulSoup
    from sqlalchemy import select

    from factory.db.orm import Arc as ArcRow

    tmp_path, factory = db_setup
    hostile = 'Volume & <1> "A"'
    async with factory() as session:
        arc = (
            (await session.execute(select(ArcRow).where(ArcRow.work_id == "w1")))
            .scalars()
            .first()
        )
        assert arc is not None
        arc.name = hostile
        await session.commit()
        result = await build_epub(session, "w1", tmp_path / "export_special")

    with zipfile.ZipFile(result.epub_path) as z:
        names = z.namelist()
        nav = z.read(next(n for n in names if n.endswith("nav.xhtml"))).decode("utf-8")
        ncx = z.read(next(n for n in names if n.endswith("toc.ncx"))).decode("utf-8")
    assert "<1>" not in nav and "<1>" not in ncx
    assert "&amp; &lt;1&gt;" in nav and "&amp; &lt;1&gt;" in ncx
    # The displayed text stays exactly the source name, once decoded.
    assert BeautifulSoup(nav, "html.parser").find("span").get_text() == hostile


async def test_export_idempotent(db_setup) -> None:
    """Rebuilding the export is idempotent: same JSONL bytes and same EPUB content."""
    tmp_path, factory = db_setup
    out = tmp_path / "export"
    async with factory() as session:
        first = await build_epub(session, "w1", out)
        first_jsonl = first.jsonl_path.read_bytes()
        first_epub_bytes = first.epub_path.read_bytes()
        first_epub = _epub_members(first.epub_path)
        second = await build_epub(session, "w1", out)
        second_jsonl = second.jsonl_path.read_bytes()
        second_epub_bytes = second.epub_path.read_bytes()
        second_epub = _epub_members(second.epub_path)
    assert first.segment_count == second.segment_count == 8
    assert first.chapter_count == second.chapter_count == 3
    assert second.epub_path.exists() and second.jsonl_path.exists()
    assert first_jsonl == second_jsonl
    assert first_epub_bytes == second_epub_bytes
    assert first_epub == second_epub
    with zipfile.ZipFile(second.epub_path) as z:
        infos = z.infolist()
        assert infos[0].filename == "mimetype"
        assert infos[0].compress_type == zipfile.ZIP_STORED


def _epub_members(path: Path) -> dict[str, bytes]:
    """Content of each EPUB member (ZIP metadata does not count)."""
    with zipfile.ZipFile(path) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


async def test_export_jsonl_only(db_setup) -> None:
    """The CLI can write only the JSONL, with the same content as the full export."""
    from factory.export.epub import build_jsonl

    tmp_path, factory = db_setup
    async with factory() as session:
        full = await build_epub(session, "w1", tmp_path / "full")
        jsonl_path = await build_jsonl(session, "w1", tmp_path / "jsonl")
    assert jsonl_path.name == "w1.jsonl"
    assert not (tmp_path / "jsonl" / "w1.epub").exists()
    assert jsonl_path.read_bytes() == full.jsonl_path.read_bytes()


async def test_cli_export_jsonl_only(db_setup, monkeypatch) -> None:
    """`export --jsonl-only` writes the JSONL without EPUB (full CLI path)."""
    import asyncio

    from typer.testing import CliRunner

    from factory.cli import app

    tmp_path, _factory = db_setup
    settings = _settings(tmp_path).model_copy(
        update={"db_url": f"sqlite+aiosqlite:///{tmp_path / 'test.db'}"}
    )
    monkeypatch.setattr("factory.cli.get_settings", lambda: settings)
    out = tmp_path / "cli_jsonl"
    result = await asyncio.to_thread(
        CliRunner().invoke,
        app,
        ["export", "w1", "--jsonl-only", "--output", str(out)],
    )
    assert result.exit_code == 0, result.output
    assert (out / "w1.jsonl").exists()
    assert not (out / "w1.epub").exists()


async def test_export_lang_follows_work(db_setup) -> None:
    """The language metadata (XHTML lang + DC language) follow work.target_language.

    The miniature work is zh->fr by default; ``target_language`` is switched to ``en``
    without re-ingestion: the export must reflect the new language (not a hardcoded ``fr``).
    """
    tmp_path, factory = db_setup
    async with factory() as session:
        row = await session.get(WorkRow, "w1")
        assert row is not None
        row.target_language = "en"
        await session.commit()
        result = await build_epub(session, "w1", tmp_path / "export_en")

    with zipfile.ZipFile(result.epub_path) as z:
        names = z.namelist()

        def find(suffix: str) -> str:
            return next(n for n in names if n.endswith(suffix))

        ch1 = z.read(find("chapter_0001.xhtml")).decode("utf-8")
        assert 'lang="en"' in ch1
        assert 'xml:lang="en"' in ch1
        opf = z.read(find(".opf")).decode("utf-8")
        assert "<dc:language>en</dc:language>" in opf
        # Source language: BCP-47 of the work (zh-s), not a hardcoded "zh".
        assert "zh-s" in opf


async def test_export_progress_per_chapter(db_setup) -> None:
    """W6 fine: one step per chapter, then glossary and file writing."""
    tmp_path, factory = db_setup
    events: list[dict] = []

    async def collect(event: dict) -> None:
        events.append(event)

    async with factory() as session:
        await build_epub(session, "w1", tmp_path / "export_prog", progress=collect)

    chapters = [e for e in events if e["phase"] == "chapitres"]
    assert [e["current"] for e in chapters] == [0, 1, 2, 3]
    assert all(e["total"] == 3 for e in chapters)
    assert [e["message"] for e in chapters[1:]] == ["chapitre 1", "chapitre 2", "chapitre 3"]
    gloss = [e for e in events if e["phase"] == "glossaire"]
    assert [e["current"] for e in gloss] == [0, 1]
    write = [e for e in events if e["phase"] == "écriture"]
    assert [e["current"] for e in write] == [0, 1]
    assert "segment(s)" in str(write[-1].get("message", ""))


async def test_export_notes_section(db_setup) -> None:
    """E-5: the "Notes" appendix renders the removed paratext, untranslated; absent without the option."""
    from factory.db.orm import ChapterAuthorNote

    tmp_path, factory = db_setup
    async with factory() as session:
        session.add(ChapterAuthorNote(chapter_id="w1.c0001", text="Translator: Ash", cause="rule"))
        session.add(
            ChapterAuthorNote(chapter_id="w1.c0002", text="Fantasy Translations", cause="repeated-header")
        )
        await session.commit()
        result = await build_epub(session, "w1", tmp_path / "export_notes", notes=True)

    with zipfile.ZipFile(result.epub_path) as z:
        names = z.namelist()
        notes_name = next(n for n in names if n.endswith("notes.xhtml"))
        content = z.read(notes_name).decode("utf-8")
        # Notes **as is** (source language), with their chapter and their cause.
        assert "Translator: Ash" in content
        assert "Fantasy Translations" in content
        assert "Chapitre 1" in content and "Chapitre 2" in content
        assert "règle de nettoyage" in content and "en-tête répété" in content
        nav = z.read(next(n for n in names if n.endswith("nav.xhtml"))).decode("utf-8")
        assert "notes.xhtml" in nav

    async with factory() as session:
        plain = await build_epub(session, "w1", tmp_path / "export_plain")
    with zipfile.ZipFile(plain.epub_path) as z:
        assert not any(n.endswith("notes.xhtml") for n in z.namelist())


async def test_export_notes_absent_without_notes(db_setup) -> None:
    """E-5: without a recorded note, the `notes` option adds nothing to the EPUB."""
    tmp_path, factory = db_setup
    async with factory() as session:
        result = await build_epub(session, "w1", tmp_path / "export_none", notes=True)
    with zipfile.ZipFile(result.epub_path) as z:
        assert not any(n.endswith("notes.xhtml") for n in z.namelist())


def test_notes_item_escapes_attribute_context() -> None:
    """E-5: a hostile `source_language` never escapes the attribute context.

    The `lang="..."` of the Notes appendix must escape the quotes - otherwise a
    language code injected at ingestion breaks the attribute of the exported XHTML.
    """
    import ebooklib.epub as epub

    from factory.export.epub import _notes_item
    from factory.models.ir import AuthorNote, Chapter, Segment, SegmentType, Work, source_hash

    hostile = 'x"onfocus="a()'
    segment = Segment(
        id="w1.c0001.p00001",
        chapter_index=1,
        index=0,
        source_text="Texte.",
        source_hash=source_hash("Texte."),
        char_count=6,
        type=SegmentType.NARRATION,
    )
    work = Work(
        id="w1",
        title="Test",
        source_language=hostile,
        target_language="fr",
        chapters=[
            Chapter(
                index=1,
                segments=[segment],
                author_notes=[AuthorNote(chapter_index=1, text="Translator: Ash", cause="rule")],
            )
        ],
    )
    item = _notes_item(
        work, epub.EpubItem(uid="style", file_name="style.css", media_type="text/css", content=b"")
    )
    assert item is not None
    assert f'lang="{hostile}"' not in item.content
    assert 'lang="x&quot;onfocus=&quot;a()"' in item.content
