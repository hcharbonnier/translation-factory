"""CLI `translate-factory`: ingest | prepass | translate | audit | export | status | cost."""

from __future__ import annotations

import asyncio
import json
import zipfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated, Any

import typer
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory import __version__
from factory.config import get_settings
from factory.db import persist
from factory.db.bootstrap import resolve_effective_settings
from factory.db.engine import ensure_schema, make_engine, make_session_factory, session_scope
from factory.db.migrate import upgrade_schema_sync
from factory.db.orm import LlmCall, Segment
from factory.db.orm import Work as WorkRow
from factory.evaluation import alignment_probe, parallel_corpus, probe_report, probes, proxy_annotation
from factory.evaluation import bench as bench_mod
from factory.evaluation import chapter_ab as chab_mod
from factory.evaluation import repair_eval as repair_eval_mod
from factory.ingestion import pipeline
from factory.ingestion.encoding import decode_text
from factory.ingestion.parser import parse_text
from factory.ingestion.suggest import build_candidate_payload, build_ruleset, suggest_chapter_rule
from factory.llm.config_store import effective_models
from factory.llm.factory import build_gateway
from factory.llm.model_switches import collect_model_switches
from factory.logging import configure_logging
from factory.models.ir import WORK_ID_PATTERN
from factory.orchestration.manager import CLI_TRIGGERED_BY, JobError, JobManager
from factory.orchestration.temporal import RealTemporalBridge
from factory.translation import pipeline as translation_pipeline

app = typer.Typer(help="Pipeline de traduction de web-novels de toute langue source vers toute langue cible.")


async def _with_db(coro: Callable[[AsyncSession], Awaitable[None]]) -> None:
    settings = get_settings()
    engine = make_engine(settings)
    await ensure_schema(engine)
    sessions = make_session_factory(engine)
    try:
        async with session_scope(sessions) as session:
            await coro(session)
    finally:
        await engine.dispose()


@app.command()
def ingest(
    path: Annotated[Path, typer.Argument(exists=True, help="Fichier .txt ou .epub")],
    work_id: Annotated[str | None, typer.Option(help="ID de l'œuvre (auto si absent)")] = None,
    source_lang: Annotated[
        str | None, typer.Option(help="Langue source (BCP-47 ; auto si absent)")
    ] = None,
    target_lang: Annotated[
        str | None,
        typer.Option(help="Langue cible (BCP-47 ; défaut : default_target_language de la config)"),
    ] = None,
    chapter_regex: Annotated[
        str | None,
        typer.Option(
            help=(
                "Règle de titres de chapitre (regex, groupes numéro/titre) — "
                "grammaire autorisée : littéraux, classes, groupes, alternance, "
                "quantificateurs bornés ; pas de lookarounds, backreferences ni flags"
            )
        ),
    ] = None,
    relation: Annotated[
        str | None,
        typer.Option(
            "--relation",
            help="Relation de série (avec --of) : sequel | same_universe | prequel",
        ),
    ] = None,
    related_work_id: Annotated[
        str | None,
        typer.Option("--of", help="ID de l'œuvre de référence (série littéraire)"),
    ] = None,
) -> None:
    """Ingest a work (M0): parse, normalize, clean, segment, arcs.

    With `--relation sequel|same_universe|prequel --of <work_id>`, the work is
    declared a sequel / same universe / prequel of the reference work: the
    relation is validated (identical target language, no cycle) then recorded;
    the pre-pass will inherit its lexicon and its summary (series continuity).
    """
    from factory.bible.inherit import RelationError
    from factory.models.relations import RelationKind

    target_lang = target_lang or get_settings().default_target_language
    kind: RelationKind | None = None
    if relation is not None:
        try:
            kind = RelationKind(relation)
        except ValueError as exc:
            raise typer.BadParameter(
                f"relation inconnue : {relation} (sequel | same_universe | prequel)"
            ) from exc
    if kind is not None and not related_work_id:
        raise typer.BadParameter("--of est requis avec --relation")

    async def run(session: AsyncSession) -> None:
        try:
            work, rep = await pipeline.ingest_file(
                session,
                path,
                work_id,
                source_lang,
                target_lang,
                chapter_regex,
                relation=kind,
                related_work_id=related_work_id,
            )
        except RelationError as exc:
            typer.secho(f"relation refusée : {exc}", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=1) from exc
        typer.echo(rep.summary())
        typer.echo(f"ingéré : {work.id} ({work.title})")
        if kind is not None and related_work_id is not None:
            typer.echo(f"relation : {kind.value} de {related_work_id}")

    asyncio.run(_with_db(run))


