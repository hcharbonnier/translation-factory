"""Paired second-chance gate measurement on a DB copy.

For each selected production window, both sides are judged with the same
(usable) judge: the published first-pass text (gate off) and a fresh
second-chance re-translation of the flagged/signalled segments (candidate the
gate may adopt). No production row is written; SC translations are only scored
here. The gate decision is replayed offline for any `min_gain`, so a single
paired pass calibrates the threshold without a second corpus run.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import random
import sys
import time
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.engine import make_url

from factory.config import get_settings
from factory.context.alias_index import AliasIndex
from factory.context.assembler import Window
from factory.db import persist
from factory.db.engine import ensure_schema, make_engine, make_session_factory
from factory.db.orm import LlmCall, Translation
from factory.evaluation.translator_ab import run_llm_usage
from factory.llm.client import LlmError
from factory.llm.budget import BudgetExceeded
from factory.llm.config_store import effective_models, effective_settings
from factory.llm.factory import build_gateway
from factory.llm.roles import SECOND_CHANCE_ROLE, without_thinking
from factory.qa import deterministic, judge as judge_mod, routing
from factory.translation import pipeline as translation_pipeline
from factory.translation import repair as repair_mod
from factory.translation import scene as scene_mod
from factory.translation import translator as translator_mod

WORK_ORDER = ("wpilot", "wwitness")
RUN_ID = "eval-sc-gate-20261202"
MIN_GAIN = 0.05
GRID = (0.0, 0.01, 0.02, 0.03, 0.04, 0.05, 0.06, 0.08, 0.10, 0.12, 0.15, 0.20, 0.30)
TERMINAL = ("quota", "rate limit", "429", "401", "403", "auth", "timed out", "timeout")


def refuse_repository_pilot(db_url: str) -> None:
    """Never read or patch the repository pilot.db: measurement works on a copy."""
    database = make_url(db_url).database
    if not database:
        return
    target = Path(database).resolve()
    repository_pilot = (Path(__file__).resolve().parents[1] / "pilot.db").resolve()
    if target.name.lower() == "pilot.db" or target == repository_pilot:
        raise SystemExit(
            "refusing the repository pilot.db; point FACTORY_DB_URL at the "
            "measurement copy (pilot-run.db)"
        )


def _is_terminal(exc: BaseException) -> bool:
    if isinstance(exc, BudgetExceeded):
        return True
    text = str(exc).lower()
    return any(token in text for token in TERMINAL)


def _issue_counts(judge) -> dict[str, int]:
    out = {"total": 0, "critical": 0, "major": 0, "minor": 0, "cosmetic": 0}
    for issue in judge.issues if judge is not None else []:
        out["total"] += 1
        out[issue.severity.value] = out.get(issue.severity.value, 0) + 1
    return out


async def _published(session, segment_ids):
    rows = (
        await session.execute(
            select(Translation)
            .where(Translation.segment_id.in_(segment_ids))
            .where(Translation.status.in_(persist.OPEN_STATUSES))
            .order_by(Translation.segment_id, Translation.attempt, Translation.id)
        )
    ).scalars().all()
    return {r.segment_id: r for r in rows}


async def _usage_since(session_factory, after_id: int) -> dict:
    async with session_factory() as s:
        rows = (
            await s.execute(
                select(
                    LlmCall.role,
                    func.count(LlmCall.id),
                    func.coalesce(func.sum(LlmCall.cost_usd), 0.0),
                    func.coalesce(func.sum(LlmCall.latency_ms), 0),
                )
                .where(LlmCall.run_id == RUN_ID)
                .where(LlmCall.id > after_id)
                .group_by(LlmCall.role)
            )
        ).all()
    calls = 0
    cost = 0.0
    latency = 0
    by_role = {}
    for role, n, c, lat in rows:
        calls += int(n)
        cost += float(c)
        latency += int(lat or 0)
        by_role[str(role)] = {"calls": int(n), "cost_usd": float(c), "latency_ms": int(lat or 0)}
    return {"calls": calls, "cost_usd": cost, "latency_ms": latency, "by_role": by_role}


async def _mark(session_factory) -> int:
    async with session_factory() as s:
        return int(
            (await s.execute(select(func.coalesce(func.max(LlmCall.id), 0)))).scalar_one()
        )


def _gate_sweep(baseline_score: float, sc_score: float, baseline_accepted: int, sc_accepted: int,
                baseline_decision, sc_decision) -> dict[str, dict]:
    out = {}
    for gain in GRID:
        selected = routing.is_better(
            sc_decision, sc_score, baseline_decision, baseline_score,
            candidate_accepted=sc_accepted, baseline_accepted=baseline_accepted,
            min_gain=gain,
        )
        out[f"{gain:.2f}"] = {
            "selected": selected,
            "realized_gain": (sc_score - baseline_score) if selected else 0.0,
        }
    return out


def _binom_two_sided(wins: int, losses: int) -> float:
    n = wins + losses
    if n == 0:
        return 1.0
    k = min(wins, losses)
    prob = sum(math.comb(n, i) for i in range(k + 1)) / (2 ** n)
    return min(1.0, 2 * prob)


def _mean_ci(values: list[float], seed: int = 42) -> tuple[float, float, float]:
    if not values:
        return 0.0, 0.0, 0.0
    mean = sum(values) / len(values)
    if len(values) == 1:
        return mean, mean, mean
    rng = random.Random(seed)
    boots = []
    for _ in range(10000):
        boots.append(sum(values[rng.randrange(len(values))] for _ in values) / len(values))
    boots.sort()
    return mean, boots[250], boots[9749]


async def run(sample: dict, limit: int | None, resume_path: Path) -> int:
    settings = get_settings()
    refuse_repository_pilot(settings.db_url)
    engine = make_engine(settings)
    await ensure_schema(engine)
    sessions = make_session_factory(engine)
    records: dict[str, dict] = {}
    if resume_path.exists():
        records = json.loads(resume_path.read_text(encoding="utf-8")).get("windows", {})
    stop_reason = None
    usage: dict = {}
    try:
        async with sessions() as session:
            settings = await effective_settings(session, settings)
            models = await effective_models(session)
            bible_by_work = {}
            work_by_id = {}
            for work_id in WORK_ORDER:
                work = await persist.load_work(session, work_id)
                if work is None:
                    raise SystemExit(f"missing work {work_id}")
                work_by_id[work_id] = work
                bible = await persist.load_bible(session, work_id)
                if bible is None:
                    raise SystemExit(f"missing bible {work_id}")
                bible_by_work[work_id] = bible
            gateway = build_gateway(settings, models, sessions, run_id=RUN_ID)
            prompt_version = settings.prompts_version
            first_work = work_by_id[WORK_ORDER[0]]
            scene_prompt, _tr, judge_prompt, repair_prompt, judge_confirm = (
                translation_pipeline._format_prompts(
                    scene_mod.load_scene_prompt(settings.prompts_dir, prompt_version),
                    translator_mod.load_translate_prompt(settings.prompts_dir, prompt_version),
                    judge_mod.load_judge_prompt(settings.prompts_dir, prompt_version),
                    repair_mod.load_repair_prompt(settings.prompts_dir, prompt_version),
                    judge_mod.load_judge_confirm_prompt(settings.prompts_dir, prompt_version),
                    first_work.source_language,
                    first_work.target_language,
                )
            )
            judge_model = models.get("judge").spec
            sc_cfg = models.get(SECOND_CHANCE_ROLE)
            analyst_model = models.get("analyst").spec
            analyst_plain = without_thinking(models.get("analyst")).spec

            todo = []
            for work_id in WORK_ORDER:
                for sel in sample[work_id]["selected"]:
                    key = f"{work_id}.c{sel['chapter']:04d}"
                    if key in records and records[key].get("status") == "done":
                        continue
                    todo.append((work_id, sel))
            if limit is not None:
                todo = todo[:limit]

            for idx, (work_id, sel) in enumerate(todo, 1):
                key = f"{work_id}.c{sel['chapter']:04d}"
                print(f"[{idx}/{len(todo)}] {key} segments={len(sel['segments'])} "
                      f"flagged={len(sel['flagged'])}", flush=True)
                started = time.time()
                rec: dict = {
                    "work": work_id,
                    "chapter": sel["chapter"],
                    "digest": sel["digest"],
                    "segments": sel["segments"],
                    "flagged_at_selection": sel["flagged"],
                    "status": "started",
                }
                try:
                    work = work_by_id[work_id]
                    bible = bible_by_work[work_id]
                    alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
                    chapter = next(c for c in work.chapters if c.index == sel["chapter"])
                    window = Window(
                        work_id=work.id,
                        chapter_index=chapter.index,
                        segments=tuple(chapter.segments),
                    )
                    effort_window = window
                    context, eff_cfg, _effort = await translation_pipeline._build_window_context(
                        session, work, bible, alias_index, window,
                        translator_cfg=models.get("translator"),
                        prompt_version=prompt_version,
                        effort_window=effort_window,
                    )
                    pub = await _published(session, [s.id for s in chapter.segments])
                    missing = [s.id for s in chapter.segments if s.id not in pub]
                    if missing:
                        raise RuntimeError(f"no open translation for {missing[:3]}")
                    baseline_texts = {s.id: pub[s.id].texte for s in chapter.segments}
                    baseline_status = {s.id: pub[s.id].status for s in chapter.segments}
                    baseline_decision = (
                        routing.RoutingDecision.ACCEPTED
                        if all(st == "accepted" for st in baseline_status.values())
                        else routing.RoutingDecision.FLAGGED
                    )
                    baseline_accepted = sum(1 for st in baseline_status.values() if st == "accepted")
                    await session.commit()

                    mark_scene = await _mark(sessions)
                    scene = await scene_mod.analyze_scene(
                        gateway, session, context,
                        scene_prompt=scene_prompt, prompt_version=prompt_version,
                        analyst_model=analyst_model, analyst_model_plain=analyst_plain,
                        bible_version=bible.version,
                    )
                    await session.commit()
                    scene_usage = await _usage_since(sessions, mark_scene)

                    mark_base = await _mark(sessions)
                    base_checks = deterministic.run_deterministic_checks(
                        window, baseline_texts, bible, alias_index,
                        source_language=work.source_language,
                        target_language=work.target_language,
                        scene=scene,
                        generic=translation_pipeline._generic_thresholds(settings),
                    )
                    base_out = await judge_mod.judge_window(
                        gateway, session, context, baseline_texts,
                        judge_prompt=judge_prompt, confirm_prompt=judge_confirm,
                        prompt_version=prompt_version, judge_model=judge_model,
                        passes=settings.judge_passes,
                        target_language=work.target_language, scene=scene,
                        bible_version=bible.version, session_factory=sessions,
                        concurrency=settings.llm_phase_concurrency,
                    )
                    await session.commit()
                    base_usage = await _usage_since(sessions, mark_base)
                    base_score = routing.score(
                        base_out.result,
                        source_units=translation_pipeline._window_source_units(
                            window, work.source_language),
                        settings=settings,
                    )
                    sc_targets = translation_pipeline._sc_targets(
                        window, list(base_out.result.issues), list(base_checks), settings=settings)
                    targets = [t for t in sc_targets if t in baseline_texts]
                    rec.update({
                        "baseline": {
                            "decision": baseline_decision.value,
                            "score": base_score,
                            "accepted_segments": baseline_accepted,
                            "issues": _issue_counts(base_out.result),
                            "checks_failed": sum(1 for c in base_checks if not c.passed),
                        },
                        "sc_targets": targets,
                        "scene_usage": scene_usage,
                        "baseline_usage": base_usage,
                    })
                    if not targets:
                        rec["status"] = "done"
                        rec["attempted"] = False
                        rec["reason"] = "no SC target"
                        records[key] = rec
                        resume_path.write_text(
                            json.dumps({"run_id": RUN_ID, "windows": records},
                                       ensure_ascii=True, indent=2),
                            encoding="utf-8")
                        continue

                    eligible_set = set(targets)
                    issues_f = [i for i in base_out.result.issues if i.segment_id in eligible_set]
                    checks_f = [c for c in base_checks if not c.segment_ids
                                or set(c.segment_ids) & eligible_set]
                    attempt = max(await persist.next_attempt(session, targets), 1)
                    mark_sc = await _mark(sessions)
                    sc_texts = await repair_mod.repair_window(
                        gateway, session, context, window, targets, baseline_texts,
                        issues_f, checks_f, repair_prompt=repair_prompt,
                        prompt_version=prompt_version, translator_model=sc_cfg.spec,
                        attempt=attempt, reasoning_effort=sc_cfg.reasoning_effort,
                        target_language=work.target_language, bible_version=bible.version,
                        role=SECOND_CHANCE_ROLE, key_namespace="second_chance", scene=scene,
                    )
                    await session.commit()
                    sc_trans = {**baseline_texts, **{k: v for k, v in sc_texts.items()
                                                     if k in eligible_set}}
                    sc_checks = deterministic.run_deterministic_checks(
                        window, sc_trans, bible, alias_index,
                        source_language=work.source_language,
                        target_language=work.target_language, scene=scene,
                        generic=translation_pipeline._generic_thresholds(settings),
                    )
                    sc_out = await judge_mod.judge_window(
                        gateway, session, context, sc_trans,
                        judge_prompt=judge_prompt, confirm_prompt=judge_confirm,
                        prompt_version=prompt_version, judge_model=judge_model,
                        passes=settings.judge_passes,
                        target_language=work.target_language, scene=scene,
                        bible_version=bible.version, session_factory=sessions,
                        concurrency=settings.llm_phase_concurrency,
                    )
                    await session.commit()
                    sc_usage = await _usage_since(sessions, mark_sc)
                    sc_decision = routing.route(sc_checks, sc_out.result, settings=settings)
                    sc_score = routing.score(
                        sc_out.result,
                        source_units=translation_pipeline._window_source_units(
                            window, work.source_language),
                        settings=settings,
                    )
                    sc_statuses = routing.segment_statuses(
                        window.segment_ids, sc_checks, sc_out.result, settings=settings)
                    sc_accepted = sum(1 for st in sc_statuses.values()
                                      if st == routing.RoutingDecision.ACCEPTED)
                    sweep = _gate_sweep(base_score, sc_score, baseline_accepted, sc_accepted,
                                        baseline_decision, sc_decision)
                    raw_gain = sc_score - base_score
                    rec.update({
                        "attempted": True,
                        "sc": {
                            "decision": sc_decision.value,
                            "score": sc_score,
                            "accepted_segments": sc_accepted,
                            "issues": _issue_counts(sc_out.result),
                            "checks_failed": sum(1 for c in sc_checks if not c.passed),
                            "translated_segments": len(sc_texts),
                        },
                        "raw_gain": raw_gain,
                        "delta_accepted_segments": sc_accepted - baseline_accepted,
                        "gate": sweep,
                        "fired_at_0_05": sweep["0.05"]["selected"],
                        "sc_usage": sc_usage,
                        "incremental_cost_usd": sc_usage["cost_usd"],
                        "incremental_latency_ms": sc_usage["latency_ms"],
                        "status": "done",
                    })
                except BaseException as exc:
                    rec["status"] = "failed"
                    rec["error"] = f"{type(exc).__name__}: {exc}"
                    records[key] = rec
                    resume_path.write_text(
                        json.dumps({"run_id": RUN_ID, "windows": records},
                                   ensure_ascii=True, indent=2), encoding="utf-8")
                    if _is_terminal(exc) or isinstance(exc, BudgetExceeded):
                        stop_reason = rec["error"]
                        print(f"STOP: {stop_reason}", flush=True)
                        break
                    print(f"window failed (continuing): {rec['error']}", flush=True)
                    continue
                rec["elapsed_s"] = round(time.time() - started, 1)
                records[key] = rec
                resume_path.write_text(
                    json.dumps({"run_id": RUN_ID, "windows": records},
                               ensure_ascii=True, indent=2), encoding="utf-8")
            usage = await run_llm_usage(session, RUN_ID)
    finally:
        await engine.dispose()

    _aggregate(records, resume_path, sample, settings, models, usage, stop_reason)
    return 0 if not stop_reason else 2


def _aggregate(records, path, sample, settings, models, usage, stop_reason) -> None:
    done = [r for r in records.values() if r.get("status") == "done" and r.get("attempted")]
    gains = [r["raw_gain"] for r in done]
    mean, lo, hi = _mean_ci(gains)
    wins = sum(1 for g in gains if g > 1e-9)
    losses = sum(1 for g in gains if g < -1e-9)
    ties = len(gains) - wins - losses
    p = _binom_two_sided(wins, losses)
    grid = {}
    for gain in GRID:
        label = f"{gain:.2f}"
        selected = [r for r in done if r["gate"][label]["selected"]]
        realized = [r["gate"][label]["realized_gain"] for r in done]
        sel_gains = [r["gate"][label]["realized_gain"] for r in selected]
        grid[label] = {
            "selected": len(selected),
            "realized_mean_gain": sum(realized) / len(realized) if realized else 0.0,
            "realized_total_gain": sum(realized),
            "selected_mean_gain": sum(sel_gains) / len(sel_gains) if sel_gains else 0.0,
            "selected_negative": sum(1 for g in sel_gains if g < -1e-9),
            "improved": sum(1 for g in realized if g > 1e-9),
            "unchanged": sum(1 for g in realized if abs(g) <= 1e-9),
            "degraded": sum(1 for g in realized if g < -1e-9),
        }
    per_window = {
        r["work"] + f".c{r['chapter']:04d}": {
            "baseline_score": r["baseline"]["score"],
            "sc_score": r["sc"]["score"],
            "raw_gain": r["raw_gain"],
            "delta_accepted_segments": r["delta_accepted_segments"],
            "baseline_decision": r["baseline"]["decision"],
            "sc_decision": r["sc"]["decision"],
            "fired_at_0_05": r["fired_at_0_05"],
            "baseline_issues": r["baseline"]["issues"],
            "sc_issues": r["sc"]["issues"],
            "sc_targets": len(r["sc_targets"]),
            "incremental_cost_usd": r.get("incremental_cost_usd"),
            "incremental_latency_ms": r.get("incremental_latency_ms"),
        }
        for r in done
    }
    summary = {
        "run_id": RUN_ID,
        "judge_model": models.get("judge").spec,
        "second_chance_model": models.get(SECOND_CHANCE_ROLE).spec,
        "judge_passes": settings.judge_passes,
        "prompt_version": settings.prompts_version,
        "min_gain_default": MIN_GAIN,
        "stop_reason": stop_reason,
        "sample": {
            w: {
                "policy": sample[w]["policy"],
                "eligible_total": sample[w]["eligible_total"],
                "selected": len(sample[w]["selected"]),
            }
            for w in sample
        },
        "windows_done": len(done),
        "windows_failed": sum(1 for r in records.values() if r.get("status") == "failed"),
        "paired_stats": {
            "mean_gain": mean,
            "ci95": [lo, hi],
            "wins": wins,
            "ties": ties,
            "losses": losses,
            "sign_test_p_two_sided": p,
            "sum_gain": sum(gains),
        },
        "grid": grid,
        "usage_by_role": usage,
        "per_window": per_window,
        "raw_windows": records,
    }
    path.write_text(json.dumps(summary, ensure_ascii=True, indent=2), encoding="utf-8")
    print(json.dumps({
        "windows_done": len(done),
        "mean_gain": mean,
        "ci95": [lo, hi],
        "wins_ties_losses": [wins, ties, losses],
        "sign_test_p": p,
        "usage": usage,
        "grid_005": grid.get("0.05"),
        "stop_reason": stop_reason,
    }, ensure_ascii=True, indent=2))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample-dir", default="artifacts")
    ap.add_argument("--out", default="artifacts/sc-gate-results.json")
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args()
    sample = {
        w: json.loads(Path(args.sample_dir, f"sc-gate-plan-{w}.json").read_text(encoding="utf-8"))
        for w in WORK_ORDER
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    return asyncio.run(run(sample, args.limit, out))


if __name__ == "__main__":
    sys.exit(main())
