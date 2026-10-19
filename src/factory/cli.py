"""CLI `translate-factory` : ingest | prepass | translate | audit | export | status | cost."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated

import typer
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory import __version__
from factory.config import get_settings
from factory.db import persist
from factory.db.engine import ensure_schema, make_engine, make_session_factory, session_scope
from factory.db.migrate import prepare_schema, upgrade_schema_sync
from factory.db.orm import LlmCall, Segment
from factory.db.orm import Work as WorkRow
from factory.evaluation import bench as bench_mod
from factory.ingestion import pipeline
from factory.ingestion.encoding import decode_text
from factory.ingestion.parser import parse_text
from factory.ingestion.suggest import build_candidate_payload, build_ruleset, suggest_chapter_rule
from factory.llm.factory import build_gateway
from factory.llm.gateway import LlmGateway
from factory.llm.roles import load_models
from factory.orchestration.stages import StageContext, run_prepass_stage, run_translate_stage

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
) -> None:
    """Ingeste une œuvre (M0) : parser, normalisation, nettoyage, segmentation, arcs."""

    target_lang = target_lang or get_settings().default_target_language

    async def run(session: AsyncSession) -> None:
        work, rep = await pipeline.ingest_file(
            session, path, work_id, source_lang, target_lang, chapter_regex
        )
        typer.echo(rep.summary())
        typer.echo(f"ingéré : {work.id} ({work.title})")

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
    """Propose une règle de titres de chapitre (regex) via un LLM rapide (E8 v1.1).

    Payload de candidats structuré → proposition du modèle → **validation
    mécanique** (grammaire autorisée, codes de rejet typés) → aperçu humain
    (coupures, candidats non couverts, trous, chapitres longs). La règle retenue
    se réutilise avec `ingest --chapter-regex` ; l'ingestion reste sans appel LLM.
    Un import automatisé n'applique jamais une règle suggérée fraîche.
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
            models = load_models(settings.models_file)
            gateway = build_gateway(settings, models, sessions, run_id="suggest-chapter-rules")
            async with session_scope(sessions) as session:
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
    """État de la base : œuvres, chapitres, segments."""

    async def run(session: AsyncSession) -> None:
        works = (await session.execute(select(WorkRow))).scalars().all()
        n_segments = (await session.execute(select(func.count(Segment.id)))).scalar_one()
        typer.echo(f"œuvres : {len(works)} · segments : {n_segments}")
        for w in works:
            typer.echo(f"  {w.id}  {w.title}  ({w.source_language}→{w.target_language})")

    asyncio.run(_with_db(run))


@app.command()
def cost() -> None:
    """Coût cumulé des appels LLM (M2+)."""

    async def run(session: AsyncSession) -> None:
        total = (
            await session.execute(select(func.coalesce(func.sum(LlmCall.cost_usd), 0.0)))
        ).scalar_one()
        n_calls = (await session.execute(select(func.count(LlmCall.id)))).scalar_one()
        typer.echo(f"appels LLM : {n_calls} · coût : {total:.4f} USD")

    asyncio.run(_with_db(run))


@app.command()
def prepass(
    work_id: Annotated[str, typer.Argument(help="ID de l'œuvre à pré-passer")],
    concurrency: Annotated[int, typer.Option(help="Concurrence du map")] = 4,
    chapters: Annotated[
        int | None,
        typer.Option(help="Limiter le pré-passe aux N premiers chapitres (pilote ; défaut : tous)"),
    ] = None,
) -> None:
    """Pré-passe (M1) : map → reduce → nomenclature → style → revue → gel bible v0.

    `--chapters N` restreint la bible aux N premiers chapitres (pilote) : le map, la
    résolution d'entités et la nomenclature ne couvrent que ce bloc, la bible gelée
    ne contient que les termes de ces chapitres.
    """

    async def run() -> None:
        settings = get_settings()
        engine = make_engine(settings)
        await ensure_schema(engine)
        sessions = make_session_factory(engine)
        try:
            models = load_models(settings.models_file)

            def gateway_factory(run_id: str) -> LlmGateway:
                return build_gateway(settings, models, sessions, run_id=run_id)

            summary = await run_prepass_stage(
                StageContext(
                    work_id=work_id,
                    params={"concurrency": concurrency, "chapters": chapters or 0},
                    session_factory=sessions,
                    settings=settings,
                    gateway_factory=gateway_factory,
                )
            )
            if chapters is not None and chapters > 0:
                typer.echo(f"pré-passe restreint : {chapters} chapitres (pilote)")
            typer.echo(
                f"bible v{summary['bible_version']} gelée : {summary['entity_count']} entités, "
                f"{summary['decision_count']} décisions, "
                f"{summary['collision_count']} collisions résiduelles"
            )
        except ValueError as exc:
            typer.echo(str(exc))
            raise typer.Exit(code=1) from exc
        finally:
            await engine.dispose()

    asyncio.run(run())