@app.command()
def suggest_chapter_rules(
    path: Annotated[Path, typer.Argument(exists=True, help="Fichier .txt à analyser")],
    dry_run: Annotated[
        bool,
        typer.Option(help="Aperçu des candidats (E8.1) et du repli E2, sans appel LLM"),
    ] = False,
    output: Annotated[
        Path | None,
        typer.Option(help="Écrire le ruleset retenu (pattern + provenance) en JSON"),
    ] = None,
) -> None:
    """Propose a chapter title rule (regex) via a fast LLM (E8 v1.1).

    Structured candidate payload -> model proposal -> **mechanical
    validation** (allowed grammar, typed rejection codes) -> human preview
    (cuts, uncovered candidates, holes, long chapters). The retained rule
    is reused with `ingest --chapter-regex`; ingestion stays LLM-free.
    An automated import never applies a freshly suggested rule.
    """

    async def run() -> None:
        text = decode_text(path.read_bytes()).text
        if dry_run:
            payload = build_candidate_payload(text)
            typer.echo(f"clusters de formes : {len(payload['clusters'])}")
            for cluster in payload["clusters"][:5]:
                typer.echo(f"  {cluster['shape']!r} ×{cluster['count']} — {cluster['examples'][:2]}")
            typer.echo(f"candidats : {len(payload['candidates'])}")
            typer.echo(f"négatifs : {len(payload['negatives'])}")
            parsed = parse_text(text)
            mode = parsed.fallback or "patterns de profil"
            typer.echo(f"repli E2 (sans règle) : {len(parsed.chapters)} chapitres ({mode})")
            for chapter in parsed.chapters[:5]:
                typer.echo(f"  [{chapter.index}] {chapter.title or '(sans titre)'}")
            return

        settings = get_settings()
        engine = make_engine(settings)
        await ensure_schema(engine)
        sessions = make_session_factory(engine)
        try:
            async with session_scope(sessions) as session:
                models = await effective_models(session)
                gateway = build_gateway(settings, models, sessions, run_id="suggest-chapter-rules")
                outcome = await suggest_chapter_rule(
                    session,
                    gateway,
                    text=text,
                    prompts_dir=settings.prompts_dir,
                    prompt_version=settings.prompts_version,
                )
            for match in outcome.examples:
                typer.echo(f"  titre : {match}")
            if outcome.cuts:
                typer.echo(f"coupures (aperçu) : {len(outcome.cuts)}")
                for cut in outcome.cuts:
                    typer.echo(
                        f"  ligne {cut.line_no} — chapitre {cut.index} "
                        f"({cut.chapter_chars} car.) : {cut.text}"
                    )
            if outcome.long_chapters:
                typer.echo(f"chapitres anormalement longs : {list(outcome.long_chapters)}")
            if outcome.uncovered:
                typer.echo(f"candidats non couverts (faux négatifs potentiels) : {len(outcome.uncovered)}")
                for line in outcome.uncovered[:5]:
                    typer.echo(f"  ? {line}")
            if outcome.holes:
                typer.echo(f"trous de numérotation : {list(outcome.holes)}")
            for code in outcome.warnings:
                typer.echo(f"AVERTISSEMENT : {code}")
            if outcome.valid and outcome.pattern is not None:
                typer.echo(f"règle retenue ({outcome.match_count} titres) :")
                typer.echo(f"  --chapter-regex \"{outcome.pattern}\"")
                if output is not None:
                    output.write_text(
                        json.dumps(build_ruleset(outcome), ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                    typer.echo(f"ruleset écrit : {output}")
            else:
                typer.echo(f"règle rejetée [{outcome.reason_code}] : {outcome.reason}")
                raise typer.Exit(code=1)
        finally:
            await engine.dispose()

    asyncio.run(run())


@app.command()
def status() -> None:
    """Database state: works, chapters, segments, series relations."""

    async def run(session: AsyncSession) -> None:
        works = (await session.execute(select(WorkRow))).scalars().all()
        n_segments = (await session.execute(select(func.count(Segment.id)))).scalar_one()
        typer.echo(f"œuvres : {len(works)} · segments : {n_segments}")
        for w in works:
            relations = await persist.list_work_relations(session, w.id)
            suffix = ""
            if relations:
                links = ", ".join(f"{r.kind.value} de {r.related_work_id}" for r in relations)
                suffix = f"  ·  série : {links}"
            typer.echo(f"  {w.id}  {w.title}  ({w.source_language}→{w.target_language}){suffix}")

    asyncio.run(_with_db(run))


@app.command()
def series(
    work_id: Annotated[
        str | None, typer.Argument(help="ID d'une œuvre (défaut : toutes les relations)")
    ] = None,
) -> None:
    """Series relations: sequel | same_universe | prequel."""

    async def run(session: AsyncSession) -> None:
        if work_id is not None:
            relations = await persist.list_work_relations(session, work_id)
            dependents = await persist.work_dependents(session, work_id)
            if not relations and not dependents:
                typer.echo(f"aucune relation pour {work_id}")
                return
            for r in relations:
                typer.echo(f"  {work_id} —{r.kind.value}→ {r.related_work_id}")
            for r in dependents:
                typer.echo(f"  {r.work_id} —{r.kind.value}→ {work_id}")
            return
        works = (await session.execute(select(WorkRow.id))).scalars().all()
        total = 0
        for wid in works:
            for r in await persist.list_work_relations(session, wid):
                typer.echo(f"  {r.work_id} —{r.kind.value}→ {r.related_work_id}")
                total += 1
        if not total:
            typer.echo("aucune relation de série")

    asyncio.run(_with_db(run))


@app.command()
def titles(
    work_id: Annotated[str, typer.Argument(help="ID de l'œuvre dont on crée les segments `title`")],
) -> None:
    """Migration E-4: `title` segments for an already ingested work.

    Each titled chapter without an index-0 segment receives a `title` segment
    (`p00000`, type `title`) -- existing segments keep their IDs
    (invariant 1). Translation of these segments follows through the normal pipeline
    (`translate`): bible, judge, hash like the others. Re-ingestion creates
    these segments directly; this command is the migration path.
    """
    from factory.db.orm import Chapter as ChapterRow
    from factory.models.ir import SegmentType, segment_id, source_hash

    async def run(session: AsyncSession) -> None:
        chapters = (
            (
                await session.execute(
                    select(ChapterRow)
                    .where(ChapterRow.work_id == work_id)
                    .order_by(ChapterRow.index)
                )
            )
            .scalars()
            .all()
        )
        if not chapters:
            raise typer.BadParameter(f"œuvre introuvable : {work_id}")
        created = 0
        for chapter in chapters:
            title = (chapter.title or "").strip()
            if not title:
                continue
            existing = (
                await session.execute(
                    select(func.count(Segment.id)).where(
                        Segment.chapter_id == chapter.id, Segment.index == 0
                    )
                )
            ).scalar_one()
            if int(existing or 0):
                continue
            session.add(
                Segment(
                    id=segment_id(work_id, chapter.index, 0),
                    chapter_id=chapter.id,
                    index=0,
                    source_text=title,
                    source_hash=source_hash(title),
                    char_count=len(title),
                    type=SegmentType.TITLE.value,
                )
            )
            chapter.char_count += len(title)
            chapter.segment_count += 1
            created += 1
        await session.commit()
        typer.echo(f"{created} segment(s) `title` créé(s) pour {work_id}")

    asyncio.run(_with_db(run))


inherit_app = typer.Typer(help="Héritage inter-œuvres (série littéraire).")
app.add_typer(inherit_app, name="inherit")


@inherit_app.command("refresh")
def inherit_refresh(
    work_id: Annotated[str, typer.Argument(help="ID de l'œuvre à resynchroniser")],
    invalidate: Annotated[
        bool,
        typer.Option(help="Marquer stale les chapitres périmés après propagation"),
    ] = True,
) -> None:
    """Propagates not-yet-inherited reference lexicon versions (D6).

    Replays the copy for each declared relation (idempotent), then -- except
    `--no-invalidate` -- recomputes the fingerprints and marks stale the chapters
    whose inherited context changed (invariant 6) -- without condition on the
    copied rows: the summary read through enters the `context_hash`.
    Same routine as the webui screen (`refresh_and_invalidate`).
    """

    async def run() -> None:
        from factory.bible.inherit import refresh_and_invalidate, refresh_inheritance

        settings = get_settings()
        engine = make_engine(settings)
        await ensure_schema(engine)
        sessions = make_session_factory(engine)
        try:
            async with session_scope(sessions) as session:
                if invalidate:
                    outcome, stale = await refresh_and_invalidate(session, work_id, settings)
                else:
                    outcome, stale = await refresh_inheritance(session, work_id), []
                if not outcome.reports:
                    typer.echo(f"aucune relation de série pour {work_id}")
                    return
                for rep in outcome.reports:
                    typer.echo(
                        f"  héritage {rep.kind.value} de {rep.related_work_id} : "
                        f"{rep.entities} entités, {rep.aliases} alias, {rep.decisions} décisions, "
                        f"{rep.facts} faits, {rep.relations} relations, "
                        f"{rep.address_rules} appels, {rep.style_versions} style · "
                        f"{rep.skipped} sautés, {rep.diverged} divergents"
                    )
                if invalidate:
                    msg = f"invalidation : {len(stale)} chapitres stale"
                    if stale:
                        msg += f" {stale[:10]}{'…' if len(stale) > 10 else ''}"
                    typer.echo(msg)
        finally:
            await engine.dispose()

    asyncio.run(run())


@app.command()
def cost() -> None:
    """Cumulative cost of LLM calls (M2+)."""

    async def run(session: AsyncSession) -> None:
        total = (
            await session.execute(select(func.coalesce(func.sum(LlmCall.cost_usd), 0.0)))
        ).scalar_one()
        n_calls = (await session.execute(select(func.count(LlmCall.id)))).scalar_one()
        typer.echo(f"appels LLM : {n_calls} · coût : {total:.4f} USD")

    asyncio.run(_with_db(run))


@app.command()
def model_switches(
    work_id: Annotated[
        str | None, typer.Option("--work-id", help="Restreindre a une oeuvre")
    ] = None,
    run_id: Annotated[
        str | None, typer.Option("--run-id", help="Restreindre a un run logique")
    ] = None,
    job_id: Annotated[
        int | None, typer.Option("--job-id", help="Restreindre a un job")
    ] = None,
    as_json: Annotated[
        bool, typer.Option("--json", help="Sortie JSON (evenements complets)")
    ] = False,
) -> None:
    """Effective model switches observed in a run (llm_calls)."""
    if work_id is None and run_id is None and job_id is None:
        typer.echo("preciser --work-id, --run-id ou --job-id")
        raise typer.Exit(code=1)

    async def run(session: AsyncSession) -> None:
        report = await collect_model_switches(
            session, work_id=work_id, run_id=run_id, job_id=job_id
        )
        if as_json:
            typer.echo(json.dumps(report.as_dict(), ensure_ascii=False))
            return
        if report.calls == 0:
            typer.echo("aucun appel LLM pour ce perimetre")
            return
        typer.echo(
            f"appels LLM : {report.calls} · commutations effectives : {report.count}"
        )
        for event in report.events:
            phase = event.phase or "-"
            timestamp = event.timestamp.isoformat() if event.timestamp else "-"
            typer.echo(
                f"  {event.role} : {event.from_model} -> {event.to_model}"
                f" · appel {event.call_id} · phase {phase} · {timestamp}"
            )

    asyncio.run(_with_db(run))



async def _run_job(
    work_id: str,
    stage: str,
    params: dict[str, Any],
    format_result: Callable[[dict[str, Any]], str],
) -> None:
    """Runs a stage **as a job**: same tracking as the webui (D-W3).

    The CLI used to run the stage directly: no job was created -- the run was
    invisible in the webui (no progress, no stop) and escaped the
    "stage already running" lock: a CLI run and a webui run could run in
    parallel on the same work. Everything goes through the manager: the
    `jobs` row is the shared tracking of both interfaces, `triggered_by=cli` traces
    the origin (invariant 9) and the webui drives the job (pause, stop, restart).
    """
    settings = await resolve_effective_settings(get_settings())
    engine = make_engine(settings)
    # The bootstrap already prepared the schema (create_all in dev SQLite, Alembic
    # in PostgreSQL, idempotent): the real engine is sized from the
    # effective settings.
    sessions = make_session_factory(engine)
    try:
        manager = JobManager(
            sessions,
            settings=settings,
            temporal=RealTemporalBridge(
                settings.temporal_address, sessions, arc_concurrency=settings.arc_concurrency
            ),
        )
        try:
            job = await manager.start(work_id, stage, params=params, triggered_by=CLI_TRIGGERED_BY)
        except JobError as exc:
            typer.echo(str(exc))
            raise typer.Exit(code=1) from exc
        typer.echo(f"job {job.id} ({stage}) lancé — suivi visible dans la webui")
        await manager.wait(job.id)
        job = await manager.get(job.id)
        if job.status != "done":
            typer.echo(f"job {job.id} {job.status} : {job.error or 'erreur inconnue'}")
            raise typer.Exit(code=1)
        typer.echo(format_result(job.result or {}))
    finally:
        await engine.dispose()


@app.command()
def prepass(
    work_id: Annotated[str, typer.Argument(help="ID de l'œuvre à pré-passer")],
    concurrency: Annotated[int, typer.Option(help="Concurrence du map")] = 4,
    chapters: Annotated[
        int | None,
        typer.Option(help="Limiter le pré-passe aux N premiers chapitres (pilote ; défaut : tous)"),
    ] = None,
    no_inherit: Annotated[
        bool,
        typer.Option(
            help="Ne pas hériter du lexique de l'œuvre de série (relation déclarée)"
        ),
    ] = False,
) -> None:
    """Pre-pass (M1): map -> reduce -> naming -> style -> review -> bible v0 freeze.

    Launched as a **job**: tracking and driving from the webui (pause, stop,
    restart) -- the CLI and the webui share the same queue.

    `--chapters N` restricts the bible to the first N chapters (pilot): the map, the
    entity resolution and the naming cover only that block, the frozen bible
    contains only the terms of these chapters.

    Literary series: if the work declares a relation (`ingest --relation`), the
    reference work's lexicon is inherited first (aliases, decisions, facts,
    matrix, style guide) -- `--no-inherit` disables the copy.
    """

    def summary(result: dict[str, Any]) -> str:
        lines = []
        if chapters is not None and chapters > 0:
            lines.append(f"pré-passe restreint : {chapters} chapitres (pilote)")
        degraded = int(result.get("degraded_folds") or 0)
        if degraded:
            lines.append(f"{degraded} résumé(s) borné(s) (sortie hors budget)")
        lines.append(
            f"bible v{result['bible_version']} gelée : {result['entity_count']} entités, "
            f"{result['decision_count']} décisions, "
            f"{result['collision_count']} collisions résiduelles, "
            f"{result.get('composite_issue_count', 0)} incohérence(s) d'entité composée"
        )
        return "\n".join(lines)

    asyncio.run(
        _run_job(
            work_id,
            "prepass",
            {
                "concurrency": concurrency,
                "chapters": chapters or 0,
                "no_inherit": no_inherit,
            },
            summary,
        )
    )


@app.command()
def rename_entities(
    work_id: Annotated[str, typer.Argument(help="ID de l'œuvre à re-nommer")],
    yes: Annotated[
        bool, typer.Option(help="Appliquer sans demander confirmation")
    ] = False,
    invalidate: Annotated[
        bool,
        typer.Option(help="Marquer stale les chapitres dépendants après le re-nommage"),
    ] = True,
    scope: Annotated[
        str,
        typer.Option(
            help="Périmètre : identity (replis « identité », N7) ou undecided (entités non décidées, N6)"
        ),
    ] = "identity",
) -> None:
    """Re-decides historical "identity" decisions (N7, append-only, idempotent).

    Migration of bibles frozen before the naming plan: the
    `auteur="nomenclature"` fallbacks, strategy "identity" -- **non-decisions**
    applied as mandatory terminology -- are submitted to the namer role
    (v+1 per entity, the history stays), reviewed by the targeted review (reviewer
    then council), then the dependent segments are invalidated (invariant 6).

    `--scope undecided` (N6) instead names the entities **without a current
    decision** -- same chain, same idempotence: a named entity leaves the
    scope on re-run, a `human`/`inherited` entity never enters it.

    An impact preview (upper bound: the target forms are not yet
    known) precedes any write; an already re-decided entity
    (`namer`, `council`, `human`, `inherited`) is skipped (idempotent).
    Launched as a **job**: tracking and driving from the webui.
    """
    from factory.bible import rename as rename_mod

    if scope not in rename_mod.RENAME_SCOPES:
        typer.echo(
            f"périmètre inconnu : {scope} "
            f"(attendus : {', '.join(rename_mod.RENAME_SCOPES)})"
        )
        raise typer.Exit(code=1)

    async def _preview() -> rename_mod.RenamePreview | None:
        settings = get_settings()
        engine = make_engine(settings)
        await ensure_schema(engine)
        sessions = make_session_factory(engine)
        try:
            async with session_scope(sessions) as session:
                return await rename_mod.rename_preview(
                    session, work_id, settings, scope=scope
                )
        finally:
            await engine.dispose()

    preview = asyncio.run(_preview())
    if preview is None:
        typer.echo(f"œuvre introuvable : {work_id}")
        raise typer.Exit(code=1)
    if preview.selected == 0:
        typer.echo(
            "aucune décision « identité » de repli à re-trancher"
            if scope == "identity"
            else "aucune entité non décidée à nommer"
        )
        return
    typer.echo(
        f"{preview.selected} entité(s) « identité » à re-trancher :"
        if scope == "identity"
        else f"{preview.selected} entité(s) non décidée(s) à nommer :"
    )
    for item in preview.entities[:10]:
        current = (
            f"cible actuelle : « {item['target_form']} »"
            if item["target_form"] is not None
            else "non décidée"
        )
        typer.echo(
            f"  - {item['canonical_form']} (v{item['version']}, {current})"
        )
    if len(preview.entities) > 10:
        typer.echo(f"  … et {len(preview.entities) - 10} autre(s)")
    typer.echo(
        "impact estimé (borne haute) : "
        f"{preview.chapter_count} chapitre(s), {preview.segment_count} segment(s) stale"
    )
    if not yes and not typer.confirm(
        f"Re-trancher {preview.selected} entité(s) "
        f"et invalider {preview.chapter_count} chapitre(s) ?"
    ):
        typer.echo("abandon")
        raise typer.Exit(code=1)

    def summary(result: dict[str, Any]) -> str:
        head = (
            f"nommage : {result['renamed']}/{result['selected']} entité(s) nommée(s)"
            if scope == "undecided"
            else f"re-nommage : {result['renamed']}/{result['selected']} entité(s) re-tranchée(s)"
        )
        lines = [
            head,
            (
                f"revue ciblée : {result['corrections']} correction(s) du conseil, "
                f"{result['remaining_collisions']} collision(s) résiduelle(s), "
                f"{result['remaining_composite_issues']} incohérence(s) d'entité composée"
            ),
        ]
        if result["not_renamed"]:
            leftover = (
                f"{result['not_renamed']} entité(s) restée(s) non décidée(s)"
                if scope == "undecided"
                else f"{result['not_renamed']} entité(s) laissée(s) « identité »"
            )
            lines.append(leftover)
        lines.extend(f"dégradation : {d}" for d in result["degradations"])
        if invalidate:
            lines.append(
                f"invalidation : {result['stale_chapters']} chapitre(s) stale "
                f"({result['segment_count']} segment(s))"
            )
        else:
            lines.append("invalidation : sautée (--no-invalidate)")
        return "\n".join(lines)

    asyncio.run(_run_job(work_id, "rename", {"invalidate": invalidate, "scope": scope}, summary))


@app.command()
def translate(
    work_id: Annotated[str, typer.Argument(help="ID de l'œuvre à traduire")],
    temporal: Annotated[bool, typer.Option(help="Orchestrer via Temporal (M3)")] = False,
) -> None:
    """Translation (M2/M3): context -> scene -> translation -> QA -> repair.

    Launched as a **job**: tracking and driving from the webui. By default:
    local execution. With `--temporal`: durable orchestration (BookWorkflow,
    resume, idempotence, budget) driven by the job manager.
    """

    def summary(result: dict[str, Any]) -> str:
        return (
            f"traduction : {result['total_segments']} segments, "
            f"{result['total_accepted']} acceptés, {result['total_flagged']} flaggés, "
            f"{result['total_repairs']} réparations"
        )

    asyncio.run(
        _run_job(work_id, "translate", {"temporal": True} if temporal else {}, summary)
    )


@app.command()
def bench(
    work_id: Annotated[str, typer.Argument(help="ID de l'œuvre à tester")],
    sample_size: Annotated[int, typer.Option(help="Nombre de chapitres à tester")] = 10,
    witness: Annotated[
        bool, typer.Option(help="Œuvre témoin peu diffusée (protocole de contamination)")
    ] = False,
    probe_size: Annotated[int, typer.Option(help="Nombre de sondes de contamination")] = 5,
) -> None:
    """Benchmark (M2/C2.4): stratified sample + probes + extrapolation.

    Launched as a **job**: tracking and driving from the webui (pause, resume).
    """

    def summary(result: dict[str, Any]) -> str:
        return bench_mod.BenchResult.from_dict(result).summary()

    asyncio.run(
        _run_job(
            work_id,
            "bench",
            {"sample_size": sample_size, "is_witness": witness, "probe_size": probe_size},
            summary,
        )
    )


@app.command()
def audit(
    work_id: Annotated[str, typer.Argument(help="ID de l'œuvre à auditer")],
    invalidate: Annotated[bool, typer.Option(help="Marquer stale + file de re-traduction")] = False,
) -> None:
    """Consistency audit (M4): term variants, entities without decision, tu/vous."""

    async def run() -> None:
        settings = get_settings()
        engine = make_engine(settings)
        await ensure_schema(engine)
        sessions = make_session_factory(engine)
        try:
            async with session_scope(sessions) as session:
                from factory.audit.arc_audit import audit_work
                from factory.context.alias_index import AliasIndex

                models = await effective_models(session)
                bible = await persist.load_bible(session, work_id)
                if bible is None:
                    typer.echo(f"bible introuvable : {work_id}")
                    raise typer.Exit(code=1)
                alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
                result = await audit_work(session, work_id, bible, alias_index)
                typer.echo(
                    f"audit {work_id} : {result.segments_checked} segments, "
                    f"{len(result.findings)} signalements "
                    f"({len(result.term_variants)} variantes, "
                    f"{len(result.new_entities)} entités sans décision, "
                    f"{len(result.tu_vous_issues)} tu/vous)"
                )
                for f in result.findings[:20]:
                    typer.echo(f"  [{f.kind}] {f.details}")
                if len(result.findings) > 20:
                    typer.echo(f"  … {len(result.findings) - 20} autres")

                if invalidate:
                    from factory.audit.invalidation import invalidate_stale

                    translator_cfg = models.get("translator")
                    prompt_version = settings.prompts_version
                    stale = await invalidate_stale(
                        session, work_id, bible, alias_index, translator_cfg, prompt_version
                    )
                    msg = f"invalidation : {len(stale)} chapitres stale"
                    if stale:
                        msg += f" {stale[:10]}{'…' if len(stale) > 10 else ''}"
                    typer.echo(msg)
        finally:
            await engine.dispose()

    asyncio.run(run())


@app.command()
def export(
    work_id: Annotated[str, typer.Argument(help="ID de l'œuvre à exporter")],
    output: Annotated[
        Path | None,
        typer.Option(help="Répertoire de sortie (défaut : artifacts/export)"),
    ] = None,
    no_glossary: Annotated[bool, typer.Option(help="Sans glossaire en annexe")] = False,
    notes: Annotated[
        bool, typer.Option(help="Avec l'annexe « Notes » (paratexte retiré, non traduit)")
    ] = False,
    jsonl_only: Annotated[
        bool,
        typer.Option("--jsonl-only", help="Écrire uniquement le JSONL d'alignement (pas d'EPUB)"),
    ] = False,
) -> None:
    """Export (M5): EPUB reconstruction + bilingual JSONL from the IR."""

    async def run() -> None:
        settings = get_settings()
        engine = make_engine(settings)
        await ensure_schema(engine)
        sessions = make_session_factory(engine)
        try:
            async with session_scope(sessions) as session:
                out = output if output is not None else settings.artifacts_dir / "export"
                if jsonl_only:
                    from factory.export.epub import build_jsonl

                    path = await build_jsonl(session, work_id, out)
                    typer.echo(f"JSONL : {path}")
                    return

                from factory.export.epub import build_epub

                result = await build_epub(
                    session, work_id, out, glossary=not no_glossary, notes=notes
                )
                typer.echo(
                    f"EPUB : {result.epub_path} "
                    f"({result.chapter_count} chapitres, {result.segment_count} segments)"
                )
                typer.echo(f"JSONL : {result.jsonl_path}")
        finally:
            await engine.dispose()

    asyncio.run(run())


@app.command("export-glossary")
def export_glossary(
    work_id: Annotated[str, typer.Argument(help="ID de l'oeuvre dont on exporte le glossaire")],
    output: Annotated[
        Path | None,
        typer.Option(help="Repertoire de sortie (defaut : artifacts/export)"),
    ] = None,
    fmt: Annotated[
        str,
        typer.Option("--format", help="Format : json, csv ou both"),
    ] = "both",
) -> None:
    """Export (S12.2): inherited glossary, read-only, no impact on the hashes.

    Each entry carries its author and its provenance (`origin_work_id` /
    `origin_ref_id`); an inherited row is marked `inherited=true`.
    """

    if fmt not in ("json", "csv", "both"):
        raise typer.BadParameter(f"format inconnu : {fmt!r}")

    async def run() -> None:
        settings = get_settings()
        engine = make_engine(settings)
        await ensure_schema(engine)
        sessions = make_session_factory(engine)
        try:
            async with session_scope(sessions) as session:
                from factory.export.glossary import (
                    build_glossary,
                    write_glossary_csv,
                    write_glossary_json,
                )

                export = await build_glossary(session, work_id)
                out = output if output is not None else settings.artifacts_dir / "export"
                if fmt in ("json", "both"):
                    path = write_glossary_json(export, out / f"{work_id}.glossary.json")
                    typer.echo(f"JSON : {path}")
                if fmt in ("csv", "both"):
                    path = write_glossary_csv(export, out / f"{work_id}.glossary.csv")
                    typer.echo(f"CSV : {path}")
                typer.echo(
                    f"{len(export.entries)} entree(s) : {export.own_count} locales, "
                    f"{export.inherited_count} heritees"
                )
        except ValueError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(code=1) from exc
        finally:
            await engine.dispose()

    asyncio.run(run())


@app.command()
def calibrate(
    annotations: Annotated[
        Path, typer.Argument(exists=True, help="Jeu annoté JSONL (≥ 30 segments)")
    ],
    test: Annotated[
        Path | None,
        typer.Option("--test", help="Pli de test JSONL : lance le balayage B-8 sur ce pli dev")
    ] = None,
    pair: Annotated[
        str | None,
        typer.Option(help="Paire de langues pour la garde de capacité (défaut : nom du fichier)")
    ] = None,
    bar: Annotated[
        str,
        typer.Option(help="Barre de décision : e6 (grille complète) ou major (D-J8, la mesure de capacité)"),
    ] = "e6",
) -> None:
    """Judge calibration (C2.1): judge/human agreement + suggested confidence threshold.

    V-8: reliability table + ECE (pre-registered threshold 0.10) and comparison of
    inter-pass disagreement vs self-declared confidence (H14) when the rows
    carry the V-8a votes (`passes`).

    B-8 (with `--test`): sweep of the four deciders (MQM weights, failure
    threshold, confidence, confirmation mode) **on dev**, evaluation of the retained
    set **on test**, confirmation precision (H15), judge capacity guard
    (minimum kappa per pair, `Settings.judge_kappa_min`); the result
    is written to `artifacts/annotations/<pair>.thresholds.json` (dated
    ThresholdSet + reports). Recalibration is manual: report the values in
    `Settings` / `qa/routing` (protocol in `evaluation/calibration.py`).
    """
    from factory.evaluation import calibration
    from factory.qa import thresholds as thresholds_mod

    if bar not in ("e6", "major"):
        raise typer.BadParameter(f"barre inconnue : {bar!r}")
    data = calibration.load_annotations(annotations)
    if bar == "major":
        report = calibration.agreement(data, bar="major")
        typer.echo("== barre majeure (D-J8) : « défaut majeur ? » ==")
        typer.echo(calibration.format_report(report, 0.0))
        settings = get_settings()
        pair_name = pair or annotations.name.split(".")[0]
        if test is not None:
            test_data = calibration.load_annotations(test)
            test_report = calibration.agreement(test_data, bar="major")
            typer.echo("")
            typer.echo("== barre majeure sur le pli test ==")
            typer.echo(calibration.format_report(test_report, 0.0))
            capacity = calibration.capacity_verdict(
                test_report, pair=pair_name, minimum=settings.judge_kappa_min
            )
        else:
            capacity = calibration.capacity_verdict(
                report, pair=pair_name, minimum=settings.judge_kappa_min
            )
        typer.echo("")
        typer.echo("== garde de capacité du juge (B-8) ==")
        typer.echo(calibration.format_capacity(capacity))
        return
    threshold, report = calibration.suggest_confidence_threshold(data)
    typer.echo(calibration.format_report(report, threshold))
    typer.echo("")
    typer.echo("== fiabilité de la confiance auto-déclarée (V-8, H9) ==")
    typer.echo(calibration.format_reliability(calibration.reliability_table(data)))
    has_votes = any(item.passes for item in data)
    if has_votes:
        typer.echo("")
        typer.echo("== désaccord inter-passes vs confiance (V-8, H14) ==")
        typer.echo(
            calibration.format_discriminants(calibration.compare_discriminants(data))
        )
    else:
        typer.echo(
            "H14 non mesuré : le jeu annoté ne porte pas de votes par passe "
            "(re-générer par annotate-merge — V-8)"
        )
    if test is None:
        return
    test_data = calibration.load_annotations(test)
    settings = get_settings()
    sweep = calibration.sweep_thresholds(data)
    test_report = calibration.replay_agreement(test_data, sweep.best.params)
    typer.echo("")
    typer.echo("== balayage des seuils (B-8) ==")
    typer.echo(calibration.format_sweep(sweep, test_report))
    typer.echo("")
    typer.echo("== précision de la confirmation (B-8, H15) ==")
    typer.echo(calibration.format_confirmation(calibration.confirmation_precision(data)))
    pair_name = pair or annotations.name.split(".")[0]
    capacity = calibration.capacity_verdict(
        test_report, pair=pair_name, minimum=settings.judge_kappa_min
    )
    typer.echo("")
    typer.echo("== garde de capacité du juge (B-8) ==")
    typer.echo(calibration.format_capacity(capacity))
    values = thresholds_mod.threshold_values(settings)
    values.update(sweep.best.params.threshold_values())
    from datetime import date as _date

    threshold_set = thresholds_mod.threshold_set_from_values(
        values, fixed_at=_date.today().isoformat()
    )
    artifact = {
        "threshold_set": threshold_set.to_dict(),
        "sweep": sweep.to_dict(),
        "test": test_report.to_dict(),
        "confirmation": calibration.confirmation_precision(data).to_dict(),
        "capacity": capacity.to_dict(),
    }
    out = settings.artifacts_dir / "annotations" / f"{pair_name}.thresholds.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(artifact, ensure_ascii=False, indent=1), encoding="utf-8")
    typer.echo("")
    typer.echo(f"jeu daté : {threshold_set.id} → {out}")
    typer.echo("application manuelle : reporter les valeurs dans Settings / qa/routing")


@app.command()
def annotate_export(
    work_id: Annotated[str, typer.Argument(help="ID de l'œuvre traduite")],
    output: Annotated[
        Path | None,
        typer.Option(help="Feuille JSONL à écrire (défaut : artifacts/annotations/<œuvre>.sheet.jsonl)"),
    ] = None,
    sample_size: Annotated[
        int, typer.Option(help="Nombre de segments à annoter (stratifié par type)")
    ] = 60,
) -> None:
    """V-16: exports the **blind** annotation sheet (J1, plan Appendix E.6).

    Deterministic stratified sample on the published rows, dev/test split
    fixed at export (`sha256(chapter_id) mod 2`). No machine signal
    (judge issues, checks, verdicts) in the sheet: blind review.
    """
    if not WORK_ID_PATTERN.match(work_id):
        raise typer.BadParameter("identifiant d'œuvre invalide (1–32 car. [A-Za-z0-9_-])")
    from factory.evaluation import annotation

    async def run() -> None:
        settings = get_settings()
        engine = make_engine(settings)
        await ensure_schema(engine)
        sessions = make_session_factory(engine)
        try:
            async with session_scope(sessions) as session:
                rows = await annotation.export_sheet(session, work_id, sample_size=sample_size)
                out = (
                    output
                    if output is not None
                    else settings.artifacts_dir / "annotations" / f"{work_id}.sheet.jsonl"
                )
                path = annotation.write_sheet(rows, out)
                dev = sum(1 for r in rows if r.split == "dev")
                typer.echo(
                    f"feuille aveugle : {path} ({len(rows)} segments, {dev} dev / {len(rows) - dev} test)"
                )
                typer.echo("remplir la colonne `human` (accepted | flagged | repair), puis annotate-merge")
        finally:
            await engine.dispose()

    asyncio.run(run())


@app.command()
def annotate_merge(
    work_id: Annotated[str, typer.Argument(help="ID de l'œuvre traduite")],
    sheet: Annotated[Path, typer.Argument(exists=True, help="Feuille remplie (JSONL)")],
    output_dir: Annotated[
        Path | None,
        typer.Option(help="Répertoire de sortie (défaut : artifacts/annotations)"),
    ] = None,
) -> None:
    """V-16: merges human decisions with the machine output -> `calibrate` format.

    Writes `<work>.dev.jsonl` and `<work>.test.jsonl` (schema of
    `evaluation/calibration.py`): judge issues/confidence and deterministic
    checks read on the **published** rows, folds those of the export.
    """
    if not WORK_ID_PATTERN.match(work_id):
        raise typer.BadParameter("identifiant d'œuvre invalide (1–32 car. [A-Za-z0-9_-])")
    from factory.evaluation import annotation

    async def run() -> None:
        settings = get_settings()
        engine = make_engine(settings)
        await ensure_schema(engine)
        sessions = make_session_factory(engine)
        try:
            async with session_scope(sessions) as session:
                rows = annotation.load_sheet(sheet)
                merged = await annotation.merge_annotations(session, work_id, rows)
                out = output_dir if output_dir is not None else settings.artifacts_dir / "annotations"
                dev_path, test_path = annotation.write_calibrate(merged, out, work_id)
                typer.echo(f"dev : {dev_path} ({len(merged['dev'])} segments)")
                typer.echo(f"test : {test_path} ({len(merged['test'])} segments)")
                skipped = len([r for r in rows if not r.human])
                if skipped:
                    typer.echo(f"ignorées (colonne `human` vide) : {skipped}")
        finally:
            await engine.dispose()

    asyncio.run(run())


@app.command()
def annotate_fill(
    work_id: Annotated[str, typer.Argument(help="ID de l'œuvre traduite")],
    sheet: Annotated[Path, typer.Argument(exists=True, help="Feuille aveugle (JSONL)")],
    output: Annotated[
        Path | None,
        typer.Option(help="Feuille remplie à écrire (défaut : artifacts/annotations/<œuvre>.filled.jsonl)"),
    ] = None,
    model: Annotated[
        str, typer.Option(help="Modèle proxy annotateur (autre famille que le traducteur)")
    ] = proxy_annotation.DEFAULT_PROXY_MODEL,
    concurrency: Annotated[int, typer.Option(help="Appels proxy concurrents")] = 4,
    rule: Annotated[
        str,
        typer.Option(help="Règle de décision mécanique : e6 (grille complète) ou major (barre majeure D-J8)"),
    ] = "e6",
) -> None:
    """V-16: fills the `human` column by a proxy model (operator delegation).

    Operator decision of 29/10: proxy `anthropic/claude-sonnet-5.5`
    (reasoning `low`, different family from the pilot translator -- D-M9 guard) in
    place of human annotation. Methodological deviation to record: the
    labels are machine, `calibrate` measures an inter-model agreement. The
    decision is **mechanical** on the MQM grid (E.6): >= 1 defect
    critical/major -> `repair`, otherwise >= 1 minor -> `flagged`, otherwise `accepted`.
    Already annotated rows are kept (idempotent resume).
    """
    if not WORK_ID_PATTERN.match(work_id):
        raise typer.BadParameter("identifiant d'œuvre invalide (1–32 car. [A-Za-z0-9_-])")
    if rule not in proxy_annotation.DECISION_RULES:
        raise typer.BadParameter(f"règle de décision inconnue : {rule!r}")
    from factory.evaluation import annotation
    from factory.llm.roles import ModelsConfig, RoleConfig

    async def run() -> None:
        settings = get_settings()
        engine = make_engine(settings)
        await ensure_schema(engine)
        sessions = make_session_factory(engine)
        try:
            rows = annotation.load_sheet(sheet)
            async with session_scope(sessions) as session:
                work = (
                    await session.execute(select(WorkRow).where(WorkRow.id == work_id))
                ).scalar_one_or_none()
            if work is None:
                raise typer.BadParameter(f"œuvre inconnue : {work_id}")
            models = ModelsConfig(
                version=0,
                roles={
                    "annotator": RoleConfig(
                        model=model,
                        thinking=True,
                        reasoning_effort=proxy_annotation.DEFAULT_PROXY_EFFORT,
                        # `auto`: json_schema first -- Claude models
                        # refuse a forced `tool_choice` (handover: output_mode
                        # per role, never global).
                        output_mode="auto",
                    )
                },
            )
            gateway = build_gateway(settings, models, sessions, run_id=f"annotate-{work_id}")
            failure: str | None = None
            try:
                filled = await proxy_annotation.fill_sheet_proxy(
                    gateway,
                    sessions,
                    rows,
                    source_language=work.source_language,
                    target_language=work.target_language,
                    model=model,
                    concurrency=concurrency,
                    rule=rule,
                )
            except proxy_annotation.ProxyAnnotationError as exc:
                filled, failure = exc.partial, str(exc)
            out = (
                output
                if output is not None
                else settings.artifacts_dir / "annotations" / f"{work_id}.filled.jsonl"
            )
            path = annotation.write_sheet(filled, out)
            counts = {"accepted": 0, "flagged": 0, "repair": 0}
            for row in filled:
                if row.human in counts:
                    counts[row.human] += 1
            typer.echo(
                f"feuille remplie : {path} ({len(filled)} segments — "
                f"{counts['accepted']} accepted, {counts['flagged']} flagged, "
                f"{counts['repair']} repair)"
            )
            if failure is not None:
                typer.echo(f"ERREUR : {failure}", err=True)
                raise typer.Exit(code=1)
            typer.echo("étiquettes machine (proxy, délégation opérateur) — puis annotate-merge")
        finally:
            await engine.dispose()

    asyncio.run(run())


@app.command()
def repair_eval(
    work_id: Annotated[str, typer.Argument(help="ID de l'œuvre traduite")],
    sample_size: Annotated[
        int, typer.Option("--sample-size", help="Taille de l'échantillon (défaut : 50)")
    ] = repair_eval_mod.DEFAULT_SAMPLE_SIZE,
    judge_model: Annotated[
        str, typer.Option(help="Modèle du juge de référence (E.17.4 quater)")
    ] = repair_eval_mod.DEFAULT_JUDGE_MODEL,
    output_dir: Annotated[
        Path | None, typer.Option(help="Dossier du rapport (défaut : artifacts/eval)")
    ] = None,
    concurrency: Annotated[int, typer.Option(help="Segments évalués en parallèle")] = 4,
) -> None:
    """Stage 1: "targeted repair" vs "re-translation" evaluation (operator, 29/10).

    Evaluation project, not a pipeline patch (E.17.4 bis): 50 published
    segments (culture-dense passages + passages judged difficult, trivial
    ones excluded), both routes executed through the real pipeline, scored by the
    reference judge `anthropic/claude-sonnet-5.5` on the `judge.md` grid, minimal
    hypothesis tests H1-H4 (fail on major; `minor+` in a comparative column), quantified arbitration. The
    routing constants are not touched; `judge.md` is not edited without an
    operator decision (E.17.4 ter).
    """
    if not WORK_ID_PATTERN.match(work_id):
        raise typer.BadParameter("identifiant d'œuvre invalide (1–32 car. [A-Za-z0-9_-])")
    from factory.evaluation import repair_eval as stage1
    from factory.llm.roles import ModelsConfig, RoleConfig

    async def run() -> None:
        settings = get_settings()
        engine = make_engine(settings)
        await ensure_schema(engine)
        sessions = make_session_factory(engine)
        try:
            async with session_scope(sessions) as session:
                db_models = await effective_models(session)
            roles = dict(db_models.roles)
            roles["annotator"] = RoleConfig(
                model=judge_model,
                thinking=True,
                reasoning_effort=proxy_annotation.DEFAULT_PROXY_EFFORT,
                output_mode="auto",
            )
            models = ModelsConfig(version=db_models.version, roles=roles)
            gateway = build_gateway(
                settings, models, sessions, run_id=f"repair-eval-{work_id}"
            )
            report = await stage1.run_stage1(
                gateway,
                sessions,
                work_id=work_id,
                settings=settings,
                models=models,
                judge_model=judge_model,
                sample_size=sample_size,
                concurrency=concurrency,
            )
            out = output_dir if output_dir is not None else settings.artifacts_dir / "eval"
            json_path, md_path = stage1.write_report(report, out)
            per_route = report.arbitration.get("per_route", {})
            typer.echo(f"rapport : {md_path} (données : {json_path})")
            for route, stats in per_route.items():
                typer.echo(
                    f"  {route} : {stats['rejected']}/{stats['n']} rejetée(s) "
                    f"(taux {stats['rejection_rate']}, gravité moy. {stats['mean_severity']})"
                )
            typer.echo(
                f"arbitrage final : {report.arbitration.get('recommendation', '')}"
            )
            if report.arbitration.get("note"):
                typer.echo(f"note : {report.arbitration['note']}")
        finally:
            await engine.dispose()

    asyncio.run(run())


def _parse_chapter_indices(spec: str) -> set[int]:
    out: set[int] = set()
    try:
        for part in spec.split(","):
            part = part.strip()
            if not part:
                continue
            if "-" in part:
                lo, hi = part.split("-", 1)
                out.update(range(int(lo), int(hi) + 1))
            else:
                out.add(int(part))
    except ValueError:
        raise typer.BadParameter(f"indices de chapitres illisibles : {spec!r}") from None
    return out


@app.command()
def rejudge(
    work_id: Annotated[str, typer.Argument(help="ID de l'œuvre (fenêtres publiées)")],
    chapters: Annotated[
        str | None,
        typer.Option(help="Limiter aux chapitres (ex : 1-5 ou 3,7 ; défaut : tous)"),
    ] = None,
) -> None:
    """Re-judges the published windows with the current `judge` role (D-J1).

    Replaces the QA pair of each window (one pair per window, BF-10) without
    **ever** touching the published translations: no repair, no
    re-translation -- advisory verdict (W9). Used for a judge change (capacity
    guard B-8) and for re-judging after an evolution of `judge.md` (content
    fingerprint in the keys). B-7 scene replayed from the idempotence cache.
    """
    if not WORK_ID_PATTERN.match(work_id):
        raise typer.BadParameter("identifiant d'œuvre invalide (1–32 car. [A-Za-z0-9_-])")
    chapter_indices = _parse_chapter_indices(chapters) if chapters else None

    async def run() -> None:
        settings = get_settings()
        engine = make_engine(settings)
        await ensure_schema(engine)
        sessions = make_session_factory(engine)
        try:
            async with session_scope(sessions) as session:
                work = await persist.load_work(session, work_id)
                if work is None:
                    raise typer.BadParameter(f"œuvre inconnue : {work_id}")
                models = await effective_models(session)
            gateway = build_gateway(settings, models, sessions, run_id=f"rejudge-{work_id}")
            async with session_scope(sessions) as session:
                counts = await translation_pipeline.rejudge_windows(
                    session,
                    sessions,
                    work,
                    gateway,
                    settings,
                    models,
                    chapter_indices=chapter_indices,
                )
            typer.echo(
                f"fenêtres re-jugées : {counts['windows']} "
                f"(ignorées : {counts['skipped']}, passes de juge : {counts['judge_calls']})"
            )
        finally:
            await engine.dispose()

    asyncio.run(run())


@app.command()
def translator_ab(
    work_id: Annotated[str, typer.Argument(help="ID de l'œuvre")],
    model: Annotated[
        str, typer.Argument(help="Modèle traducteur candidat (ex. google/gemini-3.1-pro-preview)")
    ],
    games: Annotated[
        list[Path], typer.Argument(help="Jeux annotés JSONL (lignes du jeu, étiquettes publiées)")
    ],
    chapters: Annotated[
        str | None,
        typer.Option(help="Limiter aux chapitres (ex : 1-3 ; défaut : tous ceux du jeu)"),
    ] = None,
    prompt: Annotated[
        Path | None,
        typer.Option(
            help="Variante de prompt hors prompts/{version}/ (jeton "
            "__TRANSLATE_CONSTRAINTS__ obligatoire), journalisée lab:<fichier>"
        ),
    ] = None,
    thinking: Annotated[
        bool | None,
        typer.Option(
            "--thinking/--no-thinking",
            help="Bascule la pensée du candidat (défaut : réglage du rôle) — "
            "le spec change, les clés d'idempotence des configs sont distinctes",
        ),
    ] = None,
    label: Annotated[
        str | None,
        typer.Option(
            help="Étiquette de config : run_id=ab-<label> (coût par config) et "
            "rapport translator-ab-<œuvre>-<label>.json — un label = une config, jamais réutilisé"
        ),
    ] = None,
    judge_score: Annotated[
        bool,
        typer.Option(
            "--judge-score",
            help="Note en plus les traductions publiée et candidat 0-10 (rôle "
            "judge, aveugle, barème ancré) — indicateur exploratoire continu",
        ),
    ] = False,
) -> None:
    """Translator A/B bench: same source, two models, same proxy (D-P2).

    Re-translates the game segments with the candidate via the **real route**
    (no published row touched, dedicated keys `ab-...`), has them labeled by
    the proxy `claude-sonnet-5.5` (E.6 grid, blind like the game) and
    compares **per segment** to the published label: major bar (`repair`,
    the quality axis), E.6 rejection (saturating, informative), paired table,
    improvements/degradations, run cost per role. The `translator` role being
    the pivot (corpus invalidation), the switch is decided on this report --
    manual application afterwards.
    """
    if not WORK_ID_PATTERN.match(work_id):
        raise typer.BadParameter("identifiant d'œuvre invalide (1–32 car. [A-Za-z0-9_-])")
    if label is not None and not WORK_ID_PATTERN.match(label):
        raise typer.BadParameter("étiquette invalide (1–32 car. [A-Za-z0-9_-])")
    if prompt is not None and not prompt.is_file():
        raise typer.BadParameter(f"fichier de variante introuvable : {prompt}")
    chapter_indices = _parse_chapter_indices(chapters) if chapters else None
    from factory.evaluation import translator_ab as ab_mod
    from factory.llm.roles import ModelsConfig, RoleConfig

    async def run() -> None:
        settings = get_settings()
        engine = make_engine(settings)
        await ensure_schema(engine)
        sessions = make_session_factory(engine)
        try:
            game_rows = ab_mod.game_rows_from_jsonl([str(p) for p in games])
            async with session_scope(sessions) as session:
                work = await persist.load_work(session, work_id)
                if work is None:
                    raise typer.BadParameter(f"œuvre inconnue : {work_id}")
                models = await effective_models(session)
            translator_cfg = models.get("translator")
            models = ModelsConfig(
                version=models.version,
                roles={
                    **models.roles,
                    # D-M17: routing is per role -- the candidate **is** the
                    # translator role of this gateway (no silent switch).
                    "translator": ab_mod.candidate_translator_config(
                        translator_cfg, model, thinking
                    ),
                    "annotator": RoleConfig(
                        model=ab_mod.ANNOTATOR_MODEL,
                        thinking=True,
                        reasoning_effort=proxy_annotation.DEFAULT_PROXY_EFFORT,
                        output_mode="auto",
                    ),
                },
            )
            ab_run_id = f"ab-{label}" if label is not None else f"ab-{work_id}"
            gateway = build_gateway(settings, models, sessions, run_id=ab_run_id)
            async with session_scope(sessions) as session:
                report = await ab_mod.run_translator_ab(
                    session,
                    sessions,
                    work,
                    gateway,
                    settings,
                    models,
                    translator_model=model,
                    game_rows=game_rows,
                    chapter_indices=chapter_indices,
                    prompt_file=prompt,
                    label=label,
                    with_judge_score=judge_score,
                )
            data = report.as_dict()
            typer.echo(f"segments appariés : {report.n} ({model})")
            typer.echo(
                f"majeurs publiée : {report.published_majors} "
                f"({data['published_major_rate']:.2%}) — "
                f"majeurs candidat : {report.candidate_majors} "
                f"({data['candidate_major_rate']:.2%})"
            )
            typer.echo(
                f"refus E.6 publiée : {report.published_rejected} "
                f"({data['published_rejection_rate']:.2%}) — "
                f"refus E.6 candidat : {report.candidate_rejected} "
                f"({data['candidate_rejection_rate']:.2%})"
            )
            typer.echo(
                f"majeurs — améliorations : {report.major_improved} — "
                f"dégradations : {report.major_degraded}"
            )
            typer.echo(
                f"refus E.6 — améliorations : {report.improved} — "
                f"dégradations : {report.degraded}"
            )
            if report.judge_n:
                typer.echo(
                    f"note juge 0-10 ({report.judge_n} paires) : "
                    f"publiée {report.judge_published_mean:.2f} — "
                    f"candidat {report.judge_candidate_mean:.2f} "
                    f"(Δ {report.judge_delta_mean:+.2f}) — "
                    f"victoires/défaites/égalités : "
                    f"{report.judge_wins}/{report.judge_losses}/{report.judge_ties}"
                )
            for role, u in sorted(report.usage.items()):
                typer.echo(
                    f"usage[{role}] : {u['calls']} appel(s) — in {u['input_tokens']} — "
                    f"out {u['output_tokens']} — raisonnement {u['reasoning_tokens']} — "
                    f"USD {u['cost_usd']:.6f}"
                )
            out = settings.artifacts_dir / "eval" / (
                f"translator-ab-{work_id}-{label}.json"
                if label is not None
                else f"translator-ab-{work_id}.json"
            )
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            typer.echo(f"rapport : {out}")
        finally:
            await engine.dispose()

    asyncio.run(run())


@app.command()
def chapter_ab(
    work_id: Annotated[str, typer.Argument(help="ID de l'œuvre")],
    model: Annotated[
        str, typer.Argument(help="Modèle traducteur candidat (ex. xiaomi/mimo-v2.6-pro)")
    ],
    games: Annotated[
        list[Path], typer.Argument(help="Jeux annotés JSONL (lignes du jeu)")
    ],
    prompt: Annotated[
        Path,
        typer.Option(
            help="Prompt de la route chapitre (contrat de sortie libre, jeton "
            "__TRANSLATE_CONSTRAINTS__ obligatoire) — ex. prompts/lab/chapter-v5.md"
        ),
    ],
    chapters: Annotated[
        str | None,
        typer.Option(help="Limiter aux chapitres (ex : 1-3 ; défaut : ceux du jeu)"),
    ] = None,
    thinking: Annotated[
        bool | None,
        typer.Option(
            "--thinking/--no-thinking",
            help="Bascule la pensée du candidat (défaut : réglage du rôle)",
        ),
    ] = None,
    label: Annotated[
        str | None,
        typer.Option(help="Étiquette de config : run_id=chab-<label>, rapport dédié"),
    ] = None,
    judge_score: Annotated[
        bool,
        typer.Option(
            "--judge-score",
            help="Note 0-10 du juge (aveugle) sur les paires fondues/extraites",
        ),
    ] = False,
) -> None:
    """Full-chapter bench: the chapter is translated at once, as free text.

    The segmented route (`translator-ab` command) imposes one segment at a time;
    here the model receives the continuous chapter and returns a continuous translation, whose
    per-segment translations are **extracted** by monotone alignment with
    m-n transitions: 2-1 / 1-2 merges detected, source side merged to
    keep 1-1 pairs. Paired comparison with the published translations
    merged (proxy E.6 + judge 0-10, blind); alignment quality (transition
    types) is reported **separately** from translation quality.
    """
    if not WORK_ID_PATTERN.match(work_id):
        raise typer.BadParameter("identifiant d'œuvre invalide (1–32 car. [A-Za-z0-9_-])")
    if label is not None and not WORK_ID_PATTERN.match(label):
        raise typer.BadParameter("étiquette invalide (1–32 car. [A-Za-z0-9_-])")
    if not prompt.is_file():
        raise typer.BadParameter(f"fichier de prompt introuvable : {prompt}")
    chapter_indices = _parse_chapter_indices(chapters) if chapters else None

    from factory.evaluation import translator_ab as ab_mod
    from factory.llm.roles import ModelsConfig, RoleConfig

    async def run() -> None:
        settings = get_settings()
        configure_logging(settings.log_level)
        engine = make_engine(settings)
        await ensure_schema(engine)
        sessions = make_session_factory(engine)
        try:
            game_rows = ab_mod.game_rows_from_jsonl([str(p) for p in games])
            async with session_scope(sessions) as session:
                work = await persist.load_work(session, work_id)
                if work is None:
                    raise typer.BadParameter(f"œuvre inconnue : {work_id}")
                models = await effective_models(session)
            translator_cfg = models.get("translator")
            models = ModelsConfig(
                version=models.version,
                roles={
                    **models.roles,
                    # D-M17: the candidate **is** the translator role of the gateway.
                    "translator": ab_mod.candidate_translator_config(
                        translator_cfg, model, thinking
                    ),
                    "annotator": RoleConfig(
                        model=ab_mod.ANNOTATOR_MODEL,
                        thinking=True,
                        reasoning_effort=proxy_annotation.DEFAULT_PROXY_EFFORT,
                        output_mode="auto",
                    ),
                },
            )
            chab_run_id = f"chab-{label}" if label is not None else f"chab-{work_id}"
            # json_mode=False: free translation comes out as **text** -- the
            # gateway `response_format: json_object` fallback would constrain
            # the model into JSON and collapse it into a degenerate dictionary.
            gateway = build_gateway(
                settings, models, sessions, run_id=chab_run_id, json_mode=False
            )
            async with session_scope(sessions) as session:
                report = await chab_mod.run_chapter_ab(
                    session,
                    sessions,
                    work,
                    gateway,
                    settings,
                    models,
                    translator_model=model,
                    game_rows=game_rows,
                    chapter_indices=chapter_indices,
                    prompt_file=prompt,
                    label=label,
                    with_judge_score=judge_score,
                )
            data = report.as_dict()
            typer.echo(f"groupes appariés : {report.n} ({model})")
            typer.echo(
                f"alignement (tous groupes) : {dict(sorted(report.alignment_kinds.items()))}"
            )
            typer.echo(
                f"alignement (groupes du jeu) : "
                f"{dict(sorted(report.alignment_kinds_game.items()))}"
            )
            for err in report.chapter_errors:
                typer.echo(f"alerte : {err}")
            typer.echo(
                f"majeurs publiée : {report.published_majors} "
                f"({data['published_major_rate']:.2%}) — "
                f"majeurs candidat : {report.candidate_majors} "
                f"({data['candidate_major_rate']:.2%})"
            )
            typer.echo(
                f"refus E.6 publiée : {report.published_rejected} "
                f"({data['published_rejection_rate']:.2%}) — "
                f"refus E.6 candidat : {report.candidate_rejected} "
                f"({data['candidate_rejection_rate']:.2%})"
            )
            typer.echo(
                f"majeurs — améliorations : {report.major_improved} — "
                f"dégradations : {report.major_degraded}"
            )
            if report.judge_n:
                typer.echo(
                    f"note juge 0-10 ({report.judge_n} paires) : "
                    f"publiée {report.judge_published_mean:.2f} — "
                    f"candidat {report.judge_candidate_mean:.2f} "
                    f"(Δ {report.judge_delta_mean:+.2f}) — "
                    f"victoires/défaites/égalités : "
                    f"{report.judge_wins}/{report.judge_losses}/{report.judge_ties}"
                )
            for role, u in sorted(report.usage.items()):
                typer.echo(
                    f"usage[{role}] : {u['calls']} appel(s) — in {u['input_tokens']} — "
                    f"out {u['output_tokens']} — raisonnement {u['reasoning_tokens']} — "
                    f"USD {u['cost_usd']:.6f}"
                )
            out = settings.artifacts_dir / "eval" / (
                f"chapter-ab-{work_id}-{label}.json"
                if label is not None
                else f"chapter-ab-{work_id}.json"
            )
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            typer.echo(f"rapport : {out}")
        finally:
            await engine.dispose()

    asyncio.run(run())


probe_app = typer.Typer(
    help=(
        "Sondes de mesure (V-10a) : 0 LLM, rapport JSON uniforme. "
        "Un rapport deja present (meme oeuvre, meme jour UTC) n'est jamais "
        "ecrase sans --force."
    )
)
app.add_typer(probe_app, name="probe")


def _probe_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise typer.BadParameter(f"fichier JSON illisible : {path} ({exc})") from exc


def _probe_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    try:
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise typer.BadParameter(f"ligne JSONL non objet dans {path}")
                rows.append(row)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise typer.BadParameter(f"fichier JSONL illisible : {path} ({exc})") from exc
    return rows


def _probe_field(row: dict[str, Any], key: str) -> Any:
    if key not in row:
        raise typer.BadParameter(f"champ obligatoire absent : {key!r}")
    return row[key]


def _probe_as_int(value: Any, label: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise typer.BadParameter(f"{label} : entier attendu ({value!r})") from exc


def _probe_int(row: dict[str, Any], key: str) -> int:
    return _probe_as_int(_probe_field(row, key), key)


def _probe_as_float(value: Any, label: str) -> float:
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise typer.BadParameter(f"{label} : nombre attendu ({value!r})") from exc


def _probe_float(row: dict[str, Any], key: str) -> float:
    return _probe_as_float(_probe_field(row, key), key)


def _probe_bible(path: Path) -> Any:
    from pydantic import ValidationError

    from factory.models.bible import Bible

    try:
        return Bible.model_validate(_probe_json(path))
    except ValidationError as exc:
        raise typer.BadParameter(f"bible invalide : {path}") from exc


def _probe_segment(value: Any) -> Any:
    from pydantic import ValidationError

    from factory.models.ir import Segment

    try:
        return Segment.model_validate(value)
    except ValidationError as exc:
        raise typer.BadParameter("segment invalide dans le JSON de fenetres") from exc


def _probe_issue_key(key: Any) -> tuple[str, str, str]:
    if not isinstance(key, (list, tuple)) or len(key) != 3:
        raise typer.BadParameter(
            "cle de defaut attendue : (document, categorie, explication)"
        )
    return (str(key[0]), str(key[1]), str(key[2]))


def _probe_mention(form: str) -> Any:
    from factory.models.bible import EntityType
    from factory.prepass import reduce

    return reduce._Mention(
        form=form, type=EntityType.CHARACTER, chapter=1, role="mention"
    )


def _probe_output(
    result: probes.ProbeResult,
    *,
    work: str,
    parameters: dict[str, Any],
    artifacts_dir: Path | None,
    force: bool = False,
) -> Path:
    if not WORK_ID_PATTERN.match(work):
        raise typer.BadParameter("identifiant d'oeuvre invalide (1-32 car. [A-Za-z0-9_-])")
    stamp = probe_report.utc_timestamp()
    report = probe_report.build_report(
        result, work=work, parameters=parameters, timestamp=stamp
    )
    base = artifacts_dir if artifacts_dir is not None else get_settings().artifacts_dir
    path = probe_report.report_path(base, work, stamp)
    try:
        probe_report.write_report(report, path, force=force)
    except probe_report.ProbeReportExistsError as exc:
        raise typer.BadParameter(str(exc)) from exc
    except OSError as exc:
        raise typer.BadParameter(f"rapport non ecrit : {path} ({exc})") from exc
    typer.echo(f"sonde : {result.name} - verdict {result.verdict} - n={result.n}")
    typer.echo(f"rapport : {path}")
    return path


@probe_app.command("variant-cap")
def probe_variant_cap_cmd(
    groups_file: Annotated[
        Path,
        typer.Argument(
            exists=True,
            help="JSON : objet {forme: occurrences} ou liste de {form, count}",
        ),
    ],
    work: Annotated[str, typer.Option(help="ID de l'oeuvre (dossier du rapport)")],
    min_len: Annotated[
        int, typer.Option(help="Longueur minimale des candidats (seuil du profil source)")
    ] = 4,
    artifacts_dir: Annotated[
        Path | None,
        typer.Option("--artifacts-dir", help="Racine des rapports (defaut : settings)"),
    ] = None,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Remplacer un rapport deja present (meme oeuvre, meme jour UTC)",
        ),
    ] = False,
) -> None:
    """Variant remainder outside the batch plan (D-3)."""
    data = _probe_json(groups_file)
    groups: dict[str, list[Any]] = {}

    def add(form: str, count: int) -> None:
        groups.setdefault(form, []).extend(_probe_mention(form) for _ in range(count))

    if isinstance(data, dict):
        for form, count in data.items():
            add(str(form), _probe_as_int(count, f"occurrences de {form!r}"))
    elif isinstance(data, list):
        for item in data:
            if isinstance(item, str):
                add(item, 1)
            elif isinstance(item, dict):
                add(
                    str(_probe_field(item, "form")),
                    _probe_as_int(item.get("count", 1), "count"),
                )
            else:
                raise typer.BadParameter("entree de groupe illisible")
    else:
        raise typer.BadParameter("JSON de groupes attendu : objet ou liste")
    result = probes.probe_variant_cap(groups, min_len=min_len)
    _probe_output(
        result,
        work=work,
        parameters={"min_len": min_len, "groups_file": str(groups_file)},
        artifacts_dir=artifacts_dir,
        force=force,
    )


@probe_app.command("hard-window-rate")
def probe_hard_window_rate_cmd(
    windows_file: Annotated[
        Path,
        typer.Argument(
            exists=True,
            help="JSON : liste de {chapter_index, segments:[{id,index,source_text,...}]}",
        ),
    ],
    bible_file: Annotated[Path, typer.Argument(exists=True, help="JSON de la bible")],
    work: Annotated[str, typer.Option(help="ID de l'oeuvre (dossier du rapport)")],
    threshold: Annotated[float, typer.Option(help="Seuil d'alerte")] = 0.5,
    artifacts_dir: Annotated[
        Path | None,
        typer.Option("--artifacts-dir", help="Racine des rapports (defaut : settings)"),
    ] = None,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Remplacer un rapport deja present (meme oeuvre, meme jour UTC)",
        ),
    ] = False,
) -> None:
    """Share of escalated windows, with the cause of the escalation (F-9)."""
    from factory.context.assembler import Window

    bible = _probe_bible(bible_file)
    raw = _probe_json(windows_file)
    if not isinstance(raw, list):
        raise typer.BadParameter("JSON de fenetres attendu : liste")
    windows: list[Window] = []
    for entry in raw:
        if not isinstance(entry, dict):
            raise typer.BadParameter("fenetre illisible")
        segments = tuple(
            _probe_segment(segment) for segment in _probe_field(entry, "segments")
        )
        windows.append(
            Window(
                work_id=str(entry.get("work_id", work)),
                chapter_index=_probe_int(entry, "chapter_index"),
                segments=segments,
            )
        )
    result = probes.probe_hard_window_rate(windows, bible, threshold=threshold)
    _probe_output(
        result,
        work=work,
        parameters={
            "threshold": threshold,
            "windows_file": str(windows_file),
            "bible_file": str(bible_file),
        },
        artifacts_dir=artifacts_dir,
        force=force,
    )


