"""Parser TXT / EPUB → texte brut structuré en chapitres (avant nettoyage).

La découpage en chapitres repose sur les titres `第N章/节/回/卷` (numéros arabes ou
chinois). Pour l'EPUB, le balisage inline `<i>`, `<b>`, `<br/>` est préservé sous forme
de jetons ; le sommaire (TOC) est utilisé s'il existe.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

_CHAPTER_TITLE_RE = re.compile(
    r"^\s*(第\s*([0-9一二三四五六七八九十百千零两〇]+)\s*[章节回卷]\s*(.+?)?)\s*$"
)

_CN_DIGITS: dict[str, int] = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
_CN_UNITS: dict[str, int] = {"十": 10, "百": 100, "千": 1000}


def chinese_to_int(value: str) -> int | None:
    """Convertit un numéro de chapitre arabe ou chinois en entier (None si illisible)."""
    value = value.strip()
    if not value:
        return None
    if value.isdigit():
        return int(value)
    total = 0
    current = 0
    for ch in value:
        if ch in _CN_DIGITS:
            current = _CN_DIGITS[ch]
        elif ch in _CN_UNITS:
            unit = _CN_UNITS[ch]
            if current == 0:
                current = 1
            total += current * unit
            current = 0
        else:
            return None
    return total + current


@dataclass
class RawChapter:
    index: int
    title: str | None
    text: str


@dataclass
class ParsedWork:
    title: str
    author: str | None
    chapters: list[RawChapter] = field(default_factory=list)


def parse_text(raw: str, title: str | None = None) -> ParsedWork:
    """Découpe un texte brut en chapitres.

    Les numéros de chapitre doivent être consécutifs ; les anomalies (trous, doublons)
    sont détectées en aval par `report.build_report`.
    """
    chapters: list[RawChapter] = []
    current_index: int | None = None
    current_title: str | None = None
    current_lines: list[str] = []

    def flush() -> None:
        nonlocal current_index, current_title, current_lines
        if current_index is not None:
            chapters.append(
                RawChapter(
                    index=current_index,
                    title=current_title,
                    text="\n".join(current_lines).strip(),
                )
            )
        current_lines = []

    for line in raw.split("\n"):
        match = _CHAPTER_TITLE_RE.match(line)
        if match:
            flush()
            number = chinese_to_int(match.group(2))
            if number is None:
                continue
            current_index = number
            rest = (match.group(3) or "").strip()
            current_title = rest or None
        elif current_index is not None:
            current_lines.append(line)
    flush()

    work_title = title
    if work_title is None and chapters:
        work_title = chapters[0].title or "Sans titre"
    return ParsedWork(title=work_title or "Sans titre", author=None, chapters=chapters)


def parse_epub(path: str) -> ParsedWork:
    """Parse un EPUB : sommaire si présent, sinon découpage par titres de chapitre."""
    from ebooklib import epub

    book = epub.read_epub(path)
    title = book.get_metadata("DC", "title")
    work_title = title[0][0] if title else "Sans titre"
    author_meta = book.get_metadata("DC", "creator")
    author = author_meta[0][0] if author_meta else None

    items = list(book.get_items_of_type("epub"))
    if not items:
        return ParsedWork(title=work_title, author=author)

    # Ordre : TOC si présent, sinon ordre du livre.
    try:
        toc = book.toc
        ordered = _order_by_toc(book, toc) if toc else items
    except Exception:
        ordered = items

    chapters: list[RawChapter] = []
    for item in ordered:
        html = item.get_content().decode("utf-8", errors="replace")
        text = _html_to_tokens(html)
        chapters.extend(_split_block_into_chapters(text))

    return ParsedWork(title=work_title, author=author, chapters=chapters)


def _order_by_toc(book: Any, toc: Any) -> list[Any]:
    from ebooklib import EpubItem

    by_id = {item.get_id(): item for item in book.get_items_of_type("epub")}
    ordered: list[Any] = []
    for entry in toc:
        item = by_id.get(entry[2])
        if item is not None and isinstance(item, EpubItem):
            ordered.append(item)
    return ordered


def _split_block_into_chapters(text: str) -> list[RawChapter]:
    chapters: list[RawChapter] = []
    current_index: int | None = None
    current_title: str | None = None
    current_lines: list[str] = []

    def flush() -> None:
        nonlocal current_index, current_title, current_lines
        if current_index is not None:
            chapters.append(
                RawChapter(
                    index=current_index,
                    title=current_title,
                    text="\n".join(current_lines).strip(),
                )
            )
        current_lines = []

    for line in text.split("\n"):
        match = _CHAPTER_TITLE_RE.match(line)
        if match:
            flush()
            number = chinese_to_int(match.group(2))
            if number is None:
                continue
            current_index = number
            rest = (match.group(3) or "").strip()
            current_title = rest or None
        elif current_index is not None:
            current_lines.append(line)
    flush()
    return chapters

def _html_to_tokens(html: str) -> str:
    """Convertit le HTML d'un EPUB en texte avec jetons inline `<i>`, `<b>`, `<br/>`."""
    import html as html_lib

    def _replace_open(m: re.Match[str]) -> str:
        tag = m.group(1).lower()
        if tag in ("i", "em"):
            return "<i>"
        if tag in ("b", "strong"):
            return "<b>"
        if tag == "br":
            return "<br/>\n"
        return ""

    def _replace_close(m: re.Match[str]) -> str:
        tag = m.group(1).lower()
        if tag in ("i", "em"):
            return "</i>"
        if tag in ("b", "strong"):
            return "</b>"
        return ""

    def _replace_block(m: re.Match[str]) -> str:
        return "\n"

    text = re.sub(r"<(i|em|b|strong)\b[^>]*>", _replace_open, html, flags=re.IGNORECASE)
    text = re.sub(r"</(i|em|b|strong)\s*>", _replace_close, text, flags=re.IGNORECASE)
    text = re.sub(r"<br\s*/?\s*>", "<br/>\n", text, flags=re.IGNORECASE)
    text = re.sub(
        r"</?(p|div|h[1-6]|section|blockquote)\b[^>]*>", _replace_block, text, flags=re.IGNORECASE
    )
    text = re.sub(r"<[^>]+>", "", text)
    text = html_lib.unescape(text)
    return text
