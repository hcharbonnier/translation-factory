"""Calibration du juge (C2.1, écart A1) : accord juge/humain et seuil de confiance.

Protocole (critère : accord mesuré et documenté) :

1. Échantillon stratifié (dialogues, action, poésie, lore dense — voir
   `evaluation/bench.py` et le protocole `AGENTS.md`) ; inclure au moins une
   œuvre témoin **peu diffusée** : les web-novels célèbres sont probablement
   dans les données d'entraînement du modèle, sinon on mesure une
   mémorisation, pas une traduction.
2. Relecture en aveugle, grille MQM **identique** pour l'humain et la machine →
   par segment : la décision humaine (`accepted` / `flagged` / `repair`), la
   sortie agrégée du juge (`JudgeResult`) **et les contrôles déterministes du
   segment**, consignés dans un JSONL (une ligne par segment, schéma ci-dessous).
3. `suggest_confidence_threshold` balaie les seuils et retourne celui qui
   maximise l'accord (kappa de Cohen) sur le jeu annoté. Le recalibrage est
   **manuel** : l'opérateur reporte la valeur dans `qa/routing.CONFIDENCE_THRESHOLD`
   — pas de mutation automatique du code.
4. V-8 (H9, H14) : `reliability_table` + `ece` mesurent la calibration de la
   confiance **auto-déclarée** (une confiance honnête prédit sa propre
   fiabilité) ; `compare_discriminants` confronte le désaccord inter-passes à
   la confiance pour prédire ce que l'humain n'accepte pas — matière : les
   votes par passe (`issue_keys`, V-8a), périmètre segment (B-3).

Schéma JSONL (`load_annotations`) — une ligne par segment :

    {"segment_id": "w1.c0001.p00001", "human": "accepted|flagged|repair",
     "issues": [{"segment_id": "...", "category": "...", "severity": "...",
                 "description": "..."}],
     "confidence": 0.0, "notes": "...",
     "checks": [{"name": "...", "passed": true, "details": null,
                 "segment_ids": ["..."]}],
     "passes": [{"batch_index": 0, "issue_keys": [["seg", "cat", "sev"], ...]}]}

`checks` (optionnel, défaut vide) porte les **contrôles déterministes** du
segment (`models.qa.DeterministicCheck`) : la décision machine passe par
`qa/routing.route`, qui renvoie `repair` sur le premier échec déterministe
**avant** de consulter le juge — la calibration reproduit donc la règle
opérationnelle complète, pas la seule règle du juge. Les lignes sans `checks`
sont acceptées (calibration du juge seul). `passes` (optionnel, V-8) porte les
votes par passe restreints au segment — `issue_keys` absent/`null` = passe
antérieure à V-8a (inconnu) ; sans `passes`, `compare_discriminants` exclut la
ligne (dénominateur explicite).

Kappa de Cohen : `None` signifie « indéfini » (les deux évaluateurs n'utilisent
qu'une seule et même classe, `pe == 1`) — conventionnellement non mesurable,
jamais « parfait ». Rapporté comme « indéfini » par `format_report`.

≥ `MIN_ANNOTATED` segments annotés, sinon `CalibrationError` : en dessous,
l'accord mesuré n'a aucune valeur statistique.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from factory.models.qa import (
    DeterministicCheck,
    JudgeResult,
    QaIssue,
    RoutingDecision,
)
from factory.qa import judge as judge_mod
from factory.qa import routing

MIN_ANNOTATED = 30
CLASSES = (RoutingDecision.ACCEPTED, RoutingDecision.FLAGGED, RoutingDecision.REPAIR)

#: Tranches de confiance auto-déclarée (V-8, H9) : `[0, 0.2) … [0.8, 1.0]`
#: (borne droite de la dernière tranche fermée).
CONFIDENCE_BINS: tuple[tuple[float, float], ...] = tuple(
    (round(0.2 * i, 1), round(0.2 * (i + 1), 1)) for i in range(5)
)

#: Seuil ECE pré-enregistré (§6.3, 27/10) : au-delà, la confiance auto-déclarée
#: n'est pas calibrée — le juge n'est pas éligible à porter seul le routage.
ECE_MAX = 0.10


class CalibrationError(ValueError):
    """Jeu annoté insuffisant ou illisible."""


@dataclass(frozen=True)
class PassVotes:
    """Votes d'une passe de juge pour le segment (V-8a, périmètre B-3).

    `issue_keys` : clés `(segment_id, catégorie, sévérité)` restreintes au
    segment (les clés sans segment — fenêtre entière — restent portées) ;
    `None` = passe antérieure à V-8a (votes inconnus, jamais supposés).
    """

    batch_index: int = 0
    issue_keys: tuple[tuple[str, str, str], ...] | None = None


@dataclass(frozen=True)
class AnnotatedSegment:
    """Segment annoté humainement + sortie du juge et checks déterministes.

    `judge` est la sortie agrégée du juge sur ce segment (issues + confiance) ;
    `deterministic` porte ses contrôles déterministes (un échec y force
    `repair`). La décision machine est rendue par `routing.route(deterministic,
    judge, confidence_threshold=...)` avec le seuil balayé — exactement la
    règle opérationnelle, pas une approximation. `passes` (V-8) porte les
    votes par passe pour le désaccord inter-passes (H14).
    """

    segment_id: str
    human: RoutingDecision
    judge: JudgeResult
    deterministic: tuple[DeterministicCheck, ...] = ()
    passes: tuple[PassVotes, ...] = ()


@dataclass(frozen=True)
class AgreementReport:
    """Accord juge/humain sur le jeu annoté.

    `kappa` vaut `None` quand il est indéfini (classe unique des deux côtés,
    `pe == 1`) — voir la docstring du module.
    """

    n: int
    accuracy: float
    kappa: float | None
    confusion: dict[str, dict[str, int]]

    def to_dict(self) -> dict[str, object]:
        return {
            "n": self.n,
            "accuracy": self.accuracy,
            "kappa": self.kappa,
            "confusion": self.confusion,
        }


def load_annotations(path: str | Path) -> list[AnnotatedSegment]:
    """Charge un jeu annoté JSONL (schéma en docstring de module).

    Champs : `segment_id`, `human`, `issues`, `confidence`, `notes` optionnel,
    `checks` optionnel (contrôles déterministes du segment).
    """
    return loads_annotations(Path(path).read_text(encoding="utf-8"), source=str(path))


def loads_annotations(text: str, *, source: str = "<texte>") -> list[AnnotatedSegment]:
    """Parse un jeu annoté JSONL depuis une chaîne (upload webui)."""
    items: list[AnnotatedSegment] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            raw = json.loads(line)
            passes = tuple(
                PassVotes(
                    batch_index=int(p.get("batch_index") or 0),
                    issue_keys=(
                        tuple(
                            (str(key[0]), str(key[1]), str(key[2]))
                            for key in (p.get("issue_keys") or [])
                            if len(key) == 3
                        )
                        if p.get("issue_keys") is not None
                        else None
                    ),
                )
                for p in (raw.get("passes") or [])
            )
            items.append(
                AnnotatedSegment(
                    segment_id=str(raw["segment_id"]),
                    human=RoutingDecision(raw["human"]),
                    judge=JudgeResult(
                        issues=[QaIssue(**issue) for issue in raw.get("issues", [])],
                        confidence=float(raw.get("confidence", 0.0)),
                        notes=raw.get("notes"),
                    ),
                    deterministic=tuple(
                        DeterministicCheck(**check) for check in raw.get("checks", [])
                    ),
                    passes=passes,
                )
            )
        except (KeyError, ValueError, TypeError) as exc:
            raise CalibrationError(f"{source}:{lineno} : ligne illisible ({exc})") from exc
    return items


def _check_size(annotations: list[AnnotatedSegment]) -> None:
    if len(annotations) < MIN_ANNOTATED:
        raise CalibrationError(
            f"jeu annoté trop petit : {len(annotations)} < {MIN_ANNOTATED} segments"
        )


def _machine(item: AnnotatedSegment, threshold: float) -> RoutingDecision:
    """Décision machine : règle opérationnelle complète (`qa/routing.route`).

    Les checks déterministes du segment entrent dans le routage : un échec y
    force `repair` avant même la consultation du juge.
    """
    return routing.route(
        list(item.deterministic), item.judge, confidence_threshold=threshold
    )


def agreement(
    annotations: list[AnnotatedSegment], threshold: float = routing.CONFIDENCE_THRESHOLD
) -> AgreementReport:
    """Exactitude + kappa de Cohen du juge vs humain à un seuil donné.

    Kappa `None` si indéfini (`pe == 1` : une seule classe des deux côtés).
    """
    _check_size(annotations)
    n = len(annotations)
    confusion: dict[str, dict[str, int]] = {c.value: {d.value: 0 for d in CLASSES} for c in CLASSES}
    hits = 0
    human_counts = {c: 0 for c in CLASSES}
    machine_counts = {c: 0 for c in CLASSES}
    for item in annotations:
        machine = _machine(item, threshold)
        confusion[item.human.value][machine.value] += 1
        human_counts[item.human] += 1
        machine_counts[machine] += 1
        if machine == item.human:
            hits += 1
    po = hits / n
    pe = sum((human_counts[c] / n) * (machine_counts[c] / n) for c in CLASSES)
    kappa = (po - pe) / (1 - pe) if pe < 1 else None
    return AgreementReport(n=n, accuracy=po, kappa=kappa, confusion=confusion)


def suggest_confidence_threshold(
    annotations: list[AnnotatedSegment],
    candidates: list[float] | None = None,
) -> tuple[float, AgreementReport]:
    """Seuil qui maximise l'accord (kappa) sur le jeu annoté.

    Égalité de kappa : l'exactitude départage, puis la proximité avec le seuil
    opérationnel courant (`routing.CONFIDENCE_THRESHOLD`) — déterministe. Un
    kappa indéfini (`None`, classe unique) est classé comme 0 pour le balayage.
    """
    _check_size(annotations)
    thresholds = candidates if candidates is not None else [round(i * 0.05, 2) for i in range(21)]
    if not thresholds:
        raise CalibrationError("aucun seuil candidat")
    scored = [(agreement(annotations, t), t) for t in thresholds]
    best_report, best_t = max(
        scored,
        key=lambda pair: (
            pair[0].kappa if pair[0].kappa is not None else 0.0,
            pair[0].accuracy,
            -abs(pair[1] - routing.CONFIDENCE_THRESHOLD),
        ),
    )
    return best_t, best_report


@dataclass(frozen=True)
class ReliabilityBin:
    """Une tranche de confiance auto-déclarée (V-8, H9).

    `accepted_rate` = part des segments de la tranche que l'humain a réellement
    acceptés : une confiance honnête prédit sa propre fiabilité ; l'écart entre
    `mean_confidence` et `accepted_rate` est le résidu de calibration.
    """

    lo: float
    hi: float
    n: int
    mean_confidence: float
    accepted_rate: float

    def to_dict(self) -> dict[str, object]:
        return {
            "bin": f"[{self.lo:.1f}, {self.hi:.1f}]" if self.hi < 1.0 else f"[{self.lo:.1f}, 1.0]",
            "n": self.n,
            "mean_confidence": round(self.mean_confidence, 4),
            "accepted_rate": round(self.accepted_rate, 4),
        }


@dataclass(frozen=True)
class ReliabilityTable:
    """Table de fiabilité de la confiance auto-déclarée + ECE (V-8, H9)."""

    bins: tuple[ReliabilityBin, ...]
    n: int
    ece: float

    def to_dict(self) -> dict[str, object]:
        return {
            "n": self.n,
            "ece": round(self.ece, 4),
            "ece_max": ECE_MAX,
            "calibrated": self.ece <= ECE_MAX,
            "bins": [b.to_dict() for b in self.bins],
        }


def reliability_table(annotations: list[AnnotatedSegment]) -> ReliabilityTable:
    """Tranches `[0,0.2) … [0.8,1]` de confiance → part réellement `accepted`
    selon l'humain (H9) ; `ece` = erreur de calibration espérée, pondérée par
    les effectifs des tranches, seuil pré-enregistré `ECE_MAX` (§6.3).

    Si ~90 % des segments tombent dans la dernière tranche avec un taux réellement
    accepté bien moindre, la confiance auto-déclarée est décorative : l'ECE le
    chiffre et le tranchera. Anti-faux-vert : une seule classe côté humain ne
    rend pas l'ECE nul pour autant (l'écart au taux observé reste mesuré).
    """
    _check_size(annotations)
    by_bin: list[list[tuple[float, bool]]] = [[] for _ in CONFIDENCE_BINS]
    for item in annotations:
        accepted = item.human == RoutingDecision.ACCEPTED
        for index, (lo, hi) in enumerate(CONFIDENCE_BINS):
            last = index == len(CONFIDENCE_BINS) - 1
            inside = lo <= item.judge.confidence < hi or (last and item.judge.confidence == hi)
            if inside:
                by_bin[index].append((item.judge.confidence, accepted))
                break
    bins: list[ReliabilityBin] = []
    ece = 0.0
    n = len(annotations)
    for (lo, hi), entries in zip(CONFIDENCE_BINS, by_bin, strict=True):
        if not entries:
            bins.append(ReliabilityBin(lo=lo, hi=hi, n=0, mean_confidence=0.0, accepted_rate=0.0))
            continue
        mean_conf = sum(c for c, _a in entries) / len(entries)
        accepted_rate = sum(1 for _c, a in entries if a) / len(entries)
        bins.append(
            ReliabilityBin(
                lo=lo, hi=hi, n=len(entries),
                mean_confidence=mean_conf, accepted_rate=accepted_rate,
            )
        )
        ece += (len(entries) / n) * abs(mean_conf - accepted_rate)
    return ReliabilityTable(bins=tuple(bins), n=n, ece=ece)


@dataclass(frozen=True)
class DiscriminantReport:
    """Un discriminateur binaire (« ce segment pose problème ») face à l'humain.

    Le signal attendu = « l'humain n'a **pas** accepté » (`flagged` ou `repair`).
    `precision`/`recall`/`balanced_accuracy` sont `None` quand leur
    dénominateur est nul (aucun signal, aucune vérité) — jamais 0 par magie.
    """

    name: str
    flagged: int
    precision: float | None
    recall: float | None
    balanced_accuracy: float | None

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "flagged": self.flagged,
            "precision": None if self.precision is None else round(self.precision, 4),
            "recall": None if self.recall is None else round(self.recall, 4),
            "balanced_accuracy": (
                None if self.balanced_accuracy is None else round(self.balanced_accuracy, 4)
            ),
        }


@dataclass(frozen=True)
class DiscriminantComparison:
    """H14 : désaccord inter-passes vs confiance auto-déclarée.

    `n` = segments **avec votes V-8a** — les lignes sans `passes` sont exclues
    du dénominateur (jamais supposées d'accord). Le verdict H14
    (`disagreement_better`) compare les exactitudes balancées ; il est
    `None` si l'une des deux n'est pas mesurable.
    """

    n: int
    confidence: DiscriminantReport
    disagreement: DiscriminantReport
    disagreement_better: bool | None

    def to_dict(self) -> dict[str, object]:
        return {
            "n": self.n,
            "confidence": self.confidence.to_dict(),
            "disagreement": self.disagreement.to_dict(),
            "disagreement_better": self.disagreement_better,
        }


def _segment_disagreement(item: AnnotatedSegment) -> float | None:
    """Désaccord inter-passes restreint au segment (V-8a, périmètre B-3).

    `None` = pas de votes exploitables (aucune passe, ou toutes antérieures
    V-8a) : jamais supposé, la ligne sort du dénominateur.
    """
    if not item.passes or all(p.issue_keys is None for p in item.passes):
        return None
    passes = [
        judge_mod.JudgePass(
            index=index,
            judge_model="",
            idempotency_key="",
            confidence=0.0,
            issue_count=0,
            batch_index=p.batch_index,
            issue_keys=p.issue_keys,
        )
        for index, p in enumerate(item.passes)
    ]
    return judge_mod.interpass_disagreement(passes)


def compare_discriminants(
    annotations: list[AnnotatedSegment],
    *,
    confidence_threshold: float = routing.CONFIDENCE_THRESHOLD,
    disagreement_threshold: float = judge_mod.JUDGE_DISAGREEMENT_REJUDGE_DEFAULT,
) -> DiscriminantComparison:
    """H14 : le désaccord inter-passes discrimine-t-il mieux que la confiance
    auto-déclarée les segments que l'humain n'accepte pas ?

    Deux signaux binaires face à la même vérité « humain n'a pas accepté » :
    la confiance (signal = `confidence < seuil` — le seuil opérationnel balayé
    par `suggest_confidence_threshold`), le désaccord inter-passes (signal =
    désaccord du segment ≥ seuil de re-juge, fixé avant mesure le 29/10).
    Périmètre : segments avec votes V-8a uniquement. Le comparatif documente
    la précision, le rappel et l'exactitude balancée de chaque discriminateur —
    trancher H14, pas excuser l'un par l'autre.
    """
    _check_size(annotations)
    # (signal confiance, signal désaccord, vérité « humain n'a pas accepté »)
    scored: list[tuple[bool, bool, bool]] = []
    for item in annotations:
        item_disagreement = _segment_disagreement(item)
        if item_disagreement is None:
            continue
        truth = item.human != RoutingDecision.ACCEPTED
        low_confidence = item.judge.confidence < confidence_threshold
        dissenting = item_disagreement >= disagreement_threshold
        scored.append((low_confidence, dissenting, truth))
    n = len(scored)

    def report(name: str, column: int) -> DiscriminantReport:
        flagged = sum(1 for row in scored if row[column])
        true_flags = sum(1 for row in scored if row[column] and row[2])
        actual = sum(1 for row in scored if row[2])
        precision = (true_flags / flagged) if flagged else None
        recall = (true_flags / actual) if actual else None
        negatives = n - actual
        specificity = (
            (sum(1 for row in scored if not row[column] and not row[2]) / negatives)
            if negatives
            else None
        )
        balanced = (
            (recall + specificity) / 2 if recall is not None and specificity is not None else None
        )
        return DiscriminantReport(
            name=name, flagged=flagged, precision=precision, recall=recall,
            balanced_accuracy=balanced,
        )

    confidence = report("confidence", 0)
    disagreement = report("interpass_disagreement", 1)
    better: bool | None = None
    if confidence.balanced_accuracy is not None and disagreement.balanced_accuracy is not None:
        better = disagreement.balanced_accuracy > confidence.balanced_accuracy
    return DiscriminantComparison(
        n=n, confidence=confidence, disagreement=disagreement, disagreement_better=better
    )


def format_reliability(table: ReliabilityTable) -> str:
    """Rend la table de fiabilité documentable (V-8, H9)."""
    lines = [
        f"segments annotés : {table.n}",
        f"ece : {table.ece:.3f} (seuil pré-enregistré : {ECE_MAX:.2f} — "
        + ("calibré" if table.ece <= ECE_MAX else "non calibré")
        + ")",
        "tranche de confiance → part réellement acceptée :",
    ]
    for b in table.bins:
        if not b.n:
            continue
        lines.append(
            f"  [{b.lo:.1f}, {b.hi:.1f}] : "
            f"n={b.n}, confiance moyenne {b.mean_confidence:.2f}, "
            f"acceptés par l'humain {b.accepted_rate:.2f}"
        )
    return "\n".join(lines)


def format_discriminants(comparison: DiscriminantComparison) -> str:
    """Rend la comparaison H14 documentable (V-8)."""
    lines = [f"segments avec votes V-8a : {comparison.n}"]

    def describe(report: DiscriminantReport) -> str:
        def num(value: float | None) -> str:
            return "indéfini" if value is None else f"{value:.3f}"

        return (
            f"signalé(s) : {report.flagged}, précision : {num(report.precision)}, "
            f"rappel : {num(report.recall)}, exactitude balancée : "
            f"{num(report.balanced_accuracy)}"
        )

    lines.append(
        f"confiance auto-déclarée ({comparison.confidence.name}) — "
        f"{describe(comparison.confidence)}"
    )
    lines.append(
        f"désaccord inter-passes ({comparison.disagreement.name}) — "
        f"{describe(comparison.disagreement)}"
    )
    verdict = comparison.disagreement_better
    if verdict is None:
        lines.append("H14 : non tranché (un des deux discriminateurs n'est pas mesurable)")
    elif verdict:
        lines.append("H14 : le désaccord inter-passes discrimine mieux que la confiance auto-déclarée")
    else:
        lines.append("H14 : la confiance auto-déclarée ne fait pas pire que le désaccord inter-passes")
    return "\n".join(lines)


def format_report(report: AgreementReport, threshold: float) -> str:
    """Rend l'accord documentable (critère C2.1 : mesuré et documenté)."""
    kappa_text = (
        f"{report.kappa:.3f}" if report.kappa is not None else "indéfini (classe unique)"
    )
    lines = [
        f"segments annotés : {report.n}",
        f"seuil de confiance : {threshold:.2f} (opérationnel : {routing.CONFIDENCE_THRESHOLD:.2f})",
        f"exactitude : {report.accuracy:.3f}",
        f"kappa de Cohen : {kappa_text}",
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
    "CONFIDENCE_BINS",
    "DiscriminantComparison",
    "DiscriminantReport",
    "ECE_MAX",
    "MIN_ANNOTATED",
    "PassVotes",
    "ReliabilityBin",
    "ReliabilityTable",
    "agreement",
    "compare_discriminants",
    "format_discriminants",
    "format_reliability",
    "format_report",
    "load_annotations",
    "loads_annotations",
    "reliability_table",
    "suggest_confidence_threshold",
]
