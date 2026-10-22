"""Étapes du pipeline exécutables par la couche d'orchestration (D-W3).

Chaque étape reçoit un `StageContext` : session DB, paramètres, `checkpoint`
(pause coopérative entre unités — jamais en plein milieu d'une unité) et
`progress` (événements SSE). Les pipelines existants sont réutilisés tels quels :
la CLI et la webui passent par ces mêmes fonctions.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.config import Settings
from factory.context.alias_index import AliasIndex
from factory.db import persist
from factory.llm.artifacts import artifact_id
from factory.llm.gateway import LlmGateway
from factory.llm.roles import load_models

Checkpoint = Callable[[], Awaitable[None]]
ProgressFn = Callable[[dict[str, Any]], Awaitable[None]]
GatewayFactory = Callable[[str], LlmGateway]


async def _noop_checkpoint() -> None:
    return None


async def _noop_progress(event: dict[str, Any]) -> None:
    del event


async def _report(ctx: StageContext, phase: str, current: int, total: int, message: str = "") -> None:
    """Progression grossière (étapes courtes) : un événement `{phase, current, total}`."""
    payload: dict[str, Any] = {"phase": phase, "current": current, "total": total}
    if message:
        payload["message"] = message
    await ctx.progress(payload)


@dataclass
class StageContext:
    work_id: str
    params: dict[str, Any]
    session_factory: async_sessionmaker[AsyncSession]
    settings: Settings
    gateway_factory: GatewayFactory
    checkpoint: Checkpoint = _noop_checkpoint
    progress: ProgressFn = _noop_progress
    job_id: int | None = None


@dataclass
class StageSummary:
    """Résumé d'exécution d'une étape (persisté dans `jobs.result`)."""

    data: dict[str, Any] = field(default_factory=dict)


def _sampled_work(work: Any, chapters: int) -> Any:
    """Restreint l'IR aux N premiers chapitres (pilote, `--chapters` de la CLI)."""
    from factory.models.ir import Work

    if chapters <= 0 or chapters >= len(work.chapters):
        return work
    kept = sorted(work.chapters, key=lambda c: c.index)[:chapters]
    return Work(
        id=work.id,
        title=work.title,
        author=work.author,
        source_language=work.source_language,
        target_language=work.target_language,
        source_file=work.source_file,
        source_sha256=work.source_sha256,
        chapters=kept,
        arcs=work.arcs,
    )


def _filter_chapters(work: Any, wanted: set[int]) -> Any:
    """Restreint l'IR aux chapitres d'index donnés (re-traduction ciblée)."""
    from factory.models.ir import Work

    kept = [c for c in work.chapters if c.index in wanted]
    return Work(
        id=work.id,
        title=work.title,
        author=work.author,
        source_language=work.source_language,
        target_language=work.target_language,
        source_file=work.source_file,
        source_sha256=work.source_sha256,
        chapters=kept,
        arcs=work.arcs,
    )


async def run_ingest_stage(ctx: StageContext) -> dict[str, Any]:
    """Ingestion d'un fichier source (params : `path`, `work_id`, `source_lang`,
    `target_lang`, `chapter_regex`, `relation`, `related_work_id`).

    `path` facultatif : défaut sur le fichier source déjà enregistré de l'œuvre
    (`works.source_file` — cas webui après un import par upload) ; avec un
    `path` explicite (nouvel import), les langues viennent des paramètres ou de
    l'auto-détection, sinon de l'œuvre. La re-ingestion
    **remplace** l'IR (chapitres/segments recréés, traductions et QA des
    segments supprimées). La progression est diffusée par `ingest_file`
    (`parsing` → `building` → `saving` → `done`).
    `relation` / `related_work_id` (série littéraire) : déclaration
    `sequel`/`same_universe`/`prequel` vers l'œuvre de référence, validée puis
    enregistrée dans `work_relations` (D1/D7).
    """
    from factory.db.orm import Work as WorkRow
    from factory.ingestion import pipeline as ingest_pipeline
    from factory.models.relations import RelationKind

    target_work_id = ctx.params.get("work_id") or ctx.work_id
    async with ctx.session_factory() as session:
        work_row = await session.get(WorkRow, target_work_id)
        path = ctx.params.get("path") or (work_row.source_file if work_row else None)
        if not path:
            raise ValueError(
                "paramètre `path` requis pour l'étape ingest : "
                f"aucun fichier source enregistré pour l'œuvre {target_work_id}"
            )
        if not Path(path).is_file():
            raise ValueError(f"fichier source introuvable : {path}")
        if ctx.params.get("path"):
            # Nouvel import : langues explicites, ou auto-détection (jamais la
            # valeur provisoire de la fiche créée à la réception).
            source_lang = ctx.params.get("source_lang") or None
            target_lang = ctx.params.get("target_lang") or None
        else:
            # Re-ingestion : les langues enregistrées de l'œuvre font foi.
            source_lang = work_row.source_language if work_row else None
            target_lang = work_row.target_language if work_row else None
        relation_raw = ctx.params.get("relation") or None
        relation = RelationKind(str(relation_raw)) if relation_raw else None
        work, report = await ingest_pipeline.ingest_file(
            session,
            Path(path),
            target_work_id,
            source_lang,
            target_lang,
            ctx.params.get("chapter_regex") or None,
            progress=ctx.progress,
            relation=relation,
            related_work_id=(ctx.params.get("related_work_id") or None),
        )
        await session.commit()
    # Le rapport complet (provenance : encodage, repli, règle fournie) est porté
    # par `jobs.result` : l'endpoint GET reconstruit un rapport depuis l'IR et
    # perd ces champs (voir `report.IngestionReport`).
    report_payload: dict[str, Any] = dict(asdict(report))
    report_payload.update(fatal=report.fatal, summary=report.summary(), title=work.title)
    return {
        "work_id": work.id,
        "title": work.title,
        "chapters": len(work.chapters),
        "summary": report.summary(),
        "report": report_payload,
    }


