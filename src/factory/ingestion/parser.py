"""Parser TXT / EPUB → texte brut structuré en chapitres (avant nettoyage).

Le découpage en chapitres repose sur les patterns de titre de chapitre du profil de
langue (``languages.ChapterRule``) : chinois ``第N章/节/回/卷`` (numéros arabes ou
chinois), latins ``Chapter N`` / ``Chapitre N`` (numéros arabes). Pour l'EPUB, le
balisage inline ``<i>``, ``<b>``, ``<br/>`` est préservé sous forme de jetons ; le
sommaire (TOC) est utilisé s'il existe, le découpage par titre étant le repli.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from factory.ingestion.normalizer import detect_language
from factory.languages import LanguageProfile, chinese_to_int, get_profile  # noqa: F401  (re-export)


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


def _match_chapter_title(line: str, profile: LanguageProfile) -> tuple[int, str | None] | None:
    """Retourne (numéro, titre) si la ligne est un titre de chapitre du profil."""
    for rule in profile.chapter_rules:
        match = rule.pattern.match(line)
        if not match:
            continue
        number = rule.parse_number(match.group(1))
        if number is None:
            continue
        title = (match.group(2) or "").strip()
        return number, (title or None)
    return None


def _split_lines_into_chapters(text: str, profile: LanguageProfile) -> list[RawChapter]:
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
        matched = _match_chapter_title(line, profile)
        if matched is not None:
            flush()
            current_index, current_title = matched
        elif current_index is not None:
            current_lines.append(line)
    flush()
    return chapters


def parse_text(raw: str, title: str | None = None, language: str | None = None) -> ParsedWork:
    """Découpe un texte brut en chapitres selon le profil de langue.

    Les numéros de chapitre doivent être consécutifs ; les anomalies (trous, doublons)
    sont détectées en aval par ``report.build_report``. Si ``language`` est absent, il
    est détecté par script.
    """
    profile = get_profile(language if language is not None else detect_language(raw))
    chapters = _split_lines_into_chapters(raw, profile)

    work_title = title
    if work_title is None and chapters:
        work_title = chapters[0].title or "Sans titre"
    return ParsedWork(title=work_title or "Sans titre", author=None, chapters=chapters)


def parse_epub(path: str, language: str | None = None) -> ParsedWork:
    """Parse un EPUB : sommaire si présent, sinon découpage par titres de chapitre.

    La langue est détectée sur l'ensemble du texte (sauf si ``language`` est fourni)
    avant le découpage par titre (repli).
    """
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

    block_texts = [
        _html_to_tokens(item.get_content().decode("utf-8", errors="replace")) for item in ordered
    ]
    if language is None:
        language = detect_language("\n".join(block_texts))
    profile = get_profile(language)

    chapters: list[RawChapter] = []
    for text in block_texts:
        chapters.extend(_split_lines_into_chapters(text, profile))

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


def _html_to_tokens(html: str) -> str:
    """Convertit le HTML d'un EPUB en texte avec jetons inline ``<i>``, ``<b>``, ``<br/>``."""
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
