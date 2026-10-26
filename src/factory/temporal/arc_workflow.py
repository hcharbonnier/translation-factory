"""ArcWorkflow (M3) : enfant du livre, chapitres séquentiels (continuité).

Exécuté en parallèle (concurrency bornée par le BookWorkflow). À l'intérieur,
les chapitres sont séquentiels pour préserver la continuité (résumé du chapitre
précédent + dernières lignes traduites en verbatim). Chaque chapitre est un
ChapterWorkflow enfant (historique borné, reprise propre).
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
        results: list[ChapterResult] = []
        for chapter_index in chapter_indices:
            result = await workflow.execute_child_workflow(
                ChapterWorkflow.run,
                args=[work_id, chapter_index, force],
                id=f"{work_id}.a{arc_index:02d}.c{chapter_index:04d}",
            )
            results.append(result)
        return results
