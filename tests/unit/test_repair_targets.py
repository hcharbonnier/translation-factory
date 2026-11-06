"""Tests F-6 : réparation **locale** — cibles déterministes, jamais la fenêtre.

Un défaut sans `segment_ids` (issue du juge sans ID valide, contrôle global
sans suspect) n'entraîne plus la réparation de la fenêtre entière (T6) : il
s'attribue aux **locus probables** déterministes (segments à risque de l'analyse
de scène) ou dégrade en `warning` (aucune réparation, publication `flagged`).
"""

from __future__ import annotations

from factory.models.qa import (
    CheckSeverity,
    DeterministicCheck,
    QaCategory,
    QaIssue,
    QaSeverity,
)
from factory.qa import routing

WINDOW = ["w1.c0001.p00000", "w1.c0001.p00001", "w1.c0001.p00002"]


def _issue(severity: QaSeverity = QaSeverity.MAJOR, segment_id: str = "") -> QaIssue:
    return QaIssue(
        segment_id=segment_id, category=QaCategory.ACCURACY, severity=severity, description="d"
    )


def _check(*, passed: bool = False, suspects: list[str] | None = None) -> DeterministicCheck:
    return DeterministicCheck(
        name="x",
        passed=passed,
        details=None if passed else "boom",
        segment_ids=suspects or [],
        severity=CheckSeverity.BLOCKING,
    )


def test_localized_defects_name_their_segments() -> None:
    targets = routing.repair_targets(
        WINDOW, [_issue(segment_id=WINDOW[1])], [_check(suspects=[WINDOW[2]])]
    )
    assert targets == [WINDOW[1], WINDOW[2]]


def test_unattributed_defect_attributes_to_risk_locus() -> None:
    """F-6 : attribution déterministe aux locus probables (segments à risque)."""
    targets = routing.repair_targets(
        WINDOW, [_issue()], [_check()], risk_segments=[WINDOW[1]]
    )
    assert targets == [WINDOW[1]]


def test_risk_locus_follows_window_order_and_ignores_foreign_ids() -> None:
    targets = routing.repair_targets(
        WINDOW,
        [_issue()],
        [],
        risk_segments=[WINDOW[2], "w1.c0009.p00009", WINDOW[1]],
    )
    assert targets == [WINDOW[1], WINDOW[2]]


def test_unattributed_defect_without_locus_is_a_warning() -> None:
    """Sans locus : aucun segment — la fenêtre se publie `flagged`, sans réparation."""
    assert routing.repair_targets(WINDOW, [_issue()], [_check()]) == []


def test_no_defects_target_nothing() -> None:
    assert routing.repair_targets(WINDOW, [], [_check(passed=True)], risk_segments=[WINDOW[1]]) == []


def test_named_signal_wins_over_risk_locus() -> None:
    """Un signal localisé suffit : pas d'élargissement aux locus probables."""
    targets = routing.repair_targets(
        WINDOW,
        [_issue(segment_id=WINDOW[0])],
        [],
        risk_segments=[WINDOW[2]],
    )
    assert targets == [WINDOW[0]]


def test_minor_unattributed_issue_alone_targets_nothing() -> None:
    """Un `minor` ne répare jamais seul (graduation) : pas de cible, pas de repli fenêtre."""
    assert routing.repair_targets(WINDOW, [_issue(severity=QaSeverity.MINOR)], []) == []
    assert (
        routing.repair_targets(
            WINDOW, [_issue(severity=QaSeverity.MINOR)], [], risk_segments=[WINDOW[1]]
        )
        == []
    )
