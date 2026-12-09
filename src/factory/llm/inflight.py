"""Process-local registry of in-flight LLM requests (banner HUD).

Assumed scope: the registry lives in the process that imports it. The web
process therefore only sees the calls it emits itself (local executor). The
calls emitted by a Temporal worker - another process - are **not** visible
here: no inter-process telemetry is invented. This registry is only a load
indicator; the `llm_calls` traces remain the provenance.

The contract is defensive: `begin`, `set_request`, `set_call`, `end`, `get`,
`snapshot` and `completed_snapshot` never raise, even if a concurrent
cleanup fails. A caller can therefore use them around the transport without
ever altering the call path.

Each entry carries a stable identifier and, when `llm_debug_payloads` is
active, a sanitized copy of the request body **actually** emitted. Headers
and authentication keys are never kept. Debug disabled: the
request is not attached (the counter stays cheap, no database access).

Finished entries stay briefly in a bounded cache (20 entries,
60 s) so that a click still opens the detail of a call that just finished;
beyond that, the API falls back to the persisted `llm_calls` table.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

#: Cache of finished calls: strict bound (a click racing the end of the call).
_COMPLETED_MAX = 20
_COMPLETED_TTL_S = 60.0

#: Phases of an **in-flight** call (before a terminal `ok`/`error`/`canceled` status).
#: `queued` = waiting for the concurrency cap; `rate_limited` = waiting for the
#: rate slot; `running` = request emitted (or about to be).
INFLIGHT_PHASES = frozenset({"queued", "rate_limited", "running"})

#: Names of credential-carrying fields: never copied into a snapshot.
_SECRET_KEYS = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "api_key",
        "api-key",
        "apikey",
        "x-api-key",
        "password",
        "secret",
    }
)


@dataclass(frozen=True)
class _Entry:
    id: str
    token: str
    role: str
    model: str
    run_id: str | None
    backend_id: str | None
    thinking: bool | None
    started_at: datetime
    started_monotonic: float
    debug_payloads: bool = False
    request_payload: dict[str, Any] | None = None
    request_bytes: int | None = None
    llm_call_id: int | None = None
    status: str = "queued"
    ended_at: datetime | None = None
    ended_monotonic: float | None = None


_LOCK = threading.Lock()
_ENTRIES: dict[str, _Entry] = {}
_COMPLETED: dict[str, _Entry] = {}


def sanitize_payload(value: Any, *, depth: int = 0) -> Any:
    """JSON-safe deep copy, without any authentication field.

    The body built by the gateway already carries neither key nor header; this
    filter is a belt: a faulty caller cannot leak a
    credential into the HUD snapshot. Public: the API also applies it to the
    persisted `llm_calls` rows (fallback), which may come from an earlier
    version or another process.
    """
    if depth > 20:
        return "[tronque]"
    if isinstance(value, dict):
        clean: dict[str, Any] = {}
        for raw_key, raw_value in value.items():
            key = str(raw_key)
            if key.strip().lower() in _SECRET_KEYS:
                continue
            clean[key] = sanitize_payload(raw_value, depth=depth + 1)
        return clean
    if isinstance(value, (list, tuple)):
        return [sanitize_payload(item, depth=depth + 1) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _serialize(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _prune_completed(now: float) -> None:
    """Remove finished entries that are too old or beyond the bound."""
    stale = [
        key
        for key, entry in _COMPLETED.items()
        if entry.ended_monotonic is None
        or now - entry.ended_monotonic > _COMPLETED_TTL_S
    ]
    for key in stale:
        _COMPLETED.pop(key, None)
    while len(_COMPLETED) > _COMPLETED_MAX:
        oldest = next(iter(_COMPLETED))
        _COMPLETED.pop(oldest, None)


def begin(
    role: str,
    model: str,
    run_id: str | None = None,
    backend_id: str | None = None,
    thinking: bool | None = None,
    *,
    debug_payloads: bool = False,
) -> str:
    """Record an in-flight request and return its token (stable identifier).

    Never raises: on internal failure, returns an empty string that `end`
    ignores silently.
    """
    try:
        token = uuid.uuid4().hex
        entry = _Entry(
            id=token,
            token=token,
            role=str(role),
            model=str(model),
            run_id=None if run_id is None else str(run_id),
            backend_id=None if backend_id is None else str(backend_id),
            thinking=None if thinking is None else bool(thinking),
            started_at=datetime.now(UTC),
            started_monotonic=time.monotonic(),
            debug_payloads=bool(debug_payloads),
            status="queued",
        )
        with _LOCK:
            _ENTRIES[token] = entry
        return token
    except Exception:  # noqa: BLE001 - the HUD must never break an LLM call
        return ""


def set_request(token: str, payload: dict[str, Any]) -> None:
    """Attach the sanitized snapshot of the body **actually** emitted.

    Called at the common transport point, once per real attempt (transport
    fallback included: the last emitted request wins). No effect if the token
    is unknown, already finished, or if debug payloads are disabled.
    """
    if not token:
        return
    try:
        clean = sanitize_payload(payload)
        if not isinstance(clean, dict):
            return
        size = len(_serialize(clean).encode("utf-8"))
        with _LOCK:
            entry = _ENTRIES.get(token)
            if entry is None or not entry.debug_payloads:
                return
            _ENTRIES[token] = replace(entry, request_payload=clean, request_bytes=size)
    except Exception:  # noqa: BLE001
        return


def set_phase(token: str, phase: str) -> None:
    """Update the phase of an in-flight call (`queued`, `rate_limited`, `running`).

    Defensive like the rest of the registry: never raises, ignores an unknown
    token, an unrecognized phase or an already finished entry (a terminal status
    set by `set_call` is never overwritten). Terminal statuses
    therefore remain the responsibility of `set_call` / `end`.
    """
    if not token or not isinstance(phase, str) or phase not in INFLIGHT_PHASES:
        return
    try:
        with _LOCK:
            entry = _ENTRIES.get(token)
            if entry is None or entry.status not in INFLIGHT_PHASES:
                return
            _ENTRIES[token] = replace(entry, status=phase)
    except Exception:  # noqa: BLE001
        return


def set_call(token: str, llm_call_id: int | None, status: str) -> None:
    """Attach the `llm_calls` identifier and the final status to the entry."""
    if not token:
        return
    try:
        with _LOCK:
            entry = _ENTRIES.get(token)
            if entry is None:
                return
            _ENTRIES[token] = replace(
                entry,
                llm_call_id=None if llm_call_id is None else int(llm_call_id),
                status=str(status),
            )
    except Exception:  # noqa: BLE001
        return


def end(token: str) -> None:
    """Remove a request from the registry (idempotent, never an exception).

    The entry joins the bounded cache of finished calls: a click that follows the
    end can still open the detail without a database request.
    """
    if not token:
        return
    try:
        now = time.monotonic()
        with _LOCK:
            entry = _ENTRIES.pop(token, None)
            if entry is None:
                return
            finished = replace(
                entry,
                status="ok" if entry.status in INFLIGHT_PHASES else entry.status,
                ended_at=datetime.now(UTC),
                ended_monotonic=now,
            )
            _COMPLETED[finished.id] = finished
            _prune_completed(now)
    except Exception:  # noqa: BLE001
        return


def get(call_id: str) -> dict[str, Any] | None:
    """Snapshot of an entry (in-flight or recently finished), or `None`.

    No database access: the request is only attached if debug was active at
    the start of the call.
    """
    if not call_id:
        return None
    try:
        with _LOCK:
            entry = _ENTRIES.get(call_id) or _COMPLETED.get(call_id)
        if entry is None:
            return None
        if entry.ended_monotonic is not None:
            elapsed = max(0, int((entry.ended_monotonic - entry.started_monotonic) * 1000))
        else:
            elapsed = max(0, int((time.monotonic() - entry.started_monotonic) * 1000))
        return {
            "id": entry.id,
            "role": entry.role,
            "model": entry.model,
            "run_id": entry.run_id,
            "backend_id": entry.backend_id,
            "thinking": entry.thinking,
            "status": entry.status,
            "started_at": entry.started_at.isoformat(),
            "elapsed_ms": elapsed,
            "debug_payloads": entry.debug_payloads,
            "request_payload": entry.request_payload,
            "request_bytes": entry.request_bytes,
            "llm_call_id": entry.llm_call_id,
        }
    except Exception:  # noqa: BLE001
        return None


def snapshot() -> list[dict[str, Any]]:
    """Sorted copy (most recent first) of the in-flight requests.

    `started_at` is a UTC ISO 8601 string and `elapsed_ms` a positive integer:
    the result is directly serializable by the API, without secret or prompt.
    """
    try:
        now = time.monotonic()
        with _LOCK:
            entries = sorted(
                _ENTRIES.values(), key=lambda entry: entry.started_monotonic, reverse=True
            )
        rows: list[dict[str, Any]] = [
            {
                "id": entry.id,
                "role": entry.role,
                "model": entry.model,
                "run_id": entry.run_id,
                "backend_id": entry.backend_id,
                "thinking": entry.thinking,
                "status": entry.status,
                "started_at": entry.started_at.isoformat(),
                "elapsed_ms": max(0, int((now - entry.started_monotonic) * 1000)),
                "llm_call_id": entry.llm_call_id,
            }
            for entry in entries
        ]
        return rows
    except Exception:  # noqa: BLE001
        return []


def completed_snapshot() -> list[dict[str, Any]]:
    """Sorted copy (most recent first) of the recently finished calls.

    Same shape as `snapshot`, but the status is terminal (`ok`, `error`,
    `canceled`) and `elapsed_ms` is frozen at the end (`ended - started`). The list
    is bounded by the finished cache (20 entries, 60 s TTL) and carries neither
    payload nor secret: only the tracking metadata.
    """
    try:
        now = time.monotonic()
        with _LOCK:
            _prune_completed(now)
            entries = sorted(
                _COMPLETED.values(),
                key=lambda entry: (
                    entry.ended_monotonic
                    if entry.ended_monotonic is not None
                    else entry.started_monotonic
                ),
                reverse=True,
            )
        rows: list[dict[str, Any]] = []
        for entry in entries:
            ended = (
                entry.ended_monotonic
                if entry.ended_monotonic is not None
                else entry.started_monotonic
            )
            rows.append(
                {
                    "id": entry.id,
                    "role": entry.role,
                    "model": entry.model,
                    "run_id": entry.run_id,
                    "backend_id": entry.backend_id,
                    "thinking": entry.thinking,
                    "status": entry.status,
                    "started_at": entry.started_at.isoformat(),
                    "elapsed_ms": max(0, int((ended - entry.started_monotonic) * 1000)),
                    "llm_call_id": entry.llm_call_id,
                }
            )
        return rows
    except Exception:  # noqa: BLE001
        return []


def clear() -> None:
    """Clear the registry (unit tests only)."""
    with _LOCK:
        _ENTRIES.clear()
        _COMPLETED.clear()
