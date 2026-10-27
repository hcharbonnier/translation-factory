"""Tests du garde-fou anti-boucle sur la sortie du juge (invariant 5).

Une passe de juge qui répète la même issue des dizaines de fois est un artefact
de génération, pas un signal : mesuré sur le rôle `judge`, une génération
dégénérée sature le contexte du backend. Sans garde-fou, la sortie tronquée est
« salvage » par l'adaptateur et le pipeline accepte un **verdict faux**
(0 défaut, confiance 1.0) — plus coûteux qu'un plantage, car invisible.
"""

from __future__ import annotations

from factory.models.qa import JudgeResult, QaCategory, QaIssue, QaSeverity
from factory.qa.judge import MAX_ISSUES_PER_PASS, sanitize_judge_result


def _issue(segment_id: str = "s1", category: QaCategory = QaCategory.ACCURACY) -> QaIssue:
    return QaIssue(
        segment_id=segment_id,
        category=category,
        severity=QaSeverity.MAJOR,
        description="description",
    )


def test_sanitize_dedupes_repeated_issues() -> None:
    """La même clé (segment, catégorie, gravité) n'est comptée qu'une fois."""
    result = JudgeResult(
        issues=[_issue() for _ in range(50)], confidence=1.0, notes="x"
    )
    bounded, dropped = sanitize_judge_result(result)
    assert len(bounded.issues) == 1
    assert dropped == 49


def test_sanitize_keeps_distinct_issues() -> None:
    """Des clés distinctes sont conservées — aucune perte de signal."""
    issues = [
        _issue("s1", QaCategory.ACCURACY),
        _issue("s1", QaCategory.TERMINOLOGY),
        _issue("s2", QaCategory.ACCURACY),
    ]
    bounded, dropped = sanitize_judge_result(result := JudgeResult(issues=issues, confidence=0.9))
    assert len(bounded.issues) == 3
    assert dropped == 0
    assert bounded is result, "une passe saine est renvoyée telle quelle"


def test_sanitize_caps_total_issues() -> None:
    """Le nombre d'issues est plafonné (fenêtre = chapitre entier)."""
    issues = [
        _issue(f"s{i}", QaCategory.ACCURACY) for i in range(MAX_ISSUES_PER_PASS + 50)
    ]
    bounded, dropped = sanitize_judge_result(JudgeResult(issues=issues, confidence=0.5))
    assert len(bounded.issues) == MAX_ISSUES_PER_PASS
    assert dropped == 50


def test_sanitize_preserves_first_description() -> None:
    """La description retenue est celle de la première occurrence (comme l'agrégation)."""
    first = _issue()
    second = first.model_copy(update={"description": "autre formulation"})
    bounded, _dropped = sanitize_judge_result(JudgeResult(issues=[first, second], confidence=1.0))
    assert bounded.issues[0].description == "description"


def test_sanitize_dedupe_keeps_max_severity() -> None:
    """B-4 (harmonisation sans perte) : la clé de vote n'a plus de sévérité.

    Un doublon de même clé mais plus grave (`major` puis `critical`) ne doit
    pas écraser la sévérité — sinon l'agrégation perdrait le signal `critical`.
    """
    first = _issue()
    graver = first.model_copy(update={"severity": QaSeverity.CRITICAL, "description": "contresens"})
    bounded, dropped = sanitize_judge_result(JudgeResult(issues=[first, graver], confidence=1.0))
    assert len(bounded.issues) == 1
    assert dropped == 1
    assert bounded.issues[0].severity == QaSeverity.CRITICAL, "sévérité = max des doublons"
    assert bounded.issues[0].description == "description", "première description conservée"
