"""Parallel corpus (V-11): chapter pairing of two EPUBs.

Reuses ``ingestion.parser.parse_epub`` - no second parser. The credit paratext
of fan translations ("Translator: ...", "翻译：...") is removed in a
**configurable** way (patterns as parameters, never a single hard-coded
formulation). Pairing is done by **chapter index** resolved by the parser -
never by file arrival order; a chapter without a counterpart on the other side
is ignored (the line count makes it visible). The output is a JSONL
``{chapter, source_chars, target_chars, source_paragraphs, target_paragraphs}``
- everything the ``ratio_calibration`` probe (V-7) needs at chapter level,
**without an aligner** (V-12 deferred: the decision is made on this data, not
before).

Rights (validation plan section 3.6): the ``example/`` corpus is a protected
work - **local** measurement, never published or sent to a third party; the
folder is git-ignored, so **no test depends on it** (CI only uses minimal
synthetic excerpts, versioned).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from factory.ingestion.parser import parse_epub

#: Credit paratext removed by default: a fan-translation credit line (chapter
#: header). Configurable via ``load_parallel(..., credit_patterns=...)`` - any
#: tuple of compiled patterns; a line is removed if one of them matches it
#: **entirely**.
DEFAULT_CREDIT_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"^translator\s*[:：]",
        r"^translation\s+by\b",
        r"^translated\s+by\b",
        r"^editor\s*[:：]",
        r"^edited\s+by\b",
        r"^proofread(er)?\b",
        r"^翻译\s*[:：]",
        r"^译者\s*[:：]",
        r"^译\s*[:：]",
        r"^校对\s*[:：]",
        r"^扫描\s*[:：]",
        r"^来源\s*[:：]",
    )
)


def strip_paratext(
    text: str, patterns: tuple[re.Pattern[str], ...] = DEFAULT_CREDIT_PATTERNS
) -> str:
    """Remove the credit lines (paratext) from a chapter text.

    Paratext is not narrative: counted in characters, it would skew the length
    ratio measured by the probe (H5).
    """
    kept = [
        line
        for line in text.split("\n")
        if not any(pattern.match(line.strip()) for pattern in patterns)
    ]
    return "\n".join(kept)


def _stats(text: str) -> tuple[int, int]:
    """(characters, non-empty paragraphs) of the cleaned text."""
    paragraphs = [line for line in text.split("\n") if line.strip()]
    return sum(len(line) for line in paragraphs), len(paragraphs)


def load_parallel(
    source_path: str | Path,
    target_path: str | Path,
    *,
    target_language: str | None = None,
    credit_patterns: tuple[re.Pattern[str], ...] = DEFAULT_CREDIT_PATTERNS,
) -> list[dict[str, Any]]:
    """Pair two EPUBs by chapter index and produce the JSONL rows.

    ``target_language``: language of the target EPUB if its metadata does not
    resolve it (a fan-translation EPUB rarely carries it) - ``None`` lets the
    parser decide (declaration verified by the real script). Each row carries the
    resolved languages: the probe groups the ratios by script family and a
    verdict on one pair does not extend to the others (section 8).
    """
    source = parse_epub(str(source_path))
    target = parse_epub(str(target_path), language=target_language)
    target_chapters = {chapter.index: chapter for chapter in target.chapters}
    rows: list[dict[str, Any]] = []
    for chapter in source.chapters:
        other = target_chapters.get(chapter.index)
        if other is None:
            continue
        source_chars, source_paragraphs = _stats(
            strip_paratext(chapter.text, credit_patterns)
        )
        target_chars, target_paragraphs = _stats(
            strip_paratext(other.text, credit_patterns)
        )
        rows.append(
            {
                "chapter": chapter.index,
                "source_chars": source_chars,
                "target_chars": target_chars,
                "source_paragraphs": source_paragraphs,
                "target_paragraphs": target_paragraphs,
                "source_language": source.language or "",
                "target_language": target.language or "",
            }
        )
    return rows


def parallel_chapter_texts(
    source_path: str | Path,
    target_path: str | Path,
    *,
    target_language: str | None = None,
    credit_patterns: tuple[re.Pattern[str], ...] = DEFAULT_CREDIT_PATTERNS,
) -> list[tuple[int, str, str, str]]:
    """Real texts of the paired chapters - the V-13 bench needs them.

    Unlike ``load_parallel`` (counters for the ratio probe), the
    ``copy-of-source`` bench runs the **real checks** on the texts: it needs the
    content, not the lengths. Same pairing by chapter index, same paratext
    removal; returns ``(index, source_text, target_text, resolved target
    language)``.
    """
    source = parse_epub(str(source_path))
    target = parse_epub(str(target_path), language=target_language)
    resolved_target = target.language or target_language or ""
    target_chapters = {chapter.index: chapter for chapter in target.chapters}
    rows: list[tuple[int, str, str, str]] = []
    for chapter in source.chapters:
        other = target_chapters.get(chapter.index)
        if other is None:
            continue
        rows.append(
            (
                chapter.index,
                strip_paratext(chapter.text, credit_patterns),
                strip_paratext(other.text, credit_patterns),
                resolved_target,
            )
        )
    return rows


def write_jsonl(rows: list[dict[str, Any]], path: str | Path) -> int:
    """Write the rows (one per paired chapter); return the number written."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return len(rows)