@probe_app.command("typography-delta")
def probe_typography_delta_cmd(
    records_file: Annotated[
        Path,
        typer.Argument(
            exists=True,
            help="JSONL : {segment_id, before, published}",
        ),
    ],
    language: Annotated[str, typer.Option(help="Langue cible de la typographie")],
    work: Annotated[str, typer.Option(help="ID de l'oeuvre (dossier du rapport)")],
    artifacts_dir: Annotated[
        Path | None,
        typer.Option("--artifacts-dir", help="Racine des rapports (defaut : settings)"),
    ] = None,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Remplacer un rapport deja present (meme oeuvre, meme jour UTC)",
        ),
    ] = False,
) -> None:
    """Share of segments whose published text differs from the computed typography."""
    records = [
        (
            str(_probe_field(row, "segment_id")),
            str(_probe_field(row, "before")),
            str(_probe_field(row, "published")),
        )
        for row in _probe_jsonl(records_file)
    ]
    result = probes.probe_typography_delta(records, language)
    _probe_output(
        result,
        work=work,
        parameters={"language": language, "records_file": str(records_file)},
        artifacts_dir=artifacts_dir,
        force=force,
    )


@probe_app.command("ratio-calibration")
def probe_ratio_calibration_cmd(
    parallel_file: Annotated[
        Path,
        typer.Argument(
            exists=True,
            help="JSONL de parallel_corpus.write_jsonl (source_chars, target_chars, langues)",
        ),
    ],
    work: Annotated[str, typer.Option(help="ID de l'oeuvre (dossier du rapport)")],
    threshold: Annotated[float, typer.Option(help="Seuil de faux positifs")] = 0.05,
    artifacts_dir: Annotated[
        Path | None,
        typer.Option("--artifacts-dir", help="Racine des rapports (defaut : settings)"),
    ] = None,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Remplacer un rapport deja present (meme oeuvre, meme jour UTC)",
        ),
    ] = False,
) -> None:
    """Calibration of ratio bounds on human translations (H5)."""
    try:
        records = probes.ratio_records_from_jsonl(parallel_file)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise typer.BadParameter(
            f"JSONL de ratio illisible : {parallel_file} ({exc})"
        ) from exc
    result = probes.probe_ratio_calibration(records, threshold=threshold)
    _probe_output(
        result,
        work=work,
        parameters={"threshold": threshold, "parallel_file": str(parallel_file)},
        artifacts_dir=artifacts_dir,
        force=force,
    )


