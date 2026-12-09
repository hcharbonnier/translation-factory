"""Golden corpus (E8 v1.1): multilingual cases, adversarial negatives, gain metric.

Two uses:
- **correctness**: each case has an expectation (ok + chapter count, or typed
  rejection code) - any deviation is a regression;
- **gain of E8 over E2 alone**: the corpus includes cases already won by E2 (otherwise
  the delta is overestimated); the measured gain is bounded by V2_MIN_GAIN_POINTS, one
  of the v2 triggers fixed before measurement (not revisable after).
"""

from __future__ import annotations

from dataclasses import dataclass

from factory.ingestion.chapter_rules import (
    CODE_NON_CONTIGUOUS,
    CODE_OUT_OF_GRAMMAR,
    CODE_TOC_SUSPECTED,
    CODE_UNREADABLE_NUMBER,
    V2_MIN_GAIN_POINTS,
    validate_chapter_rule,
)


@dataclass(frozen=True)
class GoldenCase:
    name: str
    text: str
    pattern: str
    expected_ok: bool
    expected_code: str | None = None
    expected_chapters: int | None = None  # ground truth when the rule is valid


def _body(n: int, size: int = 20) -> str:
    return f"Texte narratif du bloc {n}, " + "long, long. " * size


# Forms without a blank line between blocks: E2 (isolated heuristic) falls on the
# single fallback chapter - a case where E8 is necessary.
RU_INLINE = "\n".join(
    [
        "Глава 1 Начало",
        _body(1),
        "Глава 2 Продолжение",
        _body(2),
        "Глава 3 Финал",
        _body(3),
    ]
)
AR_INLINE = "\n".join(
    [
        "الفصل 1 البداية",
        _body(1),
        "الفصل 2 الوسط",
        _body(2),
        "الفصل 3 النهاية",
        _body(3),
    ]
)
DECORATED_INLINE = "\n".join(
    [
        "*** Часть 1 ***",
        _body(1),
        "*** Часть 2 ***",
        _body(2),
    ]
)

# Cases already won by E2 (honest denominator of the gain).
EN_BLANK = "\n".join(
    [
        "Chapter 1 - One",
        _body(1),
        "",
        "Chapter 2 - Two",
        _body(2),
        "",
        "Chapter 3 - Three",
        _body(3),
    ]
)
ZH_MARKED = "\n".join(
    [
        "第一章 醒来",
        _body(1),
        "第二章 离开",
        _body(2),
    ]
)

# Adversarial negatives: a naive rule must be rejected with the right code.
TOC_TRAP = "\n".join(
    ["Table des matieres"]
    + [f"Chapitre {i}......{i}" for i in range(1, 5)]
    + ["Chapitre 1 - Un", _body(1), "Chapitre 2 - Deux", _body(2)]
)
POEM_TRAP = "\n".join(["Vers un", "Vers deux", "Vers trois", "Vers quatre", "Vers cinq", "Vers six"])
PAGE_TRAP = "\n".join([_body(1), "5", _body(2), "12", _body(3), "30", _body(4)])
SEQUENCE_TRAP = "\n".join(
    [f"Chapitre {i}" for i in (1, 2, 3)] + [_body(1)] + [f"Chapitre {i}" for i in (1, 2, 3)] + [_body(2)]
)
SEPARATOR_TRAP = "\n".join([_body(1), "***", _body(2), "---", _body(3), "===", _body(4)])
# Renumbering per volume (1, 2 then 1, 2 with chapter body): rejected,
# but NON_CONTIGUOUS_NUMBERS - not TOC_SUSPECTED (the titles are not a list).
VOLUME_TRAP = "\n".join(
    [
        "Chapitre 1 - Un",
        _body(1),
        "Chapitre 2 - Deux",
        _body(2),
        "Chapitre 1 - Trois",
        _body(3),
        "Chapitre 2 - Quatre",
        _body(4),
    ]
)

GOLDEN: tuple[GoldenCase, ...] = (
    GoldenCase("ru_inline", RU_INLINE, r"^Глава ([0-9]+) (.*)$", True, expected_chapters=3),
    GoldenCase("ar_inline", AR_INLINE, r"^الفصل ([0-9]+) (.*)$", True, expected_chapters=3),
    GoldenCase(
        "decorated_inline",
        DECORATED_INLINE,
        r"^\*\*\* Часть ([0-9]+) \*\*\*$",
        True,
        expected_chapters=2,
    ),
    GoldenCase("en_blank", EN_BLANK, r"^Chapter ([0-9]+) - (.*)$", True, expected_chapters=3),
    GoldenCase("zh_marked", ZH_MARKED, r"^第([一二三四五六七八九十]+)章 (.*)$", True, expected_chapters=2),
    GoldenCase("toc_trap", TOC_TRAP, r"^Chapitre ([0-9]+)(.*)$", False, CODE_TOC_SUSPECTED),
    GoldenCase("poem_trap", POEM_TRAP, r"^(.+)$", False, CODE_UNREADABLE_NUMBER),
    GoldenCase("page_trap", PAGE_TRAP, r"^([0-9]+)$", False, CODE_NON_CONTIGUOUS),
    GoldenCase("sequence_trap", SEQUENCE_TRAP, r"^Chapitre ([0-9]+)$", False, CODE_TOC_SUSPECTED),
    GoldenCase("separator_trap", SEPARATOR_TRAP, r"^([-=*]+)$", False, CODE_UNREADABLE_NUMBER),
    GoldenCase("volume_trap", VOLUME_TRAP, r"^Chapitre ([0-9]+) - (.*)$", False, CODE_NON_CONTIGUOUS),
    GoldenCase("grammar_trap", RU_INLINE, r"^Глава ([0-9]+) \1$", False, CODE_OUT_OF_GRAMMAR),
)


def _e2_chapter_count(text: str) -> int:
    """Number of chapters of the E2 fallback alone (full scale: profile patterns,
    heuristic, single chapter)."""
    from factory.ingestion.parser import parse_text

    return len(parse_text(text).chapters)


def test_golden_corpus_outcomes() -> None:
    for case in GOLDEN:
        result = validate_chapter_rule(case.pattern, case.text)
        assert result.ok is case.expected_ok, (case.name, result.code, result.reason)
        if case.expected_ok:
            assert result.code is None, case.name
            assert result.match_count == case.expected_chapters, case.name
        else:
            assert result.code == case.expected_code, (case.name, result.code, result.reason)


def test_gain_of_e8_over_e2() -> None:
    """Frozen metric: gain of E8 over E2 alone, bounded by V2_MIN_GAIN_POINTS.

    The cases already won by E2 (en_blank, zh_marked) weigh in the denominator
    so as not to overestimate the gain.
    """
    total = 0
    gained = 0
    for case in GOLDEN:
        if not case.expected_ok or case.expected_chapters is None:
            continue
        total += 1
        result = validate_chapter_rule(case.pattern, case.text)
        e8_correct = result.ok and result.match_count == case.expected_chapters
        e2_correct = _e2_chapter_count(case.text) == case.expected_chapters
        if e8_correct and not e2_correct:
            gained += 1
    assert total > 0
    gain_points = 100.0 * gained / total
    assert gain_points >= V2_MIN_GAIN_POINTS, f"gain E8/E2 = {gain_points:.0f} points"
