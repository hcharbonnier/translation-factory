"""Étapes du pipeline exécutables par la couche d'orchestration (D-W3).

Chaque étape reçoit un `StageContext` : session DB, paramètres, `checkpoint`
(pause coopérative entre unités — jamais en plein milieu d'une unité) et
`progress` (événements SSE). Les pipelines existants sont réutilisés tels quels :
la CLI et la webui passent par ces mêmes fonctions.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.config import Settings
from factory.db import persist
from factory.llm.artifacts import artifact_id
from factory.llm.client import LlmGateway, role_usage
from factory.llm.config_store import effective_models
from factory.llm.roles import SECOND_CHANCE_ROLE, ModelsConfig
from factory.orchestration.errors import AuditIncomplete, JobCanceled
from factory.orchestration.guards import ModelDriftGuard
from factory.orchestration.progress import counter, progress_event

Checkpoint = Callable[[], Awaitable[None]]
ProgressFn = Callable[[dict[str, Any]], Awaitable[None]]
#: Fabrique de passerelle par run : asynchrone (la config de rôles vient de la
#: base — D-M1) ; la passerelle construite porte la config résolue (`models`).
GatewayFactory = Callable[[str], Awaitable[LlmGateway]]


async def _noop_checkpoint() -> None:
    return None


async def _noop_progress(event: dict[str, Any]) -> None:
    del event


async def _report(
    ctx: StageContext,
    phase: str,
    current: int,
    total: int,
    message: str = "",
    *,
    overall: dict[str, Any] | None = None,
    task: dict[str, Any] | None = None,
) -> None:
    """Progression grossière (etapes courtes), legacy + compteurs structures."""
    await ctx.progress(
        progress_event(phase, current, total, message, overall=overall, task=task)
    )


def _checkpointed_progress(ctx: StageContext) -> ProgressFn:
    """Progression bornée de points de pause/arrêt coopératifs (BF-07).

    Chaque palier de progression est la frontière d'une unité de travail : le
    checkpoint est consulté **avant** de poursuivre — une pause demandée
    suspend l'étape à la frontière prévue (jamais en plein milieu d'une unité),
    un arrêt demandé est pris en compte au même point. Pour les étapes qui
    n'appellent pas `ctx.checkpoint` directement : ingestion, audit, export,
    bench.
    """

    async def _progress(event: dict[str, Any]) -> None:
        await ctx.checkpoint()
        await ctx.progress(event)

    return _progress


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
    # Registre d'étapes du gestionnaire : le pipeline complet enchaîne **ces**
    # exécutables (pas le registre global) — les tests injectent leurs fakes.
    runners: dict[str, StageRunner] | None = None
    model_guard: ModelDriftGuard | None = None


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


def _chapter_selection(work: Any, raw: Any) -> Any:
    """Échantillonnage `chapters` (pilote) : N premiers chapitres ou index explicites.

    Deux formes acceptées, jamais silencieusement ignorées : un entier (`20` =
    les 20 premiers chapitres, `--chapters` de la CLI) ou une liste d'index
    (`[1, 2, 5]`, champ « chapitres » de la webui).
    """
    if not raw:
        return work
    if isinstance(raw, (list, tuple, set)):
        return _filter_chapters(work, {int(i) for i in raw})
    return _sampled_work(work, int(raw))


def _required_prepass_coverage(
    chapter_indexes: set[int], translate_options: dict[str, Any]
) -> set[int]:
    """Chapitres dont la pré-passe doit avoir couvert le texte (BF-03).

    La bible sert la traduction du run : sa couverture doit suffire au périmètre
    demandé (`only_chapters` / `chapters` de la traduction, sinon l'œuvre
    entière). Une pré-passe échantillonnée qui ne couvre pas ce périmètre n'est
    jamais « déjà faite ».
    """
    only = translate_options.get("only_chapters")
    if only:
        return {int(i) for i in only} & chapter_indexes
    sample = translate_options.get("chapters")
    if sample:
        if isinstance(sample, (list, tuple, set)):
            return {int(i) for i in sample} & chapter_indexes
        return set(sorted(chapter_indexes)[: int(sample)])
    return set(chapter_indexes)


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
            progress=_checkpointed_progress(ctx),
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
    async with ctx.session_factory() as session:
        work = await persist.load_work(session, ctx.work_id)
        if work is None:
            raise ValueError(f"œuvre introuvable : {ctx.work_id}")
        work = _chapter_selection(work, ctx.params.get("chapters"))
        gateway = await ctx.gateway_factory(f"prepass-{ctx.work_id}")
        models = gateway.models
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
        "composite_issue_count": result.composite_issue_count,
        "degraded_folds": result.degraded_folds,
        "summary_chars_dropped": result.summary_chars_dropped,
        # Dégradations visibles (A-8, D-Q9) : rien ne se dégrade en silence.
        "variant_pairs_dropped": result.variant_pairs_dropped,
        "unfound_forms": len(result.unfound_forms),
        "unfound_form_sample": result.unfound_forms[:10],
        "profile_fallbacks": result.profile_fallbacks,
    }


async def run_rename_stage(ctx: StageContext) -> dict[str, Any]:
    """Re-nommage des décisions « identité » historiques (plan nommage N7).

    params : `invalidate` (défaut `true`) — marquer `stale` les chapitres
    dépendants après le re-tranchage ; `scope` (défaut `identity`) — `undecided`
    nomme les entités sans décision courante (N6, action en masse de l'écran
    Bible). Sélection idempotente : une entité déjà re-tranchée (`namer`,
    `council`, `human`, `inherited`) est sautée ; le prompt `namer` absent de
    la version courante dégrade sans écrire (visible dans `degradations`)."""
    from factory.bible import rename as rename_mod

    scope = str(ctx.params.get("scope", "identity"))
    if scope not in rename_mod.RENAME_SCOPES:
        raise ValueError(
            f"périmètre de re-nommage inconnu : {scope} "
            f"(attendus : {', '.join(rename_mod.RENAME_SCOPES)})"
        )
    async with ctx.session_factory() as session:
        work = await persist.load_work(session, ctx.work_id)
        if work is None:
            raise ValueError(f"œuvre introuvable : {ctx.work_id}")
        gateway = await ctx.gateway_factory(f"rename-{ctx.work_id}")
        result = await rename_mod.run_rename(
            session,
            ctx.session_factory,
            work,
            gateway,
            ctx.settings,
            gateway.models,
            invalidate=bool(ctx.params.get("invalidate", True)),
            scope=scope,
            checkpoint=ctx.checkpoint,
            progress=ctx.progress,
        )
        await session.commit()
    return result.to_dict()


async def run_translate_stage(ctx: StageContext) -> dict[str, Any]:
    """Traduction (params : `only_chapters`, `segment_ids`, `force`, `delta_sweep`).

    Sans `force` : l'idempotence saute les chapitres finalisés — seuls les
    segments `stale` ou manquants sont traités. Avec `force` : re-traduction
    ciblée (nouvelles `attempt`) des segments des chapitres sélectionnés.
    `delta_sweep` (défaut `true`) coupe la découverte delta (D-9) — opt-out
    explicite du balayage `extractor` par chapitre (coût du backfill initial),
    annoncé dans le bilan (`delta_sweep_skipped`).
    Le mode durable (Temporal) est piloté par le pont du gestionnaire de jobs.
    """
    from factory.translation import pipeline as translation_pipeline

    settings = ctx.settings
    async with ctx.session_factory() as session:
        work = await persist.load_work(session, ctx.work_id)
        if work is None:
            raise ValueError(f"œuvre introuvable : {ctx.work_id}")
        # Date du delta (D-9) calculée sur l'œuvre complète, même quand la
        # traduction est bornée (`chapters` / `only_chapters`) : les alias
        # écrits sont permanents et ne doivent pas être datés de la fenêtre.
        full_work = work
        work = _chapter_selection(work, ctx.params.get("chapters"))
        only = ctx.params.get("only_chapters")
        if only:
            wanted = {int(i) for i in only}
            work = _filter_chapters(work, wanted)
        gateway = await ctx.gateway_factory(f"translate-{ctx.work_id}")
        models = gateway.models

        async def _metadata_step() -> None:
            """Étape « métadonnées » (E-4) : titre/auteur cible pour l'export DC.

            Idempotente (clé sur hash des sources + empreinte du prompt) : un
            re-run sans changement ne rappelle pas le modèle. Erreurs LLM
            propagées — le job les rejoue, la traduction déjà committée tient.
            """
            from factory.translation import metadata as metadata_step

            await metadata_step.translate_work_metadata(
                session,
                gateway,
                models,
                work_id=work.id,
                title=work.title,
                author=work.author or "",
                source_language=work.source_language,
                target_language=work.target_language,
            )

        if bool(ctx.params.get("force")):
            requested_segments = ctx.params.get("segment_ids")
            segment_ids = (
                [str(segment_id) for segment_id in requested_segments]
                if requested_segments is not None
                else [s.id for c in work.chapters for s in c.segments]
            )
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
                job_id=ctx.job_id,
            )
            await session.commit()
            await _metadata_step()
            return {
                "work_id": ctx.work_id,
                "chapters": len(work.chapters),
                "total_segments": summary["segments"],
                "total_accepted": summary.get("accepted", 0),
                "total_flagged": summary.get("flagged", 0),
                "total_repairs": 0,
                "second_chance_used": 0,
                "second_chance_attempts": 0,
                "second_chance_cost_usd": 0.0,
                "missing": summary["missing"],
            }
        # Coût de la seconde chance du **présent** job : delta sur le run partagé
        # `translate-{work_id}` — les appels des jobs précédents du même travail
        # ne doivent pas gonfler le coût au détriment des compteurs par job
        # (`second_chance_used` / `second_chance_attempts`), sinon les trois
        # champs d'ablation se contredisent sur une reprise ou un re-run.
        _sc_calls_before, sc_cost_before = await role_usage(
            session, run_id=f"translate-{ctx.work_id}", role=SECOND_CHANCE_ROLE
        )
        result = await translation_pipeline.run_translation(
            session,
            ctx.session_factory,
            work,
            gateway,
            settings,
            models,
            checkpoint=ctx.checkpoint,
            progress=ctx.progress,
            delta_work=full_work,
            delta_sweep=bool(ctx.params.get("delta_sweep", True)),
            job_id=ctx.job_id,
        )
        _sc_calls, sc_cost_after = await role_usage(
            session, run_id=f"translate-{ctx.work_id}", role=SECOND_CHANCE_ROLE
        )
        sc_cost_usd = sc_cost_after - sc_cost_before
        await session.commit()
        await _metadata_step()
    return {
        "work_id": result.work_id,
        "chapters": len(result.chapters),
        "total_segments": result.total_segments,
        "total_accepted": result.total_accepted,
        "total_flagged": result.total_flagged,
        "total_repairs": result.total_repairs,
        "second_chance_used": result.total_second_chance,
        "second_chance_attempts": result.total_second_chance_attempts,
        "second_chance_cost_usd": sc_cost_usd,
        # Dégradations visibles (A-8, D-Q9) : couture sautée (œuvre à arc
        # unique) et langues servies par le profil de repli `other`.
        "seam_skipped": result.seam_skipped,
        "profile_fallbacks": result.profile_fallbacks,
        # D-9 : bilan de la découverte delta (jamais silencieux).
        "delta_new_entities": len(result.delta_new_entities),
        "delta_sweep_failures": len(result.delta_sweep_failures),
        "delta_sweep_skipped": result.delta_sweep_skipped,
        "delta_invalidated_chapters": result.delta_invalidated_chapters,
        # Re-traduction delta (une passe bornee) : chapitres effectivement
        # re-traduits et segments couverts. Les totaux accepted/flagged portent
        # les lignes finales, pas le cumul des deux passes.
        "delta_retranslated_chapters": result.delta_retranslated_chapters,
        "delta_retranslation_segments": result.delta_retranslation_segments,
    }


def _export_params_key(params: dict[str, Any]) -> str:
    """Clé des options d'export qui engagent la sortie (glossaire, notes, répertoire)."""
    glossary = bool(params.get("glossary", True))
    notes = bool(params.get("notes", False))
    output = str(params.get("output_dir") or "")
    return f"glossary={int(glossary)}|notes={int(notes)}|output={output}"


