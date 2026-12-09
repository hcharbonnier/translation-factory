"""BookWorkflow (M3/M4): root, sequence of arcs, continue-as-new, budget, seam, audit.

- Arcs run in parallel (concurrency `arc_concurrency`), in batches.
- `continue-as-new` between batches to bound the history (thousands of ch.).
- `pause` / `resume` / `stop` signals: budget ceiling wired to Temporal.
- M4: seam between adjacent arcs, consistency audit, invalidation.
- Manipulates IDs only (invariant 1); the final aggregate is read from the DB.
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
    """Budget ceiling reached (`stop` signal or `stop` status): run stopped."""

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
        """**Deferred** stop: the run stops at the next gate (arc batch finished).

        Reserved for deferred stop (the webui "Stop" button cancels the
        workflow, which interrupts running activities and their LLM requests
        -- cf. `RealTemporalBridge.stop`).
        """
        self._stopped = True

    @workflow.query
    def state(self) -> dict[str, object]:
        return {"paused": self._paused, "stopped": self._stopped, "at_gate": self._at_gate}

    async def _wait_while_paused(self) -> None:
        """Wait for resume while a pause is requested (BF-01).

        The pause applies to **batch boundaries**: no activity, no
        seam and no new arc batch starts until resume is requested -- the current
        batch, however, runs to completion (never a unit cut mid-way).
        """
        if not self._paused:
            return
        self._at_gate = True
        await workflow.wait_condition(lambda: (not self._paused) or self._stopped)
        self._at_gate = False
        if self._stopped:
            raise BudgetStopped("run stoppé (signal `stop`)")

    async def _wait_resume(self) -> None:
        """**Forced** pause at each batch boundary (`gate` mode, manual approval)."""
        self._paused = True
        await self._wait_while_paused()

    async def _seam_arc(
        self, work_id: str, arc: ArcInfo, seam_chapters: int
    ) -> list[ChapterResult]:
        """Stabilize a seam and its N-1 -> N cascade, at most once per chapter.

        The first `seam_chapters` chapters are always re-evaluated. If the
        last chapter of a packet changes, the next packet is re-evaluated;
        otherwise its context is stable and the cascade stops. An activity that
        returns no result also stops progression (conservative behavior, without
        reinventing state). Returns the seam results (D-9: their speakers feed the
        delta sweep).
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
        """Resume fixpoint, identical to the stabilization of `run_translation`.

        Temporal does not replay an already finished arc activity: without this
        pass, a segment marked `stale` during a pause (or a seam whose
        upstream changed) would remain served. Each chapter is revalidated in
        dependency order via `translate_chapter`; a chapter up to date is
        skipped without an LLM call (`_is_finalized`). The split reuses the seam
        bound to stay within the timeout of `seam_activity`.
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
        # Deserialization robustness: when the SDK cannot apply the
        # types (number of arguments passed differs from the signature, defaults
        # not provided), arcs arrive as dicts -- renormalize them here.
        arcs = [a if isinstance(a, ArcInfo) else ArcInfo(**dict(a)) for a in arcs]
        # Resume stabilization plan (CLI/Temporal harmonization): established
        # on the full arcs of the first run, then carried by `continue-as-new`
        # (the next run only sees the remaining arcs). Same rule as the CLI:
        # all chapters in N-1 -> N order, including residual staleness.
        plan = stabilization
        if plan is None:
            plan = resume_stabilization_order(
                index for arc in arcs for index in arc.chapter_indices
            )
        # Pause state carried by `continue-as-new` (BF-01): a signal received
        # just before the switch is not lost -- the next run resumes paused.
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
            # Manual pause remains a boundary **between batches**. Budget and
            # seam, however, are checked after each batch, last included.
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
                # **Budget** pause: forced wait until a resume signal
                # (the operator arbitrates before any further LLM call).
                await self._wait_resume()
            elif self._paused:
                await self._wait_while_paused()

            # M4/A-4: seam of the last batch included, then bounded cascade.
            seam_results: list[ChapterResult] = []
            for arc in batch:
                seam_results.extend(await self._seam_arc(work_id, arc, seam_chapters))

            # D-9: delta sweep at the batch boundary -- "between two batches and
            # at the end of the run" (the sweep of each batch runs at its
            # boundary, last included; a batch = `arc_concurrency` arcs
            # sharing the same bible version, invariant 8). Append-only:
            # no decision is modified, discoveries remain undecided
            # until the namer; `invalidate_stale` only marks the
            # windows whose text contains the new form.
            #
            # `workflow.patched`: runs already in flight have a history that
            # contains the end activities (audit/metadata) without this
            # sweep; without a marker, their replay diverges (NonDeterminismError).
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
                # A-8: sweep failures and inactive channel 2 are never
                # silent (the activity result is not a persistent report --
                # it is traced explicitly).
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

        # Resume harmonization (CLI <-> Temporal): the M4 fixpoint is
        # the closure of the last batch, like the stabilization of `run_translation`.
        # Since Temporal does not replay already finished arc activities, this
        # pass is the only one that catches residual staleness (segment
        # marked `stale` during a pause) and re-sews a seam whose upstream
        # changed. `workflow.patched` preserves the replay of histories
        # earlier than this fix.
        if workflow.patched("resume-harmonization-fixpoint"):
            await self._stabilize_resume(work_id, plan, seam_chapters)

        # M4/G-1: consistency audit **closed** at the end of the run -- the
        # `blocking` discrepancies are targeted-invalidated, re-translated and re-audited (bounded).
        # The final activities follow the same pause boundary (BF-01).
        await self._wait_while_paused()
        await workflow.execute_activity(
            arc_audit_activity,
            args=[work_id],
            start_to_close_timeout=ACTIVITY_TIMEOUT,
            retry_policy=RETRY_POLICY,
        )

        # E-4: "metadata" step (target title/author for DC export),
        # idempotent -- a resume does not call the model again without a change.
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
