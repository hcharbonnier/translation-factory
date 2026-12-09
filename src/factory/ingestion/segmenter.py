"""Segmentation: IR construction, stable IDs, typing, inline tokens.

A segment = a non-empty line of the cleaned chapter. The IDs are stable:
``w{work}.c{chapter}.p{index}``. The inline markup (``<i>``, ``<b>``, ``<br/>``)
is checked for balance at the output. Typing (system / dialogue / poem) is
driven by the language profile (system/poem patterns per profile; dialogue
detection by the profile's quotation marks).
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from factory.ingestion.cleaner import RemovedLine
from factory.languages import get_profile
from factory.models.ir import (
    AuthorNote,
    Chapter,
    Segment,
    SegmentType,
    segment_id,
    source_hash,
)

_INLINE_TAG_RE = re.compile(r"</?(?:i|b)>|<br/>")

#: Known quote pairs (opener -> closer): a dialogue is delimited
#: by a **pair**, not by the isolated presence of a quote (w002, point 4).
_QUOTE_PAIRS: dict[str, str] = {
    "“": "”",
    "‘": "’",
    "「": "」",
    "『": "』",
    "«": "»",
    "‹": "›",
}

#: Symmetric quotes (same character at opening and closing).
_SYMMETRIC_QUOTES: frozenset[str] = frozenset({'"'})

#: Punctuation that closes an attribution aside ("he said:", "she asked,").
_ATTRIBUTION_ENDS: frozenset[str] = frozenset({":", "：", ",", "，", "—", "-"})

#: Frequent speech verbs: a short aside that carries one is a
#: dialogue attribution, not a quote drowned in the narration.
_DIALOGUE_VERBS: tuple[str, ...] = (
    "说",
    "道",
    "问",
    "答",
    "喊",
    "叫",
    "吼",
    "嚷",
    "笑",
    "曰",
    "低声",
    "大声",
    "开口",
)

#: Maximum length of the non-punctuation part of an attribution aside.
_ATTRIBUTION_STEM_MAX = 20

#: End-of-aside window where the speech verb must appear ("he said",
#: "she asked") - a verb buried earlier is quoting narration.
_ATTRIBUTION_VERB_WINDOW = 4

#: Minimum share of the text covered by quotes to conclude dialogue.
_DIALOGUE_MIN_SHARE = 0.5

#: Internal punctuation that marks a speech turn (a bare term quote,
#: at line start, is not enough - w002 point 4).
_DIALOGUE_MARKS: frozenset[str] = frozenset("。！？!?…,，.;；:：")


class InlineTagError(ValueError):
    """Unbalanced inline markup in a segment."""


def validate_inline_tags(text: str, segment_id_: str) -> list[str]:
    """Check the balance of inline markup; return the list of tokens."""
    tags = _INLINE_TAG_RE.findall(text)
    depth_i = 0
    depth_b = 0
    for tag in tags:
        if tag == "<i>":
            depth_i += 1
        elif tag == "</i>":
            depth_i -= 1
        elif tag == "<b>":
            depth_b += 1
        elif tag == "</b>":
            depth_b -= 1
        if depth_i < 0 or depth_b < 0:
            raise InlineTagError(f"segment {segment_id_}: balisage inline déséquilibré ({tags})")
    if depth_i != 0 or depth_b != 0:
        raise InlineTagError(f"segment {segment_id_}: balisage inline non fermé ({tags})")
    return tags


def _quoted_spans(text: str, quotes: tuple[str, ...]) -> list[tuple[int, int]]:
    """`(opening, closing)` bounds of the quote pairs of `text`.

    Explicit pairs (curly quotes, corner brackets...) are matched with a stack; the
    symmetric quotes (``"``) alternate opening/closing. An isolated quote
    produces no pair: it is never a dialogue signal.
    """
    allowed = set(quotes)
    pairs = {
        opener: closer
        for opener, closer in _QUOTE_PAIRS.items()
        if opener in allowed or closer in allowed
    }
    closers = {closer: opener for opener, closer in pairs.items()}
    stack: list[tuple[str, int]] = []
    spans: list[tuple[int, int]] = []
    for position, char in enumerate(text):
        if char in pairs:
            stack.append((char, position))
            continue
        if char in closers:
            opener = closers[char]
            for depth in range(len(stack) - 1, -1, -1):
                if stack[depth][0] == opener:
                    _, start = stack.pop(depth)
                    spans.append((start, position))
                    break
            continue
        if char in allowed and char in _SYMMETRIC_QUOTES:
            for depth in range(len(stack) - 1, -1, -1):
                if stack[depth][0] == char:
                    _, start = stack.pop(depth)
                    spans.append((start, position))
                    break
            else:
                stack.append((char, position))
    return spans


def _is_attribution(prefix: str) -> bool:
    """Dialogue attribution aside (e.g. "He said:").

    A narration that **quotes** a term or a sentence may end with a colon;
    only a short aside whose speech verb is at the end of the group
    counts as attribution. A verb buried earlier ("he remembered what
    his father said:") is not enough.
    """
    if not prefix:
        return False
    stem = prefix[:-1].strip() if prefix[-1] in _ATTRIBUTION_ENDS else prefix
    if len(stem) > _ATTRIBUTION_STEM_MAX:
        return False
    tail = stem[-_ATTRIBUTION_VERB_WINDOW:]
    return any(verb in tail for verb in _DIALOGUE_VERBS)


def _looks_like_dialogue(text: str, quotes: tuple[str, ...]) -> bool:
    """Is the segment a dialogue? Pair heuristic, not presence.

    w002 (point 4): the mere presence of a quote classified as dialogue any
    narration quoting a term. A dialogue requires either a pair that **opens** the
    segment, or a majority quoted share, or a short attribution
    aside (speech verb or punctuation) around the quote.
    """
    if not quotes or not any(quote in text for quote in quotes):
        return False
    spans = _quoted_spans(text, quotes)
    if not spans:
        # Isolated quote at the head: dialogue continuation, never a pair.
        return bool(text) and text[0] in quotes
    opening_span = next(((start, end) for start, end in spans if start == 0), None)
    if opening_span is not None:
        start, end = opening_span
        quoted_text = text[start + 1 : end]
        suffix = text[end + 1 :].strip()
        if (
            not suffix
            or _is_attribution(suffix)
            or any(mark in quoted_text for mark in _DIALOGUE_MARKS)
        ):
            return True
    total = len(text)
    quoted = sum(end - start - 1 for start, end in spans)
    if total and quoted / total >= _DIALOGUE_MIN_SHARE:
        return True
    first_start = min(start for start, _ in spans)
    last_end = max(end for _, end in spans)
    prefix = text[:first_start].strip()
    suffix = text[last_end + 1 :].strip()
    return _is_attribution(prefix) and len(suffix) <= _ATTRIBUTION_STEM_MAX


def classify_segment(text: str, language: str = "zh-s") -> SegmentType:
    profile = get_profile(language)
    rules = profile.segment_rules
    stripped = text.strip()
    if not stripped:
        return SegmentType.NARRATION
    if rules is not None and rules.system is not None and rules.system.search(stripped):
        return SegmentType.SYSTEM
    if _looks_like_dialogue(stripped, profile.dialog_quotes):
        return SegmentType.DIALOGUE
    if (
        rules is not None
        and rules.poem_hint is not None
        and len(stripped) <= rules.poem_max_chars
        and rules.poem_hint.search(stripped)
    ):
        return SegmentType.POEM
    return SegmentType.NARRATION


def segment_chapter(work_id: str, chapter_index: int, text: str, language: str = "zh-s") -> Chapter:
    """Segment the cleaned text of a chapter into IR (typing per the profile)."""
    segments: list[Segment] = []
    for line in text.split("\n"):
        line = line.strip()
        if not line:
            continue
        sid = segment_id(work_id, chapter_index, len(segments) + 1)
        validate_inline_tags(line, sid)
        segments.append(
            Segment(
                id=sid,
                chapter_index=chapter_index,
                index=len(segments) + 1,
                source_text=line,
                source_hash=source_hash(line),
                char_count=len(line),
                type=classify_segment(line, language),
            )
        )
    return Chapter(
        index=chapter_index,
        char_count=sum(s.char_count for s in segments),
        segments=segments,
    )


def attach_author_notes(chapter: Chapter, notes: Iterable[RemovedLine]) -> Chapter:
    chapter.author_notes = [
        AuthorNote(chapter_index=chapter.index, text=note.text, cause=note.cause)
        for note in notes
    ]
    return chapter


def attach_title_segment(work_id: str, chapter: Chapter) -> Segment | None:
    """`title` segment (E-4): the chapter title becomes a translatable segment.

    Index 0 (``p00000``): the existing segments keep their IDs - no
    renumbering (invariant 1). The segment follows the normal pipeline (bible,
    judge, hash); no title -> no segment. Created at ingestion; already
    ingested works go through the migration command (`cli`).
    """
    title = (chapter.title or "").strip()
    if not title:
        return None
    if any(seg.index == 0 for seg in chapter.segments):
        return None
    seg = Segment(
        id=segment_id(work_id, chapter.index, 0),
        chapter_index=chapter.index,
        index=0,
        source_text=title,
        source_hash=source_hash(title),
        char_count=len(title),
        type=SegmentType.TITLE,
    )
    chapter.segments.insert(0, seg)
    chapter.char_count += seg.char_count
    return seg
