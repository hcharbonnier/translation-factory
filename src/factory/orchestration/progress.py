"""Structured progress payloads shared by the pipeline stages.

The legacy payload ``{phase, current, total, message}`` stays authoritative for
old clients: ``phase`` is the current task / sub-step label and ``current`` /
``total`` are its counters. Two optional counters add detail:

- ``overall``: the gauge of the whole stage (``{current, total, unit, label}``);
- ``task``: the gauge of the active sub-step (same shape).

``unit`` is a short stable token (``chapters``, ``segments``, ``windows``,
``arcs``, ``findings``, ``calls``, ``rounds``, ``steps``); ``label`` is a stable
token naming the stage or the task, resolved to a localized text by the web UI.
Unknown or absent fields are always tolerated by the readers.
"""

from __future__ import annotations

from typing import Any

#: Stable unit tokens understood by the web UI.
UNITS = frozenset(
    {
        "chapters",
        "segments",
        "windows",
        "arcs",
        "findings",
        "calls",
        "rounds",
        "steps",
    }
)

#: Stable stage tokens (``overall.label``).
STAGES = frozenset({"prepass", "translate", "qa", "audit"})

#: Stable task tokens (``task.label``).
TASKS = frozenset(
    {
        "map",
        "summaries",
        "reduction",
        "nomenclature",
        "style",
        "naming",
        "review",
        "freeze",
        "heritage",
        "translation",
        "qa",
        "seam",
        "second_chance",
        "delta",
        "re_translation",
        "audit_checks",
        "tu_vous",
        "style_metrics",
        "style_drift",
        "audit_correction",
    }
)


def counter(
    current: int,
    total: int,
    unit: str | None = None,
    label: str | None = None,
) -> dict[str, Any]:
    """Build a counter object, keeping only meaningful optional fields."""
    value: dict[str, Any] = {"current": int(current), "total": int(total)}
    if unit:
        value["unit"] = str(unit)
    if label:
        value["label"] = str(label)
    return value


def progress_event(
    phase: str,
    current: int,
    total: int,
    message: str = "",
    *,
    overall: dict[str, Any] | None = None,
    task: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Legacy-compatible progress event with optional structured counters."""
    payload: dict[str, Any] = {
        "phase": str(phase),
        "current": int(current),
        "total": int(total),
    }
    if message:
        payload["message"] = str(message)
    if overall is not None:
        payload["overall"] = dict(overall)
    if task is not None:
        payload["task"] = dict(task)
    return payload


def enrich(
    event: dict[str, Any],
    *,
    overall: dict[str, Any] | None = None,
    task: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a copy of an existing payload with unset structured counters.

    Existing ``overall`` / ``task`` values are never overwritten, so a nested
    stage can enrich a richer child event without losing its detail.
    """
    payload = dict(event)
    if overall is not None:
        payload.setdefault("overall", dict(overall))
    if task is not None:
        payload.setdefault("task", dict(task))
    return payload
