"""Positive-class enrichment v2: new independent Opus-labelled production sample.

This audit builds a fresh sample from the live production SQLite snapshot,
excludes every segment already used by the 100-case panel and the 32-case
production case-control, screens the selected segments with the *production*
judge (deepseek v4.1 flash, prompt v5, one pass), then adjudicates a blind
packet with Claude Opus 5.5.

Design (pre-registered before any call):

- eligibility: chapters with final translations, current row in
  ``accepted``/``flagged``, non-empty target, source length >= 8, not a title;
- screening: stratified random sample of at most 40 segments per chapter
  (seed 20261203), judged with one production pass;
- primary random sample: 100 segments drawn from the screening sample,
  proportional to chapters (seed 20261203), blind-labelled by Opus;
- enrichment: every judge repair/major candidate in the screening sample that
  is not in the primary sample, plus a per-chapter random control set matched
  to the number of enrichment positives (seed 20261203);
- extension: if Opus finds fewer than 15 repairs, label the remaining judge
  minor candidates, then a second screening tranche, within the 30 USD cap.

The adjudication set is case-control enriched; only the primary random
subsample is used for prevalence-style statements. No production database is
written, no model is registered, and judge calls are logged only in the audit
artifacts.

Commands:
- ``stage``: copy the live DB (+WAL/SHM), checkpoint once, open read-only.
- ``select``: build eligibility, screening and primary samples, pre-register.
- ``judge``: build production judge windows, run one pass, aggregate verdicts.
- ``opus-prepare``: build the blind packet and the answer key.
- ``opus-run``: call Opus 5.5, one attempt per batch, hard cap.
- ``score``: unblind, write labels, class balance and agreement metrics.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import os
import random
import sqlite3
import time
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

UNIT = "eval-judge-positive-enrichment-v2"
SEED = 20261203
EXTENSION_SEED = 20261204
LIVE_DB = Path(
    os.environ.get("TF_LIVE_DB", "<remote-workspace>/translation-factory-data/db/factory.db")
)
DEFAULT_DB = Path(os.environ.get("TF_PE2_DB", "artifacts/audit/pe2-db/factory.db"))
DEFAULT_OUT = Path("artifacts/audit/2026-12-04-positive-enrichment-v2")
SCREEN_PER_CHAPTER = 40
PRIMARY_N = 100
MAX_OPUS_CASES = 240
JUDGE_BATCH_SIZE = 6
JUDGE_MODEL = "deepseek/deepseek-v4.1-flash-1017"
JUDGE_PROMPT_VERSION = "v5"
JUDGE_MAX_TOKEN = 65536
JUDGE_CONCURRENCY = 5
JUDGE_PRICE_INPUT = 0.05 / 1_000_000
JUDGE_PRICE_OUTPUT = 0.90 / 1_000_000
JUDGE_PRICE_CACHE_READ = 0.003 / 1_000_000
JUDGE_CAP_USD = 20.0
OPUS_CAP_USD = 30.0
OPUS_MODEL = "anthropic/claude-opus-5.5"
OPUS_BATCH_SIZE = 4
OPUS_MAX_TOKEN = 8192
OPUS_REASONING = "high"
SEVERITIES = ("critical", "major", "minor", "cosmetic", "none")
SEVERITY_RANK = {name: rank for rank, name in enumerate(("none", "cosmetic", "minor", "major", "critical"))}
CLASSES = ("accepted", "flagged", "repair")
ELIGIBLE_TYPES = ("dialogue", "narration", "poem", "system")


class AuditError(RuntimeError):
    """Input, budget or provenance error."""


def utcnow() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str | None:
    if not path.exists():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise AuditError(f"{path}:{lineno}: invalid JSON ({exc})") from exc
        if not isinstance(row, dict):
            raise AuditError(f"{path}:{lineno}: object expected")
        rows.append(row)
    return rows


def write_json(path: Path, data: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=True, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def write_jsonl(path: Path, rows: Iterable[Mapping[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps(dict(row), ensure_ascii=True, sort_keys=True) + "\n" for row in rows)
    path.write_text(text, encoding="utf-8", newline="\n")


def rank(seed: int, stage: str, segment_id: str) -> str:
    return sha256_text(f"{seed}:{stage}:{segment_id}")


def severity_rank(value: str) -> int:
    return SEVERITY_RANK.get(value, 0)


def max_severity(issues: Sequence[Mapping[str, Any]]) -> str:
    if not issues:
        return "none"
    return max((str(issue.get("severity") or "none") for issue in issues), key=severity_rank)


def primary_category(issues: Sequence[Mapping[str, Any]]) -> str:
    if not issues:
        return "none"
    highest = max_severity(issues)
    for issue in issues:
        if str(issue.get("severity") or "") == highest:
            return str(issue.get("category") or "none")
    return "none"


def judge_class(severity: str) -> str:
    if severity in ("critical", "major"):
        return "repair"
    if severity == "minor":
        return "flagged"
    return "accepted"


def allocate_largest_remainder(total: int, weights: Mapping[str, int]) -> dict[str, int]:
    if total <= 0:
        return {key: 0 for key in weights}
    denominator = sum(weights.values())
    if denominator <= 0:
        return {key: 0 for key in weights}
    exact = {key: total * value / denominator for key, value in weights.items()}
    result = {key: int(value) for key, value in exact.items()}
    remaining = total - sum(result.values())
    order = sorted(weights, key=lambda key: (-(exact[key] - result[key]), key))
    for key in order[:remaining]:
        result[key] += 1
    return result


def select_screening(
    eligible_by_chapter: Mapping[str, Sequence[str]], per_chapter: int, seed: int
) -> dict[str, list[str]]:
    selected: dict[str, list[str]] = {}
    for chapter in sorted(eligible_by_chapter):
        ids = sorted(eligible_by_chapter[chapter], key=lambda sid: rank(seed, "screen", sid))
        selected[chapter] = ids[: min(per_chapter, len(ids))]
    return selected


def select_primary(
    screening_by_chapter: Mapping[str, Sequence[str]], total: int, seed: int
) -> dict[str, list[str]]:
    weights = {chapter: len(ids) for chapter, ids in screening_by_chapter.items()}
    allocation = allocate_largest_remainder(total, weights)
    selected: dict[str, list[str]] = {}
    for chapter in sorted(screening_by_chapter):
        ids = sorted(screening_by_chapter[chapter], key=lambda sid: rank(seed, "primary", sid))
        selected[chapter] = ids[: allocation.get(chapter, 0)]
    return selected


def select_controls(
    candidates_by_chapter: Mapping[str, Sequence[str]],
    target_by_chapter: Mapping[str, int],
    seed: int,
) -> list[str]:
    selected: list[str] = []
    for chapter in sorted(candidates_by_chapter):
        target = max(0, int(target_by_chapter.get(chapter, 0)))
        ids = sorted(candidates_by_chapter[chapter], key=lambda sid: rank(seed, "control", sid))
        selected.extend(ids[: min(target, len(ids))])
    return selected


def _assert_not_live(db_path: Path) -> None:
    if db_path.resolve() == LIVE_DB.resolve():
        raise AuditError("refusing to open the live production database")


def _connect_ro(db_path: Path) -> sqlite3.Connection:
    _assert_not_live(db_path)
    connection = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only=ON")
    return connection


def _checkpoint(db_path: Path) -> None:
    connection = sqlite3.connect(db_path)
    try:
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        connection.commit()
    finally:
        connection.close()


def _chmod(path: Path, mode: int) -> None:
    with contextlib.suppress(OSError):
        path.chmod(mode)


def stage(args: argparse.Namespace) -> dict[str, Any]:
    live = Path(args.live_db)
    dest_dir = Path(args.dest).parent
    dest = Path(args.dest)
    _assert_not_live(dest)
    if not live.exists():
        raise AuditError(f"live database not found: {live}")
    before = {
        "db_sha256": sha256_file(live),
        "db_size": live.stat().st_size,
        "db_mtime": datetime.fromtimestamp(live.stat().st_mtime, UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    wal = live.with_name(live.name + "-wal")
    shm = live.with_name(live.name + "-shm")
    before["wal_sha256"] = sha256_file(wal)
    before["wal_size"] = wal.stat().st_size if wal.exists() else 0
    dest_dir.mkdir(parents=True, exist_ok=True)
    _chmod(dest_dir, 0o700)
    for suffix in ("", "-wal", "-shm"):
        dest.with_name(dest.name + suffix).unlink(missing_ok=True)
    for source in (live, wal, shm):
        if source.exists():
            target = dest.with_name(dest.name + source.name[len(live.name) :])
            target.write_bytes(source.read_bytes())
            _chmod(target, 0o600)
    _checkpoint(dest)
    _chmod(dest, 0o600)
    staged_wal = dest.with_name(dest.name + "-wal")
    if staged_wal.exists():
        _chmod(staged_wal, 0o600)
    staged_shm = dest.with_name(dest.name + "-shm")
    if staged_shm.exists():
        _chmod(staged_shm, 0o600)
    after = {
        "db_sha256": sha256_file(dest),
        "db_size": dest.stat().st_size,
        "wal_sha256": sha256_file(staged_wal),
        "wal_size": staged_wal.stat().st_size if staged_wal.exists() else 0,
    }
    doc = {
        "unit": UNIT,
        "created_at": utcnow(),
        "live_db": str(live),
        "staged_db": str(dest),
        "live": before,
        "staged_after_checkpoint": after,
        "checkpoint": "PRAGMA wal_checkpoint(TRUNCATE) on the disposable copy",
        "open_mode": "mode=ro; PRAGMA query_only=ON",
    }
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    write_json(out / "stage.json", doc)
    (out / "provenance.md").write_text(_provenance_markdown(doc), encoding="utf-8", newline="\n")
    print(json.dumps(doc, ensure_ascii=True, indent=2))
    return doc


def _provenance_markdown(doc: Mapping[str, Any]) -> str:
    live = doc["live"]
    staged = doc["staged_after_checkpoint"]
    return f"""# Provenance - positive enrichment v2

