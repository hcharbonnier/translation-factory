"""Tests du routage QA (invariant 5) : accepted / flagged / repair."""

from __future__ import annotations

from factory.config import Settings
from factory.models.qa import (
    CheckSeverity,
    DeterministicCheck,
    JudgeResult,
    QaCategory,
    QaIssue,
    QaSeverity,
    RoutingDecision,
)
from factory.qa import routing


def _ok(severity: CheckSeverity = CheckSeverity.BLOCKING) -> DeterministicCheck:
    return DeterministicCheck(name="x", passed=True, severity=severity)


def _fail(severity: CheckSeverity = CheckSeverity.BLOCKING) -> DeterministicCheck:
    return DeterministicCheck(name="x", passed=False, details="boom", severity=severity)


def _issue(
    severity: QaSeverity, category: QaCategory = QaCategory.ACCURACY, segment_id: str = "s1"
) -> QaIssue:
    return QaIssue(segment_id=segment_id, category=category, severity=severity, description="d")


def test_accepted_when_all_pass() -> None:
    assert routing.route([_ok()], JudgeResult(issues=[], confidence=0.9)) == RoutingDecision.ACCEPTED


def test_repair_on_deterministic_failure() -> None:
    assert routing.route([_ok(), _fail()], None) == RoutingDecision.REPAIR


def test_warning_failure_flags_without_repair() -> None:
    """B-6 : un échec `warning` (contrôle non calibré) signale, il ne répare pas."""
    assert routing.route([_ok(), _fail(CheckSeverity.WARNING)], None) == RoutingDecision.FLAGGED


def test_warning_failure_with_judge_major_flags_without_repair() -> None:
    """D-J30 : un `major` du juge est consultatif - il ne repare pas."""
    judge = JudgeResult(issues=[_issue(QaSeverity.MAJOR)], confidence=0.9)
    assert routing.route([_fail(CheckSeverity.WARNING)], judge) == RoutingDecision.FLAGGED


def test_flagged_on_critical() -> None:
    judge = JudgeResult(issues=[_issue(QaSeverity.CRITICAL)], confidence=0.9)
    assert routing.route([_ok()], judge) == RoutingDecision.FLAGGED


def test_flagged_on_major() -> None:
    judge = JudgeResult(issues=[_issue(QaSeverity.MAJOR)], confidence=0.9)
    assert routing.route([_ok()], judge) == RoutingDecision.FLAGGED


def test_judge_only_major_never_calls_repair() -> None:
    """Regression D-J30 : un `major` du juge seul ne produit jamais `repair`."""
    judge = JudgeResult(issues=[_issue(QaSeverity.MAJOR)], confidence=0.9)
    assert routing.route([_ok()], judge) != RoutingDecision.REPAIR
    assert routing.repair_targets(["s1"], judge.issues, [_ok()]) == []


def test_deterministic_blocking_still_repairs_and_targets() -> None:
    """Le deterministe bloquant reste la seule autorite de reparation."""
    failing = DeterministicCheck(
        name="x", passed=False, severity=CheckSeverity.BLOCKING, segment_ids=["s1"]
    )
    judge = JudgeResult(issues=[_issue(QaSeverity.MAJOR)], confidence=0.9)
    assert routing.route([failing], judge) == RoutingDecision.REPAIR
    assert routing.repair_targets(["s1"], judge.issues, [failing]) == ["s1"]


def test_flagged_on_low_confidence() -> None:
    judge = JudgeResult(issues=[], confidence=0.3)
    assert routing.route([_ok()], judge) == RoutingDecision.FLAGGED


def test_flagged_on_many_minor() -> None:
    issues = [_issue(QaSeverity.MINOR) for _ in range(4)]
    judge = JudgeResult(issues=issues, confidence=0.9)
    assert routing.route([_ok()], judge) == RoutingDecision.FLAGGED


def test_accepted_on_few_minor() -> None:
    issues = [_issue(QaSeverity.MINOR) for _ in range(2)]
    judge = JudgeResult(issues=issues, confidence=0.9)
    assert routing.route([_ok()], judge) == RoutingDecision.ACCEPTED


def test_accepted_without_judge() -> None:
    assert routing.route([_ok()], None) == RoutingDecision.ACCEPTED


def test_score_high_when_clean() -> None:
    """B-2 : la confiance n'entre plus dans le score — un juge propre vaut 1.0."""
    assert routing.score(JudgeResult(issues=[], confidence=0.95)) == 1.0
    assert routing.score(JudgeResult(issues=[], confidence=0.2)) == 1.0


def test_score_penalized_by_issues() -> None:
    clean = routing.score(JudgeResult(issues=[], confidence=0.9))
    with_issues = routing.score(JudgeResult(issues=[_issue(QaSeverity.MAJOR)], confidence=0.9))
    assert with_issues < clean


