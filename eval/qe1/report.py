"""Markdown report writer for the QE-1 prototype (ASCII only)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def _number(value: Any, digits: int = 3) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def _ci(value: Any) -> str:
    if not isinstance(value, list) or len(value) != 2:
        return "n/a"
    low, high = value
    if low is None or high is None:
        return "n/a"
    return f"[{_number(low)}, {_number(high)}]"


def render_report(
    manifest: Mapping[str, Any],
    metrics: Mapping[str, Any],
    backend_info: Mapping[str, Any],
    *,
    run_id: str,
    command: str,
) -> str:
    lines: list[str] = []
    lines.append("# QE-1 feasibility run")
    lines.append("")
    lines.append(f"- Run: `{run_id}`")
    lines.append(f"- Backend: `{_number(backend_info.get('backend'))}`")
    lines.append(f"- Model: `{_number(backend_info.get('model_id'))}`")
    lines.append(f"- License: `{_number(backend_info.get('license'))}`")
    lines.append(f"- Command: `{command}`")
    lines.append("")
    lines.append("## Sample")
    lines.append("")
    lines.append(f"- Database: `{_number(manifest.get('db_path'))}`")
    lines.append(f"- Database sha256: `{_number(manifest.get('db_sha256'))}`")
    lines.append(f"- Strategy: `{_number(manifest.get('strategy'))}`")
    lines.append(f"- Seed: `{_number(manifest.get('seed'))}`")
    lines.append(f"- Selected segments: {_number(manifest.get('selected'))}")
    lines.append(f"- Windows: {_number(manifest.get('window_count'))}")
    strata = manifest.get("strata")
    if isinstance(strata, Mapping):
        available = strata.get("available")
        selected = strata.get("selected")
        if isinstance(available, Mapping) and isinstance(selected, Mapping):
            lines.append(
                "- Strata available: "
                + ", ".join(f"{key}={_number(value)}" for key, value in available.items())
            )
            lines.append(
                "- Strata selected: "
                + ", ".join(f"{key}={_number(value)}" for key, value in selected.items())
            )
    window_level = manifest.get("window_level_failures")
    if isinstance(window_level, list) and window_level:
        lines.append(
            "- Window-level deterministic failures: " + ", ".join(str(item) for item in window_level)
        )
    counts = manifest.get("label_counts")
    if isinstance(counts, Mapping):
        lines.append(
            "- Labels: "
            + ", ".join(f"{key}={_number(value)}" for key, value in counts.items())
        )
    lines.append("")
    lines.append("## Correlation")
    lines.append("")
    lines.append(
        "QE error score: lower is better. AUC treats a higher error score as a "
        "positive prediction; a useful instrument has AUC above 0.5."
    )
    lines.append("")
    lines.append(
        f"- Bootstrap unit: `{_number(metrics.get('bootstrap_unit'))}`; "
        f"permutation unit: `{_number(metrics.get('permutation_unit'))}`"
    )
    qe_summary = metrics.get("qe_error_summary")
    if isinstance(qe_summary, Mapping):
        lines.append(
            "- QE error summary: min={min}, mean={mean}, max={max}".format(
                min=_number(qe_summary.get("min")),
                mean=_number(qe_summary.get("mean")),
                max=_number(qe_summary.get("max")),
            )
        )
    lines.append("")
    lines.append(
        "| Target | n | Spearman | 95% CI | p (perm.) | Pearson | AUC | Best F1 |"
    )
    lines.append("|---|---|---|---|---|---|---|---|")
    targets = metrics.get("targets")
    if isinstance(targets, Mapping):
        for name, target in targets.items():
            if not isinstance(target, Mapping):
                continue
            lines.append(
                "| {name} | {n} | {rho} | {ci} | {p} | {pearson} | {auc} | {f1} |".format(
                    name=name,
                    n=_number(target.get("n")),
                    rho=_number(target.get("spearman")),
                    ci=_ci(target.get("spearman_ci95")),
                    p=_number(target.get("spearman_p_permutation")),
                    pearson=_number(target.get("pearson")),
                    auc=_number(target.get("auc")),
                    f1=_number(
                        (target.get("best_f1") or {}).get("f1")
                        if isinstance(target.get("best_f1"), Mapping)
                        else None
                    ),
                )
            )
    lines.append("")
    gate = metrics.get("analysis_gate")
    if isinstance(gate, Mapping):
        lines.append("## Analysis gate (evaluation only)")
        lines.append("")
        lines.append(
            "- Primary target: `{}`".format(_number(gate.get("primary_target")))
        )
        lines.append(
            "- Rule: n >= {n}, |Spearman| >= {rho}, AUC >= {auc}, p <= {p}".format(
                n=_number(gate.get("min_n")),
                rho=_number(gate.get("min_abs_spearman")),
                auc=_number(gate.get("min_auc")),
                p=_number(gate.get("max_p_value")),
            )
        )
        lines.append(f"- Met: **{_number(gate.get('met'))}**")
        reasons = gate.get("reasons")
        if isinstance(reasons, list) and reasons:
            lines.append("- Reasons: " + ", ".join(str(reason) for reason in reasons))
        lines.append("")
    lines.append(f"## Verdict: `{_number(metrics.get('verdict'))}`")
    lines.append("")
    lines.append(
        "This prototype is triage-only. It never routes, repairs, invalidates, or "
        "changes a production threshold."
    )
    lines.append("")
    lines.append("## Limitations")
    lines.append("")
    lines.append(
        "- Labels are proxy labels from existing deterministic checks and the LLM "
        "judge, not human annotations."
    )
    lines.append(
        "- The deterministic `names` check is often window-level and is reported "
        "separately from segment-level checks."
    )
    lines.append(
        "- The stratified sample over-represents positives; it is not a prevalence "
        "estimate."
    )
    lines.append(
        "- MetricX is independent of the translator and judge models, but it is "
        "trained on WMT data and may be biased toward the WMT domain."
    )
    lines.append(
        "- The bootstrap resamples whole windows when window ids are available; "
        "the permutation test is segment-level and may be anticonservative."
    )
    lines.append(
        "- No model is fitted on the sample, so there is no train/test split and "
        "no train/test leakage; the sample is used only for correlation."
    )
    lines.append("")
    return "\n".join(lines) + "\n"
