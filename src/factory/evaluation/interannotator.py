"""M6: inter-annotator agreement and MQM score statistics (no LLM).

Two families of tools, both **deterministic** (no network call, no LLM, no
mutated state):

1. **Inter-annotator agreement** on discrete labels (MQM grid
   `accepted` / `flagged` / `repair`, or any other grid):
   - `cohen_kappa` for exactly two annotators;
   - `fleiss_kappa` for more than two annotators on **complete** items;
   - `krippendorff_alpha_nominal` for a variable number of annotators and
     missing data (items rated by at least two annotators).
   Each estimate carries a percentile bootstrap confidence interval
   (resampling of items, fixed seed, missing replicates counted).
   Stratification by `is_witness` (little-distributed witness work) is produced
   for the overall agreement, each stratum and each annotator pair.

2. **MQM score statistics** (comparison of two systems, or two annotators,
   paired by item):
   - bootstrap confidence interval of the mean per system;
   - paired comparison of the difference `system_b - system_a`: bootstrap
     CI, exact sign test and sign-flip permutation test (fixed seed);
   - effect sizes: `cohens_dz` (paired difference) and paired rank-biserial
     correlation;
   - stratification by `is_witness`.

Input formats (JSONL, UTF-8, one line per observation):

Labels (long format) ::

    {"item_id": "w1.c0001.p00001", "annotator": "alice",
     "label": "accepted", "is_witness": false}

MQM scores ::

    {"item_id": "w1.c0001.p00001", "system": "translator-b",
     "score": 12.5, "is_witness": false}

`item_id` and `annotator` / `system` are stable identifiers (invariant 1);
raw text is never used as a key. `is_witness` is optional (default `false`) and
must be **consistent per item**: two lines of the same item cannot contradict
it. Any unknown column is rejected (strict minimal schema) and a duplicate
`(item_id, annotator)` or `(item_id, system)` pair is an error.

Wiring to the existing format: `ratings_from_sheets` converts several blind
annotation sheets (`evaluation/annotation.py`, one sheet filled per annotator)
and `ratings_from_annotations` converts a `calibrate` set
(`evaluation/calibration.py`) into inter-annotator labels.

Statistical conventions:

- The CIs are two-sided bootstrap percentiles `alpha / 2` and
  `1 - alpha / 2`; the seed is derived from the base seed and the metric, so
  two identical runs produce the same document.
- An **undefined** kappa / alpha (a single observed class, `pe == 1` or
  `D_e == 0`) is `None`, never 1: it is reported as `n/a`, and undefined
  replicates are counted separately.
- Cohen requires two annotators; Fleiss requires complete items with the same
  number of annotators; Krippendorff accepts missing data.
- For more than two annotators, `interannotator_agreement` automatically
  chooses Krippendorff (nominal) and also reports each Cohen pair on an
  exploratory basis.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from factory.evaluation.annotation import SheetRow
    from factory.evaluation.calibration import AnnotatedSegment

DEFAULT_SEED = 20261208
DEFAULT_REPLICATES = 2000
DEFAULT_ALPHA = 0.05
DEFAULT_PERMUTATIONS = 2000

METHOD_COHEN = "cohen_kappa"
METHOD_FLEISS = "fleiss_kappa"
METHOD_KRIPPENDORFF = "krippendorff_alpha_nominal"
METHODS: tuple[str, ...] = (
    METHOD_COHEN,
    METHOD_FLEISS,
    METHOD_KRIPPENDORFF,
)
METHOD_CHOICES: tuple[str, ...] = ("auto", "cohen", "fleiss", "krippendorff")

RATING_FIELDS: frozenset[str] = frozenset(
    {"item_id", "annotator", "label", "is_witness"}
)
SCORE_FIELDS: frozenset[str] = frozenset(
    {"item_id", "system", "score", "is_witness"}
)


class AgreementError(ValueError):
    """Unreadable agreement input, incompatible method or inconsistent item."""


class ScoreError(ValueError):
    """Unreadable MQM score input or impossible comparison."""


@dataclass(frozen=True)
class Rating:
    """A label from one annotator on one item (stable identifiers)."""

    item_id: str
    annotator: str
    label: str
    is_witness: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.item_id, str) or not self.item_id.strip():
            raise AgreementError("item_id non vide attendu")
        if not isinstance(self.annotator, str) or not self.annotator.strip():
            raise AgreementError("annotator non vide attendu")
        if not isinstance(self.label, str) or not self.label.strip():
            raise AgreementError("label non vide attendu")
        if not isinstance(self.is_witness, bool):
            raise AgreementError("is_witness booleen attendu")
        object.__setattr__(self, "item_id", self.item_id.strip())
        object.__setattr__(self, "annotator", self.annotator.strip())
        object.__setattr__(self, "label", self.label.strip())


@dataclass(frozen=True)
class ScoreRow:
    """An MQM score from one system (or annotator) on one item."""

    item_id: str
    system: str
    score: float
    is_witness: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.item_id, str) or not self.item_id.strip():
            raise ScoreError("item_id non vide attendu")
        if not isinstance(self.system, str) or not self.system.strip():
            raise ScoreError("system non vide attendu")
        if isinstance(self.score, bool) or not isinstance(self.score, (int, float)):
            raise ScoreError("score numerique attendu")
        value = float(self.score)
        if not math.isfinite(value):
            raise ScoreError("score fini attendu")
        object.__setattr__(self, "item_id", self.item_id.strip())
        object.__setattr__(self, "system", self.system.strip())
        object.__setattr__(self, "score", value)
        if not isinstance(self.is_witness, bool):
            raise ScoreError("is_witness booleen attendu")


@dataclass(frozen=True)
class BootstrapInterval:
    """Percentile bootstrap confidence interval."""

    low: float | None
    high: float | None
    replicates: int
    n_defined: int
    n_skipped: int
    method: str
    alpha: float

    def to_dict(self) -> dict[str, object]:
        return {
            "low": _round(self.low),
            "high": _round(self.high),
            "replicates": self.replicates,
            "n_defined": self.n_defined,
            "n_skipped": self.n_skipped,
            "method": self.method,
            "alpha": self.alpha,
        }


@dataclass(frozen=True)
class AgreementEstimate:
    """Kappa / alpha of a label set, with bootstrap CI."""

    method: str
    value: float | None
    n_units: int
    n_ratings: int
    n_annotators: int
    n_items_excluded: int
    ci: BootstrapInterval

    def to_dict(self) -> dict[str, object]:
        return {
            "method": self.method,
            "value": _round(self.value),
            "n_units": self.n_units,
            "n_ratings": self.n_ratings,
            "n_annotators": self.n_annotators,
            "n_items_excluded": self.n_items_excluded,
            "ci": self.ci.to_dict(),
        }


@dataclass(frozen=True)
class PairwiseAgreement:
    """Cohen agreement between two annotators (common items only)."""

    annotator_a: str
    annotator_b: str
    estimate: AgreementEstimate

    def to_dict(self) -> dict[str, object]:
        return {
            "annotator_a": self.annotator_a,
            "annotator_b": self.annotator_b,
            **self.estimate.to_dict(),
        }


@dataclass(frozen=True)
class InterAnnotatorReport:
    """Inter-annotator agreement report, overall and stratified."""

    method: str
    overall: AgreementEstimate
    by_witness: dict[str, AgreementEstimate]
    pairwise: tuple[PairwiseAgreement, ...]
    n_items: int
    n_annotators: int
    annotators: tuple[str, ...]
    unmeasured_strata: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "method": self.method,
            "n_items": self.n_items,
            "n_annotators": self.n_annotators,
            "annotators": list(self.annotators),
            "overall": self.overall.to_dict(),
            "by_witness": {
                key: estimate.to_dict() for key, estimate in self.by_witness.items()
            },
            "pairwise": [pair.to_dict() for pair in self.pairwise],
            "unmeasured_strata": list(self.unmeasured_strata),
        }


@dataclass(frozen=True)
class MeanEstimate:
    """Mean of a system over a set of items, with bootstrap CI."""

    label: str
    n: int
    mean: float | None
    median: float | None
    stdev: float | None
    ci: BootstrapInterval

    def to_dict(self) -> dict[str, object]:
        return {
            "label": self.label,
            "n": self.n,
            "mean": _round(self.mean),
            "median": _round(self.median),
            "stdev": _round(self.stdev),
            "ci": self.ci.to_dict(),
        }


@dataclass(frozen=True)
class PairedScoreComparison:
    """Paired comparison of MQM scores (`system_b - system_a`).

    `missing_a` counts the items where `system_a` is missing (B score only);
    `missing_b` counts the items where `system_b` is missing (A score only).
    Items without both scores are never replaced by zero.
    """

    system_a: str
    system_b: str
    n_pairs: int
    missing_a: int
    missing_b: int
    mean_delta: float | None
    median_delta: float | None
    stdev_delta: float | None
    ci: BootstrapInterval
    cohens_dz: float | None
    rank_biserial: float | None
    sign_test_p: float | None
    permutation_p: float | None
    permutations: int
    ci_excludes_zero: bool | None

    def to_dict(self) -> dict[str, object]:
        return {
            "system_a": self.system_a,
            "system_b": self.system_b,
            "direction": "system_b_minus_system_a",
            "n_pairs": self.n_pairs,
            "missing_a": self.missing_a,
            "missing_b": self.missing_b,
            "mean_delta": _round(self.mean_delta),
            "median_delta": _round(self.median_delta),
            "stdev_delta": _round(self.stdev_delta),
            "ci": self.ci.to_dict(),
            "effect_sizes": {
                "cohens_dz": _round(self.cohens_dz),
                "rank_biserial": _round(self.rank_biserial),
            },
            "tests": {
                "sign_test_p": _round(self.sign_test_p),
                "permutation_p": _round(self.permutation_p),
                "permutations": self.permutations,
            },
            "ci_excludes_zero": self.ci_excludes_zero,
        }


@dataclass(frozen=True)
class ScoreStratum:
    """A subset of scores (overall, witness or non-witness)."""

    label: str
    n_items: int
    systems: dict[str, MeanEstimate]
    paired: PairedScoreComparison | None

    def to_dict(self) -> dict[str, object]:
        return {
            "label": self.label,
            "n_items": self.n_items,
            "systems": {
                name: estimate.to_dict() for name, estimate in self.systems.items()
            },
            "paired": None if self.paired is None else self.paired.to_dict(),
        }


@dataclass(frozen=True)
class MqmScoreReport:
    """MQM score report: overall and `is_witness` strata."""

    system_a: str
    system_b: str
    overall: ScoreStratum
    by_witness: dict[str, ScoreStratum]

    def to_dict(self) -> dict[str, object]:
        return {
            "system_a": self.system_a,
            "system_b": self.system_b,
            "overall": self.overall.to_dict(),
            "by_witness": {
                key: stratum.to_dict() for key, stratum in self.by_witness.items()
            },
        }


def _round(value: float | None, digits: int = 6) -> float | None:
    return None if value is None else round(value, digits)


def _derive_seed(seed: int, *parts: str) -> int:
    payload = ":".join([str(seed), *parts]).encode("utf-8")
    return int.from_bytes(hashlib.sha256(payload).digest()[:8], "big")


def _ci_method(alpha: float) -> str:
    return (
        f"bootstrap_percentile_{alpha / 2 * 100:g}_{(1 - alpha / 2) * 100:g}"
    )


def _ci_label(alpha: float) -> str:
    return f"{(1 - alpha) * 100:g}%"


def _percentile(values: Sequence[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * q
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    fraction = position - lower
    return ordered[lower] * (1.0 - fraction) + ordered[upper] * fraction


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _median(values: Sequence[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2.0


def _sample_stdev(values: Sequence[float]) -> float | None:
    if len(values) < 2:
        return None
    average = sum(values) / len(values)
    variance = sum((value - average) ** 2 for value in values) / (len(values) - 1)
    return math.sqrt(variance)


def _empty_interval(replicates: int, alpha: float) -> BootstrapInterval:
    return BootstrapInterval(
        low=None,
        high=None,
        replicates=replicates,
        n_defined=0,
        n_skipped=replicates,
        method=_ci_method(alpha),
        alpha=alpha,
    )


def _check_parameters(replicates: int, alpha: float) -> None:
    if replicates < 1:
        raise ValueError(f"replicates doit etre >= 1 (recu {replicates})")
    if not 0.0 < alpha < 1.0:
        raise ValueError(f"alpha doit etre dans (0, 1) (recu {alpha})")


def _mapping(value: object, context: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{context} : objet JSON attendu")
    return value


def _text(raw: Mapping[str, Any], key: str, context: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{context} : `{key}` texte non vide attendu")
    return value.strip()


def _optional_bool(raw: Mapping[str, Any], key: str, context: str) -> bool:
    value = raw.get(key, False)
    if not isinstance(value, bool):
        raise ValueError(f"{context} : `{key}` booleen attendu")
    return value


def loads_ratings(text: str, *, source: str = "<texte>") -> list[Rating]:
    """Load labels in long JSONL format (strict schema)."""
    ratings: list[Rating] = []
    seen: set[tuple[str, str]] = set()
    for lineno, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        context = f"{source}:{lineno}"
        try:
            raw = _mapping(json.loads(line), context)
        except json.JSONDecodeError as exc:
            raise AgreementError(f"{context} : ligne illisible ({exc})") from exc
        except ValueError as exc:
            raise AgreementError(str(exc)) from exc
        unknown = set(raw) - RATING_FIELDS
        if unknown:
            raise AgreementError(
                f"{context} : colonne(s) inconnue(s) {sorted(unknown)}"
            )
        try:
            item_id = _text(raw, "item_id", context)
            annotator = _text(raw, "annotator", context)
            label = _text(raw, "label", context)
            is_witness = _optional_bool(raw, "is_witness", context)
        except ValueError as exc:
            raise AgreementError(str(exc)) from exc
        key = (item_id, annotator)
        if key in seen:
            raise AgreementError(
                f"{context} : doublon (item_id={item_id!r}, annotator={annotator!r})"
            )
        seen.add(key)
        ratings.append(
            Rating(
                item_id=item_id,
                annotator=annotator,
                label=label,
                is_witness=is_witness,
            )
        )
    ratings.sort(key=lambda rating: (rating.item_id, rating.annotator))
    return ratings


def load_ratings(path: str | Path) -> list[Rating]:
    return loads_ratings(Path(path).read_text(encoding="utf-8"), source=str(path))


def loads_scores(text: str, *, source: str = "<texte>") -> list[ScoreRow]:
    """Load MQM scores in long JSONL format (strict schema)."""
    rows: list[ScoreRow] = []
    seen: set[tuple[str, str]] = set()
    for lineno, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        context = f"{source}:{lineno}"
        try:
            raw = _mapping(json.loads(line), context)
        except json.JSONDecodeError as exc:
            raise ScoreError(f"{context} : ligne illisible ({exc})") from exc
        except ValueError as exc:
            raise ScoreError(str(exc)) from exc
        unknown = set(raw) - SCORE_FIELDS
        if unknown:
            raise ScoreError(f"{context} : colonne(s) inconnue(s) {sorted(unknown)}")
        try:
            item_id = _text(raw, "item_id", context)
            system = _text(raw, "system", context)
            is_witness = _optional_bool(raw, "is_witness", context)
        except ValueError as exc:
            raise ScoreError(str(exc)) from exc
        raw_score = raw.get("score")
        if isinstance(raw_score, bool) or not isinstance(raw_score, (int, float)):
            raise ScoreError(f"{context} : `score` numerique attendu")
        score = float(raw_score)
        if not math.isfinite(score):
            raise ScoreError(f"{context} : `score` fini attendu")
        key = (item_id, system)
        if key in seen:
            raise ScoreError(
                f"{context} : doublon (item_id={item_id!r}, system={system!r})"
            )
        seen.add(key)
        rows.append(
            ScoreRow(
                item_id=item_id,
                system=system,
                score=score,
                is_witness=is_witness,
            )
        )
    rows.sort(key=lambda row: (row.item_id, row.system))
    return rows


def load_scores(path: str | Path) -> list[ScoreRow]:
    return loads_scores(Path(path).read_text(encoding="utf-8"), source=str(path))


def ratings_from_sheets(
    sheets: Mapping[str, Sequence[SheetRow]],
    *,
    is_witness: bool = False,
    witness_items: Collection[str] = (),
) -> list[Rating]:
    """Convert filled blind sheets (one per annotator).

    Each key of `sheets` is the annotator name; lines without a human decision
    (`human is None`) are ignored. `is_witness` marks all items as witness;
    `witness_items` marks only the named IDs.
    """
    witness = set(witness_items)
    ratings: list[Rating] = []
    for annotator in sorted(sheets):
        seen: set[str] = set()
        for row in sheets[annotator]:
            if row.segment_id in seen:
                raise AgreementError(
                    f"feuille {annotator!r} : segment_id duplique {row.segment_id!r}"
                )
            seen.add(row.segment_id)
            if row.human is None:
                continue
            ratings.append(
                Rating(
                    item_id=row.segment_id,
                    annotator=annotator,
                    label=row.human,
                    is_witness=is_witness or row.segment_id in witness,
                )
            )
    if not ratings:
        raise AgreementError("aucune decision humaine dans les feuilles fournies")
    ratings.sort(key=lambda rating: (rating.item_id, rating.annotator))
    return ratings


def ratings_from_annotations(
    annotator: str,
    annotations: Sequence[AnnotatedSegment],
    *,
    is_witness: bool = False,
    witness_items: Collection[str] = (),
) -> list[Rating]:
    """Convert a `calibrate` set (one annotator) into labels."""
    witness = set(witness_items)
    ratings: list[Rating] = []
    for item in annotations:
        label = getattr(item.human, "value", str(item.human))
        ratings.append(
            Rating(
                item_id=item.segment_id,
                annotator=annotator,
                label=str(label),
                is_witness=is_witness or item.segment_id in witness,
            )
        )
    if not ratings:
        raise AgreementError("aucune annotation dans le jeu fourni")
    ratings.sort(key=lambda rating: (rating.item_id, rating.annotator))
    return ratings


def _group_ratings(
    ratings: Sequence[Rating],
) -> tuple[dict[str, dict[str, str]], dict[str, bool]]:
    by_item: dict[str, dict[str, str]] = {}
    witness: dict[str, bool] = {}
    for rating in ratings:
        labels = by_item.setdefault(rating.item_id, {})
        if rating.annotator in labels:
            raise AgreementError(
                f"item {rating.item_id!r} : annotateur {rating.annotator!r} "
                "present deux fois"
            )
        labels[rating.annotator] = rating.label
        if rating.item_id in witness and witness[rating.item_id] != rating.is_witness:
            raise AgreementError(
                f"item {rating.item_id!r} : `is_witness` contradictoire"
            )
        witness[rating.item_id] = rating.is_witness
    return by_item, witness


def _annotators(by_item: Mapping[str, Mapping[str, str]]) -> tuple[str, ...]:
    return tuple(
        sorted({annotator for labels in by_item.values() for annotator in labels})
    )


def cohen_kappa(pairs: Sequence[tuple[str, str]]) -> float | None:
    """Cohen kappa on label pairs (two annotators).

    `None` if the set is empty or if the expected agreement equals 1 (single
    class on both sides): an undefined kappa is never reported as perfect.
    """
    n = len(pairs)
    if n == 0:
        return None
    categories = sorted({a for a, _b in pairs} | {b for _a, b in pairs})
    counts_a = Counter(a for a, _b in pairs)
    counts_b = Counter(b for _a, b in pairs)
    observed = sum(1 for a, b in pairs if a == b) / n
    expected = sum(
        (counts_a[category] / n) * (counts_b[category] / n)
        for category in categories
    )
    if expected >= 1.0:
        return None
    return (observed - expected) / (1.0 - expected)


def fleiss_kappa(units: Sequence[Sequence[str]]) -> float | None:
    """Fleiss kappa on complete items (same number of annotators).

    Each unit carries the labels of all annotators (one per annotator, no
    missing). `None` if the set is empty or if the expected agreement equals 1.
    """
    if not units:
        return None
    m = len(units[0])
    if m < 2:
        raise AgreementError("Fleiss exige au moins deux annotateurs par item")
    for unit in units:
        if len(unit) != m:
            raise AgreementError(
                "Fleiss exige des items complets avec le meme nombre "
                "d'annotateurs ; utiliser Krippendorff pour les manquants"
            )
    categories = sorted({label for unit in units for label in unit})
    index = {category: position for position, category in enumerate(categories)}
    matrix = [[0] * len(categories) for _ in units]
    for row_index, unit in enumerate(units):
        for label in unit:
            matrix[row_index][index[label]] += 1
    p_sum = 0.0
    for counts in matrix:
        p_sum += sum(count * (count - 1) for count in counts) / (m * (m - 1))
    p_bar = p_sum / len(units)
    totals = [sum(counts[column] for counts in matrix) for column in range(len(categories))]
    p_categories = [total / (len(units) * m) for total in totals]
    p_expected = sum(value * value for value in p_categories)
    if p_expected >= 1.0:
        return None
    return (p_bar - p_expected) / (1.0 - p_expected)


def krippendorff_alpha_nominal(units: Sequence[Sequence[str]]) -> float | None:
    """Nominal Krippendorff alpha (variable number of annotators).

    Each unit carries the labels available for the item (at least two).
    Items with fewer than two labels must be filtered upstream; `None` if the
    set is empty or if the expected disagreement is zero.
    """
    if not units:
        return None
    for unit in units:
        if len(unit) < 2:
            raise AgreementError(
                "Krippendorff exige au moins deux etiquettes par item"
            )
    n = sum(len(unit) for unit in units)
    if n < 2:
        return None
    totals: Counter[str] = Counter()
    for unit in units:
        totals.update(unit)
    expected = sum(
        count * (n - count) for count in totals.values()
    ) / (n * (n - 1))
    if expected <= 0.0:
        return None
    observed = 0.0
    for unit in units:
        m = len(unit)
        local = Counter(unit)
        observed += sum(
            count * (m - count) for count in local.values()
        ) / (m - 1)
    observed /= n
    return 1.0 - observed / expected


def _cohen_pairs(
    by_item: Mapping[str, Mapping[str, str]], annotators: Sequence[str]
) -> tuple[list[tuple[str, str]], int]:
    if len(annotators) != 2:
        raise AgreementError(
            f"Cohen exige exactement deux annotateurs (recu {len(annotators)})"
        )
    first, second = annotators
    pairs: list[tuple[str, str]] = []
    excluded = 0
    for item_id in sorted(by_item):
        labels = by_item[item_id]
        if first in labels and second in labels:
            pairs.append((labels[first], labels[second]))
        else:
            excluded += 1
    return pairs, excluded


def _fleiss_units(
    by_item: Mapping[str, Mapping[str, str]], annotators: Sequence[str]
) -> list[list[str]]:
    if len(annotators) < 2:
        raise AgreementError("Fleiss exige au moins deux annotateurs")
    expected = tuple(sorted(annotators))
    units: list[list[str]] = []
    for item_id in sorted(by_item):
        labels = by_item[item_id]
        if tuple(sorted(labels)) != expected:
            raise AgreementError(
                f"item {item_id!r} : Fleiss exige tous les annotateurs "
                "(items complets) ; utiliser Krippendorff pour les manquants"
            )
        units.append([labels[annotator] for annotator in expected])
    return units


def _krippendorff_units(
    by_item: Mapping[str, Mapping[str, str]]
) -> tuple[list[list[str]], int]:
    units: list[list[str]] = []
    excluded = 0
    for item_id in sorted(by_item):
        labels = by_item[item_id]
        if len(labels) < 2:
            excluded += 1
            continue
        units.append([labels[annotator] for annotator in sorted(labels)])
    return units, excluded


def _bootstrap_pairs(
    pairs: Sequence[tuple[str, str]],
    *,
    seed: int,
    replicates: int,
    alpha: float,
) -> BootstrapInterval:
    if not pairs:
        return _empty_interval(replicates, alpha)
    rng = random.Random(seed)
    n = len(pairs)
    samples: list[float] = []
    skipped = 0
    for _ in range(replicates):
        resampled = [pairs[rng.randrange(n)] for _ in range(n)]
        value = cohen_kappa(resampled)
        if value is None:
            skipped += 1
        else:
            samples.append(value)
    return BootstrapInterval(
        low=_percentile(samples, alpha / 2.0),
        high=_percentile(samples, 1.0 - alpha / 2.0),
        replicates=replicates,
        n_defined=len(samples),
        n_skipped=skipped,
        method=_ci_method(alpha),
        alpha=alpha,
    )


def _bootstrap_units(
    units: Sequence[Sequence[str]],
    estimator: Callable[[list[list[str]]], float | None],
    *,
    seed: int,
    replicates: int,
    alpha: float,
) -> BootstrapInterval:
    if not units:
        return _empty_interval(replicates, alpha)
    rng = random.Random(seed)
    n = len(units)
    samples: list[float] = []
    skipped = 0
    for _ in range(replicates):
        resampled = [list(units[rng.randrange(n)]) for _ in range(n)]
        value = estimator(resampled)
        if value is None:
            skipped += 1
        else:
            samples.append(value)
    return BootstrapInterval(
        low=_percentile(samples, alpha / 2.0),
        high=_percentile(samples, 1.0 - alpha / 2.0),
        replicates=replicates,
        n_defined=len(samples),
        n_skipped=skipped,
        method=_ci_method(alpha),
        alpha=alpha,
    )


def _estimate(
    method: str,
    ratings: Sequence[Rating],
    *,
    seed: int,
    replicates: int,
    alpha: float,
) -> AgreementEstimate:
    by_item, _witness = _group_ratings(ratings)
    annotators = _annotators(by_item)
    if len(annotators) < 2:
        raise AgreementError(
            f"au moins deux annotateurs requis (recu {len(annotators)})"
        )
    if method == METHOD_COHEN:
        pairs, excluded = _cohen_pairs(by_item, annotators)
        return AgreementEstimate(
            method=METHOD_COHEN,
            value=cohen_kappa(pairs),
            n_units=len(pairs),
            n_ratings=2 * len(pairs),
            n_annotators=len(annotators),
            n_items_excluded=excluded,
            ci=_bootstrap_pairs(
                pairs, seed=seed, replicates=replicates, alpha=alpha
            ),
        )
    if method == METHOD_FLEISS:
        units = _fleiss_units(by_item, annotators)
        return AgreementEstimate(
            method=METHOD_FLEISS,
            value=fleiss_kappa(units),
            n_units=len(units),
            n_ratings=sum(len(unit) for unit in units),
            n_annotators=len(annotators),
            n_items_excluded=0,
            ci=_bootstrap_units(
                units,
                fleiss_kappa,
                seed=seed,
                replicates=replicates,
                alpha=alpha,
            ),
        )
    if method == METHOD_KRIPPENDORFF:
        units, excluded = _krippendorff_units(by_item)
        return AgreementEstimate(
            method=METHOD_KRIPPENDORFF,
            value=krippendorff_alpha_nominal(units),
            n_units=len(units),
            n_ratings=sum(len(unit) for unit in units),
            n_annotators=len(annotators),
            n_items_excluded=excluded,
            ci=_bootstrap_units(
                units,
                krippendorff_alpha_nominal,
                seed=seed,
                replicates=replicates,
                alpha=alpha,
            ),
        )
    raise AgreementError(f"methode inconnue : {method!r}")


def _resolve_method(method: str, n_annotators: int) -> str:
    if method == "auto":
        return METHOD_COHEN if n_annotators == 2 else METHOD_KRIPPENDORFF
    if method == "cohen":
        if n_annotators != 2:
            raise AgreementError(
                f"Cohen exige exactement deux annotateurs (recu {n_annotators})"
            )
        return METHOD_COHEN
    if method == "fleiss":
        return METHOD_FLEISS
    if method == "krippendorff":
        return METHOD_KRIPPENDORFF
    raise AgreementError(
        f"methode inconnue {method!r} (attendu : {', '.join(METHOD_CHOICES)})"
    )


def interannotator_agreement(
    ratings: Sequence[Rating],
    *,
    method: str = "auto",
    seed: int = DEFAULT_SEED,
    replicates: int = DEFAULT_REPLICATES,
    alpha: float = DEFAULT_ALPHA,
) -> InterAnnotatorReport:
    """Inter-annotator agreement overall, per pair and per `is_witness` stratum.

    `method`: `auto` (Cohen for two annotators, Krippendorff otherwise),
    `cohen`, `fleiss` or `krippendorff`. The CIs are percentile bootstraps on
    the items, fixed seed. Unmeasurable strata (fewer than two annotators, or a
    method constraint) are listed in `unmeasured_strata`; a stratum with no
    item is simply omitted.
    """
    _check_parameters(replicates, alpha)
    if not ratings:
        raise AgreementError("aucune etiquette fournie")
    method = method.strip().lower()
    by_item, _witness = _group_ratings(ratings)
    annotators = _annotators(by_item)
    if len(annotators) < 2:
        raise AgreementError(
            f"au moins deux annotateurs requis (recu {len(annotators)})"
        )
    resolved = _resolve_method(method, len(annotators))
    overall = _estimate(
        resolved,
        ratings,
        seed=_derive_seed(seed, "overall"),
        replicates=replicates,
        alpha=alpha,
    )
    by_witness: dict[str, AgreementEstimate] = {}
    unmeasured: list[str] = []
    for key, flag in (("witness", True), ("non_witness", False)):
        subset = [rating for rating in ratings if rating.is_witness is flag]
        if not subset:
            continue
        if len({rating.annotator for rating in subset}) < 2:
            unmeasured.append(key)
            continue
        try:
            by_witness[key] = _estimate(
                resolved,
                subset,
                seed=_derive_seed(seed, key),
                replicates=replicates,
                alpha=alpha,
            )
        except AgreementError:
            # Method constraint on this stratum (e.g. incomplete Fleiss):
            # the stratum is reported, the overall report remains usable.
            unmeasured.append(key)
    pairwise: list[PairwiseAgreement] = []
    for index, first in enumerate(annotators):
        for second in annotators[index + 1 :]:
            common = [
                item_id
                for item_id, labels in by_item.items()
                if first in labels and second in labels
            ]
            if not common:
                continue
            common_items = set(common)
            subset = [
                rating
                for rating in ratings
                if rating.annotator in (first, second)
                and rating.item_id in common_items
            ]
            estimate = _estimate(
                METHOD_COHEN,
                subset,
                seed=_derive_seed(seed, "pair", first, second),
                replicates=replicates,
                alpha=alpha,
            )
            pairwise.append(
                PairwiseAgreement(
                    annotator_a=first,
                    annotator_b=second,
                    estimate=estimate,
                )
            )
    return InterAnnotatorReport(
        method=resolved,
        overall=overall,
        by_witness=by_witness,
        pairwise=tuple(pairwise),
        n_items=len(by_item),
        n_annotators=len(annotators),
        annotators=annotators,
        unmeasured_strata=tuple(unmeasured),
    )


def _bootstrap_mean(
    values: Sequence[float],
    *,
    seed: int,
    replicates: int,
    alpha: float,
) -> BootstrapInterval:
    if not values:
        return _empty_interval(replicates, alpha)
    rng = random.Random(seed)
    n = len(values)
    samples: list[float] = []
    for _ in range(replicates):
        total = 0.0
        for _ in range(n):
            total += values[rng.randrange(n)]
        mean = total / n
        if not math.isfinite(mean):
            raise ValueError("moyenne bootstrap non finie")
        samples.append(mean)
    return BootstrapInterval(
        low=_percentile(samples, alpha / 2.0),
        high=_percentile(samples, 1.0 - alpha / 2.0),
        replicates=replicates,
        n_defined=len(samples),
        n_skipped=0,
        method=_ci_method(alpha),
        alpha=alpha,
    )


def mean_estimate(
    label: str,
    values: Sequence[float],
    *,
    seed: int = DEFAULT_SEED,
    replicates: int = DEFAULT_REPLICATES,
    alpha: float = DEFAULT_ALPHA,
) -> MeanEstimate:
    """Mean, median, standard deviation and bootstrap CI of a system.

    Any non-finite value is rejected: a mean or CI silently `nan` / `inf`
    would be worse than an explicit error.
    """
    _check_parameters(replicates, alpha)
    for value in values:
        if not math.isfinite(value):
            raise ValueError(f"valeur non finie pour {label!r}")
    return MeanEstimate(
        label=label,
        n=len(values),
        mean=_mean(values),
        median=_median(values),
        stdev=_sample_stdev(values),
        ci=_bootstrap_mean(
            values,
            seed=_derive_seed(seed, "mean", label),
            replicates=replicates,
            alpha=alpha,
        ),
    )


def _average_ranks(values: Sequence[float]) -> list[float]:
    """Average ranks (shared ties) of the non-zero absolute values."""
    indexed = sorted(
        ((abs(value), position) for position, value in enumerate(values) if value != 0.0),
        key=lambda pair: pair[0],
    )
    ranks = [0.0] * len(values)
    cursor = 0
    while cursor < len(indexed):
        end = cursor + 1
        while end < len(indexed) and indexed[end][0] == indexed[cursor][0]:
            end += 1
        average = (cursor + 1 + end) / 2.0
        for _magnitude, position in indexed[cursor:end]:
            ranks[position] = average
        cursor = end
    return ranks


def _rank_biserial(deltas: Sequence[float]) -> float | None:
    nonzero = [delta for delta in deltas if delta != 0.0]
    if not nonzero:
        return None
    ranks = _average_ranks(deltas)
    positive = sum(
        rank for delta, rank in zip(deltas, ranks, strict=True) if delta > 0.0
    )
    negative = sum(
        rank for delta, rank in zip(deltas, ranks, strict=True) if delta < 0.0
    )
    total = positive + negative
    if total <= 0.0:
        return None
    return (positive - negative) / total


def _sign_test_p_value(positive: int, negative: int) -> float:
    """Exact two-sided sign test (normal approximation beyond 200)."""
    n = positive + negative
    if n == 0:
        return 1.0
    if n <= 200:
        tail = min(positive, negative)
        count: int = sum(math.comb(n, index) for index in range(tail + 1))
        return min(1.0, 2.0 * count / float(2**n))
    z = (abs(positive - negative) - 1.0) / math.sqrt(n)
    return min(1.0, math.erfc(z / math.sqrt(2.0)))


def _permutation_p_value(
    deltas: Sequence[float],
    *,
    seed: int,
    permutations: int,
) -> float | None:
    """Sign-flip permutation test (two-sided, fixed seed)."""
    if not deltas:
        return None
    if permutations < 1:
        raise ValueError(f"permutations doit etre >= 1 (recu {permutations})")
    observed = abs(_mean(deltas) or 0.0)
    rng = random.Random(seed)
    extreme = 0
    for _ in range(permutations):
        total = 0.0
        for delta in deltas:
            total += delta if rng.random() < 0.5 else -delta
        if abs(total / len(deltas)) >= observed - 1e-12:
            extreme += 1
    return (1 + extreme) / (permutations + 1)


def _paired_from_grouped(
    by_item: Mapping[str, Mapping[str, float]],
    system_a: str,
    system_b: str,
    *,
    seed: int,
    replicates: int,
    alpha: float,
    permutations: int,
) -> PairedScoreComparison:
    deltas: list[float] = []
    missing_a = 0
    missing_b = 0
    for item_id in sorted(by_item):
        scores = by_item[item_id]
        has_a = system_a in scores
        has_b = system_b in scores
        if has_a and has_b:
            delta = scores[system_b] - scores[system_a]
            if not math.isfinite(delta):
                raise ScoreError(f"item {item_id!r} : difference non finie")
            deltas.append(delta)
        elif has_b:
            missing_a += 1
        elif has_a:
            missing_b += 1
    if not deltas:
        return PairedScoreComparison(
            system_a=system_a,
            system_b=system_b,
            n_pairs=0,
            missing_a=missing_a,
            missing_b=missing_b,
            mean_delta=None,
            median_delta=None,
            stdev_delta=None,
            ci=_empty_interval(replicates, alpha),
            cohens_dz=None,
            rank_biserial=None,
            sign_test_p=None,
            permutation_p=None,
            permutations=permutations,
            ci_excludes_zero=None,
        )
    mean_delta = _mean(deltas)
    stdev_delta = _sample_stdev(deltas)
    cohens_dz = (
        mean_delta / stdev_delta
        if mean_delta is not None and stdev_delta not in (None, 0.0)
        else None
    )
    ci = _bootstrap_mean(
        deltas,
        seed=_derive_seed(seed, "paired", system_a, system_b),
        replicates=replicates,
        alpha=alpha,
    )
    positive = sum(1 for delta in deltas if delta > 0.0)
    negative = sum(1 for delta in deltas if delta < 0.0)
    ci_excludes_zero = (
        None
        if ci.low is None or ci.high is None
        else (ci.low > 0.0 or ci.high < 0.0)
    )
    return PairedScoreComparison(
        system_a=system_a,
        system_b=system_b,
        n_pairs=len(deltas),
        missing_a=missing_a,
        missing_b=missing_b,
        mean_delta=mean_delta,
        median_delta=_median(deltas),
        stdev_delta=stdev_delta,
        ci=ci,
        cohens_dz=cohens_dz,
        rank_biserial=_rank_biserial(deltas),
        sign_test_p=_sign_test_p_value(positive, negative),
        permutation_p=_permutation_p_value(
            deltas,
            seed=_derive_seed(seed, "permutation", system_a, system_b),
            permutations=permutations,
        ),
        permutations=permutations,
        ci_excludes_zero=ci_excludes_zero,
    )


def _group_scores(
    rows: Sequence[ScoreRow],
) -> tuple[dict[str, dict[str, float]], dict[str, bool]]:
    by_item: dict[str, dict[str, float]] = {}
    witness: dict[str, bool] = {}
    for row in rows:
        scores = by_item.setdefault(row.item_id, {})
        if row.system in scores:
            raise ScoreError(
                f"item {row.item_id!r} : systeme {row.system!r} present deux fois"
            )
        scores[row.system] = row.score
        if row.item_id in witness and witness[row.item_id] != row.is_witness:
            raise ScoreError(
                f"item {row.item_id!r} : `is_witness` contradictoire"
            )
        witness[row.item_id] = row.is_witness
    return by_item, witness


def _score_stratum(
    label: str,
    rows: Sequence[ScoreRow],
    system_a: str,
    system_b: str,
    *,
    seed: int,
    replicates: int,
    alpha: float,
    permutations: int,
) -> ScoreStratum:
    by_item, _witness = _group_scores(rows)
    systems: dict[str, MeanEstimate] = {}
    for system in (system_a, system_b):
        values = [
            scores[system]
            for _item_id, scores in sorted(by_item.items())
            if system in scores
        ]
        systems[system] = mean_estimate(
            system,
            values,
            seed=_derive_seed(seed, "stratum", label, "mean", system),
            replicates=replicates,
            alpha=alpha,
        )
    paired = _paired_from_grouped(
        by_item,
        system_a,
        system_b,
        seed=_derive_seed(seed, "stratum", label),
        replicates=replicates,
        alpha=alpha,
        permutations=permutations,
    )
    return ScoreStratum(
        label=label,
        n_items=len(by_item),
        systems=systems,
        paired=paired,
    )


def mqm_score_report(
    rows: Sequence[ScoreRow],
    *,
    system_a: str,
    system_b: str,
    seed: int = DEFAULT_SEED,
    replicates: int = DEFAULT_REPLICATES,
    alpha: float = DEFAULT_ALPHA,
    permutations: int = DEFAULT_PERMUTATIONS,
) -> MqmScoreReport:
    """Compare two MQM score systems, overall and per `is_witness`.

    Items are paired on `item_id`; missing values on one side are counted,
    never replaced by zero. `system_a` and `system_b` must differ and each must
    carry at least one score. The tests and CIs are deterministic (seed derived
    per stratum and per metric).
    """
    _check_parameters(replicates, alpha)
    if permutations < 1:
        raise ValueError(f"permutations doit etre >= 1 (recu {permutations})")
    if not rows:
        raise ScoreError("aucun score fourni")
    system_a = system_a.strip()
    system_b = system_b.strip()
    if not system_a or not system_b:
        raise ScoreError("les deux systemes doivent etre non vides")
    if system_a == system_b:
        raise ScoreError("les deux systemes doivent differer")
    systems_present = {row.system for row in rows}
    for system in (system_a, system_b):
        if system not in systems_present:
            raise ScoreError(f"systeme absent : {system!r}")
    overall = _score_stratum(
        "all",
        rows,
        system_a,
        system_b,
        seed=_derive_seed(seed, "overall"),
        replicates=replicates,
        alpha=alpha,
        permutations=permutations,
    )
    by_witness: dict[str, ScoreStratum] = {}
    for key, flag in (("witness", True), ("non_witness", False)):
        subset = [row for row in rows if row.is_witness is flag]
        if not subset:
            continue
        by_witness[key] = _score_stratum(
            key,
            subset,
            system_a,
            system_b,
            seed=_derive_seed(seed, key),
            replicates=replicates,
            alpha=alpha,
            permutations=permutations,
        )
    return MqmScoreReport(
        system_a=system_a,
        system_b=system_b,
        overall=overall,
        by_witness=by_witness,
    )


def _fmt(value: float | None, digits: int = 3) -> str:
    return "n/a" if value is None else f"{value:.{digits}f}"


def _fmt_bool(value: bool | None) -> str:
    return "n/a" if value is None else str(value).lower()


def _format_estimate(estimate: AgreementEstimate, alpha: float) -> str:
    ci = (
        f"[{_fmt(estimate.ci.low)}, {_fmt(estimate.ci.high)}]"
        if estimate.ci.low is not None and estimate.ci.high is not None
        else "n/a"
    )
    return (
        f"value={_fmt(estimate.value)}, {_ci_label(alpha)} CI {ci} "
        f"(units={estimate.n_units}, ratings={estimate.n_ratings}, "
        f"excluded_items={estimate.n_items_excluded}, "
        f"bootstrap={estimate.ci.n_defined}/{estimate.ci.replicates} defined)"
    )


def format_agreement(report: InterAnnotatorReport) -> str:
    """Render the agreement report in a documentable form (plain text)."""
    alpha = report.overall.ci.alpha
    lines = [
        f"inter-annotator agreement: {report.method}",
        f"items: {report.n_items}, annotators: {report.n_annotators} "
        f"({', '.join(report.annotators)})",
        f"overall: {_format_estimate(report.overall, alpha)}",
        "pairwise Cohen:",
    ]
    if report.pairwise:
        for pair in report.pairwise:
            lines.append(
                f"  {pair.annotator_a}/{pair.annotator_b}: "
                f"{_format_estimate(pair.estimate, alpha)}"
            )
    else:
        lines.append("  none")
    for key in ("witness", "non_witness"):
        estimate = report.by_witness.get(key)
        if estimate is not None:
            lines.append(f"{key}: {_format_estimate(estimate, alpha)}")
    if report.unmeasured_strata:
        lines.append(
            "unmeasured strata: " + ", ".join(report.unmeasured_strata)
        )
    return "\n".join(lines)


def _format_mean(estimate: MeanEstimate, alpha: float) -> str:
    ci = (
        f"[{_fmt(estimate.ci.low)}, {_fmt(estimate.ci.high)}]"
        if estimate.ci.low is not None and estimate.ci.high is not None
        else "n/a"
    )
    return (
        f"n={estimate.n}, mean={_fmt(estimate.mean)}, "
        f"median={_fmt(estimate.median)}, stdev={_fmt(estimate.stdev)}, "
        f"{_ci_label(alpha)} CI {ci}"
    )


def _format_paired(paired: PairedScoreComparison, alpha: float) -> list[str]:
    ci = (
        f"[{_fmt(paired.ci.low)}, {_fmt(paired.ci.high)}]"
        if paired.ci.low is not None and paired.ci.high is not None
        else "n/a"
    )
    return [
        f"  paired ({paired.system_b} - {paired.system_a}): "
        f"n_pairs={paired.n_pairs}, mean_delta={_fmt(paired.mean_delta)}, "
        f"median_delta={_fmt(paired.median_delta)}, "
        f"stdev_delta={_fmt(paired.stdev_delta)}, {_ci_label(alpha)} CI {ci}",
        f"  missing: {paired.system_a}={paired.missing_a}, "
        f"{paired.system_b}={paired.missing_b}",
        f"  effect sizes: cohens_dz={_fmt(paired.cohens_dz)}, "
        f"rank_biserial={_fmt(paired.rank_biserial)}",
        f"  tests: sign_test_p={_fmt(paired.sign_test_p, 4)}, "
        f"permutation_p={_fmt(paired.permutation_p, 4)} "
        f"({paired.permutations} permutations)",
        f"  ci_excludes_zero={_fmt_bool(paired.ci_excludes_zero)}",
    ]


def _format_stratum(stratum: ScoreStratum, alpha: float) -> list[str]:
    lines = [f"{stratum.label}: items={stratum.n_items}"]
    for name in sorted(stratum.systems):
        lines.append(f"  {name}: {_format_mean(stratum.systems[name], alpha)}")
    if stratum.paired is not None:
        lines.extend(_format_paired(stratum.paired, alpha))
    return lines


def format_scores(report: MqmScoreReport) -> str:
    """Render the MQM score report in a documentable form (plain text)."""
    first_system = next(iter(report.overall.systems.values()))
    alpha = first_system.ci.alpha
    lines = [
        f"MQM score comparison: {report.system_a} vs {report.system_b} "
        f"(delta = {report.system_b} - {report.system_a})",
    ]
    lines.extend(_format_stratum(report.overall, alpha))
    for key in ("witness", "non_witness"):
        stratum = report.by_witness.get(key)
        if stratum is not None:
            lines.extend(_format_stratum(stratum, alpha))
    return "\n".join(lines)


__all__ = [
    "AgreementError",
    "AgreementEstimate",
    "BootstrapInterval",
    "DEFAULT_ALPHA",
    "DEFAULT_PERMUTATIONS",
    "DEFAULT_REPLICATES",
    "DEFAULT_SEED",
    "InterAnnotatorReport",
    "METHODS",
    "METHOD_CHOICES",
    "METHOD_COHEN",
    "METHOD_FLEISS",
    "METHOD_KRIPPENDORFF",
    "MeanEstimate",
    "MqmScoreReport",
    "PairwiseAgreement",
    "PairedScoreComparison",
    "Rating",
    "ScoreError",
    "ScoreRow",
    "ScoreStratum",
    "cohen_kappa",
    "fleiss_kappa",
    "format_agreement",
    "format_scores",
    "interannotator_agreement",
    "krippendorff_alpha_nominal",
    "load_ratings",
    "load_scores",
    "loads_ratings",
    "loads_scores",
    "mean_estimate",
    "mqm_score_report",
    "ratings_from_annotations",
    "ratings_from_sheets",
]