def test_score_mqm_weights() -> None:
    """Poids MQM standard : critical 25 / major 5 / minor 1 / cosmetic 0,
    normalisés par volume nominal (100 unités) pour un seuil d'échec de 10."""
    assert routing.score(JudgeResult(issues=[_issue(QaSeverity.CRITICAL)])) == 0.0
    assert routing.score(JudgeResult(issues=[_issue(QaSeverity.MAJOR)])) == 0.5
    assert routing.score(JudgeResult(issues=[_issue(QaSeverity.MINOR)])) == 0.9
    assert routing.score(JudgeResult(issues=[_issue(QaSeverity.COSMETIC)])) == 1.0


def test_score_normalizes_by_source_volume() -> None:
    """Même pénalité, volume plus grand → score plus haut (densité moindre)."""
    judge = JudgeResult(issues=[_issue(QaSeverity.MAJOR)])
    short = routing.score(judge, source_units=100)
    long = routing.score(judge, source_units=1000)
    assert short == 0.5
    assert long > short
    assert routing.score(judge, source_units=5000) > 0.98


def test_count_source_units_words_vs_cjk() -> None:
    assert routing.count_source_units("un deux trois", is_cjk=False) == 3
    assert routing.count_source_units("林黛玉 说话", is_cjk=True) == 5


def test_score_none_judge_is_one() -> None:
    assert routing.score(None) == 1.0
    assert routing.score(None, source_units=1) == 1.0


# ---------------------------------------------------------------------------
# Seuils en reglages types : valeurs par defaut identiques aux constantes
# pre-enregistrees, surcharge par `Settings`, verdicts inchanges sans surcharge.
# ---------------------------------------------------------------------------


def test_defaults_match_preregistered_values() -> None:
    settings = Settings()
    assert routing.severity_weights(settings) == routing.MQM_SEVERITY_WEIGHT
    assert settings.mqm_weight_critical == 25.0
    assert settings.mqm_weight_major == 5.0
    assert settings.mqm_weight_minor == 1.0
    assert settings.mqm_weight_cosmetic == 0.0
    assert settings.mqm_fail_threshold == 10.0
    assert settings.confidence_threshold == 0.6
    assert settings.minor_issue_threshold == 3
    assert routing.MQM_SEVERITY_WEIGHT == {
        QaSeverity.CRITICAL: 25.0,
        QaSeverity.MAJOR: 5.0,
        QaSeverity.MINOR: 1.0,
        QaSeverity.COSMETIC: 0.0,
    }
    assert routing.MQM_FAIL_THRESHOLD == 10.0
    assert routing.CONFIDENCE_THRESHOLD == 0.6
    assert routing.MINOR_ISSUE_THRESHOLD == 3


def test_routing_outcomes_unchanged_without_override() -> None:
    assert (
        routing.route([_ok()], JudgeResult(issues=[], confidence=0.59))
        == RoutingDecision.FLAGGED
    )
    assert (
        routing.route([_ok()], JudgeResult(issues=[], confidence=0.6))
        == RoutingDecision.ACCEPTED
    )
    minors = [_issue(QaSeverity.MINOR) for _ in range(3)]
    assert (
        routing.route([_ok()], JudgeResult(issues=minors, confidence=0.9))
        == RoutingDecision.ACCEPTED
    )


def test_confidence_threshold_override_via_settings() -> None:
    judge = JudgeResult(issues=[], confidence=0.9)
    strict = Settings(confidence_threshold=0.95)
    loose = Settings(confidence_threshold=0.5)
    assert routing.route([_ok()], judge, settings=strict) == RoutingDecision.FLAGGED
    assert routing.route([_ok()], judge, settings=loose) == RoutingDecision.ACCEPTED


def test_minor_threshold_override_via_settings() -> None:
    judge = JudgeResult(
        issues=[_issue(QaSeverity.MINOR) for _ in range(2)], confidence=0.9
    )
    strict = Settings(minor_issue_threshold=1)
    assert routing.route([_ok()], judge, settings=strict) == RoutingDecision.FLAGGED
    statuses = routing.segment_statuses(["s1"], [], judge, settings=strict)
    assert statuses["s1"] == RoutingDecision.FLAGGED
    assert routing.segment_statuses(["s1"], [], judge)["s1"] == RoutingDecision.ACCEPTED


def test_score_weights_and_fail_threshold_override_via_settings() -> None:
    major = JudgeResult(issues=[_issue(QaSeverity.MAJOR)], confidence=0.9)
    assert routing.score(major) == 0.5
    assert routing.score(major, settings=Settings(mqm_weight_major=10.0)) == 0.0
    assert routing.score(major, settings=Settings(mqm_fail_threshold=20.0)) == 0.75
    assert (
        routing.score(
            major, settings=Settings(mqm_weight_major=0.0)
        )
        == 1.0
    )


