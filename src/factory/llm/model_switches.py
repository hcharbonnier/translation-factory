"""In-run effective model switch metric, derived from persisted provenance.

The metric answers one question: during a run, did the effective model used by
a role change? Every LLM call is already journaled in `llm_calls` with its role,
model, call id and timestamp, so no new table or column is required. The
detector is a pure ordering pass over those rows; the report is persisted in
the existing `jobs.result` JSON metrics structure.

Switch sources covered by the detector:

- a retry on the same model is not a switch (same role, same model);
- a fallback or an admin change that makes the same role use another model is
  a switch;
- the translation stream groups `translator` and `second_chance_translator`:
  a second chance served by another model is a switch, the same model is not.

Only observations are compared; routing is never touched. The tracker is
thread-safe so concurrent callers cannot lose or double-count an event. The
metric can only see journaled calls: a future routing fallback must journal
each attempt for the model change to be visible here.

This metric is distinct from `ModelDriftGuard.model_switches`: the guard
compares role specs at stage boundaries (configuration drift), while this
report compares the models actually journaled per call. The result keys are
therefore prefixed `effective_model_` to keep the two counts unambiguous.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import Job, LlmCall

# Roles that belong to the same effective translation stream: the deferred
# second chance re-translates flagged windows, so a different model there is a
# model switch for the translation work of the run.
TRANSLATION_STREAM_ROLES = frozenset({"translator", "second_chance_translator"})
TRANSLATION_STREAM = "translation"
UNKNOWN_PHASE = "unknown"


def stream_key(role: str) -> str:
    """Stable stream a role belongs to for switch detection."""
    return TRANSLATION_STREAM if role in TRANSLATION_STREAM_ROLES else role


@dataclass(frozen=True)
class ModelSwitchEvent:
    """One observed effective model change, with stable call provenance."""

    role: str
    from_model: str
    to_model: str
    call_id: int | None = None
    run_id: str | None = None
    phase: str | None = None
    timestamp: datetime | None = None

    def as_dict(self) -> dict[str, Any]:
        """JSON-ready event (timestamp as ISO-8601, never a raw datetime)."""
        return {
            "role": self.role,
            "from_model": self.from_model,
            "to_model": self.to_model,
            "call_id": self.call_id,
            "run_id": self.run_id,
            "phase": self.phase,
            "timestamp": self.timestamp.isoformat() if self.timestamp is not None else None,
        }


def count_by_phase(events: Sequence[ModelSwitchEvent]) -> dict[str, int]:
    """Switch counts grouped by phase (`unknown` when absent)."""
    counts: dict[str, int] = {}
    for event in events:
        phase = event.phase or UNKNOWN_PHASE
        counts[phase] = counts.get(phase, 0) + 1
    return counts


class ModelSwitchTracker:
    """Concurrency-safe, order-dependent tracker of effective model changes.

    The first observation of a stream establishes its baseline (no event). A
    later observation of another model appends exactly one event; repeating the
    same model never does. All state is guarded by a lock, so concurrent
    observers cannot lose or duplicate a count.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last_model: dict[str, str] = {}
        self._events: list[ModelSwitchEvent] = []

    def observe(
        self,
        *,
        role: str,
        model: str,
        call_id: int | None = None,
        run_id: str | None = None,
        phase: str | None = None,
        timestamp: datetime | None = None,
    ) -> ModelSwitchEvent | None:
        """Observe one call; return the switch event it creates, if any."""
        if not model:
            return None
        key = stream_key(role)
        with self._lock:
            previous = self._last_model.get(key)
            if previous == model:
                return None
            self._last_model[key] = model
            if previous is None:
                return None
            event = ModelSwitchEvent(
                role=role,
                from_model=previous,
                to_model=model,
                call_id=call_id,
                run_id=run_id,
                phase=phase,
                timestamp=timestamp,
            )
            self._events.append(event)
            return event

    @property
    def events(self) -> list[ModelSwitchEvent]:
        with self._lock:
            return list(self._events)

    @property
    def count(self) -> int:
        with self._lock:
            return len(self._events)

    def by_phase(self) -> dict[str, int]:
        """Switch counts grouped by phase (`unknown` when absent)."""
        return count_by_phase(self.events)


@dataclass(frozen=True)
class ModelSwitchReport:
    """Result of one provenance scan: events plus the number of calls read."""

    events: tuple[ModelSwitchEvent, ...]
    calls: int

    @property
    def count(self) -> int:
        return len(self.events)

    def by_phase(self) -> dict[str, int]:
        return count_by_phase(self.events)

    def as_dict(self) -> dict[str, Any]:
        return {
            "calls": self.calls,
            "effective_model_switches": self.count,
            "model_switch_by_phase": self.by_phase(),
            "model_switch_events": [event.as_dict() for event in self.events],
        }

    def result_fields(self) -> dict[str, Any]:
        """Fields to merge into a job result, empty when no call was read.

        Keeping the empty case empty preserves the historical result shape of
        jobs that never call the LLM (fake stages, import-only runs).
        """
        if self.calls == 0:
            return {}
        fields: dict[str, Any] = {"effective_model_switches": self.count}
        if self.events:
            fields["model_switch_events"] = [event.as_dict() for event in self.events]
            fields["model_switch_by_phase"] = self.by_phase()
        return fields


async def collect_model_switches(
    session: AsyncSession,
    *,
    job_id: int | None = None,
    job_ids: Sequence[int] | None = None,
    run_id: str | None = None,
    work_id: str | None = None,
) -> ModelSwitchReport:
    """Read `llm_calls` for one scope and return the ordered switch report.

    Scope precedence is not exclusive: any combination of `job_id`, `job_ids`,
    `run_id` and `work_id` narrows the scan. `job_ids` is the cross-job form
    used by a sequence: all calls are ordered together, so a model change
    between two child jobs is still one switch of the run. `phase` comes from
    the owning job stage when a call carries a `job_id`; calls outside a job
    keep an empty phase rather than an invented value. Only committed
    `llm_calls` rows are visible: the manager runs this scan after the stage
    closes its sessions, and callers treat an unreadable journal as fail-open.
    """
    if job_ids is not None and not job_ids:
        return ModelSwitchReport(events=(), calls=0)
    stmt = (
        select(
            LlmCall.id,
            LlmCall.role,
            LlmCall.model,
            LlmCall.run_id,
            LlmCall.created_at,
            Job.stage,
        )
        .outerjoin(Job, Job.id == LlmCall.job_id)
    )
    if job_id is not None:
        stmt = stmt.where(LlmCall.job_id == job_id)
    if job_ids is not None:
        stmt = stmt.where(LlmCall.job_id.in_(list(job_ids)))
    if run_id is not None:
        stmt = stmt.where(LlmCall.run_id == run_id)
    if work_id is not None:
        stmt = stmt.where(
            LlmCall.job_id.in_(select(Job.id).where(Job.work_id == work_id))
        )
    stmt = stmt.order_by(LlmCall.created_at.asc(), LlmCall.id.asc())

    rows = (await session.execute(stmt)).all()
    tracker = ModelSwitchTracker()
    for call_id, role, model, call_run_id, created_at, stage in rows:
        tracker.observe(
            role=role,
            model=model,
            call_id=call_id,
            run_id=call_run_id,
            phase=stage,
            timestamp=created_at,
        )
    return ModelSwitchReport(events=tuple(tracker.events), calls=len(rows))