@probe_app.command("alignment-coverage")
def probe_alignment_coverage_cmd(
    source: Annotated[
        Path,
        typer.Argument(exists=True, help="EPUB source (version de reference)"),
    ],
    target: Annotated[
        Path,
        typer.Argument(exists=True, help="EPUB cible (autre version ou traduction)"),
    ],
    work: Annotated[str, typer.Option(help="ID de l'oeuvre (dossier du rapport)")],
    target_language: Annotated[
        str | None,
        typer.Option(help="Langue cible si l'EPUB ne la declare pas"),
    ] = None,
    min_coverage: Annotated[
        float, typer.Option(help="Couverture minimale exigee (0-1)")
    ] = 1.0,
    max_merge: Annotated[
        int, typer.Option(help="Taille maximale d'un groupe m-n")
    ] = 2,
    artifacts_dir: Annotated[
        Path | None,
        typer.Option("--artifacts-dir", help="Racine des rapports (defaut : settings)"),
    ] = None,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Remplacer un rapport deja present (meme oeuvre, meme jour UTC)",
        ),
    ] = False,
) -> None:
    """Coverage of the paragraph aligner between two versions (V13, read-only)."""
    try:
        rows = parallel_corpus.parallel_chapter_texts(
            source, target, target_language=target_language
        )
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        raise typer.BadParameter(
            f"EPUB illisible : {source} / {target} ({exc})"
        ) from exc
    try:
        result = alignment_probe.probe_alignment(
            [(index, source_text, target_text) for index, source_text, target_text, _lang in rows],
            min_coverage=min_coverage,
            max_merge=max_merge,
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    _probe_output(
        result,
        work=work,
        parameters={
            "source": str(source),
            "target": str(target),
            "target_language": target_language,
            "min_coverage": min_coverage,
            "max_merge": max_merge,
        },
        artifacts_dir=artifacts_dir,
        force=force,
    )


@probe_app.command("ratio-bounds")
def probe_ratio_bounds_cmd(
    records_file: Annotated[
        Path,
        typer.Argument(
            exists=True,
            help="JSONL : {type, source_chars, target_chars, source_language, target_language}",
        ),
    ],
    work: Annotated[str, typer.Option(help="ID de l'oeuvre (dossier du rapport)")],
    threshold: Annotated[float, typer.Option(help="Seuil de faux positifs")] = 0.05,
    margin: Annotated[float, typer.Option(help="Marge d'elargissement des bornes")] = 0.10,
    artifacts_dir: Annotated[
        Path | None,
        typer.Option("--artifacts-dir", help="Racine des rapports (defaut : settings)"),
    ] = None,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Remplacer un rapport deja present (meme oeuvre, meme jour UTC)",
        ),
    ] = False,
) -> None:
    """Proposed per-type ratio bounds on real translations (V-7)."""
    records = [
        (
            str(_probe_field(row, "type")),
            _probe_int(row, "source_chars"),
            _probe_int(row, "target_chars"),
            str(row.get("source_language", "")),
            str(row.get("target_language", "")),
        )
        for row in _probe_jsonl(records_file)
    ]
    result = probes.propose_ratio_bounds(records, threshold=threshold, margin=margin)
    _probe_output(
        result,
        work=work,
        parameters={
            "threshold": threshold,
            "margin": margin,
            "records_file": str(records_file),
        },
        artifacts_dir=artifacts_dir,
        force=force,
    )


