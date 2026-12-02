"""Evaluation of the style-drift stage on the pilot corpora (G-2).

Two intervals are measured, with the same pre-registered thresholds and the
same sampling bounds as production:

1. the production interval (arc boundaries, `style.sample_style_boundaries`) ;
2. an auxiliary measurement interval (chapter boundaries) used only because the
   pilot corpora are mono-arc: it exercises the analyst stage on real published
   output without changing any pipeline behaviour.

The deterministic metrics reuse the production functions
(`chapter_style_metrics`, `detect_style_drift`, `style_drift_findings`). The LLM
calls reuse `build_style_messages`, `style_sample_key` and
`StyleAuditVerdict`, role `analyst`, prompt `prompts/v5/style_audit.md`.

Read-only on the source DB: point `FACTORY_DB_URL` at a copy. The script writes
only `llm_calls` in that copy (via the gateway) and JSON reports under
`artifacts/style-drift/`.

Usage:
  FACTORY_DB_URL=sqlite+aiosqlite:///./pilot-style.db \
    uv run python scripts/eval_style_drift.py --works wpilot wwitness
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.audit import style
from factory.audit.arc_audit import load_final_translation_rows
from factory.audit.findings import AuditFinding
from factory.config import get_settings
from factory.db.engine import make_engine, make_session_factory
from factory.db.orm import Arc as ArcRow
from factory.db.orm import Chapter as ChapterRow
from factory.db.orm import LlmCall
from factory.db.persist import load_bible, load_work
from factory.languages import get_profile
from factory.llm.config_store import effective_models, effective_settings
from factory.llm.factory import build_gateway
from factory.models.bible import Bible
from factory.models.ir import Work

RUN_ID = "eval-style-drift-20261202"
#: Conservative per-call upper bound used only for the pre-run budget guard.
#: The real cost is read from `llm_calls` after each call.
PROJECTED_COST_PER_CALL_USD = 0.05


@dataclass(frozen=True)
class ZTable:
    """Full z-score table for one set of units plus the thresholded subset."""

    n: int
    z: dict[int, dict[str, float]]
    drifts: dict[int, dict[str, float]]

    def as_dict(self) -> dict[str, Any]:
        return {"n": self.n, "z": self.z, "drifts": self.drifts}


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    """Atomic write in the target directory (no half-written artifacts)."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=True, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _arc_units(
    chapter_rows: Sequence[Any],
    arc_rows: Sequence[Any],
    chapter_metrics: dict[int, style.StyleMetrics],
) -> list[style.ArcStyle]:
    """Same aggregation as production: chapters are grouped by `arc_id`, not ranges."""
    units: list[style.ArcStyle] = []
    for arc_id, arc_index, arc_name in sorted(arc_rows, key=lambda row: int(row[1])):
        metrics = style.EMPTY_METRICS
        for _chapter_id, chapter_index, chapter_arc_id in chapter_rows:
            if str(chapter_arc_id) == str(arc_id) and chapter_index in chapter_metrics:
                metrics = metrics.merge(chapter_metrics[chapter_index])
        if metrics.measured:
            units.append(
                style.ArcStyle(index=int(arc_index), name=arc_name, metrics=metrics)
            )
    return units


def _chapter_units(work: Work, chapter_metrics: dict[int, style.StyleMetrics]) -> list[style.ArcStyle]:
    units: list[style.ArcStyle] = []
    for chapter in sorted(work.chapters, key=lambda item: item.index):
        metrics = chapter_metrics.get(chapter.index, style.EMPTY_METRICS)
        if metrics.measured:
            units.append(style.ArcStyle(index=chapter.index, name=chapter.title, metrics=metrics))
    return units


def _z_table(
    units: list[style.ArcStyle], *, z_threshold: float, min_units: int
) -> ZTable:
    measured = [unit for unit in units if unit.metrics.measured]
    if len(measured) < min_units:
        return ZTable(n=len(measured), z={}, drifts={})
    z_scores: dict[int, dict[str, float]] = {}
    drifts: dict[int, dict[str, float]] = {}
    for name in style.METRICS:
        values = [unit.metrics.values()[name] for unit in measured]
        mean = statistics.fmean(values)
        spread = statistics.pstdev(values)
        if spread < 1e-9:
            continue
        for unit, value in zip(measured, values, strict=True):
            z = max(-3.0, min(3.0, (value - mean) / spread))
            z_scores.setdefault(unit.index, {})[name] = z
            if abs(z) > z_threshold:
                drifts.setdefault(unit.index, {})[name] = z
    return ZTable(n=len(measured), z=z_scores, drifts=drifts)


