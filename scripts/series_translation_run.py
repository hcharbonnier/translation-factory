"""Series multi-arc translation runner (isolated DB, capped LLM budget).

Runs the production translation and audit stages on the seven-work series corpus
(w001-w007), sequentially, against an isolated copy of the ingested corpus DB.
The configured dev database is never opened for writes: the source corpus DB is
copied with SQLite's backup API and ``FACTORY_DB_URL`` points at the copy.

What the runner records per work: translated segments per chapter, deterministic
QA findings (blocking/warning), consultative judge flags, audit findings and
rounds, targeted repairs, calls, recorded and estimated cost, and errors. It also
observes the prompts actually sent by the gateway (in memory only) to prove that
w002-w007 translation windows carry the prior work summary and that no other
work's summary or source text leaks into them.

LLM configuration is normalised in the isolated DB only: every role is assigned
the single target model, thinking disabled, output mode preserved. The change is
recorded in ``evidence.json``; the API key is never read or printed by this
script (the gateway decrypts the backend key with ``FACTORY_SECRET_KEY``).

Typical run (from the repository root, with the project environment):

    python scripts/series_translation_run.py --fresh \
        --source-db <local-repo>/AppData/Local/Temp/kilo/tf-series-ingest/factory.db \
        --run-dir <local-repo>/AppData/Local/Temp/kilo/tf-series-translate \
        --max-calls 300 --max-usd 15

Dry setup only (copy DB, normalise roles/settings, no LLM call):

    python scripts/series_translation_run.py --fresh --dry-run

The cap is checked before every logical LLM call against the isolated DB's
``llm_calls`` table, counting only calls made after the run baseline. The USD
guard uses the larger of the recorded cost and a token-based estimate from the
model card, because a model absent from the SDK cost map is recorded as 0 USD.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE_DB = (
    Path(tempfile.gettempdir()) / "kilo" / "tf-series-ingest" / "factory.db"
)
DEFAULT_RUN_DIR = Path(tempfile.gettempdir()) / "kilo" / "tf-series-translate"
TARGET_MODEL = "deepseek/deepseek-v4.1-flash-1017"
DEFAULT_WORKS = "w001,w002,w003,w004,w005,w006,w007"
DEFAULT_MAX_CALLS = 300
DEFAULT_MAX_USD = 15.0


def _main_repo_root() -> Path:
    """Worktree layout: <main>/.kilo/worktrees/<name>."""
    if ROOT.parent.name == "worktrees" and ROOT.parent.parent.name == ".kilo":
        return ROOT.parents[2]
    return ROOT


MAIN_REPO_ROOT = _main_repo_root()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Translate the seven-work series corpus in an isolated DB."
    )
    parser.add_argument("--source-db", type=Path, default=DEFAULT_SOURCE_DB)
    parser.add_argument("--run-dir", type=Path, default=DEFAULT_RUN_DIR)
    parser.add_argument("--works", default=DEFAULT_WORKS)
    parser.add_argument(
        "--chapters",
        type=int,
        default=3,
        help="Translate the first N chapters of each work (default 3).",
    )
    parser.add_argument(
        "--only-chapters",
        default="",
        help=(
            "Comma-separated global chapter indexes (w001 uses 1-3, w002 4-6, ...); "
            "overrides --chapters."
        ),
    )
    parser.add_argument(
        "--no-delta",
        action="store_true",
        help="Disable the delta extractor sweep and its bounded retranslation (budget).",
    )
    parser.add_argument("--max-calls", type=int, default=DEFAULT_MAX_CALLS)
    parser.add_argument("--max-usd", type=float, default=DEFAULT_MAX_USD)
    parser.add_argument(
        "--fresh",
        action="store_true",
        help="Re-copy the source DB and reset the run baseline.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Copy/configure the isolated DB only; make no LLM call.",
    )
    parser.add_argument(
        "--evidence-only",
        action="store_true",
        help=(
            "Recompute series-context evidence (prior block, context hashes, leaks) "
            "from the isolated DB; make no LLM call."
        ),
    )
    parser.add_argument(
        "--skip-audit",
        action="store_true",
        help="Run translation only (smoke). Audit is part of the full run.",
    )
    parser.add_argument(
        "--target-model",
        default=TARGET_MODEL,
        help="Model assigned to every role in the isolated DB.",
    )
    return parser.parse_args()


# ---------------------------------------------------------------------------
# Pure helpers (unit-tested without a database or a model)
# ---------------------------------------------------------------------------


def _sqlite_path(url: str | None) -> Path | None:
    if not url or not url.startswith("sqlite"):
        return None
    marker = "///"
    if marker not in url:
        return None
    return Path(url.split(marker, 1)[1])


def _safe_db_label(url: str | None) -> str:
    """No credentials in logs: SQLite paths are safe, other URLs are redacted."""
    if not url:
        return "<unset>"
    path = _sqlite_path(url)
    return f"sqlite:{path}" if path is not None else "<non-sqlite>"


def _configured_db_url() -> str | None:
    value = os.environ.get("FACTORY_DB_URL")
    if value:
        return value
    env_path = ROOT / ".env"
    if env_path.is_file():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            if line.startswith("FACTORY_DB_URL="):
                return line.split("=", 1)[1].strip()
    return None


def _configured_db_paths(url: str | None) -> list[Path]:
    path = _sqlite_path(url)
    if path is None:
        return []
    if path.is_absolute():
        return [path]
    roots = [ROOT]
    if MAIN_REPO_ROOT != ROOT:
        roots.append(MAIN_REPO_ROOT)
    return [root / path for root in roots]


def _db_fingerprint(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {"path": None, "exists": False}
    try:
        stat = path.stat()
    except OSError:
        return {"path": str(path), "exists": False}
    return {
        "path": str(path),
        "exists": True,
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
    }


def _normalize_for_match(text: str) -> str:
    """Whitespace-free form used to test substring presence in prompts."""
    return "".join(text.split())


def _fold_for_match(text: str) -> str:
    """Accent- and case-insensitive whitespace-free form for label/head checks."""
    import unicodedata

    text = (
        text.replace("Œ", "OE")
        .replace("œ", "oe")
        .replace("Æ", "AE")
        .replace("æ", "ae")
        .replace("ß", "ss")
    )
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return "".join(stripped.split()).casefold()


def _prompt_head(text: str, size: int = 160) -> str:
    return _normalize_for_match(text)[:size]


def _prior_label(kind: str | None) -> str:
    label = (
        "RÉSUMÉ DE L'UNIVERS PARTAGÉ"
        if kind == "same_universe"
        else "RÉSUMÉ DE L'ŒUVRE PRÉCÉDENTE"
    )
    return _fold_for_match(label)


def _prior_probes(text: str, size: int = 160) -> tuple[str, ...]:
    """Head/middle/tail probes: the assembler may keep a middle excerpt only."""
    normalized = _normalize_for_match(text)
    if not normalized:
        return ()
    if len(normalized) <= size:
        return (normalized,)
    middle_start = max(0, len(normalized) // 2 - size // 2)
    probes = {
        normalized[:size],
        normalized[middle_start : middle_start + size],
        normalized[-size:],
    }
    return tuple(probe for probe in sorted(probes) if len(probe) >= 40)


def _context_hash_record(recomputed: str, stored: list[str]) -> dict[str, Any]:
    stored_set = set(stored)
    return {
        "recomputed": recomputed,
        "stored": sorted(stored_set),
        "matches": bool(recomputed) and recomputed in stored_set,
    }


def _missing_artifact_row_ids(
    rows: list[tuple[int, str | None]], exists: Callable[[str], bool]
) -> list[int]:
    """Cache rows whose payload artifact is gone (DB copied without its store)."""
    return [
        row_id
        for row_id, payload_ref in rows
        if payload_ref and not exists(payload_ref)
    ]


def _failed_work_record(
    work_id: str, error: str, observer: PromptObserver
) -> dict[str, Any]:
    return {
        "work_id": work_id,
        "error": error,
        "series_context": observer.summary(),
        "fatal": True,
    }


def _evidence_paths(run_dir: Path, stamp: str) -> tuple[Path, Path]:
    return run_dir / "evidence.json", run_dir / f"evidence-{stamp}.json"


def _filter_leak_heads(
    work_id: str, leak_heads: dict[str, str], prior_head: str
) -> dict[str, str]:
    """Drop the current work's own heads and the allowed prior summary.

    A work summary is reused as the prior summary of the next work, so a label
    such as ``prior:w002`` can carry the current work's own summary text. The
    filter compares heads, not labels, to avoid that false positive.
    """
    allowed = {
        _fold_for_match(leak_heads.get(f"summary:{work_id}", "")),
        _fold_for_match(leak_heads.get(f"source:{work_id}", "")),
        _fold_for_match(prior_head),
    }
    return {
        label: head
        for label, head in leak_heads.items()
        if head and _fold_for_match(head) not in allowed
    }


def _messages_text(messages: Any) -> str:
    parts: list[str] = []
    if isinstance(messages, list):
        for message in messages:
            if isinstance(message, dict):
                content = message.get("content")
            else:
                content = getattr(message, "content", None)
            if content is not None:
                parts.append(str(content))
    return "\n".join(parts)


def _is_translation_window(text: str) -> bool:
    """Translation windows carry the source-window block; metadata calls do not."""
    normalized = _normalize_for_match(text)
    return "FEN" in normalized and "SOURCE" in normalized


def _cap_reason(calls: int, usd: float, max_calls: int, max_usd: float) -> str | None:
    if calls >= max_calls:
        return f"call cap reached: {calls} >= {max_calls}"
    if usd >= max_usd:
        return f"USD cap reached: {usd:.4f} >= {max_usd:.4f}"
    return None


def _stage_params(args: argparse.Namespace) -> dict[str, Any]:
    params: dict[str, Any] = {}
    raw = str(getattr(args, "only_chapters", "") or "").strip()
    if raw:
        params["only_chapters"] = [int(item) for item in raw.split(",") if item.strip()]
    else:
        params["chapters"] = int(args.chapters)
    if bool(getattr(args, "no_delta", False)):
        params["delta_sweep"] = False
    return params


def _is_credit_error(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(
        marker in text
        for marker in (
            "402",
            "insufficient credit",
            "insufficient_quota",
            "payment required",
            "out of credits",
            "credit balance",
        )
    )


def _copy_sqlite(source: Path, dest: Path) -> None:
    """Consistent copy through the SQLite backup API; source stays read-only."""
    if dest.exists():
        dest.unlink()
    for suffix in ("-wal", "-shm"):
        sidecar = dest.with_name(dest.name + suffix)
        if sidecar.exists():
            sidecar.unlink()
    dest.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True)
    try:
        out = sqlite3.connect(str(dest))
        try:
            src.backup(out)
        finally:
            out.close()
    finally:
        src.close()


@dataclass
class RoleChange:
    role: str
    old_model: str
    new_model: str
    old_thinking: bool | None
    new_thinking: bool | None
    old_output_mode: str | None
    new_output_mode: str


@dataclass
class RoleScan:
    calls: int = 0
    window_calls: int = 0
    window_with_prior: int = 0
    other_calls: int = 0
    other_with_prior: int = 0
    prior_label_hits: int = 0
    prior_probe_hits: int = 0
    leaks: dict[str, int] = field(default_factory=dict)


class PromptObserver:
    """In-memory scan of the messages actually sent (never persisted).

    The prior-work summary is clipped by the prefix budget before rendering, so a
    probe built from the full summary head can miss a real series block. The
    observer therefore treats the prior block label as the primary signal and
    keeps head/middle/tail probes only as supporting evidence.
    """

    def __init__(
        self,
        work_id: str,
        prior_head: str,
        leak_heads: dict[str, str],
        *,
        prior_label: str = "",
        prior_probes: tuple[str, ...] = (),
    ) -> None:
        self.work_id = work_id
        self.prior_head = _fold_for_match(prior_head)
        self.prior_label = _fold_for_match(prior_label) if prior_label else ""
        self.prior_probes = tuple(
            _fold_for_match(probe) for probe in prior_probes if probe
        )
        self.leak_heads = {
            label: _fold_for_match(head) for label, head in leak_heads.items() if head
        }
        self.by_role: dict[str, RoleScan] = {}

    def observe(self, role: str, messages: Any) -> None:
        scan = self.by_role.setdefault(role, RoleScan())
        raw_text = _messages_text(messages)
        text = _normalize_for_match(raw_text)
        folded = _fold_for_match(raw_text)
        label_hit = bool(self.prior_label) and self.prior_label in folded
        probe_hit = any(probe in folded for probe in self.prior_probes)
        head_hit = bool(self.prior_head) and self.prior_head in folded
        has_prior = label_hit or probe_hit or head_hit
        is_window = _is_translation_window(text)
        scan.calls += 1
        scan.prior_label_hits += int(label_hit)
        scan.prior_probe_hits += int(probe_hit)
        if is_window:
            scan.window_calls += 1
            if has_prior:
                scan.window_with_prior += 1
        else:
            scan.other_calls += 1
            if has_prior:
                scan.other_with_prior += 1
        for label, head in self.leak_heads.items():
            if head in folded:
                scan.leaks[label] = scan.leaks.get(label, 0) + 1

    def summary(self) -> dict[str, Any]:
        return {
            "work_id": self.work_id,
            "roles": {
                role: {
                    "calls": scan.calls,
                    "window_calls": scan.window_calls,
                    "window_with_prior": scan.window_with_prior,
                    "other_calls": scan.other_calls,
                    "other_with_prior": scan.other_with_prior,
                    "prior_label_hits": scan.prior_label_hits,
                    "prior_probe_hits": scan.prior_probe_hits,
                    "leaks": scan.leaks,
                }
                for role, scan in sorted(self.by_role.items())
            },
            "window_calls_without_prior": sum(
                max(0, scan.window_calls - scan.window_with_prior)
                for scan in self.by_role.values()
            ),
            "leak_hits": sum(sum(scan.leaks.values()) for scan in self.by_role.values()),
        }


class GlobalCap:
    """Hard cap over new calls and cost since the run baseline."""

    def __init__(
        self,
        baseline_calls: int,
        baseline_usd: float,
        baseline_input_tokens: int,
        baseline_output_tokens: int,
        baseline_cached_tokens: int,
        max_calls: int,
        max_usd: float,
        pricing: dict[str, float] | None,
    ) -> None:
        self.baseline_calls = baseline_calls
        self.baseline_usd = baseline_usd
        self.baseline_input_tokens = baseline_input_tokens
        self.baseline_output_tokens = baseline_output_tokens
        self.baseline_cached_tokens = baseline_cached_tokens
        self.max_calls = max_calls
        self.max_usd = max_usd
        self.pricing = pricing or {}

    async def guard(self, session: Any) -> tuple[int, float]:
        from sqlalchemy import func, select

        from factory.db.orm import LlmCall
        from factory.llm.budget import BudgetExceeded

        row = (
            await session.execute(
                select(
                    func.count(LlmCall.id),
                    func.coalesce(func.sum(LlmCall.cost_usd), 0.0),
                    func.coalesce(func.sum(LlmCall.input_tokens), 0),
                    func.coalesce(func.sum(LlmCall.output_tokens), 0),
                    func.coalesce(func.sum(LlmCall.cached_tokens), 0),
                )
            )
        ).one()
        calls = int(row[0]) - self.baseline_calls
        recorded = float(row[1]) - self.baseline_usd
        input_tokens = int(row[2]) - self.baseline_input_tokens
        output_tokens = int(row[3]) - self.baseline_output_tokens
        cached_tokens = int(row[4]) - self.baseline_cached_tokens
        estimated = 0.0
        if self.pricing:
            billed_input = max(0, input_tokens - max(0, cached_tokens))
            estimated = (
                billed_input * self.pricing.get("input", 0.0)
                + max(0, cached_tokens) * self.pricing.get("cache_read", 0.0)
                + output_tokens * self.pricing.get("output", 0.0)
            ) / 1_000_000.0
        usd = max(recorded, estimated)
        reason = _cap_reason(calls, usd, self.max_calls, self.max_usd)
        if reason is not None:
            raise BudgetExceeded(reason)
        return calls, usd


class ObservedCappedGateway:
    def __init__(
        self,
        inner: Any,
        cap: GlobalCap,
        observer: PromptObserver,
        work_id: str,
    ) -> None:
        self._inner = inner
        self._cap = cap
        self._observer = observer
        self._work_id = work_id

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def complete_resilient(self, **kwargs: Any) -> Any:
        calls, usd = await self._cap.guard(kwargs["session"])
        role = kwargs["plan"].role
        self._observer.observe(role, kwargs["plan"].messages)
        print(
            f"[llm] {self._work_id} call #{calls + 1} usd~={usd:.6f} role={role}",
            flush=True,
        )
        return await self._inner.complete_resilient(**kwargs)

    async def complete(self, **kwargs: Any) -> Any:
        calls, usd = await self._cap.guard(kwargs["session"])
        role = kwargs["role"]
        self._observer.observe(role, kwargs["messages"])
        print(
            f"[llm] {self._work_id} call #{calls + 1} usd~={usd:.6f} role={role}",
            flush=True,
        )
        return await self._inner.complete(**kwargs)

    async def complete_text(self, **kwargs: Any) -> Any:
        calls, usd = await self._cap.guard(kwargs["session"])
        role = kwargs["role"]
        self._observer.observe(role, kwargs["messages"])
        print(
            f"[llm] {self._work_id} call #{calls + 1} usd~={usd:.6f} role={role}",
            flush=True,
        )
        return await self._inner.complete_text(**kwargs)


# ---------------------------------------------------------------------------
# Database configuration and evidence
# ---------------------------------------------------------------------------


async def _call_totals(session: Any) -> dict[str, Any]:
    from sqlalchemy import func, select

    from factory.db.orm import LlmCall

    row = (
        await session.execute(
            select(
                func.count(LlmCall.id),
                func.coalesce(func.sum(LlmCall.cost_usd), 0.0),
                func.coalesce(func.sum(LlmCall.input_tokens), 0),
                func.coalesce(func.sum(LlmCall.output_tokens), 0),
                func.coalesce(func.sum(LlmCall.cached_tokens), 0),
            )
        )
    ).one()
    return {
        "calls": int(row[0]),
        "usd": float(row[1]),
        "input_tokens": int(row[2]),
        "output_tokens": int(row[3]),
        "cached_tokens": int(row[4]),
    }


def _model_pricing(raw: str | None) -> dict[str, float] | None:
    """Per-million prices from the stored model card (models_dev first)."""
    if not raw:
        return None
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return None
    models_dev = payload.get("models_dev") if isinstance(payload, dict) else None
    cost = models_dev.get("cost") if isinstance(models_dev, dict) else None
    if not isinstance(cost, dict):
        return None
    try:
        return {
            "input": float(cost.get("input", 0.0)),
            "output": float(cost.get("output", 0.0)),
            "cache_read": float(cost.get("cache_read", 0.0)),
        }
    except (TypeError, ValueError):
        return None


async def _configure_roles(session: Any, target_model: str) -> list[RoleChange]:
    from sqlalchemy import select

    from factory.db.orm import LlmRole
    from factory.llm import config_store as cs

    rows = list(await session.scalars(select(LlmRole).order_by(LlmRole.role)))
    changes: list[RoleChange] = []
    for row in rows:
        old_model = row.model
        old_thinking = row.thinking
        old_output = row.output_mode
        new_thinking: bool | None = False
        try:
            await cs.save_role(
                session,
                row.role,
                backend_id=row.backend_id,
                model=target_model,
                max_token=row.max_token,
                temperature=row.temperature,
                thinking=False,
                reasoning_effort=None,
                reasoning_budget=None,
                effort_ladder=None,
                output_mode=row.output_mode or "tool_call",
                reason="series-translation-run isolated role normalization",
            )
        except Exception:
            # A model that mandates reasoning refuses thinking=false. Keep the
            # role usable and record the weaker choice explicitly.
            await cs.save_role(
                session,
                row.role,
                backend_id=row.backend_id,
                model=target_model,
                max_token=row.max_token,
                temperature=row.temperature,
                thinking=None,
                reasoning_effort=None,
                reasoning_budget=None,
                effort_ladder=None,
                output_mode=row.output_mode or "tool_call",
                reason="series-translation-run isolated role normalization (no cut)",
            )
            new_thinking = None
        changes.append(
            RoleChange(
                role=row.role,
                old_model=old_model,
                new_model=target_model,
                old_thinking=old_thinking,
                new_thinking=new_thinking,
                old_output_mode=old_output,
                new_output_mode=row.output_mode or "tool_call",
            )
        )
    await session.commit()
    return changes


async def _configure_settings(
    session: Any, max_usd: float
) -> dict[str, dict[str, Any]]:
    from sqlalchemy import select

    from factory.db.orm import AppSetting
    from factory.llm import config_store as cs

    desired: dict[str, Any] = {
        "budget_usd": float(max_usd),
        "audit_max_rounds": 2,
        "second_chance_enabled": False,
        "llm_max_attempts": 2,
        "llm_max_concurrency": 1,
        "llm_phase_concurrency": 1,
        "llm_rate_limit_per_second": 2.0,
        "llm_timeout_s": 240.0,
    }
    rows = {
        row.key: row.value
        for row in await session.scalars(select(AppSetting))
    }
    changes: dict[str, dict[str, Any]] = {}
    for key, value in desired.items():
        before = rows.get(key)
        await cs.set_setting(session, key, value)
        changes[key] = {"before": before, "after": value}
    await session.commit()
    return changes


async def _demote_missing_artifact_calls(
    session: Any, artifacts_dir: str | Path
) -> int:
    """Mark cache rows whose payload artifact is absent as non-replayable.

    The isolated corpus DB is copied from another run directory; its
    ``llm_calls`` rows may point at artifacts that were never copied. A stale
    pointer must not crash the run nor be replayed as a cache hit: demoting the
    row to ``error`` lets the gateway issue a real call and log a fresh ``ok``.
    """
    from sqlalchemy import select

    from factory.db.orm import LlmCall
    from factory.llm.artifacts import ArtifactStore

    store = ArtifactStore(artifacts_dir)
    rows = (
        await session.execute(
            select(LlmCall.id, LlmCall.payload_ref).where(
                LlmCall.status == "ok", LlmCall.payload_ref.is_not(None)
            )
        )
    ).all()
    missing = _missing_artifact_row_ids(
        [(int(row[0]), row[1]) for row in rows], store.exists
    )
    if not missing:
        return 0
    for row in await session.scalars(select(LlmCall).where(LlmCall.id.in_(missing))):
        row.status = "error"
    await session.commit()
    return len(missing)


async def _max_ids(session: Any, work_id: str) -> dict[str, int]:
    from sqlalchemy import func, select

    from factory.db.orm import (
        AuditFindingRow,
        Chapter,
        LlmCall,
        QaResult,
        Segment,
        Translation,
    )

    translation_id = (
        await session.execute(
            select(func.coalesce(func.max(Translation.id), 0))
            .join(Segment, Segment.id == Translation.segment_id)
            .join(Chapter, Chapter.id == Segment.chapter_id)
            .where(Chapter.work_id == work_id)
        )
    ).scalar_one()
    qa_id = (
        await session.execute(
            select(func.coalesce(func.max(QaResult.id), 0))
            .join(Translation, Translation.id == QaResult.translation_id)
            .join(Segment, Segment.id == Translation.segment_id)
            .join(Chapter, Chapter.id == Segment.chapter_id)
            .where(Chapter.work_id == work_id)
        )
    ).scalar_one()
    audit_id = (
        await session.execute(
            select(func.coalesce(func.max(AuditFindingRow.id), 0)).where(
                AuditFindingRow.work_id == work_id
            )
        )
    ).scalar_one()
    call_id = (
        await session.execute(select(func.coalesce(func.max(LlmCall.id), 0)))
    ).scalar_one()
    return {
        "translation_id": int(translation_id),
        "qa_id": int(qa_id),
        "audit_id": int(audit_id),
        "call_id": int(call_id),
    }


async def _work_evidence(
    session: Any,
    work_id: str,
    baseline: dict[str, int],
    *,
    translate_result: dict[str, Any] | None,
    audit_result: dict[str, Any] | None,
    audit_error: str | None,
    error: str | None,
) -> dict[str, Any]:
    from sqlalchemy import text

    latest_cte = (
        "with latest as ("
        "select t.segment_id, max(t.attempt) a from translations t "
        "join segments s on s.id=t.segment_id "
        "join chapters c on c.id=s.chapter_id "
        "where c.work_id=:w group by t.segment_id), "
        "latest_id as ("
        "select t.segment_id, max(t.id) id from translations t "
        "join latest l on l.segment_id=t.segment_id and l.a=t.attempt "
        "group by t.segment_id) "
    )
    chapters = [
        dict(row._mapping)
        for row in (
            await session.execute(
                text(
                    latest_cte
                    + 'select c."index" chapter, count(distinct s.id) segments, '
                    "count(distinct case when t.status in ('accepted','flagged') "
                    "then t.segment_id end) translated, "
                    "count(distinct case when t.status='accepted' "
                    "then t.segment_id end) accepted, "
                    "count(distinct case when t.status='flagged' "
                    "then t.segment_id end) flagged "
                    "from chapters c join segments s on s.chapter_id=c.id "
                    "left join latest_id l on l.segment_id=s.id "
                    "left join translations t on t.id=l.id "
                    'where c.work_id=:w group by c."index" order by c."index"'
                ),
                {"w": work_id},
            )
        ).all()
    ]
    verdicts = [
        dict(row._mapping)
        for row in (
            await session.execute(
                text(
                    latest_cte
                    + "select q.kind, coalesce(q.verdict,'<none>') verdict, "
                    "count(*) n from qa_results q "
                    "join translations t on t.id=q.translation_id "
                    "join latest_id l on l.id=t.id "
                    "join segments s on s.id=t.segment_id "
                    "join chapters c on c.id=s.chapter_id "
                    "where c.work_id=:w and q.id>:b "
                    "group by q.kind, q.verdict order by q.kind, q.verdict"
                ),
                {"w": work_id, "b": baseline["qa_id"]},
            )
        ).all()
    ]
    qa_rows = (
        await session.execute(
            text(
                latest_cte
                + "select q.kind, q.verdict, q.checks from qa_results q "
                "join translations t on t.id=q.translation_id "
                "join latest_id l on l.id=t.id "
                "join segments s on s.id=t.segment_id "
                "join chapters c on c.id=s.chapter_id "
                "where c.work_id=:w and q.id>:b order by q.id"
            ),
            {"w": work_id, "b": baseline["qa_id"]},
        )
    ).all()
    failed_checks: dict[str, dict[str, int]] = {}
    judge_issues: dict[str, int] = {}
    judge_unavailable = 0
    for kind, _verdict, raw in qa_rows:
        payload = raw
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except json.JSONDecodeError:
                payload = None
        if kind == "deterministic" and isinstance(payload, list):
            for check in payload:
                if not isinstance(check, dict) or check.get("passed", True):
                    continue
                severity = str(check.get("severity") or "blocking")
                name = str(check.get("name") or "unknown")
                bucket = failed_checks.setdefault(severity, {})
                bucket[name] = bucket.get(name, 0) + 1
        elif kind == "judge" and isinstance(payload, dict):
            if payload.get("unavailable"):
                judge_unavailable += 1
            for issue in payload.get("issues") or []:
                if isinstance(issue, dict):
                    severity = str(issue.get("severity") or "unknown")
                    judge_issues[severity] = judge_issues.get(severity, 0) + 1
    audits = [
        dict(row._mapping)
        for row in (
            await session.execute(
                text(
                    "select round, kind, severity, status, count(*) n "
                    "from audit_findings where work_id=:w and id>:b "
                    "group by round, kind, severity, status "
                    "order by round, kind, severity, status"
                ),
                {"w": work_id, "b": baseline["audit_id"]},
            )
        ).all()
    ]
    attempts = (
        await session.execute(
            text(
                "select count(*) from (select t.segment_id, max(t.attempt) a "
                "from translations t join segments s on s.id=t.segment_id "
                "join chapters c on c.id=s.chapter_id where c.work_id=:w "
                "group by t.segment_id having max(t.attempt)>1)"
            ),
            {"w": work_id},
        )
    ).scalar_one()
    calls = [
        dict(row._mapping)
        for row in (
            await session.execute(
                text(
                    "select role, count(*) n, round(sum(cost_usd),6) usd, "
                    "sum(input_tokens) tin, sum(output_tokens) tout, "
                    "sum(cached_tokens) cached, "
                    "sum(case when status='error' then 1 else 0 end) errors "
                    "from llm_calls where id>:b group by role order by role"
                ),
                {"b": baseline["call_id"]},
            )
        ).all()
    ]
    return {
        "work_id": work_id,
        "error": error,
        "translate": translate_result,
        "audit": audit_result,
        "audit_error": audit_error,
        "chapters": chapters,
        "verdicts": verdicts,
        "failed_checks": failed_checks,
        "judge_issue_severities": judge_issues,
        "judge_unavailable_windows": judge_unavailable,
        "audit_findings": audits,
        "targeted_repair_segments": int(attempts),
        "calls_by_role": calls,
    }


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------


async def _run_work(
    work_id: str,
    args: argparse.Namespace,
    sessions: Any,
    settings: Any,
    models: Any,
    cap: GlobalCap,
    observer: PromptObserver,
    baseline: dict[str, int],
) -> dict[str, Any]:
    from factory.orchestration.stages import (
        StageContext,
        run_audit_stage,
        run_translate_stage,
    )

    translate_result: dict[str, Any] | None = None
    audit_result: dict[str, Any] | None = None
    audit_error: str | None = None
    error: str | None = None
    fatal = False
    started = time.time()

    async def gateway_factory(run_id: str) -> Any:
        from factory.llm.factory import build_gateway

        inner = build_gateway(settings, models, sessions, run_id=run_id)
        return ObservedCappedGateway(inner, cap, observer, work_id)

    async def progress(event: dict[str, Any]) -> None:
        phase = event.get("phase") or "-"
        current = event.get("current")
        total = event.get("total")
        message = event.get("message") or ""
        print(f"[{work_id}] {phase} {current}/{total} {message}", flush=True)

    ctx = StageContext(
        work_id=work_id,
        params=_stage_params(args),
        session_factory=sessions,
        settings=settings,
        gateway_factory=gateway_factory,
        progress=progress,
    )
    try:
        translate_result = await run_translate_stage(ctx)
    except Exception as exc:  # noqa: BLE001 - recorded, then the run stops
        error = f"{type(exc).__name__}: {exc}"
        fatal = True
        print(f"[{work_id}] translate failed: {error}", flush=True)
    if not args.skip_audit and not fatal:
        try:
            audit_result = await run_audit_stage(ctx)
        except Exception as exc:  # noqa: BLE001 - audit failure is recorded
            audit_error = f"{type(exc).__name__}: {exc}"
            print(f"[{work_id}] audit failed: {audit_error}", flush=True)
    async with sessions() as session:
        evidence = await _work_evidence(
            session,
            work_id,
            baseline,
            translate_result=translate_result,
            audit_result=audit_result,
            audit_error=audit_error,
            error=error,
        )
    evidence["seconds"] = round(time.time() - started, 1)
    evidence["series_context"] = observer.summary()
    evidence["fatal"] = fatal
    return evidence


async def _run(args: argparse.Namespace) -> int:
    os.chdir(ROOT)
    configured_url = _configured_db_url()
    configured_paths = _configured_db_paths(configured_url)
    configured_before = [_db_fingerprint(path) for path in configured_paths]
    source = args.source_db
    run_dir = args.run_dir
    run_dir.mkdir(parents=True, exist_ok=True)
    dest = run_dir / "factory.db"
    state_path = run_dir / "run_state.json"
    if args.evidence_only and args.fresh:
        raise SystemExit("--evidence-only needs the existing isolated DB; omit --fresh")
    use_existing = args.evidence_only and dest.exists()
    if use_existing:
        source_before = _db_fingerprint(source)
        source_after_copy = source_before
    else:
        if not source.is_file():
            raise SystemExit(
                f"source corpus DB missing: {source}. Recreate it with "
                "scripts/series_corpus_ingest.py (isolated run dir) before translating."
            )
        source_before = _db_fingerprint(source)
        if args.fresh or not dest.exists():
            _copy_sqlite(source, dest)
        source_after_copy = _db_fingerprint(source)
        if source_before != source_after_copy:
            raise SystemExit("source corpus DB changed during copy; refusing to run")

    os.environ["FACTORY_DB_URL"] = f"sqlite+aiosqlite:///{dest.as_posix()}"
    os.environ["FACTORY_BUDGET_USD"] = str(args.max_usd)
    sys.path.insert(0, str(ROOT / "src"))
    print(f"[db] isolated: {_safe_db_label(os.environ['FACTORY_DB_URL'])}", flush=True)
    print(f"[db] configured: {_safe_db_label(configured_url)}", flush=True)

    from sqlalchemy import text

    from factory.config import get_settings
    from factory.db.bootstrap import resolve_effective_settings
    from factory.db.engine import ensure_schema, make_engine, make_session_factory
    from factory.llm.config_store import effective_models

    base = get_settings()
    settings = await resolve_effective_settings(base)
    engine = make_engine(settings)
    await ensure_schema(engine)
    sessions = make_session_factory(engine)
    try:
        async with sessions() as session:
            role_changes = await _configure_roles(session, args.target_model)
            setting_changes = await _configure_settings(session, args.max_usd)
        settings = await resolve_effective_settings(get_settings())
        async with sessions() as session:
            demoted = await _demote_missing_artifact_calls(
                session, settings.artifacts_dir
            )
        if demoted:
            print(
                f"[artifacts] {demoted} cache row(s) demoted (missing payload)",
                flush=True,
            )
        async with sessions() as session:
            models = await effective_models(session)
            totals = await _call_totals(session)
            pricing = None
            target_row = (
                await session.execute(
                    text(
                        "select raw from llm_models where model_name=:m limit 1"
                    ),
                    {"m": args.target_model},
                )
            ).first()
            if target_row is not None:
                pricing = _model_pricing(target_row[0])
        baseline = totals
        if state_path.exists() and not args.fresh:
            try:
                stored = json.loads(state_path.read_text(encoding="utf-8"))
                baseline = stored.get("baseline", baseline)
            except json.JSONDecodeError:
                pass
        state_path.write_text(
            json.dumps(
                {
                    "baseline": baseline,
                    "source_db": str(source),
                    "isolated_db": str(dest),
                    "target_model": args.target_model,
                    "max_calls": args.max_calls,
                    "max_usd": args.max_usd,
                },
                indent=1,
            ),
            encoding="utf-8",
        )
        print(
            f"[baseline] calls={baseline['calls']} usd={baseline['usd']:.6f} "
            f"tin={baseline['input_tokens']} tout={baseline['output_tokens']}",
            flush=True,
        )
        work_ids = [item.strip() for item in args.works.split(",") if item.strip()]
        if args.dry_run:
            print("[dry-run] isolated DB configured; no LLM call", flush=True)
            return 0
        if args.evidence_only:
            series = await _series_context_evidence(
                sessions, work_ids, settings, models
            )
            path = run_dir / "series_context.json"
            path.write_text(
                json.dumps(series, ensure_ascii=True, indent=1, default=str),
                encoding="utf-8",
            )
            print(f"[evidence] {path}", flush=True)
            print(json.dumps(series.get("summary", {}), ensure_ascii=True), flush=True)
            return 0

        cap = GlobalCap(
            baseline_calls=int(baseline["calls"]),
            baseline_usd=float(baseline["usd"]),
            baseline_input_tokens=int(baseline["input_tokens"]),
            baseline_output_tokens=int(baseline["output_tokens"]),
            baseline_cached_tokens=int(baseline["cached_tokens"]),
            max_calls=args.max_calls,
            max_usd=args.max_usd,
            pricing=pricing,
        )
        observers: dict[str, PromptObserver] = {}
        leak_heads_by_work = await _leak_heads(sessions, work_ids)
        results: dict[str, Any] = {}
        stopped = None
        for work_id in work_ids:
            async with sessions() as session:
                baseline_ids = await _max_ids(session, work_id)
                prior_head, prior_label, prior_probes = await _prior_context(
                    session, work_id
                )
            observer = PromptObserver(
                work_id,
                prior_head,
                _filter_leak_heads(work_id, leak_heads_by_work, prior_head),
                prior_label=prior_label,
                prior_probes=prior_probes,
            )
            observers[work_id] = observer
            print(f"=== {work_id} ===", flush=True)
            try:
                results[work_id] = await _run_work(
                    work_id,
                    args,
                    sessions,
                    settings,
                    models,
                    cap,
                    observer,
                    baseline_ids,
                )
            except Exception as exc:  # noqa: BLE001 - stop, keep partial evidence
                stopped = f"{type(exc).__name__}: {exc}"
                results[work_id] = _failed_work_record(work_id, stopped, observer)
                print(f"[stop] {work_id}: {stopped}", flush=True)
                break
            result = results[work_id]
            if result.get("fatal"):
                stopped = str(result.get("error"))
                print(f"[stop] {work_id}: {stopped}", flush=True)
                break
            audit_error = result.get("audit_error")
            if audit_error and (
                _is_credit_error(RuntimeError(audit_error))
                or "BudgetExceeded" in str(audit_error)
            ):
                stopped = str(audit_error)
                print(f"[stop] {work_id} audit: {stopped}", flush=True)
                break

        async with sessions() as session:
            final_totals = await _call_totals(session)
        new_calls = int(final_totals["calls"]) - int(baseline["calls"])
        new_usd = float(final_totals["usd"]) - float(baseline["usd"])
        new_input = int(final_totals["input_tokens"]) - int(baseline["input_tokens"])
        new_output = int(final_totals["output_tokens"]) - int(baseline["output_tokens"])
        new_cached = int(final_totals["cached_tokens"]) - int(baseline["cached_tokens"])
        estimated = 0.0
        if pricing:
            billed_input = max(0, new_input - max(0, new_cached))
            estimated = (
                billed_input * pricing.get("input", 0.0)
                + max(0, new_cached) * pricing.get("cache_read", 0.0)
                + new_output * pricing.get("output", 0.0)
            ) / 1_000_000.0
        configured_after = [_db_fingerprint(path) for path in configured_paths]
        source_after = _db_fingerprint(source)
        evidence = {
            "isolation": {
                "configured_db": _safe_db_label(configured_url),
                "configured_db_fingerprints_before": configured_before,
                "configured_db_fingerprints_after": configured_after,
                "configured_db_untouched": configured_before == configured_after,
                "source_db": str(source),
                "source_db_before": source_before,
                "source_db_after": source_after,
                "source_db_untouched": source_before == source_after,
                "isolated_db": str(dest),
            },
            "role_changes": [change.__dict__ for change in role_changes],
            "setting_changes": setting_changes,
            "target_model": args.target_model,
            "pricing_per_million": pricing,
            "baseline": baseline,
            "totals": {
                "new_calls": new_calls,
                "new_usd_recorded": round(new_usd, 6),
                "new_usd_estimated": round(estimated, 6),
                "new_input_tokens": new_input,
                "new_output_tokens": new_output,
                "new_cached_tokens": new_cached,
                "max_calls": args.max_calls,
                "max_usd": args.max_usd,
                "within_call_cap": new_calls <= args.max_calls,
                "within_usd_cap": max(new_usd, estimated) <= args.max_usd,
            },
            "stopped": stopped,
            "works": results,
        }
        payload = json.dumps(evidence, ensure_ascii=True, indent=1, default=str)
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        latest, snapshot = _evidence_paths(run_dir, stamp)
        latest.write_text(payload, encoding="utf-8")
        snapshot.write_text(payload, encoding="utf-8")
        print(
            f"[done] new_calls={new_calls} recorded_usd={new_usd:.6f} "
            f"estimated_usd={estimated:.6f} stopped={stopped}",
            flush=True,
        )
        return 3 if stopped and _is_credit_error(RuntimeError(stopped)) else (
            2 if stopped else 0
        )
    finally:
        await engine.dispose()


async def _series_context_evidence(
    sessions: Any, work_ids: list[str], settings: Any, models: Any
) -> dict[str, Any]:
    """Recompute series-context evidence from stored translations (no LLM)."""
    from sqlalchemy import text

    from factory.audit.invalidation import rebuild_window_context
    from factory.context.alias_index import AliasIndex
    from factory.db import persist

    leak_heads = await _leak_heads(sessions, work_ids)
    works_out: dict[str, Any] = {}
    for work_id in work_ids:
        async with sessions() as session:
            work = await persist.load_work(session, work_id)
            bible = await persist.load_bible(session, work_id)
            if work is None or bible is None:
                works_out[work_id] = {"status": "missing"}
                continue
            row = (
                await session.execute(
                    text(
                        'select min(c."index") from translations t '
                        "join segments s on s.id=t.segment_id "
                        "join chapters c on c.id=s.chapter_id "
                        "where c.work_id=:w and t.status in ('accepted','flagged')"
                    ),
                    {"w": work_id},
                )
            ).first()
            chapter_index = row[0] if row is not None else None
            if chapter_index is None:
                works_out[work_id] = {"status": "untranslated"}
                continue
            chapter = next(c for c in work.chapters if c.index == chapter_index)
            alias_index = AliasIndex(
                [(a.alias_form, a.entity_id) for a in bible.aliases]
            )
            context, _eff_cfg, _effort = await rebuild_window_context(
                session,
                work,
                bible,
                alias_index,
                chapter,
                chapter.segments,
                models.get("translator"),
                settings.prompts_version,
            )
            stored = [
                item[0]
                for item in (
                    await session.execute(
                        text(
                            "with latest as ("
                            "select t.segment_id, max(t.attempt) a "
                            "from translations t join segments s on s.id=t.segment_id "
                            "join chapters c on c.id=s.chapter_id "
                            "where c.work_id=:w group by t.segment_id), "
                            "latest_id as ("
                            "select t.segment_id, max(t.id) id from translations t "
                            "join latest l on l.segment_id=t.segment_id and l.a=t.attempt "
                            "group by t.segment_id) "
                            "select distinct t.context_hash from translations t "
                            "join latest_id l on l.id=t.id "
                            "join segments s on s.id=t.segment_id "
                            "join chapters c on c.id=s.chapter_id "
                            'where c.work_id=:w and c."index"=:i '
                            "and t.status in ('accepted','flagged')"
                        ),
                        {"w": work_id, "i": chapter_index},
                    )
                ).all()
            ]
            prior_head, prior_label, _probes = await _prior_context(
                session, work_id
            )
            prior_ref = (
                bible.prior_summary.ref_id
                if bible.prior_summary is not None
                else None
            )
            prior_full = (
                len(bible.prior_summary.text)
                if bible.prior_summary is not None
                else 0
            )
            prefix = _fold_for_match(context.stable_prefix)
            included = _fold_for_match(context.prior_work_summary)
            label_present = bool(prior_label) and prior_label in prefix
            prior_in_prefix = bool(included) and included in prefix
            leaks: list[str] = []
            for label, head in _filter_leak_heads(
                work_id, leak_heads, prior_head
            ).items():
                if head and _fold_for_match(head) in prefix:
                    leaks.append(label)
            record: dict[str, Any] = {
                "status": "translated",
                "chapter": chapter_index,
                "prior_ref": prior_ref,
                "prior_version": (
                    bible.prior_summary.version
                    if bible.prior_summary is not None
                    else None
                ),
                "prior_full_chars": prior_full,
                "prior_included_chars": len(context.prior_work_summary),
                "prior_label_present": label_present,
                "prior_in_prefix": prior_in_prefix,
                "leaks": sorted(set(leaks)),
            }
            record.update(_context_hash_record(context.context_hash, stored))
            works_out[work_id] = record
    translated = [
        item for item in works_out.values() if item.get("status") == "translated"
    ]
    summary = {
        "works": len(work_ids),
        "translated": len(translated),
        "prior_present": sum(
            1
            for item in translated
            if item.get("prior_ref")
            and item.get("prior_label_present")
            and item.get("prior_in_prefix")
        ),
        "context_hash_matches": sum(
            1 for item in translated if item.get("matches")
        ),
        "leak_free": sum(1 for item in translated if not item.get("leaks")),
    }
    return {"works": works_out, "summary": summary}


async def _prior_context(
    session: Any, work_id: str
) -> tuple[str, str, tuple[str, ...]]:
    from factory.db import persist

    bible = await persist.load_bible(session, work_id)
    if bible is None or bible.prior_summary is None:
        return "", "", ()
    text = bible.prior_summary.text
    kind = bible.prior_kind.value if bible.prior_kind is not None else None
    return _prompt_head(text), _prior_label(kind), _prior_probes(text)


async def _leak_heads(sessions: Any, work_ids: list[str]) -> dict[str, str]:
    """Distinctive heads of every work summary and a long narration segment."""
    from sqlalchemy import text

    from factory.db import persist

    heads: dict[str, str] = {}
    for work_id in work_ids:
        async with sessions() as session:
            bible = await persist.load_bible(session, work_id)
            if bible is not None and bible.prior_summary is not None:
                heads[f"prior:{work_id}"] = _prompt_head(bible.prior_summary.text)
            row = (
                await session.execute(
                    text(
                        "select s.source_text from segments s join chapters c "
                        "on c.id=s.chapter_id where c.work_id=:w "
                        "and s.type='narration' and length(s.source_text)>=80 "
                        'order by c."index", s."index" limit 1'
                    ),
                    {"w": work_id},
                )
            ).first()
            if row is None:
                row = (
                    await session.execute(
                        text(
                            "select s.source_text from segments s join chapters c "
                            "on c.id=s.chapter_id where c.work_id=:w "
                            'order by length(s.source_text) desc, c."index", s."index" '
                            "limit 1"
                        ),
                        {"w": work_id},
                    )
                ).first()
        if row is not None:
            heads[f"source:{work_id}"] = _prompt_head(row[0], 300)
        async with sessions() as session:
            summary = (
                await session.execute(
                    text(
                        "select text from summaries where work_id=:w "
                        "and scope='work' order by version desc limit 1"
                    ),
                    {"w": work_id},
                )
            ).first()
        if summary is not None:
            heads[f"summary:{work_id}"] = _prompt_head(summary[0])
    return heads


def main() -> int:
    args = parse_args()
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
