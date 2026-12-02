"""ArcWorkflow (M3) : enfant du livre, chapitres séquentiels (continuité).

Exécuté en parallèle (concurrency bornée par le BookWorkflow). À l'intérieur,
les chapitres sont séquentiels pour préserver la continuité (résumé du chapitre
précédent + dernières lignes traduites en verbatim). Le premier chapitre d'un
arc non initial (couture inter-arcs) est exclu de ce workflow parallèle : il est
traduit uniquement par les passes ordonnées du BookWorkflow. Chaque chapitre est
un ChapterWorkflow enfant (historique borné, reprise propre).
"""

from __future__ import annotations

from temporalio import workflow

from factory.temporal.chapter_workflow import ChapterWorkflow
from factory.translation.pipeline import ChapterResult


@workflow.defn
class ArcWorkflow:
    @workflow.run
    async def run(
        self, work_id: str, arc_index: int, chapter_indices: list[int], force: bool = False
    ) -> list[ChapterResult]:
        # F1 : strict seam sequencing. The first chapter of a non-initial arc is
        # a seam: it depends on the last chapter of the previous arc. It is
        # excluded from the parallel arc child workflow and translated only by
        # the ordered seam/fixpoint activities (`_seam_arc`, `_stabilize_resume`).
        # `patched` keeps replay of histories that already ran this child with
        # the seam included (old in-flight workflows stay deterministic).
        if workflow.patched("arc-seam-exclusion") and arc_index > 0:
            chapter_indices = chapter_indices[1:]
        results: list[ChapterResult] = []
        for chapter_index in chapter_indices:
            result = await workflow.execute_child_workflow(
                ChapterWorkflow.run,
                args=[work_id, chapter_index, force],
                id=f"{work_id}.a{arc_index:02d}.c{chapter_index:04d}",
            )
            results.append(result)
        return results