def _naive_utc(value: datetime | None) -> datetime | None:
    """Comparaison d'horodatages stockés (SQLite naïfs, PostgreSQL UTC)."""
    if value is None:
        return None
    return value.replace(tzinfo=None) if value.tzinfo is not None else value


# Traductions finales : ce que l'audit et l'export considèrent comme « traduit ».
FINAL_TRANSLATION_STATUSES = ("accepted", "flagged")


async def _work_inputs_stamp(
    session: AsyncSession, work_id: str, *, params_key: str = ""
) -> str:
    """Empreinte des entrées de l'audit et de l'export (« déjà fait » vs « à refaire »).

    Invariant 9 : les tables de données sont **append-only** — compter les
    lignes (plus `works.ingested_at`, qui change à chaque remplacement d'IR)
    distingue exactement « aucune entrée changée » de « entrées modifiées ».
    `params_key` embarque les options qui engagent la sortie : une exportation
    demandée avec d'autres options n'est jamais « déjà faite ».
    """
    from sqlalchemy import func, select

    from factory.db.orm import (
        AddressRule,
        Alias,
        Chapter,
        CharacterFact,
        Entity,
        EntityRelation,
        Segment,
        SegmentTerm,
        StyleGuide,
        TermDecision,
        Translation,
    )
    from factory.db.orm import (
        Work as WorkRow,
    )

    segments = (
        select(Segment.id).join(Chapter, Segment.chapter_id == Chapter.id).where(Chapter.work_id == work_id)
    )

    def _via_entity(model: Any, link: Any) -> Any:
        return select(model.id).join(Entity, link == Entity.id).where(Entity.work_id == work_id)

    scoped: list[Any] = [
        select(Entity.id).where(Entity.work_id == work_id),
        _via_entity(Alias, Alias.entity_id),
        _via_entity(TermDecision, TermDecision.entity_id),
        _via_entity(CharacterFact, CharacterFact.entity_id),
        _via_entity(EntityRelation, EntityRelation.subject_id),
        _via_entity(AddressRule, AddressRule.entity_a),
        select(StyleGuide.id).where(StyleGuide.work_id == work_id),
        segments,
        select(SegmentTerm.id).where(SegmentTerm.segment_id.in_(segments)),
        select(Translation.id).where(Translation.segment_id.in_(segments)),
    ]
    parts: list[str] = []
    for stmt in scoped:
        count = (
            await session.execute(select(func.count()).select_from(stmt.subquery()))
        ).scalar_one()
        parts.append(str(int(count)))
    max_translation_id = (
        await session.execute(select(func.max(Translation.id)).where(Translation.segment_id.in_(segments)))
    ).scalar_one_or_none()
    parts.append(str(int(max_translation_id or 0)))
    ingested_at = (
        await session.execute(select(WorkRow.ingested_at).where(WorkRow.id == work_id))
    ).scalar_one_or_none()
    parts.append(str(_naive_utc(ingested_at)))
    return f"v1:{'|'.join(parts)}|{params_key}"


