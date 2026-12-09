"""Temporal activity M5: EPUB + JSONL export (deterministic reconstruction, outside the LLM).

Stateless and idempotent: rebuilds the EPUB and the alignment JSONL from the IR.
Relies on the dependency container (database, settings); the CLI exposes the same
operation (`translate-factory export`). The activity is not called by the
BookWorkflow (export is a post-run reconstruction); it is registered so it can be
orchestrated on demand.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from temporalio import activity
from temporalio.common import RetryPolicy

from factory.db.engine import session_scope
from factory.export.epub import build_epub
from factory.llm.artifacts import artifact_id
from factory.llm.config_store import effective_settings
from factory.temporal.deps import get_deps

ACTIVITY_TIMEOUT = timedelta(minutes=15)
RETRY_POLICY = RetryPolicy(
    maximum_attempts=3,
    initial_interval=timedelta(seconds=2),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=60),
)


@dataclass
class ExportSummary:
    work_id: str
    epub_path: str
    jsonl_path: str
    chapter_count: int
    segment_count: int
    #: Artifact identifiers (encoded relative paths, cf. webui): without them
    #: the Temporal bridge cannot expose a download link. The output
    #: is always `artifacts_dir/export` (effective repository), so `artifact_id`
    #: cannot raise for a path outside the root.
    epub_artifact: str
    jsonl_artifact: str


@activity.defn
async def export_activity(work_id: str) -> ExportSummary:
    """Export (M5): EPUB + bilingual JSONL reconstruction from the IR."""
    deps = get_deps()
    async with session_scope(deps.sessions) as session:
        # Effective settings (D-M23): `artifacts_dir` comes from `app_settings`
        # if an admin moved it -- never the startup `artifacts_dir`.
        settings = await effective_settings(session, deps.settings)
        output_dir = settings.artifacts_dir / "export"
        result = await build_epub(session, work_id, output_dir)
    return ExportSummary(
        work_id=result.work_id,
        epub_path=str(result.epub_path),
        jsonl_path=str(result.jsonl_path),
        chapter_count=result.chapter_count,
        segment_count=result.segment_count,
        epub_artifact=artifact_id(result.epub_path, settings.artifacts_dir),
        jsonl_artifact=artifact_id(result.jsonl_path, settings.artifacts_dir),
    )
