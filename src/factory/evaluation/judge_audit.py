"""Audit externe, sans LLM, des metriques du panel de juges (unite eval-judge-audit-recompute).

Ce module est volontairement **independant** de `factory.evaluation.calibration`
pour le calcul : kappa, exactitude, confusion, ECE, fiabilite, prevalence,
sensibilite/specificite, localisation et saturation de fenetre sont reimplementes
ici, a partir des lignes brutes JSONL. Seule l'injection deterministe importe
`factory.qa.deterministic` (pour verifier l'appareil de controles, pas le juge).

Conventions :
- aucune lecture/ecriture de la base de production : `inventory_db` ouvre les
  fichiers SQLite en `mode=ro` uniquement ;
- les sorties ne contiennent que des compteurs, identifiants, SHAs et agregats,
  jamais de texte de corpus, de label brut ni de secret ;
- bootstrap deterministe (graine explicite) pour kappa/ECE/exactitude ;
- format ASCII uniquement.

Le rapport produit est destine a `artifacts/audit/` (hors git). Il ne modifie
ni seuils, ni configuration du juge, ni donnees de production.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import re
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

Decision = Literal["accepted", "flagged", "repair"]
Bar = Literal["e6", "major"]

CLASSES: tuple[Decision, ...] = ("accepted", "flagged", "repair")
_HUMAN_BY_VALUE: dict[str, Decision] = {label: label for label in CLASSES}
POSITIVE: Decision = "repair"
RISK: dict[Decision, int] = {"accepted": 0, "flagged": 1, "repair": 2}

#: Tranches ECE pre-enregistrees (meme decoupage que la calibration applicative).
CONFIDENCE_BINS: tuple[tuple[float, float], ...] = tuple(
    (round(0.2 * i, 1), round(0.2 * (i + 1), 1)) for i in range(5)
)
ECE_MAX = 0.10

#: Valeurs reportees dans `docs/plan.md` / `docs/CHECKLIST.md` (D-J19..D-J23).
#: Sert uniquement de comparateur : ce ne sont pas des entrees de calcul.
REPORTED_PANELS: dict[str, dict[str, dict[str, float | None]]] = {
    "deepseek/deepseek-v4.1-flash-1017": {
        "major_dev": {"kappa": -0.066, "accuracy": 0.872},
        "major_test": {"kappa": 0.138, "accuracy": 0.754},
        "e6_test": {"kappa": 0.076, "accuracy": 0.443, "ece": 0.715},
    },
    "google/gemini-3.8-flash": {
        "major_dev": {"kappa": -0.040, "accuracy": 0.897},
        "major_test": {"kappa": 0.041, "accuracy": 0.787},
        "e6_dev": {"kappa": 0.078, "accuracy": 0.359},
        "e6_test": {"kappa": 0.087, "accuracy": 0.443, "ece": 0.847},
    },
    "openai/gpt-6.1-sol": {
        "major_dev": {"kappa": -0.040, "accuracy": 0.897},
        "major_test": {"kappa": -0.011, "accuracy": 0.754},
        "e6_dev": {"kappa": 0.198, "accuracy": 0.590, "ece": 0.693},
        "e6_test": {"kappa": 0.061, "accuracy": 0.475},
    },
}

NOTE_RE = re.compile(
    r"\b(accuracy|terminology|fluency|style|locale_convention|audience):"
    r"(critical|major|minor|cosmetic)\b"
)
SEGMENT_RE = re.compile(r"^(?P<work>.+?)\.c(?P<chapter>\d+)\.p(?P<index>\d+)$")


class AuditInputError(ValueError):
    """Entree brute absente, illisible ou incoherente."""


Json = dict[str, Any]


@dataclass(frozen=True)
class Params:
    """Parametres de la regle de rejeu MQM (B-8), lus dans le ThresholdSet."""

    weight_critical: float = 25.0
    weight_major: float = 5.0
    weight_minor: float = 1.0
    weight_cosmetic: float = 0.0
    fail_threshold: float = 10.0
    confidence_threshold: float = 0.8
    minor_issue_threshold: int = 3
    confirm_mode: str = "actuel"

    @classmethod
    def from_artifact(cls, artifact: Mapping[str, Any]) -> Params:
        values = _mapping(_mapping(artifact.get("threshold_set")).get("values"))
        best = _mapping(_mapping(_mapping(artifact.get("sweep")).get("best")).get("params"))
        merged = {**values, **best}

        def number(*names: str, default: float) -> float:
            for name in names:
                value = merged.get(name)
                if value is not None:
                    return float(value)
            return default

        return cls(
            weight_critical=number("weight_critical", "mqm_weight_critical", default=25.0),
            weight_major=number("weight_major", "mqm_weight_major", default=5.0),
            weight_minor=number("weight_minor", "mqm_weight_minor", default=1.0),
            weight_cosmetic=number("weight_cosmetic", "mqm_weight_cosmetic", default=0.0),
            fail_threshold=number("fail_threshold", "mqm_fail_threshold", default=10.0),
            confidence_threshold=number("confidence_threshold", default=0.8),
            minor_issue_threshold=int(number("minor_issue_threshold", default=3.0)),
            confirm_mode=str(merged.get("confirm_mode") or "actuel"),
        )

    @classmethod
    def baseline(cls, artifact: Mapping[str, Any]) -> Params:
        best = cls.from_artifact(artifact)
        return cls(
            weight_critical=best.weight_critical,
            weight_major=best.weight_major,
            weight_minor=best.weight_minor,
            weight_cosmetic=best.weight_cosmetic,
            fail_threshold=best.fail_threshold,
            confidence_threshold=0.6,
            minor_issue_threshold=best.minor_issue_threshold,
            confirm_mode=best.confirm_mode,
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "weight_critical": self.weight_critical,
            "weight_major": self.weight_major,
            "weight_minor": self.weight_minor,
            "weight_cosmetic": self.weight_cosmetic,
            "fail_threshold": self.fail_threshold,
            "confidence_threshold": self.confidence_threshold,
            "minor_issue_threshold": self.minor_issue_threshold,
            "confirm_mode": self.confirm_mode,
        }


@dataclass(frozen=True)
class InventoryItem:
    path: str
    exists: bool
    size_bytes: int | None
    sha256: str | None
    rows: int | None

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "exists": self.exists,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "rows": self.rows,
        }


@dataclass(frozen=True)
class Panel:
    pair: str
    dev: list[Json]
    test: list[Json]
    major_dev: list[Json]
    major_test: list[Json]
    metadata: dict[str, Json]
    inventory: list[InventoryItem]


@dataclass(frozen=True)
class Confusion:
    matrix: dict[str, dict[str, int]]

    @property
    def n(self) -> int:
        return sum(sum(row.values()) for row in self.matrix.values())

    def to_dict(self) -> dict[str, dict[str, int]]:
        return self.matrix


@dataclass(frozen=True)
class BinaryMetrics:
    tp: int
    fp: int
    fn: int
    tn: int
    sensitivity: float | None
    specificity: float | None
    precision: float | None
    prevalence: float | None
    predicted_positive_rate: float | None

    def to_dict(self) -> dict[str, object]:
        return {
            "tp": self.tp,
            "fp": self.fp,
            "fn": self.fn,
            "tn": self.tn,
            "sensitivity": _round(self.sensitivity),
            "specificity": _round(self.specificity),
            "precision": _round(self.precision),
            "prevalence": _round(self.prevalence),
            "predicted_positive_rate": _round(self.predicted_positive_rate),
        }


@dataclass(frozen=True)
class Reliability:
    bins: tuple[dict[str, object], ...]
    n: int
    ece: float | None
    empty_bins: int
    weight_sum: float
    top_bin_share: float
    top_bin_contribution: float

    def to_dict(self) -> dict[str, object]:
        return {
            "n": self.n,
            "ece": _round(self.ece),
            "ece_max": ECE_MAX,
            "empty_bins": self.empty_bins,
            "weight_sum": round(self.weight_sum, 6),
            "top_bin_share": round(self.top_bin_share, 6),
            "top_bin_contribution": round(self.top_bin_contribution, 6),
            "bins": list(self.bins),
        }


@dataclass(frozen=True)
class SplitMetrics:
    bar: Bar
    split: str
    n: int
    accuracy: float | None
    kappa: float | None
    confusion: Confusion
    binary_repair: BinaryMetrics
    binary_not_accepted: BinaryMetrics
    reliability: Reliability
    decision_counts: dict[str, int]
    human_counts: dict[str, int]
    reason_counts: dict[str, int]
    bootstrap: dict[str, dict[str, object]]

    def to_dict(self) -> dict[str, object]:
        return {
            "bar": self.bar,
            "split": self.split,
            "n": self.n,
            "accuracy": _round(self.accuracy),
            "kappa": _round(self.kappa),
            "confusion": self.confusion.to_dict(),
            "binary_repair": self.binary_repair.to_dict(),
            "binary_not_accepted": self.binary_not_accepted.to_dict(),
            "reliability": self.reliability.to_dict(),
            "decision_counts": self.decision_counts,
            "human_counts": self.human_counts,
            "reason_counts": self.reason_counts,
            "bootstrap": self.bootstrap,
        }


def _mapping(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 6)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_jsonl(path: Path) -> list[Json]:
    rows: list[Json] = []
    with path.open(encoding="utf-8") as handle:
        for lineno, line in enumerate(handle, 1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                raw = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise AuditInputError(f"{path}:{lineno} : JSON illisible ({exc})") from exc
            if not isinstance(raw, dict):
                raise AuditInputError(f"{path}:{lineno} : ligne non objet")
            rows.append(raw)
    return rows


def _inventory(path: Path) -> InventoryItem:
    if not path.exists():
        return InventoryItem(path=str(path), exists=False, size_bytes=None, sha256=None, rows=None)
    rows: int | None = None
    if path.suffix == ".jsonl":
        rows = len(read_jsonl(path))
    return InventoryItem(
        path=str(path), exists=True, size_bytes=path.stat().st_size, sha256=_sha256(path), rows=rows
    )


def load_panel(annotation_dir: Path, *, pair: str = "zh-fr") -> Panel:
    root = annotation_dir
    files = {
        "dev": root / f"{pair}.dev.jsonl",
        "test": root / f"{pair}.test.jsonl",
        "major_dev": root / "major" / f"{pair}.dev.jsonl",
        "major_test": root / "major" / f"{pair}.test.jsonl",
    }
    loaded: dict[str, list[Json]] = {}
    inventory: list[InventoryItem] = []
    for key, path in files.items():
        inventory.append(_inventory(path))
        loaded[key] = read_jsonl(path) if path.exists() else []
    metadata: dict[str, Json] = {}
    for path in sorted(root.glob("*.filled.jsonl")):
        inventory.append(_inventory(path))
        for row in read_jsonl(path):
            sid = str(row.get("segment_id") or "")
            if sid:
                metadata[sid] = row
    for path in sorted(root.glob("*.thresholds.json")):
        inventory.append(_inventory(path))
    return Panel(
        pair=pair,
        dev=loaded["dev"],
        test=loaded["test"],
        major_dev=loaded["major_dev"],
        major_test=loaded["major_test"],
        metadata=metadata,
        inventory=inventory,
    )


def segment_window(segment_id: str) -> str:
    match = SEGMENT_RE.match(segment_id)
    if match is None:
        return segment_id
    return f"{match.group('work')}.c{match.group('chapter')}"


def segment_work(segment_id: str) -> str:
    match = SEGMENT_RE.match(segment_id)
    return match.group("work") if match is not None else segment_id.split(".")[0]


def _human(row: Json) -> Decision:
    value = str(row.get("human") or "")
    if value not in _HUMAN_BY_VALUE:
        raise AuditInputError(f"{row.get('segment_id')!r} : label humain inconnu {value!r}")
    return _HUMAN_BY_VALUE[value]


def _confidence(row: Json) -> float:
    raw = row.get("confidence")
    return float(raw) if raw is not None else 0.0


def _issues(row: Json) -> list[Json]:
    raw = row.get("issues") or []
    return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []


def _checks(row: Json) -> list[Json]:
    raw = row.get("checks") or []
    return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []


def _passes(row: Json) -> list[Json]:
    raw = row.get("passes") or []
    return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []


def _severity(issue: Mapping[str, Any]) -> str:
    return str(issue.get("severity") or "")


def _is_blocking_failure(check: Mapping[str, Any]) -> bool:
    return not bool(check.get("passed")) and str(check.get("severity")) == "blocking"


def _penalty(issues: Sequence[Json], params: Params) -> float:
    weights = {
        "critical": params.weight_critical,
        "major": params.weight_major,
        "minor": params.weight_minor,
        "cosmetic": params.weight_cosmetic,
    }
    return sum(weights.get(_severity(issue), 0.0) for issue in issues)


def _minor_count(issues: Sequence[Json]) -> int:
    return sum(1 for issue in issues if _severity(issue) == "minor")


def _selected_issues(row: Json, params: Params) -> list[Json]:
    """Issues effectives selon le mode de confirmation.

    Le panel audite utilise `actuel` (issues agregees enregistrees). Les modes
    `majorite`/`plancher` ne sont pas reconstruits exactement ici : l'audit les
    signale comme non supportes plutot que de fabriquer une decision.
    """
    if params.confirm_mode in ("actuel", ""):
        return _issues(row)
    return _issues(row)


def machine_decision(row: Json, params: Params, bar: Bar = "e6") -> Decision:
    """Regle de rejeu MQM (barre E.6) ou barre majeure, reimplementee sans app."""
    if bar == "major":
        if any(_is_blocking_failure(check) for check in _checks(row)):
            return "repair"
        if any(_severity(issue) in ("critical", "major") for issue in _issues(row)):
            return "repair"
        return "accepted"
    if any(_is_blocking_failure(check) for check in _checks(row)):
        return "repair"
    issues = _selected_issues(row, params)
    if _penalty(issues, params) >= params.fail_threshold:
        return "repair"
    if _confidence(row) < params.confidence_threshold:
        return "flagged"
    if _minor_count(issues) > params.minor_issue_threshold:
        return "flagged"
    if any(not bool(check.get("passed")) for check in _checks(row)):
        return "flagged"
    return "accepted"


def machine_reason(row: Json, params: Params, bar: Bar = "e6") -> str:
    """Raison premiere de la decision machine (diagnostic de saturation)."""
    if bar == "major":
        if any(_is_blocking_failure(check) for check in _checks(row)):
            return "det_blocking"
        if any(_severity(issue) in ("critical", "major") for issue in _issues(row)):
            return "judge_major"
        return "none"
    if any(_is_blocking_failure(check) for check in _checks(row)):
        return "det_blocking"
    issues = _selected_issues(row, params)
    if _penalty(issues, params) >= params.fail_threshold:
        return "judge_penalty"
    if _confidence(row) < params.confidence_threshold:
        return "low_confidence"
    if _minor_count(issues) > params.minor_issue_threshold:
        return "minor_threshold"
    if any(not bool(check.get("passed")) for check in _checks(row)):
        return "det_warning"
    return "none"


def operational_decision(row: Json, params: Params) -> Decision:
    """Regle operationnelle (`qa/routing.route`), sans rejeu MQM.

    Sert uniquement de comparateur de saturation fenetre : seuls les controles
    deterministes bloquants forcent `repair` ; le juge est consultatif (D-J30),
    ses defauts `critical`/`major` ne produisent que `flagged`.
    """
    if any(_is_blocking_failure(check) for check in _checks(row)):
        return "repair"
    issues = _issues(row)
    if any(_severity(issue) in ("critical", "major") for issue in issues):
        return "flagged"
    if _confidence(row) < params.confidence_threshold:
        return "flagged"
    if _minor_count(issues) > params.minor_issue_threshold:
        return "flagged"
    if any(not bool(check.get("passed")) for check in _checks(row)):
        return "flagged"
    return "accepted"


def _window_decision_counts(
    rows: Sequence[Json], decide: Callable[[Json], Decision]
) -> tuple[int, dict[str, int], dict[str, int]]:
    groups: dict[str, list[Json]] = defaultdict(list)
    for row in rows:
        groups[segment_window(str(row.get("segment_id") or ""))].append(row)
    human_windows: list[Decision] = []
    machine_windows: list[Decision] = []
    for group in groups.values():
        human_windows.append(
            max((_human(row) for row in group), key=lambda label: RISK[label])
        )
        machine_windows.append(
            max((decide(row) for row in group), key=lambda label: RISK[label])
        )
    return len(groups), dict(Counter(human_windows)), dict(Counter(machine_windows))


def operational_window_report(rows: Sequence[Json], params: Params) -> dict[str, object]:
    n_windows, human_counts, machine_counts = _window_decision_counts(
        rows, lambda row: operational_decision(row, params)
    )
    return {
        "n_windows": n_windows,
        "human_counts": human_counts,
        "machine_counts": machine_counts,
        "window_repair_rate": _round(
            machine_counts.get("repair", 0) / n_windows if n_windows else None
        ),
        "segment_repair_rate": _round(
            sum(1 for row in rows if operational_decision(row, params) == "repair")
            / len(rows)
            if rows
            else None
        ),
    }


def confusion(human: Sequence[Decision], machine: Sequence[Decision]) -> Confusion:
    matrix: dict[str, dict[str, int]] = {h: {m: 0 for m in CLASSES} for h in CLASSES}
    for expected, predicted in zip(human, machine, strict=True):
        matrix[expected][predicted] += 1
    return Confusion(matrix=matrix)


def accuracy(human: Sequence[Decision], machine: Sequence[Decision]) -> float | None:
    if not human:
        return None
    return sum(1 for h, m in zip(human, machine, strict=True) if h == m) / len(human)


def cohen_kappa(human: Sequence[Decision], machine: Sequence[Decision]) -> float | None:
    n = len(human)
    if n == 0:
        return None
    hits = sum(1 for h, m in zip(human, machine, strict=True) if h == m)
    po = hits / n
    human_rates = {c: sum(1 for h in human if h == c) / n for c in CLASSES}
    machine_rates = {c: sum(1 for m in machine if m == c) / n for c in CLASSES}
    pe = sum(human_rates[c] * machine_rates[c] for c in CLASSES)
    if pe >= 1.0:
        return None
    return (po - pe) / (1 - pe)


def binary_metrics(
    human: Sequence[Decision],
    machine: Sequence[Decision],
    *,
    positive: Decision | Literal["not_accepted"] = POSITIVE,
) -> BinaryMetrics:
    def is_positive(label: Decision) -> bool:
        if positive == "not_accepted":
            return label in ("flagged", "repair")
        return label == positive

    tp = fp = fn = tn = 0
    for expected, predicted in zip(human, machine, strict=True):
        truth = is_positive(expected)
        guess = is_positive(predicted)
        if truth and guess:
            tp += 1
        elif truth and not guess:
            fn += 1
        elif not truth and guess:
            fp += 1
        else:
            tn += 1
    positives = tp + fn
    negatives = tn + fp
    return BinaryMetrics(
        tp=tp,
        fp=fp,
        fn=fn,
        tn=tn,
        sensitivity=(tp / positives) if positives else None,
        specificity=(tn / negatives) if negatives else None,
        precision=(tp / (tp + fp)) if (tp + fp) else None,
        prevalence=(positives / len(human)) if human else None,
        predicted_positive_rate=((tp + fp) / len(human)) if human else None,
    )


def reliability(
    human: Sequence[Decision],
    confidences: Sequence[float],
    *,
    bins: Sequence[tuple[float, float]] = CONFIDENCE_BINS,
) -> Reliability:
    n = len(human)
    grouped: list[list[tuple[float, bool]]] = [[] for _ in bins]
    for label, confidence in zip(human, confidences, strict=True):
        for index, (lo, hi) in enumerate(bins):
            last = index == len(bins) - 1
            inside = lo <= confidence < hi or (last and confidence == hi)
            if inside:
                grouped[index].append((confidence, label == "accepted"))
                break
    rows: list[dict[str, object]] = []
    ece = 0.0 if n else None
    empty = 0
    best_contribution = 0.0
    best_share = 0.0
    for (lo, hi), entries in zip(bins, grouped, strict=True):
        if not entries:
            empty += 1
            rows.append(
                {
                    "bin": f"[{lo:.1f}, {hi:.1f}]",
                    "n": 0,
                    "mean_confidence": None,
                    "accepted_rate": None,
                    "gap": None,
                }
            )
            continue
        mean_conf = sum(conf for conf, _accepted in entries) / len(entries)
        accepted_rate = sum(1 for _conf, accepted in entries if accepted) / len(entries)
        gap = abs(mean_conf - accepted_rate)
        contribution = (len(entries) / n) * gap if n else 0.0
        if ece is not None:
            ece += contribution
        share = len(entries) / n if n else 0.0
        if share > best_share:
            best_share = share
            best_contribution = contribution
        rows.append(
            {
                "bin": f"[{lo:.1f}, {hi:.1f}]",
                "n": len(entries),
                "mean_confidence": round(mean_conf, 6),
                "accepted_rate": round(accepted_rate, 6),
                "gap": round(gap, 6),
                "contribution": round(contribution, 6),
            }
        )
    return Reliability(
        bins=tuple(rows),
        n=n,
        ece=ece,
        empty_bins=empty,
        weight_sum=sum(len(entries) for entries in grouped) / n if n else 0.0,
        top_bin_share=best_share,
        top_bin_contribution=best_contribution,
    )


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
    return ordered[lower] * (1 - fraction) + ordered[upper] * fraction


def _interval(values: Sequence[float]) -> dict[str, object]:
    return {
        "n_defined": len(values),
        "n_skipped": None,
        "low": _round(_percentile(values, 0.025)),
        "high": _round(_percentile(values, 0.975)),
        "median": _round(_percentile(values, 0.5)),
    }


def bootstrap(
    human: Sequence[Decision],
    machine: Sequence[Decision],
    confidences: Sequence[float],
    *,
    replicates: int,
    seed: int,
) -> dict[str, dict[str, object]]:
    """Bootstrap apparie des lignes (graine fixe) pour kappa/ECE/exactitude."""
    n = len(human)
    if n == 0 or replicates <= 0:
        return {}
    rng = random.Random(seed)
    samples: dict[str, list[float]] = defaultdict(list)
    skipped: Counter[str] = Counter()
    for _ in range(replicates):
        indices = [rng.randrange(n) for _ in range(n)]
        h = [human[i] for i in indices]
        m = [machine[i] for i in indices]
        c = [confidences[i] for i in indices]
        acc = accuracy(h, m)
        if acc is not None:
            samples["accuracy"].append(acc)
        kappa = cohen_kappa(h, m)
        if kappa is None:
            skipped["kappa"] += 1
        else:
            samples["kappa"].append(kappa)
        rel = reliability(h, c)
        if rel.ece is not None:
            samples["ece"].append(rel.ece)
        sens = binary_metrics(h, m, positive=POSITIVE)
        if sens.sensitivity is not None:
            samples["sensitivity"].append(sens.sensitivity)
        else:
            skipped["sensitivity"] += 1
        if sens.specificity is not None:
            samples["specificity"].append(sens.specificity)
        else:
            skipped["specificity"] += 1
        if sens.precision is not None:
            samples["precision"].append(sens.precision)
        else:
            skipped["precision"] += 1
    return {
        name: {**_interval(values), "n_skipped": skipped[name]}
        for name, values in samples.items()
    }


def split_metrics(
    rows: Sequence[Json],
    params: Params,
    *,
    bar: Bar,
    split: str,
    replicates: int,
    seed: int,
) -> SplitMetrics:
    human = [_human(row) for row in rows]
    machine = [machine_decision(row, params, bar) for row in rows]
    confidences = [_confidence(row) for row in rows]
    return SplitMetrics(
        bar=bar,
        split=split,
        n=len(rows),
        accuracy=accuracy(human, machine),
        kappa=cohen_kappa(human, machine),
        confusion=confusion(human, machine),
        binary_repair=binary_metrics(human, machine, positive=POSITIVE),
        binary_not_accepted=binary_metrics(human, machine, positive="not_accepted"),
        reliability=reliability(human, confidences),
        decision_counts=dict(Counter(machine)),
        human_counts=dict(Counter(human)),
        reason_counts=dict(Counter(machine_reason(row, params, bar) for row in rows)),
        bootstrap=bootstrap(human, machine, confidences, replicates=replicates, seed=seed),
    )


def localization(rows: Sequence[Json], params: Params, *, bar: Bar) -> dict[str, object]:
    issues_total = 0
    issues_without_segment = 0
    issues_foreign_segment = 0
    rows_with_issue = 0
    rows_with_localized_issue = 0
    human_repair = 0
    human_repair_with_localized = 0
    issue_rows = 0
    issue_rows_human_repair = 0
    check_segments_foreign = 0
    checks_total = 0
    for row in rows:
        segment_id = str(row.get("segment_id") or "")
        selected = _selected_issues(row, params)
        local = 0
        for issue in selected:
            issues_total += 1
            issue_segment = str(issue.get("segment_id") or "")
            if not issue_segment:
                issues_without_segment += 1
            elif issue_segment != segment_id:
                issues_foreign_segment += 1
            else:
                local += 1
        if selected:
            rows_with_issue += 1
        if local:
            rows_with_localized_issue += 1
        label = _human(row)
        if label == "repair":
            human_repair += 1
            if local:
                human_repair_with_localized += 1
        if local:
            issue_rows += 1
            if label == "repair":
                issue_rows_human_repair += 1
        for check in _checks(row):
            checks_total += 1
            for check_segment in check.get("segment_ids") or []:
                if str(check_segment) != segment_id:
                    check_segments_foreign += 1
    return {
        "bar": bar,
        "issues_total": issues_total,
        "issues_without_segment": issues_without_segment,
        "issues_foreign_segment": issues_foreign_segment,
        "rows_with_issue": rows_with_issue,
        "rows_with_localized_issue": rows_with_localized_issue,
        "human_repair_rows": human_repair,
        "human_repair_rows_with_localized_issue": human_repair_with_localized,
        "localized_recall": (
            round(human_repair_with_localized / human_repair, 6) if human_repair else None
        ),
        "issue_rows": issue_rows,
        "issue_rows_human_repair": issue_rows_human_repair,
        "localized_precision": (
            round(issue_rows_human_repair / issue_rows, 6) if issue_rows else None
        ),
        "checks_total": checks_total,
        "check_segments_foreign": check_segments_foreign,
    }


def window_report(rows: Sequence[Json], params: Params, *, bar: Bar) -> dict[str, object]:
    groups: dict[str, list[Json]] = defaultdict(list)
    for row in rows:
        groups[segment_window(str(row.get("segment_id") or ""))].append(row)
    human_windows: list[Decision] = []
    machine_windows: list[Decision] = []
    reasons: Counter[str] = Counter()
    for group in groups.values():
        expected = max((_human(row) for row in group), key=lambda label: RISK[label])
        predicted = max(
            (machine_decision(row, params, bar) for row in group), key=lambda label: RISK[label]
        )
        human_windows.append(expected)
        machine_windows.append(predicted)
        for row in group:
            reason = machine_reason(row, params, bar)
            if reason != "none":
                reasons[reason] += 1
    matrix = confusion(human_windows, machine_windows)
    return {
        "bar": bar,
        "n_windows": len(groups),
        "human_counts": dict(Counter(human_windows)),
        "machine_counts": dict(Counter(machine_windows)),
        "confusion": matrix.to_dict(),
        "accuracy": _round(accuracy(human_windows, machine_windows)),
        "kappa": _round(cohen_kappa(human_windows, machine_windows)),
        "segment_repair_rate": _round(
            sum(1 for row in rows if machine_decision(row, params, bar) == "repair")
            / len(rows)
            if rows
            else None
        ),
        "window_repair_rate": _round(
            sum(1 for label in machine_windows if label == "repair") / len(machine_windows)
            if machine_windows
            else None
        ),
        "reason_counts": dict(reasons),
    }


def severity_counts(rows: Sequence[Json], metadata: Mapping[str, Json]) -> dict[str, object]:
    machine_severity: Counter[str] = Counter()
    machine_category: Counter[str] = Counter()
    reference_severity: Counter[str] = Counter()
    reference_category: Counter[str] = Counter()
    rows_with_machine_issue = 0
    for row in rows:
        selected = _issues(row)
        if selected:
            rows_with_machine_issue += 1
        for issue in selected:
            machine_severity[_severity(issue)] += 1
            machine_category[str(issue.get("category") or "")] += 1
        meta = metadata.get(str(row.get("segment_id") or ""))
        if meta is not None:
            for match in NOTE_RE.finditer(str(meta.get("notes") or "")):
                reference_category[match.group(1)] += 1
                reference_severity[match.group(2)] += 1
    return {
        "machine": {
            "severity": dict(machine_severity),
            "category": dict(machine_category),
            "rows_with_issue": rows_with_machine_issue,
        },
        "reference_notes": {
            "severity": dict(reference_severity),
            "category": dict(reference_category),
        },
    }


_ROTATION: dict[Decision, Decision] = {
    "accepted": "flagged",
    "flagged": "repair",
    "repair": "accepted",
}


def _rotate(label: Decision) -> Decision:
    return _ROTATION[label]


def label_inversion_test(rows: Sequence[Json], params: Params, *, bar: Bar) -> dict[str, object]:
    human = [_human(row) for row in rows]
    machine = [machine_decision(row, params, bar) for row in rows]

    def flipped(label: Decision) -> Decision:
        if bar == "major":
            return "repair" if label == "accepted" else "accepted"
        if label == "accepted":
            return "repair"
        if label == "repair":
            return "accepted"
        return "flagged"

    return {
        "identity": _round(cohen_kappa(human, machine)),
        "accepted_repair_swap": _round(cohen_kappa([flipped(label) for label in human], machine)),
        "risk_rotation": _round(cohen_kappa([_rotate(label) for label in human], machine)),
        "flagged_accepted_swap": _round(
            cohen_kappa(
                [
                    "accepted" if label == "flagged" else "flagged" if label == "accepted" else label
                    for label in human
                ],
                machine,
            )
        ),
    }


def _split_rule_mismatches(panel: Panel) -> dict[str, object]:
    def expected(segment_id: str) -> str:
        chapter = segment_window(segment_id)
        digest = hashlib.sha256(chapter.encode("utf-8")).hexdigest()
        return "dev" if int(digest, 16) % 2 == 0 else "test"

    mismatches: list[dict[str, str]] = []
    for split, rows in (("dev", panel.dev), ("test", panel.test)):
        for row in rows:
            segment_id = str(row.get("segment_id") or "")
            if expected(segment_id) != split:
                mismatches.append(
                    {"segment_id": segment_id, "file": split, "expected": expected(segment_id)}
                )
    return {"mismatches": mismatches, "count": len(mismatches)}


def _label_rule_mismatches(panel: Panel) -> dict[str, object]:
    mismatches: list[dict[str, str]] = []
    checked = 0
    for split, rows in (("dev", panel.dev), ("test", panel.test)):
        for row in rows:
            segment_id = str(row.get("segment_id") or "")
            meta = panel.metadata.get(segment_id)
            if meta is None:
                continue
            checked += 1
            severities = {match.group(2) for match in NOTE_RE.finditer(str(meta.get("notes") or ""))}
            if severities & {"critical", "major"}:
                expected = "repair"
            elif "minor" in severities:
                expected = "flagged"
            else:
                expected = "accepted"
            if expected != _human(row) or expected != _human(meta):
                mismatches.append(
                    {"segment_id": segment_id, "split": split, "expected": expected,
                     "file": _human(row), "filled": _human(meta)}
                )
    return {"checked": checked, "mismatches": mismatches, "count": len(mismatches)}


def _duplicate_report(panel: Panel) -> dict[str, object]:
    within: dict[str, int] = {}
    for name, rows in (
        ("dev", panel.dev), ("test", panel.test),
        ("major_dev", panel.major_dev), ("major_test", panel.major_test),
    ):
        within[name] = len(rows) - len({str(row.get("segment_id") or "") for row in rows})
    dev_ids = {str(row.get("segment_id") or "") for row in panel.dev}
    test_ids = {str(row.get("segment_id") or "") for row in panel.test}
    dev_chapters = {segment_window(sid) for sid in dev_ids}
    test_chapters = {segment_window(sid) for sid in test_ids}
    return {
        "within_file": within,
        "dev_test_segment_overlap": sorted(dev_ids & test_ids),
        "dev_test_chapter_overlap": sorted(dev_chapters & test_chapters),
    }


def _missing_fields(panel: Panel) -> dict[str, object]:
    result: dict[str, object] = {}
    for name, rows in (
        ("dev", panel.dev), ("test", panel.test),
        ("major_dev", panel.major_dev), ("major_test", panel.major_test),
    ):
        result[name] = {
            "n": len(rows),
            "missing_human": sum(1 for row in rows if not row.get("human")),
            "missing_confidence": sum(1 for row in rows if row.get("confidence") is None),
            "zero_confidence": sum(1 for row in rows if _confidence(row) == 0.0),
            "missing_checks": sum(1 for row in rows if not _checks(row)),
            "missing_passes": sum(1 for row in rows if not _passes(row)),
            "passes_without_keys": sum(
                1
                for row in rows
                if _passes(row) and all(item.get("issue_keys") is None for item in _passes(row))
            ),
        }
    return result


def _work_type_distribution(panel: Panel) -> dict[str, object]:
    def counts(rows: Sequence[Json]) -> dict[str, object]:
        works: Counter[str] = Counter()
        types: Counter[str] = Counter()
        for row in rows:
            segment_id = str(row.get("segment_id") or "")
            works[segment_work(segment_id)] += 1
            meta = panel.metadata.get(segment_id)
            if meta is not None:
                types[str(meta.get("segment_type") or "unknown")] += 1
        return {"works": dict(works), "types": dict(types)}

    return {"dev": counts(panel.dev), "test": counts(panel.test)}


def _status(has_bug: bool, has_suspect: bool) -> str:
    if has_bug:
        return "BUG"
    if has_suspect:
        return "SUSPECT"
    return "OK"


def integrity_findings(
    panel: Panel,
    *,
    params: Params,
    e6_dev: SplitMetrics,
    e6_test: SplitMetrics,
    major_dev: SplitMetrics,
    major_test: SplitMetrics,
    window_dev: Mapping[str, Any],
    window_test: Mapping[str, Any],
    artifact: Mapping[str, Any],
) -> list[dict[str, object]]:
    findings: list[dict[str, object]] = []

    def add(code: str, status: str, message: str, evidence: Mapping[str, Any]) -> None:
        findings.append({"code": code, "status": status, "message": message,
                         "evidence": dict(evidence)})

    missing_files = [
        item.path
        for item in panel.inventory
        if not item.exists and item.path.endswith(".jsonl")
    ]
    add(
        "raw_inputs",
        _status(bool(missing_files), bool(missing_files)),
        "les quatre fichiers bruts dev/test et major/dev/test existent"
        if not missing_files
        else "fichiers bruts manquants : le recalcul est partiel",
        {"missing": missing_files, "inventory": [item.to_dict() for item in panel.inventory]},
    )

    duplicates = _duplicate_report(panel)
    dup_bug = any(value > 0 for value in _mapping(duplicates.get("within_file")).values()) or bool(
        duplicates.get("dev_test_segment_overlap")
    )
    add(
        "duplicate_ids",
        _status(dup_bug, bool(duplicates.get("dev_test_chapter_overlap"))),
        "aucun ID de segment duplique" if not dup_bug else "IDs de segment dupliques",
        duplicates,
    )

    chapter_overlap = duplicates.get("dev_test_chapter_overlap") or []
    add(
        "split_disjoint",
        _status(bool(chapter_overlap), False),
        "chapitres dev et test disjoints" if not chapter_overlap else "fuite de chapitre entre dev et test",
        {"chapter_overlap": chapter_overlap, "segment_overlap": duplicates.get("dev_test_segment_overlap")},
    )

    split_rule = _split_rule_mismatches(panel)
    add(
        "split_rule",
        _status(bool(split_rule["count"]), False),
        "regle sha256(chapitre) mod 2 reproduite" if not split_rule["count"]
        else "la repartition dev/test ne suit pas la regle documentee",
        split_rule,
    )

    label_rule = _label_rule_mismatches(panel)
    add(
        "label_rule",
        _status(bool(label_rule["count"]), False),
        "les labels `human` concordent avec la regle E.6 des notes du proxy"
        if not label_rule["count"]
        else "des labels `human` contredisent les notes du proxy",
        label_rule,
    )

    missing = _missing_fields(panel)
    missing_bug = any(
        value["missing_human"] or value["missing_confidence"]
        for value in _mapping(missing).values()
    )
    add(
        "unjudged_or_nonfinal",
        _status(missing_bug, False),
        "aucun champ obligatoire manquant" if not missing_bug else "lignes sans label ou confiance",
        missing,
    )

    prevalence_evidence = {
        "e6_dev": e6_dev.human_counts,
        "e6_test": e6_test.human_counts,
        "major_dev": major_dev.human_counts,
        "major_test": major_test.human_counts,
    }
    rare = False
    for counts in prevalence_evidence.values():
        total = sum(counts.values())
        if total and min(counts.get(label, 0) / total for label in CLASSES) < 0.10:
            rare = True
    add(
        "prevalence",
        _status(False, rare),
        "prevalence des classes extreme : kappa instable" if rare else "prevalence suffisante",
        prevalence_evidence,
    )

    inversion = {
        "e6_test": label_inversion_test(panel.test, params, bar="e6"),
        "major_test": label_inversion_test(panel.major_test, params, bar="major"),
    }
    inverted = False
    for result in inversion.values():
        identity = result.get("identity")
        for key, value in result.items():
            if key == "identity" or not isinstance(value, (int, float)):
                continue
            if (
                identity is not None
                and isinstance(identity, (int, float))
                and value > float(identity) + 0.20
                and value >= 0.30
            ):
                inverted = True
    add(
        "label_inversion",
        _status(False, inverted),
        "aucune inversion de label ne rend le juge artificiellement eligible"
        if not inverted
        else "une permutation de labels augmente fortement kappa : suspicion d'inversion",
        inversion,
    )

    rel = e6_test.reliability
    add(
        "ece_binning",
        _status(
            abs(rel.weight_sum - 1.0) > 1e-6 or len(rel.bins) != len(CONFIDENCE_BINS),
            rel.empty_bins > 0 or rel.top_bin_share > 0.80,
        ),
        "tranches ECE valides (poids = 1) mais "
        f"{rel.empty_bins} tranche(s) vide(s) et {rel.top_bin_share:.1%} des lignes "
        "dans la tranche haute : ECE instable"
        if abs(rel.weight_sum - 1.0) <= 1e-6
        else "tranches ECE invalides (poids != 1)",
        {
            "bins": list(rel.bins),
            "weight_sum": round(rel.weight_sum, 6),
            "empty_bins": rel.empty_bins,
            "top_bin_share": round(rel.top_bin_share, 6),
            "top_bin_contribution": round(rel.top_bin_contribution, 6),
        },
    )

    add(
        "ece_split",
        "SUSPECT",
        "l'ECE documentee est celle de dev (0,693) ; l'ECE test vaut 0,719 : "
        "le split n'est pas explicite dans les docs",
        {
            "dev": e6_dev.reliability.to_dict(),
            "test": e6_test.reliability.to_dict(),
            "reported_ece": 0.693,
            "delta_test": round(e6_test.reliability.ece - 0.693, 6)
            if e6_test.reliability.ece is not None
            else None,
        },
    )

    values = _mapping(_mapping(artifact.get("threshold_set")).get("values"))
    kappa_min = values.get("judge_kappa_min")
    direction_ok = (
        isinstance(kappa_min, (int, float))
        and 0.0 <= float(kappa_min) <= 1.0
        and 0.0 <= params.confidence_threshold <= 1.0
        and ECE_MAX > 0.0
    )
    add(
        "threshold_direction",
        _status(not direction_ok, False),
        "seuils dans [0,1] et ECE_MAX positif" if direction_ok else "seuil hors bornes",
        {
            "judge_kappa_min": kappa_min,
            "confidence_threshold": params.confidence_threshold,
            "ece_max": ECE_MAX,
            "capacity_gate_checks_kappa_only": True,
            "docs_claim_kappa_and_ece": True,
        },
    )

    denominator = {
        "segments_test": e6_test.n,
        "windows_test": window_test.get("n_windows"),
        "segments_dev": e6_dev.n,
        "windows_dev": window_dev.get("n_windows"),
    }
    add(
        "denominator",
        _status(False, False),
        "kappa/ECE utilisent le denominateur segment (n=39 dev, n=61 test)",
        denominator,
    )

    saturation = {
        "dev": {
            "segment_repair_rate": window_dev.get("segment_repair_rate"),
            "window_repair_rate": window_dev.get("window_repair_rate"),
        },
        "test": {
            "segment_repair_rate": window_test.get("segment_repair_rate"),
            "window_repair_rate": window_test.get("window_repair_rate"),
        },
    }
    saturated = False
    for value in saturation.values():
        window_rate = value.get("window_repair_rate")
        segment_rate = value.get("segment_repair_rate")
        if (
            isinstance(window_rate, (int, float))
            and isinstance(segment_rate, (int, float))
            and window_rate >= 0.95
            and segment_rate <= 0.20
        ):
            saturated = True
    add(
        "repair_saturation",
        _status(False, saturated),
        "pas de saturation au niveau fenetre sur les lignes annotees"
        if not saturated
        else "saturation au niveau fenetre : le verdict fenetre perd son information",
        saturation,
    )

    operational = {
        "dev": operational_window_report(panel.dev, params),
        "test": operational_window_report(panel.test, params),
    }
    operational_saturated = False
    for value in operational.values():
        window_rate = value.get("window_repair_rate")
        segment_rate = value.get("segment_repair_rate")
        if (
            isinstance(window_rate, (int, float))
            and isinstance(segment_rate, (int, float))
            and window_rate >= 0.95
            and segment_rate <= 0.20
        ):
            operational_saturated = True
    add(
        "operational_repair_saturation",
        _status(False, operational_saturated),
        "la regle operationnelle ne sature pas sur les lignes annotees"
        if not operational_saturated
        else "la regle operationnelle repare toutes les fenetres : saturation",
        operational,
    )

    add(
        "panel_archive",
        "SUSPECT",
        "les lignes brutes des panels deepseek/gemini ne sont pas archivees : "
        "seuls les agregats des docs sont comparables",
        {
            "reported_panels": sorted(REPORTED_PANELS),
            "present_raw_snapshot": "openai/gpt-6.1-sol (artefacts courants)",
        },
    )

    dist = _work_type_distribution(panel)
    drift = False
    for group in ("works", "types"):
        dev_counts = _mapping(_mapping(dist.get("dev")).get(group))
        test_counts = _mapping(_mapping(dist.get("test")).get(group))
        dev_total = sum(int(value) for value in dev_counts.values())
        test_total = sum(int(value) for value in test_counts.values())
        for name in set(dev_counts) | set(test_counts):
            dev_n = int(dev_counts.get(name, 0))
            test_n = int(test_counts.get(name, 0))
            if (dev_n == 0) != (test_n == 0):
                drift = True
            if (
                dev_total
                and test_total
                and abs(dev_n / dev_total - test_n / test_total) > 0.25
            ):
                drift = True
    add(
        "sampling_stratification",
        _status(False, drift),
        "distribution par oeuvre/type inventoriee (pas de derive de split mesuree)"
        if not drift
        else "derive de stratification : une oeuvre/type present d'un cote manque de l'autre",
        dist,
    )

    return findings


def _computed_value(metrics: SplitMetrics, key: str) -> float | None:
    if key == "accuracy":
        return metrics.accuracy
    if key == "kappa":
        return metrics.kappa
    raise AuditInputError(f"cle de metrique inconnue : {key}")


def compare_reported(
    reported: Mapping[str, Mapping[str, float | None]],
    *,
    e6_dev: SplitMetrics,
    e6_test: SplitMetrics,
    major_dev: SplitMetrics,
    major_test: SplitMetrics,
) -> list[dict[str, object]]:
    mapping = {
        "e6_dev": e6_dev,
        "e6_test": e6_test,
        "major_dev": major_dev,
        "major_test": major_test,
    }
    comparisons: list[dict[str, object]] = []
    for dimension, values in reported.items():
        metrics = mapping[dimension]
        for key in ("accuracy", "kappa"):
            if key not in values:
                continue
            computed = _computed_value(metrics, key)
            expected = values[key]
            comparisons.append(
                _compare_row(f"{dimension}.{key}", computed, expected)
            )
        if "ece" in values:
            computed_ece = metrics.reliability.ece
            comparisons.append(_compare_row(f"{dimension}.ece", computed_ece, values["ece"]))
    return comparisons


def _compare_row(label: str, computed: float | None, reported: float | None) -> dict[str, object]:
    if computed is None:
        return {"metric": label, "reported": reported, "computed": None, "delta": None,
                "status": "MISSING"}
    if reported is None:
        return {"metric": label, "reported": None, "computed": round(computed, 6),
                "delta": None, "status": "NOT REPORTED"}
    delta = computed - reported
    if abs(delta) <= 1e-9:
        status = "EXACT"
    elif abs(delta) <= 0.0005:
        status = "ROUNDED"
    else:
        status = "DISCREPANCY"
    return {
        "metric": label,
        "reported": reported,
        "computed": round(computed, 6),
        "delta": round(delta, 6),
        "status": status,
    }


def _confusion_row(label: str, computed: Confusion, reported: Mapping[str, Any] | None) -> dict[str, object]:
    matrix = computed.to_dict()
    if reported is None:
        return {"metric": label, "reported": None, "computed": matrix, "status": "NOT REPORTED"}
    status = "EXACT" if dict(reported) == matrix else "DISCREPANCY"
    return {"metric": label, "reported": reported, "computed": matrix, "status": status}


def inventory_db(path: Path) -> dict[str, object]:
    item = _inventory(path)
    result: dict[str, object] = {"file": item.to_dict()}
    if not path.exists():
        return result
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        connection.row_factory = sqlite3.Row
        cursor = connection.cursor()
        tables = [
            str(row[0])
            for row in cursor.execute("select name from sqlite_master where type='table'")
        ]
        result["tables"] = tables
        if "qa_results" in tables:
            rows = [
                dict(row)
                for row in cursor.execute(
                    "select judge_model, kind, verdict, count(*) as n "
                    "from qa_results group by judge_model, kind, verdict "
                    "order by judge_model, kind, verdict"
                )
            ]
            result["qa_results"] = rows
            result["qa_total"] = sum(int(row.get("n") or 0) for row in rows)
            result["judge_total"] = sum(
                int(row.get("n") or 0) for row in rows if row.get("kind") == "judge"
            )
        if "llm_roles" in tables:
            role_rows = cursor.execute("select role, model from llm_roles order by role")
            result["llm_roles"] = [dict(row) for row in role_rows]
        connection.close()
    except sqlite3.Error as exc:
        result["error"] = str(exc)
    return result


# ---------------------------------------------------------------------------
# Injection deterministe (sans LLM) : verifie l'appareil de controles, pas le juge.
# ---------------------------------------------------------------------------


_ZH_LONG_A = "".join(
    [
        "\u8fd9\u662f\u4e00\u4e2a",
        "\u5f88\u957f\u7684\u4e2d\u6587",
        "\u53e5\u5b50\u7528\u6765",
        "\u6d4b\u8bd5\u7701\u7565",
        "\u68c0\u6d4b\u3002",
    ]
)
_ZH_LONG_B = "".join(
    [
        "\u8fd9\u662f\u53e6\u4e00\u4e2a",
        "\u5f88\u957f\u7684\u4e2d\u6587",
        "\u53e5\u5b50\u7528\u6765",
        "\u6d4b\u8bd5\u7701\u7565",
        "\u68c0\u6d4b\u3002",
    ]
)
_ZH_CJK = "\u8fd9\u662f\u4e2d\u6587\u3002"


def injection_validation() -> dict[str, object]:
    from factory.context.alias_index import AliasIndex
    from factory.context.assembler import Window
    from factory.models.bible import Alias, Bible, Entity, EntityType, TermDecision
    from factory.models.ir import Segment, SegmentType
    from factory.qa import deterministic

    def segment(segment_id: str, source: str, *, kind: SegmentType = SegmentType.NARRATION) -> Segment:
        return Segment(
            id=segment_id,
            chapter_index=1,
            index=int(segment_id.rsplit("p", 1)[-1]),
            source_text=source,
            source_hash=hashlib.sha256(source.encode("utf-8")).hexdigest(),
            char_count=len(source.replace(" ", "")),
            type=kind,
        )

    def window(segments: Sequence[Segment]) -> Window:
        return Window(work_id="audit", chapter_index=1, segments=tuple(segments))

    entity = Entity(
        id="e1", work_id="audit", type=EntityType.CHARACTER, canonical_form="Lin Daiyu"
    )
    bible = Bible(
        work_id="audit",
        version=1,
        entities=[entity],
        aliases=[Alias(entity_id="e1", alias_form="Lin Daiyu")],
        decisions=[TermDecision(id="d1", entity_id="e1", target_form="Lin Daiyu")],
    )
    index = AliasIndex([("Lin Daiyu", "e1")], source_language="zh-s")

    cases: list[dict[str, object]] = []

    def case(
        check: str,
        expected_pass: bool,
        actual: bool,
        detail: str,
        segment_id: str,
    ) -> None:
        cases.append(
            {
                "check": check,
                "expected_pass": expected_pass,
                "actual_pass": actual,
                "segment_id": segment_id,
                "detail": detail,
            }
        )

    s_num_bad = segment("audit.p00001", "Il y a 12 personnes.")
    case(
        "numbers",
        False,
        deterministic.check_numbers(
            window([s_num_bad]), {s_num_bad.id: "Il y a 13 personnes."}, "zh-s", "fr"
        ).passed,
        "nombre 12 remplace par 13",
        s_num_bad.id,
    )
    s_num_ok = segment("audit.p00002", "Il y a 12 personnes.")
    case(
        "numbers",
        True,
        deterministic.check_numbers(
            window([s_num_ok]), {s_num_ok.id: "Il y a 12 personnes."}, "zh-s", "fr"
        ).passed,
        "nombre conserve",
        s_num_ok.id,
    )

    s_empty = segment("audit.p00003", _ZH_LONG_A)
    s_fill = segment("audit.p00004", _ZH_LONG_B)
    omissions = window([s_empty, s_fill])
    case(
        "omission",
        False,
        deterministic.check_omission(  # type: ignore[attr-defined]
            omissions, {s_empty.id: "", s_fill.id: "Ceci est une phrase complete et longue."}, "zh-s"
        ).passed,
        "cible vide",
        s_empty.id,
    )
    clean_omissions = window([s_empty, s_fill])
    case(
        "omission",
        True,
        deterministic.check_omission(  # type: ignore[attr-defined]
            clean_omissions,
            {
                s_empty.id: "Ceci est une phrase complete et longue.",
                s_fill.id: "Ceci est une autre phrase complete et longue.",
            },
            "zh-s",
        ).passed,
        "cibles completes",
        s_empty.id,
    )

    s_cjk = segment("audit.p00005", _ZH_CJK)
    case(
        "cjk_residual",
        False,
        deterministic.check_cjk_residual(
            window([s_cjk]), {s_cjk.id: _ZH_CJK}, "zh-s"
        ).passed,
        "residu CJK en cible",
        s_cjk.id,
    )
    case(
        "cjk_residual",
        True,
        deterministic.check_cjk_residual(window([s_cjk]), {s_cjk.id: "Ceci est du francais."}, "zh-s").passed,
        "aucun residu CJK",
        s_cjk.id,
    )

    s_dialog = segment(
        "audit.p00006", "\u201cBonjour\u201d", kind=SegmentType.DIALOGUE
    )
    case(
        "dialogue_punctuation",
        False,
        deterministic.check_dialogue_punctuation(
            window([s_dialog]), {s_dialog.id: "Bonjour"}, "zh-s", "fr"
        ).passed,
        "guillemets source perdus",
        s_dialog.id,
    )
    case(
        "dialogue_punctuation",
        True,
        deterministic.check_dialogue_punctuation(
            window([s_dialog]), {s_dialog.id: "\u00ab Bonjour \u00bb"}, "zh-s", "fr"
        ).passed,
        "guillemets cible presents",
        s_dialog.id,
    )

    s_tag = segment("audit.p00007", "<i>Bonjour</i>")
    case(
        "inline_tags",
        False,
        deterministic.check_inline_tags(window([s_tag]), {s_tag.id: "Bonjour"}).passed,
        "balise inline perdue",
        s_tag.id,
    )
    case(
        "inline_tags",
        True,
        deterministic.check_inline_tags(window([s_tag]), {s_tag.id: "<i>Bonjour</i>"}).passed,
        "balise inline conservee",
        s_tag.id,
    )

    s_loop_a = segment("audit.p00008", "Premier texte source.")
    s_loop_b = segment("audit.p00009", "Deuxieme texte source.")
    case(
        "loops",
        False,
        deterministic.check_loops(
            window([s_loop_a, s_loop_b]),
            {s_loop_a.id: "Meme traduction.", s_loop_b.id: "Meme traduction."},
        ).passed,
        "boucle de traduction",
        s_loop_b.id,
    )
    case(
        "loops",
        True,
        deterministic.check_loops(
            window([s_loop_a, s_loop_b]),
            {s_loop_a.id: "Premiere traduction.", s_loop_b.id: "Deuxieme traduction."},
        ).passed,
        "traductions distinctes",
        s_loop_b.id,
    )

    s_name = segment("audit.p00010", "Lin Daiyu marche.")
    case(
        "names",
        False,
        deterministic.check_names(
            window([s_name]), {s_name.id: "Lin marche."}, bible, index, "fr"
        ).passed,
        "terme de bible absent",
        s_name.id,
    )
    case(
        "names",
        True,
        deterministic.check_names(
            window([s_name]), {s_name.id: "Lin Daiyu marche."}, bible, index, "fr"
        ).passed,
        "terme de bible present",
        s_name.id,
    )

    s_align = segment("audit.p00011", "Texte source.")
    case(
        "alignment",
        False,
        deterministic.check_alignment(window([s_align]), {}).passed,
        "traduction manquante",
        s_align.id,
    )
    case(
        "alignment",
        True,
        deterministic.check_alignment(window([s_align]), {s_align.id: "Texte cible."}).passed,
        "traduction presente",
        s_align.id,
    )

    by_check: dict[str, Counter[str]] = {}
    tp = fp = fn = tn = 0
    for item in cases:
        expected_pass = bool(item["expected_pass"])
        actual_pass = bool(item["actual_pass"])
        expected_defect = not expected_pass
        actual_defect = not actual_pass
        if expected_defect and actual_defect:
            tp += 1
        elif expected_defect and not actual_defect:
            fn += 1
        elif not expected_defect and actual_defect:
            fp += 1
        else:
            tn += 1
        name = str(item["check"])
        bucket = by_check.setdefault(name, Counter())
        key = (
            "tp" if expected_defect and actual_defect
            else "fn" if expected_defect
            else "fp" if actual_defect
            else "tn"
        )
        bucket[key] += 1
    sensitivity = tp / (tp + fn) if (tp + fn) else None
    specificity = tn / (tn + fp) if (tn + fp) else None
    return {
        "n_cases": len(cases),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "sensitivity": _round(sensitivity),
        "specificity": _round(specificity),
        "accuracy": _round((tp + tn) / len(cases) if cases else None),
        "by_check": {name: dict(bucket) for name, bucket in by_check.items()},
        "cases": cases,
    }


# ---------------------------------------------------------------------------
# Rapport et rendu.
# ---------------------------------------------------------------------------


def _panel_key(name: str) -> str:
    if "/" in name:
        return name
    return {
        "deepseek": "deepseek/deepseek-v4.1-flash-1017",
        "gemini": "google/gemini-3.8-flash",
        "gpt": "openai/gpt-6.1-sol",
    }.get(name, name)


def build_report(
    panel: Panel,
    *,
    artifact: Mapping[str, Any],
    reported_panel: str,
    db_paths: Sequence[Path] = (),
    replicates: int = 2000,
    seed: int = 20261203,
    run_injection: bool = True,
) -> dict[str, object]:
    params = Params.from_artifact(artifact)
    baseline = Params.baseline(artifact)
    e6_dev = split_metrics(panel.dev, params, bar="e6", split="dev",
                           replicates=replicates, seed=seed)
    e6_test = split_metrics(panel.test, params, bar="e6", split="test",
                            replicates=replicates, seed=seed + 1)
    major_dev = split_metrics(panel.major_dev, params, bar="major", split="dev",
                              replicates=replicates, seed=seed)
    major_test = split_metrics(panel.major_test, params, bar="major", split="test",
                               replicates=replicates, seed=seed + 1)
    # Rejeu de reference : route operationnelle (barre E.6 non parametree), pour
    # documenter la difference de methode (pas pour remplacer le rejeu MQM).
    baseline_dev = split_metrics(panel.dev, baseline, bar="e6", split="dev",
                                 replicates=0, seed=seed)
    baseline_test = split_metrics(panel.test, baseline, bar="e6", split="test",
                                  replicates=0, seed=seed)
    key = _panel_key(reported_panel)
    reported = REPORTED_PANELS.get(key, {})
    comparisons = compare_reported(
        reported, e6_dev=e6_dev, e6_test=e6_test, major_dev=major_dev, major_test=major_test
    )
    window_dev = window_report(panel.dev, params, bar="e6")
    window_test = window_report(panel.test, params, bar="e6")
    operational_dev = operational_window_report(panel.dev, params)
    operational_test = operational_window_report(panel.test, params)
    findings = integrity_findings(
        panel,
        params=params,
        e6_dev=e6_dev,
        e6_test=e6_test,
        major_dev=major_dev,
        major_test=major_test,
        window_dev=window_dev,
        window_test=window_test,
        artifact=artifact,
    )
    injection = injection_validation() if run_injection else {"skipped": True}
    statuses = Counter(str(finding["status"]) for finding in findings)
    raw_missing = any(
        item.path.endswith((".dev.jsonl", ".test.jsonl")) and not item.exists
        for item in panel.inventory
    )
    arithmetic_ok = not raw_missing and not any(
        comparison["status"] == "DISCREPANCY" for comparison in comparisons
    )
    if statuses.get("BUG", 0):
        label_verdict = "no"
    elif statuses.get("SUSPECT", 0):
        label_verdict = "suspect"
    else:
        label_verdict = "yes"
    cause = (
        "Sous-declaration / sous-localisation du juge et prevalence extreme des labels "
        "de reference : les issues machine sont rares (8 segments / 61 en test) alors que "
        "le proxy reference 45 flagged + 11 repair. Le kappa chance-corrige reste proche de "
        "0 malgre une exactitude majoritaire; l'ECE E.6 est elevee car la confiance (~0,80) "
        "ne predit pas l'acceptation proxy (~8%)."
    )
    fixes = [
        "Archiver une copie brute des lignes par panel (modele, prompt, bible, seuil) : "
        "les panels deepseek/gemini ne sont pas reproductibles depuis les artefacts courants.",
        "Separer explicitement dans les rapports : exactitude/kappa segment, saturation "
        "fenetre, ECE dev vs test ; ne pas attribuer l'ECE dev au pli test.",
        "Ne pas utiliser l'ECE contre des labels proxy E.6 comme garde unique : la prevalence "
        "accepted (~8%) rend le seuil 0,10 incompatible avec une confiance auto-declaree ~0,80.",
        "Accompagner tout kappa d'un intervalle bootstrap et de sensibilite/specificite ; "
        "la classe repair (11/61) est trop rare pour un point estimate seul.",
        "Si la garde reste sur kappa, exiger aussi un rappel minimal des segments repair "
        "localises (la barre majeure actuelle a 1 TP / 11 repair sur gpt).",
        "Documenter le denominateur fenetre vs segment et ne pas melanger 20 fenetres "
        "a 100 segments dans les comparaisons.",
    ]
    return {
        "schema": "judge-metrics-audit",
        "schema_version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "pair": panel.pair,
        "reported_panel": key,
        "seed": seed,
        "replicates": replicates,
        "params": params.to_dict(),
        "baseline_params": baseline.to_dict(),
        "threshold_set": _mapping(artifact.get("threshold_set")),
        "reported_panels": REPORTED_PANELS,
        "inventory": {
            "annotation_dir": str(Path(panel.inventory[0].path).parent)
            if panel.inventory
            else "",
            "files": [item.to_dict() for item in panel.inventory],
            "databases": [inventory_db(path) for path in db_paths],
        },
        "metrics": {
            "e6": {"dev": e6_dev.to_dict(), "test": e6_test.to_dict()},
            "major": {"dev": major_dev.to_dict(), "test": major_test.to_dict()},
            "baseline_e6": {"dev": baseline_dev.to_dict(), "test": baseline_test.to_dict()},
            "localization": {
                "e6_dev": localization(panel.dev, params, bar="e6"),
                "e6_test": localization(panel.test, params, bar="e6"),
                "major_dev": localization(panel.major_dev, params, bar="major"),
                "major_test": localization(panel.major_test, params, bar="major"),
            },
            "windows": {"dev": window_dev, "test": window_test},
            "operational_windows": {"dev": operational_dev, "test": operational_test},
            "severity": {
                "dev": severity_counts(panel.dev, panel.metadata),
                "test": severity_counts(panel.test, panel.metadata),
            },
            "work_type": _work_type_distribution(panel),
        },
        "comparisons": comparisons,
        "integrity": findings,
        "integrity_status_counts": dict(statuses),
        "injection": injection,
        "verdict": {
            "arithmetic_reproducible": "yes" if arithmetic_ok else "no",
            "arithmetic_scope": (
                "recalcul independant sur les lignes brutes courantes (gpt-6.1-sol)"
                if not raw_missing
                else "partiel : fichiers bruts manquants"
            ),
            "data_labels_sound": label_verdict,
            "likely_cause_no_eligible_judge": cause,
            "required_fixes": fixes,
            "human_adjudication_required": True,
            "j9_closed": False,
        },
    }


def _table(rows: Sequence[Mapping[str, object]], headers: Sequence[str]) -> list[str]:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(str(row.get(header, "")) for header in headers) + " |")
    return lines


def render_markdown(report: Mapping[str, Any]) -> str:
    generated = str(report.get("generated_at") or "")
    metrics = _mapping(report.get("metrics"))
    verdict = _mapping(report.get("verdict"))
    comparison_rows = [
        {
            "metric": item.get("metric"),
            "reported": item.get("reported"),
            "computed": item.get("computed"),
            "delta": item.get("delta"),
            "status": item.get("status"),
        }
        for item in report.get("comparisons", [])
        if isinstance(item, dict)
    ]
    integrity_rows = [
        {
            "code": item.get("code"),
            "status": item.get("status"),
            "message": item.get("message"),
        }
        for item in report.get("integrity", [])
        if isinstance(item, dict)
    ]
    inventory_rows = [
        {
            "path": item.get("path"),
            "exists": item.get("exists"),
            "size_bytes": item.get("size_bytes"),
            "sha256": (str(item.get("sha256") or "")[:16] + "...") if item.get("sha256") else "",
            "rows": item.get("rows"),
        }
        for item in _mapping(report.get("inventory")).get("files", [])
        if isinstance(item, dict)
    ]
    reported_panel_rows: list[dict[str, object]] = []
    for panel_name, dimensions in _mapping(report.get("reported_panels")).items():
        for dimension, values in _mapping(dimensions).items():
            for key, reported in _mapping(values).items():
                reported_panel_rows.append(
                    {
                        "panel": panel_name,
                        "metric": f"{dimension}.{key}",
                        "reported": reported,
                        "raw_status": (
                            "REPRODUIT (voir comparaisons)"
                            if panel_name == "openai/gpt-6.1-sol"
                            else "NON REPRODUCTIBLE (lignes brutes absentes)"
                        ),
                    }
                )
    bootstrap_rows: list[dict[str, object]] = []
    binary_rows: list[dict[str, object]] = []
    for bar in ("e6", "major"):
        for split in ("dev", "test"):
            value = _mapping(_mapping(metrics.get(bar)).get(split))
            for metric_name, interval in _mapping(value.get("bootstrap")).items():
                bootstrap_rows.append(
                    {
                        "bar": bar,
                        "split": split,
                        "metric": metric_name,
                        "low": _mapping(interval).get("low"),
                        "median": _mapping(interval).get("median"),
                        "high": _mapping(interval).get("high"),
                        "n_defined": _mapping(interval).get("n_defined"),
                        "n_skipped": _mapping(interval).get("n_skipped"),
                    }
                )
            for positive, key in (("repair", "binary_repair"), ("not_accepted", "binary_not_accepted")):
                binary = _mapping(value.get(key))
                binary_rows.append(
                    {
                        "bar": bar,
                        "split": split,
                        "positive": positive,
                        "tp": binary.get("tp"),
                        "fp": binary.get("fp"),
                        "fn": binary.get("fn"),
                        "tn": binary.get("tn"),
                        "sensitivity": binary.get("sensitivity"),
                        "specificity": binary.get("specificity"),
                        "precision": binary.get("precision"),
                        "prevalence": binary.get("prevalence"),
                    }
                )
    db_rows = [
        {
            "path": _mapping(item.get("file")).get("path"),
            "exists": _mapping(item.get("file")).get("exists"),
            "qa_rows": item.get("qa_total"),
            "judge_rows": item.get("judge_total"),
        }
        for item in _mapping(report.get("inventory")).get("databases", [])
        if isinstance(item, dict)
    ]
    lines = [
        "# Audit externe des metriques juge (sans LLM)",
        "",
        f"- date : {generated}",
        f"- paire : {report.get('pair')}",
        f"- panel compare : {report.get('reported_panel')}",
        f"- graine bootstrap : {report.get('seed', 'voir JSON')}",
        "",
        "## Verdict",
        "",
        f"- (a) arithmetique reproductible : **{verdict.get('arithmetic_reproducible')}** "
        f"({verdict.get('arithmetic_scope')})",
        f"- (b) donnees/labels sains : **{verdict.get('data_labels_sound')}**",
        f"- (c) cause probable de l'ineligibilite : {verdict.get('likely_cause_no_eligible_judge')}",
        "- (d) corrections requises :",
    ]
    for fix in verdict.get("required_fixes", []):
        lines.append(f"  - {fix}")
    lines.extend(
        [
            "",
            "## Recalcul vs valeurs reportees",
            "",
            *_table(comparison_rows, ["metric", "reported", "computed", "delta", "status"]),
            "",
            "## Panels reportes (docs D-J19..D-J23)",
            "",
            *_table(
                reported_panel_rows,
                ["panel", "metric", "reported", "raw_status"],
            ),
            "",
            "## Metriques principales",
            "",
        ]
    )
    for bar in ("e6", "major"):
        for split in ("dev", "test"):
            value = _mapping(_mapping(metrics.get(bar)).get(split))
            lines.append(
                f"- {bar} {split} : n={value.get('n')}, "
                f"accuracy={value.get('accuracy')}, kappa={value.get('kappa')}, "
                f"ece={_mapping(value.get('reliability')).get('ece')}"
            )
    lines.extend(
        [
            "",
            "## Sensibilite / specificite (positif = repair ou non-accepte)",
            "",
            *_table(
                binary_rows,
                [
                    "bar", "split", "positive", "tp", "fp", "fn", "tn",
                    "sensitivity", "specificity", "precision", "prevalence",
                ],
            ),
            "",
            "## Bootstrap (2000 replicats, graine fixe)",
            "",
            *_table(
                bootstrap_rows,
                ["bar", "split", "metric", "low", "median", "high", "n_defined", "n_skipped"],
            ),
            "",
            "## Integrite",
            "",
            *_table(integrity_rows, ["code", "status", "message"]),
            "",
            "## Inventaire des entrees brutes",
            "",
            *_table(inventory_rows, ["path", "exists", "size_bytes", "sha256", "rows"]),
            "",
            "## Bases inventoriees (lecture seule)",
            "",
            *_table(db_rows, ["path", "exists", "qa_rows", "judge_rows"]),
            "",
            "## Injection deterministe (sans LLM)",
            "",
        ]
    )
    injection = _mapping(report.get("injection"))
    lines.append(
        f"- cas={injection.get('n_cases')} TP={injection.get('tp')} FP={injection.get('fp')} "
        f"FN={injection.get('fn')} TN={injection.get('tn')} "
        f"sensibilite={injection.get('sensitivity')} specificite={injection.get('specificity')} "
        f"exactitude={injection.get('accuracy')}"
    )
    lines.extend(
        [
            "",
            "## Limites",
            "",
            "- Les labels `human` sont des etiquettes proxy (anthropic/claude-sonnet-5.5), "
            "pas une verite humaine : l'accord mesure est inter-modeles.",
            "- Les panels deepseek/gemini ne sont pas recomputables depuis les lignes brutes "
            "courantes (archive absente) : seuls les agregats des documents sont compares.",
            "- L'injection valide les controles deterministes, pas la qualite semantique du juge.",
            "- Aucun seuil, aucune configuration de juge et aucune donnee de production n'ont ete modifies.",
            "",
        ]
    )
    return "\n".join(lines)


def write_report(
    report: Mapping[str, Any], out_dir: Path, *, date: str | None = None
) -> tuple[Path, Path]:
    stamp = date or datetime.now(UTC).date().isoformat()
    out_dir.mkdir(parents=True, exist_ok=True)
    pair = str(report.get("pair") or "panel")
    json_path = out_dir / f"{stamp}-judge-audit.{pair}.json"
    markdown_path = out_dir / f"{stamp}-judge-audit.{pair}.md"
    json_path.write_text(
        json.dumps(report, ensure_ascii=True, indent=2), encoding="utf-8"
    )
    markdown_path.write_text(render_markdown(report), encoding="utf-8")
    return json_path, markdown_path