async def _last_inputs_stamp(session: AsyncSession, work_id: str, stage: str) -> str | None:
    """Dernière empreinte enregistrée par une exécution réussie de `stage`.

    Lue dans `jobs.result` (résumé du runner, exécution seule ou dans un
    pipeline) : c'est la trace de « ce qui a déjà été fait ».
    """
    from sqlalchemy import select

    from factory.db.orm import Job

    rows = (
        (
            await session.execute(
                select(Job).where(Job.work_id == work_id, Job.status == "done").order_by(Job.id)
            )
        )
        .scalars()
        .all()
    )
    best: str | None = None
    for job in rows:
        result = job.result or {}
        if job.stage == stage:
            stamp = result.get("inputs")
        elif job.stage == "pipeline":
            entry = (result.get("results") or {}).get(stage)
            stamp = entry.get("inputs") if isinstance(entry, dict) else None
        else:
            continue
        if isinstance(stamp, str):
            best = stamp
    return best


async def _prepass_frozen_after(
    session: AsyncSession, work_id: str, ingested_at: datetime | None, required_chapters: set[int]
) -> bool:
    """La pré-passe est-elle déjà gelée avec une couverture suffisante (BF-03) ?

    Le gel (`_freeze`) ne se produit qu'en fin de pré-passe réussie : une
    pré-passe interrompue n'a pas de manifeste et sera reprise, pas refaite.
    Un manifeste antérieur au remplacement d'IR (`works.ingested_at`) ne couvre
    plus le texte courant : la pré-passe redevient à faire.

    La couverture du manifeste (`runs.coverage`, index de chapitres
    échantillonnés) doit inclure `required_chapters` (le périmètre traduit par
    le run demandé) : une pré-passe pilote sur un sous-ensemble n'est jamais
    « déjà faite » pour un run qui traduit davantage — et un manifeste sans
    couverture (antérieur au champ) non plus, son étendue est inconnue.
    """
    from sqlalchemy import or_, select

    from factory.db.orm import Run

    rows = (
        (
            await session.execute(
                select(Run).where(
                    or_(
                        Run.id == f"prepass-{work_id}",
                        Run.id.like(f"prepass-{work_id}#%"),
                    ),
                    Run.status == "frozen",
                )
            )
        )
        .scalars()
        .all()
    )
    threshold = _naive_utc(ingested_at)
    for run in rows:
        finished = _naive_utc(run.finished_at)
        if finished is not None and (threshold is None or finished >= threshold):
            if run.coverage is None:
                continue
            covered = {int(i) for i in run.coverage}
            if required_chapters <= covered:
                return True
    return False


