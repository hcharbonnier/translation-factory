"""V-12 decision bench: chapter-index pairing vs monotone paragraph aligner.

The V-11 loader pairs two EPUBs by chapter index and records chapter-level
character/paragraph counts. V-12 asks a narrower question: at paragraph level,
does a monotone DP aligner (``factory.evaluation.alignment``) change alignment
and coverage compared with positional pairing inside a matched chapter?

Two methods are measured on the same matched chapters:

``positional``
    Pair the i-th source paragraph with the i-th target paragraph for
    ``i < min(n_source, n_target)``. This is what an index-based pipeline does
    when it has no paragraph aligner; surplus paragraphs on the longer side are
    left without a partner.

``monotone``
    ``alignment.align_paragraphs``: monotone DP over m-n transitions, merged
    back to 1-1 pairs. Total cover of both sides is guaranteed by construction.

Metric definitions (pre-registered before the run, see the decision report):

- ``alignment_rate``: source paragraphs with a target partner / total source
  paragraphs.
- ``target_coverage``: target paragraphs with a source partner / total target
  paragraphs.
- ``monotonicity_violations``: adjacent pairs where the next first target index
  is not greater than the previous last target index. 0 expected for both.
- ``non_1_1_rate``: monotone groups whose kind is not ``1-1`` / groups.
- ``pairing_disagreement_rate``: source paragraphs whose positional partner
  (target index equal to the source index) is not inside the target span the
  monotone aligner assigns to that source. It measures how often the two
  methods actually disagree, not which one is right.
- ``numeric_anchor``: independent no-LLM check on 1-1 groups whose source
  paragraph contains ASCII digit tokens. It counts how often the positional
  target paragraph and the aligner target paragraph contain at least one of
  those tokens. Restricted to 1-1 groups so both sides compare one paragraph;
  numbers are only a partial anchor (they may be spelled out in the target).
- ``length_deviation_*``: per pair, ``|target_chars - ratio * source_chars| /
  (ratio * source_chars)`` with one fixed global ``ratio`` (target/source
  characters over all matched chapters), so positional and aligner are scored
  on the same scale. It is a plausibility proxy, not ground truth.
- ``cost_ms_per_chapter``: wall time of the method itself. Positional pairing
  is O(1) bookkeeping; the monotone DP is timed per chapter.

No LLM, no DB, no network. The corpus is read from a caller-provided directory
(``example/`` by default) and is never written back or committed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import statistics
import sys
import time
from pathlib import Path
from typing import Any

from factory.evaluation.alignment import align_paragraphs
from factory.evaluation.parallel_corpus import (
    load_parallel,
    parallel_chapter_texts,
    write_jsonl,
)

DEFAULT_CORPUS = Path("example")
SOURCE_NAME = "\u4fee\u771f\u56db\u4e07\u5e74_\u7b2c1-20\u7ae0.epub"
TARGET_NAME = "Forty Millenniums of Cultivation CH 1-20.epub"


def paragraph_units(text: str) -> list[str]:
    """Non-empty lines after V-11 paratext stripping (matches ``_stats``)."""
    return [line.strip() for line in text.split("\n") if line.strip()]


def _digit_tokens(text: str) -> list[str]:
    """ASCII digit runs used as cheap cross-script anchors."""
    return re.findall(r"[0-9]+", text)


def positional_pairs(n_source: int, n_target: int) -> list[tuple[int, int]]:
    """Index pairing: (i, i) for i < min(n_source, n_target)."""
    return [(i, i) for i in range(min(n_source, n_target))]


def monotonicity_violations(pairs: list[tuple[int, int]]) -> int:
    """Count pairs whose target position does not strictly increase."""
    violations = 0
    previous = -1
    for _source_index, target_index in pairs:
        if target_index <= previous:
            violations += 1
        previous = target_index
    return violations


def length_deviation(
    pairs: list[tuple[int, int]],
    source_lens: list[int],
    target_lens: list[int],
    ratio: float,
) -> list[float]:
    """Relative deviation from the global expected target length."""
    deviations: list[float] = []
    for source_index, target_index in pairs:
        expected = max(1.0, ratio * source_lens[source_index])
        deviations.append(abs(target_lens[target_index] - expected) / expected)
    return deviations


def _summarise(values: list[float]) -> dict[str, float]:
    if not values:
        return {"mean": math.nan, "median": math.nan, "p90": math.nan}
    ordered = sorted(values)
    p90_index = min(len(ordered) - 1, math.ceil(0.9 * len(ordered)) - 1)
    return {
        "mean": statistics.fmean(values),
        "median": statistics.median(values),
        "p90": ordered[p90_index],
    }


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def measure(
    source_path: Path,
    target_path: Path,
    *,
    target_language: str | None = None,
) -> dict[str, Any]:
    """Run both methods on the V-11 chapter pairs and return a JSON-ready summary."""
    chapters = parallel_chapter_texts(source_path, target_path, target_language=target_language)

    total_source_chars = 0
    total_target_chars = 0
    prepared: list[dict[str, Any]] = []
    for index, source_text, target_text, _language in chapters:
        sources = paragraph_units(source_text)
        targets = paragraph_units(target_text)
        total_source_chars += sum(len(text) for text in sources)
        total_target_chars += sum(len(text) for text in targets)
        prepared.append({"chapter": index, "sources": sources, "targets": targets})

    ratio = total_target_chars / total_source_chars if total_source_chars else 1.0

    positional_dev: list[float] = []
    monotone_dev: list[float] = []
    chapter_rows: list[dict[str, Any]] = []
    positional_time = 0.0
    monotone_time = 0.0
    positional_violations = 0
    monotone_violations = 0
    total_groups = 0
    non_11_groups = 0
    mismatch_chapters = 0
    matched_source_paragraphs = 0
    matched_target_paragraphs = 0
    positional_source = 0
    positional_target = 0
    monotone_source = 0
    monotone_target = 0
    disagreement = 0
    compared_sources = 0
    anchor_supported = 0
    anchor_positional_hits = 0
    anchor_monotone_hits = 0

    for row in prepared:
        sources: list[str] = row["sources"]
        targets: list[str] = row["targets"]
        n_source, n_target = len(sources), len(targets)
        matched_source_paragraphs += n_source
        matched_target_paragraphs += n_target
        if n_source != n_target:
            mismatch_chapters += 1
        source_lens = [max(1, len(text)) for text in sources]
        target_lens = [max(1, len(text)) for text in targets]

        started = time.perf_counter()
        positional = positional_pairs(n_source, n_target)
        positional_time += time.perf_counter() - started
        positional_source += len(positional)
        positional_target += len(positional)
        deviations = length_deviation(positional, source_lens, target_lens, ratio)
        positional_dev.extend(deviations)
        positional_violations += monotonicity_violations(positional)

        started = time.perf_counter()
        result = (
            align_paragraphs(
                [(f"c{row['chapter']}.p{i}", text) for i, text in enumerate(sources)],
                targets,
            )
            if sources
            else None
        )
        elapsed = time.perf_counter() - started
        monotone_time += elapsed

        groups = result.groups if result is not None else ()
        group_targets: list[tuple[int, int]] = []
        prefix = f"c{row['chapter']}.p"
        for group in groups:
            total_groups += 1
            if group.kind != "1-1":
                non_11_groups += 1
            monotone_source += len(group.source_ids)
            monotone_target += len(group.target_indices)
            group_targets.append((0, group.target_indices[0]))
            expected = max(1.0, ratio * len(group.source_text))
            monotone_dev.append(abs(len(group.target_text) - expected) / expected)
            for source_id in group.source_ids:
                source_index = int(source_id[len(prefix) :])
                compared_sources += 1
                if source_index not in group.target_indices:
                    disagreement += 1
            if group.kind == "1-1":
                source_index = int(group.source_ids[0][len(prefix) :])
                target_index = group.target_indices[0]
                tokens = set(_digit_tokens(group.source_text))
                if tokens and source_index < n_target:
                    anchor_supported += 1
                    if tokens & set(_digit_tokens(targets[source_index])):
                        anchor_positional_hits += 1
                    if tokens & set(_digit_tokens(targets[target_index])):
                        anchor_monotone_hits += 1
        monotone_violations += monotonicity_violations(group_targets)

        chapter_rows.append(
            {
                "chapter": row["chapter"],
                "source_paragraphs": n_source,
                "target_paragraphs": n_target,
                "count_delta": n_target - n_source,
                "positional_pairs": len(positional),
                "monotone_groups": len(groups),
                "kind_counts": dict(result.kind_counts) if result is not None else {},
                "align_ms": round(elapsed * 1000.0, 3),
            }
        )

    matched = len(chapters)

    return {
        "inputs": {
            "source": str(source_path),
            "target": str(target_path),
            "source_sha256": sha256_file(source_path),
            "target_sha256": sha256_file(target_path),
            "source_bytes": source_path.stat().st_size,
            "target_bytes": target_path.stat().st_size,
        },
        "corpus": {
            "matched_chapters": matched,
            "source_chapters": matched,
            "source_paragraphs": matched_source_paragraphs,
            "target_paragraphs": matched_target_paragraphs,
            "count_mismatch_chapters": mismatch_chapters,
            "global_target_source_ratio": ratio,
        },
        "positional": {
            "alignment_rate": positional_source / matched_source_paragraphs
            if matched_source_paragraphs
            else math.nan,
            "target_coverage": positional_target / matched_target_paragraphs
            if matched_target_paragraphs
            else math.nan,
            "monotonicity_violations": positional_violations,
            "length_deviation": _summarise(positional_dev),
            "cost_ms_per_chapter": 1000.0 * positional_time / matched if matched else math.nan,
        },
        "monotone": {
            "alignment_rate": monotone_source / matched_source_paragraphs
            if matched_source_paragraphs
            else math.nan,
            "target_coverage": monotone_target / matched_target_paragraphs
            if matched_target_paragraphs
            else math.nan,
            "monotonicity_violations": monotone_violations,
            "non_1_1_rate": non_11_groups / total_groups if total_groups else math.nan,
            "pairing_disagreement_rate": disagreement / compared_sources if compared_sources else math.nan,
            "numeric_anchor": {
                "supported_1_1_groups": anchor_supported,
                "positional_hit_rate": anchor_positional_hits / anchor_supported
                if anchor_supported
                else math.nan,
                "monotone_hit_rate": anchor_monotone_hits / anchor_supported
                if anchor_supported
                else math.nan,
            },
            "length_deviation": _summarise(monotone_dev),
            "cost_ms_per_chapter": 1000.0 * monotone_time / matched if matched else math.nan,
            "total_groups": total_groups,
            "non_1_1_groups": non_11_groups,
        },
        "chapters": chapter_rows,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--corpus-dir",
        type=Path,
        default=DEFAULT_CORPUS,
        help="directory holding the two V-11 EPUBs (default: example/)",
    )
    parser.add_argument("--source", type=Path, default=None)
    parser.add_argument("--target", type=Path, default=None)
    parser.add_argument("--target-language", default=None)
    parser.add_argument(
        "--v11-jsonl",
        type=Path,
        default=None,
        help="optional reconstructed V-11 chapter JSONL to write",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="optional JSON summary to write",
    )
    args = parser.parse_args(argv)

    source = args.source or args.corpus_dir / SOURCE_NAME
    target = args.target or args.corpus_dir / TARGET_NAME
    for path in (source, target):
        if not path.is_file():
            print(f"missing input: {path}", file=sys.stderr)
            return 2

    if args.v11_jsonl is not None:
        rows = load_parallel(source, target, target_language=args.target_language)
        count = write_jsonl(rows, args.v11_jsonl)
        print(f"v11-jsonl: {count} chapters -> {args.v11_jsonl}")

    summary = measure(source, target, target_language=args.target_language)
    rendered = json.dumps(summary, indent=2, ensure_ascii=True, allow_nan=True)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
