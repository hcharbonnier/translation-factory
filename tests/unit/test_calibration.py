"""Tests de la calibration du juge (C2.1) : accord, kappa, seuil suggéré."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from factory.evaluation import calibration
from factory.models.qa import (
    DeterministicCheck,
    JudgeResult,
    QaCategory,
    QaIssue,
    QaSeverity,
    RoutingDecision,
)


def _annot(
    index: int,
    human: RoutingDecision,
    confidence: float,
    *,
    issues: list[QaIssue] | None = None,
    checks: tuple[DeterministicCheck, ...] = (),
    passes: tuple[calibration.PassVotes, ...] = (),
) -> calibration.AnnotatedSegment:
    return calibration.AnnotatedSegment(
        segment_id=f"w1.c0001.p{index:05d}",
        human=human,
        judge=JudgeResult(issues=issues or [], confidence=confidence),
        deterministic=checks,
        passes=passes,
    )


def _clean(n: int, human: RoutingDecision, confidence: float) -> list[calibration.AnnotatedSegment]:
    return [_annot(i, human, confidence) for i in range(n)]


def test_requires_minimum_annotated_set() -> None:
    """< 30 segments annotés : pas de mesure d'accord (aucune valeur statistique)."""
    small = _clean(29, RoutingDecision.ACCEPTED, 0.9)
    with pytest.raises(calibration.CalibrationError):
        calibration.agreement(small, 0.5)
    with pytest.raises(calibration.CalibrationError):
        calibration.suggest_confidence_threshold(small)


def test_perfect_agreement() -> None:
    data = _clean(15, RoutingDecision.ACCEPTED, 0.9) + _clean(15, RoutingDecision.FLAGGED, 0.1)
    report = calibration.agreement(data, 0.5)
    assert report.n == 30
    assert report.accuracy == 1.0
    assert report.kappa == 1.0
    assert report.confusion["accepted"]["accepted"] == 15
    assert report.confusion["flagged"]["flagged"] == 15


def test_kappa_hand_computed() -> None:
    """Cas vérifiable à la main : 20/30 d'exactitude, kappa = 0 (accord = hasard)."""
    # Tous humain `accepted` ; le juge machine décide `accepted` si confiance ≥ 0.5.
    data = _clean(20, RoutingDecision.ACCEPTED, 0.9) + _clean(10, RoutingDecision.ACCEPTED, 0.1)
    report = calibration.agreement(data, 0.5)
    assert report.accuracy == pytest.approx(20 / 30)
    assert report.kappa == pytest.approx(0.0)
    assert report.confusion["accepted"]["flagged"] == 10


def test_kappa_undefined_single_class() -> None:
    """Classe unique des deux côtés : kappa **indéfini** (None), jamais « parfait »."""
    data = _clean(30, RoutingDecision.ACCEPTED, 0.9)
    report = calibration.agreement(data, 0.5)
    assert report.accuracy == 1.0
    assert report.kappa is None
    text = calibration.format_report(report, 0.5)
    assert "kappa de Cohen : indéfini" in text
    threshold, swept = calibration.suggest_confidence_threshold(data)
    assert threshold == pytest.approx(0.6), "départagé par la proximité du seuil opérationnel"
    assert swept.kappa is None


def test_operational_threshold_override_is_used() -> None:
    """Le seuil operationnel vient des reglages, jamais fige a la constante."""
    data = _clean(30, RoutingDecision.ACCEPTED, 0.9)
    report = calibration.agreement(data, 0.5)
    text = calibration.format_report(report, 0.5, operational_threshold=0.42)
    assert "opérationnel : 0.42" in text
    threshold, _ = calibration.suggest_confidence_threshold(data, operational_threshold=0.8)
    assert threshold == pytest.approx(0.8), "egalite departagee par le seuil fourni"


