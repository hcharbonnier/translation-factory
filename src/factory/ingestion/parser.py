"""TXT / EPUB parser -> raw text structured into chapters (before cleaning).

Chapter splitting relies on the language profile's chapter title patterns
(``languages.ChapterRule``): Chinese chapter/section/volume markers (Arabic numbers -
including full-width - or Chinese), Latin ``Chapter N`` / ``Chapitre N`` ...
(Arabic or Roman numbers). Two fallbacks guarantee that a text always produces
at least one chapter (TXT ingestion plan): the script-agnostic title heuristic
(``heuristic_chapters``: short isolated lines, monotonic numbers,
known titles like Prologue) then the single fallback chapter. The
text before the first title (preamble) is kept, never dropped. For EPUB, the
container (ZIP, OPF, metadata) is delegated to ``ebooklib``; the XHTML documents
are ordered by the spine (canonical EPUB reading order), failing that by the
TOC, failing that by the manifest. The navigation document (nav/ncx) is excluded:
its "Chapter N" entries would create duplicate empty chapters. The content of
each document is converted to text by ``_html_to_tokens`` (BeautifulSoup,
lxml backend): only the inline markup ``<i>``, ``<b>``, ``<br/>`` is kept
as tokens, balanced line by line (segmenter requirement).

The source language of an EPUB comes from its ``DC:language`` declaration (guaranteed
by comparison to the actual script of the text, see ``_epub_language``), failing that from
script detection. The resolved language is exposed on ``ParsedWork.language``:
the pipeline consumes it without re-detecting (a script re-detection on the chapter
text would bypass the parser guard). Adjacent fragments of the
same number (chapter split into several files, a common Calibre EPUB artifact)
are merged (``_merge_adjacent_split_chapters``): the fatal duplicate of
``report.build_report`` only triggers for non-adjacent duplicates.
"""

from __future__ import annotations

import posixpath
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote

from bs4 import (
    BeautifulSoup,
    CData,
    Comment,
    Declaration,
    Doctype,
    ProcessingInstruction,
    Tag,
)
from bs4.element import NavigableString

from factory.ingestion.chapter_rules import (
    TITLE_LEAD_SEPARATORS,
    compile_chapter_regex,
    heading_number,
    is_heading_line,
    is_volume_name,
    title_start_ok,
)
from factory.ingestion.normalizer import detect_language
from factory.languages import (
    ChapterRule,
    LanguageProfile,
    chinese_to_int,  # noqa: F401  (re-export)
    detect_source_language,
    detect_zh_variant,
    get_profile,
    normalize_language_code,
    parse_chapter_number,
    script_counts,
)


@dataclass
class RawChapter:
    index: int
    title: str | None
    text: str
    # Volume opened by this chapter (marker of the `volume_rules` layer seen
    # before its title): None = no marker; "" = marker without title.
    # Serves as arc boundary, never as numbering.
    volume_title: str | None = None


@dataclass
class ParsedWork:
    title: str
    author: str | None
    chapters: list[RawChapter] = field(default_factory=list)
    # Source language resolved by the parser (script detection for TXT,
    # EPUB metadata + guard, or explicit parameter). The pipeline
    # consumes it as is instead of re-detecting downstream.
    language: str | None = None
    # Possible fallback splitting mode (provenance / diagnostic):
    # "heuristic-headings" (heuristic titles, sequential indexes) or
    # "single-chapter" (whole text in a single chapter). None = profile
    # title patterns.
    fallback: str | None = None
    # Chapter indexes renumbered sequentially (fallback paths).
    renumbered: bool = False


# Title heuristic (script-agnostic fallback, E2.2): the detection primitives
# (number, title line, candidate extraction) live in
# `chapter_rules`, shared with E8 validation.
_MIN_PROSE_BLOCK_CHARS = 60


def _normalize_newlines(text: str) -> str:
    """Unify CRLF/CR into LF before any splitting.

    Splitting is done line by line on ``\\n``: a CR-only file (old
    Mac) produced only one line, hence a single chapter; in CRLF, the
    ``\\r`` stayed glued to the inner lines. The normalization is
    deterministic and applies to all paths (rules, heuristic,
    single chapter), before any title extraction.
    """
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _effective_rules(
    profile: LanguageProfile, chapter_regex: str | None
) -> tuple[ChapterRule, ...]:
    if chapter_regex is None:
        return profile.chapter_rules
    return (ChapterRule(compile_chapter_regex(chapter_regex), parse_chapter_number),)


