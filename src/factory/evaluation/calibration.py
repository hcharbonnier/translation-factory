"""Judge calibration (C2.1, gap A1): judge/human agreement and confidence threshold.

Protocol (criterion: measured and documented agreement):

1. Stratified sample (dialogues, action, poetry, dense lore - see
   `evaluation/bench.py` and the `AGENTS.md` protocol); include at least one
   little-distributed witness work: famous web-novels are probably in the
   model's training data, otherwise one measures memorization, not translation.
2. Blind review, MQM grid **identical** for the human and the machine -> per
   segment: the human decision (`accepted` / `flagged` / `repair`), the
   aggregated judge output (`JudgeResult`) **and the segment's deterministic
   checks**, recorded in a JSONL (one line per segment, schema below).
3. `suggest_confidence_threshold` sweeps the thresholds and returns the one
   that maximizes agreement (Cohen's kappa) on the annotated game. Recalibration
   is **manual**: the operator reports the value into the
   `confidence_threshold` setting (admin, database) - no automatic code
   mutation.
4. V-8 (H9, H14): `reliability_table` + `ece` measure the calibration of the
   **self-declared** confidence (an honest confidence predicts its own
   reliability); `compare_discriminants` confronts inter-pass disagreement with
   confidence to predict what the human does not accept - material: the per-pass
   votes (`issue_keys`, V-8a), segment scope (B-3).
5. **B-8**: `sweep_thresholds` replays the four deciders - MQM weights,
   `MQM_FAIL_THRESHOLD`, confidence threshold, **confirmation mode** - on
   **dev** and `replay_agreement` evaluates the retained game on **test**; the
   result becomes a dated `ThresholdSet`
   (`qa/thresholds.threshold_set_from_values`) that the operator applies
   (recalibration **manual**: report into `Settings`, never an automatic
   mutation). The replay decision (`_replay_machine`) is a **parameterized** MQM
   rule - the `repair` escalation is a `weight >= fail threshold` penalty -
   documented against the operational rule (`routing.route`: severity cuts),
   whose base rule is still reproduced by `agreement` (historical kappas do not
   move). `confirmation_precision` measures the confirmation precision (H15);
   `capacity_verdict` applies the **capacity guard** (minimum kappa per pair:
   below it, the `judge` role is not eligible to carry the routing).

JSONL schema (`load_annotations`) - one line per segment:

    {"segment_id": "w1.c0001.p00001", "human": "accepted|flagged|repair",
     "issues": [{"segment_id": "...", "category": "...", "severity": "...",
                 "description": "..."}],
     "confidence": 0.0, "notes": "...",
     "checks": [{"name": "...", "passed": true, "details": null,
                 "segment_ids": ["..."]}],
     "passes": [{"batch_index": 0, "issue_keys": [["seg", "cat", "sev"], ...]}]}

`checks` (optional, empty by default) carries the segment's **deterministic
checks** (`models.qa.DeterministicCheck`): the machine decision goes through
`qa/routing.route`, which returns `repair` on the first deterministic failure
**before** consulting the judge - calibration therefore reproduces the complete
operational rule, not only the judge rule. Rows without `checks` are accepted
(judge-only calibration). `passes` (optional, V-8) carries the per-pass votes
restricted to the segment - `issue_keys` absent/`null` = pass prior to V-8a
(unknown); without `passes`, `compare_discriminants` excludes the row (explicit
denominator).

Cohen's kappa: `None` means "undefined" (both raters use one and the same class,
`pe == 1`) - conventionally not measurable, never "perfect". Reported as
"undefined" by `format_report`.

>= `MIN_ANNOTATED` annotated segments, otherwise `CalibrationError`: below it,
the measured agreement has no statistical value.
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

#: Self-declared confidence bins (V-8, H9): `[0, 0.2) ... [0.8, 1.0]`
#: (right bound of the last bin closed).
CONFIDENCE_BINS: tuple[tuple[float, float], ...] = tuple(
    (round(0.2 * i, 1), round(0.2 * (i + 1), 1)) for i in range(5)
)

#: Preregistered ECE threshold (section 6.3, 27/10): beyond it, the self-declared
#: confidence is not calibrated - the judge is not eligible to carry the routing
#: alone.
ECE_MAX = 0.10


class CalibrationError(ValueError):
    """Insufficient or unreadable annotated game."""


@dataclass(frozen=True)
class PassVotes:
    """Votes of one judge pass for the segment (V-8a, scope B-3).

    `issue_keys`: `(segment_id, category, severity)` keys restricted to the
    segment (keys without a segment - whole window - are still kept);
    `None` = pass prior to V-8a (unknown votes, never assumed).
    """

    batch_index: int = 0
    issue_keys: tuple[tuple[str, str, str], ...] | None = None


@dataclass(frozen=True)
class AnnotatedSegment:
    """Segment annotated by a human + judge output and deterministic checks.

    `judge` is the aggregated judge output on this segment (issues + confidence);
    `deterministic` carries its deterministic checks (a failure there forces
    `repair`). The machine decision is returned by `routing.route(deterministic,
    judge, confidence_threshold=...)` with the swept threshold - exactly the
    operational rule, not an approximation. `passes` (V-8) carries the per-pass
    votes for the inter-pass disagreement (H14).
    """

    segment_id: str
    human: RoutingDecision
    judge: JudgeResult
    deterministic: tuple[DeterministicCheck, ...] = ()
    passes: tuple[PassVotes, ...] = ()


@dataclass(frozen=True)
class AgreementReport:
    """Judge/human agreement on the annotated game.

    `kappa` is `None` when undefined (single class on both sides, `pe == 1`) -
    see the module docstring.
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
    """Load an annotated JSONL game (schema in the module docstring).

    Fields: `segment_id`, `human`, `issues`, `confidence`, optional `notes`,
    optional `checks` (segment deterministic checks).
    """
    return loads_annotations(Path(path).read_text(encoding="utf-8"), source=str(path))