def test_suggest_confidence_threshold_maximizes_agreement() -> None:
    """Le seuil suggéré sépare au mieux les décisions humaines du jeu annoté.

    Ici la frontière est entre 0.7 et 0.9 : le seuil opérationnel (0.6) rate la
    moitié des cas ; le recalibrage doit remonter le seuil.
    """
    data = _clean(15, RoutingDecision.ACCEPTED, 0.9) + _clean(15, RoutingDecision.FLAGGED, 0.7)
    default = calibration.agreement(data, calibration.routing.CONFIDENCE_THRESHOLD)
    assert default.accuracy == pytest.approx(0.5), "le seuil courant sépare mal"
    threshold, report = calibration.suggest_confidence_threshold(data)
    assert report.accuracy == 1.0 and report.kappa == 1.0
    assert 0.7 < threshold <= 0.9
    assert threshold == pytest.approx(0.75), "candidat le plus proche du seuil opérationnel"


def test_suggest_threshold_with_major_issues_is_stable() -> None:
    """Une issue majoritaire force `repair` quel que soit le seuil (règle inchangée)."""
    data = []
    for i in range(30):
        issues = (
            [
                QaIssue(
                    segment_id=f"w1.c0001.p{i:05d}",
                    category=QaCategory.ACCURACY,
                    severity=QaSeverity.MAJOR,
                    description="omission",
                )
            ]
            if i < 15
            else []
        )
        human = RoutingDecision.REPAIR if i < 15 else RoutingDecision.ACCEPTED
        data.append(_annot(i, human, 0.9, issues=issues))
    threshold, report = calibration.suggest_confidence_threshold(data)
    assert report.accuracy == 1.0 and report.kappa == 1.0
    assert threshold == pytest.approx(0.6), (
        "les issues majoritaires ne dépendent pas du seuil : "
        "tie-break exact sur le seuil opérationnel (0.6)"
    )


def test_machine_respects_deterministic_failures() -> None:
    """Un échec déterministe calibre en `repair` côté machine, quel que soit le juge.

    La calibration passe par `routing.route` **avec** les checks du segment :
    la règle opérationnelle renvoie `repair` sur tout échec déterministe avant
    même de consulter le juge.
    """
    failing = (
        DeterministicCheck(name="names", passed=False, details="terme absent"),
    )
    data = [
        _annot(i, RoutingDecision.REPAIR, 0.9, checks=failing) for i in range(15)
    ] + _clean(15, RoutingDecision.ACCEPTED, 0.9)
    for threshold in (0.0, 0.5, 0.9):
        report = calibration.agreement(data, threshold)
        assert report.accuracy == 1.0
        assert report.confusion["repair"]["repair"] == 15
        assert report.confusion["accepted"]["accepted"] == 15
    threshold, swept = calibration.suggest_confidence_threshold(data)
    assert swept.accuracy == 1.0
    assert threshold == pytest.approx(0.6), "les échecs déterministes ne dépendent pas du seuil"
    # Contrôle : sans checks, la seule règle du juge ne produit pas `repair`.
    control = [
        _annot(i, RoutingDecision.REPAIR, 0.9) for i in range(15)
    ] + _clean(15, RoutingDecision.ACCEPTED, 0.9)
    assert calibration.agreement(control, 0.5).accuracy == 0.5


def test_load_annotations_jsonl(tmp_path: Path) -> None:
    path = tmp_path / "ann.jsonl"
    lines = [
        json.dumps(
            {
                "segment_id": "w1.c0001.p00001",
                "human": "accepted",
                "issues": [],
                "confidence": 0.9,
            }
        ),
        json.dumps(
            {
                "segment_id": "w1.c0001.p00002",
                "human": "repair",
                "confidence": 0.4,
                "issues": [
                    {
                        "segment_id": "w1.c0001.p00002",
                        "category": "terminology",
                        "severity": "major",
                        "description": "terme non respecté",
                    }
                ],
            }
        ),
    ]
    path.write_text("\n".join(lines), encoding="utf-8")
    data = calibration.load_annotations(path)
    assert len(data) == 2
    assert data[0].human == RoutingDecision.ACCEPTED
    assert data[1].judge.issues[0].category == QaCategory.TERMINOLOGY
    assert data[1].judge.issues[0].severity == QaSeverity.MAJOR
    assert data[0].deterministic == (), "`checks` absent → aucun contrôle déterministe"


