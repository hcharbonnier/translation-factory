"""Read-only analysis for the judge revalidation v9 (no LLM, no production write).

The module reads SQLite databases opened with ``mode=ro`` and emits bounded
metrics: per-pass success from provenance, judge/deterministic agreement,
per-pass stability, and length bias. It never prints story text: only segment
ids, categories, severities, counts, scores and hashes are kept.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

SAMPLE_SALT = "judge-revalidation-v9"
MAJOR_SEVERITIES = frozenset({"critical", "major"})
BLOCKING_SEVERITY = "blocking"


def connect_read_only(path: Path) -> sqlite3.Connection:
    """Open a SQLite database without any write capability."""
    resolved = path.resolve()
    uri = f"file:{resolved.as_posix()}?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def decode_checks(raw: Any) -> Any:
    """Decode the double-encoded JSON stored in ``qa_results.checks``."""
    value = raw
    for _ in range(2):
        if isinstance(value, str):
            value = json.loads(value)
        else:
            break
    return value


def _jsonable(value: Any) -> Any:
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def wilson_interval(
    successes: int,
    total: int,
    z: float = 1.959963984540054,
) -> tuple[float | None, float | None]:
    """Wilson score interval for a binomial proportion (95% by default)."""
    if total <= 0:
        return (None, None)
    if successes < 0 or successes > total:
        raise ValueError("successes must be between 0 and total")
    p = successes / total
    denominator = 1.0 + z * z / total
    center = (p + z * z / (2.0 * total)) / denominator
    half = z * math.sqrt(p * (1.0 - p) / total + z * z / (4.0 * total * total)) / denominator
    return (max(0.0, center - half), min(1.0, center + half))


def cohen_kappa(reference: Sequence[bool], prediction: Sequence[bool]) -> float | None:
    if not reference:
        return None
    n = len(reference)
    observed = sum(1 for r, p in zip(reference, prediction, strict=False) if r == p) / n
    ref_true = sum(reference) / n
    pred_true = sum(prediction) / n
    expected = ref_true * pred_true + (1.0 - ref_true) * (1.0 - pred_true)
    if expected >= 1.0:
        return None
    return (observed - expected) / (1.0 - expected)


def confusion(reference: Sequence[bool], prediction: Sequence[bool]) -> dict[str, Any]:
    tp = sum(1 for r, p in zip(reference, prediction, strict=False) if r and p)
    fp = sum(1 for r, p in zip(reference, prediction, strict=False) if not r and p)
    fn = sum(1 for r, p in zip(reference, prediction, strict=False) if r and not p)
    tn = sum(1 for r, p in zip(reference, prediction, strict=False) if not r and not p)
    return {
        "n": len(reference),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "sensitivity": _ratio(tp, tp + fn),
        "specificity": _ratio(tn, tn + fp),
        "ppv": _ratio(tp, tp + fp),
        "npv": _ratio(tn, tn + fn),
        "accuracy": _ratio(tp + tn, len(reference)),
        "kappa": cohen_kappa(reference, prediction),
    }


def rankdata(values: Sequence[float]) -> list[float]:
    """Average ranks with ties (1-based)."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    index = 0
    while index < len(order):
        end = index + 1
        while end < len(order) and values[order[end]] == values[order[index]]:
            end += 1
        average = (index + 1 + end) / 2.0
        for position in range(index, end):
            ranks[order[position]] = average
        index = end
    return ranks