async def run_prepass_stage(ctx: StageContext) -> dict[str, Any]:
    """Pré-passe corpus (params : `concurrency`, `chapters` pour le pilote,
    `no_inherit` pour ignorer l'héritage de série).

    Série littéraire : sauf `no_inherit`, le lexique de l'œuvre de référence
    déclarée (`work_relations`) est hérité avant extraction (idempotent)."""
    from factory.prepass import pipeline as prepass_pipeline

    settings = ctx.settings
    models = load_models(settings.models_file)
    async with ctx.session_factory() as session:
        work = await persist.load_work(session, ctx.work_id)
        if work is None:
            raise ValueError(f"œuvre introuvable : {ctx.work_id}")
        work = _sampled_work(work, int(ctx.params.get("chapters", 0) or 0))
        gateway = ctx.gateway_factory(f"prepass-{ctx.work_id}")
        result = await prepass_pipeline.run_prepass(
            session,
            ctx.session_factory,
            work,
            gateway,
            settings,
            models,
            concurrency=(
                int(ctx.params["concurrency"]) if ctx.params.get("concurrency") else None
            ),
            checkpoint=ctx.checkpoint,
            progress=ctx.progress,
            inherit=not bool(ctx.params.get("no_inherit")),
        )
        await session.commit()
    return {
        "work_id": result.work_id,
        "bible_version": result.bible_version,
        "entity_count": result.entity_count,
        "decision_count": result.decision_count,
        "collision_count": result.collision_count,
        "degraded_folds": result.degraded_folds,
    }


async def run_translate_stage(ctx: StageContext) -> dict[str, Any]:
    """Traduction (params : `only_chapters`, `force` = nouvelles tentatives).

    Sans `force` : l'idempotence saute les chapitres finalisés — seuls les
    segments `stale` ou manquants sont traités. Avec `force` : re-traduction
    ciblée (nouvelles `attempt`) des segments des chapitres sélectionnés.
    Le mode durable (Temporal) est piloté par le pont du gestionnaire de jobs.
    """
    from factory.translation import pipeline as translation_pipeline

    settings = ctx.settings
    models = load_models(settings.models_file)
    async with ctx.session_factory() as session:
        work = await persist.load_work(session, ctx.work_id)
        if work is None:
            raise ValueError(f"œuvre introuvable : {ctx.work_id}")
        work = _sampled_work(work, int(ctx.params.get("chapters", 0) or 0))
        only = ctx.params.get("only_chapters")
        if only:
            wanted = {int(i) for i in only}
            work = _filter_chapters(work, wanted)
        gateway = ctx.gateway_factory(f"translate-{ctx.work_id}")
        if bool(ctx.params.get("force")):
            segment_ids = [s.id for c in work.chapters for s in c.segments]
            summary = await translation_pipeline.retranslate_segments(
                session,
                ctx.session_factory,
                work,
                gateway,
                settings,
                models,
                segment_ids,
                checkpoint=ctx.checkpoint,
                progress=ctx.progress,
            )
            await session.commit()
            return {
                "work_id": ctx.work_id,
                "chapters": len(work.chapters),
                "total_segments": summary["segments"],
                "total_accepted": summary["segments"],
                "total_flagged": 0,
                "total_repairs": 0,
                "missing": summary["missing"],
            }
        result = await translation_pipeline.run_translation(
            session,
            ctx.session_factory,
            work,
            gateway,
            settings,
            models,
            checkpoint=ctx.checkpoint,
            progress=ctx.progress,
        )
        await session.commit()
    return {
        "work_id": result.work_id,
        "chapters": len(result.chapters),
        "total_segments": result.total_segments,
        "total_accepted": result.total_accepted,
        "total_flagged": result.total_flagged,
        "total_repairs": result.total_repairs,
    }