def test_load_annotations_parses_deterministic_checks(tmp_path: Path) -> None:
    """Schéma JSONL étendu : `checks` porte les contrôles déterministes du segment."""
    path = tmp_path / "ann.jsonl"
    lines = [
        json.dumps(
            {
                "segment_id": "w1.c0001.p00001",
                "human": "repair",
                "confidence": 0.9,
                "issues": [],
                "checks": [{"name": "names", "passed": False, "details": "terme absent"}],
            }
        ),
        json.dumps(
            {
                "segment_id": "w1.c0001.p00002",
                "human": "accepted",
                "confidence": 0.9,
                "issues": [],
                "checks": [{"name": "alignment", "passed": True}],
            }
        ),
    ]
    path.write_text("\n".join(lines), encoding="utf-8")
    data = calibration.load_annotations(path)
    assert data[0].deterministic[0].name == "names"
    assert data[0].deterministic[0].passed is False
    assert data[1].deterministic == (DeterministicCheck(name="alignment", passed=True),)


def test_load_annotations_rejects_bad_lines(tmp_path: Path) -> None:
    path = tmp_path / "ann.jsonl"
    path.write_text('{"human": "accepted"}\n', encoding="utf-8")
    with pytest.raises(calibration.CalibrationError):
        calibration.load_annotations(path)


def test_format_report_documents_agreement() -> None:
    data = _clean(15, RoutingDecision.ACCEPTED, 0.9) + _clean(15, RoutingDecision.FLAGGED, 0.1)
    report = calibration.agreement(data, 0.5)
    text = calibration.format_report(report, 0.5)
    assert "kappa de Cohen : 1.000" in text
    assert "seuil de confiance : 0.50" in text


# --- V-8 (H9, H14) : fiabilité de la confiance, ECE, désaccord inter-passes ---


def _votes_major(index: int) -> tuple[calibration.PassVotes, ...]:
    """Trois passes dont une seule signale un défaut `major+` : dissidence 1/3."""
    sid = f"w1.c0001.p{index:05d}"
    key = (sid, "accuracy", "major")
    return (
        calibration.PassVotes(issue_keys=(key,)),
        calibration.PassVotes(issue_keys=()),
        calibration.PassVotes(issue_keys=()),
    )


def test_reliability_table_known_ece() -> None:
    """30 segments à 0,9 dont 12 acceptés : taux réel 0,4, ECE = |0,9 − 0,4| = 0,5 —
    la confiance auto-déclarée survend la réalité, l'ECE le chiffre."""
    data = _clean(12, RoutingDecision.ACCEPTED, 0.9) + _clean(
        18, RoutingDecision.FLAGGED, 0.9
    )
    table = calibration.reliability_table(data)
    assert table.n == 30
    assert table.ece == pytest.approx(0.5)
    assert table.to_dict()["calibrated"] is False, "0,5 > seuil pré-enregistré 0,10"
    top = table.bins[-1]
    assert (top.lo, top.hi) == (0.8, 1.0)
    assert top.n == 30
    assert top.accepted_rate == pytest.approx(0.4)
    assert all(b.n == 0 for b in table.bins[:-1])


def test_reliability_table_calibrated_case() -> None:
    """Bin [0.4, 0.6) : confiance moyenne 0,5, 15/30 acceptés → ECE nul."""
    data = _clean(15, RoutingDecision.ACCEPTED, 0.5) + _clean(
        15, RoutingDecision.FLAGGED, 0.5
    )
    table = calibration.reliability_table(data)
    assert table.ece == pytest.approx(0.0)
    assert table.to_dict()["calibrated"] is True


def test_reliability_requires_minimum_annotated_set() -> None:
    with pytest.raises(calibration.CalibrationError):
        calibration.reliability_table(_clean(29, RoutingDecision.ACCEPTED, 0.9))


def test_compare_discriminants_tie_when_both_perfect() -> None:
    """Confiance et désaccord tous deux justes : H14 n'est pas tranché en
    faveur du désaccord (strictement meilleur, pas égal)."""
    data = []
    for i in range(15):
        data.append(_annot(i, RoutingDecision.ACCEPTED, 0.9, passes=(
            calibration.PassVotes(issue_keys=()),) * 3))
    for i in range(15, 30):
        data.append(_annot(i, RoutingDecision.FLAGGED, 0.4, passes=_votes_major(i)))
    comparison = calibration.compare_discriminants(data, confidence_threshold=0.6)
    assert comparison.n == 30
    for report in (comparison.confidence, comparison.disagreement):
        assert report.precision == pytest.approx(1.0)
        assert report.recall == pytest.approx(1.0)
        assert report.balanced_accuracy == pytest.approx(1.0)
    assert comparison.disagreement_better is False


