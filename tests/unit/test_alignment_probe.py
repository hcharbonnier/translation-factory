"""Read-only inter-version alignment probe (V13): coverage, degradation, wiring."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factory.cli import app
from factory.evaluation import alignment, alignment_probe


def _write_epub(
    path: Path,
    chapters: list[tuple[str, str]],
    *,
    language: str = "en",
) -> None:
    """Minimal EPUB: one XHTML document per chapter, nav and ncx included."""
    from ebooklib import epub

    book = epub.EpubBook()
    book.set_identifier(path.stem)
    book.set_title("Alignment Probe Book")
    book.set_language(language)
    items: list[Any] = []
    for index, (title, body) in enumerate(chapters, start=1):
        item = epub.EpubHtml(
            title=title, file_name=f"chap_{index:04d}.xhtml", lang=language
        )
        item.content = f"<html><body><h1>{title}</h1>{body}</body></html>"
        book.add_item(item)
        items.append(item)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = items
    book.toc = items
    epub.write_epub(str(path), book, {})


def _aligned_epubs(tmp_path: Path) -> tuple[Path, Path]:
    source = tmp_path / "source.epub"
    target = tmp_path / "target.epub"
    _write_epub(
        source,
        [
            ("Chapitre 1", "<p>aaaaaaaaaa</p><p>bbbbbbbbbb</p>"),
            ("Chapitre 2", "<p>cccccccccc</p><p>dddddddddd</p>"),
            ("Chapitre 3", "<p>eeeeeeeeeeeeeeeeeeee</p>"),
        ],
        language="en",
    )
    _write_epub(
        target,
        [
            ("Chapter 1", "<p>aaaaaaaaaa</p><p>bbbbbbbbbb</p>"),
            ("Chapter 2", "<p>ccccccccccdddddddddd</p>"),
            ("Chapter 3", "<p>eeeeeeeeee</p><p>ffffffffff</p>"),
        ],
        language="en",
    )
    return source, target


def _degraded_epubs(tmp_path: Path) -> tuple[Path, Path]:
    source = tmp_path / "source.epub"
    target = tmp_path / "target.epub"
    _write_epub(
        source,
        [
            ("Chapitre 1", "<p>aaaaaaaaaa</p>"),
            ("Chapitre 2", "<p>gggggggggg</p>"),
        ],
        language="en",
    )
    _write_epub(
        target,
        [
            ("Chapter 1", "<p>aaaaaaaaaa</p>"),
            # Paratext-only body: stripped to an empty target, never a crash.
            ("Chapter 2", "<p>Translator: Someone</p>"),
        ],
        language="en",
    )
    return source, target


def test_align_chapters_reports_coverage_and_kinds(tmp_path: Path) -> None:
    from factory.evaluation.parallel_corpus import parallel_chapter_texts

    source, target = _aligned_epubs(tmp_path)
    rows = [
        (index, source_text, target_text)
        for index, source_text, target_text, _language in parallel_chapter_texts(
            source, target
        )
    ]

    chapters = alignment_probe.align_chapters(rows)

    assert [item.chapter for item in chapters] == [1, 2, 3]
    assert all(item.degraded is False for item in chapters)
    assert sum(item.aligned_source for item in chapters) == 5
    assert sum(item.aligned_target for item in chapters) == 5
    assert chapters[1].kind_counts == {"2-1": 1}
    assert chapters[2].kind_counts == {"1-2": 1}
    assert sum(item.monotonicity_violations for item in chapters) == 0


def test_probe_alignment_is_ok_when_every_chapter_is_covered(tmp_path: Path) -> None:
    from factory.evaluation.parallel_corpus import parallel_chapter_texts

    source, target = _aligned_epubs(tmp_path)
    rows = [
        (index, source_text, target_text)
        for index, source_text, target_text, _language in parallel_chapter_texts(
            source, target
        )
    ]

    result = alignment_probe.probe_alignment(rows)

    assert result.name == "alignment_coverage"
    assert result.verdict == "ok"
    assert result.value == 1.0
    assert result.n == 3
    assert result.detail["alignment_rate"] == 1.0
    assert result.detail["target_coverage"] == 1.0
    assert result.detail["non_1_1_groups"] == 2
    assert result.detail["monotonicity_violations"] == 0
    assert result.detail["degraded"] == []


def test_probe_alignment_degrades_explicitly_on_empty_target(tmp_path: Path) -> None:
    from factory.evaluation.parallel_corpus import parallel_chapter_texts

    source, target = _degraded_epubs(tmp_path)
    rows = [
        (index, source_text, target_text)
        for index, source_text, target_text, _language in parallel_chapter_texts(
            source, target
        )
    ]

    result = alignment_probe.probe_alignment(rows)

    assert result.verdict == "alert"
    assert result.n == 2
    assert result.detail["alignment_rate"] == 0.5
    assert result.detail["target_coverage"] == 1.0
    degraded = result.detail["degraded"]
    assert isinstance(degraded, list) and len(degraded) == 1
    assert degraded[0]["chapter"] == 2
    assert "traduction vide" in degraded[0]["reason"]


def test_probe_alignment_is_deterministic(tmp_path: Path) -> None:
    from factory.evaluation.parallel_corpus import parallel_chapter_texts

    source, target = _aligned_epubs(tmp_path)
    rows = [
        (index, source_text, target_text)
        for index, source_text, target_text, _language in parallel_chapter_texts(
            source, target
        )
    ]

    first = alignment_probe.probe_alignment(rows).to_dict()
    second = alignment_probe.probe_alignment(list(reversed(rows))).to_dict()

    assert first == second


def test_probe_alignment_skipped_without_chapters() -> None:
    result = alignment_probe.probe_alignment([])

    assert result.verdict == "skipped"
    assert result.value is None
    assert result.n == 0


def test_probe_alignment_rejects_invalid_bounds() -> None:
    with pytest.raises(ValueError, match="min_coverage"):
        alignment_probe.probe_alignment([], min_coverage=1.5)
    with pytest.raises(ValueError, match="max_merge"):
        alignment_probe.probe_alignment([], max_merge=0)


def test_alignment_modules_do_not_import_translation_or_llm_layers() -> None:
    """The probe cannot change a cache key or a translation hash by construction."""
    forbidden = ("factory.translation", "factory.llm", "factory.db", "factory.config")
    for module in (alignment, alignment_probe):
        tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
        imported: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                imported.append(node.module)
        for name in imported:
            assert not name.startswith(forbidden), f"{module.__name__} imports {name}"


def test_cli_alignment_coverage_writes_a_report(tmp_path: Path) -> None:
    source, target = _aligned_epubs(tmp_path)
    artifacts = tmp_path / "artifacts"

    outcome = CliRunner().invoke(
        app,
        [
            "probe",
            "alignment-coverage",
            str(source),
            str(target),
            "--work",
            "demo",
            "--artifacts-dir",
            str(artifacts),
        ],
    )

    assert outcome.exit_code == 0, outcome.output
    files = list((artifacts / "probes" / "demo").glob("*.json"))
    assert len(files) == 1
    report = json.loads(files[0].read_text(encoding="utf-8"))
    assert report["result"]["name"] == "alignment_coverage"
    assert report["result"]["verdict"] == "ok"
    assert report["parameters"]["min_coverage"] == 1.0