async def _translation_pending(
    session: AsyncSession, work_id: str, *, second_chance_model: str | None = None
) -> bool:
    """Reste-t-il du travail de traduction ? (même sélection que `run_translation`).

    Oui s'il existe un chapitre `ingested`/`stale` ou un segment sans traduction
    finale (`accepted`/`flagged`) — sinon l'étape tournerait pour rien : ses
    clés d'idempotence sauteraient tout.

    `second_chance_model` (gate de seconde chance ouvert) : une fenêtre finalisée
    `flagged` sans aucune ligne du modèle dédié reste **due** (la phase différée
    d'un run interrompu n'a pas eu lieu) — sans ce signal, l'étape serait sautée
    et la tentative perdue (invariant 9 : une tentative par fenêtre, jamais deux).
    """
    from sqlalchemy import and_, exists, func, not_, select

    from factory.db.orm import Chapter, Segment, Translation

    todo = (
        await session.execute(
            select(func.count(Chapter.id)).where(
                Chapter.work_id == work_id, Chapter.status.in_(("ingested", "stale"))
            )
        )
    ).scalar_one()
    if todo:
        return True
    missing = (
        await session.execute(
            select(func.count(Segment.id))
            .join(Chapter, Segment.chapter_id == Chapter.id)
            .outerjoin(
                Translation,
                and_(
                    Translation.segment_id == Segment.id,
                    Translation.status.in_(FINAL_TRANSLATION_STATUSES),
                ),
            )
            .where(Chapter.work_id == work_id, Translation.id.is_(None))
        )
    ).scalar_one()
    if int(missing) > 0:
        return True
    if second_chance_model:
        # Chapitre dont toutes les lignes courantes sont `flagged`, sans ligne du
        # modèle de seconde chance : la fenêtre reste due. Une édition ou un
        # brouillon humain (ligne ouverte non flaggée) la retire de la file.
        has_flagged = (
            select(Translation.id)
            .join(Segment, Segment.id == Translation.segment_id)
            .where(Segment.chapter_id == Chapter.id, Translation.status == "flagged")
        )
        has_other_open = (
            select(Translation.id)
            .join(Segment, Segment.id == Translation.segment_id)
            .where(
                Segment.chapter_id == Chapter.id,
                Translation.status.in_(persist.OPEN_STATUSES),
                Translation.status != "flagged",
            )
        )
        has_sc = (
            select(Translation.id)
            .join(Segment, Segment.id == Translation.segment_id)
            .where(Segment.chapter_id == Chapter.id, Translation.model == second_chance_model)
        )
        pending_sc = (
            await session.execute(
                select(func.count(Chapter.id)).where(
                    Chapter.work_id == work_id,
                    exists(has_flagged),
                    not_(exists(has_other_open)),
                    not_(exists(has_sc)),
                )
            )
        ).scalar_one()
        return int(pending_sc) > 0
    return False


