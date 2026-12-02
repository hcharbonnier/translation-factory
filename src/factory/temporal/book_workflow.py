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

from factory.prepass.delta import DeltaObservation
from factory.temporal.activities.audit import (
    DELTA_ACTIVITY_TIMEOUT,
    arc_audit_activity,
    delta_discovery_activity,
    seam_activity,
)
from factory.temporal.activities.translation import (
    ACTIVITY_TIMEOUT,
    RETRY_POLICY,
    BookSummary,
    budget_status_activity,
    summarize_activity,
    work_metadata_activity,
)
from factory.temporal.arc_workflow import ArcWorkflow
from factory.translation.pipeline import ChapterResult, resume_stabilization_order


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

    async def _seam_arc(
        self, work_id: str, arc: ArcInfo, seam_chapters: int
    ) -> list[ChapterResult]:
        """Stabilise une couture et sa cascade N-1 → N, au plus une fois par chapitre.

        Les `seam_chapters` premiers chapitres sont toujours réévalués. Si le
        dernier chapitre d'un paquet change, le paquet suivant est réévalué ;
        sinon son contexte est stable et la cascade s'arrête. Une activité qui
        ne renvoie aucun résultat arrête également la progression (comportement
        conservateur, sans réinventer d'état). Retourne les résultats de
        couture (D-9 : leurs locuteurs alimentent le balayage delta).
        """
        collected: list[ChapterResult] = []
        if seam_chapters <= 0 or arc.arc_index == 0:
            return collected
        position = 0
        rounds = 0
        max_rounds = (len(arc.chapter_indices) + seam_chapters - 1) // seam_chapters
        while position < len(arc.chapter_indices) and rounds < max_rounds:
            indices = arc.chapter_indices[position : position + seam_chapters]
            await self._wait_while_paused()
            results = await workflow.execute_activity(
                seam_activity,
                args=[work_id, indices],
                start_to_close_timeout=ACTIVITY_TIMEOUT,
                retry_policy=RETRY_POLICY,
            )
            collected.extend(results)
            rounds += 1
            position += len(indices)
            if not results or results[-1].skipped:
                break
        return collected

    async def _stabilize_resume(
        self, work_id: str, plan: list[int], seam_chapters: int
    ) -> None:
        """Point fixe de reprise, identique a la stabilisation de `run_translation`.

        Temporal ne rejoue pas une activite d'arc deja terminee : sans cette
        passe, un segment marque `stale` pendant une pause (ou une couture dont
        l'amont a change) resterait servi. Chaque chapitre est revalide dans
        l'ordre de dependance via `translate_chapter` ; un chapitre a jour est
        saute sans appel LLM (`_is_finalized`). Le decoupage reprend la borne
        de couture pour rester dans le timeout de `seam_activity`.
        """
        step = max(1, seam_chapters)
        for position in range(0, len(plan), step):
            await self._wait_while_paused()
            await workflow.execute_activity(
                seam_activity,
                args=[work_id, plan[position : position + step]],
                start_to_close_timeout=ACTIVITY_TIMEOUT,
                retry_policy=RETRY_POLICY,
            )

    @workflow.run
    async def run(
        self, work_id: str, arcs: list[ArcInfo], arc_concurrency: int, gate: bool,
        seam_chapters: int = 2, paused: bool = False, force: bool = False,
        stabilization: list[int] | None = None,
    ) -> BookSummary:
        # Robustesse de deserialisation : quand le SDK ne peut pas appliquer les
        # types (nombre d'arguments transmis different de la signature, defauts
        # non fournis), les arcs arrivent en dicts — on les renormalise ici.
        arcs = [a if isinstance(a, ArcInfo) else ArcInfo(**dict(a)) for a in arcs]
        # Plan de stabilisation de reprise (harmonisation CLI/Temporal) : etabli
        # sur les arcs complets du premier run, puis porte par `continue-as-new`
        # (le run suivant ne voit que les arcs restants). Meme regle que le CLI :
        # tous les chapitres dans l'ordre N-1 -> N, staleness residuelle comprise.
        plan = stabilization
        if plan is None:
            plan = resume_stabilization_order(
                index for arc in arcs for index in arc.chapter_indices
            )
        # Etat de pause porte par `continue-as-new` (BF-01) : un signal recu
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
            batch_results = await asyncio.gather(*handles)

            has_more = offset < len(arcs)
            # La pause manuelle reste une frontière **entre lots**. Le budget et
            # la couture, eux, sont contrôlés après chaque lot, dernier compris.
            if has_more and gate:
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

            # M4/A-4 : couture du dernier lot incluse, puis cascade bornée.
            seam_results: list[ChapterResult] = []
            for arc in batch:
                seam_results.extend(await self._seam_arc(work_id, arc, seam_chapters))

            # D-9 : balayage delta à la frontière de lot — « entre deux lots et
            # en fin de run » (le balayage de chaque lot s'exécute à sa
            # frontière, dernière comprise ; un lot = `arc_concurrency` arcs
            # partageant la même version de bible, invariant 8). Append-only :
            # aucune décision n'est modifiée, les découvertes restent non
            # décidées jusqu'au namer ; `invalidate_stale` ne marque que les
            # fenêtres dont le texte contient la nouvelle forme.
            #
            # `workflow.patched` : les runs déjà en vol ont un historique qui
            # contient les activités de fin (audit/métadonnées) sans ce
            # balayage ; sans marqueur, leur rejeu diverge (NonDeterminismError).
            if workflow.patched("d9-delta-discovery"):
                observations = [
                    DeltaObservation(form=form, chapter=result.chapter_index)
                    for results in (*batch_results, seam_results)
                    for result in results
                    for form in result.delta_speakers
                ]
                await self._wait_while_paused()
                delta_outcome = await workflow.execute_activity(
                    delta_discovery_activity,
                    args=[
                        work_id,
                        [index for arc in batch for index in arc.chapter_indices],
                        observations,
                    ],
                    start_to_close_timeout=DELTA_ACTIVITY_TIMEOUT,
                    retry_policy=RETRY_POLICY,
                )
                # A-8 : échecs de balayage et canal 2 inactif ne sont jamais
                # silencieux (le résultat d'activité n'est pas un bilan
                # persistant — on le trace explicitement).
                if isinstance(delta_outcome, dict):
                    sweep_failures = delta_outcome.get("sweep_failures") or []
                    sweep_skipped = bool(delta_outcome.get("sweep_skipped"))
                else:
                    sweep_failures = getattr(delta_outcome, "sweep_failures", [])
                    sweep_skipped = bool(getattr(delta_outcome, "sweep_skipped", False))
                if sweep_failures:
                    workflow.logger.warning(
                        "delta : %d chapitre(s) non balayé(s) — %s",
                        len(sweep_failures),
                        sweep_failures[:3],
                    )
                if sweep_skipped:
                    workflow.logger.warning(
                        "delta : balayage désactivé (prompt delta absent ou opt-out)"
                    )

            if has_more:
                workflow.continue_as_new(
                    args=(
                        work_id,
                        arcs[offset:],
                        arc_concurrency,
                        gate,
                        seam_chapters,
                        self._paused,
                        force,
                        plan,
                    )
                )

        # Harmonisation de la reprise (CLI <-> Temporal) : le point fixe M4 est
        # la cloture du dernier lot, comme la stabilisation de `run_translation`.
        # Temporal ne rejouant pas les activites d'arc deja terminees, cette
        # passe est la seule qui rattrape une staleness residuelle (segment
        # marque `stale` pendant une pause) et re-coud une couture dont l'amont
        # a change. `workflow.patched` preserve le rejeu des historiques
        # anterieurs a ce correctif.
        if workflow.patched("resume-harmonization-fixpoint"):
            await self._stabilize_resume(work_id, plan, seam_chapters)

        # M4/G-1 : audit de cohérence **fermé** à la fin du run — les écarts
        # `blocking` sont invalidés ciblé, re-traduits et re-audités (borné).
        # Les activités finales suivent la même frontière de pause (BF-01).
        await self._wait_while_paused()
        await workflow.execute_activity(
            arc_audit_activity,
            args=[work_id],
            start_to_close_timeout=ACTIVITY_TIMEOUT,
            retry_policy=RETRY_POLICY,
        )

        # E-4 : étape « métadonnées » (titre/auteur cible pour l'export DC),
        # idempotente — une reprise ne rappelle pas le modèle sans changement.
        await self._wait_while_paused()
        await workflow.execute_activity(
            work_metadata_activity,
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