def _metrics_dict(unit: style.ArcStyle) -> dict[str, Any]:
    values = unit.metrics.values()
    return {
        "index": unit.index,
        "name": unit.name,
        "sentences": unit.metrics.sentences,
        "tokens": unit.metrics.tokens,
        **{key: round(values[key], 6) for key in style.METRICS},
    }


def _findings_dict(findings: list[AuditFinding]) -> list[dict[str, Any]]:
    return [{"kind": f.kind, "severity": f.severity, "details": f.details} for f in findings]


def _verdict_counts(verdicts: list[dict[str, Any]]) -> dict[str, int]:
    counts = {"total": len(verdicts), "drift": 0, "none": 0, "minor": 0, "major": 0}
    for verdict in verdicts:
        if verdict["drift"]:
            counts["drift"] += 1
        severity = str(verdict["severity"])
        counts[severity] = counts.get(severity, 0) + 1
    return counts


def _chapter_samples(
    work: Work,
    translations: dict[str, tuple[int, str]],
    *,
    segments: int,
    min_chars: int,
    max_pairs: int,
) -> list[style.StyleSample]:
    """Auxiliary sampler: same excerpt/cap semantics as the arc sampler, on chapter edges."""
    if max_pairs <= 0 or segments <= 0:
        return []
    chapters = sorted(work.chapters, key=lambda item: item.index)
    samples: list[style.StyleSample] = []
    for prev, nxt in zip(chapters, chapters[1:], strict=False):
        before = style._excerpts(prev, translations, limit=segments, from_end=True)
        after = style._excerpts(nxt, translations, limit=segments, from_end=False)
        if not before or not after:
            continue
        if len("".join(e.text for e in before)) < min_chars:
            continue
        if len("".join(e.text for e in after)) < min_chars:
            continue
        samples.append(
            style.StyleSample(
                prev_index=prev.index,
                next_index=nxt.index,
                prev_name=prev.title,
                next_name=nxt.title,
                prev=before,
                next=after,
            )
        )
    if len(samples) > max_pairs:
        if max_pairs == 1:
            indices = [len(samples) // 2]
        else:
            indices = sorted({round(i * (len(samples) - 1) / (max_pairs - 1)) for i in range(max_pairs)})
        samples = [samples[i] for i in indices]
    return samples


def _sample_pairs(samples: list[style.StyleSample]) -> list[dict[str, Any]]:
    return [
        {
            "prev": sample.prev_index,
            "next": sample.next_index,
            "prev_name": sample.prev_name,
            "next_name": sample.next_name,
            "prev_segments": [e.segment_id for e in sample.prev],
            "next_segments": [e.segment_id for e in sample.next],
            "prev_chars": len("".join(e.text for e in sample.prev)),
            "next_chars": len("".join(e.text for e in sample.next)),
        }
        for sample in samples
    ]


async def _mark(session_factory: async_sessionmaker[AsyncSession]) -> int:
    async with session_factory() as session:
        return int(
            (await session.execute(select(func.coalesce(func.max(LlmCall.id), 0)))).scalar_one()
        )


async def _usage_since(
    session_factory: async_sessionmaker[AsyncSession], after_id: int
) -> dict[str, Any]:
    async with session_factory() as session:
        rows = (
            await session.execute(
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
    by_role: dict[str, dict[str, Any]] = {}
    for role, n, role_cost, role_latency in rows:
        calls += int(n)
        cost += float(role_cost)
        latency += int(role_latency or 0)
        by_role[str(role)] = {
            "calls": int(n),
            "cost_usd": float(role_cost),
            "latency_ms": int(role_latency or 0),
        }
    return {"calls": calls, "cost_usd": cost, "latency_ms": latency, "by_role": by_role}


async def _run_samples(
    session: AsyncSession,
    work: Work,
    bible: Bible,
    settings: Any,
    gateway: Any,
    translations: dict[str, tuple[int, str]],
    samples: list[style.StyleSample],
    *,
    prompt: str,
    label: str,
    budget_usd: float,
    after_id: int,
) -> dict[str, Any]:
    if not samples:
        return {
            "label": label,
            "count": 0,
            "calls": [],
            "findings": [],
            "verdicts": [],
            "verdict_counts": _verdict_counts([]),
            "cached_calls": 0,
        }
    projected = len(samples) * PROJECTED_COST_PER_CALL_USD
    if projected > budget_usd:
        raise RuntimeError(
            f"budget guard: projected {projected:.2f} USD > configured {budget_usd:.2f} USD"
        )
    role_spec = gateway.models.get("analyst").spec
    style_version = bible.style_guide.version if bible.style_guide else 0
    guide_block = style._style_guide_block(bible)
    prompt_version = settings.prompts_version
    calls: list[dict[str, Any]] = []
    verdicts: list[dict[str, Any]] = []
    findings: list[AuditFinding] = []
    for sample in samples:
        key = style.style_sample_key(
            sample,
            work_id=work.id,
            prompt=prompt,
            prompt_version=prompt_version,
            role_spec=role_spec,
            style_guide_version=style_version,
            style_guide=guide_block,
        )
        messages = style.build_style_messages(
            sample, bible, prompt, target_language=work.target_language
        )
        verdict, call = await gateway.complete(
            session=session,
            role="analyst",
            messages=messages,
            schema=style.StyleAuditVerdict,
            idempotency_key=key,
            prompt_version=prompt_version,
            bible_version=bible.version,
        )
        await session.commit()
        calls.append(
            {
                "role": call.role,
                "model": call.model,
                "prompt_version": call.prompt_version,
                "input_tokens": call.input_tokens,
                "output_tokens": call.output_tokens,
                "reasoning_tokens": call.reasoning_tokens,
                "cost_usd": call.cost_usd,
                "latency_ms": call.latency_ms,
                "status": call.status,
                "replayed": int(call.id) <= after_id,
                "prev": sample.prev_index,
                "next": sample.next_index,
            }
        )
        verdicts.append(
            {
                "prev": sample.prev_index,
                "next": sample.next_index,
                "drift": verdict.drift,
                "severity": verdict.severity,
                "confidence": verdict.confidence,
                "observations": list(verdict.observations),
            }
        )
        if verdict.drift and verdict.severity != "none":
            findings.append(
                AuditFinding(
                    kind="style_drift",
                    entity_id=None,
                    segment_id=None,
                    details=(
                        f"{label} {sample.prev_index}->{sample.next_index} : "
                        f"drift {verdict.severity} ({verdict.confidence:.2f})"
                    ),
                )
            )
    return {
        "label": label,
        "count": len(samples),
        "projected_cost_usd": projected,
        "calls": calls,
        "verdicts": verdicts,
        "verdict_counts": _verdict_counts(verdicts),
        "cached_calls": sum(1 for call in calls if call["replayed"]),
        "findings": _findings_dict(findings),
    }


async def evaluate_work(
    work_id: str,
    settings: Any,
    gateway: Any,
    *,
    prompt: str,
    with_llm: bool,
    date: str,
) -> dict[str, Any]:
    engine = make_engine(settings)
    sessions = make_session_factory(engine)
    try:
        async with sessions() as session:
            work = await load_work(session, work_id)
            if work is None:
                raise RuntimeError(f"work not found: {work_id}")
            bible = await load_bible(session, work_id)
            if bible is None:
                raise RuntimeError(f"bible not found: {work_id}")
            segment_ids = [seg.id for chapter in work.chapters for seg in chapter.segments]
            finals = await load_final_translation_rows(session, segment_ids)
            texts = {sid: value[1] for sid, value in finals.items()}
            profile = get_profile(work.target_language)

            chapter_metrics = {
                chapter.index: style.chapter_style_metrics(chapter.segments, texts, profile)
                for chapter in work.chapters
            }
            chapter_rows = (
                await session.execute(
                    select(ChapterRow.id, ChapterRow.index, ChapterRow.arc_id).where(
                        ChapterRow.work_id == work_id
                    )
                )
            ).all()
            arc_rows = (
                await session.execute(
                    select(ArcRow.id, ArcRow.index, ArcRow.name).where(
                        ArcRow.work_id == work_id
                    )
                )
            ).all()
            arc_units = _arc_units(chapter_rows, arc_rows, chapter_metrics)
            chapter_units = _chapter_units(work, chapter_metrics)

            arc_z = _z_table(
                arc_units,
                z_threshold=settings.style_drift_z,
                min_units=settings.style_drift_min_arcs,
            )
            chapter_z = _z_table(
                chapter_units,
                z_threshold=settings.style_drift_z,
                min_units=settings.style_drift_min_arcs,
            )
            # Production verdicts (same call as the pipeline) for the arc interval.
            arc_drifts = style.detect_style_drift(
                arc_units,
                z_threshold=settings.style_drift_z,
                min_arcs=settings.style_drift_min_arcs,
            )
            chapter_drifts = style.detect_style_drift(
                chapter_units,
                z_threshold=settings.style_drift_z,
                min_arcs=settings.style_drift_min_arcs,
            )

            arc_samples = style.sample_style_boundaries(
                work,
                finals,
                segments=settings.style_audit_segments,
                min_chars=settings.style_audit_min_chars,
                max_pairs=settings.style_audit_max_pairs,
            )
            chapter_samples = _chapter_samples(
                work,
                finals,
                segments=settings.style_audit_segments,
                min_chars=settings.style_audit_min_chars,
                max_pairs=settings.style_audit_max_pairs,
            )

            before = await _mark(sessions)
            empty_llm: dict[str, Any] = {
                "label": "",
                "count": 0,
                "calls": [],
                "verdicts": [],
                "verdict_counts": _verdict_counts([]),
                "cached_calls": 0,
                "findings": [],
            }
            arc_llm = {**empty_llm, "label": "arc"}
            chapter_llm = {**empty_llm, "label": "chapter"}
            if with_llm:
                arc_llm = await _run_samples(
                    session,
                    work,
                    bible,
                    settings,
                    gateway,
                    finals,
                    arc_samples,
                    prompt=prompt,
                    label="arc",
                    budget_usd=settings.budget_usd,
                    after_id=before,
                )
                chapter_llm = await _run_samples(
                    session,
                    work,
                    bible,
                    settings,
                    gateway,
                    finals,
                    chapter_samples,
                    prompt=prompt,
                    label="chapter",
                    budget_usd=settings.budget_usd,
                    after_id=before,
                )
            usage = await _usage_since(sessions, before)

            return {
                "work_id": work.id,
                "date": date,
                "run_id": RUN_ID,
                "title": work.title,
                "source_language": work.source_language,
                "target_language": work.target_language,
                "chapters": len(work.chapters),
                "segments": len(segment_ids),
                "final_segments": len(finals),
                "style_guide_version": bible.style_guide.version if bible.style_guide else 0,
                "thresholds": {
                    "style_drift_z": settings.style_drift_z,
                    "style_drift_min_arcs": settings.style_drift_min_arcs,
                    "style_audit_max_pairs": settings.style_audit_max_pairs,
                    "style_audit_segments": settings.style_audit_segments,
                    "style_audit_min_chars": settings.style_audit_min_chars,
                },
                "arcs": [_metrics_dict(unit) for unit in arc_units],
                "arc_z": arc_z.as_dict(),
                "arc_drifts": arc_drifts,
                "arc_findings": _findings_dict(style.style_drift_findings(arc_drifts)),
                "chapters_metrics": [_metrics_dict(unit) for unit in chapter_units],
                "chapter_z": chapter_z.as_dict(),
                "chapter_drifts": chapter_drifts,
                "chapter_findings": _findings_dict(style.style_drift_findings(chapter_drifts)),
                "arc_interval": {
                    "samples": _sample_pairs(arc_samples),
                    "llm": arc_llm,
                },
                "chapter_interval": {
                    "samples": _sample_pairs(chapter_samples),
                    "llm": chapter_llm,
                },
                "llm_usage": usage,
                "llm_summary": {
                    "new_calls": usage["calls"],
                    "cost_usd": usage["cost_usd"],
                    "latency_ms": usage["latency_ms"],
                    "verdict_calls": (
                        len(arc_llm["verdicts"]) + len(chapter_llm["verdicts"])
                    ),
                    "cached_calls": (
                        arc_llm["cached_calls"] + chapter_llm["cached_calls"]
                    ),
                    "arc_drift_verdicts": arc_llm["verdict_counts"]["drift"],
                    "chapter_drift_verdicts": chapter_llm["verdict_counts"]["drift"],
                    "chapter_minor": chapter_llm["verdict_counts"]["minor"],
                    "chapter_major": chapter_llm["verdict_counts"]["major"],
                },
            }
    finally:
        await engine.dispose()


async def run(args: argparse.Namespace) -> int:
    base_settings = get_settings()
    engine = make_engine(base_settings)
    sessions = make_session_factory(engine)
    try:
        async with sessions() as session:
            settings = await effective_settings(session, base_settings)
            models = await effective_models(session)
    finally:
        await engine.dispose()
    if not settings.style_audit_enabled and args.with_llm:
        print("style_audit_enabled=false: LLM stage skipped", file=sys.stderr)
        args.with_llm = False
    prompt = style.load_style_audit_prompt(settings.prompts_dir, settings.prompts_version)
    gateway = build_gateway(settings, models, sessions, run_id=RUN_ID)

    out_dir = Path(args.artifacts_dir) / "style-drift"
    out_dir.mkdir(parents=True, exist_ok=True)
    reports: dict[str, Any] = {}
    for work_id in args.works:
        report = await evaluate_work(
            work_id,
            settings,
            gateway,
            prompt=prompt,
            with_llm=args.with_llm,
            date=args.date,
        )
        work_dir = out_dir / work_id
        work_dir.mkdir(parents=True, exist_ok=True)
        path = work_dir / f"{args.date}.json"
        _write_json(path, report)
        reports[work_id] = report
        print(f"wrote {path}")

    combined = {
        "date": args.date,
        "run_id": RUN_ID,
        "prompt_version": settings.prompts_version,
        "prompt_file": "prompts/v5/style_audit.md",
        "works": reports,
        "totals": {
            "llm_calls": sum(report["llm_usage"]["calls"] for report in reports.values()),
            "llm_verdict_calls": sum(
                report["llm_summary"]["verdict_calls"] for report in reports.values()
            ),
            "llm_cached_calls": sum(
                report["llm_summary"]["cached_calls"] for report in reports.values()
            ),
            "llm_drift_verdicts": sum(
                report["llm_summary"]["arc_drift_verdicts"]
                + report["llm_summary"]["chapter_drift_verdicts"]
                for report in reports.values()
            ),
            "llm_minor": sum(
                report["llm_summary"]["chapter_minor"] for report in reports.values()
            ),
            "llm_major": sum(
                report["llm_summary"]["chapter_major"] for report in reports.values()
            ),
            "cost_usd": sum(report["llm_usage"]["cost_usd"] for report in reports.values()),
            "arc_samples": sum(len(report["arc_interval"]["samples"]) for report in reports.values()),
            "chapter_samples": sum(
                len(report["chapter_interval"]["samples"]) for report in reports.values()
            ),
            "arc_drifts": sum(len(report["arc_drifts"]) for report in reports.values()),
            "chapter_drifts": sum(len(report["chapter_drifts"]) for report in reports.values()),
        },
    }
    combined_path = out_dir / f"{args.date}.json"
    _write_json(combined_path, combined)
    print(f"wrote {combined_path}")
    print(json.dumps(combined["totals"], ensure_ascii=True))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Measure the style-drift stage on pilot corpora.")
    parser.add_argument("--works", nargs="+", default=["wpilot", "wwitness"])
    parser.add_argument("--artifacts-dir", default="artifacts")
    parser.add_argument("--date", default="2026-12-02")
    parser.add_argument("--no-llm", action="store_true", help="deterministic metrics only")
    args = parser.parse_args()
    args.with_llm = not args.no_llm
    return asyncio.run(run(args))


if __name__ == "__main__":
    sys.exit(main())