async def _translation_has_stale_window(
    session: AsyncSession,
    work_id: str,
    *,
    models: ModelsConfig,
    settings: Settings,
) -> bool:
    """Un chapitre finalise a-t-il un `context_hash` perime (couture a recoudre) ?

    La file `stale` couvre l'invalidation bible ; une couture dont l'amont a
    change pendant une reprise n'est pas marquee `stale` et pourtant son texte
    n'est plus servi par le contexte courant. Meme regle que le point fixe
    CLI/Temporal (`_is_finalized`) : on rejoue les fenetres, et l'etape ne peut
    etre sautee que si aucun hash ne diverge. La pre-passe absente laisse le
    sort a l'etape de traduction (elle echouera explicitement), pas a un saut
    silencieux.
    """
    from factory.audit.invalidation import find_stale_chapters
    from factory.context.alias_index import AliasIndex

    bible = await persist.load_bible(session, work_id)
    if bible is None:
        return False
    translator_cfg = models.roles.get("translator")
    if translator_cfg is None:
        # Aucun modele configure : impossible de rejouer les fenetres (et la
        # traduction echouera explicitement). Ne masque pas un saut silencieux.
        return False
    alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
    stale = await find_stale_chapters(
        session,
        work_id,
        bible,
        alias_index,
        translator_cfg,
        settings.prompts_version,
    )
    return bool(stale)


async def run_audit_stage(ctx: StageContext) -> dict[str, Any]:
    """Audit de cohérence par œuvre + boucle fermée (M4, G-1).

    L'audit déterministe rapporte ; les écarts `blocking` qui portent un
    segment sont invalidés **ciblé**, re-traduits puis re-audités (borné par
    `audit_max_rounds`, arrêt si les écarts ne baissent plus). Les rondes sont
    persistées dans `audit_findings`. Avant l'audit, les entités découvertes par
    le delta pendant la traduction et encore non décidées sont tranchées par le
    namer (routage automatique, invariant 2 ; échec explicite si le namer les
    laisse non décidées). Progression fine (W6) : un palier par chapitre pour
    les contrôles, phase `tu/vous`, puis une phase par ronde de correction. Un
    écart `blocking` encore présent en fin de boucle lève `AuditIncomplete` : le
    job échoue explicitement au lieu d'être marqué `done` avec un audit non
    concluant (constat w002).
    """
    from factory.audit import closed_loop
    from factory.bible import rename as rename_mod
    from factory.prepass.delta import delta_undecided_entity_ids

    async with ctx.session_factory() as session:
        bible = await persist.load_bible(session, ctx.work_id)
        if bible is None:
            raise ValueError(f"bible introuvable pour l'œuvre {ctx.work_id} (pré-passe requis)")
        work = await persist.load_work(session, ctx.work_id)
        if work is None:
            raise ValueError(f"œuvre introuvable : {ctx.work_id}")

        async def _gateway() -> Any:
            return await ctx.gateway_factory(f"audit-{ctx.work_id}")

        # Jauge globale de l'audit : les controles se rejouent apres chaque ronde
        # de correction ; le compteur ne doit jamais reculer ni changer d'etape.
        audit_overall = {"current": 0, "total": 0}

        async def _audit_progress(event: dict[str, Any]) -> None:
            await ctx.checkpoint()
            payload = dict(event)
            overall = payload.get("overall")
            if isinstance(overall, dict):
                if overall.get("label") == "audit":
                    audit_overall["total"] = max(
                        audit_overall["total"], int(overall.get("total") or 0)
                    )
                audit_overall["current"] = max(
                    audit_overall["current"], int(overall.get("current") or 0)
                )
            if audit_overall["total"] > 0:
                payload["overall"] = counter(
                    min(audit_overall["current"], audit_overall["total"]),
                    audit_overall["total"],
                    "segments",
                    "audit",
                )
            await ctx.progress(payload)

        # Routage automatique delta -> namer (invariants 2/6) : les entités
        # découvertes pendant la traduction sont tranchées **avant** l'audit.
        # Zéro entité = zéro appel (aucune passerelle construite) ; un re-jeu ne
        # re-tranche rien ; un namer muet lève une erreur explicite.
        if await delta_undecided_entity_ids(session, ctx.work_id):
            naming_gateway = await _gateway()
            naming = await rename_mod.name_delta_entities(
                session,
                ctx.session_factory,
                work,
                naming_gateway,
                ctx.settings,
                naming_gateway.models,
                checkpoint=ctx.checkpoint,
                progress=_audit_progress,
            )
            await session.commit()
        else:
            naming = rename_mod.DeltaNamingResult()

        result = await closed_loop.run_audit_correction(
            session,
            ctx.session_factory,
            ctx.work_id,
            ctx.settings,
            _gateway,
            checkpoint=ctx.checkpoint,
            progress=_audit_progress,
            job_id=ctx.job_id,
        )
        await session.commit()
    # Un job d'audit ne peut pas être `done` avec des écarts `blocking` non
    # résolus (constat w002) : la boucle bornée a fait ce qu'elle pouvait
    # (invalidation ciblée, re-traduction, ré-audit) ; l'état final est un échec
    # explicite, jamais un `done` trompeur. Les warnings restent rapportés.
    if result.unresolved_findings:
        raise AuditIncomplete(
            f"audit incomplet : {result.unresolved_findings} écart(s) blocking "
            f"non résolu(s), {len(result.unresolved)} segment(s) ciblé(s), "
            f"{result.rounds} ronde(s), arrêt « {result.stop_reason} »"
        )
    # Empreinte des entrées **après** la boucle : la correction change les
    # traductions, donc l'état sur lequel l'audit s'est conclu. Une exécution
    # suivante sur ce même état saute l'étape (`_work_inputs_stamp`).
    async with ctx.session_factory() as session:
        inputs = await _work_inputs_stamp(session, ctx.work_id)
    await _report(
        ctx,
        "audit",
        1,
        1,
        f"{len(result.findings)} signalement(s), {result.rounds} ronde(s)",
        overall=(
            counter(
                min(audit_overall["current"], audit_overall["total"]),
                audit_overall["total"],
                "segments",
                "audit",
            )
            if audit_overall["total"] > 0
            else counter(result.segments_checked, result.segments_checked, "segments", "audit")
        ),
        task=counter(result.rounds, max(1, result.rounds), "rounds", "audit_correction"),
    )
    return {
        "work_id": result.work_id,
        "segments_checked": result.segments_checked,
        "findings": len(result.findings),
        "finding_kinds": sorted({finding.kind for finding in result.findings}),
        "rounds": result.rounds,
        "repaired_segments": len(result.repaired_segments),
        "unresolved": len(result.unresolved),
        "remaining_blocking": result.unresolved_findings,
        # Routage delta -> namer exécuté avant l'audit (zéro = aucun appel).
        "delta_named_entities": naming.renamed,
        "delta_naming_remaining": naming.not_renamed,
        "inputs": inputs,
    }