- Unit: `{UNIT}`
- Staged at: {doc["created_at"]}
- Live DB: `{doc["live_db"]}`
- Staged copy: `{doc["staged_db"]}`
- Live DB sha256: `{live["db_sha256"]}` ({live["db_size"]} bytes, mtime {live["db_mtime"]})
- Live WAL sha256: `{live["wal_sha256"]}` ({live["wal_size"]} bytes)
- Staged DB sha256 after checkpoint: `{staged["db_sha256"]}` ({staged["db_size"]} bytes)
- Staged WAL sha256 after checkpoint: `{staged["wal_sha256"]}` ({staged["wal_size"]} bytes)
- The disposable copy was checkpointed once (`PRAGMA wal_checkpoint(TRUNCATE)`), then
  opened with `mode=ro` and `PRAGMA query_only=ON`.
- The live database path is refused by the audit script.
- No production write, no model registration, no production `llm_calls` row.
"""


def load_eligible(db_path: Path, excluded: set[str]) -> dict[str, dict[str, Any]]:
    connection = _connect_ro(db_path)
    try:
        rows = connection.execute(
            "select s.id segment_id, s.chapter_id, s.[index] segment_index, s.type segment_type, "
            "s.source_text, s.source_hash, t.id translation_id, t.attempt, t.status, t.model, "
            "t.texte target_text, t.context_hash, c.[index] chapter_index "
            "from segments s join translations t on t.segment_id = s.id "
            "join chapters c on c.id = s.chapter_id "
            "where t.status in ('accepted', 'flagged') "
            "order by s.id, t.attempt, t.id"
        ).fetchall()
    finally:
        connection.close()
    best: dict[str, sqlite3.Row] = {}
    for row in rows:
        current = best.get(str(row["segment_id"]))
        if current is None or (int(row["attempt"]), int(row["translation_id"])) > (
            int(current["attempt"]),
            int(current["translation_id"]),
        ):
            best[str(row["segment_id"])] = row
    eligible: dict[str, dict[str, Any]] = {}
    for segment_id, row in best.items():
        if segment_id in excluded:
            continue
        if str(row["segment_type"]) not in ELIGIBLE_TYPES:
            continue
        source = str(row["source_text"] or "")
        target = str(row["target_text"] or "")
        if len(source.strip()) < 8 or not target.strip():
            continue
        eligible[segment_id] = {
            "segment_id": segment_id,
            "chapter_index": int(row["chapter_index"]),
            "segment_index": int(row["segment_index"]),
            "segment_type": str(row["segment_type"]),
            "source_text": source,
            "target_text": target,
            "source_hash": str(row["source_hash"] or ""),
            "translation_id": int(row["translation_id"]),
            "translation_status": str(row["status"]),
            "translation_model": str(row["model"] or ""),
            "context_hash": str(row["context_hash"] or ""),
        }
    return eligible


def _group_by_chapter(eligible: Mapping[str, Mapping[str, Any]]) -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = defaultdict(list)
    for segment_id, item in eligible.items():
        grouped[str(item["chapter_index"])].append(segment_id)
    return {chapter: sorted(ids) for chapter, ids in grouped.items()}


def select(args: argparse.Namespace) -> dict[str, Any]:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stage_doc = read_json(out / "stage.json")
    excluded_doc = read_json(Path(args.exclude))
    excluded = {str(sid) for sid in excluded_doc["segment_ids"]}
    db_path = Path(args.db)
    eligible = load_eligible(db_path, excluded)
    eligible_by_chapter = _group_by_chapter(eligible)
    screening = select_screening(eligible_by_chapter, args.per_chapter, args.seed)
    primary = select_primary(screening, args.primary_n, args.seed)
    screening_ids = sorted(sid for ids in screening.values() for sid in ids)
    primary_ids = sorted(sid for ids in primary.values() for sid in ids)
    if len(set(screening_ids)) != len(screening_ids):
        raise AuditError("duplicate screening segment")
    if not set(primary_ids).issubset(set(screening_ids)):
        raise AuditError("primary sample is not a subset of the screening sample")
    sample = {
        "unit": UNIT,
        "created_at": utcnow(),
        "seed": args.seed,
        "extension_seed": EXTENSION_SEED,
        "db": str(db_path),
        "db_sha256": stage_doc["staged_after_checkpoint"]["db_sha256"],
        "live_db_sha256": stage_doc["live"]["db_sha256"],
        "excluded_count": len(excluded),
        "excluded_sha256": sha256_file(Path(args.exclude)),
        "eligible_count": len(eligible),
        "eligible_by_chapter": {chapter: len(ids) for chapter, ids in sorted(eligible_by_chapter.items())},
        "screening_per_chapter": args.per_chapter,
        "screening_count": len(screening_ids),
        "screening_by_chapter": {chapter: len(ids) for chapter, ids in sorted(screening.items())},
        "screening_ids": screening_ids,
        "primary_count": len(primary_ids),
        "primary_by_chapter": {chapter: len(ids) for chapter, ids in sorted(primary.items())},
        "primary_ids": primary_ids,
        "segments": {sid: eligible[sid] for sid in sorted(set(screening_ids))},
    }
    write_json(out / "sample.json", sample)
    protocol = _protocol_text(sample, args)
    (out / "protocol.md").write_text(protocol, encoding="utf-8", newline="\n")
    manifest = {
        "unit": UNIT,
        "status": "pre-registered",
        "created_at": sample["created_at"],
        "protocol_sha256": sha256_text(protocol),
        "sample_sha256": sha256_file(out / "sample.json"),
        "excluded_sha256": sample["excluded_sha256"],
        "db_sha256": sample["db_sha256"],
        "live_db_sha256": sample["live_db_sha256"],
        "eligible_count": sample["eligible_count"],
        "screening_count": sample["screening_count"],
        "primary_count": sample["primary_count"],
        "judge": {
            "model": JUDGE_MODEL,
            "prompt_version": JUDGE_PROMPT_VERSION,
            "passes": 1,
            "temperature": 0.0,
            "max_tokens": JUDGE_MAX_TOKEN,
            "output_mode": "json_schema",
            "seed_sent": False,
        },
        "opus": {
            "model": OPUS_MODEL,
            "reasoning_effort": OPUS_REASONING,
            "max_tokens": OPUS_MAX_TOKEN,
            "temperature": "omitted",
            "seed": SEED,
            "batch_size": OPUS_BATCH_SIZE,
            "attempts": 1,
        },
        "cap_usd": OPUS_CAP_USD,
    }
    write_json(out / "manifest.json", manifest)
    print(
        json.dumps(
            {key: manifest[key] for key in ("status", "eligible_count", "screening_count", "primary_count")},
            indent=2,
        )
    )
    return manifest


def _protocol_text(sample: Mapping[str, Any], args: argparse.Namespace) -> str:
    per_chapter = ", ".join(
        f"c{int(chapter):04d}={count}" for chapter, count in sample["screening_by_chapter"].items()
    )
    primary = ", ".join(
        f"c{int(chapter):04d}={count}" for chapter, count in sample["primary_by_chapter"].items()
    )
    return f"""# Pre-registration - positive-class enrichment v2

Written: {sample["created_at"]}
Unit: `{UNIT}`
Status: pre-registered before any judge or Opus call.

## 1. Data snapshot

- Live DB: `{LIVE_DB}`.
- Live DB sha256: `{sample["live_db_sha256"]}`.
- Disposable copy after one checkpoint: sha256 `{sample["db_sha256"]}`.
- Open read-only (`mode=ro`, `PRAGMA query_only=ON`); the live path is refused.
- No production write, no model registration, no production `llm_calls` row.

## 2. Exclusions

- 100-case panel: `artifacts/annotations/wpilot.filled.jsonl` and
  `wwitness.filled.jsonl`.
- 32-case production case-control: `answer_key.json` of
  `eval-judge-production-positives`.
- 40 held-out cases are a subset of the 100-case panel and are also excluded.
- Union: {sample["excluded_count"]} segment IDs; sha256
  `{sample["excluded_sha256"]}`. Only 32 of them exist in the live `w001` work;
  the panel IDs belong to other works.

## 3. Eligibility

- Chapters with final translations (the live snapshot has final rows in
  chapters 1-16).
- Current final translation row with status `accepted` or `flagged`
  (highest `(attempt, id)` per segment).
- Non-empty target, source length >= 8, segment type in
  {", ".join(ELIGIBLE_TYPES)} (titles excluded).
- Eligible universe: **{sample["eligible_count"]}** segments.

## 4. Screening sample

- Stratified random sample, at most {sample["screening_per_chapter"]} segments per chapter.
- Seed `{sample["seed"]}`; within a chapter, ascending
  `sha256("{sample["seed"]}:screen:<segment_id>")`.
- Actual screening N: **{sample["screening_count"]}** ({per_chapter}).
- The production judge is run once on the corresponding production windows.