@probe_app.command("names")
def probe_names_cmd(
    records_file: Annotated[
        Path,
        typer.Argument(exists=True, help="JSONL : {segment_id, source, target}"),
    ],
    bible_file: Annotated[Path, typer.Argument(exists=True, help="JSON de la bible")],
    work: Annotated[str, typer.Option(help="ID de l'oeuvre (dossier du rapport)")],
    source_language: Annotated[
        str | None, typer.Option(help="Langue source (politique de frontieres d'alias)")
    ] = None,
    target_language: Annotated[str, typer.Option(help="Langue cible")] = "fr",
    threshold: Annotated[float, typer.Option(help="Seuil de faux positifs")] = 0.05,
    artifacts_dir: Annotated[
        Path | None,
        typer.Option("--artifacts-dir", help="Racine des rapports (defaut : settings)"),
    ] = None,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Remplacer un rapport deja present (meme oeuvre, meme jour UTC)",
        ),
    ] = False,
) -> None:
    """FP/FN bench of the bible names check (J2-bis)."""
    from factory.context.alias_index import AliasIndex

    bible = _probe_bible(bible_file)
    aliases = [(entity.canonical_form, entity.id) for entity in bible.entities]
    aliases.extend((alias.alias_form, alias.entity_id) for alias in bible.aliases)
    index = AliasIndex(aliases, source_language=source_language)
    records = [
        (
            str(_probe_field(row, "segment_id")),
            str(_probe_field(row, "source")),
            str(_probe_field(row, "target")),
        )
        for row in _probe_jsonl(records_file)
    ]
    result = probes.probe_names(
        records,
        bible=bible,
        alias_index=index,
        target_language=target_language,
        threshold=threshold,
    )
    _probe_output(
        result,
        work=work,
        parameters={
            "threshold": threshold,
            "target_language": target_language,
            "source_language": source_language,
            "records_file": str(records_file),
            "bible_file": str(bible_file),
        },
        artifacts_dir=artifacts_dir,
        force=force,
    )


