"""Read-only FP/FN measurement of ``target_script`` and ``target_language_id``.

No LLM call, no database, no pipeline mutation. The script replays the real
deterministic controls on a paired corpus and writes a machine-readable JSON
report plus a short Markdown summary. It is the reusable instrument behind the
promotion decision documented in ``docs`` and the unit report.

Inputs, one dataset per invocation:

- ``--jsonl PATH``: JSONL rows with ``source`` and ``target`` (optional ``id``,
  ``segment_id``, or ``label``), plus ``--target-language`` and
  ``--source-language``.
- ``--parallel-source EPUB --parallel-target EPUB``: two EPUBs paired by
  chapter index through ``factory.evaluation.parallel_corpus``.

Aggregate several JSON reports (same controls) into one bound:

- ``--combine a.json b.json``

Examples:

    uv run python scripts/eval/measure_target_controls.py \
        --jsonl artifacts/export/wpilot.jsonl \
        --source-language zh --target-language fr \
        --json-out artifacts/probes/target-controls/wpilot-zh-fr.json

    uv run python scripts/eval/measure_target_controls.py \
        --parallel-source "example/修真四万年_第1-20章.epub" \
        --parallel-target "example/Forty Millenniums of Cultivation CH 1-20.epub" \
        --source-language zh --target-language en \
        --json-out artifacts/probes/target-controls/example-zh-en.json

    uv run python scripts/eval/measure_target_controls.py \
        --combine artifacts/probes/target-controls/wpilot-zh-fr.json \
                  artifacts/probes/target-controls/example-zh-en.json \
        --json-out artifacts/probes/target-controls/combined.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from factory.evaluation.parallel_corpus import parallel_chapter_texts
from factory.evaluation.target_controls import (
    ControlMeasurement,
    TargetControlReport,
    combine_reports,
    measure_target_controls,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _row_id(row: dict[str, Any], index: int) -> str:
    for key in ("id", "segment_id", "label", "chapter"):
        value = row.get(key)
        if value is not None and str(value) != "":
            return str(value)
    return f"row{index:06d}"


def load_jsonl(
    path: str | Path, *, target_language: str
) -> list[tuple[str, str, str]]:
    """Load ``(record_id, source, target)`` rows from a JSONL corpus."""
    records: list[tuple[str, str, str]] = []
    with Path(path).open(encoding="utf-8") as handle:
        for index, line in enumerate(handle):
            if not line.strip():
                continue
            row = json.loads(line)
            source = row.get("source")
            target = row.get("target")
            if not isinstance(source, str) or not isinstance(target, str):
                continue
            if not source or not target:
                continue
            row_language = row.get("target_language")
            if row_language and str(row_language) != target_language:
                raise SystemExit(
                    f"{path}: row {index} target_language {row_language!r} "
                    f"differs from {target_language!r}"
                )
            records.append((_row_id(row, index), source, target))
    return records


def load_parallel(
    source_path: str | Path,
    target_path: str | Path,
    *,
    target_language: str,
) -> list[tuple[str, str, str]]:
    """Load paired chapter texts through the shared EPUB parser."""
    rows = parallel_chapter_texts(
        source_path, target_path, target_language=target_language
    )
    return [
        (f"chapter.{chapter_index:05d}", source, target)
        for chapter_index, source, target, _resolved in rows
    ]


def _fmt_rate(value: float | None, low: float | None, high: float | None) -> str:
    if value is None:
        return "n/a"
    if low is None or high is None:
        return f"{value:.4f}"
    return f"{value:.4f} [{low:.4f}, {high:.4f}]"


def to_markdown(report: TargetControlReport, *, title: str) -> str:
    lines = [
        f"# {title}",
        "",
        f"- target_language: `{report.target_language}`",
        f"- source_language: `{report.source_language or 'unknown'}`",
        f"- records: {report.records}",
        f"- witness: {report.witness_note}",
        "",
        "| control | severity | active | negatives | FP | FP rate [95% CI] "
        "| positives | FN | FN rate [95% CI] | recommendation |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for name, measurement in report.controls.items():
        lines.append(
            "| {name} | {severity} | {active} | {negatives} | {fp} | {fp_rate} "
            "| {positives} | {fn} | {fn_rate} | {recommendation} |".format(
                name=name,
                severity=measurement.severity,
                active="yes" if measurement.active else "no",
                negatives=measurement.negatives,
                fp=measurement.fp,
                fp_rate=_fmt_rate(
                    measurement.fp_rate,
                    measurement.fp_ci_low,
                    measurement.fp_ci_high,
                ),
                positives=measurement.positives,
                fn=measurement.fn,
                fn_rate=_fmt_rate(
                    measurement.fn_rate,
                    measurement.fn_ci_low,
                    measurement.fn_ci_high,
                ),
                recommendation=measurement.recommendation,
            )
        )
    lines.extend(["", "## Reasons", ""])
    for name, measurement in report.controls.items():
        lines.append(f"- `{name}`: {measurement.reason}")
        if measurement.fp_sample:
            lines.append(f"  - FP sample: {', '.join(measurement.fp_sample)}")
        if measurement.fn_sample:
            lines.append(f"  - FN sample: {', '.join(measurement.fn_sample)}")
    return "\n".join(lines) + "\n"


def _write(path: str | Path, text: str) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only FP/FN measurement of target_script and "
        "target_language_id."
    )
    parser.add_argument("--jsonl", type=Path, help="JSONL corpus: source, target")
    parser.add_argument("--parallel-source", type=Path, help="source EPUB")
    parser.add_argument("--parallel-target", type=Path, help="target EPUB")
    parser.add_argument("--combine", type=Path, nargs="+", help="JSON reports to pool")
    parser.add_argument("--source-language", default="", help="source language code")
    parser.add_argument("--target-language", default="", help="target language code")
    parser.add_argument(
        "--min-confidence",
        type=float,
        default=0.5,
        help="lingua confidence floor for target_language_id",
    )
    parser.add_argument("--json-out", type=Path, help="write the JSON report")
    parser.add_argument("--markdown-out", type=Path, help="write the Markdown summary")
    parser.add_argument("--title", default="target output controls", help="report title")
    args = parser.parse_args(argv)

    if args.combine:
        reports = [
            TargetControlReport(**_report_payload(path))
            for path in args.combine
        ]
        report = combine_reports(reports)
    else:
        if not args.target_language:
            parser.error("--target-language is required when not combining")
        if args.jsonl:
            records = load_jsonl(args.jsonl, target_language=args.target_language)
        elif args.parallel_source and args.parallel_target:
            records = load_parallel(
                args.parallel_source,
                args.parallel_target,
                target_language=args.target_language,
            )
        else:
            parser.error("provide --jsonl or --parallel-source/--parallel-target")
        report = measure_target_controls(
            records,
            target_language=args.target_language,
            source_language=args.source_language,
            min_confidence=args.min_confidence,
        )

    payload = report.to_dict()
    if args.json_out:
        _write(args.json_out, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    if args.markdown_out:
        _write(args.markdown_out, to_markdown(report, title=args.title))
    for name, measurement in report.controls.items():
        sys.stdout.write(
            f"{name}: {measurement.recommendation} "
            f"(severity={measurement.severity}, "
            f"FP={measurement.fp}/{measurement.negatives}, "
            f"FN={measurement.fn}/{measurement.positives})\n"
        )
    if not args.json_out:
        json.dump(payload, sys.stdout, ensure_ascii=True, indent=2)
        sys.stdout.write("\n")
    return 0


def _report_payload(path: str | Path) -> dict[str, Any]:
    """Rebuild a ``TargetControlReport`` from its JSON payload."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    controls = {
        name: ControlMeasurement(
            name=item["name"],
            active=bool(item["active"]),
            severity=str(item["severity"]),
            fp=int(item["fp"]),
            negatives=int(item["negatives"]),
            fn=int(item["fn"]),
            positives=int(item["positives"]),
            fp_rate=item["fp_rate"],
            fn_rate=item["fn_rate"],
            fp_ci_low=item["fp_ci_low"],
            fp_ci_high=item["fp_ci_high"],
            fn_ci_low=item["fn_ci_low"],
            fn_ci_high=item["fn_ci_high"],
            fp_sample=tuple(item["fp_sample"]),
            fn_sample=tuple(item["fn_sample"]),
            recommendation=str(item["recommendation"]),
            reason=str(item["reason"]),
        )
        for name, item in raw["controls"].items()
    }
    return {
        "target_language": str(raw["target_language"]),
        "source_language": str(raw.get("source_language", "")),
        "records": int(raw["records"]),
        "witness_ok": bool(raw["witness_ok"]),
        "witness_note": str(raw.get("witness_note", "")),
        "controls": controls,
    }


if __name__ == "__main__":
    raise SystemExit(main())