## 5. Primary random sample

- N = **{sample["primary_count"]}**, drawn only from the screening sample.
- Chapter allocation proportional to screening counts, largest remainder.
- Seed `{sample["seed"]}`; within a chapter, ascending
  `sha256("{sample["seed"]}:primary:<segment_id>")`.
- Actual allocation: {primary}.
- This is the only subsample used for prevalence-style statements.

## 6. Enrichment (case-control)

After the judge run, the adjudication set is built deterministically:

1. every screening segment whose judge verdict is `repair`
   (critical or major issue) and which is not in the primary sample;
2. a per-chapter random control set among the remaining screening segments
   with judge verdict `accepted` or `flagged`, with target count equal to the
   number of enrichment positives in that chapter, ascending
   `sha256("{sample["seed"]}:control:<segment_id>")`;
3. the total adjudication set is capped at {MAX_OPUS_CASES} cases; if the cap
   binds, controls are reduced first and every judge positive is kept.

The enrichment stratum is case-control by design. No prevalence is claimed
from it. The primary random subsample remains separately reported.

## 7. Extension rule

If Opus finds fewer than 15 repairs in the first adjudication set:

1. label all remaining screening segments whose judge verdict is `flagged`
   (minor only), in ascending `sha256("{EXTENSION_SEED}:minor:<segment_id>")`,
   up to the cap;
2. if still fewer than 15 repairs, draw a second screening tranche of up to
   20 additional segments per chapter from the remaining eligible segments
   (seed `{EXTENSION_SEED}`), run the same judge, and add all its judge
   repair/major candidates plus matched controls.

Every extension is written to `extension.json` before its calls and remains
within the 30 USD cap. If the cap would be exceeded, the run stops with
`STATUS: BLOCKED` and the observed count, never a fabricated label.

## 8. Production judge

- Model: `{JUDGE_MODEL}` (the live `judge` role), OpenRouter backend.
- Prompt: `prompts/{JUDGE_PROMPT_VERSION}/judge.md`, one pass.
- `temperature=0.0`, `max_tokens={JUDGE_MAX_TOKEN}`, strict JSON schema
  (`JudgeResult`), concurrency {JUDGE_CONCURRENCY}, at most 2 attempts on
  transport/schema errors, no model swap.
- The audit seed is recorded but not transmitted to the provider.
- Calls are logged only in `judge_raw.jsonl` / `judge_calls.jsonl`, never in
  production `llm_calls`.
- Judge cap: {JUDGE_CAP_USD:.2f} USD (worst case projection checked before the
  first call).

## 9. Opus adjudication

- Model: `{OPUS_MODEL}` via OpenRouter.
- Reasoning effort `{OPUS_REASONING}`, `max_tokens={OPUS_MAX_TOKEN}`,
  `seed={SEED}`, strict JSON schema, temperature omitted.
- Blind packet: opaque case IDs `C001..`, source, candidate and a small
  non-evaluated context (radius 2). No judge verdict, issue, model identity,
  work/chapter title, segment ID or expected answer is sent.
- Batch size <= {OPUS_BATCH_SIZE}; one attempt per batch; no retry.
- The answer key stays local and is never sent.
- Total cap: {OPUS_CAP_USD:.2f} USD for judge + Opus together. The Opus
  worst-case projection is checked against the remaining cap after the judge
  run; if it does not fit, controls are reduced first, then the run blocks.

## 10. Scoring

- Opus label: `repair` if severity critical/major, `flagged` if minor,
  `accepted` if none/cosmetic.
- Judge label: same mapping on the judge's localized issues.
- Report: Opus class balance, judge class balance, number of Opus repairs,
  agreement (3-class and repair binary), and separate primary vs enrichment
  figures.