def test_compare_discriminants_disagreement_beats_miscalibrated_confidence() -> None:
    """H14 : confiance survendue (tout à 0,9 → aucun signal), désaccord net →
    seul le désaccord retrouve ce que l'humain n'accepte pas."""
    data = []
    for i in range(15):
        data.append(_annot(i, RoutingDecision.ACCEPTED, 0.9, passes=(
            calibration.PassVotes(issue_keys=()),) * 3))
    for i in range(15, 30):
        data.append(_annot(i, RoutingDecision.FLAGGED, 0.9, passes=_votes_major(i)))
    comparison = calibration.compare_discriminants(data, confidence_threshold=0.6)
    assert comparison.confidence.flagged == 0
    assert comparison.confidence.recall == 0.0
    assert comparison.disagreement.recall == pytest.approx(1.0)
    assert comparison.disagreement.precision == pytest.approx(1.0)
    assert comparison.disagreement_better is True


def test_compare_discriminants_excludes_lines_without_votes() -> None:
    """Sans votes V-8a, une ligne sort du dénominateur — jamais supposée
    d'accord ; le garde de taille s'applique au jeu entier."""
    data = _clean(30, RoutingDecision.ACCEPTED, 0.9)
    data[0] = _annot(0, RoutingDecision.FLAGGED, 0.4, passes=_votes_major(0))
    comparison = calibration.compare_discriminants(data, confidence_threshold=0.6)
    assert comparison.n == 1
    assert comparison.disagreement.flagged == 1


def test_load_annotations_parses_passes(tmp_path: Path) -> None:
    """V-8 : `passes` porte les votes par passe (clés restreintes, `None` pré-V-8a)."""
    path = tmp_path / "ann.jsonl"
    path.write_text(
        json.dumps(
            {
                "segment_id": "w1.c0001.p00001",
                "human": "flagged",
                "confidence": 0.4,
                "issues": [],
                "passes": [
                    {"batch_index": 0, "issue_keys": [["w1.c0001.p00001", "accuracy", "major"]]},
                    {"batch_index": 0, "issue_keys": []},
                    {"batch_index": 0, "issue_keys": None},
                ],
            }
        ),
        encoding="utf-8",
    )
    data = calibration.load_annotations(path)
    assert data[0].passes[0].issue_keys == (("w1.c0001.p00001", "accuracy", "major"),)
    assert data[0].passes[1].issue_keys == ()
    assert data[0].passes[2].issue_keys is None, "passe pré-V-8a : inconnue, jamais supposée"


def test_format_reliability_and_discriminants_documentable() -> None:
    data = [
        _annot(i, RoutingDecision.ACCEPTED, 0.9, passes=(
            calibration.PassVotes(issue_keys=()),) * 3)
        for i in range(15)
    ] + [
        _annot(i, RoutingDecision.FLAGGED, 0.9, passes=_votes_major(i))
        for i in range(15, 30)
    ]
    table = calibration.reliability_table(data)
    text = calibration.format_reliability(table)
    assert "ece : 0.400" in text, "15/30 acceptés à 0,9 : |0,9 − 0,5| = 0,4"
    assert "non calibré" in text
    comparison = calibration.compare_discriminants(data, confidence_threshold=0.6)
    text14 = calibration.format_discriminants(comparison)
    assert "H14 : le désaccord inter-passes discrimine mieux" in text14


# --- B-8 : balayage des seuils, modes de confirmation, H15, capacité ---------


def _issue(index: int, severity: QaSeverity) -> QaIssue:
    return QaIssue(
        segment_id=f"w1.c0001.p{index:05d}",
        category=QaCategory.ACCURACY,
        severity=severity,
        description="",
    )