def _match_chapter_title(line: str, rules: tuple[ChapterRule, ...]) -> tuple[int, str | None] | None:
    """Return (number, title) if the line is a chapter title of the rules."""
    for rule in rules:
        match = rule.pattern.match(line)
        if not match:
            continue
        raw_number = match.group(1)
        number = rule.parse_number(raw_number) if raw_number else None
        if number is None:
            continue
        groups = match.groups()
        title = ((groups[1] if len(groups) > 1 else "") or "").strip()
        probe = title or line[match.end() :].strip()
        if not title_start_ok(probe):
            continue  # sentence quoting a title, not a title
        return number, (title or None)
    return None


def _split_lines_into_chapters(
    text: str,
    rules: tuple[ChapterRule, ...],
    volume_rules: tuple[ChapterRule, ...] = (),
) -> tuple[list[RawChapter], list[str]]:
    """Split by chapter titles; return (chapters, preamble).

    The preamble (lines before the first title) is returned separately: the caller
    keeps it (prefixed to the first chapter) instead of silently dropping it
    (E4). A text with no title produces no chapter - the fallbacks are
    the responsibility of ``parse_text``. The volume headers (``volume_rules``)
    never create a chapter: placed like a title (isolated line), they
    open the **next chapter** (``volume_title``, arc boundary) only
    if they precede it with no text between the two - an end-of-volume note or
    an announcement remains text (non-loss) and names nothing.
    """
    chapters: list[RawChapter] = []
    preamble: list[str] = []
    current_index: int | None = None
    current_title: str | None = None
    current_volume: str | None = None
    current_lines: list[str] = []
    pending_volume: str | None = None
    has_pending_volume = False
    prose_since_volume = False

    text = _normalize_newlines(text)

    def flush() -> None:
        nonlocal current_index, current_title, current_volume, current_lines
        if current_index is not None:
            chapters.append(
                RawChapter(
                    index=current_index,
                    title=current_title,
                    text="\n".join(current_lines).strip(),
                    volume_title=current_volume,
                )
            )
        current_lines = []

    for line in text.split("\n"):
        matched = _match_chapter_title(line, rules)
        if matched is not None:
            flush()
            current_index, current_title = matched
            current_volume = pending_volume if (has_pending_volume and not prose_since_volume) else None
            pending_volume = None
            has_pending_volume = False
            prose_since_volume = False
            continue
        volume = _match_chapter_title(line, volume_rules) if volume_rules else None
        # Content plausibility of a title line (end-of-sentence
        # punctuation, TOC, separators, length): "Part 2 of him wanted to
        # leave." is a body sentence, not a heading. The structural proof
        # ("isolated line") is carried by adjacency to the title below, not by
        # the immediate neighbors - a heading may follow the body without a blank line.
        if volume is not None and is_heading_line(line, prev_blank=True, next_nonblank=True):
            # Arc name: a plausible title, otherwise none (short end markers
            # are volume notes, not names).
            title = volume[1] or ""
            pending_volume = title.strip(TITLE_LEAD_SEPARATORS) if is_volume_name(title) else ""
            has_pending_volume = True
            prose_since_volume = False
        elif has_pending_volume and line.strip():
            prose_since_volume = True
        if current_index is not None:
            current_lines.append(line)
        else:
            preamble.append(line)
    flush()
    return chapters, preamble


def _prepend_preamble(chapter: RawChapter, preamble: list[str]) -> None:
    """Prefix the preamble to the text of the first chapter (no loss, E4)."""
    kept = [line for line in preamble if line.strip()]
    if not kept:
        return
    parts = kept + ([chapter.text] if chapter.text else [])
    chapter.text = "\n".join(parts).strip()