async def run_export_stage(ctx: StageContext) -> dict[str, Any]:
    """Export EPUB + JSONL bilingue (params : `glossary`, `notes`, `output_dir`).

    `output_dir` est relatif au dépôt d'artefacts (jamais de chemin arbitraire) ;
    par défaut `artifacts/export`. `notes` (E-5) ajoute l'annexe « Notes »
    (paratexte retiré à l'ingestion, non traduit).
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
    notes = bool(ctx.params.get("notes", False))
    async with ctx.session_factory() as session:
        # Trace de validité (« déjà fait et toujours valide ») : les options
        # qui engagent la sortie font partie de l'empreinte.
        inputs = await _work_inputs_stamp(
            session, ctx.work_id, params_key=_export_params_key(ctx.params)
        )
        result = await epub_mod.build_epub(
            session,
            ctx.work_id,
            output_dir,
            glossary=glossary,
            notes=notes,
            progress=_checkpointed_progress(ctx),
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
        "inputs": inputs,
    }


async def run_bench_stage(ctx: StageContext) -> dict[str, Any]:
    """Banc d'essai (W6, params : `sample_size`, `is_witness`, `probe_size`).

    Échantillon stratifié + sondes de contamination + extrapolation — même
    pipeline que `translate-factory bench`, pilotable comme job (pause/reprise).
    """
    from factory.evaluation import bench as bench_mod

    settings = ctx.settings
    sample_size = int(ctx.params.get("sample_size", bench_mod.DEFAULT_SAMPLE_SIZE))
    probe_size = int(ctx.params.get("probe_size", bench_mod.DEFAULT_PROBE_SIZE))
    async with ctx.session_factory() as session:
        work = await persist.load_work(session, ctx.work_id)
        if work is None:
            raise ValueError(f"œuvre introuvable : {ctx.work_id}")
        gateway = await ctx.gateway_factory(f"bench-{ctx.work_id}")
        models = gateway.models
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
            progress=_checkpointed_progress(ctx),
        )
        await session.commit()
    await _report(ctx, "banc", 1, 1, "extrapolation calculée")
    return result.as_dict()


StageRunner = Callable[[StageContext], Awaitable[dict[str, Any]]]

# Ordre de production du pipeline complet (`stage.pipeline`) : `bench` en est
# hors chaîne (évaluation, pas production). `ingest` n'est enchaîné que si
# l'œuvre n'a encore aucun chapitre (voir `pipeline_plan`).
PIPELINE_STAGES: tuple[str, ...] = ("ingest", "prepass", "translate", "audit", "export")


@dataclass
class PipelinePlan:
    """Plan d'enchaînement du pipeline complet.

    Le plan décrit **quelles étapes sont candidates** (l'ingestion seulement
    pour une œuvre vide), les options de chaque étape, et le périmètre de
    couverture exigé de la pré-passe. Les sauts (« déjà fait et valide ») ne
    sont **pas** figés ici : ils se recalculent à chaque étape à partir de
    l'état courant de la base (`pipeline_stage_skip_reason`), car une étape
    exécutée change les entrées des suivantes (traduction → audit/export).
    """

    work_id: str
    stages: list[str]
    options: dict[str, dict[str, Any]]
    translate_options: dict[str, Any]
    force_all: bool
    chapter_count: int
    ingested_at: datetime | None
    required_prepass: set[int]
    skipped: list[str]

    def stage_params(self, stage: str) -> dict[str, Any]:
        """Paramètres transmis à l'étape seule (forme imbriquée du pipeline)."""
        if stage == "translate":
            return dict(self.translate_options)
        return dict(self.options.get(stage, {}))


