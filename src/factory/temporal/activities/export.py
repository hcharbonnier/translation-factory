"""Activité Temporal M5 : export EPUB + JSONL (reconstruction déterministe, hors LLM).

Sans état et idempotente : reconstruit l'EPUB et le JSONL d'alignement depuis l'IR.
S'appuie sur le conteneur de dépendances (base, settings) ; la CLI expose le même
opérant (`translate-factory export`). L'activité n'est pas appelée par le
BookWorkflow (l'export est une reconstruction post-run) ; elle est enregistrée pour
pouvoir l'orchestrer à la demande.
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
    #: Identifiants d'artefact (chemins relatifs encodes, cf. webui) : sans eux
    #: le pont Temporal ne peut pas exposer de lien de telechargement. La sortie
    #: est toujours `artifacts_dir/export` (depot effectif), donc `artifact_id`
    #: ne peut pas lever pour un chemin hors racine.
    epub_artifact: str
    jsonl_artifact: str


@activity.defn
async def export_activity(work_id: str) -> ExportSummary:
    """Export (M5) : reconstruction EPUB + JSONL bilingue depuis l'IR."""
    deps = get_deps()
    async with session_scope(deps.sessions) as session:
        # Réglages effectifs (D-M23) : `artifacts_dir` vient de `app_settings`
        # si un admin l'a déplacé — jamais le `artifacts_dir` de démarrage.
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