def loads_annotations(text: str, *, source: str = "<texte>") -> list[AnnotatedSegment]:
    """Parse an annotated JSONL game from a string (webui upload)."""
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
    """Machine decision: complete operational rule (`qa/routing.route`).

    The segment's deterministic checks enter the routing: a failure there forces
    `repair` even before consulting the judge.
    """
    return routing.route(
        list(item.deterministic), item.judge, confidence_threshold=threshold
    )


def _machine_major(item: AnnotatedSegment) -> RoutingDecision:
    """Machine decision of the **major bar** (D-J8, 30/10).

    Only the major axis: **blocking** deterministic failure or `critical`/`major`
    judge defect -> `repair`; otherwise `accepted` - warnings, minors and
    confidence belong to the E.6 bar, not this one. Same question as the proxy
    `human_decision_major`: kappa measures "does this segment carry a major
    defect?", the only question two labellers can share without saturation (A/B
    bench: the E.6 rule rejects 90%+ of everything).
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
    """Accuracy + Cohen's kappa of a decision rule vs human."""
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
    """Accuracy + Cohen's kappa of the judge vs human at a given threshold.

    Operational rule (`qa/routing.route`) - the historical kappas (J1) are
    reproduced exactly by this function. `bar="major"` (D-J8) measures on the
    major bar: `_machine_major` decision (threshold not consumed), against
    `human_decision_major` labels - the single "major defect?" question that does
    not saturate. Kappa `None` if undefined (`pe == 1`: a single class on both
    sides).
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
    """Threshold that maximizes agreement (kappa) on the annotated game.

    Kappa tie: accuracy breaks it, then proximity to the current operational
    threshold (`operational_threshold` provided by the caller, defaulting to the
    preregistered constant `routing.CONFIDENCE_THRESHOLD`) - deterministic. An
    undefined kappa (`None`, single class) is ranked as 0 for the sweep.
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
    """A self-declared confidence bin (V-8, H9).

    `accepted_rate` = share of the bin's segments the human actually accepted:
    an honest confidence predicts its own reliability; the gap between
    `mean_confidence` and `accepted_rate` is the calibration residual.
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
    """Reliability table of self-declared confidence + ECE (V-8, H9)."""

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
    """Confidence bins `[0,0.2) ... [0.8,1]` -> share actually `accepted`
    according to the human (H9); `ece` = expected calibration error, weighted by
    the bin counts, preregistered threshold `ECE_MAX` (section 6.3).

    If ~90% of the segments fall in the last bin with a much lower actually
    accepted rate, the self-declared confidence is decorative: the ECE
    quantifies it and will decide. Anti-false-green: a single class on the human
    side does not make the ECE zero for all that (the gap to the observed rate
    remains measured).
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
    """A binary discriminator ("does this segment pose a problem?") against the human.

    The expected signal = "the human did **not** accept" (`flagged` or `repair`).
    `precision`/`recall`/`balanced_accuracy` are `None` when their
    denominator is zero (no signal, no truth) - never 0 by magic.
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
    """H14: inter-pass disagreement vs self-declared confidence.

    `n` = segments **with V-8a votes** - rows without `passes` are excluded
    from the denominator (never assumed to agree). The H14 verdict
    (`disagreement_better`) compares the balanced accuracies; it is
    `None` if either one is not measurable.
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
    """Inter-pass disagreement restricted to the segment (V-8a, scope B-3).

    `None` = no usable votes (no pass, or all prior to V-8a): never assumed,
    the row leaves the denominator.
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
    """H14: does inter-pass disagreement discriminate better than self-declared
    confidence the segments the human does not accept?

    Two binary signals against the same truth "human did not accept":
    confidence (signal = `confidence < threshold` - the operational threshold
    swept by `suggest_confidence_threshold`), inter-pass disagreement (signal =
    segment disagreement >= re-judge threshold, fixed before measurement on 29/10).
    Scope: segments with V-8a votes only. The comparison documents
    the precision, recall and balanced accuracy of each discriminator -
    decide H14, not excuse one by the other.
    """
    _check_size(annotations)
    # (confidence signal, disagreement signal, truth "human did not accept")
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
    """Renders the reliability table documentable (V-8, H9)."""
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
    """Renders the H14 comparison documentable (V-8)."""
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
# B-8: sweep of the four deciders on dev -> evaluation on test, H15,
# judge capacity guard, dated ThresholdSet.
# ---------------------------------------------------------------------------

#: Issue fallback modes for the sweep (B-8) - rebuilt from the per-pass
#: votes (V-8a, segment scope):
#: - `actuel`: recorded issues (B-4 aggregation + folded confirmation);
#: - `plancher`: aggregation **without** confirmation arbitration - defects
#:   kept outside majority (floor `critical`/escalation to minority,
#:   `needs_confirmation`) remain as is;
#: - `majorité`: strict majority without floor - severity = level supported
#:   by the majority ("aggregation without loss"), escalations to minority
#:   fall back.
CONFIRM_MODES: tuple[str, ...] = ("actuel", "plancher", "majorité")

#: Sweep grids (preregistered 30/10, plan section 2.1: values decided
#: **before** measurement, any candidate outside the grid does not exist).
SWEEP_WEIGHTS: tuple[tuple[float, float, float, float], ...] = (
    (25.0, 5.0, 1.0, 0.0),  # operational MQM weights (B-2)
    (25.0, 10.0, 1.0, 0.0),
    (10.0, 3.0, 1.0, 0.0),
    (25.0, 5.0, 2.0, 0.0),
    (50.0, 10.0, 1.0, 0.0),
)
SWEEP_FAIL_THRESHOLDS: tuple[float, ...] = (2.5, 5.0, 7.5, 10.0, 15.0, 20.0, 25.0)
SWEEP_CONFIDENCE: tuple[float, ...] = tuple(round(i * 0.05, 2) for i in range(21))


@dataclass(frozen=True)
class ThresholdParams:
    """Candidate parameters of the B-8 sweep (MQM replay rule)."""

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
        """`qa/thresholds.threshold_values` keys carried by this candidate."""
        return {
            "mqm_weight_critical": self.weight_critical,
            "mqm_weight_major": self.weight_major,
            "mqm_weight_minor": self.weight_minor,
            "mqm_weight_cosmetic": self.weight_cosmetic,
            "mqm_fail_threshold": self.fail_threshold,
            "confidence_threshold": self.confidence_threshold,
        }


def _passes_judgments(item: AnnotatedSegment) -> list[JudgeResult] | None:
    """Per-pass judgments rebuilt from the V-8a votes; `None` = no votes.

    The `issue_keys` have no description (bounded volume) - sufficient for
    the aggregation and routing, which read neither description nor quote.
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
    """Segment issues under a confirmation mode (V-8a reconstruction).

    Without votes (`_passes_judgments` `None`), the reconstruction is impossible:
    the mode falls back to the recorded issues (never assumed), and the row
    remains counted by the sweep as not differentiable.
    """
    if mode == "actuel":
        return list(item.judge.issues)
    passes = _passes_judgments(item)
    if passes is None:
        return list(item.judge.issues)
    if mode == "plancher":
        return list(judge_mod.aggregate_judge_results(passes).issues)
    # `majorité`: strict majority, severity = cumulative majority level.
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
    """Machine replay decision (B-8): **parameterized** MQM rule.

    Documented against the operational rule (`routing.route`: severity cuts
    "any `critical`/`major` -> repair"): for the sweep
    "MQM weights -> fail threshold" to make sense, the replay decision must
    consume them - the `repair` escalation is here a **penalty**
    (`sum of weights >= fail threshold`). The replay does not change the
    operational rule: it produces the dated set that the operator applies
    (manual recalibration). The other branches reproduce `route` (blocking ->
    repair, warning -> flagged, confidence, `minor` count).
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
    """Agreement vs human under the parameterized replay rule (B-8)."""
    _check_size(annotations)
    return _agreement_over(annotations, lambda item: _replay_machine(item, params))


@dataclass(frozen=True)
class SweepCandidate:
    """One sweep candidate: parameters + agreement on dev."""

    params: ThresholdParams
    dev: AgreementReport

    def to_dict(self) -> dict[str, object]:
        return {"params": self.params.to_dict(), "dev": self.dev.to_dict()}


@dataclass(frozen=True)
class SweepReport:
    """Completed B-8 sweep: best candidate, baseline rule, volumes."""

    n_dev: int
    tested: int
    best: SweepCandidate
    #: Operational rule (`route`) on the same dev - honest comparison.
    baseline_dev: AgreementReport

    def to_dict(self) -> dict[str, object]:
        return {
            "n_dev": self.n_dev,
            "tested": self.tested,
            "best": self.best.to_dict(),
            "baseline_dev": self.baseline_dev.to_dict(),
        }


def _sweep_key(report: AgreementReport, params: ThresholdParams) -> tuple[float, ...]:
    """Deterministic sort order: kappa -> accuracy -> proximity to the operational set
    (section 2.1: on a tie, the smallest gap to current values - total deviation
    of the four deciders, then the `actuel` mode wins)."""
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
    """B-8 sweep **on dev** (section 2.1): MQM weights -> fail threshold -> confidence
    threshold -> confirmation mode.

    Goal: replay kappa vs human. The retained set becomes a dated `ThresholdSet`
    (**manual** application by the operator, never a mutation of the
    operational code). Preregistered grids (`SWEEP_*`) - the sweep is
    exhaustive and deterministic.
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
    assert best is not None  # non-empty grids
    return SweepReport(
        n_dev=len(annotations), tested=tested, best=best, baseline_dev=baseline
    )