async def pipeline_plan(
    session_factory: async_sessionmaker[AsyncSession],
    work_id: str,
    params: dict[str, Any] | None,
) -> PipelinePlan:
    """Calcule le plan d'enchaînement depuis l'état de la base (aucun saut figé).

    `force` (relance) est propagé à `translate` et neutralise tous les sauts
    (hors `ingest`) : le plan porte ce drapeau, l'évaluation des sauts
    (`pipeline_stage_skip_reason`) le respecte. Le mode durable de `translate`
    (`temporal`) est **accepté** : en séquence, l'étape est un job ordinaire et
    le coordinateur attend son état final (voir `JobManager.start_sequence`).
    """
    raw = dict(params or {})
    options: dict[str, dict[str, Any]] = {
        stage: dict(raw[stage])
        for stage in PIPELINE_STAGES
        if isinstance(raw.get(stage), dict)
    }
    translate_options = dict(options.get("translate", {}))
    force_all = bool(raw.get("force"))
    if force_all:
        translate_options.setdefault("force", True)

    from sqlalchemy import select

    from factory.db.orm import Chapter
    from factory.db.orm import Work as WorkRow

    async with session_factory() as session:
        chapter_indexes = {
            int(i)
            for i in (
                await session.execute(select(Chapter.index).where(Chapter.work_id == work_id))
            ).scalars()
        }
        ingested_at = (
            await session.execute(select(WorkRow.ingested_at).where(WorkRow.id == work_id))
        ).scalar_one_or_none()
    chapter_count = len(chapter_indexes)
    # Couverture exigée de la pré-passe (BF-03) : le périmètre que ce run
    # traduit réellement — une bible échantillonnée qui ne le couvre pas n'est
    # jamais « déjà faite ».
    required_prepass = _required_prepass_coverage(chapter_indexes, translate_options)
    stages = [stage for stage in PIPELINE_STAGES if stage != "ingest" or chapter_count == 0]
    skipped = ["ingest"] if chapter_count > 0 else []
    return PipelinePlan(
        work_id=work_id,
        stages=stages,
        options=options,
        translate_options=translate_options,
        force_all=force_all,
        chapter_count=chapter_count,
        ingested_at=ingested_at,
        required_prepass=required_prepass,
        skipped=skipped,
    )


async def pipeline_stage_skip_reason(
    plan: PipelinePlan,
    session_factory: async_sessionmaker[AsyncSession],
    stage: str,
    *,
    settings: Settings,
) -> str | None:
    """Raison du saut si l'étape est déjà faite et toujours valide, sinon `None`.

    Source unique des sauts, partagée par l'exécution en processus
    (`run_pipeline_stage`, compatibilité) et la séquence de jobs ordinaires
    (`JobManager.start_sequence`). La lecture est faite **au moment de
    l'étape** : les entrées d'`audit`/`export` incluent les traductions que
    l'étape précédente vient d'écrire.
    """
    if plan.force_all:
        return None
    if stage == "prepass":
        async with session_factory() as session:
            frozen = await _prepass_frozen_after(
                session, plan.work_id, plan.ingested_at, plan.required_prepass
            )
        return "déjà fait et valide" if frozen else None
    if stage == "translate":
        if plan.translate_options.get("force") or plan.translate_options.get("only_chapters"):
            return None
        from factory.translation import pipeline as translation_pipeline

        async with session_factory() as session:
            models = await effective_models(session)
            sc_cfg = translation_pipeline._second_chance_cfg(models, settings)
            pending = await _translation_pending(
                session,
                plan.work_id,
                second_chance_model=sc_cfg.spec if sc_cfg else None,
            )
            if not pending:
                # Reprise : une couture dont l'amont a change n'est pas `stale`
                # en base ; le plan de reprise doit quand meme la rejouer
                # (jamais de texte perime servi comme « a jour »).
                pending = await _translation_has_stale_window(
                    session, plan.work_id, models=models, settings=settings
                )
        return None if pending else "toutes les traductions sont à jour"
    if stage in ("audit", "export"):
        key = (
            _export_params_key(plan.options.get("export", {})) if stage == "export" else ""
        )
        async with session_factory() as session:
            current = await _work_inputs_stamp(session, plan.work_id, params_key=key)
            last = await _last_inputs_stamp(session, plan.work_id, stage)
        return "aucune entrée changée depuis la dernière exécution" if last == current else None
    return None