@app.command()
def translate(
    work_id: Annotated[str, typer.Argument(help="ID de l'œuvre à traduire")],
    temporal: Annotated[bool, typer.Option(help="Orchestrer via Temporal (M3)")] = False,
) -> None:
    """Traduction (M2/M3) : contexte → scène → traduction → QA → réparation.

    Par défaut : exécution directe (dev/test, sans Temporal). Avec `--temporal` :
    orchestration durable via le BookWorkflow (reprise, idempotence, budget).
    """
    if temporal:
        asyncio.run(_translate_temporal(work_id))
        return

    async def run() -> None:
        settings = get_settings()
        engine = make_engine(settings)
        await ensure_schema(engine)
        sessions = make_session_factory(engine)
        try:
            models = load_models(settings.models_file)

            def gateway_factory(run_id: str) -> LlmGateway:
                return build_gateway(settings, models, sessions, run_id=run_id)

            summary = await run_translate_stage(
                StageContext(
                    work_id=work_id,
                    params={},
                    session_factory=sessions,
                    settings=settings,
                    gateway_factory=gateway_factory,
                )
            )
            typer.echo(
                f"traduction : {summary['total_segments']} segments, "
                f"{summary['total_accepted']} acceptés, {summary['total_flagged']} flaggés, "
                f"{summary['total_repairs']} réparations"
            )
        except ValueError as exc:
            typer.echo(str(exc))
            raise typer.Exit(code=1) from exc
        finally:
            await engine.dispose()

    asyncio.run(run())


async def _translate_temporal(work_id: str) -> None:
    """Démarrage du BookWorkflow via Temporal (M3) : le worker exécute les activités."""
    from temporalio.client import Client

    from factory.temporal.app import TASK_QUEUE
    from factory.temporal.book_workflow import ArcInfo, BookWorkflow

    settings = get_settings()
    engine = make_engine(settings)
    await ensure_schema(engine)
    sessions = make_session_factory(engine)
    try:
        async with session_scope(sessions) as session:
            work = await persist.load_work(session, work_id)
            if work is None:
                typer.echo(f"œuvre introuvable : {work_id}")
                raise typer.Exit(code=1)
            arcs = [
                ArcInfo(
                    arc_id=f"{work_id}.a{arc.index:02d}",
                    arc_index=arc.index,
                    chapter_indices=[
                        c.index for c in work.chapters if arc.chapter_start <= c.index <= arc.chapter_end
                    ],
                )
                for arc in work.arcs
            ]
        client = await Client.connect(settings.temporal_address)
        handle = await client.start_workflow(
            BookWorkflow.run,
            args=[work_id, arcs, settings.arc_concurrency, False],
            id=f"book-{work_id}",
            task_queue=TASK_QUEUE,
        )
        typer.echo(f"workflow démarré : {handle.id} (task queue {TASK_QUEUE})")
        result = await handle.result()
        typer.echo(
            f"traduction : {result.total_segments} segments, "
            f"{result.total_accepted} acceptés, {result.total_flagged} flaggés, "
            f"{result.total_repairs} réparations"
        )
    finally:
        await engine.dispose()


