"""Cleaning: ads, watermarks, links, vote requests, paratext.

Driven by the language profile: the ad / watermark / author note / credit
patterns are those of the profile (``zh-s``/``zh-t`` profiles kept as
is; credits on ``en``/``fr``; empty profiles for the other languages). URLs
are removed regardless of the profile (universal rule). Author notes
(author notes / end notes / chapter comments...) and translator/editor paratext
(E-5b: `Translator:` / `Traduit par`...) are extracted into
``RemovedLine`` (text + cause) - **nothing is removed without trace**.

The structural fallback (E-5b) is script-agnostic: the same short line
repeated at the head of ``>= min_ratio`` of the chapters is paratext
(cause ``repeated-header``). Detection on the texts **after** the profile
rules (``clean``), removal by ``strip_repeated_headers``, only the removal
carries the trace.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Collection, Iterable
from dataclasses import dataclass

from factory.languages import get_profile

_URL_RE = re.compile(r"https?://\S+|www\.\S+")

#: Inline markup tokens neutralized in the comparison views - same
#: tokens as ``segmenter._INLINE_TAG_RE`` (``<i>``, ``<b>``, ``<br/>``).
_INLINE_TAG_RE = re.compile(r"</?(?:i|b)>|<br/>")

#: Paratext removal causes (``chapter_author_notes`` table, E-5b).
CAUSE_RULE = "rule"
CAUSE_REPEATED = "repeated-header"

#: Structural repetition threshold (E-5b, plan section 6.3): the same head line
#: present in >= 80% of the chapters is paratext. Pre-registered starting
#: value (27/10/2026), exposed in ``Settings.paratext_repeat_ratio``
#: and confirmed by probe V-14.
PARATEXT_REPEAT_RATIO_DEFAULT = 0.80

#: "Short line" (E-5b): beyond this, a line is not a credit.
PARATEXT_MAX_CHARS = 160

#: "At the head" (E-5b): the first non-empty lines of a chapter.
PARATEXT_HEAD_LINES = 3


@dataclass(frozen=True)
class RemovedLine:
    """Removed paratext line, traced with its cause (``rule`` | ``repeated-header``)."""

    text: str
    cause: str


def header_key(line: str) -> str:
    """Comparison key of a head line.

    Inline markup and invisible spaces (NBSP, thin no-break spaces) are
    neutralized: a marked-up variant ``<b>...</b>`` of the same credit shares the
    key of the bare form (observed on ``example/``, chapter 3).
    """
    view = _INLINE_TAG_RE.sub("", line)
    for space in ("\u00a0", "\u202f", "\u2009"):
        view = view.replace(space, " ")
    return " ".join(view.split())


def _credit_view(line: str) -> str:
    """Matching view of the credit rule: markup and NBSP neutralized."""
    return header_key(line)


def _matches_credit(rules_credit: re.Pattern[str] | None, line: str) -> bool:
    """Profile rule (E-5b): anchored at line start, short line."""
    if rules_credit is None:
        return False
    view = _credit_view(line)
    if not view or len(view) > PARATEXT_MAX_CHARS:
        return False
    return rules_credit.match(view) is not None


def clean(text: str, language: str = "zh-s") -> tuple[str, list[RemovedLine]]:
    """Return (cleaned text, removed paratext with cause) according to the profile.

    Rule removals (URLs and ads: without trace, outside paratext; author
    notes and credits: ``RemovedLine(cause=rule)``) are line by line.
    Idempotent: ``clean(clean(x)[0]) == clean(x)``.
    """
    rules = get_profile(language).cleaner
    removed: list[RemovedLine] = []
    kept_lines: list[str] = []

    in_author_note = False
    for raw_line in text.split("\n"):
        line = raw_line.strip()
        if not line:
            if in_author_note:
                in_author_note = False
            continue

        if _URL_RE.search(line):
            continue
        if rules is not None and rules.ad_line is not None and rules.ad_line.match(line):
            continue

        if rules is not None and rules.author_note is not None:
            note_match = rules.author_note.match(line)
            if note_match:
                in_author_note = True
                # Trace: the text after the marker, or the marker line
                # itself - never a removal without trace (E-5).
                rest = line[note_match.end():].strip()
                removed.append(RemovedLine(rest or line, CAUSE_RULE))
                continue
        if in_author_note:
            removed.append(RemovedLine(line, CAUSE_RULE))
            continue

        if _matches_credit(rules.credit if rules is not None else None, line):
            removed.append(RemovedLine(line, CAUSE_RULE))
            continue

        if rules is not None and rules.watermark is not None:
            line = rules.watermark.sub("", line).strip()
        if line:
            kept_lines.append(line)

    return "\n".join(kept_lines), removed


def _head_lines(text: str, head_lines: int) -> list[str]:
    """First non-empty lines of a chapter ("at the head", E-5b)."""
    heads: list[str] = []
    for raw_line in text.split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        heads.append(line)
        if len(heads) >= head_lines:
            break
    return heads


def detect_repeated_headers(
    chapter_texts: Iterable[str],
    *,
    min_ratio: float = PARATEXT_REPEAT_RATIO_DEFAULT,
    max_chars: int = PARATEXT_MAX_CHARS,
    head_lines: int = PARATEXT_HEAD_LINES,
) -> set[str]:
    """Structural fallback (E-5b): repeated short head keys (cause
    ``repeated-header``).

    The same line (in the sense of :func:`header_key`) present among the
    first ``head_lines`` non-empty lines of at least ``min_ratio`` of the
    chapters **and** of at least two chapters is paratext. Threshold set
    before measurement (80%, plan section 6.3): 20/20 chapters detected, 2/20 not. The
    detection operates on the texts **after** the profile rules: a line
    already removed by ``clean`` (cause ``rule``) does not need this fallback.
    """
    counts: Counter[str] = Counter()
    total = 0
    for text in chapter_texts:
        total += 1
        keys: set[str] = set()
        for line in _head_lines(text, head_lines):
            key = header_key(line)
            if key and len(key) <= max_chars:
                keys.add(key)
        counts.update(keys)
    if total == 0:
        return set()
    return {
        key
        for key, count in counts.items()
        if count >= 2 and count / total >= min_ratio
    }


def strip_repeated_headers(
    text: str,
    repeated: Collection[str],
    *,
    head_lines: int = PARATEXT_HEAD_LINES,
) -> tuple[str, list[RemovedLine]]:
    """Remove from the **head only** the lines whose key is in ``repeated``
    (cause ``repeated-header``); an occurrence lower in the narrative is
    kept."""
    if not repeated:
        return text, []
    removed: list[RemovedLine] = []
    kept_lines: list[str] = []
    seen = 0
    for raw_line in text.split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        seen += 1
        if seen <= head_lines and header_key(line) in repeated:
            removed.append(RemovedLine(line, CAUSE_REPEATED))
            continue
        kept_lines.append(line)
    return "\n".join(kept_lines), removed
