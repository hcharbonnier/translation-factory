"""Tests de la calibration du juge (C2.1) : accord, kappa, seuil suggéré."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from factory.evaluation import calibration
from factory.models.qa import JudgeResult, QaCategory, QaIssue, QaSeverity, RoutingDecision


def _annot(
    index: int, human: RoutingDecision, confidence: float, *, issues: list[QaIssue] | None = None
) -> calibration.AnnotatedSegment:
    return calibration.AnnotatedSegment(
        segment_id=f"w1.c0001.p{index:05d}",
        human=human,
        judge=JudgeResult(issues=issues or [], confidence=confidence),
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
    assert threshold <= 0.9, "les issues majoritaires ne dépendent pas du seuil"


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