def spearman(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    if len(xs) < 3 or len(xs) != len(ys):
        return None
    rx = rankdata(xs)
    ry = rankdata(ys)
    mx = _mean(rx)
    my = _mean(ry)
    if mx is None or my is None:
        return None
    numerator = sum((x - mx) * (y - my) for x, y in zip(rx, ry, strict=False))
    denominator = math.sqrt(sum((x - mx) ** 2 for x in rx) * sum((y - my) ** 2 for y in ry))
    return numerator / denominator if denominator else None


def point_biserial(flags: Sequence[bool], values: Sequence[float]) -> float | None:
    if len(flags) < 3 or len(flags) != len(values):
        return None
    ones = [v for f, v in zip(flags, values, strict=False) if f]
    zeros = [v for f, v in zip(flags, values, strict=False) if not f]
    if not ones or not zeros:
        return None
    mean_all = _mean(values)
    if mean_all is None:
        return None
    sd = math.sqrt(sum((v - mean_all) ** 2 for v in values) / len(values))
    if not sd:
        return None
    p = len(ones) / len(values)
    q = 1.0 - p
    return ( (_mean(ones) or 0.0) - (_mean(zeros) or 0.0) ) / sd * math.sqrt(p * q)


@dataclass(frozen=True)
class Window:
    work_id: str
    chapter_index: int
    context_hash: str | None
    segment_ids: tuple[str, ...]
    source_chars: int
    target_chars: int

    @property
    def key(self) -> str:
        return f"{self.work_id}:c{self.chapter_index:03d}"

    @property
    def ratio(self) -> float | None:
        return self.target_chars / self.source_chars if self.source_chars else None

    def as_dict(self) -> dict[str, Any]:
        return {
            "work_id": self.work_id,
            "chapter_index": self.chapter_index,
            "context_hash": self.context_hash,
            "segment_count": len(self.segment_ids),
            "source_chars": self.source_chars,
            "target_chars": self.target_chars,
            "ratio": self.ratio,
        }


def _latest_final_translations(connection: sqlite3.Connection) -> dict[str, sqlite3.Row]:
    rows = connection.execute(
        """
        select t.id, t.segment_id, t.texte, t.context_hash, t.status, t.model, t.attempt,
               s.chapter_id, s.source_text, c."index" as chapter_index, w.id as work_id
        from translations t
        join segments s on s.id = t.segment_id
        join chapters c on c.id = s.chapter_id
        join works w on w.id = c.work_id
        where t.status in ('accepted', 'flagged')
        order by w.id, c."index", s."index", t.attempt
        """
    ).fetchall()
    latest: dict[str, sqlite3.Row] = {}
    for row in rows:
        latest[row["segment_id"]] = row
    return latest


def load_windows(connection: sqlite3.Connection) -> list[Window]:
    latest = _latest_final_translations(connection)
    grouped: dict[tuple[str, int, str | None], list[sqlite3.Row]] = defaultdict(list)
    for row in latest.values():
        grouped[(row["work_id"], int(row["chapter_index"]), row["context_hash"])].append(row)
    windows: list[Window] = []
    for (work_id, chapter_index, context_hash), rows in sorted(grouped.items()):
        segment_ids = tuple(sorted(row["segment_id"] for row in rows))
        source_chars = sum(len(row["source_text"] or "") for row in rows)
        target_chars = sum(len(row["texte"] or "") for row in rows)
        windows.append(
            Window(
                work_id=work_id,
                chapter_index=chapter_index,
                context_hash=context_hash,
                segment_ids=segment_ids,
                source_chars=source_chars,
                target_chars=target_chars,
            )
        )
    return windows


def select_sample(connection: sqlite3.Connection) -> list[Window]:
    """Frozen sample: 9 wpilot chapters by hash rank plus all wwitness chapters."""
    windows = load_windows(connection)
    by_work: dict[str, list[Window]] = defaultdict(list)
    for window in windows:
        by_work[window.work_id].append(window)
    wpilot = sorted(
        by_work.get("wpilot", []),
        key=lambda w: hashlib.sha256(f"{SAMPLE_SALT}|wpilot|{w.chapter_index}".encode()).hexdigest(),
    )
    selected = wpilot[:9] + sorted(by_work.get("wwitness", []), key=lambda w: w.chapter_index)
    return sorted(selected, key=lambda w: (w.work_id, w.chapter_index))


def load_qa(connection: sqlite3.Connection) -> list[sqlite3.Row]:
    return connection.execute(
        """
        select q.id, q.translation_id, q.kind, q.checks, q.score, q.score_version,
               q.verdict, q.judge_model, q.created_at, q.threshold_set,
               t.status as translation_status
        from qa_results q
        join translations t on t.id = q.translation_id
        order by q.id
        """
    ).fetchall()


def latest_by_translation(rows: Iterable[sqlite3.Row]) -> dict[tuple[int, str], sqlite3.Row]:
    latest: dict[tuple[int, str], sqlite3.Row] = {}
    for row in rows:
        key = (int(row["translation_id"]), str(row["kind"]))
        current = latest.get(key)
        if current is None or int(row["id"]) > int(current["id"]):
            latest[key] = row
    return latest


def _passes(checks: Any) -> list[Mapping[str, Any]]:
    if not isinstance(checks, dict):
        return []
    passes = checks.get("passes")
    if not isinstance(passes, list):
        return []
    return [p for p in passes if isinstance(p, Mapping)]


def _issue_keys(pass_row: Mapping[str, Any]) -> set[tuple[str, str, str]]:
    keys = pass_row.get("issue_keys")
    if not isinstance(keys, list):
        return set()
    result: set[tuple[str, str, str]] = set()
    for key in keys:
        if isinstance(key, (list, tuple)) and len(key) == 3:
            result.add((str(key[0]), str(key[1]), str(key[2])))
    return result


def _pass_batch_key(pass_row: Mapping[str, Any]) -> tuple[str, int] | None:
    batch_index = pass_row.get("batch_index")
    if not isinstance(batch_index, (int, float)):
        return None
    return (str(pass_row.get("batching_key") or ""), int(batch_index))


def per_pass_stats(rows: Sequence[sqlite3.Row]) -> dict[str, Any]:
    passes_total = 0
    passes_empty = 0
    passes_with_issue = 0
    passes_dropped = 0
    confidences: list[float] = []
    batch_passes: dict[tuple[int, str, int], int] = defaultdict(int)
    qa_rows_total = 0
    qa_rows_3of3 = 0
    for row in rows:
        if row["kind"] != "judge":
            continue
        qa_rows_total += 1
        checks = decode_checks(row["checks"])
        window_passes = _passes(checks)
        for pass_row in window_passes:
            passes_total += 1
            confidence = pass_row.get("confidence")
            issue_count = pass_row.get("issue_count")
            if isinstance(confidence, (int, float)):
                confidences.append(float(confidence))
            if isinstance(issue_count, (int, float)) and int(issue_count) > 0:
                passes_with_issue += 1
            if (
                isinstance(issue_count, (int, float))
                and int(issue_count) == 0
                and isinstance(confidence, (int, float))
                and float(confidence) <= 0.0
            ):
                passes_empty += 1
            dropped = pass_row.get("dropped_issues")
            if isinstance(dropped, (int, float)) and int(dropped) > 0:
                passes_dropped += 1
            batch_key = _pass_batch_key(pass_row)
            if batch_key is not None:
                batch_passes[(int(row["translation_id"]), batch_key[0], batch_key[1])] += 1
        if window_passes:
            by_batch: dict[tuple[str, int], int] = defaultdict(int)
            for pass_row in window_passes:
                batch_key = _pass_batch_key(pass_row)
                if batch_key is not None:
                    by_batch[batch_key] += 1
            if by_batch and all(count >= 3 for count in by_batch.values()):
                qa_rows_3of3 += 1
    batches_3of3 = sum(1 for count in batch_passes.values() if count >= 3)
    return {
        "qa_rows_total": qa_rows_total,
        "qa_rows_3of3": qa_rows_3of3,
        "qa_rows_3of3_rate": _ratio(qa_rows_3of3, qa_rows_total),
        "qa_rows_3of3_rate_ci": wilson_interval(qa_rows_3of3, qa_rows_total),
        "passes_total": passes_total,
        "passes_empty": passes_empty,
        "passes_empty_rate": _ratio(passes_empty, passes_total),
        "passes_empty_rate_ci": wilson_interval(passes_empty, passes_total),
        "passes_with_issue": passes_with_issue,
        "passes_dropped": passes_dropped,
        "mean_confidence": _mean(confidences),
        "min_confidence": min(confidences) if confidences else None,
        "batches_total": len(batch_passes),
        "batches_3of3": batches_3of3,
        "batches_3of3_rate": _ratio(batches_3of3, len(batch_passes)),
        "batches_3of3_rate_ci": wilson_interval(batches_3of3, len(batch_passes)),
    }


def llm_call_stats(connection: sqlite3.Connection) -> dict[str, Any]:
    rows = connection.execute(
        """
        select role, model, status, count(*) as n, sum(coalesce(cost_usd, 0.0)) as cost
        from llm_calls
        group by role, model, status
        order by role, model, status
        """
    ).fetchall()
    judge = [row for row in rows if row["role"] == "judge"]
    by_model: dict[str, dict[str, Any]] = {}
    for row in judge:
        model = str(row["model"])
        entry = by_model.setdefault(model, {"ok": 0, "error": 0, "canceled": 0, "other": 0, "cost": 0.0})
        status = str(row["status"])
        entry[status if status in ("ok", "error", "canceled") else "other"] += int(row["n"])
        entry["cost"] += float(row["cost"] or 0.0)
    total_ok = sum(entry["ok"] for entry in by_model.values())
    total_error = sum(entry["error"] for entry in by_model.values())
    return {
        "judge_by_model": by_model,
        "judge_total_ok": total_ok,
        "judge_total_error": total_error,
        "judge_success_rate": _ratio(total_ok, total_ok + total_error),
        "judge_success_rate_ci": wilson_interval(total_ok, total_ok + total_error),
        "all_calls": [dict(row) for row in rows],
    }


def _deterministic_segments(checks: Any, *, blocking_only: bool = True) -> set[str]:
    if not isinstance(checks, list):
        return set()
    result: set[str] = set()
    for check in checks:
        if not isinstance(check, Mapping):
            continue
        if check.get("passed") is not False:
            continue
        if blocking_only and check.get("severity") != BLOCKING_SEVERITY:
            continue
        for segment_id in check.get("segment_ids") or []:
            result.add(str(segment_id))
    return result


def _judge_segments(checks: Any, *, major_only: bool = False) -> set[str]:
    if not isinstance(checks, dict):
        return set()
    result: set[str] = set()
    for issue in checks.get("issues") or []:
        if not isinstance(issue, Mapping):
            continue
        if major_only and str(issue.get("severity")) not in MAJOR_SEVERITIES:
            continue
        segment_id = issue.get("segment_id")
        if segment_id:
            result.add(str(segment_id))
    return result


def _aggregate_verdict(verdicts: Sequence[str]) -> str:
    if any(verdict == "repair" for verdict in verdicts):
        return "repair"
    if any(verdict == "flagged" for verdict in verdicts):
        return "flagged"
    return "accepted"


def _chapter_id(window: Window) -> str:
    return f"{window.work_id}.c{window.chapter_index:04d}"


def chapter_pairs(connection: sqlite3.Connection, windows: Sequence[Window]) -> list[dict[str, Any]]:
    """Aggregate the historical QA rows of each chapter into one window pair."""
    pairs: list[dict[str, Any]] = []
    for window in windows:
        rows = connection.execute(
            """
            select q.kind, q.checks, q.score, q.verdict, q.judge_model
            from qa_results q
            join translations t on t.id = q.translation_id
            join segments s on s.id = t.segment_id
            where s.chapter_id = ? and q.kind in ('deterministic', 'judge')
              and t.status in ('accepted', 'flagged')
            order by q.id
            """,
            (_chapter_id(window),),
        ).fetchall()
        deterministic = [row for row in rows if row["kind"] == "deterministic"]
        judge = [row for row in rows if row["kind"] == "judge"]
        if not deterministic or not judge:
            continue
        deterministic_checks: list[Any] = []
        for row in deterministic:
            checks = decode_checks(row["checks"])
            if isinstance(checks, list):
                deterministic_checks.extend(checks)
        judge_issues: list[Any] = []
        judge_passes: list[Any] = []
        for row in judge:
            checks = decode_checks(row["checks"])
            if isinstance(checks, dict):
                judge_issues.extend(checks.get("issues") or [])
                judge_passes.extend(checks.get("passes") or [])
        scores = [float(row["score"]) for row in judge if row["score"] is not None]
        pairs.append(
            {
                "translation_id": None,
                "window_key": window.key,
                "deterministic_verdict": _aggregate_verdict([str(row["verdict"]) for row in deterministic]),
                "judge_verdict": _aggregate_verdict([str(row["verdict"]) for row in judge]),
                "judge_score": _mean(scores),
                "judge_model": str(judge[-1]["judge_model"] or ""),
                "deterministic_checks": deterministic_checks,
                "judge_checks": {"issues": judge_issues, "passes": judge_passes},
            }
        )
    return pairs


def window_pairs(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = [
        row
        for row in load_qa(connection)
        if str(row["translation_status"]) in ("accepted", "flagged")
    ]
    latest = latest_by_translation(rows)
    translation_ids = sorted({key[0] for key in latest})
    pairs: list[dict[str, Any]] = []
    for translation_id in translation_ids:
        det = latest.get((translation_id, "deterministic"))
        judge = latest.get((translation_id, "judge"))
        if det is None or judge is None:
            continue
        pairs.append(
            {
                "translation_id": translation_id,
                "deterministic_verdict": str(det["verdict"]),
                "judge_verdict": str(judge["verdict"]),
                "judge_score": float(judge["score"]) if judge["score"] is not None else None,
                "judge_model": str(judge["judge_model"] or ""),
                "deterministic_checks": decode_checks(det["checks"]),
                "judge_checks": decode_checks(judge["checks"]),
            }
        )
    return pairs


def pair_metrics(pairs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    reference = [str(pair["deterministic_verdict"]) == "repair" for pair in pairs]
    prediction = [str(pair["judge_verdict"]) == "repair" for pair in pairs]
    return confusion(reference, prediction)


def segment_metrics(pairs: Sequence[Mapping[str, Any]], segment_universe: Iterable[str]) -> dict[str, Any]:
    universe = set(segment_universe)
    det_all: set[str] = set()
    judge_all: set[str] = set()
    judge_major: set[str] = set()
    for pair in pairs:
        det_all |= _deterministic_segments(pair["deterministic_checks"], blocking_only=True)
        judge_all |= _judge_segments(pair["judge_checks"], major_only=False)
        judge_major |= _judge_segments(pair["judge_checks"], major_only=True)
    universe |= det_all | judge_all | judge_major

    def prf(predicted: set[str]) -> dict[str, Any]:
        tp = len(predicted & det_all)
        fp = len(predicted - det_all)
        fn = len(det_all - predicted)
        return {
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "tn": len(universe - det_all - predicted),
            "precision": _ratio(tp, tp + fp),
            "precision_ci": wilson_interval(tp, tp + fp),
            "recall": _ratio(tp, tp + fn),
            "recall_ci": wilson_interval(tp, tp + fn),
            "f1": _ratio(2 * tp, 2 * tp + fp + fn),
        }

    return {
        "deterministic_blocking_segments": len(det_all),
        "judge_issue_segments": len(judge_all),
        "judge_major_segments": len(judge_major),
        "all_issues": prf(judge_all),
        "major_issues": prf(judge_major),
    }


def stability(rows: Sequence[sqlite3.Row]) -> dict[str, Any]:
    batches_total = 0
    batches_unanimous_major = 0
    ranges: list[int] = []
    jaccards: list[float] = []
    for row in rows:
        if row["kind"] != "judge":
            continue
        checks = decode_checks(row["checks"])
        by_batch: dict[tuple[str, int], list[Mapping[str, Any]]] = defaultdict(list)
        for pass_row in _passes(checks):
            batch_key = _pass_batch_key(pass_row)
            if batch_key is not None:
                by_batch[batch_key].append(pass_row)
        for passes in by_batch.values():
            if len(passes) < 2:
                continue
            batches_total += 1
            major_flags = []
            counts = []
            key_sets = []
            for pass_row in passes:
                keys = _issue_keys(pass_row)
                key_sets.append(keys)
                major_flags.append(any(severity in MAJOR_SEVERITIES for _, _, severity in keys))
                issue_count = pass_row.get("issue_count")
                if isinstance(issue_count, (int, float)):
                    counts.append(int(issue_count))
            if all(flag == major_flags[0] for flag in major_flags):
                batches_unanimous_major += 1
            if counts:
                ranges.append(max(counts) - min(counts))
            pair_jaccards: list[float] = []
            for i in range(len(key_sets)):
                for j in range(i + 1, len(key_sets)):
                    union = key_sets[i] | key_sets[j]
                    pair_jaccards.append(len(key_sets[i] & key_sets[j]) / len(union) if union else 1.0)
            if pair_jaccards:
                jaccards.append(sum(pair_jaccards) / len(pair_jaccards))
    return {
        "batches": batches_total,
        "batches_unanimous_major": batches_unanimous_major,
        "unanimous_major_rate": _ratio(batches_unanimous_major, batches_total),
        "unanimous_major_rate_ci": wilson_interval(batches_unanimous_major, batches_total),
        "issue_count_range_le_2_rate": _ratio(sum(1 for r in ranges if r <= 2), len(ranges)),
        "mean_issue_count_range": _mean([float(r) for r in ranges]),
        "mean_pairwise_jaccard": _mean(jaccards),
    }


def length_bias(pairs: Sequence[Mapping[str, Any]], windows: Sequence[Window]) -> dict[str, Any]:
    segments_by_window = {window.key: window.segment_ids for window in windows}
    ratio_by_segment: dict[str, float] = {}
    for window in windows:
        for segment_id in window.segment_ids:
            ratio_by_segment[segment_id] = window.ratio or 0.0
    flags: list[bool] = []
    values: list[float] = []
    for pair in pairs:
        window_key = pair.get("window_key")
        if window_key is None:
            continue
        major_segments = _judge_segments(pair["judge_checks"], major_only=True)
        for segment_id in segments_by_window.get(str(window_key), ()):
            flags.append(segment_id in major_segments)
            values.append(ratio_by_segment[segment_id])
    return {
        "segment_n": len(flags),
        "segment_major_rate": _ratio(sum(1 for f in flags if f), len(flags)),
        "segment_point_biserial": point_biserial(flags, values),
    }


def pair_window_keys(
    connection: sqlite3.Connection, pairs: Sequence[Mapping[str, Any]]
) -> dict[int, tuple[str, int]]:
    """Map each anchor translation id to its (work, chapter) window key."""
    result: dict[int, tuple[str, int]] = {}
    for pair in pairs:
        translation_id = pair.get("translation_id")
        if translation_id is None:
            continue
        row = connection.execute(
            """
            select w.id as work_id, c."index" as chapter_index
            from translations t
            join segments s on s.id = t.segment_id
            join chapters c on c.id = s.chapter_id
            join works w on w.id = c.work_id
            where t.id = ?
            """,
            (translation_id,),
        ).fetchone()
        if row is not None:
            result[int(translation_id)] = (str(row["work_id"]), int(row["chapter_index"]))
    return result


def window_score_pairs(
    connection: sqlite3.Connection, pairs: Sequence[Mapping[str, Any]], windows: Sequence[Window]
) -> tuple[list[float], list[float]]:
    """Align judge scores to windows by explicit window key or anchor chapter."""
    ratios = {window.key: window.ratio for window in windows}
    keys = pair_window_keys(connection, pairs)
    scores: list[float] = []
    matched: list[float] = []
    for pair in pairs:
        score = pair.get("judge_score")
        window_key = pair.get("window_key")
        if window_key is None and pair.get("translation_id") is not None:
            key = keys.get(int(pair["translation_id"]))
            if key is not None:
                window_key = f"{key[0]}:c{key[1]:03d}"
        if not isinstance(score, (int, float)) or window_key is None:
            continue
        ratio = ratios.get(str(window_key))
        if ratio is None:
            continue
        scores.append(float(score))
        matched.append(float(ratio))
    return scores, matched


def provenance_report(path: Path) -> dict[str, Any]:
    connection = connect_read_only(path)
    try:
        sample = select_sample(connection)
        rows = load_qa(connection)
        all_pairs = window_pairs(connection)
        sample_pairs = chapter_pairs(connection, sample)
        sample_translation_ids = {
            int(row["translation_id"])
            for row in connection.execute(
                "select q.translation_id from qa_results q join translations t on t.id = q.translation_id "
                "join segments s on s.id = t.segment_id where s.chapter_id in ("
                + ",".join("?" for _ in sample)
                + ") and q.kind = 'judge' and t.status in ('accepted', 'flagged')",
                tuple(_chapter_id(window) for window in sample),
            ).fetchall()
        }
        sample_rows = [
            row
            for row in rows
            if row["kind"] == "judge" and int(row["translation_id"]) in sample_translation_ids
        ]
        segment_universe = {segment_id for window in sample for segment_id in window.segment_ids}
        scores, ratios = window_score_pairs(connection, sample_pairs, sample)
        return cast(
            dict[str, Any],
            _jsonable(
                {
                    "db": str(path),
                    "sample": [window.as_dict() for window in sample],
                    "sample_segments": sum(len(window.segment_ids) for window in sample),
                    "per_pass": per_pass_stats(rows),
                    "sample_per_pass": per_pass_stats(sample_rows),
                    "llm_calls": llm_call_stats(connection),
                    "window_pairs_total": len(all_pairs),
                    "sample_window_pairs": len(sample_pairs),
                    "sample_pair_metrics": pair_metrics(sample_pairs),
                    "sample_segment_metrics": segment_metrics(sample_pairs, segment_universe),
                    "stability": stability(sample_rows),
                    "length_bias": {
                        "window_spearman": spearman(scores, ratios),
                        "window_n": min(len(scores), len(ratios)),
                        **length_bias(sample_pairs, sample),
                    },
                }
            ),
        )
    finally:
        connection.close()


def sample_judge_rows(connection: sqlite3.Connection, windows: Sequence[Window]) -> list[sqlite3.Row]:
    chapter_ids = tuple(_chapter_id(window) for window in windows)
    if not chapter_ids:
        return []
    placeholders = ",".join("?" for _ in chapter_ids)
    return connection.execute(
        "select q.* from qa_results q "
        "join translations t on t.id = q.translation_id "
        "join segments s on s.id = t.segment_id "
        f"where s.chapter_id in ({placeholders}) and q.kind = 'judge' "
        "and t.status in ('accepted', 'flagged') "
        "order by q.id",
        chapter_ids,
    ).fetchall()


def compare_report(before: Path, after: Path) -> dict[str, Any]:
    before_connection = connect_read_only(before)
    after_connection = connect_read_only(after)
    try:
        sample = select_sample(before_connection)
        segment_universe = {segment_id for window in sample for segment_id in window.segment_ids}
        before_pairs = chapter_pairs(before_connection, sample)
        after_pairs = chapter_pairs(after_connection, sample)
        before_sample_rows = sample_judge_rows(before_connection, sample)
        after_sample_rows = sample_judge_rows(after_connection, sample)
        before_scores, before_ratios = window_score_pairs(before_connection, before_pairs, sample)
        after_scores, after_ratios = window_score_pairs(after_connection, after_pairs, sample)
        verdict_changes = []
        before_by_key = {str(pair["window_key"]): pair for pair in before_pairs}
        after_by_key = {str(pair["window_key"]): pair for pair in after_pairs}
        for window_key in sorted(set(before_by_key) & set(after_by_key)):
            before_pair = before_by_key[window_key]
            after_pair = after_by_key[window_key]
            verdict_changes.append(
                {
                    "window_key": window_key,
                    "before_deterministic": before_pair["deterministic_verdict"],
                    "before_judge": before_pair["judge_verdict"],
                    "after_deterministic": after_pair["deterministic_verdict"],
                    "after_judge": after_pair["judge_verdict"],
                    "changed": before_pair["judge_verdict"] != after_pair["judge_verdict"],
                }
            )
        return cast(
            dict[str, Any],
            _jsonable(
                {
                    "before": str(before),
                    "after": str(after),
                    "sample": [window.as_dict() for window in sample],
                    "sample_segments": sum(len(window.segment_ids) for window in sample),
                    "before_per_pass": per_pass_stats(before_sample_rows),
                    "after_per_pass": per_pass_stats(after_sample_rows),
                    "before_llm_calls": llm_call_stats(before_connection),
                    "after_llm_calls": llm_call_stats(after_connection),
                    "before_pair_metrics": pair_metrics(before_pairs),
                    "after_pair_metrics": pair_metrics(after_pairs),
                    "before_segment_metrics": segment_metrics(before_pairs, segment_universe),
                    "after_segment_metrics": segment_metrics(after_pairs, segment_universe),
                    "before_stability": stability(before_sample_rows),
                    "after_stability": stability(after_sample_rows),
                    "before_length_bias": {
                        "window_spearman": spearman(before_scores, before_ratios),
                        "window_n": min(len(before_scores), len(before_ratios)),
                        **length_bias(before_pairs, sample),
                    },
                    "after_length_bias": {
                        "window_spearman": spearman(after_scores, after_ratios),
                        "window_n": min(len(after_scores), len(after_ratios)),
                        **length_bias(after_pairs, sample),
                    },
                    "verdict_changes": verdict_changes,
                }
            ),
        )
    finally:
        before_connection.close()
        after_connection.close()


def _write(path: Path, data: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only judge revalidation v9 analysis")
    sub = parser.add_subparsers(dest="command", required=True)
    provenance = sub.add_parser("provenance", help="per-pass provenance and sample metrics")
    provenance.add_argument("--db", type=Path, required=True)
    provenance.add_argument("--out", type=Path, required=True)
    compare = sub.add_parser("compare", help="compare a before/after database on the frozen sample")
    compare.add_argument("--before", type=Path, required=True)
    compare.add_argument("--after", type=Path, required=True)
    compare.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "provenance":
        _write(args.out, provenance_report(args.db))
    else:
        _write(args.out, compare_report(args.before, args.after))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
