"""Tests de `chapter_rules` : grammaire autorisée, candidats, validation mécanique.

Deux garanties testées séparément :
1. sûreté d'exécution (grammaire whitelist, rendu canonique) ;
2. correction de la règle (codes de rejet typés, aperçu).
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
# Sûreté d'exécution : la grammaire autorisée (whitelist).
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
    # Le rendu canonique est toujours re-compilable (rond-trip sûr).
    re.compile(canonical)


@pytest.mark.parametrize(
    "pattern",
    [
        r"^Chapitre ([0-9]+) \1$",  # backreference
        r"^(?=X)([0-9]+)$",  # lookahead
        r"^(?<=X)([0-9]+)$",  # lookbehind
        r"^(?i)X([0-9]+)$",  # flags
        r"^X{30}([0-9]+)$",  # borne haute
        r"^X{2,99}([0-9]+)$",  # m > 20
        r"^([0-9]+)+$",  # quantificateur imbriqué
        r"^((a|b)*)$",  # * sur groupe
        r"^((a|b)?)+$",  # alternation + imbriqué
        r"^([0-9]+$",  # groupe non fermé
        r"^\p{L}([0-9]+)$",  # \p{...} non supporté
        r"^X?*([0-9]+)$",  # double quantificateur
        "x" * (MAX_PATTERN_CHARS + 1),  # longueur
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
# Numéraux non latins : classes explicites + parse par script.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("pattern", "line", "expected"),
    [
        (r"^Chapitre ([0-9]+)", "Chapitre 12", 12),
        (r"^Chapitre ([0-9０-９]+)", "Chapitre １２", 12),  # pleine largeur
        (r"^第([0-9０-９]+)章", "第１２章", 12),
        (r"^第([〇零一二三四五六七八九十百千万]+)章", "第一百二十三章", 123),
        (r"^第([〇零一二三四五六七八九十百千万]+)章", "第二十三万章", 230000),
        (r"^([IVXLCDM]+)\.", "XII.", 12),
        (r"^([ivxlcdm]+)\.", "xii.", 12),
        (r"^([٠-٩]+)", "١٢", 12),  # arabes orientaux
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
# Candidats (E8.1) : partagés avec l'aperçu des faux négatifs.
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
# Correction de la règle : codes de rejet typés + aperçu.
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
    assert len(result.matches) == 5  # aperçu des coupures produit même en cas de rejet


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
    # TOC sans points de suite : la séquence de numéros se répète (1,2,3,1,2,3).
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
    # Renumérotation par volume (1, 2 puis 1, 2) : les titres sont séparés par le
    # corps des chapitres — ce n'est pas une liste de TOC, le contrôle de
    # contiguïté garde la main (NON_CONTIGUOUS_NUMBERS), sinon le code typé
    # fausserait la métrique de rejet.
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
    # 3 chapitres : deux courts, un > 5x la médiane — avertissement, pas rejet.
    # Les proportions tiennent aussi le seuil de répartition (dernier titre ≥ 25 %).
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
    # Deux candidats réels mais la règle n'en match qu'un : le second apparaît
    # comme faux négatif potentiel dans l'aperçu (E8 v1.1).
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
    # Garde générique : ponctuation de continuation de phrase interdite en tête
    # de titre ; ouvrantes, points de suite (TOC) et séparateurs tolérés.
    assert title_start_ok("起点")
    assert title_start_ok("\u300c\u30bf\u30a4\u30c8\u30eb\u300d")
    assert title_start_ok("......1")
    assert title_start_ok(" : suite")  # séparateur consommé avant la sonde
    assert title_start_ok("\uff1a\u5f52\u6765")  # « ：归来 » (règle sans séparateur)
    assert not title_start_ok("\uff0c\u201c\u5f02\u68a6\u201d\u3002")
    assert not title_start_ok("\u3002\u4ed6\u9192\u4e86\u3002")


def test_is_volume_name_rejects_notes() -> None:
    # Un nom de volume est un intitulé, pas une note de fin de volume ou une annonce.
    assert is_volume_name("天元篇")
    assert is_volume_name("Origines")
    assert not is_volume_name("")  # marqueur sans titre
    assert not is_volume_name("终")  # note de fin (trop court)
    assert not is_volume_name("预告：")  # annonce (ponctuation de phrase)
    assert not is_volume_name("无尽延伸的迷宫！")  # note (ponctuation de phrase)


def test_cited_title_lines_are_skipped_by_validation() -> None:
    # « 第三章，"异梦"。 » est une phrase citant un titre : la règle ne doit pas
    # la compter (sinon doublon du numéro 3).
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
    # « 第一章：归来 » : le séparateur est consommé avant la sonde — une règle
    # sans classe de séparateurs ne perd pas ces chapitres (trous fataux sinon).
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