@probe_app.command("judge-severity")
def probe_judge_severity_cmd(
    records_file: Annotated[
        Path,
        typer.Argument(
            exists=True,
            help="JSONL : {segment_id, human_bad, judge_bad}",
        ),
    ],
    work: Annotated[str, typer.Option(help="ID de l'oeuvre (dossier du rapport)")],
    artifacts_dir: Annotated[
        Path | None,
        typer.Option("--artifacts-dir", help="Racine des rapports (defaut : settings)"),
    ] = None,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Remplacer un rapport deja present (meme oeuvre, meme jour UTC)",
        ),
    ] = False,
) -> None:
    """Judge severity: recall on human rejections and precision (J2-bis)."""
    records = [
        (
            str(_probe_field(row, "segment_id")),
            bool(_probe_field(row, "human_bad")),
            bool(_probe_field(row, "judge_bad")),
        )
        for row in _probe_jsonl(records_file)
    ]
    result = probes.probe_judge_severity(records)
    _probe_output(
        result,
        work=work,
        parameters={"records_file": str(records_file)},
        artifacts_dir=artifacts_dir,
        force=force,
    )


@probe_app.command("copy-of-source")
def probe_copy_of_source_cmd(
    records_file: Annotated[
        Path,
        typer.Argument(exists=True, help="JSONL : {source, target, target_language}"),
    ],
    work: Annotated[str, typer.Option(help="ID de l'oeuvre (dossier du rapport)")],
    threshold: Annotated[float, typer.Option(help="Seuil de faux positifs")] = 0.05,
    copy_ratio: Annotated[
        int, typer.Option(help="Ratio de copie (echelle rapidfuzz)")
    ] = 90,
    lingua_min_confidence: Annotated[
        float, typer.Option(help="Confiance minimale du detecteur de langue")
    ] = 0.5,
    artifacts_dir: Annotated[
        Path | None,
        typer.Option("--artifacts-dir", help="Racine des rapports (defaut : settings)"),
    ] = None,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Remplacer un rapport deja present (meme oeuvre, meme jour UTC)",
        ),
    ] = False,
) -> None:
    """FP/FN bench of copy_of_source, target_script, target_language_id (V-13)."""
    records = [
        (
            str(_probe_field(row, "source")),
            str(_probe_field(row, "target")),
            str(_probe_field(row, "target_language")),
        )
        for row in _probe_jsonl(records_file)
    ]
    result = probes.probe_copy_of_source(
        records,
        threshold=threshold,
        copy_ratio=copy_ratio,
        lingua_min_confidence=lingua_min_confidence,
    )
    _probe_output(
        result,
        work=work,
        parameters={
            "threshold": threshold,
            "copy_ratio": copy_ratio,
            "lingua_min_confidence": lingua_min_confidence,
            "records_file": str(records_file),
        },
        artifacts_dir=artifacts_dir,
        force=force,
    )


