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

    async def _wait_while_paused(self) -> None:
        """Attend la reprise tant qu'une pause est demandée (BF-01).

        La pause s'applique aux **frontières de lot** : aucune activité, aucune
        couture et aucun nouveau lot d'arcs ne démarre tant que la reprise n'est
        pas demandée — le lot en cours, lui, va à son terme (jamais d'unité
        coupée en plein milieu).
        """
        if not self._paused:
            return
        self._at_gate = True
        await workflow.wait_condition(lambda: (not self._paused) or self._stopped)
        self._at_gate = False
        if self._stopped:
            raise BudgetStopped("run stoppé (signal `stop`)")

    async def _wait_resume(self) -> None:
        """Pause **forcée** à chaque frontière de lot (mode `gate`, approbation manuelle)."""
        self._paused = True
        await self._wait_while_paused()

    @workflow.run
    async def run(
        self, work_id: str, arcs: list[ArcInfo], arc_concurrency: int, gate: bool,
        seam_chapters: int = 2, paused: bool = False, force: bool = False,
    ) -> BookSummary:
        # Robustesse de désérialisation : quand le SDK ne peut pas appliquer les
        # types (nombre d'arguments transmis différent de la signature, défauts
        # non fournis), les arcs arrivent en dicts — on les renormalise ici.
        arcs = [a if isinstance(a, ArcInfo) else ArcInfo(**dict(a)) for a in arcs]
        # État de pause porté par `continue-as-new` (BF-01) : un signal reçu
        # juste avant la bascule ne se perd pas — le run suivant reprend en pause.
        self._paused = self._paused or paused
        offset = 0
        while offset < len(arcs):
            if self._paused:
                await self._wait_while_paused()
            batch = arcs[offset : offset + arc_concurrency]
            offset += arc_concurrency
            handles = [
                workflow.execute_child_workflow(
                    ArcWorkflow.run,
                    args=[work_id, arc.arc_index, arc.chapter_indices, force],
                    id=arc.arc_id,
                )
                for arc in batch
            ]
            await asyncio.gather(*handles)

            if offset < len(arcs):
                # Frontière de lot : la pause et le budget sont consultés **avant**
                # les coutures — pendant une pause ou un arrêt budgétaire, aucun
                # appel LLM supplémentaire ne part (BF-01).
                if gate:
                    await self._wait_resume()
                elif self._paused:
                    await self._wait_while_paused()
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
                    # Pause **budgétaire** : attente forcée jusqu'à un signal de
                    # reprise (l'opérateur arbitre avant tout appel LLM suivant).
                    await self._wait_resume()
                elif self._paused:
                    await self._wait_while_paused()

                # M4 : couture entre arcs adjacents (retraduction des premiers chapitres).
                for arc in batch:
                    if arc.arc_index == 0:
                        continue
                    seam_indices = arc.chapter_indices[:seam_chapters]
                    if seam_indices:
                        # Frontière avant **chaque** activité : une pause reçue
                        # pendant une couture interdit le lancement de la suivante.
                        await self._wait_while_paused()
                        await workflow.execute_activity(
                            seam_activity,
                            args=[work_id, seam_indices],
                            start_to_close_timeout=ACTIVITY_TIMEOUT,
                            retry_policy=RETRY_POLICY,
                        )
                workflow.continue_as_new(
                    args=(
                        work_id,
                        arcs[offset:],
                        arc_concurrency,
                        gate,
                        seam_chapters,
                        self._paused,
                        force,
                    )
                )

        # M4 : audit de cohérence (lecture seule, à la fin du run).
        # Les activités finales suivent la même frontière de pause (BF-01).
        await self._wait_while_paused()
        await workflow.execute_activity(
            arc_audit_activity,
            args=[work_id],
            start_to_close_timeout=ACTIVITY_TIMEOUT,
            retry_policy=RETRY_POLICY,
        )

        await self._wait_while_paused()
        return await workflow.execute_activity(
            summarize_activity,
            args=[work_id],
            start_to_close_timeout=ACTIVITY_TIMEOUT,
            retry_policy=RETRY_POLICY,
        )
