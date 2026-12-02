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
    back to 1-1 pairs. Total cover of both sides is guaranteed by construction
    whenever both sides are non-empty.

Metric definitions (pre-registered before the run, see the decision report):

- ``alignment_rate``: source paragraphs with a target partner / total source
  paragraphs.
- ``target_coverage``: target paragraphs with a source partner / total target
  paragraphs.
- ``monotonicity_violations``: adjacent groups whose first target index does
  not strictly increase. Counted per chapter (a global counter would count one
  false violation per chapter boundary). 0 expected for both methods.
- ``non_1_1_rate``: monotone groups whose kind is not ``1-1`` / groups.
- ``pairing_disagreement_rate``: source paragraphs whose positional partner
  (target index equal to the source index) is not inside any target span the
  monotone aligner assigns to that source. Only sources that have a positional
  partner are compared. It measures how often the two methods actually
  disagree, not which one is right.
- ``numeric_anchor``: independent no-LLM check on 1-1 groups whose source
  paragraph contains ASCII digit tokens. It counts how often the positional
  target paragraph and the aligner target paragraph contain at least one of
  those tokens. Restricted to 1-1 groups so both sides compare one paragraph;
  numbers are only a partial anchor (they may be spelled out in the target).
- ``length_deviation_*``: per pair, ``|target_chars - ratio * source_chars| /
  (ratio * source_chars)`` with one fixed global ``ratio`` (target/source
  characters over all matched chapters), so positional and aligner are scored
  on the same scale. It is a plausibility proxy, not ground truth.
- ``cost_ms_per_chapter``: wall time of the method itself, summarised over
  chapters. Positional pairing is O(1) bookkeeping; the monotone DP is timed
  per chapter.

Empty chapters are handled without crashing: an empty source side yields no
groups, an empty target side yields no pair, and the chapter is recorded with
its zero coverage instead of aborting the run.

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
from factory.ingestion.parser import parse_epub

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
    """Count pairs whose first target index does not strictly increase."""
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


def compare_chapter(
    chapter: int,
    sources: list[str],
    targets: list[str],
    ratio: float,
) -> dict[str, Any]:
    """Compare both pairing methods on one chapter, without crashing on empties.

    The returned ``positional`` and ``monotone`` blocks carry raw per-chapter
    counts and deviation lists; :func:`measure` aggregates them over chapters.
    """
    n_source, n_target = len(sources), len(targets)
    source_lens = [max(1, len(text)) for text in sources]
    target_lens = [max(1, len(text)) for text in targets]

    started = time.perf_counter()
    positional = positional_pairs(n_source, n_target)
    positional_ms = 1000.0 * (time.perf_counter() - started)
    positional_dev = length_deviation(positional, source_lens, target_lens, ratio)

    started = time.perf_counter()
    if n_source and n_target:
        result = align_paragraphs(
            [(f"c{chapter}.p{i}", text) for i, text in enumerate(sources)],
            targets,
        )
    else:
        result = None
    align_ms = 1000.0 * (time.perf_counter() - started)
    groups = result.groups if result is not None else ()

    monotone_dev: list[float] = []
    group_targets: list[tuple[int, int]] = []
    monotone_source = 0
    monotone_target = 0
    non_11_groups = 0
    disagreement = 0
    compared_sources = 0
    anchor_supported = 0
    anchor_positional_hits = 0
    anchor_monotone_hits = 0

    prefix = f"c{chapter}.p"
    for group in groups:
        if group.kind != "1-1":
            non_11_groups += 1
        monotone_source += len(group.source_ids)
        monotone_target += len(group.target_indices)
        group_targets.append((0, group.target_indices[0]))
        expected = max(1.0, ratio * len(group.source_text))
        monotone_dev.append(abs(len(group.target_text) - expected) / expected)

        for source_id in group.source_ids:
            source_index = int(source_id[len(prefix) :])
            if source_index >= n_target:
                continue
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

    return {
        "chapter": chapter,
        "source_paragraphs": n_source,
        "target_paragraphs": n_target,
        "count_delta": n_target - n_source,
        "kind_counts": dict(result.kind_counts) if result is not None else {},
        "positional": {
            "source_aligned": len(positional),
            "target_aligned": len(positional),
            "violations": monotonicity_violations(positional),
            "deviations": positional_dev,
            "cost_ms": positional_ms,
        },
        "monotone": {
            "source_aligned": monotone_source,
            "target_aligned": monotone_target,
            "violations": monotonicity_violations(group_targets),
            "non_1_1_groups": non_11_groups,
            "groups": len(groups),
            "deviations": monotone_dev,
            "disagreement": disagreement,
            "compared_sources": compared_sources,
            "anchor_supported": anchor_supported,
            "anchor_positional_hits": anchor_positional_hits,
            "anchor_monotone_hits": anchor_monotone_hits,
            "cost_ms": align_ms,
        },
    }


