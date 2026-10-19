"""Corpus doré (E8 v1.1) : cas multilingues, négatifs adverses, métrique de gain.

Deux usages :
- **correction** : chaque cas a un attendu (ok + nombre de chapitres, ou code de
  rejet typé) — toute déviation est une régression ;
- **gain d'E8 sur E2 seul** : le corpus inclut des cas déjà gagnés par E2 (sinon
  le delta est surestimé) ; le gain mesuré est borné par V2_MIN_GAIN_POINTS, un
  des déclencheurs de la v2 fixés avant mesure (non révisables après).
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
    expected_chapters: int | None = None  # ground truth quand la règle est valide


def _body(n: int, size: int = 20) -> str:
    return f"Texte narratif du bloc {n}, " + "long, long. " * size


# Formes sans ligne vide entre les blocs : E2 (heuristique isolée) tombe sur le
# chapitre unique de repli — cas où E8 est nécessaire.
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

# Cas déjà gagnés par E2 (dénominateur honnête du gain).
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

# Négatifs adverses : une règle naïve doit être rejetée avec le bon code.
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
# Renumérotation par volume (1, 2 puis 1, 2 avec corps de chapitre) : rejetée,
# mais NON_CONTIGUOUS_NUMBERS — pas TOC_SUSPECTED (les titres ne sont pas une liste).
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
    """Nombre de chapitres du repli E2 seul (échelle complète : patterns de profil,
    heuristique, chapitre unique)."""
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
    """Métrique figée : gain d'E8 sur E2 seul, bornée par V2_MIN_GAIN_POINTS.

    Les cas déjà gagnés par E2 (en_blank, zh_marked) pèsent dans le dénominateur
    pour ne pas surestimer le gain.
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
