"""ChapterWorkflow (M3): child of the arc, one window (chapter) at a time.

Assembles the context, translates, QA, repair -- via the idempotent activity
`translate_chapter_activity`. History bounded per chapter: clean resume and
re-execution after a crash (the finalized chapter is skipped).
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