def heuristic_chapters(
    text: str, profile: LanguageProfile
) -> tuple[list[RawChapter], bool] | None:
    """Script-agnostic fallback: titles = short isolated lines (E2.2).

    Two modes:
    - **numbered / known titles**: at least one candidate carries a number (or
      matches a non-numbered title of the profile, e.g. "Prologue"); the declared
      numbers must be strictly increasing - otherwise rejected, the "single
      chapter" fallback applies. Chapters are indexed sequentially
      (1..N), the declared number remains visible in the title.
    - **non-numbered**: no structured candidate; short isolated lines
      (>= 2) whose each following prose block is >= 60 characters.

    Return (chapters, renumbered) or None if the splitting is rejected.
    """
    text = _normalize_newlines(text)
    lines = text.split("\n")
    structured: list[tuple[int, int | None]] = []
    generic: list[int] = []
    for i, line in enumerate(lines):
        stripped = line.strip()
        prev_blank = i == 0 or not lines[i - 1].strip()
        next_nonblank = i + 1 < len(lines) and bool(lines[i + 1].strip())
        if not is_heading_line(line, prev_blank, next_nonblank):
            continue
        number = heading_number(stripped)
        front = any(p.match(stripped) for p in profile.front_rules)
        if number is not None or front:
            structured.append((i, number))
        else:
            generic.append(i)

    if structured:
        numbers = [n for _, n in structured if n is not None]
        if not all(b > a for a, b in zip(numbers, numbers[1:], strict=False)):
            return None
        chosen = structured
    else:
        if len(generic) < 2:
            return None
        bounds_check = generic + [len(lines)]
        for k, start in enumerate(generic):
            body = "\n".join(lines[start + 1 : bounds_check[k + 1]])
            if len(body.strip()) < _MIN_PROSE_BLOCK_CHARS:
                return None
        chosen = [(i, None) for i in generic]

    chapters: list[RawChapter] = []
    bounds = [i for i, _ in chosen] + [len(lines)]
    renumbered = False
    for k, (line_index, declared) in enumerate(chosen):
        body_lines = lines[bounds[k] + 1 : bounds[k + 1]]
        if k == 0:
            body_lines = lines[:bounds[0]] + body_lines
        title = lines[line_index].strip()
        chapters.append(
            RawChapter(index=k + 1, title=title, text="\n".join(body_lines).strip())
        )
        if declared is not None and declared != k + 1:
            renumbered = True
    return chapters, renumbered


def parse_text(
    raw: str,
    title: str | None = None,
    language: str | None = None,
    chapter_regex: str | None = None,
) -> ParsedWork:
    """Split raw text into chapters - **never 0 chapters** (E2).

    Fallback ladder:
    1. profile title patterns (or the provided ``chapter_regex`` rule);
    2. profile volume headers (work numbered by volumes only)
       -> ``fallback="volume-headings"``;
    3. script-agnostic title heuristic -> ``fallback="heuristic-headings"``
       (sequential indexes, ``renumbered=True``);
    4. single fallback chapter -> ``fallback="single-chapter"``: a one-shot
       without marker is a valid work, not an error.

    The text before the first title (preamble) is prefixed to the first chapter
    (E4): no loss. For the ``other`` profile, the heuristic (2) is tested
    BEFORE the Latin patterns (safety net): the detector is script-agnostic
    (chapter headings in any script), not a list of Latin words.
    """
    raw = _normalize_newlines(raw)
    resolved = language if language is not None else detect_language(raw)
    profile = get_profile(resolved)
    rules = _effective_rules(profile, chapter_regex)
    heuristic_first = profile.code == "other" and chapter_regex is None

    def from_rules() -> list[RawChapter]:
        chapters, preamble = _split_lines_into_chapters(raw, rules, profile.volume_rules)
        chapters = _merge_adjacent_split_chapters(chapters)
        if chapters and preamble:
            _prepend_preamble(chapters[0], preamble)
        return chapters

    def from_volumes() -> list[RawChapter]:
        # Last-resort fallback: a work numbered by volumes only
        # (a volume marker as the sole numbering) - the volumes become chapters.
        chapters, preamble = _split_lines_into_chapters(raw, profile.volume_rules)
        chapters = _merge_adjacent_split_chapters(chapters)
        if chapters and preamble:
            _prepend_preamble(chapters[0], preamble)
        return chapters

    chapters: list[RawChapter] = []
    fallback: str | None = None
    renumbered = False

    if not heuristic_first:
        chapters = from_rules()
    if not chapters and profile.volume_rules and chapter_regex is None:
        chapters = from_volumes()
        if chapters:
            fallback = "volume-headings"
    if not chapters:
        heuristic = heuristic_chapters(raw, profile)
        if heuristic is not None:
            chapters, renumbered = heuristic
            fallback = "heuristic-headings"
    if not chapters and heuristic_first:
        chapters = from_rules()
    if not chapters:
        chapters = [RawChapter(index=1, title=title or "Sans titre", text=raw.strip())]
        fallback = "single-chapter"

    work_title = title
    if work_title is None and chapters:
        work_title = chapters[0].title or "Sans titre"
    return ParsedWork(
        title=work_title or "Sans titre",
        author=None,
        chapters=chapters,
        language=resolved,
        fallback=fallback,
        renumbered=renumbered,
    )