- No prevalence claim from the enrichment stratum.
"""


async def _build_judge_payloads(
    db_path: Path, sample: Mapping[str, Any], prompts_dir: Path
) -> list[dict[str, Any]]:
    from sqlalchemy import event, select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from factory.audit.invalidation import rebuild_window_context
    from factory.context.alias_index import AliasIndex
    from factory.context.assembler import Window, slice_context
    from factory.context.continuity import latest_final_by_segment, window_groups
    from factory.db import persist
    from factory.db.orm import Segment as SegmentRow
    from factory.db.orm import Translation as TranslationRow
    from factory.llm.config_store import load_models_config
    from factory.llm.roles import RoleConfig
    from factory.llm.tokens import estimate_tokens
    from factory.qa.judge import build_judge_messages, load_judge_prompt

    _assert_not_live(db_path)
    sample_ids = set(sample["screening_ids"])
    engine = create_async_engine(
        f"sqlite+aiosqlite:///file:{db_path.as_posix()}?mode=ro&uri=true",
        connect_args={"timeout": 30.0},
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _query_only(dbapi_connection: Any, _record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA query_only=ON")
        cursor.close()

    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    payloads: list[dict[str, Any]] = []
    try:
        async with session_factory() as session:
            models = await load_models_config(session)
            try:
                translator_cfg = models.get("translator")
            except Exception:
                translator_cfg = None
            if translator_cfg is None:
                translator_cfg = RoleConfig(model="offline-audit")
            judge_prompt = load_judge_prompt(prompts_dir, JUDGE_PROMPT_VERSION)
            prompt_sha = sha256_text(judge_prompt)
            work_ids = sorted({str(item["segment_id"]).split(".")[0] for item in sample["segments"].values()})
            for work_id in work_ids:
                work = await persist.load_work(session, work_id)
                bible = await persist.load_bible(session, work_id)
                if work is None or bible is None:
                    raise AuditError(f"work or bible missing for {work_id}")
                alias_index = AliasIndex([(alias.alias_form, alias.entity_id) for alias in bible.aliases])
                chapter_ids = [f"{work_id}.c{chapter.index:04d}" for chapter in work.chapters]
                translation_rows = (
                    (
                        await session.execute(
                            select(TranslationRow)
                            .join(SegmentRow, TranslationRow.segment_id == SegmentRow.id)
                            .where(SegmentRow.chapter_id.in_(chapter_ids))
                        )
                    )
                    .scalars()
                    .all()
                )
                current = latest_final_by_segment(translation_rows)
                for chapter in work.chapters:
                    groups = window_groups(chapter.segments, current)
                    for context_hash, group_segments in groups.items():
                        if not context_hash:
                            continue
                        sampled = [segment for segment in group_segments if segment.id in sample_ids]
                        if not sampled:
                            continue
                        context, _cfg, _effort = await rebuild_window_context(
                            session,
                            work,
                            bible,
                            alias_index,
                            chapter,
                            group_segments,
                            translator_cfg,
                            JUDGE_PROMPT_VERSION,
                            effort_window=Window(
                                work_id=work.id,
                                chapter_index=chapter.index,
                                segments=tuple(chapter.segments),
                            ),
                        )
                        sampled.sort(key=lambda segment: segment.index)
                        for start in range(0, len(sampled), JUDGE_BATCH_SIZE):
                            batch = sampled[start : start + JUDGE_BATCH_SIZE]
                            batch_ids = [segment.id for segment in batch]
                            batch_context = slice_context(context, batch_ids)
                            translations = {
                                segment_id: current[segment_id].texte
                                for segment_id in batch_ids
                                if segment_id in current
                            }
                            messages = build_judge_messages(
                                batch_context,
                                translations,
                                judge_prompt,
                                pass_index=0,
                                passes=1,
                                target_language=work.target_language,
                                scene=None,
                            )
                            input_tokens = sum(
                                estimate_tokens(str(message.get("content", ""))) for message in messages
                            )
                            audit_id = hashlib.sha256(
                                f"{work_id}:{context_hash}:{','.join(batch_ids)}".encode()
                            ).hexdigest()[:16]
                            payloads.append(
                                {
                                    "audit_id": audit_id,
                                    "work_id": work_id,
                                    "chapter_index": chapter.index,
                                    "context_hash": context_hash,
                                    "segment_ids": batch_ids,
                                    "messages": messages,
                                    "prompt_sha256": prompt_sha,
                                    "prompt_version": JUDGE_PROMPT_VERSION,
                                    "prompt_fingerprint": sha256_text(
                                        judge_prompt
                                        + "\n"
                                        + "\n".join(str(message.get("content", "")) for message in messages)
                                    ),
                                    "bible_version": bible.version,
                                    "expected_input_tokens": input_tokens,
                                }
                            )
    finally:
        await engine.dispose()
    payloads.sort(key=lambda payload: rank(SEED, "judge-payload", payload["audit_id"]))
    return payloads


def _usage_int(usage: Any, name: str) -> int:
    value = getattr(usage, name, None)
    if value is None and isinstance(usage, Mapping):
        value = usage.get(name)
    if isinstance(value, bool) or value is None:
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _message_content(message: Any) -> str:
    content = getattr(message, "content", None)
    if content is None and isinstance(message, Mapping):
        content = message.get("content")
    return str(content or "")


def _judge_cost(input_tokens: int, output_tokens: int, cached_tokens: int) -> float:
    uncached = max(0, input_tokens - max(0, cached_tokens))
    return (
        uncached * JUDGE_PRICE_INPUT
        + max(0, cached_tokens) * JUDGE_PRICE_CACHE_READ
        + max(0, output_tokens) * JUDGE_PRICE_OUTPUT
    )


@dataclass(frozen=True)
class JudgeCall:
    audit_id: str
    status: str
    content: str
    parsed: dict[str, Any] | None
    input_tokens: int
    output_tokens: int
    reasoning_tokens: int
    cached_tokens: int
    cost_usd: float
    latency_ms: int
    attempts: int
    finish_reason: str
    error: str | None


async def _call_judge(
    payload: Mapping[str, Any],
    api_key: str,
    base_url: str,
    semaphore: asyncio.Semaphore,
) -> JudgeCall:
    import litellm

    from factory.llm.structured import build_json_schema_response
    from factory.models.qa import JudgeResult
    from scripts.audit.judge_second_rater import parse_json_object

    params: dict[str, Any] = {
        "model": f"openai/{JUDGE_MODEL}",
        "messages": list(payload["messages"]),
        "response_format": build_json_schema_response(JudgeResult, "judge"),
        "temperature": 0.0,
        "max_tokens": JUDGE_MAX_TOKEN,
        "api_base": base_url,
        "api_key": api_key,
        "timeout": 1800.0,
        "num_retries": 0,
        "extra_body": {"provider": {"data_collection": "deny"}},
    }
    last_error: str | None = None
    last: dict[str, Any] = {}
    for attempt in (1, 2):
        started = time.perf_counter()
        try:
            async with semaphore:
                response = await litellm.acompletion(**params)
            latency_ms = int((time.perf_counter() - started) * 1000)
            usage = getattr(response, "usage", None)
            content = _message_content(response.choices[0].message)
            finish_reason = str(getattr(response.choices[0], "finish_reason", "") or "")
            input_tokens = _usage_int(usage, "prompt_tokens")
            output_tokens = _usage_int(usage, "completion_tokens")
            cached_tokens = _usage_int(usage, "cache_read_input_tokens")
            reasoning_tokens = _usage_int(usage, "reasoning_tokens")
            cost_usd = _judge_cost(input_tokens, output_tokens, cached_tokens)
            last = {
                "content": content,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "reasoning_tokens": reasoning_tokens,
                "cached_tokens": cached_tokens,
                "cost_usd": cost_usd,
                "latency_ms": latency_ms,
                "finish_reason": finish_reason,
            }
            try:
                parsed = JudgeResult.model_validate(parse_json_object(content)).model_dump()
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {str(exc)[:240]}"
                continue
            return JudgeCall(
                audit_id=str(payload["audit_id"]),
                status="ok",
                content=content,
                parsed=parsed,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                reasoning_tokens=reasoning_tokens,
                cached_tokens=cached_tokens,
                cost_usd=cost_usd,
                latency_ms=latency_ms,
                attempts=attempt,
                finish_reason=finish_reason,
                error=None,
            )
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {str(exc)[:240]}"
    return JudgeCall(
        audit_id=str(payload["audit_id"]),
        status="error",
        content=str(last.get("content") or ""),
        parsed=None,
        input_tokens=int(last.get("input_tokens") or 0),
        output_tokens=int(last.get("output_tokens") or 0),
        reasoning_tokens=int(last.get("reasoning_tokens") or 0),
        cached_tokens=int(last.get("cached_tokens") or 0),
        cost_usd=float(last.get("cost_usd") or 0.0),
        latency_ms=int(last.get("latency_ms") or 0),
        attempts=2,
        finish_reason=str(last.get("finish_reason") or ""),
        error=last_error,
    )


def _load_env(path: str | None) -> dict[str, str]:
    env = dict(os.environ)
    if path:
        from dotenv import dotenv_values

        env.update({key: value for key, value in dotenv_values(path).items() if value is not None})
    return env


def _backend_credentials(db_path: Path, env: Mapping[str, str]) -> tuple[str, str]:
    from factory.llm.secrets import decrypt

    connection = _connect_ro(db_path)
    try:
        role = connection.execute("select backend_id from llm_roles where role = 'judge'").fetchone()
        if role is None or not role["backend_id"]:
            raise AuditError("judge role has no backend")
        backend = connection.execute(
            "select base_url, api_key_enc, key_cipher_id from llm_backends where id = ?",
            (str(role["backend_id"]),),
        ).fetchone()
    finally:
        connection.close()
    if backend is None:
        raise AuditError("judge backend absent from database")
    base_url, token, cipher_id = backend["base_url"], backend["api_key_enc"], backend["key_cipher_id"]
    secret = env.get("FACTORY_SECRET_KEY") or ""
    if token and secret:
        api_key = decrypt(str(token), secret, key_cipher_id=str(cipher_id) if cipher_id else None)
    else:
        api_key = env.get("OPENAI_APIKEY") or env.get("FACTORY_LLM_API_KEY") or ""
    if not api_key:
        raise AuditError("API key absent (in memory only)")
    return str(base_url or "https://openrouter.ai/api/v1"), str(api_key)


def _project_judge(payloads: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    projected = sum(
        _judge_cost(int(payload.get("expected_input_tokens") or 0), 22001, 0) for payload in payloads
    )
    worst = sum(
        _judge_cost(int(payload.get("expected_input_tokens") or 0), JUDGE_MAX_TOKEN, 0)
        for payload in payloads
    )
    return {
        "calls": len(payloads),
        "projected_cost_usd": round(projected, 6),
        "worst_case_cost_usd": round(worst, 6),
    }


async def judge(args: argparse.Namespace) -> dict[str, Any]:
    out = Path(args.out)
    _assert_not_live(Path(args.db))
    sample = read_json(out / "sample.json")
    protocol_path = out / "protocol.md"
    if not protocol_path.exists():
        raise AuditError("protocol.md is missing; pre-register before calls")
    payloads = await _build_judge_payloads(Path(args.db), sample, Path(args.prompts))
    projection = _project_judge(payloads)
    if projection["worst_case_cost_usd"] > args.cap_usd:
        raise AuditError(
            f"judge worst case {projection['worst_case_cost_usd']:.2f} USD > cap {args.cap_usd:.2f}"
        )
    write_jsonl(out / "judge_payloads.jsonl", payloads)
    env = _load_env(args.env_file)
    secret_file = Path(args.secret_file) if args.secret_file else None
    if secret_file is not None and secret_file.exists():
        env["FACTORY_SECRET_KEY"] = secret_file.read_text(encoding="utf-8").strip()
    base_url, api_key = _backend_credentials(Path(args.db), env)
    semaphore = asyncio.Semaphore(max(1, args.concurrency))
    started = time.time()
    results = await asyncio.gather(
        *(_call_judge(payload, api_key, base_url, semaphore) for payload in payloads)
    )
    raw_rows: list[dict[str, Any]] = []
    for payload, result in zip(payloads, results, strict=True):
        raw_rows.append(
            {
                "audit_id": result.audit_id,
                "work_id": payload.get("work_id"),
                "chapter_index": payload.get("chapter_index"),
                "context_hash": payload.get("context_hash"),
                "segment_ids": payload.get("segment_ids") or [],
                "prompt_sha256": payload.get("prompt_sha256"),
                "prompt_version": payload.get("prompt_version"),
                "prompt_fingerprint": payload.get("prompt_fingerprint"),
                "bible_version": payload.get("bible_version"),
                "expected_input_tokens": payload.get("expected_input_tokens"),
                "status": result.status,
                "content": result.content,
                "parsed": result.parsed,
                "input_tokens": result.input_tokens,
                "output_tokens": result.output_tokens,
                "reasoning_tokens": result.reasoning_tokens,
                "cached_tokens": result.cached_tokens,
                "finish_reason": result.finish_reason,
                "cost_usd": round(result.cost_usd, 8),
                "latency_ms": result.latency_ms,
                "attempts": result.attempts,
                "error": result.error,
                "model": JUDGE_MODEL,
                "prompt_version_expected": JUDGE_PROMPT_VERSION,
                "seed": SEED,
                "created_at": utcnow(),
            }
        )
    write_jsonl(out / "judge_raw.jsonl", raw_rows)
    verdicts = _aggregate_judge(payloads, raw_rows)
    write_jsonl(out / "judge_verdicts.jsonl", verdicts)
    calls = {
        "created_at": utcnow(),
        "model": JUDGE_MODEL,
        "prompt_version": JUDGE_PROMPT_VERSION,
        "passes": 1,
        "calls": len(raw_rows),
        "ok": sum(1 for row in raw_rows if row["status"] == "ok"),
        "errors": sum(1 for row in raw_rows if row["status"] != "ok"),
        "input_tokens": sum(int(row["input_tokens"]) for row in raw_rows),
        "output_tokens": sum(int(row["output_tokens"]) for row in raw_rows),
        "reasoning_tokens": sum(int(row["reasoning_tokens"]) for row in raw_rows),
        "cached_tokens": sum(int(row["cached_tokens"]) for row in raw_rows),
        "cost_usd": round(sum(float(row["cost_usd"]) for row in raw_rows), 8),
        "projection": projection,
        "elapsed_s": round(time.time() - started, 1),
        "truncations": sum(
            1
            for row in raw_rows
            if row.get("finish_reason") in ("length", "max_tokens")
            or int(row.get("output_tokens") or 0) >= JUDGE_MAX_TOKEN
        ),
    }
    write_json(out / "judge_calls.json", calls)
    manifest = read_json(out / "manifest.json")
    manifest["status"] = "judged"
    manifest["judge_calls"] = calls
    manifest["judge_raw_sha256"] = sha256_file(out / "judge_raw.jsonl")
    manifest["judge_verdicts_sha256"] = sha256_file(out / "judge_verdicts.jsonl")
    write_json(out / "manifest.json", manifest)
    print(json.dumps(calls, ensure_ascii=True, indent=2))
    return calls


def _aggregate_judge(
    payloads: Sequence[Mapping[str, Any]], raw_rows: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    by_id = {str(row["audit_id"]): row for row in raw_rows}
    verdicts: list[dict[str, Any]] = []
    for payload in payloads:
        row = by_id.get(str(payload["audit_id"]))
        batch_ids = [str(sid) for sid in payload["segment_ids"]]
        parsed = (row or {}).get("parsed") or {}
        issues = parsed.get("issues") if isinstance(parsed, Mapping) else None
        if not isinstance(issues, list):
            issues = []
        per_segment: dict[str, list[dict[str, Any]]] = defaultdict(list)
        out_of_batch = 0
        for issue in issues:
            if not isinstance(issue, Mapping):
                continue
            segment_id = str(issue.get("segment_id") or "")
            if segment_id not in batch_ids:
                out_of_batch += 1
                continue
            per_segment[segment_id].append(
                {
                    "category": str(issue.get("category") or "none"),
                    "severity": str(issue.get("severity") or "none"),
                    "description": str(issue.get("description") or ""),
                    "quote": issue.get("quote"),
                }
            )
        for segment_id in batch_ids:
            segment_issues = per_segment.get(segment_id, [])
            severity = max_severity(segment_issues)
            verdicts.append(
                {
                    "segment_id": segment_id,
                    "chapter_index": payload.get("chapter_index"),
                    "context_hash": payload.get("context_hash"),
                    "judge_status": "ok" if (row or {}).get("status") == "ok" else "error",
                    "judge_severity": severity,
                    "judge_class": judge_class(severity),
                    "judge_categories": [issue["category"] for issue in segment_issues],
                    "judge_primary_category": primary_category(segment_issues),
                    "judge_issues": segment_issues,
                    "out_of_batch_issues": out_of_batch,
                    "audit_id": payload.get("audit_id"),
                    "judge_model": JUDGE_MODEL,
                    "prompt_version": JUDGE_PROMPT_VERSION,
                    "created_at": utcnow(),
                }
            )
    verdicts.sort(key=lambda item: str(item["segment_id"]))
    return verdicts


def _case_context(
    connection: sqlite3.Connection, chapter_index: int, segment_index: int
) -> tuple[tuple[str, str], ...]:
    from scripts.audit import production_positives as pp

    return pp._context(connection, chapter_index=chapter_index, segment_index=segment_index)


def _case_from_segment(
    connection: sqlite3.Connection,
    segment_id: str,
    *,
    stratum: str,
    judge: Mapping[str, Any],
) -> Any:
    from scripts.audit import production_positives as pp

    rows = connection.execute(
        "select s.id segment_id, s.source_text, s.[index] segment_index, c.[index] chapter_index "
        "from segments s join chapters c on c.id = s.chapter_id where s.id = ?",
        (segment_id,),
    ).fetchall()
    if not rows:
        raise AuditError(f"segment {segment_id} not found")
    row = rows[0]
    translations = pp._segment_translations(connection, segment_id)
    chosen = pp._choose_translation(translations, preferred_ids=())
    if chosen is None:
        raise AuditError(f"segment {segment_id} has no translation")
    chapter_index = int(row["chapter_index"])
    segment_index = int(row["segment_index"])
    return pp.Case(
        opaque_id="",
        segment_id=segment_id,
        chapter_index=chapter_index,
        segment_index=segment_index,
        stratum=stratum,
        judge_severity=str(judge.get("judge_severity") or "none"),
        judge_categories=tuple(str(cat) for cat in (judge.get("judge_categories") or ())),
        judge_primary_category=str(judge.get("judge_primary_category") or "none"),
        judge_qa_ids=(),
        translation_id=chosen.translation_id,
        translation_status=chosen.status,
        translation_model=chosen.model,
        source_text=chosen.source_text,
        target_text=chosen.texte,
        context=_case_context(connection, chapter_index, segment_index),
    )


def _opus_projection(cases: Sequence[Any]) -> float:
    from scripts.audit import production_positives as pp

    total = 0.0
    for start in range(0, len(cases), OPUS_BATCH_SIZE):
        batch = cases[start : start + OPUS_BATCH_SIZE]
        payload = [
            {
                "id": case.opaque_id or f"C{index:03d}",
                "context": [{"source": source, "target": target} for source, target in case.context],
                "source": case.source_text,
                "target": case.target_text,
            }
            for index, case in enumerate(batch, start + 1)
        ]
        total += pp._projected_cost(pp.build_messages(payload))
    return total


def opus_prepare(args: argparse.Namespace) -> dict[str, Any]:
    from scripts.audit import production_positives as pp

    out = Path(args.out)
    _assert_not_live(Path(args.db))
    if args.drop_stratum is None:
        args.drop_stratum = "enrich_flagged" if args.include_flagged else "enrich_control"
    sample = read_json(out / "sample.json")
    verdicts = {str(row["segment_id"]): row for row in read_jsonl(out / "judge_verdicts.jsonl")}
    primary_ids = set(str(sid) for sid in sample["primary_ids"])
    screening_ids = [str(sid) for sid in sample["screening_ids"]]
    positives = [
        sid
        for sid in screening_ids
        if sid not in primary_ids and verdicts.get(sid, {}).get("judge_class") == "repair"
    ]
    flagged = [
        sid
        for sid in screening_ids
        if sid not in primary_ids and verdicts.get(sid, {}).get("judge_class") == "flagged"
    ]
    flagged.sort(key=lambda sid: rank(EXTENSION_SEED, "minor", sid))
    positive_by_chapter = Counter(str(verdicts[sid]["chapter_index"]) for sid in positives)
    used = primary_ids | set(positives) | (set(flagged) if args.include_flagged else set())
    control_candidates: dict[str, list[str]] = defaultdict(list)
    for sid in screening_ids:
        if sid in used:
            continue
        if verdicts.get(sid, {}).get("judge_class") in ("accepted", "flagged"):
            control_candidates[str(verdicts[sid]["chapter_index"])].append(sid)
    controls = (
        [] if args.include_flagged else select_controls(control_candidates, positive_by_chapter, args.seed)
    )
    cases: list[Any] = []
    connection = _connect_ro(Path(args.db))
    try:
        for sid in sorted(primary_ids):
            cases.append(
                _case_from_segment(connection, sid, stratum="primary_random", judge=verdicts.get(sid, {}))
            )
        for sid in sorted(positives):
            cases.append(
                _case_from_segment(connection, sid, stratum="enrich_positive", judge=verdicts.get(sid, {}))
            )
        if args.include_flagged:
            for sid in flagged:
                cases.append(
                    _case_from_segment(connection, sid, stratum="enrich_flagged", judge=verdicts.get(sid, {}))
                )
        for sid in controls:
            cases.append(
                _case_from_segment(connection, sid, stratum="enrich_control", judge=verdicts.get(sid, {}))
            )
    finally:
        connection.close()
    if not cases:
        raise AuditError("no adjudication cases")
    cases = pp._assign_opaque_ids(cases)
    if len(cases) > args.max_cases:
        keep = [case for case in cases if case.stratum != args.drop_stratum]
        drop = [case for case in cases if case.stratum == args.drop_stratum]
        drop = drop[: max(0, args.max_cases - len(keep))]
        cases = keep + drop
        cases = pp._assign_opaque_ids(cases)
    remaining = max(0.0, args.cap_usd - float(args.judge_spent))
    projection = _opus_projection(cases)
    while projection > remaining and any(case.stratum == args.drop_stratum for case in cases):
        cases = [case for case in cases if case.stratum != args.drop_stratum] + [
            case for case in cases if case.stratum == args.drop_stratum
        ][:-1]
        cases = pp._assign_opaque_ids(cases)
        projection = _opus_projection(cases)
    if projection > remaining:
        raise AuditError(
            f"Opus worst case {projection:.2f} USD > remaining cap {remaining:.2f} USD; reduce N or block"
        )
    if args.include_flagged:
        extension = {
            "created_at": utcnow(),
            "unit": UNIT,
            "reason": (
                "Judge repair candidates in the screening sample were below 15; "
                "apply the pre-registered extension step 1 and label all judge minor "
                "(flagged) candidates up to the case cap."
            ),
            "judge_repair_in_screening": sum(
                1 for row in verdicts.values() if row.get("judge_class") == "repair"
            ),
            "judge_flagged_in_screening": sum(
                1 for row in verdicts.values() if row.get("judge_class") == "flagged"
            ),
            "flagged_available": len(flagged),
            "flagged_added": sum(1 for case in cases if case.stratum == "enrich_flagged"),
            "n_cases": len(cases),
        }
        write_json(out / "extension.json", extension)
    packet = pp._packet_document(cases)
    packet["unit"] = UNIT
    packet["instructions"] = (
        "Evaluate only the listed case. Neighbouring context is not evaluated. "
        "Return one JSON verdict per case, without text around it."
    )
    answer_key = pp._answer_key_document(cases)
    answer_key["unit"] = UNIT
    answer_key["design"] = "primary random + case-control enrichment"
    answer_key["prevalence_note"] = (
        "Only the primary_random stratum is a random sample of the eligible frame; "
        "the enrichment strata (judge positives, flagged extension, controls) are "
        "a case-control enrichment."
    )
    answer_key["cases"] = {
        opaque_id: {
            **meta,
            "primary": bool(meta.get("stratum") == "primary_random"),
            "screening": True,
            "judge_class": judge_class(str(meta.get("judge_severity") or "none")),
            "judge_issues": verdicts.get(str(meta.get("segment_id")), {}).get("judge_issues") or [],
        }
        for opaque_id, meta in answer_key["cases"].items()
    }
    write_json(out / "blind_packet.json", packet)
    (out / "blind_packet.md").write_text(
        pp._packet_markdown(cases).replace(
            "Blind packet - production judge positives", "Blind packet - positive enrichment v2"
        ),
        encoding="utf-8",
        newline="\n",
    )
    write_json(out / "answer_key.json", answer_key)
    selection = {
        "created_at": utcnow(),
        "unit": UNIT,
        "primary": len(primary_ids),
        "enrich_positive": len(positives),
        "enrich_flagged": sum(1 for case in cases if case.stratum == "enrich_flagged"),
        "enrich_control": sum(1 for case in cases if case.stratum == "enrich_control"),
        "n_cases": len(cases),
        "judge_repair_in_screening": sum(
            1 for row in verdicts.values() if row.get("judge_class") == "repair"
        ),
        "judge_flagged_in_screening": sum(
            1 for row in verdicts.values() if row.get("judge_class") == "flagged"
        ),
        "judge_accepted_in_screening": sum(
            1 for row in verdicts.values() if row.get("judge_class") == "accepted"
        ),
        "judge_errors": sum(1 for row in verdicts.values() if row.get("judge_status") == "error"),
        "positive_by_chapter": {str(key): value for key, value in sorted(positive_by_chapter.items())},
        "projected_worst_case_usd": round(projection, 6),
        "remaining_cap_usd": round(remaining, 6),
        "cap_usd": args.cap_usd,
        "judge_spent_usd": args.judge_spent,
    }
    write_json(out / "selection.json", selection)
    base_manifest = read_json(out / "manifest.json")
    prepare_args = argparse.Namespace(out=str(out), cap_usd=remaining)
    prepare_manifest = pp.prepare(prepare_args)
    manifest = base_manifest
    manifest["status"] = "opus-prepared"
    manifest["opus_prepare"] = prepare_manifest
    manifest["selection"] = selection
    manifest["blind_packet_sha256"] = sha256_file(out / "blind_packet.json")
    manifest["answer_key_sha256"] = sha256_file(out / "answer_key.json")
    write_json(out / "manifest.json", manifest)
    print(json.dumps(selection, ensure_ascii=True, indent=2))
    return selection


def _assign_prefixed_ids(cases: Sequence[Any], prefix: str, seed: int) -> list[Any]:
    ordered = list(cases)
    random.Random(seed).shuffle(ordered)
    return [replace(case, opaque_id=f"{prefix}{index:03d}") for index, case in enumerate(ordered, 1)]


def extension_controls(args: argparse.Namespace) -> dict[str, Any]:
    from scripts.audit import production_positives as pp

    out = Path(args.out)
    _assert_not_live(Path(args.db))
    ext = out / "extension2"
    ext.mkdir(parents=True, exist_ok=True)
    sample = read_json(out / "sample.json")
    verdicts = {str(row["segment_id"]): row for row in read_jsonl(out / "judge_verdicts.jsonl")}
    primary_ids = set(str(sid) for sid in sample["primary_ids"])
    screening_ids = [str(sid) for sid in sample["screening_ids"]]
    labeled = set(primary_ids)
    for sid in screening_ids:
        if verdicts.get(sid, {}).get("judge_class") in ("repair", "flagged"):
            labeled.add(sid)
    pool_by_chapter: dict[str, list[str]] = defaultdict(list)
    for sid in screening_ids:
        if sid in labeled:
            continue
        if verdicts.get(sid, {}).get("judge_class") == "accepted":
            pool_by_chapter[str(verdicts[sid]["chapter_index"])].append(sid)
    weights = {chapter: len(ids) for chapter, ids in pool_by_chapter.items()}
    allocation = allocate_largest_remainder(args.count, weights)
    selected: list[str] = []
    for chapter in sorted(pool_by_chapter):
        ids = sorted(pool_by_chapter[chapter], key=lambda sid: rank(args.seed, "control2", sid))
        selected.extend(ids[: allocation.get(chapter, 0)])
    if not selected:
        raise AuditError("no judge-accepted control left to label")
    cases: list[Any] = []
    connection = _connect_ro(Path(args.db))
    try:
        for sid in selected:
            cases.append(
                _case_from_segment(connection, sid, stratum="extend_control", judge=verdicts.get(sid, {}))
            )
    finally:
        connection.close()
    cases = _assign_prefixed_ids(cases, "E", args.seed)
    remaining = max(0.0, args.cap_usd - float(args.judge_spent) - float(args.opus_spent))
    projection = _opus_projection(cases)
    while projection > remaining and len(cases) > 1:
        cases = _assign_prefixed_ids(cases[:-1], "E", args.seed)
        projection = _opus_projection(cases)
    if projection > remaining:
        raise AuditError(
            f"extension Opus worst case {projection:.2f} USD > remaining cap {remaining:.2f} USD"
        )
    packet = pp._packet_document(cases)
    packet["unit"] = UNIT
    packet["instructions"] = (
        "Evaluate only the listed case. Neighbouring context is not evaluated. "
        "Return one JSON verdict per case, without text around it."
    )
    answer_key = pp._answer_key_document(cases)
    answer_key["unit"] = UNIT
    answer_key["design"] = "extension 2 - random judge-accepted control set"
    answer_key["prevalence_note"] = (
        "These cases are a random control set of judge-accepted segments; they are "
        "not a prevalence sample and are pooled with the enrichment strata."
    )
    answer_key["cases"] = {
        opaque_id: {
            **meta,
            "primary": False,
            "screening": True,
            "judge_class": judge_class(str(meta.get("judge_severity") or "none")),
            "judge_issues": verdicts.get(str(meta.get("segment_id")), {}).get("judge_issues") or [],
        }
        for opaque_id, meta in answer_key["cases"].items()
    }
    write_json(ext / "blind_packet.json", packet)
    (ext / "blind_packet.md").write_text(
        pp._packet_markdown(cases).replace(
            "Blind packet - production judge positives", "Blind packet - extension 2 controls"
        ),
        encoding="utf-8",
        newline="\n",
    )
    write_json(ext / "answer_key.json", answer_key)
    protocol = _extension_protocol_text(args, len(selected), len(cases), projection, remaining)
    (ext / "protocol.md").write_text(protocol, encoding="utf-8", newline="\n")
    extension = {
        "created_at": utcnow(),
        "unit": UNIT,
        "reason": (
            "The main adjudication set yielded 7 Opus repairs, below the 15-repair "
            "target. Add a random control set of judge-accepted segments from the "
            "screening sample, as pre-registered in the case-control control arm."
        ),
        "count_requested": args.count,
        "count_selected": len(selected),
        "n_cases": len(cases),
        "seed": args.seed,
        "projected_worst_case_usd": round(projection, 6),
        "remaining_cap_usd": round(remaining, 6),
        "by_chapter": {chapter: len(ids) for chapter, ids in sorted(pool_by_chapter.items())},
    }
    write_json(out / "extension2.json", extension)
    prepare_manifest = pp.prepare(argparse.Namespace(out=str(ext), cap_usd=remaining))
    manifest = {
        "unit": UNIT,
        "status": "extension2-prepared",
        "created_at": extension["created_at"],
        "extension": extension,
        "protocol_sha256": sha256_text(protocol),
        "packet_sha256": sha256_file(ext / "blind_packet.json"),
        "answer_key_sha256": sha256_file(ext / "answer_key.json"),
        "prepare": prepare_manifest,
    }
    write_json(ext / "manifest.json", manifest)
    print(json.dumps(extension, ensure_ascii=True, indent=2))
    return extension


def _extension_protocol_text(
    args: argparse.Namespace, selected: int, n_cases: int, projection: float, remaining: float
) -> str:
    return f"""# Pre-registration - extension 2 random controls

