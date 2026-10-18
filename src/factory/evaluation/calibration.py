"""Calibration du juge (C2.1, écart A1) : accord juge/humain et seuil de confiance.

Protocole (critère : accord mesuré et documenté) :

1. Échantillon stratifié (dialogues, action, poésie, lore dense — voir
   `evaluation/bench.py` et le protocole `AGENTS.md`) ; inclure au moins une
   œuvre témoin **peu diffusée** : les web-novels célèbres sont probablement
   dans les données d'entraînement du modèle, sinon on mesure une
   mémorisation, pas une traduction.
2. Relecture en aveugle, grille MQM **identique** pour l'humain et la machine →
   par segment : la décision humaine (`accepted` / `flagged` / `repair`) et la
   sortie agrégée du juge (`JudgeResult`), consignées dans un JSONL
   (une ligne par segment, voir `load_annotations`).
3. `suggest_confidence_threshold` balaie les seuils et retourne celui qui
   maximise l'accord (kappa de Cohen) sur le jeu annoté. Le recalibrage est
   **manuel** : l'opérateur reporte la valeur dans `qa/routing.CONFIDENCE_THRESHOLD`
   — pas de mutation automatique du code.

≥ `MIN_ANNOTATED` segments annotés, sinon `CalibrationError` : en dessous,
l'accord mesuré n'a aucune valeur statistique.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from factory.models.qa import JudgeResult, QaIssue, RoutingDecision
from factory.qa import routing

MIN_ANNOTATED = 30
CLASSES = (RoutingDecision.ACCEPTED, RoutingDecision.FLAGGED, RoutingDecision.REPAIR)


class CalibrationError(ValueError):
    """Jeu annoté insuffisant ou illisible."""


@dataclass(frozen=True)
class AnnotatedSegment:
    """Segment annoté humainement + sortie du juge correspondante.

    `judge` est la sortie agrégée du juge sur ce segment (issues + confiance) ;
    la décision machine est rendue par `routing.route` avec le seuil balayé —
    exactement la règle opérationnelle, pas une approximation.
    """

    segment_id: str
    human: RoutingDecision
    judge: JudgeResult


@dataclass(frozen=True)
class AgreementReport:
    """Accord juge/humain sur le jeu annoté."""

    n: int
    accuracy: float
    kappa: float
    confusion: dict[str, dict[str, int]]

    def to_dict(self) -> dict[str, object]:
        return {
            "n": self.n,
            "accuracy": self.accuracy,
            "kappa": self.kappa,
            "confusion": self.confusion,
        }


def load_annotations(path: str | Path) -> list[AnnotatedSegment]:
    """Charge un jeu annoté JSONL : `segment_id`, `human`, `issues`, `confidence`."""
    items: list[AnnotatedSegment] = []
    for lineno, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            raw = json.loads(line)
            items.append(
                AnnotatedSegment(
                    segment_id=str(raw["segment_id"]),
                    human=RoutingDecision(raw["human"]),
                    judge=JudgeResult(
                        issues=[QaIssue(**issue) for issue in raw.get("issues", [])],
                        confidence=float(raw.get("confidence", 0.0)),
                        notes=raw.get("notes"),
                    ),
                )
            )
        except (KeyError, ValueError, TypeError) as exc:
            raise CalibrationError(f"{path}:{lineno} : ligne illisible ({exc})") from exc
    return items


def _check_size(annotations: list[AnnotatedSegment]) -> None:
    if len(annotations) < MIN_ANNOTATED:
        raise CalibrationError(
            f"jeu annoté trop petit : {len(annotations)} < {MIN_ANNOTATED} segments"
        )


def _machine(judge: JudgeResult, threshold: float) -> RoutingDecision:
    return routing.route([], judge, confidence_threshold=threshold)


def agreement(
    annotations: list[AnnotatedSegment], threshold: float = routing.CONFIDENCE_THRESHOLD
) -> AgreementReport:
    """Exactitude + kappa de Cohen du juge vs humain à un seuil donné."""
    _check_size(annotations)
    n = len(annotations)
    confusion: dict[str, dict[str, int]] = {c.value: {d.value: 0 for d in CLASSES} for c in CLASSES}
    hits = 0
    human_counts = {c: 0 for c in CLASSES}
    machine_counts = {c: 0 for c in CLASSES}
    for item in annotations:
        machine = _machine(item.judge, threshold)
        confusion[item.human.value][machine.value] += 1
        human_counts[item.human] += 1
        machine_counts[machine] += 1
        if machine == item.human:
            hits += 1
    po = hits / n
    pe = sum((human_counts[c] / n) * (machine_counts[c] / n) for c in CLASSES)
    kappa = (po - pe) / (1 - pe) if pe < 1 else 1.0
    return AgreementReport(n=n, accuracy=po, kappa=kappa, confusion=confusion)


def suggest_confidence_threshold(
    annotations: list[AnnotatedSegment],
    candidates: list[float] | None = None,
) -> tuple[float, AgreementReport]:
    """Seuil qui maximise l'accord (kappa) sur le jeu annoté.

    Égalité de kappa : l'exactitude départage, puis la proximité avec le seuil
    opérationnel courant (`routing.CONFIDENCE_THRESHOLD`) — déterministe.
    """
    _check_size(annotations)
    thresholds = candidates if candidates is not None else [round(i * 0.05, 2) for i in range(21)]
    if not thresholds:
        raise CalibrationError("aucun seuil candidat")
    scored = [(agreement(annotations, t), t) for t in thresholds]
    best_report, best_t = max(
        scored,
        key=lambda pair: (
            pair[0].kappa,
            pair[0].accuracy,
            -abs(pair[1] - routing.CONFIDENCE_THRESHOLD),
        ),
    )
    return best_t, best_report


def format_report(report: AgreementReport, threshold: float) -> str:
    """Rend l'accord documentable (critère C2.1 : mesuré et documenté)."""
    lines = [
        f"segments annotés : {report.n}",
        f"seuil de confiance : {threshold:.2f} (opérationnel : {routing.CONFIDENCE_THRESHOLD:.2f})",
        f"exactitude : {report.accuracy:.3f}",
        f"kappa de Cohen : {report.kappa:.3f}",
        "confusion humain → machine :",
    ]
    for human, row in report.confusion.items():
        detail = " · ".join(f"{machine}={count}" for machine, count in row.items())
        lines.append(f"  {human} : {detail}")
    return "\n".join(lines)


__all__ = [
    "AgreementReport",
    "AnnotatedSegment",
    "CalibrationError",
    "MIN_ANNOTATED",
    "agreement",
    "format_report",
    "load_annotations",
    "suggest_confidence_threshold",
]
