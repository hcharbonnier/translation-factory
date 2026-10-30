"""Chargeur de corpus parallèle (V-11) : appariement par chapitre, paratexte
configurable, JSONL. Extraits minimaux **synthétiques** uniquement — jamais
`example/` (ignoré par git, œuvre protégée : la CI n'en dépend pas).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from factory.evaluation import parallel_corpus


def _write_epub(
    path: Path,
    chapters: list[tuple[str, str]],
    *,
    language: str = "en",
) -> None:
    """Écrit un EPUB minimal : un document XHTML par chapitre, nav et ncx inclus."""
    from ebooklib import epub

    book = epub.EpubBook()
    book.set_identifier(path.stem)
    book.set_title("Test Book")
    book.set_language(language)
    items: list[Any] = []
    for i, (title, body) in enumerate(chapters, start=1):
        item = epub.EpubHtml(title=title, file_name=f"chap_{i:04d}.xhtml", lang=language)
        item.content = f"<html><body><h1>{title}</h1>{body}</body></html>"
        book.add_item(item)
        items.append(item)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = items
    book.toc = items
    epub.write_epub(str(path), book, {})


def _zh_epub(path: Path) -> None:
    _write_epub(
        path,
        [
            (
                "第一章 醒来",
                "<p>他睁开眼睛。</p><p>翻译：某人</p>",
            ),
            (
                "第二章 入城",
                "<p>他来到铁锈湖。</p>",
            ),
        ],
        language="zh",
    )


def _en_epub(path: Path) -> None:
    _write_epub(
        path,
        [
            (
                "Chapter 1",
                "<p>He opened his eyes.</p><p>Translator: Someone</p>",
            ),
            (
                "Chapter 2",
                "<p>He came to Lake Rusty.</p>",
            ),
        ],
        language="en",
    )


def test_load_parallel_pairs_by_chapter_and_strips_default_credits(tmp_path: Path) -> None:
    """Appariement par index de chapitre ; le paratexte de crédits (zh et en)
    est retiré du décompte — il n'est pas du récit."""
    zh_path = tmp_path / "zh.epub"
    en_path = tmp_path / "en.epub"
    _zh_epub(zh_path)
    _en_epub(en_path)

    rows = parallel_corpus.load_parallel(zh_path, en_path)

    assert [row["chapter"] for row in rows] == [1, 2]
    first = rows[0]
    # Chapitre 1 : le corps seul compte — « 翻译：某人 » et « Translator:
    # Someone » sont retirés du texte comme du décompte de paragraphes.
    assert first["source_chars"] == len("他睁开眼睛。")
    assert first["target_chars"] == len("He opened his eyes.")
    assert first["source_paragraphs"] == 1
    assert first["target_paragraphs"] == 1
    assert first["source_language"] == "zh-s"
    assert first["target_language"] == "en"
    second = rows[1]
    assert second["source_chars"] == len("他来到铁锈湖。")
    assert second["source_paragraphs"] == 1


def test_load_parallel_ignores_unpaired_chapters(tmp_path: Path) -> None:
    """La clé d'appariement est l'index de chapitre : un chapitre sans
    pendant de l'autre côté est ignoré, l'ordre d'arrivée n'y peut rien."""
    zh_path = tmp_path / "zh.epub"
    en_path = tmp_path / "en.epub"
    _write_epub(
        zh_path,
        [("第一章 醒来", "<p>他睁开眼睛。</p>"), ("第二章 入城", "<p>他走了。</p>")],
        language="zh",
    )
    _write_epub(
        en_path,
        [
            ("Chapter 1", "<p>He opened his eyes.</p>"),
            ("Chapter 2", "<p>He left.</p>"),
            ("Chapter 3", "<p>Extra.</p>"),
        ],
    )

    rows = parallel_corpus.load_parallel(zh_path, en_path)

    assert [row["chapter"] for row in rows] == [1, 2]


def test_parallel_chapter_texts_returns_real_texts(tmp_path: Path) -> None:
    """V-13 : le banc `copy-of-source` fait tourner les contrôles réels —
    il lui faut le **contenu** des chapitres appariés, pas les compteurs."""
    zh_path = tmp_path / "zh.epub"
    en_path = tmp_path / "en.epub"
    _zh_epub(zh_path)
    _en_epub(en_path)

    rows = parallel_corpus.parallel_chapter_texts(zh_path, en_path)

    assert [index for index, _src, _tgt, _lang in rows] == [1, 2]
    index, source, target, language = rows[0]
    assert index == 1
    assert source == "他睁开眼睛。", "paratexte « 翻译：某人 » retiré du texte"
    assert target == "He opened his eyes.", "paratexte « Translator: Someone » retiré"
    assert language == "en", "langue cible résolue par le parseur"


def test_credit_patterns_are_configurable_not_hardcoded(tmp_path: Path) -> None:
    """Le paratexte est configurable : un générique maison (« Fancy Credits »)
    n'est retiré que si l'opérateur passe le motif — jamais par magie."""
    zh_path = tmp_path / "zh.epub"
    en_path = tmp_path / "en.epub"
    body = "<p>他睁开眼睛。</p><p>Fancy Credits Line</p>"
    _write_epub(zh_path, [("第一章 醒来", body)], language="zh")
    _write_epub(en_path, [("Chapter 1", "<p>He opened his eyes.</p>")])

    rows_default = parallel_corpus.load_parallel(zh_path, en_path)
    assert rows_default[0]["source_chars"] == len("他睁开眼睛。") + len("Fancy Credits Line")

    custom = (re.compile(r"^fancy credits", re.IGNORECASE),)
    rows_custom = parallel_corpus.load_parallel(zh_path, en_path, credit_patterns=custom)
    assert rows_custom[0]["source_chars"] == len("他睁开眼睛。")


def test_write_jsonl_roundtrip(tmp_path: Path) -> None:
    """Le JSONL est la sortie documentée de V-11 — lisible ligne à ligne."""
    rows = [
        {
            "chapter": 1,
            "source_chars": 10,
            "target_chars": 20,
            "source_paragraphs": 1,
            "target_paragraphs": 2,
            "source_language": "zh-s",
            "target_language": "en",
        }
    ]
    path = tmp_path / "out" / "parallel.jsonl"
    written = parallel_corpus.write_jsonl(rows, path)

    assert written == 1
    lines = path.read_text(encoding="utf-8").strip().split("\n")
    assert len(lines) == 1
    assert json.loads(lines[0]) == rows[0]