@app.command()
def bench(
    work_id: Annotated[str, typer.Argument(help="ID de l'œuvre à tester")],
    sample_size: Annotated[int, typer.Option(help="Nombre de chapitres à tester")] = 10,
    witness: Annotated[
        bool, typer.Option(help="Œuvre témoin peu diffusée (protocole de contamination)")
    ] = False,
    probe_size: Annotated[int, typer.Option(help="Nombre de sondes de contamination")] = 5,
) -> None:
    """Banc d'essai (M2/C2.4) : échantillon stratifié + sondes + extrapolation."""

    async def run() -> None:
        settings = get_settings()
        engine = make_engine(settings)
        await ensure_schema(engine)
        sessions = make_session_factory(engine)
        try:
            async with session_scope(sessions) as session:
                models = load_models(settings.models_file)
                work = await persist.load_work(session, work_id)
                if work is None:
                    typer.echo(f"œuvre introuvable : {work_id}")
                    raise typer.Exit(code=1)
                gateway = build_gateway(settings, models, sessions, run_id=f"bench-{work_id}")
                result = await bench_mod.run_bench(
                    session, sessions, work, gateway, settings, models,
                    sample_size=sample_size, is_witness=witness, probe_size=probe_size,
                )
                typer.echo(result.summary())
        finally:
            await engine.dispose()

    asyncio.run(run())


@app.command()
def audit(
    work_id: Annotated[str, typer.Argument(help="ID de l'œuvre à auditer")],
    invalidate: Annotated[bool, typer.Option(help="Marquer stale + file de re-traduction")] = False,
) -> None:
    """Audit de cohérence (M4) : variantes de terme, entités sans décision, tu/vous."""

    async def run() -> None:
        settings = get_settings()
        engine = make_engine(settings)
        await ensure_schema(engine)
        sessions = make_session_factory(engine)
        try:
            async with session_scope(sessions) as session:
                from factory.audit.arc_audit import audit_work
                from factory.context.alias_index import AliasIndex

                models = load_models(settings.models_file)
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
) -> None:
    """Export (M5) : reconstruction EPUB + JSONL bilingue depuis l'IR."""

    async def run() -> None:
        settings = get_settings()
        engine = make_engine(settings)
        await ensure_schema(engine)
        sessions = make_session_factory(engine)
        try:
            async with session_scope(sessions) as session:
                from factory.export.epub import build_epub

                out = output if output is not None else settings.artifacts_dir / "export"
                result = await build_epub(session, work_id, out, glossary=not no_glossary)
                typer.echo(
                    f"EPUB : {result.epub_path} "
                    f"({result.chapter_count} chapitres, {result.segment_count} segments)"
                )
                typer.echo(f"JSONL : {result.jsonl_path}")
        finally:
            await engine.dispose()

    asyncio.run(run())


@app.command()
def calibrate(
    annotations: Annotated[
        Path, typer.Argument(exists=True, help="Jeu annoté JSONL (≥ 30 segments)")
    ],
) -> None:
    """Calibration du juge (C2.1) : accord juge/humain + seuil de confiance suggéré.

    Le recalibrage est manuel : reportez le seuil suggéré dans
    `qa/routing.CONFIDENCE_THRESHOLD` (protocole dans `evaluation/calibration.py`).
    """
    from factory.evaluation import calibration

    data = calibration.load_annotations(annotations)
    threshold, report = calibration.suggest_confidence_threshold(data)
    typer.echo(calibration.format_report(report, threshold))


@app.command()
def worker() -> None:
    """Lance le worker Temporal (M3) : poll le task queue, exécute les activités."""
    from factory.temporal.app import run_worker

    asyncio.run(run_worker())


@app.command()
def migrate() -> None:
    """Met le schéma à jour (idempotent) : Alembic sur PostgreSQL, create_all en dev SQLite.

    Équivalent de `alembic upgrade head` avec l'URL de `FACTORY_DB_URL` ; les
    services `web` et `worker` font la même chose au démarrage.
    """
    settings = get_settings()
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
    """Sert la webui (W1) : API FastAPI + assets statiques (dérrière un reverse proxy en prod)."""
    import uvicorn

    from factory.orchestration.manager import JobManager
    from factory.orchestration.temporal import RealTemporalBridge
    from factory.web.app import create_app

    settings = get_settings()
    engine = make_engine(settings)
    # SQLite (dev) : create_all. PostgreSQL : Alembic — une base en retard est
    # mise à jour au démarrage (idempotent), plus jamais source de 500.
    asyncio.run(prepare_schema(engine, settings))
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
    uvicorn.run(web_app, host=host, port=port)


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
    """Seeds et migration de rôles (W5) : crée ou met à jour un compte webui hors UI.

    Idempotent : le compte existant voit son rôle et/ou son mot de passe ajustés ;
    toute réinitialisation de mot de passe révoque les sessions ouvertes.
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