# ---------------------------------------------------------------------------
# Sélection entre deux candidats d'une fenêtre (seconde chance) : on garde le
# meilleur candidat, jamais contre le verdict du juge (ordre accepted > flagged
# > repair ; à décision égale, le plus de segments `accepted` ; puis le score ;
# sinon statu quo).
# ---------------------------------------------------------------------------


def test_is_better_decision_outranks_score() -> None:
    """Un `accepted` l'emporte sur un `flagged` même avec un score inférieur."""
    assert routing.is_better(
        RoutingDecision.ACCEPTED, 0.4, RoutingDecision.FLAGGED, 0.95,
        candidate_accepted=1, baseline_accepted=1,
    )
    assert not routing.is_better(
        RoutingDecision.FLAGGED, 0.95, RoutingDecision.ACCEPTED, 0.4,
        candidate_accepted=1, baseline_accepted=1,
    )


def test_is_better_never_against_the_judge() -> None:
    """Jamais contre le verdict du juge : un score plus haut ne rattrape pas une
    décision moins bonne."""
    assert not routing.is_better(
        RoutingDecision.REPAIR, 1.0, RoutingDecision.FLAGGED, 0.2,
        candidate_accepted=5, baseline_accepted=0,
    )
    assert not routing.is_better(
        RoutingDecision.FLAGGED, 1.0, RoutingDecision.ACCEPTED, 0.2,
        candidate_accepted=0, baseline_accepted=5,
    )
    assert routing.is_better(
        RoutingDecision.FLAGGED, 0.2, RoutingDecision.REPAIR, 1.0,
        candidate_accepted=0, baseline_accepted=5,
    )


def test_is_better_same_decision_higher_score() -> None:
    """À décision et compte d'acceptés égaux : le `routing.score()` le plus haut l'emporte."""
    assert routing.is_better(
        RoutingDecision.FLAGGED, 0.7, RoutingDecision.FLAGGED, 0.6,
        candidate_accepted=3, baseline_accepted=3,
    )
    assert not routing.is_better(
        RoutingDecision.FLAGGED, 0.6, RoutingDecision.FLAGGED, 0.7,
        candidate_accepted=3, baseline_accepted=3,
    )


def test_is_better_accepted_count_outranks_score() -> None:
    """B-3 §6 (constat T8) : à décision égale, le nombre de segments `accepted`
    départage **avant** le score — améliorer 1 segment et en dégrader 5 n'est
    pas une amélioration."""
    assert not routing.is_better(
        RoutingDecision.FLAGGED, 0.9, RoutingDecision.FLAGGED, 0.6,
        candidate_accepted=1, baseline_accepted=5,
    )
    assert routing.is_better(
        RoutingDecision.FLAGGED, 0.6, RoutingDecision.FLAGGED, 0.9,
        candidate_accepted=5, baseline_accepted=1,
    )


def test_is_better_requires_the_configured_score_margin() -> None:
    """Une amélioration infime ne remplace pas un candidat déjà publié."""
    assert not routing.is_better(
        RoutingDecision.FLAGGED, 0.64, RoutingDecision.FLAGGED, 0.6,
        candidate_accepted=2, baseline_accepted=2, min_gain=0.05,
    )
    assert routing.is_better(
        RoutingDecision.FLAGGED, 0.65, RoutingDecision.FLAGGED, 0.6,
        candidate_accepted=2, baseline_accepted=2, min_gain=0.05,
    )


def test_is_better_tie_keeps_baseline() -> None:
    """À stricte égalité : statu quo — le candidat initial est conservé."""
    assert not routing.is_better(
        RoutingDecision.FLAGGED, 0.5, RoutingDecision.FLAGGED, 0.5,
        candidate_accepted=2, baseline_accepted=2,
    )
    assert not routing.is_better(
        RoutingDecision.ACCEPTED, 1.0, RoutingDecision.ACCEPTED, 1.0,
        candidate_accepted=4, baseline_accepted=4,
    )
    assert not routing.is_better(
        RoutingDecision.REPAIR, 0.3, RoutingDecision.REPAIR, 0.3,
        candidate_accepted=0, baseline_accepted=0,
    )


