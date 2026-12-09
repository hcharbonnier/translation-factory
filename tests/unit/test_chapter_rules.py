"""Tests of `chapter_rules`: allowed grammar, candidates, mechanical validation.

Two guarantees tested separately:
1. execution safety (whitelist grammar, canonical rendering);
2. rule correctness (typed rejection codes, preview).
"""

from __future__ import annotations

import re

import pytest

from factory.ingestion.chapter_rules import (
    CODE_BODY_LINE_MATCH,
    CODE_CLUSTERED,
    CODE_LENGTH_OUTLIER,
    CODE_NON_CONTIGUOUS,
    CODE_OUT_OF_GRAMMAR,
    CODE_PATTERN_INVALID,
    CODE_TOC_SUSPECTED,
    CODE_TOO_FEW_MATCHES,
    CODE_UNREADABLE_NUMBER,
    MAX_PATTERN_CHARS,
    RuleRejection,
    canonical_chapter_pattern,
    compile_chapter_regex,
    extract_candidates,
    heading_number,
    is_volume_name,
    line_shape,
    title_start_ok,
    validate_chapter_rule,
)

# ---------------------------------------------------------------------------
# Execution safety: the allowed grammar (whitelist).
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "pattern",
    [
        r"^Chapitre ([0-9]+) - (.*)$",
        r"^(Chapitre|Partie) ([0-9]+)$",
        r"^(?:X|Y)([0-9]{1,3})$",
        r"^Sezione ([0-9]+) - (.*)$",
        r"^([IVXLCDM]+)\.\s*(.*)$",
        r"^Episodio ([0-9]{1,4})$",
    ],
)
def test_grammar_accepts_whitelisted(pattern: str) -> None:
    canonical = canonical_chapter_pattern(pattern)
    assert compile_chapter_regex(pattern).pattern == canonical
    # The canonical rendering is always re-compilable (safe round-trip).
    re.compile(canonical)


@pytest.mark.parametrize(
    "pattern",
    [
        r"^Chapitre ([0-9]+) \1$",  # backreference
        r"^(?=X)([0-9]+)$",  # lookahead
        r"^(?<=X)([0-9]+)$",  # lookbehind
        r"^(?i)X([0-9]+)$",  # flags
        r"^X{30}([0-9]+)$",  # upper bound
        r"^X{2,99}([0-9]+)$",  # m > 20
        r"^([0-9]+)+$",  # nested quantifier
        r"^((a|b)*)$",  # * on group
        r"^((a|b)?)+$",  # alternation + nested
        r"^([0-9]+$",  # unclosed group
        r"^\p{L}([0-9]+)$",  # unsupported \p{...}
        r"^X?*([0-9]+)$",  # double quantifier
        "x" * (MAX_PATTERN_CHARS + 1),  # length
    ],
)
def test_grammar_rejects_unsafe(pattern: str) -> None:
    with pytest.raises(RuleRejection) as excinfo:
        canonical_chapter_pattern(pattern)
    assert excinfo.value.code == CODE_OUT_OF_GRAMMAR or excinfo.value.code == CODE_PATTERN_INVALID


def test_grammar_requires_a_group() -> None:
    with pytest.raises(RuleRejection) as excinfo:
        canonical_chapter_pattern("Chapitre")
    assert excinfo.value.code == CODE_PATTERN_INVALID


# ---------------------------------------------------------------------------
# Non-Latin numerals: explicit classes + per-script parsing.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("pattern", "line", "expected"),
    [
        (r"^Chapitre ([0-9]+)", "Chapitre 12", 12),
        (r"^Chapitre ([0-9０-９]+)", "Chapitre １２", 12),  # full width
        (r"^第([0-9０-９]+)章", "第１２章", 12),
        (r"^第([〇零一二三四五六七八九十百千万]+)章", "第一百二十三章", 123),
        (r"^第([〇零一二三四五六七八九十百千万]+)章", "第二十三万章", 230000),
        (r"^([IVXLCDM]+)\.", "XII.", 12),
        (r"^([ivxlcdm]+)\.", "xii.", 12),
        (r"^([٠-٩]+)", "١٢", 12),  # eastern Arabic
    ],
)
def test_numeral_classes_per_script(pattern: str, line: str, expected: int) -> None:
    compiled = compile_chapter_regex(pattern)
    match = compiled.match(line)
    assert match is not None
    from factory.languages import parse_chapter_number

    assert parse_chapter_number(match.group(1)) == expected


