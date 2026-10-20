"""BookWorkflow (M3/M4) : racine, séquence des arcs, continue-as-new, budget, couture, audit.

- Arcs exécutés en parallèle (concurrency `arc_concurrency`), par lots.
- `continue-as-new` entre les lots pour borner l'historique (des milliers de ch.).
- Signaux `pause` / `resume` / `stop` : plafond de budget branché sur Temporal.
- M4 : couture (seam) entre arcs adjacents, audit de cohérence, invalidation.
- Manipule des IDs uniquement (invariant 1) ; l'agrégat final est lu en base.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from temporalio import workflow
from temporalio.exceptions import ApplicationError

from factory.temporal.activities.audit import (
    arc_audit_activity,
    seam_activity,
)
from factory.temporal.activities.translation import (
    ACTIVITY_TIMEOUT,
    RETRY_POLICY,
    BookSummary,
    budget_status_activity,
    summarize_activity,
)
from factory.temporal.arc_workflow import ArcWorkflow


class BudgetStopped(ApplicationError):
    """Plafond de budget atteint (signal `stop` ou statut `stop`) : arrêt du run."""

    def __init__(self, message: str) -> None:
        super().__init__(message, non_retryable=True)


@dataclass
class ArcInfo:
    arc_id: str
    arc_index: int
    chapter_indices: list[int]


@workflow.defn
class BookWorkflow:
    def __init__(self) -> None:
        self._paused = False
        self._stopped = False
        self._at_gate = False

    @workflow.signal
    def pause(self) -> None:
        self._paused = True

    @workflow.signal
    def resume(self) -> None:
        self._paused = False

    @workflow.signal
    def stop(self) -> None:
        """Arrêt **différé** : le run s'interrompt au prochain gate (lot d'arcs terminé).

        Réservé à l'arrêt différé (le bouton « Arrêter » de la webui annule le
        workflow, ce qui interrompt les activités en cours et leurs requêtes
        LLM — cf. `RealTemporalBridge.stop`).
        """
        self._stopped = True

    @workflow.query
    def state(self) -> dict[str, object]:
        return {"paused": self._paused, "stopped": self._stopped, "at_gate": self._at_gate}

    async def _wait_resume(self) -> None:
        self._paused = True
        self._at_gate = True
        await workflow.wait_condition(lambda: (not self._paused) or self._stopped)
        self._at_gate = False
        if self._stopped:
            raise BudgetStopped("run stoppé (signal `stop`)")

    @workflow.run
    async def run(
        self, work_id: str, arcs: list[ArcInfo], arc_concurrency: int, gate: bool,
        seam_chapters: int = 2,
    ) -> BookSummary:
        offset = 0
        while offset < len(arcs):
            batch = arcs[offset : offset + arc_concurrency]
            offset += arc_concurrency
            handles = [
                workflow.execute_child_workflow(
                    ArcWorkflow.run,
                    args=[work_id, arc.arc_index, arc.chapter_indices],
                    id=arc.arc_id,
                )
                for arc in batch
            ]
            await asyncio.gather(*handles)

            # M4 : couture entre arcs adjacents (retraduction des premiers chapitres).
            for arc in batch:
                if arc.arc_index == 0:
                    continue
                seam_indices = arc.chapter_indices[:seam_chapters]
                if seam_indices:
                    await workflow.execute_activity(
                        seam_activity,
                        args=[work_id, seam_indices],
                        start_to_close_timeout=ACTIVITY_TIMEOUT,
                        retry_policy=RETRY_POLICY,
                    )

            if offset < len(arcs):
                if gate:
                    await self._wait_resume()
                status = await workflow.execute_activity(
                    budget_status_activity,
                    args=[work_id],
                    start_to_close_timeout=ACTIVITY_TIMEOUT,
                    retry_policy=RETRY_POLICY,
                )
                if self._stopped or status == "stop":
                    raise BudgetStopped(
                        "run stoppé (signal `stop`)"
                        if self._stopped
                        else "run stoppé : plafond de budget atteint"
                    )
                if status == "pause":
                    await self._wait_resume()
                workflow.continue_as_new(
                    args=(work_id, arcs[offset:], arc_concurrency, gate, seam_chapters)
                )

        # M4 : audit de cohérence (lecture seule, à la fin du run).
        await workflow.execute_activity(
            arc_audit_activity,
            args=[work_id],
            start_to_close_timeout=ACTIVITY_TIMEOUT,
            retry_policy=RETRY_POLICY,
        )

        return await workflow.execute_activity(
            summarize_activity,
            args=[work_id],
            start_to_close_timeout=ACTIVITY_TIMEOUT,
            retry_policy=RETRY_POLICY,
        )