def parse_epub(path: str, language: str | None = None, chapter_regex: str | None = None) -> ParsedWork:
    """Parse an EPUB via ``ebooklib``: XHTML documents ordered by the spine.

    Document order: spine (canonical reading order) > TOC > manifest.
    The navigation document is excluded (duplicate phantom chapters). Without
    an explicit ``language``, the language comes from the ``DC:language`` metadata checked
    against the actual script of the text (``_epub_language``). The resolved language is
    exposed on ``ParsedWork.language``: the pipeline consumes it without re-detecting.
    Adjacent fragments of a split chapter are merged. ``chapter_regex``
    (E3.5 escape hatch) replaces the profile title patterns.
    """
    from ebooklib import ITEM_DOCUMENT, epub

    book = epub.read_epub(path)
    title = book.get_metadata("DC", "title")
    work_title = title[0][0] if title else "Sans titre"
    author_meta = book.get_metadata("DC", "creator")
    author = author_meta[0][0] if author_meta else None

    items = [
        item
        for item in book.get_items_of_type(ITEM_DOCUMENT)
        if not isinstance(item, epub.EpubNav)
    ]
    if not items:
        return ParsedWork(
            title=work_title,
            author=author,
            language=language if language is not None else _epub_language(book, ""),
        )

    ordered = _order_documents(book, items)

    block_texts = [
        _html_to_tokens(item.get_body_content().decode("utf-8", errors="replace")) for item in ordered
    ]
    if language is None:
        language = _epub_language(book, "\n".join(block_texts))
    profile = get_profile(language)
    rules = _effective_rules(profile, chapter_regex)

    chapters: list[RawChapter] = []
    fallback: str | None = None
    renumbered = False
    for text in block_texts:
        # The preamble of each document (cover, title page) is
        # deliberately ignored: layout artifacts, not the narrative.
        chapters.extend(_split_lines_into_chapters(text, rules, profile.volume_rules)[0])
    if not chapters and profile.volume_rules and chapter_regex is None:
        # Last-resort fallback (see parse_text): work numbered by volumes.
        for text in block_texts:
            chapters.extend(_split_lines_into_chapters(text, profile.volume_rules)[0])
        if chapters:
            fallback = "volume-headings"
    if not chapters:
        # Script-agnostic fallback (like `parse_text`, E2): titles = short
        # isolated lines. The documents are joined by a blank line so that
        # the first title of each remains "isolated" (document boundary).
        heuristic = heuristic_chapters(
            "\n\n".join(t for t in block_texts if t.strip()), profile
        )
        if heuristic is not None:
            chapters, renumbered = heuristic
            fallback = "heuristic-headings"
    if not chapters:
        # Structural EPUB fallback: one document = one chapter (the reading
        # unit of the format). **Never 0 chapters** (E2): without this fallback, an
        # EPUB whose no title matched returned an empty work, and
        # ingestion cried "no text extracted (undecipherable encoding)"
        # while the text was there, whole, in each document.
        index = 0
        for item, text in zip(ordered, block_texts, strict=True):
            if not text.strip():
                continue
            index += 1
            chapters.append(
                RawChapter(index=index, title=_document_heading(item, text), text=text)
            )
        if chapters:
            fallback = "document-chapters"

    return ParsedWork(
        title=work_title,
        author=author,
        chapters=_merge_adjacent_split_chapters(chapters),
        language=language,
        fallback=fallback,
        renumbered=renumbered,
    )