def test_canonical_rendering_is_idempotent() -> None:
    once = canonical_chapter_pattern(r"^Chapitre ([0-9]+) - (.*)$")
    assert canonical_chapter_pattern(once) == once


# ---------------------------------------------------------------------------
# Candidates (E8.1): shared with the false-negative preview.
# ---------------------------------------------------------------------------


def test_extract_candidates_and_shapes() -> None:
    text = "\n".join(
        [
            "Chapitre 1 - Ab",
            "Un corps de texte narratif, long, long, long.",
            "",
            "Chapitre 2 - Cd",
            "Un corps de texte narratif, long, long, long.",
        ]
    )
    candidates = extract_candidates(text)
    assert [c.line_no for c in candidates] == [1, 4]
    assert candidates[0].number == 1
    assert candidates[0].shape == candidates[1].shape


def test_line_shape_normalizes_scripts() -> None:
    assert line_shape("Chapitre 12") == "Aaaaaaaa 99"
    assert heading_number("XII") == 12
    assert heading_number("Prologue") is None


# ---------------------------------------------------------------------------
# Rule correction: typed rejection codes + preview.
# ---------------------------------------------------------------------------


def make_text() -> str:
    lines: list[str] = []
    for i in range(1, 6):
        lines.append(f"Chapitre {i} - Partie {i}")
        lines.append(f"Corps du chapitre {i} : " + "texte narratif. " * 10)
    return "\n".join(lines)


def test_valid_rule_with_preview() -> None:
    result = validate_chapter_rule(r"^Chapitre ([0-9]+) - (.*)$", make_text())
    assert result.ok is True
    assert result.code is None
    assert result.pattern == r"^Chapitre ([0-9]+) - (.*)$"
    assert result.match_count == 5
    assert len(result.matches) == 5
    assert result.matches[0].line_no == 1
    assert result.matches[0].chapter_chars > 0
    assert result.uncovered == ()
    assert result.holes == ()


def test_reject_codes() -> None:
    text = make_text()
    cases = [
        ("(", CODE_OUT_OF_GRAMMAR),
        ("Chapitre", CODE_PATTERN_INVALID),
        (r"^Chapitre (3) - (.*)$", CODE_TOO_FEW_MATCHES),
        (r"^(Chapitre [0-9]+) - (.*)$", CODE_UNREADABLE_NUMBER),
        (r"^Corps du chapitre ([0-9]+) : (.*)$", CODE_BODY_LINE_MATCH),
    ]
    for pattern, code in cases:
        result = validate_chapter_rule(pattern, text)
        assert result.ok is False
        assert result.code == code, (pattern, result.code, result.reason)


def test_rejects_non_contiguous_with_holes_in_preview() -> None:
    text = make_text().replace("Chapitre 2", "Chapitre 8", 1).replace("Chapitre 3", "Chapitre 9", 1)
    result = validate_chapter_rule(r"^Chapitre ([0-9]+) - (.*)$", text)
    assert result.ok is False
    assert result.code == CODE_NON_CONTIGUOUS
    assert 2 in result.holes
    assert len(result.matches) == 5  # cut preview produced even on rejection


def test_rejects_clustered_matches() -> None:
    text = "\n".join(f"Chapitre {i} - T{i}" for i in (1, 2, 3)) + "\n" + "corps. " * 2000
    result = validate_chapter_rule(r"^Chapitre ([0-9]+) - (.*)$", text)
    assert result.ok is False
    assert result.code == CODE_CLUSTERED


def test_rejects_toc_lines() -> None:
    toc_lines = [f"Chapitre {i}......{i}" for i in range(1, 5)]
    text = "\n".join(toc_lines + ["Chapitre 1 - Un", "corps. " * 12, "Chapitre 2 - Deux", "corps. " * 12])
    result = validate_chapter_rule(r"^Chapitre ([0-9]+)[. -]+(.*)$", text)
    assert result.ok is False
    assert result.code == CODE_TOC_SUSPECTED


def test_rejects_repeated_number_sequence() -> None:
    # TOC without dot leaders: the number sequence repeats (1,2,3,1,2,3).
    text = "\n".join(
        [f"Chapitre {i}" for i in (1, 2, 3)]
        + ["corps. " * 12]
        + [f"Chapitre {i}" for i in (1, 2, 3)]
        + ["corps. " * 12]
    )
    result = validate_chapter_rule(r"^Chapitre ([0-9]+)$", text)
    assert result.ok is False
    assert result.code == CODE_TOC_SUSPECTED


