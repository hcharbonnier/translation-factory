"""Budget cap per run.

In M1, the budget is checked before each LLM call and raises `BudgetExceeded`
when the cap is reached. The Temporal signals `pause` (90 %) / `stop` (100 %)
will be wired in M3; the threshold logic is already isolated here.

Two independent caps, both checked before each call:

- `limit_usd` (historical): USD cost of the run's calls;
- `limit_tokens` (optional): total input + output tokens of the run. It
  covers models absent from the SDK cost map (`model_cost`), counted
  at 0 $, for which the USD cap can never trip.
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import LlmCall

logger = logging.getLogger(__name__)

#: Runs already warned (one gateway is built per activity for the same run):
#: deduplication is carried by the run identifier, not by the instance.
#: The structure is bounded (FIFO) so that a long-lived worker, which handles
#: many runs, does not grow without limit. Bound semantics: the
#: `_UNPRICED_WARNING_LIMIT` most recent runs are remembered; eviction only
#: touches the oldest. An evicted run (hence outside the window) may
#: emit the warning again if it is seen after eviction: this is assumed and
#: bounded, only the runs in the window keep the "at most once" guarantee.
#: Concurrency: the Temporal activities of the same process execute the
#: mutation in synchronous code without an intermediate `await`, so the section is
#: atomic under the GIL; no lock is needed for this use.
_UNPRICED_WARNING_LIMIT = 1024
_WARNED_UNPRICED_RUNS: OrderedDict[object, None] = OrderedDict()

#: Models whose cost proved unknown at call time (neither reported by the
#: provider nor found in the SDK map), per run. Same bound and deduplication
#: semantics as `_WARNED_UNPRICED_RUNS`, but per (run, model):
#: a model can be mapped and fail at computation (forced identifier,
#: absent usage), which the static inventory does not see.
_WARNED_UNKNOWN_COST_RUNS: OrderedDict[object, set[str]] = OrderedDict()


def reset_unpriced_warning_state() -> None:
    """Reset the warning deduplication (tests)."""
    _WARNED_UNPRICED_RUNS.clear()
    _WARNED_UNKNOWN_COST_RUNS.clear()


class BudgetExceeded(RuntimeError):
    """Budget cap reached: stop of LLM calls."""


@dataclass
class Budget:
    limit_usd: float
    #: A logical run can cover several technical identifiers (translation
    #: and Temporal seams). The tuple preserves order and avoids any mutable state.
    run_id: str | tuple[str, ...] | None = None
    #: Optional token cap (input + output); `None` or <= 0 = disabled.
    limit_tokens: int | None = None
    #: Roles whose model is absent from the SDK cost map (or has zero cost),
    #: as `(role, model)`. Used only for the single warning.
    unpriced_roles: tuple[tuple[str, str], ...] = ()
    _warned_unpriced: bool = field(default=False, init=False, repr=False, compare=False)
    #: Stable key specific to the instance when no `run_id` is provided (avoids
    #: `id()` collisions after memory reuse).
    _instance_key: object = field(default_factory=object, init=False, repr=False, compare=False)

    async def spent(self, session: AsyncSession) -> float:
        stmt = select(func.coalesce(func.sum(LlmCall.cost_usd), 0.0))
        stmt = self._scope(stmt)
        return float((await session.execute(stmt)).scalar_one())

    async def spent_tokens(self, session: AsyncSession) -> int:
        """Total input + output tokens journaled for the run."""
        stmt = select(
            func.coalesce(func.sum(LlmCall.input_tokens + LlmCall.output_tokens), 0)
        )
        stmt = self._scope(stmt)
        return int((await session.execute(stmt)).scalar_one())

    async def _totals(self, session: AsyncSession) -> tuple[float, int]:
        """USD cost and input + output tokens of the run in a single aggregation."""
        stmt = select(
            func.coalesce(func.sum(LlmCall.cost_usd), 0.0),
            func.coalesce(func.sum(LlmCall.input_tokens + LlmCall.output_tokens), 0),
        )
        stmt = self._scope(stmt)
        row = (await session.execute(stmt)).one()
        return float(row[0]), int(row[1])

    def _scope(self, stmt: Any) -> Any:
        if isinstance(self.run_id, tuple):
            return stmt.where(LlmCall.run_id.in_(self.run_id))
        if self.run_id is not None:
            return stmt.where(LlmCall.run_id == self.run_id)
        return stmt

    def _warn_unpriced_once(self) -> None:
        """Warn once per run about roles counted at 0 $ (never stops)."""
        if self._warned_unpriced or self.limit_usd <= 0 or not self.unpriced_roles:
            return
        self._warned_unpriced = True
        key: object = self.run_id if self.run_id is not None else self._instance_key
        if key in _WARNED_UNPRICED_RUNS:
            _WARNED_UNPRICED_RUNS.move_to_end(key)
            return
        _WARNED_UNPRICED_RUNS[key] = None
        while len(_WARNED_UNPRICED_RUNS) > _UNPRICED_WARNING_LIMIT:
            _WARNED_UNPRICED_RUNS.popitem(last=False)
        roles = ", ".join(f"{role} ({model})" for role, model in self.unpriced_roles)
        logger.warning(
            "budget_usd configured but some roles use models absent from the "
            "SDK cost map (cost counted as 0), so the USD cap may never trip: %s",
            roles,
        )

    def warn_unknown_cost(self, model: str) -> None:
        """Warn once per run about an unknown call cost (never stops).

        Called by the gateway when neither the provider nor the SDK map
        gives an amount. The call is journaled at 0 USD; this message is the
        only trace that the USD cap undercounts. Deduplication is bounded
        (same FIFO window as the off-map models) and per (run, model).
        """
        if self.limit_usd <= 0:
            return
        key: object = self.run_id if self.run_id is not None else self._instance_key
        seen = _WARNED_UNKNOWN_COST_RUNS.get(key)
        if seen is None:
            seen = set()
            _WARNED_UNKNOWN_COST_RUNS[key] = seen
            while len(_WARNED_UNKNOWN_COST_RUNS) > _UNPRICED_WARNING_LIMIT:
                _WARNED_UNKNOWN_COST_RUNS.popitem(last=False)
        else:
            _WARNED_UNKNOWN_COST_RUNS.move_to_end(key)
            if model in seen:
                return
        seen.add(model)
        logger.warning(
            "LLM cost unknown for model %s (not reported by the provider and absent "
            "from the SDK cost map): call stored as 0 USD, the USD cap may undercount",
            model,
        )

    async def check(self, session: AsyncSession) -> None:
        """Raise `BudgetExceeded` if a cap is reached (before any LLM call)."""
        self._warn_unpriced_once()
        usd_active = self.limit_usd > 0
        token_cap = self.limit_tokens
        tokens_active = token_cap is not None and token_cap > 0
        if not usd_active and not tokens_active:
            return
        spent, tokens = await self._totals(session)
        if usd_active and spent >= self.limit_usd:
            raise BudgetExceeded(
                f"budget dépassé : {spent:.4f} >= {self.limit_usd:.4f} USD"
            )
        if tokens_active and token_cap is not None and tokens >= token_cap:
            raise BudgetExceeded(
                f"plafond de tokens atteint : {tokens} >= {token_cap} "
                "tokens (budget_token_cap)"
            )

    async def ratio(self, session: AsyncSession) -> float:
        """Fraction of the USD budget consumed (0.0 if no cap)."""
        if self.limit_usd <= 0:
            return 0.0
        return await self.spent(session) / self.limit_usd

    async def ratio_tokens(self, session: AsyncSession) -> float:
        """Fraction of the token cap consumed (0.0 if no cap)."""
        if self.limit_tokens is None or self.limit_tokens <= 0:
            return 0.0
        return await self.spent_tokens(session) / self.limit_tokens

    async def status(self, session: AsyncSession) -> str:
        """Budget state: `ok` (< 90 %), `pause` (90-100 %), `stop` (>= 100 %).

        The Temporal signals `pause` / `stop` will be wired in M3; the threshold
        logic is isolated here to be testable without an orchestrator. The ratio
        kept is the highest of the two configured caps (USD, tokens).
        """
        r = max(await self.ratio(session), await self.ratio_tokens(session))
        if r >= 1.0:
            return "stop"
        if r >= 0.9:
            return "pause"
        return "ok"