@probe_app.command("judge-agreement")
def probe_judge_agreement_cmd(
    records_file: Annotated[
        Path,
        typer.Argument(
            exists=True,
            help="JSON : liste de fenetres, chaque fenetre = liste de passes "
            "(cle (document, categorie, explication) ou null)",
        ),
    ],
    work: Annotated[str, typer.Option(help="ID de l'oeuvre (dossier du rapport)")],
    artifacts_dir: Annotated[
        Path | None,
        typer.Option("--artifacts-dir", help="Racine des rapports (defaut : settings)"),
    ] = None,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Remplacer un rapport deja present (meme oeuvre, meme jour UTC)",
        ),
    ] = False,
) -> None:
    """Judge inter-pass disagreement (V-8, H9), informative measure."""
    raw = _probe_json(records_file)
    if not isinstance(raw, list):
        raise typer.BadParameter("JSON attendu : liste de fenetres")
    windows: list[tuple[tuple[tuple[str, str, str], ...] | None, ...]] = []
    for window in raw:
        if not isinstance(window, list):
            raise typer.BadParameter("fenetre illisible : liste de passes attendue")
        passes: list[tuple[tuple[str, str, str], ...] | None] = []
        for vote in window:
            if vote is None:
                passes.append(None)
                continue
            if not isinstance(vote, list):
                raise typer.BadParameter("passe illisible : liste de cles attendue")
            passes.append(tuple(_probe_issue_key(key) for key in vote))
        windows.append(tuple(passes))
    result = probes.probe_judge_agreement(windows)
    _probe_output(
        result,
        work=work,
        parameters={"records_file": str(records_file)},
        artifacts_dir=artifacts_dir,
        force=force,
    )


