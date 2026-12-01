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
   **manuel** : l'opérateur reporte la valeur dans le reglage
   `confidence_threshold` (admin, base) — pas de mutation automatique du code.
4. V-8 (H9, H14) : `reliability_table` + `ece` mesurent la calibration de la
   confiance **auto-déclarée** (une confiance honnête prédit sa propre
   fiabilité) ; `compare_discriminants` confronte le désaccord inter-passes à
   la confiance pour prédire ce que l'humain n'accepte pas — matière : les
   votes par passe (`issue_keys`, V-8a), périmètre segment (B-3).
5. **B-8** : `sweep_thresholds` rejoue les quatre décideurs — poids MQM,
   `MQM_FAIL_THRESHOLD`, seuil de confiance, **mode de confirmation** — sur
   **dev** et `replay_agreement` évalue le jeu retenu sur **test** ; le
   résultat devient un `ThresholdSet` daté (`qa/thresholds.threshold_set_from_values`)
   que l'opérateur applique (recalibrage **manuel** : report dans `Settings`,
   jamais de mutation automatique). La décision de rejeu (`_replay_machine`)
   est une règle MQM **paramétrée** — l'escalade `repair` est une pénalité
   `poids ≥ seuil d'échec` — documentée contre la règle opérationnelle
   (`routing.route` : coupes de sévérité), dont la règle de base reste
   reproduite par `agreement` (les κ historiques ne bougent pas).
   `confirmation_precision` mesure la précision de la confirmation (H15) ;
   `capacity_verdict` applique la **garde de capacité** (kappa minimal par
   paire : en dessous, le rôle `judge` n'est pas éligible à porter le routage).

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
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from factory.models.qa import (
    CheckSeverity,
    DeterministicCheck,
    JudgeResult,
    QaCategory,
    QaIssue,
    QaSeverity,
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


def _machine_major(item: AnnotatedSegment) -> RoutingDecision:
    """Décision machine de la **barre majeure** (D-J8, 30/10).

    Uniquement l'axe majeur : échec déterministe **bloquant** ou défaut du juge
    `critical`/`major` → `repair` ; sinon `accepted` — warnings, mineurs et
    confiance relèvent de la barre E.6, pas de celle-ci. Même question que
    `human_decision_major` du proxy : κ mesure « ce segment porte-t-il un
    défaut majeur ? », la seule question que deux étiqueteurs peuvent partager
    sans saturation (banc A/B : la règle E.6 refuse 90 %+ de tout).
    """
    if any(
        not c.passed and c.severity == CheckSeverity.BLOCKING for c in item.deterministic
    ):
        return RoutingDecision.REPAIR
    if any(
        issue.severity in (QaSeverity.CRITICAL, QaSeverity.MAJOR)
        for issue in item.judge.issues
    ):
        return RoutingDecision.REPAIR
    return RoutingDecision.ACCEPTED


def _agreement_over(
    annotations: list[AnnotatedSegment],
    decide: Callable[[AnnotatedSegment], RoutingDecision],
) -> AgreementReport:
    """Exactitude + kappa de Cohen d'une règle de décision vs humain."""
    n = len(annotations)
    confusion: dict[str, dict[str, int]] = {c.value: {d.value: 0 for d in CLASSES} for c in CLASSES}
    hits = 0
    human_counts = {c: 0 for c in CLASSES}
    machine_counts = {c: 0 for c in CLASSES}
    for item in annotations:
        machine = decide(item)
        confusion[item.human.value][machine.value] += 1
        human_counts[item.human] += 1
        machine_counts[machine] += 1
        if machine == item.human:
            hits += 1
    po = hits / n
    pe = sum((human_counts[c] / n) * (machine_counts[c] / n) for c in CLASSES)
    kappa = (po - pe) / (1 - pe) if pe < 1 else None
    return AgreementReport(n=n, accuracy=po, kappa=kappa, confusion=confusion)


def agreement(
    annotations: list[AnnotatedSegment],
    threshold: float = routing.CONFIDENCE_THRESHOLD,
    *,
    bar: str = "e6",
) -> AgreementReport:
    """Exactitude + kappa de Cohen du juge vs humain à un seuil donné.

    Règle opérationnelle (`qa/routing.route`) — les κ historiques (J1) se
    reproduisent exactement par cette fonction. `bar="major"` (D-J8) mesure
    sur la barre majeure : décision machine `_machine_major` (seuil non
    consommé), face à des étiquettes `human_decision_major` — la question
    unique « défaut majeur ? » qui ne sature pas. Kappa `None` si indéfini
    (`pe == 1` : une seule classe des deux côtés).
    """
    _check_size(annotations)
    if bar == "major":
        return _agreement_over(annotations, _machine_major)
    return _agreement_over(annotations, lambda item: _machine(item, threshold))


def suggest_confidence_threshold(
    annotations: list[AnnotatedSegment],
    candidates: list[float] | None = None,
    *,
    operational_threshold: float | None = None,
) -> tuple[float, AgreementReport]:
    """Seuil qui maximise l'accord (kappa) sur le jeu annoté.

    Égalité de kappa : l'exactitude départage, puis la proximité avec le seuil
    opérationnel courant (`operational_threshold` fourni par l'appelant, à
    défaut la constante pré-enregistrée `routing.CONFIDENCE_THRESHOLD`) —
    déterministe. Un kappa indéfini (`None`, classe unique) est classé comme 0
    pour le balayage.
    """
    _check_size(annotations)
    reference = (
        routing.CONFIDENCE_THRESHOLD
        if operational_threshold is None
        else operational_threshold
    )
    thresholds = candidates if candidates is not None else [round(i * 0.05, 2) for i in range(21)]
    if not thresholds:
        raise CalibrationError("aucun seuil candidat")
    scored = [(agreement(annotations, t), t) for t in thresholds]
    best_report, best_t = max(
        scored,
        key=lambda pair: (
            pair[0].kappa if pair[0].kappa is not None else 0.0,
            pair[0].accuracy,
            -abs(pair[1] - reference),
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


# ---------------------------------------------------------------------------
# B-8 : balayage des quatre décideurs sur dev → évaluation sur test, H15,
# garde de capacité du juge, ThresholdSet daté.
# ---------------------------------------------------------------------------

#: Modes de repli des issues pour le balayage (B-8) — reconstruits depuis les
#: votes par passe (V-8a, périmètre segment) :
#: - `actuel` : issues enregistrées (agrégation B-4 + confirmation repliée) ;
#: - `plancher` : agrégation **sans** arbitrage de confirmation — les défauts
#:   conservés hors majorité (plancher `critical`/escalade à minorité,
#:   `needs_confirmation`) restent en l'état ;
#: - `majorité` : majorité stricte sans plancher — sévérité = niveau soutenu
#:   par la majorité (« agrégation sans perte »), les escalades à minorité
#:   retombent.
CONFIRM_MODES: tuple[str, ...] = ("actuel", "plancher", "majorité")

#: Grilles de balayage (pré-enregistrées 30/10, plan §2.1 : valeurs décidées
#: **avant** mesure, tout candidat hors grille n'existe pas).
SWEEP_WEIGHTS: tuple[tuple[float, float, float, float], ...] = (
    (25.0, 5.0, 1.0, 0.0),  # poids MQM opérationnels (B-2)
    (25.0, 10.0, 1.0, 0.0),
    (10.0, 3.0, 1.0, 0.0),
    (25.0, 5.0, 2.0, 0.0),
    (50.0, 10.0, 1.0, 0.0),
)
SWEEP_FAIL_THRESHOLDS: tuple[float, ...] = (2.5, 5.0, 7.5, 10.0, 15.0, 20.0, 25.0)
SWEEP_CONFIDENCE: tuple[float, ...] = tuple(round(i * 0.05, 2) for i in range(21))


@dataclass(frozen=True)
class ThresholdParams:
    """Paramètres candidats du balayage B-8 (règle de rejeu MQM)."""

    weight_critical: float = 25.0
    weight_major: float = 5.0
    weight_minor: float = 1.0
    weight_cosmetic: float = 0.0
    fail_threshold: float = 10.0
    confidence_threshold: float = routing.CONFIDENCE_THRESHOLD
    confirm_mode: str = "actuel"

    def weights(self) -> dict[QaSeverity, float]:
        return {
            QaSeverity.CRITICAL: self.weight_critical,
            QaSeverity.MAJOR: self.weight_major,
            QaSeverity.MINOR: self.weight_minor,
            QaSeverity.COSMETIC: self.weight_cosmetic,
        }

    def penalty(self, issues: Sequence[QaIssue]) -> float:
        weights = self.weights()
        return sum(weights[i.severity] for i in issues)

    def to_dict(self) -> dict[str, object]:
        return {
            "weight_critical": self.weight_critical,
            "weight_major": self.weight_major,
            "weight_minor": self.weight_minor,
            "weight_cosmetic": self.weight_cosmetic,
            "fail_threshold": self.fail_threshold,
            "confidence_threshold": self.confidence_threshold,
            "confirm_mode": self.confirm_mode,
        }

    def threshold_values(self) -> dict[str, object]:
        """Clés `qa/thresholds.threshold_values` portées par ce candidat."""
        return {
            "mqm_weight_critical": self.weight_critical,
            "mqm_weight_major": self.weight_major,
            "mqm_weight_minor": self.weight_minor,
            "mqm_weight_cosmetic": self.weight_cosmetic,
            "mqm_fail_threshold": self.fail_threshold,
            "confidence_threshold": self.confidence_threshold,
        }


def _passes_judgments(item: AnnotatedSegment) -> list[JudgeResult] | None:
    """Jugements par passe reconstruits depuis les votes V-8a ; `None` = pas de votes.

    Les `issue_keys` n'ont pas de description (volume borné) — suffisant pour
    l'agrégation et le routage, qui ne lisent ni description ni citation.
    """
    if not item.passes or all(p.issue_keys is None for p in item.passes):
        return None
    out: list[JudgeResult] = []
    for p in item.passes:
        issues = [
            QaIssue(
                segment_id=seg,
                category=QaCategory(cat),
                severity=QaSeverity(sev),
                description="",
            )
            for seg, cat, sev in (p.issue_keys or ())
        ]
        out.append(JudgeResult(issues=issues, confidence=item.judge.confidence))
    return out


def _mode_issues(item: AnnotatedSegment, mode: str) -> list[QaIssue]:
    """Issues du segment sous un mode de confirmation (reconstruction V-8a).

    Sans votes (`_passes_judgments` `None`), la reconstruction est impossible :
    le mode retombe sur les issues enregistrées (jamais supposées), et la ligne
    reste comptée par le balayage comme non différenciable.
    """
    if mode == "actuel":
        return list(item.judge.issues)
    passes = _passes_judgments(item)
    if passes is None:
        return list(item.judge.issues)
    if mode == "plancher":
        return list(judge_mod.aggregate_judge_results(passes).issues)
    # « majorité » : majorité stricte, sévérité = niveau majoritaire cumulé.
    majority = len(passes) / 2
    rank = judge_mod._SEVERITY_RANK
    votes: dict[tuple[str, QaCategory], int] = {}
    severity_votes: dict[tuple[str, QaCategory], dict[QaSeverity, int]] = {}
    for res in passes:
        rating: dict[tuple[str, QaCategory], QaSeverity] = {}
        for issue in res.issues:
            key = (issue.segment_id, issue.category)
            if key not in rating or rank[issue.severity] > rank[rating[key]]:
                rating[key] = issue.severity
        for key, sev in rating.items():
            votes[key] = votes.get(key, 0) + 1
            severity_votes.setdefault(key, {})
            severity_votes[key][sev] = severity_votes[key].get(sev, 0) + 1
    out: list[QaIssue] = []
    for (seg, cat), count in votes.items():
        if count <= majority:
            continue
        level = judge_mod._majority_severity(severity_votes[(seg, cat)], majority)
        if level is None:
            continue
        out.append(QaIssue(segment_id=seg, category=cat, severity=level, description=""))
    return out


def _replay_machine(item: AnnotatedSegment, params: ThresholdParams) -> RoutingDecision:
    """Décision machine de rejeu (B-8) : règle MQM **paramétrée**.

    Documentée contre la règle opérationnelle (`routing.route` : coupes de
    sévérité « tout `critical`/`major` → repair ») : pour que le balayage
    « poids MQM → seuil d'échec » ait un sens, la décision de rejeu doit les
    consommer — l'escalade `repair` est ici une **pénalité**
    (`Σ poids ≥ seuil d'échec`). Le rejeu ne change pas la règle
    opérationnelle : il produit le jeu daté que l'opérateur applique
    (recalibrage manuel). Les autres branches reproduisent `route` (bloquant →
    repair, warning → flagged, confiance, décompte `minor`).
    """
    if any(
        not c.passed and c.severity == CheckSeverity.BLOCKING for c in item.deterministic
    ):
        return RoutingDecision.REPAIR
    issues = _mode_issues(item, params.confirm_mode)
    if params.penalty(issues) >= params.fail_threshold:
        return RoutingDecision.REPAIR
    if item.judge.confidence < params.confidence_threshold:
        return RoutingDecision.FLAGGED
    if sum(1 for i in issues if i.severity == QaSeverity.MINOR) > routing.MINOR_ISSUE_THRESHOLD:
        return RoutingDecision.FLAGGED
    if any(not c.passed for c in item.deterministic):
        return RoutingDecision.FLAGGED
    return RoutingDecision.ACCEPTED


def replay_agreement(
    annotations: list[AnnotatedSegment], params: ThresholdParams
) -> AgreementReport:
    """Accord vs humain sous la règle de rejeu paramétrée (B-8)."""
    _check_size(annotations)
    return _agreement_over(annotations, lambda item: _replay_machine(item, params))


@dataclass(frozen=True)
class SweepCandidate:
    """Un candidat du balayage : paramètres + accord sur dev."""

    params: ThresholdParams
    dev: AgreementReport

    def to_dict(self) -> dict[str, object]:
        return {"params": self.params.to_dict(), "dev": self.dev.to_dict()}


@dataclass(frozen=True)
class SweepReport:
    """Balayage B-8 terminé : meilleur candidat, règle de base, volumes."""

    n_dev: int
    tested: int
    best: SweepCandidate
    #: Règle opérationnelle (`route`) sur le même dev — comparaison honnête.
    baseline_dev: AgreementReport

    def to_dict(self) -> dict[str, object]:
        return {
            "n_dev": self.n_dev,
            "tested": self.tested,
            "best": self.best.to_dict(),
            "baseline_dev": self.baseline_dev.to_dict(),
        }


def _sweep_key(report: AgreementReport, params: ThresholdParams) -> tuple[float, ...]:
    """Ordre de tri déterministe : κ → exactitude → proximité du jeu opérationnel
    (§2.1 : à égalité, le moins d'écart aux valeurs courantes — déviation totale
    des quatre décideurs, puis le mode `actuel` l'emporte)."""
    return (
        report.kappa if report.kappa is not None else 0.0,
        report.accuracy,
        -abs(params.confidence_threshold - routing.CONFIDENCE_THRESHOLD),
        -(
            abs(params.weight_critical - 25.0)
            + abs(params.weight_major - 5.0)
            + abs(params.weight_minor - 1.0)
            + abs(params.fail_threshold - 10.0)
        ),
        float(params.confirm_mode == "actuel"),
    )


def sweep_thresholds(annotations: list[AnnotatedSegment]) -> SweepReport:
    """Balayage B-8 **sur dev** (§2.1) : poids MQM → seuil d'échec → seuil de
    confiance → mode de confirmation.

    Objectif : κ du rejeu vs humain. Le jeu retenu devient un `ThresholdSet`
    daté (application **manuelle** par l'opérateur, jamais de mutation du code
    opérationnel). Grilles pré-enregistrées (`SWEEP_*`) — le balayage est
    exhaustif et déterministe.
    """
    _check_size(annotations)
    baseline = _agreement_over(
        annotations, lambda item: _machine(item, routing.CONFIDENCE_THRESHOLD)
    )
    best: SweepCandidate | None = None
    tested = 0
    for w_critical, w_major, w_minor, w_cosmetic in SWEEP_WEIGHTS:
        for fail in SWEEP_FAIL_THRESHOLDS:
            for conf in SWEEP_CONFIDENCE:
                for mode in CONFIRM_MODES:
                    params = ThresholdParams(
                        w_critical, w_major, w_minor, w_cosmetic, fail, conf, mode
                    )
                    report = replay_agreement(annotations, params)
                    tested += 1
                    if best is None or _sweep_key(report, params) > _sweep_key(
                        best.dev, best.params
                    ):
                        best = SweepCandidate(params, report)
    assert best is not None  # grilles non vides
    return SweepReport(
        n_dev=len(annotations), tested=tested, best=best, baseline_dev=baseline
    )


@dataclass(frozen=True)
class ConfirmationReport:
    """H15 : précision de la passe de confirmation (confirmés vs jugement humain).

    Mesure **au segment** (les étiquettes du jeu sont par segment) : les
    défauts arbitrés sont ceux marqués `needs_confirmation` par l'agrégation
    (plancher `critical`, escalade à minorité). Un défaut **confirmé** est
    retrouvé enregistré au même niveau ; un défaut **infirmé** a disparu ou a
    été dégradé à son `fallback_severity`. `confirmed_alignment` = part des
    segments à ≥1 défaut confirmé que l'humain n'a **pas** acceptés ;
    `infirmed_alignment` = part des segments à ≥1 défaut infirmé que l'humain
    a acceptés (l'infirmation avait raison). `None` = dénominateur nul.
    """

    n_with_votes: int
    confirmed_defects: int
    confirmed_segments: int
    confirmed_alignment: float | None
    infirmed_defects: int
    infirmed_segments: int
    infirmed_alignment: float | None

    def to_dict(self) -> dict[str, object]:
        return {
            "n_with_votes": self.n_with_votes,
            "confirmed_defects": self.confirmed_defects,
            "confirmed_segments": self.confirmed_segments,
            "confirmed_alignment": (
                None if self.confirmed_alignment is None else round(self.confirmed_alignment, 4)
            ),
            "infirmed_defects": self.infirmed_defects,
            "infirmed_segments": self.infirmed_segments,
            "infirmed_alignment": (
                None if self.infirmed_alignment is None else round(self.infirmed_alignment, 4)
            ),
        }


def confirmation_precision(annotations: list[AnnotatedSegment]) -> ConfirmationReport:
    """H15 : mesure la précision de l'arbitrage de confirmation (docstring ci-dessus)."""
    _check_size(annotations)
    with_votes = 0
    confirmed_defects = confirmed_segments = confirmed_aligned = 0
    infirmed_defects = infirmed_segments = infirmed_aligned = 0
    for item in annotations:
        passes = _passes_judgments(item)
        if passes is None:
            continue
        with_votes += 1
        plancher = judge_mod.aggregate_judge_results(passes).issues
        recorded = {(i.segment_id, i.category): i for i in item.judge.issues}
        item_confirmed = 0
        item_infirmed = 0
        for issue in plancher:
            if not issue.needs_confirmation:
                continue
            kept = recorded.get((issue.segment_id, issue.category))
            if kept is not None and kept.severity == issue.severity:
                item_confirmed += 1
            else:
                item_infirmed += 1
        if item_confirmed:
            confirmed_defects += item_confirmed
            confirmed_segments += 1
            if item.human != RoutingDecision.ACCEPTED:
                confirmed_aligned += 1
        if item_infirmed:
            infirmed_defects += item_infirmed
            infirmed_segments += 1
            if item.human == RoutingDecision.ACCEPTED:
                infirmed_aligned += 1
    return ConfirmationReport(
        n_with_votes=with_votes,
        confirmed_defects=confirmed_defects,
        confirmed_segments=confirmed_segments,
        confirmed_alignment=(
            confirmed_aligned / confirmed_segments if confirmed_segments else None
        ),
        infirmed_defects=infirmed_defects,
        infirmed_segments=infirmed_segments,
        infirmed_alignment=(
            infirmed_aligned / infirmed_segments if infirmed_segments else None
        ),
    )


@dataclass(frozen=True)
class CapacityReport:
    """Garde de capacité du juge (B-8) : kappa minimal **par paire**.

    En dessous du seuil (`Settings.judge_kappa_min`, pré-enregistré 30/10),
    le rôle `judge` **n'est pas éligible à porter le routage seul** : ses
    verdicts restent sous contrôle humain (§5 B-8). La mesure est toujours
    celle du jeu annoté — jamais réputée.
    """

    pair: str
    kappa: float | None
    minimum: float
    n: int
    eligible: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "pair": self.pair,
            "kappa": None if self.kappa is None else round(self.kappa, 4),
            "minimum": self.minimum,
            "n": self.n,
            "eligible": self.eligible,
        }


def capacity_verdict(
    report: AgreementReport, *, pair: str, minimum: float
) -> CapacityReport:
    """Éligibilité du rôle `judge` pour la paire : κ mesuré vs κ minimal."""
    kappa = report.kappa
    return CapacityReport(
        pair=pair,
        kappa=kappa,
        minimum=minimum,
        n=report.n,
        eligible=kappa is not None and kappa >= minimum,
    )


def format_sweep(sweep: SweepReport, test_report: AgreementReport) -> str:
    """Rend le balayage documentable (B-8)."""
    best = sweep.best
    kappa_text = (
        f"{best.dev.kappa:.3f}" if best.dev.kappa is not None else "indéfini"
    )
    test_kappa = (
        f"{test_report.kappa:.3f}" if test_report.kappa is not None else "indéfini"
    )
    base_kappa = (
        f"{sweep.baseline_dev.kappa:.3f}"
        if sweep.baseline_dev.kappa is not None
        else "indéfini"
    )
    params = best.params
    return "\n".join(
        [
            f"segments dev : {sweep.n_dev} (candidats testés : {sweep.tested})",
            f"meilleur candidat : poids MQM {params.weight_critical:g}/{params.weight_major:g}"
            f"/{params.weight_minor:g}/{params.weight_cosmetic:g}, "
            f"seuil d'échec {params.fail_threshold:g}, confiance {params.confidence_threshold:.2f}, "
            f"mode « {params.confirm_mode} »",
            f"κ dev : {kappa_text} (exactitude {best.dev.accuracy:.3f})",
            f"κ test : {test_kappa} (exactitude {test_report.accuracy:.3f})",
            f"règle opérationnelle (route) sur dev : κ {base_kappa}",
        ]
    )


def format_confirmation(report: ConfirmationReport) -> str:
    """Rend la précision de la confirmation documentable (H15)."""

    def num(value: float | None) -> str:
        return "indéfini" if value is None else f"{value:.3f}"

    return "\n".join(
        [
            f"segments avec votes V-8a : {report.n_with_votes}",
            f"confirmés : {report.confirmed_defects} défaut(s) sur "
            f"{report.confirmed_segments} segment(s) — alignement humain "
            f"(humain ≠ accepted) : {num(report.confirmed_alignment)}",
            f"infirmés : {report.infirmed_defects} défaut(s) sur "
            f"{report.infirmed_segments} segment(s) — alignement humain "
            f"(humain = accepted) : {num(report.infirmed_alignment)}",
        ]
    )


def format_capacity(report: CapacityReport) -> str:
    """Rend la garde de capacité documentable (B-8)."""
    kappa_text = "indéfini" if report.kappa is None else f"{report.kappa:.3f}"
    verdict = "éligible à porter le routage" if report.eligible else "PAS éligible (contrôle humain requis)"
    return "\n".join(
        [
            f"paire : {report.pair} (n = {report.n})",
            f"kappa mesuré : {kappa_text} (minimum : {report.minimum:.2f})",
            f"garde de capacité : {verdict}",
        ]
    )


def format_report(
    report: AgreementReport,
    threshold: float,
    *,
    operational_threshold: float | None = None,
) -> str:
    """Rend l'accord documentable (critère C2.1 : mesuré et documenté)."""
    reference = (
        routing.CONFIDENCE_THRESHOLD
        if operational_threshold is None
        else operational_threshold
    )
    kappa_text = (
        f"{report.kappa:.3f}" if report.kappa is not None else "indéfini (classe unique)"
    )
    lines = [
        f"segments annotés : {report.n}",
        f"seuil de confiance : {threshold:.2f} (opérationnel : {reference:.2f})",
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
    "CONFIDENCE_BINS",
    "CONFIRM_MODES",
    "CalibrationError",
    "CapacityReport",
    "ConfirmationReport",
    "DiscriminantComparison",
    "DiscriminantReport",
    "ECE_MAX",
    "MIN_ANNOTATED",
    "PassVotes",
    "ReliabilityBin",
    "ReliabilityTable",
    "SWEEP_CONFIDENCE",
    "SWEEP_FAIL_THRESHOLDS",
    "SWEEP_WEIGHTS",
    "SweepCandidate",
    "SweepReport",
    "ThresholdParams",
    "agreement",
    "capacity_verdict",
    "compare_discriminants",
    "confirmation_precision",
    "format_capacity",
    "format_confirmation",
    "format_discriminants",
    "format_reliability",
    "format_report",
    "format_sweep",
    "load_annotations",
    "loads_annotations",
    "replay_agreement",
    "reliability_table",
    "suggest_confidence_threshold",
    "sweep_thresholds",
]