def _document_heading(item: Any, text: str) -> str | None:
    """Fallback title of an EPUB document ("one document = one chapter" mode).

    First short line (title at the head of the document), failing that the
    manifest title, failing that the file name without extension.
    """
    first = next((line.strip() for line in text.split("\n") if line.strip()), "")
    if first and len(first) <= 80:
        return first
    title = str(getattr(item, "title", "") or "").strip()
    if title:
        return title
    name = posixpath.basename(unquote(str(item.get_name() or "")))
    return name.rsplit(".", 1)[0] or None


def _epub_language(book: Any, text: str) -> str:
    """Source language of the EPUB: the ``DC:language`` metadata first, script
    detection failing that - or if the text contradicts the declaration.

    Detection alone is easily diverted: a single hanzi (gloss, name) in a
    massively Latin text is enough to classify the work as Chinese, which destroys
    chapter splitting (wrong profile). The declaration remains subject to a
    guard: ``zh`` is separated by subtags (``hans``/``hant``,
    region) or by character frequency; ``en``/``fr`` require that Latin
    dominates the script; any contradiction or unknown code falls back to
    ``detect_source_language``.

    The declared code is **normalized** (`normalize_language_code`): producers
    write ``en_US`` (underscore), ``eng`` (ISO 639-2) or ``zh-Hans`` as much as
    ``en`` - otherwise the declaration is unrecognized and script detection
    takes over (measured: English EPUB declared ``en_US`` + residual hanzi ->
    classified ``zh-s``, 0 chapters).
    """
    declared = book.get_metadata("DC", "language")
    if not declared:
        return detect_source_language(text)

    normalized = normalize_language_code(str(declared[0][0]))
    counts = script_counts(text)

    if normalized in ("zh", "zh-s", "zh-t") and counts["cjk"] > 0:
        if normalized in ("zh-s", "zh-t"):
            return normalized
        return detect_zh_variant(text)
    if normalized == "ja" and counts["kana"] > 0:
        return "ja"
    if normalized in ("en", "fr") and counts["latin"] > counts["cjk"]:
        return normalized
    return detect_source_language(text)


def _merge_adjacent_split_chapters(chapters: list[RawChapter]) -> list[RawChapter]:
    """Merge adjacent fragments of the same number into one logical chapter.

    Calibre-generated EPUBs often split a long chapter into several
    files, each repeating the title at the head (e.g. ``Chapter_3_split_000/001``);
    their parsing produces consecutive chapters of the same index, reported as
    fatal duplicates by ``report.build_report``. The merge concatenates the texts,
    keeps the first non-empty title. NON-adjacent duplicates remain
    anomalies (the report still detects them).
    """
    merged: list[RawChapter] = []
    for chapter in chapters:
        if merged and merged[-1].index == chapter.index:
            previous = merged[-1]
            joined = "\n".join(part for part in (previous.text, chapter.text) if part)
            previous.text = joined
            if previous.title is None:
                previous.title = chapter.title
            if previous.volume_title is None:
                previous.volume_title = chapter.volume_title
        else:
            merged.append(chapter)
    return merged


def _order_documents(book: Any, items: list[Any]) -> list[Any]:
    """Reading order of the documents: spine > TOC > manifest, without loss.

    The spine is the canonical EPUB order; on reading, ``book.spine`` is
    ``[(idref, linear), ...]``. Documents outside the spine or unresolved are
    added at the end of the order (manifest order) so that nothing is lost.
    """
    by_id = {item.get_id(): item for item in items}
    ordered: list[Any] = []
    for entry in getattr(book, "spine", None) or []:
        idref = entry[0] if isinstance(entry, (tuple, list)) else entry
        if isinstance(idref, str):
            item = by_id.pop(idref, None)
            if item is not None:
                ordered.append(item)
    if ordered:
        placed = {id(doc) for doc in ordered}
        ordered.extend(item for item in items if id(item) not in placed)
        return ordered
    return _order_by_toc(book, items) or list(items)