def test_replay_machine_penalty_rule() -> None:
    """Règle de rejeu B-8 : l'escalade `repair` est une **pénalité**
    (poids ≥ seuil d'échec) — la différence documentée avec `route`
    (coupes de sévérité) ; les autres branches sont identiques."""
    major = _issue(0, QaSeverity.MAJOR)
    item = _annot(0, RoutingDecision.REPAIR, 0.9, issues=[major])
    params = calibration.ThresholdParams()  # (25, 5, 1, 0) seuil 10, confiance 0,6
    assert calibration._replay_machine(item, params) == RoutingDecision.ACCEPTED, (
        "5 < 10 : un major isolé n'escalade pas — documenté contre route()"
    )
    strict = calibration.ThresholdParams(fail_threshold=5.0)
    assert calibration._replay_machine(item, strict) == RoutingDecision.REPAIR
    heavy = calibration.ThresholdParams(weight_major=10.0)
    assert calibration._replay_machine(item, heavy) == RoutingDecision.REPAIR
    blocked = _annot(
        1, RoutingDecision.REPAIR, 0.9,
        checks=(DeterministicCheck(name="alignment", passed=False),),
    )
    assert calibration._replay_machine(blocked, params) == RoutingDecision.REPAIR


def test_mode_issues_reconstruction_from_votes() -> None:
    """Modes de confirmation reconstruits depuis les votes V-8a (B-8)."""
    escalation = (
        calibration.PassVotes(issue_keys=(("w1.c0001.p00000", "accuracy", "major"),)),
        calibration.PassVotes(issue_keys=(("w1.c0001.p00000", "accuracy", "minor"),)),
        calibration.PassVotes(issue_keys=(("w1.c0001.p00000", "accuracy", "minor"),)),
    )
    confirmed = _annot(
        0, RoutingDecision.FLAGGED, 0.9, passes=escalation, issues=[_issue(0, QaSeverity.MAJOR)]
    )
    actuel = calibration._mode_issues(confirmed, "actuel")
    assert [i.severity for i in actuel] == [QaSeverity.MAJOR]
    plancher = calibration._mode_issues(confirmed, "plancher")
    assert [(i.severity, i.needs_confirmation) for i in plancher] == [
        (QaSeverity.MAJOR, True)
    ], "escalade à minorité : conservée, marquée pour la confirmation"
    majorite = calibration._mode_issues(confirmed, "majorité")
    assert [i.severity for i in majorite] == [QaSeverity.MINOR], (
        "majorité stricte : le niveau majoritaire tombe (agrégation sans perte)"
    )
    # Plancher `critical` hors majorité (1/3 votes) : la majorité l'écarte.
    floor_votes = (
        calibration.PassVotes(issue_keys=(("w1.c0001.p00001", "accuracy", "critical"),)),
        calibration.PassVotes(issue_keys=()),
        calibration.PassVotes(issue_keys=()),
    )
    floor_item = _annot(1, RoutingDecision.FLAGGED, 0.9, passes=floor_votes)
    assert len(calibration._mode_issues(floor_item, "plancher")) == 1
    assert calibration._mode_issues(floor_item, "majorité") == []


def test_sweep_thresholds_finds_data_agreeing_candidate() -> None:
    """Balayage B-8 : le jeu où « major → repair » et « rien → accepted » est
    retrouvé ; le tri déterministe garde le candidat le plus proche du jeu
    opérationnel (poids 25/5/1/0, mode actuel)."""
    data = []
    for i in range(15):
        data.append(_annot(i, RoutingDecision.ACCEPTED, 0.9))
    for i in range(15, 30):
        data.append(_annot(i, RoutingDecision.REPAIR, 0.9, issues=[_issue(i, QaSeverity.MAJOR)]))
    sweep = calibration.sweep_thresholds(data)
    assert sweep.n_dev == 30
    grid = (
        len(calibration.SWEEP_WEIGHTS)
        * len(calibration.SWEEP_FAIL_THRESHOLDS)
        * len(calibration.SWEEP_CONFIDENCE)
        * len(calibration.CONFIRM_MODES)
    )
    assert sweep.tested == grid
    best = sweep.best
    assert best.dev.kappa == pytest.approx(1.0)
    assert best.params == calibration.ThresholdParams(
        weight_critical=25.0,
        weight_major=5.0,
        weight_minor=1.0,
        weight_cosmetic=0.0,
        fail_threshold=5.0,
        confidence_threshold=0.6,
        confirm_mode="actuel",
    ), "à κ égal, le plus proche du jeu opérationnel (seuil d'échec 5 = poids major)"
    again = calibration.sweep_thresholds(data)
    assert again.best == best, "balayage déterministe"