@dataclass(frozen=True)
class ConfirmationReport:
    """H15: confirmation pass precision (confirmed vs human judgment).

    Measured **per segment** (the set's labels are per segment): the
    arbitrated defects are those marked `needs_confirmation` by the aggregation
    (`critical` floor, escalation to minority). A **confirmed** defect is
    found recorded at the same level; an **infirmed** defect has disappeared or
    was downgraded to its `fallback_severity`. `confirmed_alignment` = share of
    segments with >=1 confirmed defect that the human did **not** accept;
    `infirmed_alignment` = share of segments with >=1 infirmed defect that the human
    accepted (the infirmation was right). `None` = zero denominator.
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
    """H15: measures the precision of the confirmation arbitration (docstring above)."""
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
    """Judge capacity guard (B-8): minimum kappa **per pair**.

    Below the threshold (`Settings.judge_kappa_min`, preregistered 30/10),
    the `judge` role **is not eligible to carry the routing alone**: its
    verdicts remain under human control (section 5 B-8). The measurement is always
    that of the annotated set - never presumed.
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
    """Eligibility of the `judge` role for the pair: measured kappa vs minimum kappa."""
    kappa = report.kappa
    return CapacityReport(
        pair=pair,
        kappa=kappa,
        minimum=minimum,
        n=report.n,
        eligible=kappa is not None and kappa >= minimum,
    )


def format_sweep(sweep: SweepReport, test_report: AgreementReport) -> str:
    """Renders the sweep documentable (B-8)."""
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
    """Renders the confirmation precision documentable (H15)."""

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
    """Renders the capacity guard documentable (B-8)."""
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
    """Renders the agreement documentable (criterion C2.1: measured and documented)."""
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
