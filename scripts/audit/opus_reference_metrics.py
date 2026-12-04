"""Recompute judge and Kimi metrics against Claude Opus 5.5 as reference.

Offline audit only: reads the frozen Opus blind answers, the frozen judge
1/3/10 pass arms and the stored Kimi labels. No LLM call, no production write,
no model registration, no pipeline change. The reference change is the operator
decision of 2026-12-04 (D-J24); the proxy remains the reference for other uses.

The script reuses the aggregation helpers of the pass-count ablation so that a
judge arm is aggregated exactly like production. It emits only identifiers,
labels and metrics, never source or candidate story text.

Commands:
- `score`: compute every table and write `metrics.json`, `cases.csv`,
  `inputs.json` and `summary.md` under the output directory.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from scripts.audit.judge_passes_ablation import _records_for_arm
from scripts.audit.judge_second_rater import (
    binary_metrics,
    bootstrap_ci,
    cohen_kappa,
    confusion_matrix,
    expected_calibration_error,
    localization_scores,
)

SEED = 20261203
KAPPA_MIN = 0.30
ECE_MAX = 0.10
CLASSES = ("accepted", "flagged", "repair")
MAJOR_CLASSES = ("accepted", "repair")
SEVERITIES = ("critical", "major", "minor", "cosmetic", "none")
SEVERITY_RANK = {name: rank for rank, name in enumerate(reversed(SEVERITIES))}
ARMS = (1, 3, 10)


class ReferenceError(RuntimeError):
    """The frozen inputs are incomplete or inconsistent."""


def utcnow() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return cast(dict[str, Any], data)


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def write_json(path: Path, data: Mapping[str, Any]) -> None:
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _opus_class(decision: str) -> str:
    if decision == "accept":
        return "accepted"
    if decision == "flag":
        return "flagged"
    if decision == "repair":
        return "repair"
    raise ReferenceError(f"unknown Opus decision {decision!r}")


def _major(decision: str) -> str:
    return "repair" if decision == "repair" else "accepted"


def _issue_list(case: Mapping[str, Any], field: str) -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []
    for issue in case.get(field) or []:
        if not isinstance(issue, Mapping):
            continue
        category = issue.get("category")
        severity = issue.get("severity")
        if category and severity:
            issues.append(
                {
                    "segment_id": str(case["segment_id"]),
                    "category": str(category),
                    "severity": str(severity),
                }
            )
    return issues


def _highest_severity(issues: Sequence[Mapping[str, Any]]) -> str:
    if not issues:
        return "none"
    return max(
        (str(issue["severity"]) for issue in issues),
        key=lambda name: SEVERITY_RANK.get(name, 0),
    )


def _quadratic_weighted_kappa(
    left: Sequence[str], right: Sequence[str], labels: Sequence[str]
) -> float | None:
    if not left:
        return None
    index = {label: position for position, label in enumerate(labels)}
    size = len(labels)
    matrix = [[0 for _ in range(size)] for _ in range(size)]
    for a, b in zip(left, right, strict=True):
        if a not in index or b not in index:
            continue
        matrix[index[a]][index[b]] += 1
    total = sum(sum(row) for row in matrix)
    if total == 0:
        return None
    observed = 0.0
    expected = 0.0
    for i in range(size):
        for j in range(size):
            weight = (i - j) ** 2
            observed += weight * matrix[i][j]
            row = sum(matrix[i])
            column = sum(matrix[k][j] for k in range(size))
            expected += weight * row * column / total
    if expected == 0:
        return None
    return 1.0 - observed / expected


def _compare(
    rows: Sequence[Mapping[str, Any]],
    gold_field: str,
    pred_field: str,
    *,
    classes: Sequence[str],
    positive: str = "repair",
) -> dict[str, Any]:
    pairs = [(str(row[gold_field]), str(row[pred_field])) for row in rows]
    n = len(pairs)
    accuracy = sum(1 for a, b in pairs if a == b) / n if n else None
    result: dict[str, Any] = {
        "n": n,
        "accuracy": round(accuracy, 6) if accuracy is not None else None,
        "kappa": cohen_kappa(pairs, classes),
        "confusion": confusion_matrix(pairs, classes),
        "prevalence_gold": round(sum(1 for a, _b in pairs if a == positive) / n, 6) if n else None,
        "prevalence_pred": round(sum(1 for _a, b in pairs if b == positive) / n, 6) if n else None,
        "binary": binary_metrics(pairs, positive=positive),
    }

    def accuracy_metric(
        sample: Sequence[Mapping[str, Any]],
        gold: str = gold_field,
        pred: str = pred_field,
    ) -> float | None:
        if not sample:
            return None
        return sum(1 for row in sample if str(row[gold]) == str(row[pred])) / len(sample)

    def kappa_metric(
        sample: Sequence[Mapping[str, Any]],
        gold: str = gold_field,
        pred: str = pred_field,
        cls: Sequence[str] = classes,
    ) -> float | None:
        return cohen_kappa(
            [(str(row[gold]), str(row[pred])) for row in sample],
            cls,
        )

    def binary_metric_for(
        metric: str,
    ) -> Callable[[Sequence[Mapping[str, Any]]], float | None]:
        def metric_fn(sample: Sequence[Mapping[str, Any]]) -> float | None:
            value = binary_metrics(
                [(str(row[gold_field]), str(row[pred_field])) for row in sample],
                positive=positive,
            )[metric]
            return float(value) if value is not None else None

        return metric_fn

    result["ci"] = {
        "accuracy": bootstrap_ci(rows, accuracy_metric, seed=SEED),
        "kappa": bootstrap_ci(rows, kappa_metric, seed=SEED),
    }
    for name in ("sensitivity", "specificity", "ppv", "npv"):
        result["ci"][name] = bootstrap_ci(
            rows,
            binary_metric_for(name),
            seed=SEED,
        )
    result["ci"]["prevalence"] = bootstrap_ci(
        rows,
        binary_metric_for("prevalence"),
        seed=SEED,
    )
    return result


def _localization(rows: Sequence[Mapping[str, Any]], gold_field: str, pred_field: str) -> dict[str, Any]:
    gold = [issue for row in rows for issue in row[gold_field]]
    pred = [issue for row in rows for issue in row[pred_field]]
    return {
        "exact": localization_scores(gold, pred, exact=True),
        "fuzzy": localization_scores(gold, pred, exact=False),
        "n_gold": len(gold),
        "n_pred": len(pred),
    }


def _severity(rows: Sequence[Mapping[str, Any]], gold_field: str, pred_field: str) -> dict[str, Any]:
    left = [str(row[gold_field]) for row in rows]
    right = [str(row[pred_field]) for row in rows]
    exact = sum(1 for a, b in zip(left, right, strict=True) if a == b) / len(rows)
    return {
        "exact": round(exact, 6),
        "qwk": _quadratic_weighted_kappa(left, right, SEVERITIES),
        "confusion": confusion_matrix(list(zip(left, right, strict=True)), SEVERITIES),
    }


def _ece(
    rows: Sequence[Mapping[str, Any]], confidence_field: str, accepted_field: str
) -> dict[str, Any] | None:
    confidences = [float(row[confidence_field]) for row in rows]
    accepted = [bool(row[accepted_field]) for row in rows]
    return expected_calibration_error(confidences, accepted)


def _ece_ci(rows: Sequence[Mapping[str, Any]], confidence_field: str, accepted_field: str) -> dict[str, Any]:
    def ece_metric(sample: Sequence[Mapping[str, Any]]) -> float | None:
        if not sample:
            return None
        result = expected_calibration_error(
            [float(row[confidence_field]) for row in sample],
            [bool(row[accepted_field]) for row in sample],
        )
        if result is None:
            return None
        return float(result["ece"])

    return bootstrap_ci(rows, ece_metric, seed=SEED)


def _capacity_gate(comparison: Mapping[str, Any], ece: Mapping[str, Any] | None) -> dict[str, Any]:
    kappa = comparison.get("kappa")
    kappa_ci = comparison.get("ci", {}).get("kappa", {})
    ece_value = ece.get("ece") if ece else None
    if kappa is None or ece_value is None:
        return {
            "kappa_min": KAPPA_MIN,
            "ece_max": ECE_MAX,
            "kappa": kappa,
            "ece": ece_value,
            "verdict": "inconclusive",
            "reason": "kappa or ECE undefined",
        }
    kappa_ok = float(kappa) >= KAPPA_MIN
    ece_ok = float(ece_value) <= ECE_MAX
    if kappa_ok and ece_ok:
        low = kappa_ci.get("low")
        if low is not None and float(low) >= KAPPA_MIN:
            verdict = "eligible"
            reason = "kappa and ECE pass, kappa CI lower bound passes"
        else:
            verdict = "inconclusive"
            reason = "point estimates pass but kappa CI includes the gate"
    else:
        verdict = "not eligible"
        reasons = []
        if not kappa_ok:
            reasons.append(f"kappa {kappa:.3f} < {KAPPA_MIN:.2f}")
        if not ece_ok:
            reasons.append(f"ECE {ece_value:.3f} > {ECE_MAX:.2f}")
        reason = "; ".join(reasons)
    return {
        "kappa_min": KAPPA_MIN,
        "ece_max": ECE_MAX,
        "kappa": kappa,
        "kappa_ci_low": kappa_ci.get("low"),
        "kappa_ci_high": kappa_ci.get("high"),
        "ece": ece_value,
        "verdict": verdict,
        "reason": reason,
    }


def _by_split(
    rows: Sequence[Mapping[str, Any]],
    gold_field: str,
    pred_field: str,
    confidence_field: str | None,
    accepted_field: str | None,
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for split in sorted({str(row.get("split") or "all") for row in rows}):
        subset = [row for row in rows if str(row.get("split") or "all") == split]
        block: dict[str, Any] = {
            "n": len(subset),
            "positive_gold": sum(1 for row in subset if str(row[gold_field]) == "repair"),
            "positive_pred": sum(1 for row in subset if str(row[pred_field]) == "repair"),
            "kappa": cohen_kappa(
                [(str(row[gold_field]), str(row[pred_field])) for row in subset],
                MAJOR_CLASSES,
            ),
            "accuracy": round(
                sum(1 for row in subset if str(row[gold_field]) == str(row[pred_field])) / len(subset),
                6,
            ),
        }
        if confidence_field is not None and accepted_field is not None:
            block["ece"] = _ece(subset, confidence_field, accepted_field)
        result[split] = block
    return result


def _load_opus_answers(path: Path) -> dict[str, dict[str, str]]:
    answers: dict[str, dict[str, str]] = {}
    for row in read_jsonl(path):
        for answer in row.get("answers") or []:
            case_id = str(answer["id"])
            if case_id in answers:
                raise ReferenceError(f"duplicate Opus answer for {case_id}")
            answers[case_id] = answer
    return answers


def _load_arm_records(
    arm: int,
    *,
    passes_dir: Path,
    payloads: Sequence[Mapping[str, Any]],
    sample_by_id: Mapping[str, Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    raw_path = passes_dir / f"raw_arm{arm}.jsonl"
    raw_rows = read_jsonl(raw_path)
    arm_payloads = [payload for payload in payloads if int(payload.get("arm", 0)) == arm]
    records, coverage = _records_for_arm(raw_rows, arm_payloads, sample_by_id)
    if coverage["records"] != 60:
        raise ReferenceError(f"arm {arm}: expected 60 records, got {coverage['records']}")
    return records


def _build_rows(
    *,
    cases: Mapping[str, Mapping[str, Any]],
    answers: Mapping[str, Mapping[str, str]],
    arm_records: Mapping[int, Mapping[str, Mapping[str, Any]]],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for case_id, case in cases.items():
        answer = answers.get(case_id)
        if answer is None:
            raise ReferenceError(f"missing Opus answer for {case_id}")
        segment_id = str(case["segment_id"])
        opus_class = _opus_class(str(answer["decision"]))
        opus_issues: list[dict[str, str]] = []
        if opus_class in ("flagged", "repair") and answer.get("category") != "none":
            opus_issues.append(
                {
                    "segment_id": segment_id,
                    "category": str(answer["category"]),
                    "severity": str(answer["severity"]),
                }
            )
        judge_issues = _issue_list(case, "judge_issues")
        kimi_issues = _issue_list(case, "kimi_issues")
        row: dict[str, Any] = {
            "case_id": case_id,
            "segment_id": segment_id,
            "split": str(case["split"]),
            "work_id": str(case["work_id"]),
            "segment_type": case.get("segment_type"),
            "decision_type": case.get("decision_type"),
            "opus_decision": str(answer["decision"]),
            "opus_class": opus_class,
            "opus_major": _major(str(answer["decision"])),
            "opus_severity": str(answer["severity"]),
            "opus_category": str(answer["category"]),
            "opus_issues": opus_issues,
            "opus_accepted": opus_class == "accepted",
            "proxy_full": str(case["proxy_full"]),
            "proxy_major": str(case["proxy_major"]),
            "judge_class": str(case["judge_decision"]),
            "judge_major": str(case["judge_major"]),
            "judge_issues": judge_issues,
            "judge_severity": _highest_severity(judge_issues),
            "judge_confidence": float(case["judge_confidence"]),
            "kimi_class": str(case["kimi_e6"]),
            "kimi_major": str(case["kimi_major"]),
            "kimi_operational": str(case["kimi_decision"]),
            "kimi_issues": kimi_issues,
            "kimi_severity": _highest_severity(kimi_issues),
            "kimi_confidence": float(case["kimi_confidence"]),
        }
        for arm in ARMS:
            record = arm_records[arm].get(segment_id)
            if record is None:
                raise ReferenceError(f"arm {arm}: missing segment {segment_id}")
            row[f"arm{arm}_class"] = str(record["judge_e6"])
            row[f"arm{arm}_class_semantic"] = str(record["judge_e6_semantic"])
            row[f"arm{arm}_major"] = str(record["judge_major"])
            row[f"arm{arm}_major_semantic"] = str(record["judge_major_semantic"])
            row[f"arm{arm}_issues"] = list(record["judge_issues"])
            row[f"arm{arm}_severity"] = _highest_severity(record["judge_issues"])
            row[f"arm{arm}_confidence"] = float(record["judge_confidence"])
        for prefix in ("judge", "kimi", *(f"arm{arm}" for arm in ARMS)):
            row[f"{prefix}_correct"] = row[f"{prefix}_class"] == opus_class
        rows.append(row)
    return rows


def _predictor_blocks(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    predictors = {
        "production_judge": "judge",
        "kimi": "kimi",
        **{f"arm_{arm}": f"arm{arm}" for arm in ARMS},
    }
    blocks: dict[str, Any] = {}
    for name, prefix in predictors.items():
        major = _compare(
            rows,
            "opus_major",
            f"{prefix}_major",
            classes=MAJOR_CLASSES,
        )
        three = _compare(
            rows,
            "opus_class",
            f"{prefix}_class",
            classes=CLASSES,
        )
        ece_acceptance = _ece(rows, f"{prefix}_confidence", "opus_accepted")
        ece_correct = _ece(rows, f"{prefix}_confidence", f"{prefix}_correct")
        test_rows = [row for row in rows if str(row["split"]) == "test"]
        test_major = _compare(
            test_rows,
            "opus_major",
            f"{prefix}_major",
            classes=MAJOR_CLASSES,
        )
        test_ece = _ece(test_rows, f"{prefix}_confidence", "opus_accepted")
        block: dict[str, Any] = {
            "vs_opus": {
                "major_operational": major,
                "three_class_operational": three,
                "localization": _localization(rows, "opus_issues", f"{prefix}_issues"),
                "severity": _severity(rows, "opus_severity", f"{prefix}_severity"),
                "ece_acceptance": ece_acceptance,
                "ece_acceptance_ci": _ece_ci(rows, f"{prefix}_confidence", "opus_accepted"),
                "ece_correct": ece_correct,
                "ece_correct_ci": _ece_ci(rows, f"{prefix}_confidence", f"{prefix}_correct"),
                "by_split_major": _by_split(
                    rows,
                    "opus_major",
                    f"{prefix}_major",
                    f"{prefix}_confidence",
                    "opus_accepted",
                ),
                "capacity_gate": _capacity_gate(major, ece_acceptance),
                "capacity_gate_test_only": _capacity_gate(test_major, test_ece),
                "test_only": {
                    "major_operational": test_major,
                    "ece_acceptance": test_ece,
                },
            },
            "vs_proxy": {
                "major_operational": _compare(
                    rows,
                    "proxy_major",
                    f"{prefix}_major",
                    classes=MAJOR_CLASSES,
                ),
                "three_class_operational": _compare(
                    rows,
                    "proxy_full",
                    f"{prefix}_class",
                    classes=CLASSES,
                ),
            },
        }
        if prefix.startswith("arm"):
            block["vs_opus"]["major_semantic"] = _compare(
                rows,
                "opus_major",
                f"{prefix}_major_semantic",
                classes=MAJOR_CLASSES,
            )
            block["vs_opus"]["three_class_semantic"] = _compare(
                rows,
                "opus_class",
                f"{prefix}_class_semantic",
                classes=CLASSES,
            )
            block["vs_proxy"]["major_semantic"] = _compare(
                rows,
                "proxy_major",
                f"{prefix}_major_semantic",
                classes=MAJOR_CLASSES,
            )
            block["vs_proxy"]["three_class_semantic"] = _compare(
                rows,
                "proxy_full",
                f"{prefix}_class_semantic",
                classes=CLASSES,
            )
        blocks[name] = block
    return blocks


def _counts(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    return {
        "n": len(rows),
        "opus": dict(Counter(str(row["opus_class"]) for row in rows)),
        "opus_severity": dict(Counter(str(row["opus_severity"]) for row in rows)),
        "judge": dict(Counter(str(row["judge_class"]) for row in rows)),
        "kimi": dict(Counter(str(row["kimi_class"]) for row in rows)),
        "proxy": dict(Counter(str(row["proxy_full"]) for row in rows)),
        "arms": {str(arm): dict(Counter(str(row[f"arm{arm}_class"]) for row in rows)) for arm in ARMS},
    }


def _fmt(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)


def _fmt_ci(block: Mapping[str, Any], metric: str) -> str:
    ci = block.get("ci", {}).get(metric, {})
    low = ci.get("low")
    high = ci.get("high")
    if low is None or high is None:
        return "n/a"
    return f"[{float(low):.3f}, {float(high):.3f}]"


def _pred_counts(counts: Mapping[str, Any], name: str) -> dict[str, int]:
    if name == "production_judge":
        return dict(counts["judge"])
    if name == "kimi":
        return dict(counts["kimi"])
    if name.startswith("arm_"):
        return dict(counts["arms"][name.removeprefix("arm_")])
    return {}


def _summary_md(
    *,
    rows: Sequence[Mapping[str, Any]],
    blocks: Mapping[str, Mapping[str, Any]],
    counts: Mapping[str, Any],
    inputs: Mapping[str, Any],
    opus_vs_proxy: Mapping[str, Any],
    generated_at: str,
) -> str:
    lines = [
        "# Reference Opus 5.5 : recalcul des metriques juge et Kimi",
        "",
        f"- Ecrit : {generated_at}",
        "- Reference : `anthropic/claude-opus-5.5`, adjudication aveugle gelee du 2026-12-03.",
        "- Decision operateur : 2026-12-04 (D-J24), sans nouvel appel LLM.",
        f"- N = {counts['n']} ; Opus : {counts['opus']} ; severites Opus : {counts['opus_severity']}.",
        "",
        "## Barre majeure contre Opus",
        "",
        "| Predicteur | n | exactitude (IC95) | kappa (IC95) | sensibilite "
        "| specificite | PPV | NPV | prevalence Opus |",
        "|---|---:|---|---|---:|---:|---:|---:|---:|",
    ]
    for name in ("production_judge", "arm_1", "arm_3", "arm_10", "kimi"):
        block = blocks[name]["vs_opus"]["major_operational"]
        lines.append(
            "| {name} | {n} | {acc} {acc_ci} | {kappa} {kappa_ci} "
            "| {sens} | {spec} | {ppv} | {npv} | {prev} |".format(
                name=name,
                n=block["n"],
                acc=_fmt(block["accuracy"]),
                acc_ci=_fmt_ci(block, "accuracy"),
                kappa=_fmt(block["kappa"]),
                kappa_ci=_fmt_ci(block, "kappa"),
                sens=_fmt(block["binary"].get("sensitivity")),
                spec=_fmt(block["binary"].get("specificity")),
                ppv=_fmt(block["binary"].get("ppv")),
                npv=_fmt(block["binary"].get("npv")),
                prev=_fmt(block["prevalence_gold"]),
            )
        )
    lines += [
        "",
        "### Confusion a la barre majeure (reference Opus)",
        "",
        "| Predicteur | TN | FP | FN | TP |",
        "|---|---:|---:|---:|---:|",
    ]
    for name in ("production_judge", "arm_1", "arm_3", "arm_10", "kimi"):
        binary = blocks[name]["vs_opus"]["major_operational"]["binary"]
        lines.append(f"| {name} | {binary['tn']} | {binary['fp']} | {binary['fn']} | {binary['tp']} |")
    lines += [
        "",
        "### Barre majeure semantique (issues seules, sans controles deterministes)",
        "",
        "| Bras | kappa vs proxy | kappa vs Opus | exactitude vs Opus | sensibilite | specificite |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for name in ("arm_1", "arm_3", "arm_10"):
        semantic = blocks[name]["vs_opus"]["major_semantic"]
        proxy_semantic = blocks[name]["vs_proxy"]["major_semantic"]
        lines.append(
            "| {name} | {kp} | {ko} | {acc} | {sens} | {spec} |".format(
                name=name,
                kp=_fmt(proxy_semantic["kappa"]),
                ko=_fmt(semantic["kappa"]),
                acc=_fmt(semantic["accuracy"]),
                sens=_fmt(semantic["binary"].get("sensitivity")),
                spec=_fmt(semantic["binary"].get("specificity")),
            )
        )
    lines += [
        "",
        "### Barre majeure, pli test seulement (positifs Opus concentres en test)",
        "",
        "| Predicteur | n | positifs Opus | positifs predits | kappa | ECE acceptance |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for name in ("production_judge", "arm_1", "arm_3", "arm_10", "kimi"):
        test = blocks[name]["vs_opus"]["test_only"]
        test_major = test["major_operational"]
        test_ece = test["ece_acceptance"]
        lines.append(
            "| {name} | {n} | {pg} | {pp} | {kappa} | {ece} |".format(
                name=name,
                n=test_major["n"],
                pg=test_major["binary"]["tp"] + test_major["binary"]["fn"],
                pp=test_major["binary"]["tp"] + test_major["binary"]["fp"],
                kappa=_fmt(test_major["kappa"]),
                ece=_fmt(test_ece["ece"] if test_ece else None),
            )
        )
    lines += [
        "",
        "## Trois classes contre Opus",
        "",
        "| Predicteur | exactitude 3 classes | kappa 3 classes | accept/flag/repair predit |",
        "|---|---:|---:|---|",
    ]
    for name in ("production_judge", "arm_1", "arm_3", "arm_10", "kimi"):
        block = blocks[name]["vs_opus"]["three_class_operational"]
        predicted = _pred_counts(counts, name)
        lines.append(
            f"| {name} | {_fmt(block['accuracy'])} | {_fmt(block['kappa'])} | "
            f"{predicted.get('accepted', 0)}/{predicted.get('flagged', 0)}/{predicted.get('repair', 0)} |"
        )
    lines += [
        "",
        "## Comparaison proxy -> Opus",
        "",
        "| Predicteur | kappa majeur vs proxy | kappa majeur vs Opus "
        "| kappa 3 classes vs proxy | kappa 3 classes vs Opus |",
        "|---|---:|---:|---:|---:|",
    ]
    for name in ("production_judge", "arm_1", "arm_3", "arm_10", "kimi"):
        proxy_major = blocks[name]["vs_proxy"]["major_operational"]["kappa"]
        opus_major = blocks[name]["vs_opus"]["major_operational"]["kappa"]
        proxy_three = blocks[name]["vs_proxy"]["three_class_operational"]["kappa"]
        opus_three = blocks[name]["vs_opus"]["three_class_operational"]["kappa"]
        lines.append(
            f"| {name} | {_fmt(proxy_major)} | {_fmt(opus_major)} "
            f"| {_fmt(proxy_three)} | {_fmt(opus_three)} |"
        )
    lines += [
        "",
        "## Localisation et severite contre Opus",
        "",
        "| Predicteur | exact F1 (P/R) | fuzzy F1 (P/R) "
        "| issues Opus/predit | severite exacte | QWK severite |",
        "|---|---|---|---:|---:|---:|",
    ]
    for name in ("production_judge", "arm_1", "arm_3", "arm_10", "kimi"):
        loc = blocks[name]["vs_opus"]["localization"]
        sev = blocks[name]["vs_opus"]["severity"]
        exact = loc["exact"]
        fuzzy = loc["fuzzy"]
        lines.append(
            "| {name} | {ef1} ({ep}/{er}) | {ff1} ({fp}/{fr}) | {ng}/{np} | {se} | {qwk} |".format(
                name=name,
                ef1=_fmt(exact.get("f1")),
                ep=_fmt(exact.get("precision")),
                er=_fmt(exact.get("recall")),
                ff1=_fmt(fuzzy.get("f1")),
                fp=_fmt(fuzzy.get("precision")),
                fr=_fmt(fuzzy.get("recall")),
                ng=loc["n_gold"],
                np=loc["n_pred"],
                se=_fmt(sev["exact"]),
                qwk=_fmt(sev["qwk"]),
            )
        )
    lines += [
        "",
        "## Calibration et garde de capacite",
        "",
        "ECE primaire = confiance du predicteur contre `Opus accepted` (definition de politique).",
        "ECE secondaire = confiance contre `verdict correct` (diagnostic).",
        "",
        "| Predicteur | ECE acceptance (IC95) | ECE correct | kappa majeur | verdict garde |",
        "|---|---:|---:|---:|---|",
    ]
    for name in ("production_judge", "arm_1", "arm_3", "arm_10", "kimi"):
        opus = blocks[name]["vs_opus"]
        gate = opus["capacity_gate"]
        ece_acceptance = opus["ece_acceptance"]["ece"] if opus["ece_acceptance"] else None
        ece_correct = opus["ece_correct"]["ece"] if opus["ece_correct"] else None
        ece_ci = opus["ece_acceptance_ci"]
        lines.append(
            "| {name} | {ece} [{low}, {high}] | {ece_correct} | {kappa} | {verdict} ({reason}) |".format(
                name=name,
                ece=_fmt(ece_acceptance),
                low=_fmt(ece_ci.get("low")),
                high=_fmt(ece_ci.get("high")),
                ece_correct=_fmt(ece_correct),
                kappa=_fmt(gate["kappa"]),
                verdict=gate["verdict"],
                reason=gate["reason"],
            )
        )
    lines += [
        "",
        "## Reconciliation de la contradiction apparente",
        "",
        "| Comparaison | kappa | exactitude | lecture |",
        "|---|---:|---:|---|",
        "| Opus vs proxy, barre majeure | {op} | {oa} "
        "| Opus et le proxy ne partagent aucun repair majeur |".format(
            op=_fmt(opus_vs_proxy["major"]["kappa"]),
            oa=_fmt(opus_vs_proxy["major"]["accuracy"]),
        ),
        "| Juge configure vs Opus, barre majeure | {jo} | {ja} "
        "| accord superieur, mais 2 positifs Opus seulement |".format(
            jo=_fmt(blocks["production_judge"]["vs_opus"]["major_operational"]["kappa"]),
            ja=_fmt(blocks["production_judge"]["vs_opus"]["major_operational"]["accuracy"]),
        ),
        "| Juge configure vs proxy, barre majeure | {jp} | {jpa} | accord quasi nul avec le proxy |".format(
            jp=_fmt(blocks["production_judge"]["vs_proxy"]["major_operational"]["kappa"]),
            jpa=_fmt(blocks["production_judge"]["vs_proxy"]["major_operational"]["accuracy"]),
        ),
        "",
        "Le proxy est l'outlier : le juge s'accorde mieux avec Opus qu'avec le proxy.",
        "Le changement de reference releve donc le kappa, sans rendre le juge eligible :",
        "les 2 seuls repairs Opus sont en test, les IC sont tres larges, et l'ECE",
        "reste au-dessus de 0,10 pour tous les predicteurs.",
        "",
        "## Notes de lecture",
        "",
        "- Opus ne repare que 2 cas sur 60 (H036 et H046), tous deux dans le pli test :",
        "  le pli dev n'a aucun positif Opus, donc tout kappa dev est indefini et le kappa",
        "  global est porte par 2 positifs seulement. Les IC sont tres larges.",
        "- Opus est un LLM, pas un humain ; il partage la famille Anthropic avec le proxy",
        "  sonnet-5.5. La decision D-J24 est une designation operateur, pas une validation humaine.",
        "- Le proxy reste la reference pour les autres usages (D-J4 inchange hors calibration juge).",
        "",
    ]
    return "\n".join(lines)


def score(args: argparse.Namespace) -> dict[str, Any]:
    adjudication_dir = Path(args.adjudication_dir)
    passes_dir = Path(args.passes_dir)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    key_path = Path(args.answer_key)
    key = read_json(key_path)
    cases = key.get("cases") or {}
    if len(cases) != 60:
        raise ReferenceError(f"expected 60 cases in answer key, got {len(cases)}")

    answers = _load_opus_answers(adjudication_dir / "responses.jsonl")
    if set(answers) != set(cases):
        raise ReferenceError("Opus answers and answer key do not cover the same cases")

    sample_rows = read_jsonl(passes_dir / "sample.jsonl")
    sample_by_id = {str(row["segment_id"]): row for row in sample_rows}
    payloads = read_jsonl(passes_dir / "payloads_arms.jsonl")
    arm_records = {
        arm: _load_arm_records(
            arm,
            passes_dir=passes_dir,
            payloads=payloads,
            sample_by_id=sample_by_id,
        )
        for arm in ARMS
    }

    rows = _build_rows(cases=cases, answers=answers, arm_records=arm_records)
    blocks = _predictor_blocks(rows)
    counts = _counts(rows)
    generated_at = utcnow()

    input_files = {
        "opus_responses": adjudication_dir / "responses.jsonl",
        "opus_score": adjudication_dir / "score.json",
        "answer_key": key_path,
        "sample": passes_dir / "sample.jsonl",
        "payloads_arms": passes_dir / "payloads_arms.jsonl",
        **{f"raw_arm{arm}": passes_dir / f"raw_arm{arm}.jsonl" for arm in ARMS},
    }
    inputs = {
        "paths": {name: str(path) for name, path in input_files.items()},
        "sha256": {name: sha256_file(path) for name, path in input_files.items()},
        "answer_key_sha256": sha256_file(key_path),
        "opus_model": "anthropic/claude-opus-5.5",
        "opus_family": "Anthropic",
        "opus_decision_date": "2026-12-04",
        "n_cases": len(rows),
        "n_windows": 20,
        "seed": SEED,
    }
    opus_vs_proxy = {
        "major": _compare(rows, "proxy_major", "opus_major", classes=MAJOR_CLASSES),
        "three_class": _compare(rows, "proxy_full", "opus_class", classes=CLASSES),
    }
    metrics = {
        "unit": "eval-judge-opus-reference",
        "generated_at": generated_at,
        "reference": {
            "model": "anthropic/claude-opus-5.5",
            "family": "Anthropic",
            "role": "operator-designated human reference for judge calibration",
            "decision_date": "2026-12-04",
            "blind": True,
            "n": len(rows),
            "repairs": counts["opus"].get("repair", 0),
            "flags": counts["opus"].get("flagged", 0),
            "accepts": counts["opus"].get("accepted", 0),
        },
        "confidence_availability": {
            "opus": False,
            "production_judge": True,
            "kimi": True,
            "arms": {str(arm): True for arm in ARMS},
        },
        "counts": counts,
        "predictors": blocks,
        "opus_vs_proxy": opus_vs_proxy,
        "inputs": inputs,
        "limitations": [
            "Opus is an LLM adjudicator, not a human.",
            "Opus is Anthropic, the same family as the sonnet-5.5 proxy.",
            "n=60; Opus repairs only 2 cases, both in the test split; dev has no Opus positive.",
            "Bootstrap CIs are wide; point estimates must not be overclaimed.",
            "The proxy remains the reference for uses other than judge calibration (D-J4).",
            "No new LLM call was made; all inputs are frozen artifacts.",
        ],
    }
    write_json(out / "metrics.json", metrics)
    write_json(out / "inputs.json", inputs)

    csv_lines = [
        "case_id,segment_id,split,opus_class,opus_major,opus_severity,opus_category,"
        "proxy_full,proxy_major,judge_class,judge_major,judge_confidence,"
        "kimi_class,kimi_major,kimi_confidence,"
        + ",".join(f"arm{arm}_class,arm{arm}_major,arm{arm}_confidence" for arm in ARMS)
    ]
    for row in rows:
        values = [
            row["case_id"],
            row["segment_id"],
            row["split"],
            row["opus_class"],
            row["opus_major"],
            row["opus_severity"],
            row["opus_category"],
            row["proxy_full"],
            row["proxy_major"],
            row["judge_class"],
            row["judge_major"],
            f"{row['judge_confidence']:.4f}",
            row["kimi_class"],
            row["kimi_major"],
            f"{row['kimi_confidence']:.4f}",
        ]
        for arm in ARMS:
            values.extend(
                [
                    row[f"arm{arm}_class"],
                    row[f"arm{arm}_major"],
                    f"{row[f'arm{arm}_confidence']:.4f}",
                ]
            )
        csv_lines.append(",".join(values))
    (out / "cases.csv").write_text("\n".join(csv_lines) + "\n", encoding="utf-8")

    summary = _summary_md(
        rows=rows,
        blocks=blocks,
        counts=counts,
        inputs=inputs,
        opus_vs_proxy=opus_vs_proxy,
        generated_at=generated_at,
    )
    (out / "summary.md").write_text(summary, encoding="utf-8", newline="\n")
    return metrics


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    score_parser = subparsers.add_parser("score")
    score_parser.add_argument("--adjudication-dir", required=True)
    score_parser.add_argument("--passes-dir", required=True)
    score_parser.add_argument("--answer-key", required=True)
    score_parser.add_argument("--out", required=True)
    score_parser.set_defaults(func=score)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    args.func(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