def test_is_better_unjudged_candidate_never_replaces_scored_baseline() -> None:
    """Juge indisponible (`None`) : pas de gagnant fabriqué.

    Un candidat non noté ne remplace jamais une référence notée, même si sa
    décision déterministe est meilleure — sinon un `accepted` non jugé ferait
    perdre les défauts du `flagged` jugé.
    """
    assert not routing.is_better(
        RoutingDecision.ACCEPTED, None, RoutingDecision.FLAGGED, 0.9,
        candidate_accepted=4, baseline_accepted=0,
    )
    # Les deux non notés : décision et acceptés restent départageurs.
    assert routing.is_better(
        RoutingDecision.ACCEPTED, None, RoutingDecision.FLAGGED, None,
        candidate_accepted=4, baseline_accepted=0,
    )
    assert not routing.is_better(
        RoutingDecision.FLAGGED, None, RoutingDecision.FLAGGED, None,
        candidate_accepted=4, baseline_accepted=4,
    )


# ---------------------------------------------------------------------------
# Verdict par segment (B-3) : accepted / flagged par segment, jamais de
# `repair` au niveau segment — le routage de réparation reste de fenêtre.
# ---------------------------------------------------------------------------


def test_segment_statuses_localizes_the_verdict() -> None:
    """Chaque segment porte le verdict de **ses** issues + suspects (B-3 §5)."""
    judge = JudgeResult(
        issues=[
            _issue(QaSeverity.MAJOR, segment_id="s1"),
            _issue(QaSeverity.MINOR, segment_id="s2"),
        ],
        confidence=0.9,
    )
    statuses = routing.segment_statuses(["s1", "s2", "s3"], [], judge)
    assert statuses["s1"] == RoutingDecision.FLAGGED, "issue major → flaggé"
    assert statuses["s2"] == RoutingDecision.ACCEPTED, "un minor seul reste sous seuil"
    assert statuses["s3"] == RoutingDecision.ACCEPTED, "aucun signal → accepté"


def test_segment_statuses_minors_over_threshold_flag() -> None:
    issues = [
        _issue(QaSeverity.MINOR, segment_id="s1")
        for _ in range(routing.MINOR_ISSUE_THRESHOLD + 1)
    ]
    statuses = routing.segment_statuses(["s1"], [], JudgeResult(issues=issues, confidence=0.9))
    assert statuses["s1"] == RoutingDecision.FLAGGED


def test_blocking_failure_without_segments_never_repairs_the_whole_window() -> None:
    """An unnamed blocking failure (no segment_ids) degrades to warning: no repair
    target, so the bounded repair loop cannot touch or loop the whole window."""
    failing = DeterministicCheck(
        name="target_language_id",
        passed=False,
        severity=CheckSeverity.BLOCKING,
        segment_ids=[],
    )
    assert routing.route([failing], None) == RoutingDecision.REPAIR
    assert routing.repair_targets(["s1", "s2"], [], [failing]) == []
    assert (
        routing.repair_targets(["s1", "s2"], [], [failing], risk_segments=["s2"])
        == ["s2"]
    )


def test_segment_statuses_named_suspect_flags_only_it() -> None:
    failing = DeterministicCheck(name="numbers", passed=False, segment_ids=["s2"])
    statuses = routing.segment_statuses(["s1", "s2"], [failing], None)
    assert statuses["s1"] == RoutingDecision.ACCEPTED
    assert statuses["s2"] == RoutingDecision.FLAGGED


def test_segment_statuses_unnamed_failure_flags_the_window() -> None:
    """Un échec sans suspect nommé flagge la fenêtre entière (B-6 : un échec
    déterministe ne donne jamais `accepted`)."""
    failing = DeterministicCheck(name="alignment", passed=False, segment_ids=[])
    statuses = routing.segment_statuses(["s1", "s2"], [failing], None)
    assert set(statuses.values()) == {RoutingDecision.FLAGGED}


def test_segment_statuses_unlocalizable_doubt_flags_the_window() -> None:
    """Verdict de fenêtre défavorable sans signal localisable : la fenêtre entière
    reste douteuse (confiance du juge basse) — aucun `accepted` sous un verdict
    de fenêtre `flagged` (graduation B-6), la seconde chance reprend la fenêtre."""
    judge = JudgeResult(issues=[], confidence=0.3)
    statuses = routing.segment_statuses(["s1", "s2"], [], judge)
    assert set(statuses.values()) == {RoutingDecision.FLAGGED}


def test_segment_statuses_localized_signal_spares_clean_segments() -> None:
    """Un signal **localisé** (même `minor` sous seuil) ne doute que de son
    segment : les segments sans signal restent `accepted` (B-3 §3 — les cibles
    de seconde chance sont focalisées, jamais les segments propres)."""
    judge = JudgeResult(
        issues=[_issue(QaSeverity.MINOR, segment_id="s2")], confidence=0.3
    )
    statuses = routing.segment_statuses(["s1", "s2"], [], judge)
    assert statuses["s1"] == RoutingDecision.ACCEPTED
    assert statuses["s2"] == RoutingDecision.ACCEPTED
