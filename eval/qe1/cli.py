"""Command-line entry point for the QE-1 feasibility prototype.

Examples:

    uv run python -m eval.qe1 --db pilot.db --backend heuristic --limit 60
    uv run python -m eval.qe1 --db pilot.db --backend metricx --limit 60

The database is opened read-only. The command writes only under the output
directory (``artifacts/qe1`` by default, which is gitignored).
"""

from __future__ import annotations

import argparse
import json
import math
import shlex
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from eval.qe1.backends import (
    METRICX_MODEL_DEFAULT,
    METRICX_TOKENIZER_DEFAULT,
    BackendExecutionError,
    BackendUnavailable,
    HeuristicBackend,
    MetricXBackend,
    QEBackend,
    backend_info,
)
from eval.qe1.correlation import summarize_correlations
from eval.qe1.report import render_report
from eval.qe1.sample import SampleSegment, SampleStrategy, extract_sample, write_jsonl


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m eval.qe1",
        description="QE-1 feasibility prototype (read-only, triage-only).",
    )
    parser.add_argument("--db", required=True, help="SQLite database path (read-only)")
    parser.add_argument(
        "--backend",
        choices=("metricx", "heuristic"),
        default="metricx",
        help="QE backend (heuristic is an offline baseline, not QE-1)",
    )
    parser.add_argument("--model", default=METRICX_MODEL_DEFAULT)
    parser.add_argument("--tokenizer", default=METRICX_TOKENIZER_DEFAULT)
    parser.add_argument("--device", choices=("auto", "cpu", "cuda"), default="auto")
    parser.add_argument(
        "--dtype",
        choices=("auto", "bfloat16", "float16", "float32"),
        default="auto",
    )
    parser.add_argument("--max-input-length", type=int, default=512)
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--cache-dir", default=None)
    parser.add_argument("--limit", type=int, default=60)
    parser.add_argument("--seed", type=int, default=20261208)
    parser.add_argument(
        "--sample-strategy",
        choices=("stratified", "rank"),
        default="stratified",
    )
    parser.add_argument(
        "--output-dir",
        default="artifacts/qe1",
        help="Output root; a run directory is created under it",
    )
    parser.add_argument("--run-id", default=None)
    return parser


def _build_backend(args: argparse.Namespace) -> QEBackend:
    if args.backend == "heuristic":
        return HeuristicBackend()
    return MetricXBackend(
        model_id=str(args.model),
        tokenizer_id=str(args.tokenizer),
        device=str(args.device),
        dtype=str(args.dtype),
        max_input_length=int(args.max_input_length),
        batch_size=int(args.batch_size),
        cache_dir=args.cache_dir,
    )


def _scores_records(
    sample: Sequence[SampleSegment], scores: Sequence[float]
) -> list[dict[str, Any]]:
    if len(sample) != len(scores):
        raise ValueError(
            f"backend returned {len(scores)} scores for {len(sample)} segments"
        )
    records: list[dict[str, Any]] = []
    for segment, score in zip(sample, scores, strict=True):
        value = float(score)
        if not math.isfinite(value):
            raise ValueError(
                f"backend returned a non-finite score for {segment.segment_id}: {value!r}"
            )
        record = segment.to_dict()
        record["qe_error"] = value
        records.append(record)
    return records


def _validate_args(args: argparse.Namespace) -> str | None:
    if int(args.limit) < 1:
        return "--limit must be at least 1"
    if int(args.max_input_length) < 16:
        return "--max-input-length must be at least 16"
    if int(args.batch_size) < 1:
        return "--batch-size must be at least 1"
    return None


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    validation_error = _validate_args(args)
    if validation_error is not None:
        print(validation_error, file=sys.stderr)
        return 2
    run_id = str(args.run_id) if args.run_id else datetime.now(UTC).strftime(
        "%Y%m%dT%H%M%SZ"
    )
    db_path = Path(str(args.db))
    try:
        sample, manifest = extract_sample(
            db_path,
            limit=int(args.limit),
            seed=int(args.seed),
            strategy=cast(SampleStrategy, str(args.sample_strategy)),
        )
    except FileNotFoundError as exc:
        print(f"database not found: {exc}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if not sample:
        print("no translated segment with QA labels found in the database", file=sys.stderr)
        return 1

    try:
        backend = _build_backend(args)
        scores = backend.score([(segment.source, segment.target) for segment in sample])
    except BackendUnavailable as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except BackendExecutionError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    try:
        records = _scores_records(sample, scores)
        metrics = summarize_correlations(records, seed=int(args.seed))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    info = backend_info(backend)

    output_root = Path(str(args.output_dir))
    output_dir = output_root / run_id
    output_dir.mkdir(parents=True, exist_ok=True)
    write_jsonl(output_dir / "sample.jsonl", [record for record in records])
    write_jsonl(
        output_dir / "scores.jsonl",
        [
            {
                "segment_id": record["segment_id"],
                "qe_error": record["qe_error"],
                "backend": info.get("backend"),
                "model_id": info.get("model_id"),
            }
            for record in records
        ],
    )
    (output_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (output_dir / "metrics.json").write_text(
        json.dumps(metrics, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    command = shlex.join(
        [sys.executable, "-m", "eval.qe1", *(argv if argv is not None else sys.argv[1:])]
    )
    (output_dir / "report.md").write_text(
        render_report(manifest, metrics, info, run_id=run_id, command=command),
        encoding="utf-8",
    )

    gate = metrics.get("analysis_gate")
    gate_met = gate.get("met") if isinstance(gate, dict) else None
    print(f"run={run_id} segments={len(records)} backend={info.get('backend')}")
    print(f"verdict={metrics.get('verdict')} gate_met={gate_met}")
    print(f"output={output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
