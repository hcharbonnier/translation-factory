"""Tests F-6 : reparation **locale** - cibles deterministes, jamais la fenetre.

Seuls les controles deterministes en echec peuvent cibler une reparation
(D-J30) : les issues du juge sont consultatives. Un echec deterministe sans
`segment_ids` s'attribue aux **locus probables** deterministes (segments a
risque de l'analyse de scene) ou degrade en `warning` (aucune reparation,
publication `flagged`).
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
    targets = routing.repair_targets(WINDOW, [], [_check(suspects=[WINDOW[2]])])
    assert targets == [WINDOW[2]]


def test_judge_issues_never_target_repair() -> None:
    """D-J30 : meme localisee, une issue du juge ne cible jamais une reparation."""
    assert routing.repair_targets(WINDOW, [_issue(segment_id=WINDOW[1])], []) == []
    assert (
        routing.repair_targets(
            WINDOW, [_issue(segment_id=WINDOW[1])], [], risk_segments=[WINDOW[2]]
        )
        == []
    )


def test_unattributed_defect_attributes_to_risk_locus() -> None:
    """F-6 : attribution deterministe aux locus probables (segments a risque)."""
    targets = routing.repair_targets(
        WINDOW, [], [_check()], risk_segments=[WINDOW[1]]
    )
    assert targets == [WINDOW[1]]


def test_risk_locus_follows_window_order_and_ignores_foreign_ids() -> None:
    targets = routing.repair_targets(
        WINDOW,
        [],
        [_check()],
        risk_segments=[WINDOW[2], "w1.c0009.p00009", WINDOW[1]],
    )
    assert targets == [WINDOW[1], WINDOW[2]]


def test_unattributed_defect_without_locus_is_a_warning() -> None:
    """Sans locus : aucun segment - la fenetre se publie `flagged`, sans reparation."""
    assert routing.repair_targets(WINDOW, [], [_check()]) == []


def test_no_defects_target_nothing() -> None:
    assert routing.repair_targets(WINDOW, [], [_check(passed=True)], risk_segments=[WINDOW[1]]) == []


def test_named_signal_wins_over_risk_locus() -> None:
    """Un signal deterministe localise suffit : pas d'elargissement aux locus probables."""
    targets = routing.repair_targets(
        WINDOW,
        [],
        [_check(suspects=[WINDOW[0]])],
        risk_segments=[WINDOW[2]],
    )
    assert targets == [WINDOW[0]]


def test_minor_unattributed_issue_alone_targets_nothing() -> None:
    """Un `minor` du juge ne repare jamais seul (juge consultatif, D-J30)."""
    assert routing.repair_targets(WINDOW, [_issue(severity=QaSeverity.MINOR)], []) == []
    assert (
        routing.repair_targets(
            WINDOW, [_issue(severity=QaSeverity.MINOR)], [], risk_segments=[WINDOW[1]]
        )
        == []
    )