def _ratio(values: list[float]) -> float:
    return values[0] / values[1] if values[1] else math.nan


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

    chapter_rows: list[dict[str, Any]] = []
    for row in prepared:
        chapter_rows.append(compare_chapter(row["chapter"], row["sources"], row["targets"], ratio))

    source_total = len(parse_epub(str(source_path)).chapters)
    target_total = len(parse_epub(str(target_path), language=target_language).chapters)
    matched = len(chapter_rows)

    source_paragraphs = sum(row["source_paragraphs"] for row in chapter_rows)
    target_paragraphs = sum(row["target_paragraphs"] for row in chapter_rows)
    mismatch_chapters = sum(1 for row in chapter_rows if row["count_delta"] != 0)

    positional_source = sum(row["positional"]["source_aligned"] for row in chapter_rows)
    positional_target = sum(row["positional"]["target_aligned"] for row in chapter_rows)
    monotone_source = sum(row["monotone"]["source_aligned"] for row in chapter_rows)
    monotone_target = sum(row["monotone"]["target_aligned"] for row in chapter_rows)
    total_groups = sum(row["monotone"]["groups"] for row in chapter_rows)
    non_11_groups = sum(row["monotone"]["non_1_1_groups"] for row in chapter_rows)
    disagreements = sum(row["monotone"]["disagreement"] for row in chapter_rows)
    compared_sources = sum(row["monotone"]["compared_sources"] for row in chapter_rows)
    anchor_supported = sum(row["monotone"]["anchor_supported"] for row in chapter_rows)
    anchor_positional = sum(row["monotone"]["anchor_positional_hits"] for row in chapter_rows)
    anchor_monotone = sum(row["monotone"]["anchor_monotone_hits"] for row in chapter_rows)

    positional_dev = [value for row in chapter_rows for value in row["positional"]["deviations"]]
    monotone_dev = [value for row in chapter_rows for value in row["monotone"]["deviations"]]
    positional_cost = [row["positional"]["cost_ms"] for row in chapter_rows]
    monotone_cost = [row["monotone"]["cost_ms"] for row in chapter_rows]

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
            "source_chapters": source_total,
            "target_chapters": target_total,
            "matched_chapters": matched,
            "match_rate": _ratio([matched, source_total]),
            "source_paragraphs": source_paragraphs,
            "target_paragraphs": target_paragraphs,
            "count_mismatch_chapters": mismatch_chapters,
            "global_target_source_ratio": ratio,
        },
        "positional": {
            "alignment_rate": _ratio([positional_source, source_paragraphs]),
            "target_coverage": _ratio([positional_target, target_paragraphs]),
            "monotonicity_violations": sum(row["positional"]["violations"] for row in chapter_rows),
            "length_deviation": _summarise(positional_dev),
            "cost_ms_per_chapter": _summarise(positional_cost),
            "total_pairs": positional_source,
        },
        "monotone": {
            "alignment_rate": _ratio([monotone_source, source_paragraphs]),
            "target_coverage": _ratio([monotone_target, target_paragraphs]),
            "monotonicity_violations": sum(row["monotone"]["violations"] for row in chapter_rows),
            "non_1_1_rate": _ratio([non_11_groups, total_groups]),
            "pairing_disagreement_rate": _ratio([disagreements, compared_sources]),
            "numeric_anchor": {
                "supported_1_1_groups": anchor_supported,
                "positional_hit_rate": _ratio([anchor_positional, anchor_supported]),
                "monotone_hit_rate": _ratio([anchor_monotone, anchor_supported]),
            },
            "length_deviation": _summarise(monotone_dev),
            "cost_ms_per_chapter": _summarise(monotone_cost),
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