Written: {utcnow()}
Unit: `{UNIT}`

The main adjudication set (primary random 100, all judge repair candidates and
all judge minor candidates) yielded **7 Opus repairs** after 218 scored cases.
This is below the 15-repair target and too small for stable calibration.

The pre-registered case-control design includes a random control set among
judge non-positive screening segments. This extension applies that control arm
to search for under-called positives.

- Pool: judge `accepted` screening segments not already in the primary sample
  and not already labelled (judge repair and judge minor were all labelled).
- Requested: {args.count}; selected: {selected}; adjudication cases: {n_cases}.
- Stratified by chapter, proportional allocation, seed `{args.seed}`, ascending
  `sha256("{args.seed}:control2:<segment_id>")`.
- Blind packet, Opus `{OPUS_MODEL}`, reasoning `{OPUS_REASONING}`,
  `max_tokens={OPUS_MAX_TOKEN}`, seed `{args.seed}`, strict JSON schema,
  temperature omitted, batch <= {OPUS_BATCH_SIZE}, one attempt.
- Opus worst-case projection: {projection:.2f} USD; remaining cap:
  {remaining:.2f} USD; total project cap {OPUS_CAP_USD:.2f} USD.
- These cases are an enrichment control arm: no prevalence claim.
- No production write, no model registration, no production `llm_calls` row.
"""


def opus_run(args: argparse.Namespace) -> dict[str, Any]:
    from scripts.audit import production_positives as pp

    out = Path(args.out)
    _assert_not_live(Path(args.db))
    env = _load_env(args.env_file)
    secret_file = Path(args.secret_file) if args.secret_file else None
    if secret_file is not None and secret_file.exists():
        env["FACTORY_SECRET_KEY"] = secret_file.read_text(encoding="utf-8").strip()
    _, api_key = _backend_credentials(Path(args.db), env)
    key_path = Path(args.key_file)
    key_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.write_text(api_key, encoding="utf-8")
    _chmod(key_path, 0o600)
    os.environ["TF_KEY_FILE"] = str(key_path)
    try:
        run_args = argparse.Namespace(out=str(out), cap_usd=args.cap_usd, timeout=args.timeout)
        summary = pp.run(run_args)
    finally:
        key_path.unlink(missing_ok=True)
    manifest = read_json(out / "manifest.json")
    manifest["status"] = "opus-run"
    manifest["opus_run"] = summary
    manifest["opus_raw_sha256"] = sha256_file(out / "raw.jsonl")
    manifest["opus_responses_sha256"] = sha256_file(out / "responses.jsonl")
    write_json(out / "manifest.json", manifest)
    print(json.dumps(summary, ensure_ascii=True, indent=2))
    return summary


def _wilson_ci(successes: int, total: int, z: float = 1.959963984540054) -> dict[str, float | None]:
    if total <= 0:
        return {"low": None, "high": None}
    p = successes / total
    denominator = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denominator
    margin = z * ((p * (1 - p) / total + z * z / (4 * total * total)) ** 0.5) / denominator
    return {"low": round(max(0.0, centre - margin), 6), "high": round(min(1.0, centre + margin), 6)}


def score(args: argparse.Namespace) -> dict[str, Any]:
    from scripts.audit import production_positives as pp
    from scripts.audit.judge_second_rater import binary_metrics, cohen_kappa, confusion_matrix

    out = Path(args.out)
    sources = [(out, "main")] + [(Path(path), Path(path).name) for path in (args.extra or [])]
    records: list[dict[str, Any]] = []
    missing: list[str] = []
    n_key_cases = 0
    packet_counts: dict[str, dict[str, int]] = {}
    judge_by_segment = {str(row["segment_id"]): row for row in read_jsonl(out / "judge_verdicts.jsonl")}
    for source, packet in sources:
        answer_key = read_json(source / "answer_key.json")
        response_rows = read_jsonl(source / "responses.jsonl")
        n_key_cases += len(answer_key["cases"])
        answers: dict[str, dict[str, Any]] = {}
        for row in response_rows:
            for answer in row.get("answers") or []:
                if isinstance(answer, dict) and isinstance(answer.get("id"), str):
                    answers[answer["id"]] = answer
        packet_counts[packet] = {"key_cases": len(answer_key["cases"]), "scored": 0}
        for opaque_id, meta in answer_key["cases"].items():
            answer = answers.get(opaque_id)
            if answer is None:
                missing.append(f"{packet}:{opaque_id}")
                continue
            packet_counts[packet]["scored"] += 1
            judge_severity = str(meta.get("judge_severity") or "none")
            opus_severity = str(answer.get("severity") or "none")
            records.append(
                {
                    "packet": packet,
                    "opaque_id": opaque_id,
                    "segment_id": meta.get("segment_id"),
                    "chapter_index": meta.get("chapter_index"),
                    "segment_index": meta.get("segment_index"),
                    "stratum": meta.get("stratum"),
                    "primary": bool(meta.get("primary")),
                    "screening": bool(meta.get("screening")),
                    "source_sha256": meta.get("source_sha256"),
                    "target_sha256": meta.get("target_sha256"),
                    "translation_id": meta.get("translation_id"),
                    "translation_status": meta.get("translation_status"),
                    "translation_model": meta.get("translation_model"),
                    "judge_severity": judge_severity,
                    "judge_class": judge_class(judge_severity),
                    "judge_primary_category": meta.get("judge_primary_category"),
                    "judge_issues": meta.get("judge_issues") or [],
                    "judge_model": (judge_by_segment.get(str(meta.get("segment_id")), {}) or {}).get(
                        "judge_model"
                    ),
                    "judge_prompt_version": (judge_by_segment.get(str(meta.get("segment_id")), {}) or {}).get(
                        "prompt_version"
                    ),
                    "judge_audit_id": (judge_by_segment.get(str(meta.get("segment_id")), {}) or {}).get(
                        "audit_id"
                    ),
                    "opus_model": OPUS_MODEL,
                    "label_source": "opus_blind",
                    "opus_decision": str(answer.get("decision") or "accept"),
                    "opus_class": pp._opus_class(answer),
                    "opus_severity": opus_severity,
                    "opus_category": str(answer.get("category") or "none"),
                    "opus_major_defect": str(answer.get("major_defect") or "no"),
                    "opus_consistent": bool(answer.get("consistent", True)),
                    "opus_comment": str(answer.get("comment") or ""),
                }
            )
    write_jsonl(out / "labels.jsonl", records)
    csv_lines = [
        "packet,opaque_id,segment_id,stratum,primary,judge_class,judge_severity,"
        "opus_class,opus_severity,opus_category,opus_decision,source_sha256,target_sha256"
    ]
    for record in records:
        csv_lines.append(
            ",".join(
                [
                    str(record["packet"]),
                    str(record["opaque_id"]),
                    str(record["segment_id"]),
                    str(record["stratum"]),
                    str(record["primary"]).lower(),
                    str(record["judge_class"]),
                    str(record["judge_severity"]),
                    str(record["opus_class"]),
                    str(record["opus_severity"]),
                    str(record["opus_category"]),
                    str(record["opus_decision"]),
                    str(record["source_sha256"]),
                    str(record["target_sha256"]),
                ]
            )
        )
    (out / "labels.csv").write_text("\n".join(csv_lines) + "\n", encoding="utf-8", newline="\n")
    pairs = [(record["judge_class"], record["opus_class"]) for record in records]
    binary_pairs = [
        (
            "repair" if record["judge_class"] == "repair" else "other",
            "repair" if record["opus_class"] == "repair" else "other",
        )
        for record in records
    ]
    severity_pairs = [(record["judge_severity"], record["opus_severity"]) for record in records]
    primary = [record for record in records if record["primary"]]
    enrichment = [record for record in records if not record["primary"]]
    opus_counts = Counter(record["opus_class"] for record in records)
    judge_counts = Counter(record["judge_class"] for record in records)
    primary_opus = Counter(record["opus_class"] for record in primary)
    enrichment_opus = Counter(record["opus_class"] for record in enrichment)
    judge_repair_records = [record for record in records if record["judge_class"] == "repair"]
    judge_nonrepair_records = [record for record in records if record["judge_class"] != "repair"]
    result = {
        "created_at": utcnow(),
        "unit": UNIT,
        "n_key_cases": n_key_cases,
        "n_scored": len(records),
        "missing_case_ids": missing,
        "packets": packet_counts,
        "design": "primary random + case-control enrichment",
        "class_balance": {
            "opus": {name: opus_counts.get(name, 0) for name in CLASSES},
            "judge": {name: judge_counts.get(name, 0) for name in CLASSES},
        },
        "opus_repair_count": opus_counts.get("repair", 0),
        "judge_repair_count": judge_counts.get("repair", 0),
        "primary": {
            "n": len(primary),
            "opus": {name: primary_opus.get(name, 0) for name in CLASSES},
            "judge": {
                name: sum(1 for record in primary if record["judge_class"] == name) for name in CLASSES
            },
            "opus_repair_wilson_ci": _wilson_ci(primary_opus.get("repair", 0), len(primary)),
        },
        "enrichment": {
            "n": len(enrichment),
            "opus": {name: enrichment_opus.get(name, 0) for name in CLASSES},
            "judge": {
                name: sum(1 for record in enrichment if record["judge_class"] == name) for name in CLASSES
            },
        },
        "judge_vs_opus": {
            "three_class": {
                "pairs": pairs,
                "kappa": cohen_kappa(pairs, classes=CLASSES),
                "accuracy": (
                    sum(1 for judge, opus in pairs if judge == opus) / len(pairs) if pairs else None
                ),
                "confusion": confusion_matrix(pairs, classes=CLASSES),
            },
            "repair_binary": {
                **binary_metrics(binary_pairs, positive="repair"),
                "kappa": cohen_kappa(binary_pairs, classes=("repair", "other")),
            },
            "severity_exact_agreement": (
                sum(1 for judge, opus in severity_pairs if judge == opus) / len(severity_pairs)
                if severity_pairs
                else None
            ),
        },
        "judge_positive_yield": {
            "judge_repair_n": len(judge_repair_records),
            "opus_repair": sum(1 for record in judge_repair_records if record["opus_class"] == "repair"),
            "opus_flagged": sum(1 for record in judge_repair_records if record["opus_class"] == "flagged"),
            "opus_accepted": sum(1 for record in judge_repair_records if record["opus_class"] == "accepted"),
            "judge_nonrepair_n": len(judge_nonrepair_records),
            "opus_repair_among_judge_nonrepair": sum(
                1 for record in judge_nonrepair_records if record["opus_class"] == "repair"
            ),
        },
    }
    write_json(out / "score.json", result)
    for source, packet in sources[1:]:
        packet_manifest_path = source / "manifest.json"
        if packet_manifest_path.exists():
            packet_manifest = read_json(packet_manifest_path)
            packet_manifest["status"] = "scored"
            packet_manifest["n_scored"] = packet_counts[packet]["scored"]
            packet_manifest["class_balance"] = {
                name: sum(
                    1 for record in records if record["packet"] == packet and record["opus_class"] == name
                )
                for name in CLASSES
            }
            write_json(packet_manifest_path, packet_manifest)
    (out / "summary.md").write_text(_summary_markdown(result), encoding="utf-8", newline="\n")
    manifest = read_json(out / "manifest.json")
    manifest["status"] = "scored"
    manifest["score_sha256"] = sha256_file(out / "score.json")
    manifest["labels_sha256"] = sha256_file(out / "labels.jsonl")
    manifest["files"] = {
        name: sha256_file(out / name)
        for name in (
            "protocol.md",
            "sample.json",
            "judge_payloads.jsonl",
            "judge_raw.jsonl",
            "judge_verdicts.jsonl",
            "judge_calls.json",
            "blind_packet.json",
            "blind_packet.md",
            "answer_key.json",
            "selection.json",
            "payloads.jsonl",
            "batches.json",
            "raw.jsonl",
            "responses.jsonl",
            "responses.csv",
            "run_summary.json",
            "labels.jsonl",
            "labels.csv",
            "score.json",
            "summary.md",
            "stage.json",
            "provenance.md",
            "extension.json",
            "extension2.json",
            "extension2/protocol.md",
            "extension2/blind_packet.json",
            "extension2/answer_key.json",
            "extension2/blind_packet.md",
            "extension2/payloads.jsonl",
            "extension2/batches.json",
            "extension2/raw.jsonl",
            "extension2/responses.jsonl",
            "extension2/responses.csv",
            "extension2/run_summary.json",
            "extension2/manifest.json",
        )
    }
    manifest["counts"] = {
        "eligible": manifest.get("eligible_count"),
        "screening": manifest.get("screening_count"),
        "primary": manifest.get("primary_count"),
        "opus_cases": len(records),
        "opus_repairs": opus_counts.get("repair", 0),
        "judge_repairs": judge_counts.get("repair", 0),
    }
    write_json(out / "manifest.json", manifest)
    print(
        json.dumps(
            {key: result[key] for key in ("n_scored", "class_balance", "opus_repair_count")},
            ensure_ascii=True,
            indent=2,
        )
    )
    return result


def _summary_markdown(result: Mapping[str, Any]) -> str:
    opus = result["class_balance"]["opus"]
    judge = result["class_balance"]["judge"]
    primary = result["primary"]
    enrichment = result["enrichment"]
    agreement = result["judge_vs_opus"]
    binary = agreement["repair_binary"]
    yield_block = result["judge_positive_yield"]
    ci = primary["opus_repair_wilson_ci"]
    primary_rate = f"{primary['opus']['repair'] / primary['n']:.3f}" if primary["n"] else "n/a"
    missing = ", ".join(result["missing_case_ids"]) if result["missing_case_ids"] else "none"
    lines = [
        "# Positive enrichment v2 - blind Opus labels",
        "",
        f"## Class balance (n = {result['n_scored']})",
        "",
        f"- Opus: accepted {opus['accepted']}, flagged {opus['flagged']}, repair {opus['repair']}.",
        f"- Judge: accepted {judge['accepted']}, flagged {judge['flagged']}, repair {judge['repair']}.",
        f"- Opus repairs: **{result['opus_repair_count']}**; judge repairs: {result['judge_repair_count']}.",
        f"- Packets: {result.get('packets')}.",
        "",
        f"## Primary random stratum (n = {primary['n']})",
        "",
        f"- Opus: accepted {primary['opus']['accepted']}, flagged {primary['opus']['flagged']},",
        f"  repair {primary['opus']['repair']}.",
        f"- Opus repair rate: {primary['opus']['repair']}/{primary['n']} = {primary_rate}",
        f"  (95% Wilson {ci['low']}-{ci['high']}).",
        "- This stratum is the only prevalence-style estimate.",
        "",
        f"## Enrichment stratum (n = {enrichment['n']}, case-control)",
        "",
        f"- Opus: accepted {enrichment['opus']['accepted']}, flagged {enrichment['opus']['flagged']},",
        f"  repair {enrichment['opus']['repair']}.",
        f"- Judge: accepted {enrichment['judge']['accepted']}, flagged {enrichment['judge']['flagged']},",
        f"  repair {enrichment['judge']['repair']}.",
        "- No prevalence is claimed from this stratum.",
        "",
        "## Judge vs Opus",
        "",
        f"- Three-class kappa: {agreement['three_class']['kappa']};",
        f"  accuracy: {agreement['three_class']['accuracy']}.",
        f"- Repair binary: kappa {binary['kappa']}; sensitivity {binary['sensitivity']},",
        f"  specificity {binary['specificity']}, PPV {binary['ppv']}, NPV {binary['npv']},",
        f"  accuracy {binary['accuracy']}.",
        f"- Severity exact agreement: {agreement['severity_exact_agreement']}.",
        f"- Judge repair candidates: {yield_block['judge_repair_n']}, "
        f"Opus repair {yield_block['opus_repair']}, flagged {yield_block['opus_flagged']},",
        f"  accepted {yield_block['opus_accepted']}.",
        f"- Opus repairs among judge non-repairs: "
        f"{yield_block['opus_repair_among_judge_nonrepair']}/{yield_block['judge_nonrepair_n']}.",
        "",
        "## Missing cases",
        "",
        f"{missing}.",
        "",
    ]
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    sub = parser.add_subparsers(dest="command", required=True)

    stage_parser = sub.add_parser("stage")
    stage_parser.add_argument("--live-db", default=str(LIVE_DB))
    stage_parser.add_argument("--dest", default=str(DEFAULT_DB))
    stage_parser.add_argument("--out", default=str(DEFAULT_OUT))

    select_parser = sub.add_parser("select")
    select_parser.add_argument("--db", default=str(DEFAULT_DB))
    select_parser.add_argument("--exclude", required=True)
    select_parser.add_argument("--per-chapter", type=int, default=SCREEN_PER_CHAPTER)
    select_parser.add_argument("--primary-n", type=int, default=PRIMARY_N)
    select_parser.add_argument("--seed", type=int, default=SEED)
    select_parser.add_argument("--out", default=str(DEFAULT_OUT))

    judge_parser = sub.add_parser("judge")
    judge_parser.add_argument("--db", default=str(DEFAULT_DB))
    judge_parser.add_argument("--prompts", default="prompts")
    judge_parser.add_argument("--out", default=str(DEFAULT_OUT))
    judge_parser.add_argument("--env-file", default=None)
    judge_parser.add_argument("--secret-file", default=None)
    judge_parser.add_argument("--cap-usd", type=float, default=JUDGE_CAP_USD)
    judge_parser.add_argument("--concurrency", type=int, default=JUDGE_CONCURRENCY)

    prepare_parser = sub.add_parser("opus-prepare")
    prepare_parser.add_argument("--db", default=str(DEFAULT_DB))
    prepare_parser.add_argument("--out", default=str(DEFAULT_OUT))
    prepare_parser.add_argument("--seed", type=int, default=SEED)
    prepare_parser.add_argument("--max-cases", type=int, default=MAX_OPUS_CASES)
    prepare_parser.add_argument("--include-flagged", action="store_true")
    prepare_parser.add_argument("--drop-stratum", default=None)
    prepare_parser.add_argument("--cap-usd", type=float, default=OPUS_CAP_USD)
    prepare_parser.add_argument("--judge-spent", type=float, required=True)

    run_parser = sub.add_parser("opus-run")
    run_parser.add_argument("--db", default=str(DEFAULT_DB))
    run_parser.add_argument("--out", default=str(DEFAULT_OUT))
    run_parser.add_argument("--env-file", default=None)
    run_parser.add_argument("--secret-file", default=None)
    run_parser.add_argument(
        "--key-file",
        default=os.environ.get("TF_OPUS_KEY_FILE", "pe2-opus-key"),
    )
    run_parser.add_argument("--cap-usd", type=float, required=True)
    run_parser.add_argument("--timeout", type=int, default=300)

    extension_parser = sub.add_parser("extension-controls")
    extension_parser.add_argument("--db", default=str(DEFAULT_DB))
    extension_parser.add_argument("--out", default=str(DEFAULT_OUT))
    extension_parser.add_argument("--count", type=int, required=True)
    extension_parser.add_argument("--seed", type=int, default=EXTENSION_SEED)
    extension_parser.add_argument("--cap-usd", type=float, default=OPUS_CAP_USD)
    extension_parser.add_argument("--judge-spent", type=float, required=True)
    extension_parser.add_argument("--opus-spent", type=float, required=True)

    score_parser = sub.add_parser("score")
    score_parser.add_argument("--out", default=str(DEFAULT_OUT))
    score_parser.add_argument("--extra", action="append", default=[])
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "stage":
        stage(args)
    elif args.command == "select":
        select(args)
    elif args.command == "judge":
        asyncio.run(judge(args))
    elif args.command == "opus-prepare":
        opus_prepare(args)
    elif args.command == "opus-run":
        opus_run(args)
    elif args.command == "extension-controls":
        extension_controls(args)
    elif args.command == "score":
        score(args)
    else:
        parser.error(f"unknown command {args.command}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