def test_volume_restart_is_not_toc() -> None:
    # Renumbering per volume (1, 2 then 1, 2): the titles are separated by the
    # chapter body - this is not a TOC list, the contiguity check keeps
    # control (NON_CONTIGUOUS_NUMBERS), otherwise the typed code would
    # skew the rejection metric.
    text = "\n".join(
        [
            "Chapitre 1 - Un",
            "x" * 200,
            "Chapitre 2 - Deux",
            "x" * 200,
            "Chapitre 1 - Trois",
            "x" * 200,
            "Chapitre 2 - Quatre",
            "x" * 200,
        ]
    )
    result = validate_chapter_rule(r"^Chapitre ([0-9]+) - (.*)$", text)
    assert result.ok is False
    assert result.code == CODE_NON_CONTIGUOUS


def test_length_outlier_is_warning_not_rejection() -> None:
    # 3 chapters: two short, one > 5x the median - warning, not rejection.
    # The proportions also hold the distribution threshold (last title >= 25 %).
    text = "\n".join(
        [
            "Chapitre 1 - Un",
            "y" * 1000,
            "Chapitre 2 - Deux",
            "y" * 1000,
            "Chapitre 3 - Trois",
            "y" * 5500,
        ]
    )
    result = validate_chapter_rule(r"^Chapitre ([0-9]+) - (.*)$", text)
    assert result.ok is True
    assert CODE_LENGTH_OUTLIER in result.warnings
    assert result.long_chapters == (3,)


def test_uncovered_candidates_in_preview() -> None:
    # Two real candidates but the rule matches only one: the second appears
    # as a potential false negative in the preview (E8 v1.1).
    text = "\n".join(
        [
            "Chapitre 1 - Un",
            "corps du chapitre un, suffisamment long pour le seuil.",
            "",
            "ANNEXE",
            "corps de l'annexe, suffisamment long pour le seuil.",
            "Chapitre 2 - Deux",
            "corps du chapitre deux, suffisamment long pour le seuil.",
        ]
    )
    result = validate_chapter_rule(r"^Chapitre ([0-9]+) - (.*)$", text)
    assert result.ok is True
    assert result.uncovered == ("ANNEXE",)


def test_title_start_ok_guards() -> None:
    # Generic guard: sentence-continuation punctuation forbidden at the start
    # of a title; openers, dot leaders (TOC) and separators tolerated.
    assert title_start_ok("起点")
    assert title_start_ok("\u300c\u30bf\u30a4\u30c8\u30eb\u300d")
    assert title_start_ok("......1")
    assert title_start_ok(" : suite")  # separator consumed before the probe
    assert title_start_ok("\uff1a\u5f52\u6765")  # "：归来" (rule without separator)
    assert not title_start_ok("\uff0c\u201c\u5f02\u68a6\u201d\u3002")
    assert not title_start_ok("\u3002\u4ed6\u9192\u4e86\u3002")


def test_is_volume_name_rejects_notes() -> None:
    # A volume name is a heading, not an end-of-volume note or an announcement.
    assert is_volume_name("天元篇")
    assert is_volume_name("Origines")
    assert not is_volume_name("")  # marker without title
    assert not is_volume_name("终")  # end note (too short)
    assert not is_volume_name("预告：")  # announcement (sentence punctuation)
    assert not is_volume_name("无尽延伸的迷宫！")  # note (sentence punctuation)


def test_cited_title_lines_are_skipped_by_validation() -> None:
    # "第三章，"异梦"。" is a sentence citing a title: the rule must not
    # count it (otherwise duplicate of number 3).
    text = "\n".join(
        [
            "第一章 起点",
            "corps un, suffisamment long pour le seuil.",
            "第三章，\u201c异梦\u201d。",
            "corps deux, suffisamment long pour le seuil.",
            "第二章 离开",
            "corps trois, suffisamment long pour le seuil.",
        ]
    )
    result = validate_chapter_rule(r"^第([一二三]+)章\s*(.*)$", text)
    assert result.ok is True
    assert result.match_count == 2


def test_separator_led_titles_count_in_validation() -> None:
    # "第一章：归来": the separator is consumed before the probe - a rule
    # without a separator class does not lose these chapters (false holes otherwise).
    text = "\n".join(
        [
            "第一章：归来",
            "corps un, suffisamment long pour le seuil.",
            "第二章：离别",
            "corps deux, suffisamment long pour le seuil.",
        ]
    )
    result = validate_chapter_rule(r"^第([一二三]+)章(.*)$", text)
    assert result.ok is True
    assert result.match_count == 2
