"""Webui: real-time counters of the banner (`GET /api/live`) and LLM detail.

Read-only, reserved for `reader`+ accounts. Four sources:

- **LLM requests in flight**: process-local registry `factory.llm.inflight`. The
  web process only sees the calls it emits itself; the calls of a
  Temporal worker (another process) are not visible - no inter-process
  aggregation is invented here.
- **Active jobs**: `jobs` table, active statuses of the manager
  (`ACTIVE_STATUSES`), join on `works` for the title. List capped at 50,
  the most recent first; `count` remains the total.
- **Interface language translations**: projected from the files
  `artifacts/i18n/<code>.state.json` (no `jobs` row, no migration).
  Only the active tasks of the **current web process** are listed; visibility
  is therefore limited to the lifetime of the process, like the `interrupted`
  state of the progress endpoint after a restart.
- **Detail of a call** (`GET /api/live/llm/{call_id}`): registry first (in
  flight or bounded cache of recently finished calls), then `llm_calls` table for
  a persisted identifier. The body is present only if the opt-in debug was
  active; otherwise the response is a 200 with `available=false` and a reason.

No secret, no header: only the tracking metadata and, in opt-in
debug, the sanitized JSON body that was emitted.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import Job, LlmCall, Work
from factory.llm import inflight
from factory.llm.config_store import effective_settings
from factory.locales.state import iter_states
from factory.orchestration.manager import ACTIVE_STATUSES
from factory.web.deps import AuthContext, get_session, require_role
from factory.web.payload_view import (
    cap_payload,
    reasoning_note,
    row_payload_view,
    thinking_flag,
)
from factory.web.routers import locales as locales_router
from factory.web.schemas import (
    LiveJobOut,
    LiveJobsOut,
    LiveLlmCallDetailOut,
    LiveLlmCallOut,
    LiveLlmOut,
    LiveOut,
    LocaleJobOut,
    Role,
)

router = APIRouter(prefix="/api", tags=["live"])

Viewer = Annotated[AuthContext, Depends(require_role(Role.READER))]
DbSession = Annotated[AsyncSession, Depends(get_session)]

#: Bound of the detail lists: the counters remain the totals.
LIVE_LIMIT = 50


def _row_detail(row: LlmCall) -> dict[str, Any]:
    """Detail of a persisted `llm_calls` row.

    The persisted body is re-sanitized here: an earlier row (or written by
    another process) must never leak an authentication header or key,
    even if the filter did not exist at write time.
    """
    payload_view = row_payload_view(row)
    available = payload_view["available"]
    return {
        "id": str(row.id),
        "role": row.role,
        "model": row.model,
        "model_label": None,
        "run_id": row.run_id,
        "backend_id": row.backend_id,
        "thinking": thinking_flag(row.thinking),
        "status": row.status,
        "started_at": row.created_at,
        "elapsed_ms": row.latency_ms,
        "cost_usd": row.cost_usd,
        "request_payload": payload_view["request_payload"],
        "request_bytes": row.request_bytes,
        "response_payload": payload_view["response_payload"],
        "response_bytes": row.response_bytes,
        "cached": None,
        "reasoning_note": reasoning_note(row.thinking),
        "available": available,
        "reason": None if available else "debug payloads disabled (llm_debug_payloads off)",
        "truncated": payload_view["truncated"],
    }


def _entry_detail(entry: dict[str, Any], row: LlmCall | None) -> dict[str, Any]:
    """Detail of a registry entry, enriched with the persisted row if known."""
    request_source = (
        entry.get("request_payload")
        if entry.get("request_payload") is not None
        else (row.request_payload if row is not None else None)
    )
    response_source = row.response_payload if row is not None else None
    request_payload, request_truncated = cap_payload(
        inflight.sanitize_payload(request_source)
    )
    response_payload, response_truncated = cap_payload(response_source)
    available = request_source is not None or response_source is not None
    reason: str | None
    if available:
        reason = None
    elif not entry.get("debug_payloads"):
        reason = "debug payloads disabled (llm_debug_payloads off)"
    elif entry.get("status") in inflight.INFLIGHT_PHASES:
        # `queued`/`rate_limited`/`running`: the call is still in flight, the body
        # is simply not attached yet (or never, if capture is off).
        reason = "request not captured yet"
    else:
        reason = "no payload recorded"
    thinking = entry.get("thinking")
    if thinking is None and row is not None:
        thinking = thinking_flag(row.thinking)
    return {
        "id": entry["id"],
        "role": entry["role"],
        "model": entry["model"],
        "model_label": None,
        "run_id": entry.get("run_id"),
        "backend_id": entry.get("backend_id"),
        "thinking": thinking,
        "status": row.status if row is not None else entry.get("status", "queued"),
        "started_at": entry.get("started_at"),
        "elapsed_ms": entry.get("elapsed_ms"),
        "cost_usd": row.cost_usd if row is not None else None,
        "request_payload": request_payload,
        "request_bytes": (
            entry.get("request_bytes")
            if entry.get("request_bytes") is not None
            else (row.request_bytes if row is not None else None)
        ),
        "response_payload": response_payload,
        "response_bytes": row.response_bytes if row is not None else None,
        "cached": None,
        "reasoning_note": reasoning_note(row.thinking) if row is not None else None,
        "available": available,
        "reason": reason,
        "truncated": request_truncated or response_truncated,
    }


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _started_at(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _text(value: Any) -> str:
    return str(value).strip() if value else ""


def _locale_jobs(settings: Any) -> list[LocaleJobOut]:
    """Active language translations, projected from the state files.

    The task registry is process-local: a `running` state left by a
    previous process is ignored (progress reports it as interrupted).
    """
    active = locales_router.running_translation_codes()
    jobs: list[LocaleJobOut] = []
    seen: set[str] = set()
    for state in iter_states(settings):
        code = _text(state.get("code"))
        if not code or code in seen or code not in active:
            continue
        if state.get("status") != "running":
            continue
        seen.add(code)
        jobs.append(
            LocaleJobOut(
                code=code,
                label=_text(state.get("label")) or code,
                status="running",
                done=_as_int(state.get("done", 0)),
                total=_as_int(state.get("total", 0)),
                started_at=_started_at(state.get("started_at")),
                model=_text(state.get("model")),
                cost_usd=_as_float(state.get("cost_usd", 0.0)),
            )
        )
    return jobs


@router.get("/live", response_model=LiveOut)
async def get_live(request: Request, auth: Viewer, session: DbSession) -> LiveOut:
    del auth

    settings = await effective_settings(session, request.app.state.orchestrator.settings)

    calls = inflight.snapshot()
    completed = inflight.completed_snapshot()
    llm = LiveLlmOut(
        count=len(calls),
        calls=[LiveLlmCallOut(**call) for call in calls[:LIVE_LIMIT]],
        completed=[LiveLlmCallOut(**call) for call in completed[:LIVE_LIMIT]],
    )

    total_jobs = (
        await session.execute(
            select(func.count(Job.id)).where(Job.status.in_(ACTIVE_STATUSES))
        )
    ).scalar_one()
    rows = (
        (
            await session.execute(
                select(Job, Work.title)
                .join(Work, Work.id == Job.work_id)
                .where(Job.status.in_(ACTIVE_STATUSES))
                .order_by(Job.id.desc())
                .limit(LIVE_LIMIT)
            )
        )
        .all()
    )
    # Explicit commit even on read: avoids an implicit rollback that
    # would destructure the writes of another session (SQLite StaticPool).
    await session.commit()

    jobs = LiveJobsOut(
        count=total_jobs,
        jobs=[
            LiveJobOut(
                id=job.id,
                work_id=job.work_id,
                work_title=title,
                stage=job.stage,
                status=job.status,
                started_at=job.started_at,
                progress=job.progress,
            )
            for job, title in rows
        ],
    )

    return LiveOut(llm=llm, jobs=jobs, locale_jobs=_locale_jobs(settings))


@router.get("/live/llm/{call_id}", response_model=LiveLlmCallDetailOut)
async def get_live_llm_call(
    call_id: str, request: Request, auth: Viewer, session: DbSession
) -> LiveLlmCallDetailOut:
    """Read-only debug view: emitted request, response, metadata.

    The process-local registry is consulted first (call in flight or finished
    less than 60 s ago); otherwise the `llm_calls` table serves as a fallback for a
    persisted identifier. No secret or header is exposed.
    """
    del auth, request

    entry = inflight.get(call_id)
    row: LlmCall | None = None
    if entry is not None and entry.get("llm_call_id") is not None:
        row = await session.get(LlmCall, int(entry["llm_call_id"]))
    elif entry is None:
        try:
            row = await session.get(LlmCall, int(call_id))
        except (TypeError, ValueError):
            row = None

    await session.commit()

    if entry is not None:
        return LiveLlmCallDetailOut(**_entry_detail(entry, row))
    if row is not None:
        return LiveLlmCallDetailOut(**_row_detail(row))
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="appel introuvable")