def test_confirmation_precision_alignment() -> None:
    """H15 : confirmés vs jugement humain — au segment (étiquettes du jeu)."""
    floor_votes = (
        calibration.PassVotes(issue_keys=(("w1.c0001.p00000", "accuracy", "critical"),)),
        calibration.PassVotes(issue_keys=()),
        calibration.PassVotes(issue_keys=()),
    )
    confirmed_kept = _annot(
        0, RoutingDecision.REPAIR, 0.9, passes=floor_votes, issues=[_issue(0, QaSeverity.CRITICAL)]
    )
    confirmed_bad = _annot(
        1, RoutingDecision.ACCEPTED, 0.9,
        passes=(
            calibration.PassVotes(issue_keys=(("w1.c0001.p00001", "accuracy", "critical"),)),
            calibration.PassVotes(issue_keys=()),
            calibration.PassVotes(issue_keys=()),
        ),
        issues=[_issue(1, QaSeverity.CRITICAL)],
    )
    infirmed_right = _annot(
        2, RoutingDecision.ACCEPTED, 0.9,
        passes=(
            calibration.PassVotes(issue_keys=(("w1.c0001.p00002", "accuracy", "critical"),)),
            calibration.PassVotes(issue_keys=()),
            calibration.PassVotes(issue_keys=()),
        ),
        issues=[],
    )
    data = [confirmed_kept, confirmed_bad, infirmed_right] + [
        _annot(i, RoutingDecision.ACCEPTED, 0.9) for i in range(3, 30)
    ]
    report = calibration.confirmation_precision(data)
    assert report.n_with_votes == 3
    assert report.confirmed_defects == 2
    assert report.confirmed_segments == 2
    assert report.confirmed_alignment == pytest.approx(0.5), (
        "un confirmé sur deux est contredit par l'humain"
    )
    assert report.infirmed_defects == 1
    assert report.infirmed_alignment == pytest.approx(1.0)


def test_agreement_major_bar_ignores_minors() -> None:
    """Barre majeure (D-J8) : la question est « défaut majeur ? » — mineurs,
    warnings et confiance sont hors décision ; κ mesuré sur cette question."""
    major = _issue(0, QaSeverity.MAJOR)
    minor = _issue(1, QaSeverity.MINOR)
    data = [
        _annot(0, RoutingDecision.REPAIR, 0.9, issues=[major]),
        _annot(1, RoutingDecision.ACCEPTED, 0.9, issues=[minor]),
        _annot(2, RoutingDecision.ACCEPTED, 0.9),
        _annot(
            3,
            RoutingDecision.REPAIR,
            0.9,
            checks=(DeterministicCheck(name="alignment", passed=False),),
        ),
    ] + [
        _annot(i, RoutingDecision.ACCEPTED, 0.9) for i in range(4, 30)
    ]
    report = calibration.agreement(data, bar="major")
    assert report.accuracy == pytest.approx(1.0), (
        "mineur → accepté, major/bloquant → repair : les deux côtés disent la même chose"
    )
    assert report.kappa == pytest.approx(1.0)
    flagged = data[0]
    assert calibration._machine_major(flagged) == RoutingDecision.REPAIR
    assert calibration._machine_major(data[1]) == RoutingDecision.ACCEPTED


def test_capacity_verdict_gate() -> None:
    """Garde de capacité (B-8) : κ minimal par paire — en dessous, pas
    d'éligibilité à porter le routage ; jamais « éligible » sans κ."""
    data = _clean(15, RoutingDecision.ACCEPTED, 0.9) + _clean(15, RoutingDecision.FLAGGED, 0.1)
    report = calibration.agreement(data, 0.5)
    assert report.kappa == pytest.approx(1.0)
    assert calibration.capacity_verdict(report, pair="zh-fr", minimum=0.6).eligible
    weak = calibration.capacity_verdict(report, pair="zh-fr", minimum=1.5)
    assert not weak.eligible
    undefined = calibration.CapacityReport(
        pair="zh-fr", kappa=None, minimum=0.6, n=30, eligible=False
    )
    assert not undefined.eligible, "jamais éligible sans kappa mesuré"
    assert "PAS éligible" in calibration.format_capacity(weak)