@probe_app.command("credits")
def probe_credits_cmd(
    chapters_file: Annotated[
        Path,
        typer.Argument(exists=True, help="JSONL : {chapter_id, text}"),
    ],
    expected_file: Annotated[
        Path,
        typer.Argument(exists=True, help="JSONL : {chapter_id, line} (paratexte attendu)"),
    ],
    work: Annotated[str, typer.Option(help="ID de l'oeuvre (dossier du rapport)")],
    language: Annotated[str, typer.Option(help="Langue du corpus")],
    repeat_ratio: Annotated[
        float, typer.Option(help="Ratio de repetition du repli structurel")
    ] = 0.8,
    artifacts_dir: Annotated[
        Path | None,
        typer.Option("--artifacts-dir", help="Racine des rapports (defaut : settings)"),
    ] = None,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Remplacer un rapport deja present (meme oeuvre, meme jour UTC)",
        ),
    ] = False,
) -> None:
    """FP/FN bench of translator/editor credit detection (V-14)."""
    chapters = [
        (str(_probe_field(row, "chapter_id")), str(_probe_field(row, "text")))
        for row in _probe_jsonl(chapters_file)
    ]
    expected = [
        (str(_probe_field(row, "chapter_id")), str(_probe_field(row, "line")))
        for row in _probe_jsonl(expected_file)
    ]
    result = probes.probe_credits(
        chapters, expected, language=language, repeat_ratio=repeat_ratio
    )
    _probe_output(
        result,
        work=work,
        parameters={
            "language": language,
            "repeat_ratio": repeat_ratio,
            "chapters_file": str(chapters_file),
            "expected_file": str(expected_file),
        },
        artifacts_dir=artifacts_dir,
        force=force,
    )


@probe_app.command("judge-length-bias")
def probe_judge_length_bias_cmd(
    work: Annotated[str, typer.Option(help="ID de l'oeuvre (dossier du rapport)")],
    records_file: Annotated[
        Path | None,
        typer.Argument(
            exists=True,
            help="JSONL : {item_id, source_chars, target_chars, score, criterion} "
            "(optionnel avec --stub)",
        ),
    ] = None,
    stub: Annotated[
        str | None,
        typer.Option(
            "--stub", help="Mode synthetique sans reseau : biased | neutral"
        ),
    ] = None,
    threshold: Annotated[
        float, typer.Option(help="Seuil de p-value (0.05 pre-enregistre)")
    ] = 0.05,
    max_items: Annotated[
        int,
        typer.Option(
            "--max-items",
            help="Borne du nombre d'elements mesures (les suivants sont ignores)",
        ),
    ] = 200,
    artifacts_dir: Annotated[
        Path | None,
        typer.Option("--artifacts-dir", help="Racine des rapports (defaut : settings)"),
    ] = None,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Remplacer un rapport deja present (meme oeuvre, meme jour UTC)",
        ),
    ] = False,
) -> None:
    """Association between judge score and relative length (V-9, H8)."""
    if stub is not None and stub not in ("biased", "neutral"):
        raise typer.BadParameter("--stub attendu : biased ou neutral")
    if stub is not None and records_file is not None:
        raise typer.BadParameter("records_file et --stub sont exclusifs")
    if stub is None and records_file is None:
        raise typer.BadParameter("fournir records_file ou --stub")
    if max_items <= 0:
        raise typer.BadParameter("--max-items doit etre strictement positif")
    if stub == "biased":
        items = probes.synthetic_length_bias_items(mode="biased", count=max_items)
        source = "stub:biased"
    elif stub == "neutral":
        items = probes.synthetic_length_bias_items(mode="neutral", count=max_items)
        source = "stub:neutral"
    else:
        assert records_file is not None
        items = [
            probes.ScoredItem(
                item_id=str(_probe_field(row, "item_id")),
                source_chars=_probe_int(row, "source_chars"),
                target_chars=_probe_int(row, "target_chars"),
                score=_probe_float(row, "score"),
                criterion=str(row.get("criterion", "overall")),
            )
            for row in _probe_jsonl(records_file)
        ]
        source = str(records_file)
    result = probes.probe_judge_length_bias(items[:max_items], threshold=threshold)
    _probe_output(
        result,
        work=work,
        parameters={
            "threshold": threshold,
            "max_items": max_items,
            "stub": stub,
            "source": source,
        },
        artifacts_dir=artifacts_dir,
        force=force,
    )


@app.command()
def worker() -> None:
    """Starts the Temporal worker (M3): polls the task queue, runs the activities."""
    from factory.temporal.app import run_worker

    configure_logging(get_settings().log_level)
    asyncio.run(run_worker())


@app.command()
def migrate() -> None:
    """Brings the schema up to date (idempotent): Alembic on PostgreSQL, create_all in dev SQLite.

    Equivalent of `alembic upgrade head` with the `FACTORY_DB_URL` URL; the
    `web` and `worker` services do the same at startup.
    """
    settings = get_settings()
    configure_logging(settings.log_level)
    engine = make_engine(settings)
    if engine.url.get_backend_name() == "sqlite":
        asyncio.run(ensure_schema(engine))
        typer.echo("base SQLite (dev) : schéma à jour (create_all)")
    else:
        upgrade_schema_sync(settings)
        typer.echo("schéma à jour")


@app.command()
def web(
    host: Annotated[str, typer.Option(help="Interface d'écoute")] = "127.0.0.1",
    port: Annotated[int, typer.Option(help="Port d'écoute")] = 8000,
    static: Annotated[
        bool,
        typer.Option(help="Servir les assets statiques du front (webui/dist) en plus de l'API"),
    ] = True,
) -> None:
    """Serves the webui (W1): FastAPI API + static assets (behind a reverse proxy in prod)."""
    import uvicorn

    from factory.orchestration.manager import JobManager
    from factory.orchestration.temporal import RealTemporalBridge
    from factory.web.app import create_app

    # Configuring early from `.env` makes the bootstrap logs visible
    # (PostgreSQL migrations); the effective level (database) is reapplied after
    # resolution.
    base = get_settings()
    configure_logging(base.log_level)
    # The effective settings (database before `.env`, D-M23) resolve the pool and
    # the session/arc values; the bootstrap already prepared the schema.
    settings = asyncio.run(resolve_effective_settings(base))
    configure_logging(settings.log_level)
    engine = make_engine(settings)
    sessions = make_session_factory(engine)
    static_dir = Path("webui/dist") if static else None
    manager = JobManager(
        sessions,
        settings=settings,
        temporal=RealTemporalBridge(
            settings.temporal_address, sessions, arc_concurrency=settings.arc_concurrency
        ),
    )
    web_app = create_app(
        sessions,
        cookie_secure=settings.web_cookie_secure,
        session_ttl_hours=settings.web_session_ttl_hours,
        static_dir=static_dir,
        orchestrator=manager,
    )
    typer.echo(f"webui : http://{host}:{port}")
    # `log_config=None`: uvicorn lets the root (stdout) manage its logs.
    uvicorn.run(web_app, host=host, port=port, log_config=None)


@app.command()
def web_user(
    username: Annotated[str, typer.Argument(help="Nom d'utilisateur")],
    password: Annotated[
        str | None, typer.Option(help="Mot de passe (à changer si fourni)")
    ] = None,
    role: Annotated[
        str, typer.Option(help="Rôle : admin | editor | reader")
    ] = "reader",
    deactivate: Annotated[
        bool, typer.Option(help="Désactiver le compte au lieu de le créer/mettre à jour")
    ] = False,
) -> None:
    """Role seeds and migration (W5): creates or updates a webui account outside the UI.

    Idempotent: the existing account has its role and/or password adjusted;
    any password reset revokes the open sessions.
    """
    from sqlalchemy import delete, select

    from factory.db.orm import User as UserRow
    from factory.db.orm import UserSession as UserSessionRow
    from factory.web.security import hash_password

    if role not in ("admin", "editor", "reader"):
        typer.echo(f"rôle inconnu : {role}")
        raise typer.Exit(code=1)

    async def run() -> None:
        settings = get_settings()
        engine = make_engine(settings)
        await ensure_schema(engine)
        sessions = make_session_factory(engine)
        try:
            async with session_scope(sessions) as session:
                row = (
                    await session.execute(select(UserRow).where(UserRow.username == username))
                ).scalar_one_or_none()
                if row is None:
                    if password is None:
                        typer.echo(f"compte absent et aucun mot de passe fourni : {username}")
                        raise typer.Exit(code=1)
                    row = UserRow(
                        username=username,
                        password_hash=hash_password(password),
                        role=role,
                        is_active=not deactivate,
                    )
                    session.add(row)
                    typer.echo(f"compte créé : {username} ({role})")
                else:
                    row.role = role
                    row.is_active = not deactivate
                    if password is not None:
                        row.password_hash = hash_password(password)
                        row.must_change_password = True
                        await session.execute(
                            delete(UserSessionRow).where(UserSessionRow.user_id == row.id)
                        )
                        typer.echo(f"compte mis à jour : {username} ({role}), sessions révoquées")
                    else:
                        typer.echo(f"compte mis à jour : {username} ({role})")
        finally:
            await engine.dispose()

    asyncio.run(run())


@app.command()
def version() -> None:
    typer.echo(__version__)


if __name__ == "__main__":
    app()
