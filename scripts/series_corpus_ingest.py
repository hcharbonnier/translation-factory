"""Reproducible series corpus ingestion and prepass runner.

Creates a dedicated isolated SQLite database, ingests the seven EPUB volumes of
``example/series`` in sequel order, runs the prepass on all 20 chapters under a
hard call/USD cap, and prints bible-inheritance evidence.

The configured dev database (``FACTORY_DB_URL``) is never opened for writes.
A fresh isolated DB is used because the configured ``factory.db`` predates the
``llm_roles`` reasoning columns (migration 0030) and carries a 500-chapter
corpus. The LLM configuration (backend, models, roles) is imported read-only
from ``--pilot-db``; the API key is re-sealed from ``FACTORY_LLM_API_KEY`` with
``FACTORY_SECRET_KEY``. No secret is printed or committed.

Typical run (from the repository root, with the project environment):

    python scripts/series_corpus_ingest.py \
        --series-dir <local-repo>/example/series \
        --run-dir <local-repo>/AppData/Local/Temp/kilo/tf-series-ingest \
        --pilot-db <local-repo>/pilot.db \
        --max-calls 150 --max-usd 8 --fresh

Equivalent CLI commands (documented for audit):

    python -m factory.cli ingest volume-01-chapters-001-003.epub --work-id w001
    python -m factory.cli ingest volume-02-chapters-004-006.epub --work-id w002 \
        --relation sequel --of w001
    ...
    python -m factory.cli prepass w001
    python -m factory.cli inherit refresh w002

The script uses the same library entry points (``ingest_file``, ``run_prepass``,
``assemble_context``) as the CLI and the job manager. The cap is enforced by a
gateway wrapper that checks ``llm_calls`` before every logical call; concurrency
is 1 so the cap is not overshot by queued calls.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SERIES_DIR = Path(r"<local-repo>\example\series")
DEFAULT_PILOT_DB = Path(r"<local-repo>\pilot.db")
DEFAULT_RUN_DIR = Path(tempfile.gettempdir()) / "tf-series-ingest"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Ingest a series corpus and run the prepass in an isolated DB."
    )
    parser.add_argument(
        "--series-dir",
        type=Path,
        default=DEFAULT_SERIES_DIR,
        help="Directory containing manifest.json and the EPUB volumes.",
    )
    parser.add_argument(
        "--run-dir",
        type=Path,
        default=DEFAULT_RUN_DIR,
        help="Directory for the isolated DB, logs and evidence.",
    )
    parser.add_argument(
        "--pilot-db",
        type=Path,
        default=DEFAULT_PILOT_DB,
        help="Read-only DB providing the LLM backend/models/roles configuration.",
    )
    parser.add_argument("--max-calls", type=int, default=150, help="Hard LLM call cap.")
    parser.add_argument("--max-usd", type=float, default=8.0, help="Hard LLM USD cap.")
    parser.add_argument(
        "--fresh",
        action="store_true",
        help="Delete and recreate the isolated DB before running.",
    )
    parser.add_argument(
        "--skip-ingest",
        action="store_true",
        help="Reuse the works already present in the isolated DB.",
    )
    parser.add_argument(
        "--skip-prepass",
        action="store_true",
        help="Ingest only; do not run the prepass.",
    )
    parser.add_argument(
        "--no-evidence",
        action="store_true",
        help="Skip the final evidence dump.",
    )
    parser.add_argument(
        "--works",
        default="",
        help="Comma-separated work ids to prepass (default: every work in the DB).",
    )
    return parser.parse_args()


def _read_pilot_config(path: Path) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    if not path.is_file():
        raise SystemExit(f"pilot DB not found: {path}")
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        backend = conn.execute("select * from llm_backends where enabled=1 limit 1").fetchone()
        if backend is None:
            raise SystemExit(f"no enabled LLM backend in pilot DB: {path}")
        models = [dict(row) for row in conn.execute("select * from llm_models").fetchall()]
        roles = [dict(row) for row in conn.execute("select * from llm_roles").fetchall()]
        return dict(backend), models, roles
    finally:
        conn.close()


async def _seed_llm_config(
    sessions: Any,
    *,
    settings: Any,
    backend: dict[str, Any],
    models: list[dict[str, Any]],
    roles: list[dict[str, Any]],
    max_usd: float,
) -> None:
    from factory.llm import config_store as cs
    from factory.llm.roles import RoleConfigError

    if not settings.llm_api_key:
        raise SystemExit(
            "FACTORY_LLM_API_KEY is empty; the isolated DB cannot be seeded "
            "without the operator's API key"
        )
    async with sessions() as session:
        created = await cs.create_backend(
            session,
            name=backend["name"],
            provider=backend["provider"],
            base_url=settings.llm_base_url or backend["base_url"],
            protocol=backend["protocol"],
            api_key=settings.llm_api_key,
            timeout_s=float(backend["timeout_s"]),
            max_concurrency=int(backend["max_concurrency"]),
            enabled=bool(backend["enabled"]),
        )
        for model in models:
            reasoning = (
                json.loads(model["reasoning_options"]) if model["reasoning_options"] else None
            )
            raw = json.loads(model["raw"]) if model["raw"] else None
            await cs.upsert_model(
                session,
                created.id,
                model_name=model["model_name"],
                source=model["source"],
                active=bool(model["active"]),
                context_window=model["context_window"],
                supports_structured_output=(
                    bool(model["supports_structured_output"])
                    if model["supports_structured_output"] is not None
                    else None
                ),
                reasoning_options=reasoning,
                raw=raw,
                bump=False,
            )
        model_by_name = {model["model_name"]: model for model in models}
        extractor = next((r for r in roles if r["role"] == "extractor"), None)
        fast_model = extractor["model"] if extractor is not None else roles[0]["model"]
        fast_roles = {"analyst", "council", "namer", "reviewer"}
        for role in roles:
            name = role["role"]
            is_fast = name in fast_roles
            # The prepass is an operational/inheritance check, not a quality
            # run. Keep the cheap fast model for the high-volume roles so the
            # call cap is spent on coverage, not on slow reasoning calls.
            model = fast_model if is_fast else role["model"]
            legacy = model_by_name.get(model, {})
            thinking = (
                False
                if is_fast
                else (bool(legacy["thinking"]) if legacy.get("thinking") is not None else None)
            )
            ladder = json.loads(role["effort_ladder"]) if role.get("effort_ladder") else None
            try:
                await cs.save_role(
                    session,
                    name,
                    backend_id=created.id,
                    model=model,
                    max_token=role.get("max_token"),
                    thinking=thinking,
                    reasoning_effort=(
                        None if is_fast else legacy.get("reasoning_effort")
                    ),
                    reasoning_budget=(
                        None if is_fast else legacy.get("reasoning_budget")
                    ),
                    effort_ladder=ladder,
                    output_mode=role.get("output_mode") or "tool_call",
                    bump=False,
                    reason="series-corpus-ingest isolated seed",
                )
            except RoleConfigError:
                await cs.save_role(
                    session,
                    name,
                    backend_id=created.id,
                    model=model,
                    max_token=role.get("max_token"),
                    thinking=False,
                    output_mode=role.get("output_mode") or "tool_call",
                    bump=False,
                    reason="series-corpus-ingest isolated seed (no reasoning)",
                )
        await cs.set_setting(session, "budget_usd", max_usd)
        await cs.set_setting(session, "llm_max_concurrency", 1)
        await cs.set_setting(session, "llm_phase_concurrency", 1)
        await cs.set_setting(session, "llm_rate_limit_per_second", 2.0)
        await cs.set_setting(session, "llm_max_attempts", 2)
        await cs.set_setting(session, "llm_timeout_s", 240.0)
        await cs.set_setting(session, "review_max_decisions", 200)
        await cs.set_setting(session, "second_chance_enabled", False)
        await session.commit()


class CallCap:
    def __init__(self, max_calls: int, max_usd: float) -> None:
        self.max_calls = max_calls
        self.max_usd = max_usd

    async def guard(self, session: Any) -> tuple[int, float]:
        from sqlalchemy import func, select

        from factory.db.orm import LlmCall

        calls = int((await session.execute(select(func.count(LlmCall.id)))).scalar_one())
        usd = float(
            (
                await session.execute(
                    select(func.coalesce(func.sum(LlmCall.cost_usd), 0.0))
                )
            ).scalar_one()
        )
        if calls >= self.max_calls:
            from factory.llm.budget import BudgetExceeded

            raise BudgetExceeded(f"call cap reached: {calls} >= {self.max_calls}")
        if usd >= self.max_usd:
            from factory.llm.budget import BudgetExceeded

            raise BudgetExceeded(f"USD cap reached: {usd:.4f} >= {self.max_usd:.4f}")
        return calls, usd


class CappedGateway:
    def __init__(self, inner: Any, cap: CallCap) -> None:
        self._inner = inner
        self._cap = cap

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def complete_resilient(self, **kwargs: Any) -> Any:
        calls, usd = await self._cap.guard(kwargs["session"])
        role = kwargs["plan"].role
        print(f"[llm] call #{calls + 1} usd={usd:.6f} role={role}", flush=True)
        return await self._inner.complete_resilient(**kwargs)

    async def complete(self, **kwargs: Any) -> Any:
        calls, usd = await self._cap.guard(kwargs["session"])
        print(f"[llm] call #{calls + 1} usd={usd:.6f} role={kwargs['role']}", flush=True)
        return await self._inner.complete(**kwargs)

    async def complete_text(self, **kwargs: Any) -> Any:
        calls, usd = await self._cap.guard(kwargs["session"])
        print(f"[llm] call #{calls + 1} usd={usd:.6f} role={kwargs['role']}", flush=True)
        return await self._inner.complete_text(**kwargs)


async def _ingest(
    sessions: Any,
    series_dir: Path,
    manifest: dict[str, Any],
) -> list[str]:
    from factory.ingestion import pipeline as ingest_pipeline
    from factory.models.relations import RelationKind

    volumes = sorted(manifest["volumes"], key=lambda item: int(item["order"]))
    work_ids: list[str] = []
    previous: str | None = None
    for index, volume in enumerate(volumes, start=1):
        work_id = f"w{index:03d}"
        path = series_dir / volume["filename"]
        if not path.is_file():
            raise SystemExit(f"EPUB not found: {path}")
        relation = RelationKind.SEQUEL if previous is not None else None
        command = f"python -m factory.cli ingest {path} --work-id {work_id}"
        if relation is not None:
            command += f" --relation sequel --of {previous}"
        print(f"[ingest] {command}", flush=True)
        async with sessions() as session:
            work, report = await ingest_pipeline.ingest_file(
                session,
                path,
                work_id,
                None,
                "fr",
                None,
                relation=relation,
                related_work_id=previous,
            )
            await session.commit()
        print(
            f"[ingest] {work.id}: {len(work.chapters)} chapters, "
            f"{report.segment_count} segments",
            flush=True,
        )
        work_ids.append(work.id)
        previous = work.id
    return work_ids


async def _prepass(
    sessions: Any,
    settings: Any,
    work_ids: list[str],
    cap: CallCap,
) -> dict[str, Any]:
    from factory.db import persist
    from factory.llm.config_store import effective_models
    from factory.llm.factory import build_gateway
    from factory.prepass import pipeline as prepass_pipeline

    results: dict[str, Any] = {}
    for work_id in work_ids:
        print(f"=== PREPASS {work_id} ===", flush=True)
        async with sessions() as session:
            work = await persist.load_work(session, work_id)
            if work is None:
                results[work_id] = {"status": "missing"}
                continue
            models = await effective_models(session)
        gateway = build_gateway(
            settings, models, sessions, run_id=f"prepass-{work_id}"
        )
        capped = CappedGateway(gateway, cap)

        async def progress(event: dict[str, Any], wid: str = work_id) -> None:
            print(
                f"[progress {wid}] {event.get('phase')} "
                f"{event.get('current')}/{event.get('total')} "
                f"{event.get('message', '')}",
                flush=True,
            )

        try:
            async with sessions() as session:
                result = await prepass_pipeline.run_prepass(
                    session,
                    sessions,
                    work,
                    capped,
                    settings,
                    models,
                    concurrency=1,
                    progress=progress,
                    inherit=True,
                )
                await session.commit()
        except Exception as exc:  # noqa: BLE001 - stop and report the partial run
            results[work_id] = {
                "status": "error",
                "error": f"{type(exc).__name__}: {exc}",
            }
            print(f"[prepass] {work_id} failed: {type(exc).__name__}: {exc}", flush=True)
            break
        results[work_id] = {
            "status": "done",
            "bible_version": result.bible_version,
            "entity_count": result.entity_count,
            "decision_count": result.decision_count,
            "collision_count": result.collision_count,
            "composite_issue_count": result.composite_issue_count,
            "variant_pairs_dropped": result.variant_pairs_dropped,
            "degraded_folds": result.degraded_folds,
        }
        print(f"[prepass] {work_id}: {results[work_id]}", flush=True)
    return results


async def _evidence(sessions: Any, settings: Any, run_dir: Path) -> dict[str, Any]:
    from sqlalchemy import text

    from factory.context.alias_index import AliasIndex
    from factory.context.assembler import Continuity, Window, assemble_context
    from factory.db import persist
    from factory.llm.config_store import effective_models

    out: dict[str, Any] = {}
    async with sessions() as session:
        models = await effective_models(session)
        translator = models.get("translator").spec
        rows = (
            await session.execute(
                text(
                    "select id, title, source_language, target_language "
                    "from works order by id"
                )
            )
        ).all()
        out["works"] = []
        for row in rows:
            chapters = (
                await session.execute(
                    text("select count(*) from chapters where work_id=:w"),
                    {"w": row[0]},
                )
            ).scalar_one()
            segments = (
                await session.execute(
                    text(
                        "select count(*) from segments s join chapters c "
                        "on c.id=s.chapter_id where c.work_id=:w"
                    ),
                    {"w": row[0]},
                )
            ).scalar_one()
            out["works"].append(
                {
                    "id": row[0],
                    "title": row[1],
                    "source_language": row[2],
                    "target_language": row[3],
                    "chapters": chapters,
                    "segments": segments,
                }
            )
        out["relations"] = [
            dict(row._mapping)
            for row in (
                await session.execute(
                    text(
                        "select work_id, related_work_id, kind "
                        "from work_relations order by work_id"
                    )
                )
            ).all()
        ]
        families: dict[str, Any] = {}
        families["entities_origin"] = [
            dict(row._mapping)
            for row in (
                await session.execute(
                    text(
                        "select work_id, count(*) n, "
                        "count(distinct origin_work_id) origins "
                        "from entities where origin_work_id is not null "
                        "group by work_id order by work_id"
                    )
                )
            ).all()
        ]
        queries = {
            "term_decisions": (
                "select e.work_id, t.auteur, count(*) n, "
                "count(distinct t.origin_work_id) origins "
                "from term_decisions t join entities e on e.id=t.entity_id "
                "group by e.work_id, t.auteur order by e.work_id, t.auteur"
            ),
            "aliases": (
                "select e.work_id, t.auteur, count(*) n, "
                "count(distinct t.origin_work_id) origins "
                "from aliases t join entities e on e.id=t.entity_id "
                "group by e.work_id, t.auteur order by e.work_id, t.auteur"
            ),
            "character_facts": (
                "select e.work_id, t.auteur, count(*) n, "
                "count(distinct t.origin_work_id) origins "
                "from character_facts t join entities e on e.id=t.entity_id "
                "group by e.work_id, t.auteur order by e.work_id, t.auteur"
            ),
            "entity_relations": (
                "select e.work_id, t.auteur, count(*) n, "
                "count(distinct t.origin_work_id) origins "
                "from entity_relations t join entities e on e.id=t.subject_id "
                "group by e.work_id, t.auteur order by e.work_id, t.auteur"
            ),
            "address_matrix": (
                "select e.work_id, t.auteur, count(*) n, "
                "count(distinct t.origin_work_id) origins "
                "from address_matrix t join entities e on e.id=t.entity_a "
                "group by e.work_id, t.auteur order by e.work_id, t.auteur"
            ),
            "style_guide": (
                "select work_id, auteur, count(*) n, "
                "count(distinct origin_work_id) origins "
                "from style_guide group by work_id, auteur "
                "order by work_id, auteur"
            ),
        }
        for name, query in queries.items():
            families[name] = [
                dict(row._mapping)
                for row in (await session.execute(text(query))).all()
            ]
        out["families"] = families
        out["inherited_then_relocalized"] = [
            dict(row._mapping)
            for row in (
                await session.execute(
                    text(
                        "select e.work_id, count(*) n from entities e "
                        "where exists (select 1 from term_decisions t "
                        "where t.entity_id=e.id and t.auteur='inherited') "
                        "and exists (select 1 from term_decisions t "
                        "where t.entity_id=e.id and t.auteur not in "
                        "('inherited','human')) group by e.work_id order by e.work_id"
                    )
                )
            ).all()
        ]
        out["inherited_decision_sample"] = [
            dict(row._mapping)
            for row in (
                await session.execute(
                    text(
                        "select e.work_id, e.id entity_id, t.id decision_id, "
                        "t.auteur, t.origin_work_id, t.origin_ref_id "
                        "from term_decisions t join entities e on e.id=t.entity_id "
                        "where t.auteur='inherited' order by e.work_id, e.id limit 10"
                    )
                )
            ).all()
        ]
        out["summaries"] = [
            dict(row._mapping)
            for row in (
                await session.execute(
                    text(
                        "select work_id, scope, ref_id, version, length(text) chars, "
                        "substr(text,1,40) head from summaries "
                        "order by work_id, scope"
                    )
                )
            ).all()
        ]
        prior: list[dict[str, Any]] = []
        for row in rows:
            bible = await persist.load_bible(session, row[0])
            if bible is not None and bible.prior_summary is not None:
                prior.append(
                    {
                        "work_id": row[0],
                        "prior_ref": bible.prior_summary.ref_id,
                        "prior_version": bible.prior_summary.version,
                        "prior_chars": len(bible.prior_summary.text),
                        "prior_kind": (
                            bible.prior_kind.value if bible.prior_kind else None
                        ),
                    }
                )
            else:
                prior.append({"work_id": row[0], "prior_ref": None})
        out["prior_summary"] = prior
        context: list[dict[str, Any]] = []
        for work_id in [row[0] for row in rows[1:]]:
            work = await persist.load_work(session, work_id)
            bible = await persist.load_bible(session, work_id)
            if work is None or bible is None:
                continue
            chapter = sorted(work.chapters, key=lambda item: item.index)[0]
            window = Window(
                work_id=work_id,
                chapter_index=chapter.index,
                segments=tuple(chapter.segments),
            )
            index = AliasIndex(
                [(alias.alias_form, alias.entity_id) for alias in bible.aliases]
            )
            kwargs: dict[str, Any] = {
                "window": window,
                "bible": bible,
                "alias_index": index,
                "arc": None,
                "arc_summary": None,
                "continuity": Continuity(),
                "translator_model": translator,
                "prompt_version": settings.prompts_version,
                "target_language": work.target_language,
                "translation_policy": work.translation_policy,
            }
            with_prior = assemble_context(**kwargs)
            without_bible = bible.model_copy(
                update={"prior_summary": None, "prior_kind": None}
            )
            without_prior = assemble_context(**{**kwargs, "bible": without_bible})
            context.append(
                {
                    "work_id": work_id,
                    "chapter": chapter.index,
                    "hash_with_prior": with_prior.context_hash,
                    "hash_without_prior": without_prior.context_hash,
                    "different": with_prior.context_hash != without_prior.context_hash,
                    "prior_ref": (
                        bible.prior_summary.ref_id
                        if bible.prior_summary is not None
                        else None
                    ),
                }
            )
        out["context_hash"] = context
        out["calls_by_run_role"] = [
            dict(row._mapping)
            for row in (
                await session.execute(
                    text(
                        "select run_id, role, count(*) n, "
                        "round(sum(cost_usd),6) usd, sum(input_tokens) tin, "
                        "sum(output_tokens) tout from llm_calls "
                        "group by run_id, role order by run_id, role"
                    )
                )
            ).all()
        ]
        totals = (
            await session.execute(
                text(
                    "select count(*) n, "
                    "round(coalesce(sum(cost_usd), 0.0), 6) usd from llm_calls"
                )
            )
        ).one()
        out["calls_total"] = {"calls": totals[0], "usd": totals[1]}
        out["call_errors"] = [
            dict(row._mapping)
            for row in (
                await session.execute(
                    text(
                        "select run_id, role, count(*) n from llm_calls "
                        "where status='error' group by run_id, role order by run_id"
                    )
                )
            ).all()
        ]
    (run_dir / "evidence.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1, default=str),
        encoding="utf-8",
    )
    return out


async def run(args: argparse.Namespace) -> int:
    os.chdir(ROOT)
    run_dir = args.run_dir
    run_dir.mkdir(parents=True, exist_ok=True)
    db_path = run_dir / "factory.db"
    if args.fresh and db_path.exists():
        db_path.unlink()
    os.environ["FACTORY_DB_URL"] = f"sqlite+aiosqlite:///{db_path.as_posix()}"
    os.environ["FACTORY_BUDGET_USD"] = str(args.max_usd)
    sys.path.insert(0, str(ROOT / "src"))

    from factory.config import get_settings
    from factory.db.bootstrap import resolve_effective_settings
    from factory.db.engine import ensure_schema, make_engine, make_session_factory

    base = get_settings()
    settings = await resolve_effective_settings(base)
    engine = make_engine(settings)
    await ensure_schema(engine)
    sessions = make_session_factory(engine)
    try:
        backend, models, roles = _read_pilot_config(args.pilot_db)
        if args.fresh or not db_path.exists() or await _is_empty(sessions):
            await _seed_llm_config(
                sessions,
                settings=settings,
                backend=backend,
                models=models,
                roles=roles,
                max_usd=args.max_usd,
            )
        manifest = json.loads((args.series_dir / "manifest.json").read_text(encoding="utf-8"))
        if args.skip_ingest:
            from sqlalchemy import text

            async with sessions() as session:
                work_ids = [
                    row[0]
                    for row in (
                        await session.execute(text("select id from works order by id"))
                    ).all()
                ]
        else:
            work_ids = await _ingest(sessions, args.series_dir, manifest)
        results: dict[str, Any] = {}
        if args.works:
            selected = [item.strip() for item in args.works.split(",") if item.strip()]
            work_ids = [item for item in work_ids if item in selected]
        if not args.skip_prepass:
            results = await _prepass(
                sessions,
                settings,
                work_ids,
                CallCap(args.max_calls, args.max_usd),
            )
        if not args.no_evidence:
            evidence = await _evidence(sessions, settings, run_dir)
            print(json.dumps(evidence, ensure_ascii=False, indent=1, default=str))
        print("[done] prepass:", json.dumps(results, ensure_ascii=False, default=str))
        failed = any(item.get("status") != "done" for item in results.values())
        return 2 if failed else 0
    finally:
        await engine.dispose()


async def _is_empty(sessions: Any) -> bool:
    from sqlalchemy import func, select

    from factory.db.orm import LlmBackend

    async with sessions() as session:
        return int(
            (await session.execute(select(func.count(LlmBackend.id)))).scalar_one()
        ) == 0


def main() -> int:
    args = parse_args()
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