def _order_by_toc(book: Any, items: list[Any]) -> list[Any]:
    """Order by the table of contents: handles ``Link``, ``Section`` and nested
    entries ``(Section, [children])`` as produced by ebooklib (nav and ncx)."""
    hrefs: list[str] = []

    def _collect(entries: Any) -> None:
        for entry in entries or []:
            if isinstance(entry, (tuple, list)):
                if entry:
                    href = _toc_href(entry[0])
                    if href:
                        hrefs.append(href)
                if len(entry) > 1:
                    _collect(entry[1])
                continue
            href = _toc_href(entry)
            if href:
                hrefs.append(href)

    _collect(getattr(book, "toc", None))

    by_name: dict[str, Any] = {}
    by_basename: dict[str, Any] = {}
    for item in items:
        name = unquote(item.get_name())
        by_name.setdefault(name, item)
        by_basename.setdefault(posixpath.basename(name), item)

    ordered: list[Any] = []
    placed: set[int] = set()
    for href in hrefs:
        item = by_name.get(href) or by_basename.get(posixpath.basename(href))
        if item is not None and id(item) not in placed:
            ordered.append(item)
            placed.add(id(item))
    return ordered


def _toc_href(entry: Any) -> str | None:
    """HREF of a table-of-contents entry: fragment removed, percent-decoded."""
    href = getattr(entry, "href", None)
    if not isinstance(href, str) or not href:
        return None
    return unquote(href.split("#", 1)[0])


_NON_TEXT_NODES = (Comment, CData, ProcessingInstruction, Declaration, Doctype)
_DROP_TAGS = frozenset({"script", "style", "head", "title", "template", "nav", "svg", "math"})
_BLOCK_TAGS = frozenset(
    {
        "p", "div", "section", "article", "header", "footer", "aside", "blockquote",
        "li", "ul", "ol", "dl", "dt", "dd", "hr", "pre", "table", "thead", "tbody",
        "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6",
    }
)
_OPEN_TOKENS = {"i": "<i>", "em": "<i>", "b": "<b>", "strong": "<b>"}


def _close_token(token: str) -> str:
    return f"</{token[1:]}"


def _seal_inline(inline: list[str], out: list[str]) -> None:
    for token in reversed(inline):
        out.append(_close_token(token))


def _unseal_inline(inline: list[str], out: list[str]) -> None:
    for token in inline:
        out.append(token)


def _html_to_tokens(html: str) -> str:
    """Convert the XHTML of an EPUB document into text + inline tokens ``<i>/<b>/<br/>``.

    Real structured parsing (BeautifulSoup, lxml backend) rather than regex:
    attributes containing ``>``, entities, comments and contents of ``<script>``,
    ``<style>``, ``<head>`` are handled correctly; residual BOMs (\ufeff) of the
    files are removed. At line boundaries (``<br/>``, start and end of
    block), the open inline markup is closed then reopened: each produced line
    is balanced, as the segmenter requires, and a block always starts its
    own line. Lines are stripped of leading/trailing whitespace and
    empty lines removed.
    """
    soup = BeautifulSoup(html, "lxml")
    out: list[str] = []
    _walk_html(soup, out, [])
    lines = [line.strip() for line in "".join(out).split("\n")]
    return "\n".join(line for line in lines if line)


def _walk_html(node: Tag, out: list[str], inline: list[str]) -> None:
    for child in node.children:
        if isinstance(child, Tag):
            name = (child.name or "").lower()
            if name in _DROP_TAGS:
                continue
            if name in _OPEN_TOKENS:
                token = _OPEN_TOKENS[name]
                out.append(token)
                inline.append(token)
                _walk_html(child, out, inline)
                out.append(_close_token(token))
                inline.pop()
                continue
            if name == "br":
                _seal_inline(inline, out)
                out.append("<br/>\n")
                _unseal_inline(inline, out)
                continue
            if name in _BLOCK_TAGS:
                _seal_inline(inline, out)
                if out and not out[-1].endswith("\n"):
                    # A block always starts its own line, even preceded by
                    # free text or inline markup (non-strict XHTML).
                    out.append("\n")
                _walk_html(child, out, [])
                out.append("\n")
                _unseal_inline(inline, out)
                continue
            _walk_html(child, out, inline)
        elif isinstance(child, NavigableString) and not isinstance(child, _NON_TEXT_NODES):
            text = str(child).replace("\ufeff", "")
            out.append(text.replace("\n", " ") if inline else text)
