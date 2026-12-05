"""Bounded and sanitized views of persisted LLM debug payloads.

The live HUD and the Provenance page share the same limits: at most 1 MiB per
body, and a JSON-safe deep copy that drops any authentication field. The call
log does not read these columns; only the detail endpoints do.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import JSON, and_, or_
from sqlalchemy.sql.elements import ColumnElement

from factory.db.orm import LlmCall
from factory.llm import inflight

#: Bound of a payload returned by a detail endpoint (1 MiB).
MAX_PAYLOAD_BYTES = 1024 * 1024

#: Reason returned when a persisted call carries no debug body at all.
UNAVAILABLE_REASON = (
    "no debug payload recorded (llm_debug_payloads off at call time or not captured)"
)


def serialize(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def has_debug_payload_expression() -> ColumnElement[bool]:
    """SQL predicate: the row carries a request or response debug body.

    JSON columns store a Python None as JSON null, while legacy or external
    rows may hold SQL NULL. Both must count as absent, so the request column
    needs a SQL-NULL guard and a JSON-null guard. The response column is plain
    text and only needs the SQL-NULL guard. This stays portable across the
    SQLite JSON variant and PostgreSQL JSONB used by `JsonType`.
    """
    return or_(
        and_(
            LlmCall.request_payload.is_not(None),
            LlmCall.request_payload.is_not(JSON.NULL),
        ),
        LlmCall.response_payload.is_not(None),
    )


def cap_payload(value: Any) -> tuple[Any, bool]:
    """Bound a payload size; returns `(value, truncated)`.

    Payloads are JSON or text. Above `MAX_PAYLOAD_BYTES`, the value is replaced
    by a text prefix: the API says explicitly that it is truncated instead of
    returning a document that would saturate the browser.
    """
    if value is None:
        return None, False
    text = value if isinstance(value, str) else serialize(value)
    raw = text.encode("utf-8")
    if len(raw) <= MAX_PAYLOAD_BYTES:
        return value, False
    return raw[:MAX_PAYLOAD_BYTES].decode("utf-8", errors="ignore"), True


def thinking_flag(value: Any) -> bool | None:
    """Reasoning active/inactive flag from the persisted debug dictionary."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, dict):
        raw = value.get("thinking")
        if raw is False:
            return False
        if isinstance(raw, dict):
            return raw.get("type") != "disabled"
        if value.get("reasoning_effort") is not None:
            return True
    return None


def reasoning_note(value: Any) -> str | None:
    """Compact note of the reasoning levers actually sent."""
    if not isinstance(value, dict) or not value:
        return None
    return serialize(value)


def row_payload_view(row: LlmCall) -> dict[str, Any]:
    """Capped, sanitized payload fields of one persisted `llm_calls` row.

    The persisted body is sanitized again here: a row written by an older
    version or another process must never leak an authentication header or key,
    even if the filter did not exist at write time.
    """
    request_payload, request_truncated = cap_payload(
        inflight.sanitize_payload(row.request_payload)
    )
    response_payload, response_truncated = cap_payload(row.response_payload)
    available = row.request_payload is not None or row.response_payload is not None
    return {
        "available": available,
        "reason": None if available else UNAVAILABLE_REASON,
        "request_payload": request_payload,
        "request_bytes": row.request_bytes,
        "response_payload": response_payload,
        "response_bytes": row.response_bytes,
        "truncated": request_truncated or response_truncated,
    }


def provenance_debug_view(row: LlmCall) -> dict[str, Any]:
    """Structured debug view for the provenance endpoint.

    `thinking` is the persisted reasoning dictionary itself (not just a flag),
    so a historical call keeps the exact levers that were sent.
    """
    view = row_payload_view(row)
    thinking, thinking_truncated = cap_payload(inflight.sanitize_payload(row.thinking))
    view["thinking"] = thinking
    view["truncated"] = bool(view["truncated"] or thinking_truncated)
    return view