async def run_pipeline_stage(ctx: StageContext) -> dict[str, Any]:
    """Pipeline complet en processus : enchaîne les étapes, **s'arrête à la première erreur**.

    Compatibilité : la webui passe désormais par la séquence de jobs ordinaires
    (`JobManager.start_sequence`) ; ce runner reste l'exécutable de l'étape
    `pipeline` pour les appels directs (CLI, tests) et partage exactement la
    même logique de plan/saut (`pipeline_plan` / `pipeline_stage_skip_reason`).

    **Jamais de reprise à zéro** : une étape déjà faite et toujours valide est
    *sautée* (mentionnée dans `skipped` du bilan) — seul ce qui reste s'exécute.
    - `ingest` : sautée dès que l'œuvre a des chapitres (la re-ingestion
      **remplace** l'IR et détruit les traductions, jamais automatique) ;
    - `prepass` : sautée si la bible est déjà gelée pour l'IR courante
      (manifeste `prepass-<œuvre>`, `_prepass_frozen_after`) ;
    - `translate` : sautée s'il ne reste rien à traduire (`_translation_pending`,
      même sélection que `run_translation`) — une traduction finale n'est
      jamais refaite, seul un segment `stale` ou manquant est retouché ;
    - `audit` / `export` : sautées si leurs entrées n'ont pas changé depuis leur
      dernière exécution réussie (`_work_inputs_stamp` / `_last_inputs_stamp`).

    params :
    - `<étape>` : dict de paramètres transmis à cette étape seule
      (`{"translate": {"force": true}, "export": {"glossary": false}}`) ;
    - `force` (relance) : propagé à `translate` **et** neutralise tous les
      sauts — la chaîne ré-exécute alors chaque étape (hors `ingest`) ;
    - `translate.force` / `translate.only_chapters` : imposent l'exécution de
      `translate` même sans travail en attente.

    Le mode durable (`translate` → `temporal`) ne s'applique pas à un
    enchaînement **en processus** : il faut lancer l'étape `translate` seule
    (ou la séquence de jobs, qui accepte `temporal`) — refus explicite, jamais
    de repli silencieux.
    """
    runners = ctx.runners if ctx.runners is not None else REGISTRY
    raw_translate = (ctx.params or {}).get("translate")
    if isinstance(raw_translate, dict) and raw_translate.get("temporal"):
        raise ValueError(
            "pipeline complet : le mode durable (`temporal`) ne s'applique pas à un "
            "enchaînement en processus — lancer l'étape `translate` seule (ou la "
            "séquence de jobs) pour l'activer"
        )
    plan = await pipeline_plan(ctx.session_factory, ctx.work_id, ctx.params)
    missing = [stage for stage in plan.stages if stage not in runners]
    if missing:
        raise ValueError(f"étape(s) indisponible(s) dans le pipeline : {', '.join(missing)}")

    results: dict[str, Any] = {}
    executed: list[str] = []
    skipped: list[str] = list(plan.skipped)
    for index, stage in enumerate(plan.stages, start=1):
        await ctx.checkpoint()
        if ctx.model_guard is not None:
            await ctx.model_guard.check(ctx.session_factory)
        reason = await pipeline_stage_skip_reason(
            plan, ctx.session_factory, stage, settings=ctx.settings
        )
        if reason is not None:
            skipped.append(stage)
            await _report(ctx, stage, index, len(plan.stages), f"sautée — {reason}")
            continue
        await _report(ctx, stage, index, len(plan.stages))
        sub_ctx = replace(ctx, params=plan.stage_params(stage))
        try:
            results[stage] = await runners[stage](sub_ctx)
        except (JobCanceled, asyncio.CancelledError):
            raise
        except Exception as exc:  # noqa: BLE001 — l'échec d'une étape interrompt la chaîne
            message = str(exc) or exc.__class__.__name__
            raise RuntimeError(f"pipeline interrompu à l'étape `{stage}` : {message}") from exc
        executed.append(stage)
    await _report(ctx, "done", len(plan.stages), len(plan.stages))
    summary: dict[str, Any] = {
        "work_id": ctx.work_id,
        "steps": len(executed),
        "results": results,
    }
    if ctx.model_guard is not None:
        summary["model_switches"] = ctx.model_guard.model_switches
        if ctx.model_guard.divergences:
            summary["model_drift"] = ctx.model_guard.divergences
    if executed:
        summary["completed"] = " → ".join(executed)
    if skipped:
        summary["skipped"] = ", ".join(skipped)
    return summary


REGISTRY: dict[str, StageRunner] = {
    "ingest": run_ingest_stage,
    "prepass": run_prepass_stage,
    "rename": run_rename_stage,
    "translate": run_translate_stage,
    "audit": run_audit_stage,
    "export": run_export_stage,
    "bench": run_bench_stage,
    "pipeline": run_pipeline_stage,
}