async def run_audit_stage(ctx: StageContext) -> dict[str, Any]:
    """Audit de cohérence par œuvre (déterministe, sans LLM — M4).

    Progression fine (W6) : un palier par chapitre pour les contrôles
    `variantes terminologiques` et `entités sans décision`, phase `tu/vous`.
    """
    from factory.audit import arc_audit

    async with ctx.session_factory() as session:
        bible = await persist.load_bible(session, ctx.work_id)
        if bible is None:
            raise ValueError(f"bible introuvable pour l'œuvre {ctx.work_id} (pré-passe requis)")
        alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
        result = await arc_audit.audit_work(
            session, ctx.work_id, bible, alias_index, progress=ctx.progress
        )
        await session.commit()
        await _report(ctx, "audit", 1, 1, f"{len(result.findings)} signalement(s)")
    return {
        "work_id": result.work_id,
        "segments_checked": result.segments_checked,
        "findings": len(result.findings),
        "finding_kinds": sorted({f.kind for f in result.findings}),
    }


async def run_export_stage(ctx: StageContext) -> dict[str, Any]:
    """Export EPUB + JSONL bilingue (params : `glossary`, `output_dir`).

    `output_dir` est relatif au dépôt d'artefacts (jamais de chemin arbitraire) ;
    par défaut `artifacts/export`.
    """
    from factory.export import epub as epub_mod

    settings = ctx.settings
    artifacts_dir = Path(settings.artifacts_dir).resolve()
    raw_dir = ctx.params.get("output_dir")
    if raw_dir:
        output_dir = (artifacts_dir / str(raw_dir)).resolve()
        try:
            output_dir.relative_to(artifacts_dir)
        except ValueError as exc:
            raise ValueError(
                "paramètre `output_dir` hors du dépôt d'artefacts (chemin relatif attendu)"
            ) from exc
    else:
        output_dir = artifacts_dir / "export"
    glossary = bool(ctx.params.get("glossary", True))
    async with ctx.session_factory() as session:
        result = await epub_mod.build_epub(
            session, ctx.work_id, output_dir, glossary=glossary, progress=ctx.progress
        )
        await session.commit()
    await _report(ctx, "export", 1, 1, f"{result.chapter_count} chapitre(s)")
    return {
        "work_id": result.work_id,
        "epub_path": str(result.epub_path),
        "jsonl_path": str(result.jsonl_path),
        "epub_artifact": artifact_id(result.epub_path, settings.artifacts_dir),
        "jsonl_artifact": artifact_id(result.jsonl_path, settings.artifacts_dir),
        "chapter_count": result.chapter_count,
        "segment_count": result.segment_count,
    }


async def run_bench_stage(ctx: StageContext) -> dict[str, Any]:
    """Banc d'essai (W6, params : `sample_size`, `is_witness`, `probe_size`).

    Échantillon stratifié + sondes de contamination + extrapolation — même
    pipeline que `translate-factory bench`, pilotable comme job (pause/reprise).
    """
    from factory.evaluation import bench as bench_mod

    settings = ctx.settings
    models = load_models(settings.models_file)
    sample_size = int(ctx.params.get("sample_size", bench_mod.DEFAULT_SAMPLE_SIZE))
    probe_size = int(ctx.params.get("probe_size", bench_mod.DEFAULT_PROBE_SIZE))
    async with ctx.session_factory() as session:
        work = await persist.load_work(session, ctx.work_id)
        if work is None:
            raise ValueError(f"œuvre introuvable : {ctx.work_id}")
        gateway = ctx.gateway_factory(f"bench-{ctx.work_id}")
        result = await bench_mod.run_bench(
            session,
            ctx.session_factory,
            work,
            gateway,
            settings,
            models,
            sample_size=sample_size,
            is_witness=bool(ctx.params.get("is_witness", False)),
            probe_size=probe_size,
            progress=ctx.progress,
        )
        await session.commit()
    await _report(ctx, "banc", 1, 1, "extrapolation calculée")
    return result.as_dict()


StageRunner = Callable[[StageContext], Awaitable[dict[str, Any]]]

REGISTRY: dict[str, StageRunner] = {
    "ingest": run_ingest_stage,
    "prepass": run_prepass_stage,
    "translate": run_translate_stage,
    "audit": run_audit_stage,
    "export": run_export_stage,
    "bench": run_bench_stage,
}
