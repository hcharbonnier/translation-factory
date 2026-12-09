"""Shared execution guards (BF-05/BF-06) -- budget state and launch rules.

Two concerns centralized here so they are applied **the same way** by all entry
points (Webui, direct API, CLI, Temporal, review):

- the **operator** budget state (`pause` / `resume` / `stop` logged in
  `audit_log`) and the list of stages that consume the LLM;
- the launch rule: an archived work, a budget outside `running`, or an active job
  block execution -- without depending on the button used in the UI.

`factory.web.budgetstate` re-exports these primitives for the system screens.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.db.orm import AuditLog
from factory.llm.config_store import effective_models

BUDGET_ACTIONS: dict[str, str] = {
    "budget.pause": "paused",
    "budget.resume": "running",
    "budget.stop": "stopped",
}
# Stages refused outside the `running` budget: `pipeline` (full chain) is
# included because it triggers LLM-consuming stages (pre-pass, translation);
# `rename` (N7 renaming) consumes the namer, the reviewer and the council.
LLM_STAGES = frozenset({"prepass", "rename", "translate", "bench", "pipeline"})


async def operator_state(session: AsyncSession) -> tuple[str, datetime | None]:
    """Operator budget state: last logged command (`running` by default)."""
    row = (
        (
            await session.execute(
                select(AuditLog)
                .where(AuditLog.action.in_(tuple(BUDGET_ACTIONS)))
                .order_by(AuditLog.id.desc())
            )
        )
        .scalars()
        .first()
    )
    if row is None:
        return "running", None
    return BUDGET_ACTIONS.get(row.action, "running"), row.created_at


logger = logging.getLogger(__name__)

# Roles whose spec switch is counted at run level: these are the
# only roles whose change invalidates the translated corpus (invariant 6).
MODEL_SWITCH_ROLES = frozenset({"translator", "judge"})


def role_specs(models: Any) -> dict[str, str]:
    """Effective spec of each configured role (model + request settings)."""
    return {role: cfg.spec for role, cfg in models.roles.items()}


async def snapshot_role_specs(session_factory: async_sessionmaker[AsyncSession]) -> dict[str, str]:
    """Snapshot of the active role specs, read from the DB config."""
    async with session_factory() as session:
        models = await effective_models(session)
        await session.commit()
    return role_specs(models)


class ModelDriftGuard:
    """Compare active specs with the run snapshot, warn without ever stopping.

    A model change during a run already costs an invalidation
    (invariant 6): it is reported once per role and per divergence, never
    turned into a failure. Deduplication keys on `(role, expected, current)`,
    so a return to an already reported value does not warn again and a
    new value reports a new divergence.
    """

    def __init__(self, snapshot: Mapping[str, str]) -> None:
        self._snapshot = dict(snapshot)
        self._warned: set[tuple[str, str, str]] = set()
        self._divergences: list[dict[str, str | None]] = []
        # Last spec observed per switch role, seeded from the run snapshot:
        # the first divergent observation already counts as a switch.
        self._last_specs: dict[str, str | None] = {
            role: self._snapshot.get(role) for role in MODEL_SWITCH_ROLES
        }
        self._switch_count = 0

    @property
    def snapshot(self) -> dict[str, str]:
        return dict(self._snapshot)

    @property
    def divergences(self) -> list[dict[str, str | None]]:
        return [dict(entry) for entry in self._divergences]

    @property
    def model_switches(self) -> int:
        """Number of translator/judge switches observed since the snapshot."""
        return self._switch_count

    def _observe_switches(self, current: Mapping[str, str]) -> None:
        for role in sorted(MODEL_SWITCH_ROLES):
            actual = current.get(role)
            if self._last_specs.get(role) == actual:
                continue
            self._last_specs[role] = actual
            self._switch_count += 1

    def observe(self, current: Mapping[str, str]) -> list[dict[str, str | None]]:
        """Record new divergences, log them, and return them."""
        self._observe_switches(current)
        fresh: list[dict[str, str | None]] = []
        for role in sorted(set(self._snapshot) | set(current)):
            expected = self._snapshot.get(role)
            actual = current.get(role)
            if expected == actual:
                continue
            key = (role, expected or "", actual or "")
            if key in self._warned:
                continue
            self._warned.add(key)
            entry: dict[str, str | None] = {
                "role": role,
                "expected": expected,
                "current": actual,
            }
            self._divergences.append(entry)
            fresh.append(entry)
            logger.warning(
                "model drift during run: role=%s expected=%s current=%s",
                role,
                expected,
                actual,
            )
        return fresh

    async def check(self, session_factory: async_sessionmaker[AsyncSession]) -> list[dict[str, str | None]]:
        """Run boundary: compare the active config with the initial snapshot.

        Fail-open: an unreadable configuration must never interrupt the run
        (the guard is a warning, not an execution condition).
        """
        try:
            current = await snapshot_role_specs(session_factory)
        except Exception:
            logger.warning("model drift check skipped: role config unreadable", exc_info=True)
            return []
        return self.observe(current)
