"""Read-only sample extraction for the QE-1 feasibility prototype.

The sample is built from a SQLite database that already contains translated
segments and QA rows. The extractor never writes to the database: the
connection is opened in SQLite read-only mode and ``PRAGMA query_only`` is set.

Labels are *proxy* labels, not human annotations:

- deterministic findings: failed deterministic checks whose details or
  ``segment_ids`` name the segment;
- judge findings: issues emitted by the existing LLM judge for the segment.

The window-level ``names`` check is kept as a separate flag because it often
covers a whole window and would otherwise dominate any correlation.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

SID_RE = re.compile(r"[A-Za-z0-9_\-]+\.c\d+\.p\d+")
SEVERITY_RANK = {"none": 0, "minor": 1, "major": 2, "critical": 3}
SEVERITY_BY_RANK = {rank: name for name, rank in SEVERITY_RANK.items()}

SampleStrategy = Literal["stratified", "rank"]


@dataclass(frozen=True)
class SampleSegment:
    """One translated segment with its proxy labels."""

    segment_id: str
    window_id: int
    chapter_id: str
    segment_type: str
    source: str
    target: str
    det_flags: tuple[str, ...]
    det_flag_count: int
    det_nonname_count: int
    judge_issues: tuple[dict[str, str], ...]
    judge_issue_count: int
    judge_max_severity: str
    translation_id: int
    model: str
    prompt_version: str | None
    attempt: int
    created_at: str
    source_chars: int
    target_chars: int
    length_ratio: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "segment_id": self.segment_id,
            "window_id": self.window_id,
            "chapter_id": self.chapter_id,
            "segment_type": self.segment_type,
            "source": self.source,
            "target": self.target,
            "det_flags": list(self.det_flags),
            "det_flag_count": self.det_flag_count,
            "det_nonname_count": self.det_nonname_count,
            "judge_issues": list(self.judge_issues),
            "judge_issue_count": self.judge_issue_count,
            "judge_max_severity": self.judge_max_severity,
            "translation_id": self.translation_id,
            "model": self.model,
            "prompt_version": self.prompt_version,
            "attempt": self.attempt,
            "created_at": self.created_at,
            "source_chars": self.source_chars,
            "target_chars": self.target_chars,
            "length_ratio": self.length_ratio,
        }


def decode_payload(raw: Any) -> Any:
    """Decode a QA payload, tolerating JSON strings and double encoding."""
    value: Any = raw
    for _ in range(4):
        if not isinstance(value, str):
            return value
        try:
            value = json.loads(value)
        except (json.JSONDecodeError, TypeError):
            return value
    return value


def _as_mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _open_read_only(db_path: Path) -> sqlite3.Connection:
    uri = f"file:{db_path.as_posix()}?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    return connection


def _window_segment_ids(judge_payload: dict[str, Any], det_checks: list[Any]) -> set[str]:
    segment_ids: set[str] = set()
    for pass_payload in _as_list(judge_payload.get("passes")):
        for segment_id in _as_list(_as_mapping(pass_payload).get("segment_ids")):
            segment_ids.add(str(segment_id))
    for issue in _as_list(judge_payload.get("issues")):
        segment_id = _as_mapping(issue).get("segment_id")
        if segment_id:
            segment_ids.add(str(segment_id))
    if segment_ids:
        return segment_ids
    for check in det_checks:
        check_map = _as_mapping(check)
        for segment_id in _as_list(check_map.get("segment_ids")):
            segment_ids.add(str(segment_id))
        details = check_map.get("details")
        if isinstance(details, str):
            segment_ids.update(SID_RE.findall(details))
    return segment_ids


def _det_flags_by_segment(
    det_checks: list[Any], segment_ids: set[str]
) -> tuple[dict[str, list[str]], list[str]]:
    flags: dict[str, list[str]] = {segment_id: [] for segment_id in segment_ids}
    window_level: list[str] = []
    for check in det_checks:
        check_map = _as_mapping(check)
        if bool(check_map.get("passed", True)):
            continue
        name = str(check_map.get("name") or "unknown")
        candidates = {str(value) for value in _as_list(check_map.get("segment_ids"))}
        details = check_map.get("details")
        if isinstance(details, str):
            candidates.update(SID_RE.findall(details))
        attributed = candidates & segment_ids
        if not attributed:
            window_level.append(name)
            continue
        for segment_id in attributed:
            flags[segment_id].append(name)
    return {key: sorted(set(value)) for key, value in flags.items()}, window_level


def _judge_issues_by_segment(
    judge_payload: dict[str, Any], segment_ids: set[str]
) -> dict[str, list[dict[str, str]]]:
    issues: dict[str, list[dict[str, str]]] = {segment_id: [] for segment_id in segment_ids}
    seen: set[tuple[str, str, str, str]] = set()
    for issue in _as_list(judge_payload.get("issues")):
        issue_map = _as_mapping(issue)
        segment_id = str(issue_map.get("segment_id") or "")
        if segment_id not in segment_ids:
            continue
        category = str(issue_map.get("category") or "unknown")
        severity = str(issue_map.get("severity") or "none").lower()
        description = str(issue_map.get("description") or "")
        key = (segment_id, category, severity, description)
        if key in seen:
            continue
        seen.add(key)
        issues[segment_id].append(
            {"category": category, "severity": severity, "description": description}
        )
    if any(issues.values()):
        return issues
    for pass_payload in _as_list(judge_payload.get("passes")):
        for raw_key in _as_list(_as_mapping(pass_payload).get("issue_keys")):
            parts = _as_list(raw_key)
            if len(parts) < 3:
                continue
            segment_id, category, severity = (
                str(parts[0]),
                str(parts[1]),
                str(parts[2]).lower(),
            )
            if segment_id not in segment_ids:
                continue
            key = (segment_id, category, severity, "")
            if key in seen:
                continue
            seen.add(key)
            issues[segment_id].append(
                {"category": category, "severity": severity, "description": ""}
            )
    return issues


def _max_severity(issues: list[dict[str, str]]) -> str:
    if not issues:
        return "none"
    rank = max(
        SEVERITY_RANK.get(str(issue.get("severity") or "none").lower(), 0)
        for issue in issues
    )
    return SEVERITY_BY_RANK.get(rank, "none")


def _find_translation(
    connection: sqlite3.Connection, segment_id: str, model: str, created_at: str
) -> sqlite3.Row | None:
    row: sqlite3.Row | None = connection.execute(
        """
        SELECT id, texte, attempt, model, prompt_version, created_at
        FROM translations
        WHERE segment_id = ? AND model = ?
          AND ABS(strftime('%s', created_at) - strftime('%s', ?)) <= 60
        ORDER BY ABS(strftime('%s', created_at) - strftime('%s', ?)) ASC, id ASC
        LIMIT 1
        """,
        (segment_id, model, created_at, created_at),
    ).fetchone()
    return row


def _load_records(
    connection: sqlite3.Connection,
) -> tuple[list[SampleSegment], dict[str, Any]]:
    rows = connection.execute(
        """
        SELECT q.id AS qa_id, q.kind AS kind, q.translation_id AS translation_id,
               q.checks AS checks, t.segment_id AS anchor_segment_id,
               t.model AS model, t.prompt_version AS prompt_version,
               t.attempt AS attempt, t.created_at AS created_at
        FROM qa_results q
        JOIN translations t ON t.id = q.translation_id
        WHERE q.kind IN ('deterministic', 'judge')
        ORDER BY q.id
        """
    ).fetchall()
    windows: dict[int, dict[str, sqlite3.Row]] = {}
    for row in rows:
        translation_id = int(row["translation_id"])
        windows.setdefault(translation_id, {})[str(row["kind"])] = row

    records: list[SampleSegment] = []
    missing_translation = 0
    missing_segment = 0
    missing_text = 0
    window_level_failures: set[str] = set()
    for translation_id, window in windows.items():
        if "deterministic" not in window or "judge" not in window:
            continue
        det_row = window["deterministic"]
        judge_row = window["judge"]
        det_checks = _as_list(decode_payload(det_row["checks"]))
        judge_payload = _as_mapping(decode_payload(judge_row["checks"]))
        segment_ids = _window_segment_ids(judge_payload, det_checks)
        if not segment_ids:
            continue
        det_flags, window_level = _det_flags_by_segment(det_checks, segment_ids)
        window_level_failures.update(window_level)
        judge_issues = _judge_issues_by_segment(judge_payload, segment_ids)
        model = str(det_row["model"])
        created_at = str(det_row["created_at"])
        for segment_id in sorted(segment_ids):
            translation = _find_translation(connection, segment_id, model, created_at)
            if translation is None:
                missing_translation += 1
                continue
            segment = connection.execute(
                "SELECT source_text, type, chapter_id FROM segments WHERE id = ?",
                (segment_id,),
            ).fetchone()
            if segment is None:
                missing_segment += 1
                continue
            source_value = segment["source_text"]
            target_value = translation["texte"]
            if source_value is None or target_value is None:
                missing_text += 1
                continue
            source = str(source_value)
            target = str(target_value)
            source_chars = len(source)
            target_chars = len(target)
            ratio = (target_chars / source_chars) if source_chars else None
            flags = tuple(det_flags.get(segment_id, ()))
            issues = tuple(judge_issues.get(segment_id, ()))
            records.append(
                SampleSegment(
                    segment_id=segment_id,
                    window_id=translation_id,
                    chapter_id=str(segment["chapter_id"]),
                    segment_type=str(segment["type"]),
                    source=source,
                    target=target,
                    det_flags=flags,
                    det_flag_count=len(flags),
                    det_nonname_count=sum(1 for flag in flags if flag != "names"),
                    judge_issues=issues,
                    judge_issue_count=len(issues),
                    judge_max_severity=_max_severity(list(issues)),
                    translation_id=int(translation["id"]),
                    model=str(translation["model"]),
                    prompt_version=(
                        str(translation["prompt_version"])
                        if translation["prompt_version"] is not None
                        else None
                    ),
                    attempt=int(translation["attempt"]),
                    created_at=str(translation["created_at"]),
                    source_chars=source_chars,
                    target_chars=target_chars,
                    length_ratio=ratio,
                )
            )
    records.sort(key=lambda record: record.segment_id)
    stats = {
        "windows_with_both_kinds": len(windows),
        "records_available": len(records),
        "missing_translation": missing_translation,
        "missing_segment": missing_segment,
        "missing_text": missing_text,
        "window_level_failures": sorted(window_level_failures),
    }
    return records, stats


def _rank_key(seed: int, segment_id: str) -> str:
    return hashlib.sha256(f"{seed}:{segment_id}".encode()).hexdigest()


def _stratum_name(record: SampleSegment) -> str:
    if record.judge_issue_count > 0:
        return "judge_positive"
    if record.det_nonname_count > 0:
        return "det_nonname_positive"
    return "negative"


def _select_sample(
    records: list[SampleSegment], limit: int, seed: int, strategy: SampleStrategy
) -> list[SampleSegment]:
    if strategy not in ("stratified", "rank"):
        raise ValueError(f"unknown sample strategy: {strategy!r}")
    if limit < 1:
        raise ValueError("limit must be at least 1")
    if limit >= len(records):
        return list(records)
    ordered = sorted(records, key=lambda record: record.segment_id)
    if strategy == "rank":
        ranked = sorted(ordered, key=lambda record: _rank_key(seed, record.segment_id))
        return sorted(ranked[:limit], key=lambda record: record.segment_id)

    judge_positive = [record for record in ordered if record.judge_issue_count > 0]
    det_positive = [
        record
        for record in ordered
        if record.det_nonname_count > 0 and record.judge_issue_count == 0
    ]
    negative = [
        record
        for record in ordered
        if record.judge_issue_count == 0 and record.det_nonname_count == 0
    ]
    quota_judge = min(len(judge_positive), max(1, limit // 3), limit)
    remaining_slots = limit - quota_judge
    quota_det = min(len(det_positive), max(1, limit // 3), remaining_slots)
    remaining_slots -= quota_det
    quota_negative = min(len(negative), remaining_slots)

    selected: list[SampleSegment] = []
    selected_ids: set[str] = set()
    for pool, quota in (
        (judge_positive, quota_judge),
        (det_positive, quota_det),
        (negative, quota_negative),
    ):
        ranked = sorted(pool, key=lambda record: _rank_key(seed, record.segment_id))
        for record in ranked[:quota]:
            if record.segment_id not in selected_ids:
                selected.append(record)
                selected_ids.add(record.segment_id)

    if len(selected) < limit:
        remaining_records = [
            record for record in ordered if record.segment_id not in selected_ids
        ]
        ranked = sorted(
            remaining_records, key=lambda record: _rank_key(seed, record.segment_id)
        )
        for record in ranked[: limit - len(selected)]:
            selected.append(record)
            selected_ids.add(record.segment_id)
    return sorted(selected, key=lambda record: record.segment_id)


def extract_sample(
    db_path: Path,
    *,
    limit: int = 60,
    seed: int = 20261208,
    strategy: SampleStrategy = "stratified",
) -> tuple[list[SampleSegment], dict[str, Any]]:
    """Extract a deterministic sample from a read-only SQLite database."""
    if limit < 1:
        raise ValueError("limit must be at least 1")
    db_path = db_path.expanduser().resolve()
    if not db_path.exists():
        raise FileNotFoundError(db_path)
    connection = _open_read_only(db_path)
    try:
        records, stats = _load_records(connection)
    finally:
        connection.close()
    sample = _select_sample(records, limit, seed, strategy)
    strata_available = {
        name: sum(1 for record in records if _stratum_name(record) == name)
        for name in ("judge_positive", "det_nonname_positive", "negative")
    }
    strata_selected = {
        name: sum(1 for record in sample if _stratum_name(record) == name)
        for name in ("judge_positive", "det_nonname_positive", "negative")
    }
    manifest: dict[str, Any] = {
        "schema": "qe1-sample",
        "schema_version": 1,
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "db_path": str(db_path),
        "db_sha256": _file_sha256(db_path),
        "strategy": strategy,
        "seed": seed,
        "limit": limit,
        "selected": len(sample),
        **stats,
        "strata": {
            "available": strata_available,
            "selected": strata_selected,
        },
        "label_counts": {
            "judge_positive": sum(1 for record in sample if record.judge_issue_count > 0),
            "det_nonname_positive": sum(
                1 for record in sample if record.det_nonname_count > 0
            ),
            "det_names_positive": sum(
                1 for record in sample if "names" in record.det_flags
            ),
            "negative": sum(
                1
                for record in sample
                if record.judge_issue_count == 0 and record.det_nonname_count == 0
            ),
        },
        "window_count": len({record.window_id for record in sample}),
        "segment_types": {
            name: sum(1 for record in sample if record.segment_type == name)
            for name in sorted({record.segment_type for record in sample})
        },
    }
    return sample, manifest


def write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
