"""ChapterWorkflow (M3) : enfant de l'arc, une fenêtre (chapitre) à la fois.

Assemble le contexte, traduit, QA, réparation — via l'activité idempotente
`translate_chapter_activity`. Historique borné par chapitre : reprise et
re-exécution propres après crash (le chapitre finalisé est sauté).
"""

from __future__ import annotations

from temporalio import workflow

from factory.temporal.activities.translation import (
    ACTIVITY_TIMEOUT,
    RETRY_POLICY,
    translate_chapter_activity,
)
from factory.translation.pipeline import ChapterResult


@workflow.defn
class ChapterWorkflow:
    @workflow.run
    async def run(
        self, work_id: str, chapter_index: int, force: bool = False
    ) -> ChapterResult:
        return await workflow.execute_activity(
            translate_chapter_activity,
            args=[work_id, chapter_index, force],
            start_to_close_timeout=ACTIVITY_TIMEOUT,
            retry_policy=RETRY_POLICY,
        )
