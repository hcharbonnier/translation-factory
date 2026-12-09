"""Internal bench (M2 + C2.4): stratified sample + extrapolation + probes.

Runs the translation pipeline on a sample **stratified** by segment type
(dialogues, action, poetry, system, dense lore - `AGENTS.md` protocol) and
extrapolates cost, duration and call volume to the whole work. The sample is a
**contiguous window** of chapters (narrative continuity: previous chapter
summary, last translated lines), chosen to cover the strata as well as possible.
The contamination probes (`evaluation/contamination.py`) measure whether the
model *recognizes* the work rather than translating it; the operator declares
the little-distributed witness work (`is_witness`) - otherwise the measure may
reflect memorization. The probe cost is counted **separately**
(`probe_cost_usd`): it must never pollute the pilot extrapolation (M2
criterion: bench passed, cost and duration extrapolated on the sample alone).
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.config import Settings
from factory.context.alias_index import AliasIndex
from factory.db import persist
from factory.db.orm import LlmCall
from factory.evaluation.contamination import ContaminationReport, run_contamination_probe
from factory.llm.client import LlmGateway, role_usage
from factory.llm.roles import SECOND_CHANCE_ROLE, ModelsConfig
from factory.models.ir import Chapter, Segment, SegmentType, Work
from factory.translation import pipeline as translation_pipeline

DEFAULT_SAMPLE_SIZE = 10
DEFAULT_PROBE_SIZE = 5

# Step progress (fine W6): payload `{phase, current, total, message}`.
ProgressFn = Callable[[dict[str, Any]], Awaitable[None]]


async def _report(
    progress: ProgressFn | None, phase: str, current: int, total: int, message: str = ""
) -> None:
    if progress is None:
        return
    payload: dict[str, Any] = {"phase": phase, "current": current, "total": total}
    if message:
        payload["message"] = message
    await progress(payload)

# Sampling strata (`AGENTS.md` protocol: dialogues, action, poetry, dense
# lore). `lore` = narration dense in known entities - density measured by the
# alias table (Aho-Corasick), not by a language heuristic: neutral with respect
# to multilingual support (see `AGENTS.md`, working conventions).
STRATA = ("dialogue", "action", "poetry", "system", "lore")
LORE_MENTION_THRESHOLD = 2


def segment_stratum(seg: Segment, entity_mentions: int) -> str:
    if seg.type == SegmentType.DIALOGUE:
        return "dialogue"
    if seg.type == SegmentType.POEM:
        return "poetry"
    if seg.type == SegmentType.SYSTEM:
        return "system"
    return "lore" if entity_mentions >= LORE_MENTION_THRESHOLD else "action"


def _entity_mentions(seg: Segment, alias_index: AliasIndex) -> int:
    return sum(alias_index.counts_by_entity(seg.source_text).values())


def chapter_strata(chapter: Chapter, alias_index: AliasIndex) -> Counter[str]:
    counts: Counter[str] = Counter()
    for seg in chapter.segments:
        counts[segment_stratum(seg, _entity_mentions(seg, alias_index))] += 1
    return counts


def _alloc_quotas(weights: dict[str, int], sample_size: int) -> dict[str, int]:
    """Integer allocation by largest remainder (deterministic, by stratum name)."""
    total = sum(weights.values())
    if total <= 0:
        return {s: 0 for s in STRATA}
    raw = {s: sample_size * weights[s] / total for s in STRATA}
    quotas = {s: int(raw[s]) for s in STRATA}
    remaining = sample_size - sum(quotas.values())
    order = sorted(STRATA, key=lambda s: (-(raw[s] - quotas[s]), s))
    for i in range(remaining):
        quotas[order[i % len(order)]] += 1
    return quotas


def sample_stratified(
    work: Work, alias_index: AliasIndex, sample_size: int
) -> tuple[Work, dict[str, int]]:
    """Contiguous window of chapters, chosen to cover the strata (C2.4).

    Narrative continuity (previous chapter summary, last translated lines -
    `Continuity` blocks) requires **contiguous** chapters: a sample of scattered
    chapters would leave these blocks empty and the bench repair/flag rates would
    not reflect production. The sample is therefore a contiguous window; the
    stratification (`AGENTS.md` protocol: dialogues, action, poetry, system,
    dense lore) applies to the segments of the window: among all possible
    windows, the one that best covers the strata quotas (`_alloc_quotas`, largest
    remainder) is kept.
    Deterministic: decreasing score, then the earliest window.
    """
    chapters = sorted(work.chapters, key=lambda c: c.index)
    k = min(sample_size, len(chapters))
    if k <= 0:
        sampled: list[Chapter] = []
    elif k == len(chapters):
        sampled = chapters
    else:
        per_chapter = [chapter_strata(c, alias_index) for c in chapters]
        weights = {s: sum(counts.get(s, 0) for counts in per_chapter) for s in STRATA}
        quotas = _alloc_quotas(weights, k)

        def score_at(i: int) -> tuple[int, int, int]:
            counts: Counter[str] = Counter()
            chapters_with: Counter[str] = Counter()
            for j in range(i, i + k):
                counts.update(per_chapter[j])
                for s in STRATA:
                    if per_chapter[j].get(s, 0):
                        chapters_with[s] += 1
            quota_fit = sum(min(chapters_with.get(s, 0), quotas[s]) for s in STRATA)
            distinct = sum(1 for s in STRATA if counts.get(s, 0) > 0)
            return quota_fit, distinct, sum(counts.values())

        best = max(range(len(chapters) - k + 1), key=lambda i: (*score_at(i), -i))
        sampled = chapters[best : best + k]

    def sampled_work() -> Work:
        return Work(
            id=work.id,
            title=work.title,
            author=work.author,
            source_language=work.source_language,
            target_language=work.target_language,
            source_file=work.source_file,
            source_sha256=work.source_sha256,
            chapters=sorted(sampled, key=lambda c: c.index),
            arcs=work.arcs,
        )

    strata: Counter[str] = Counter()
    for chapter in sampled:
        strata.update(chapter_strata(chapter, alias_index))
    return sampled_work(), dict(strata)


def _probe_segments(
    work: Work, alias_index: AliasIndex, probe_size: int
) -> list[Segment]:
    """Probeable segments (at least one known entity), distributed deterministically.

    Round-robin per chapter (one segment per chapter per round): avoids the
    "first segments of the sample" bias and spreads the probes over several
    chapters and strata. Within each chapter, the rarest strata of the sample go
    first; deterministic sort, no randomness.
    """
    if probe_size <= 0:
        return []
    rarity: Counter[str] = Counter()
    buckets: dict[int, list[Segment]] = {}
    for chapter in sorted(work.chapters, key=lambda c: c.index):
        segs = [s for s in chapter.segments if alias_index.entities_in(s.source_text)]
        if not segs:
            continue
        for seg in segs:
            rarity[segment_stratum(seg, _entity_mentions(seg, alias_index))] += 1
        buckets[chapter.index] = segs

    def rank(seg: Segment) -> tuple[int, str, int, str]:
        stratum = segment_stratum(seg, _entity_mentions(seg, alias_index))
        return (rarity[stratum], stratum, seg.index, seg.id)

    queues = {index: sorted(segs, key=rank) for index, segs in buckets.items()}
    picked: list[Segment] = []
    while len(picked) < probe_size and any(queues.values()):
        for index in sorted(queues):
            queue = queues[index]
            if queue and len(picked) < probe_size:
                picked.append(queue.pop(0))
    return picked


@dataclass
class BenchResult:
    work_id: str
    chapters_tested: int
    total_chapters: int
    segments_tested: int
    accepted: int
    flagged: int
    repairs: int
    llm_calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: float
    duration_s: float
    type_distribution: dict[str, int]
    strata: dict[str, int]
    est_cost_usd: float
    est_duration_s: float
    est_llm_calls: int
    contamination: ContaminationReport | None = None
    is_witness: bool = False
    # Contamination probes: counted separately, NEVER in `cost_usd` or in the
    # extrapolation (M2 cost pilot).
    probe_llm_calls: int = 0
    probe_cost_usd: float = 0.0
    # Second chance (flagged segments): segments whose published text comes from
    # the dedicated attempt, attempts run and role cost
    # (`second_chance_translator`, already included in `cost_usd`) - visible for
    # the cost extrapolation and the A/B ablation (`FACTORY_SECOND_CHANCE`).
    second_chance_used: int = 0
    second_chance_attempts: int = 0
    second_chance_cost_usd: float = 0.0

    def warnings(self) -> list[str]:
        out = [] if self.contamination is None else list(self.contamination.warnings)
        if self.chapters_tested == 0:
            out.append("aucun chapitre échantillonné : extrapolation non fiable")
        return out

    def as_dict(self) -> dict[str, object]:
        """Serialization of the result (persisted in `jobs.result`, webui API)."""
        return {
            "work_id": self.work_id,
            "chapters_tested": self.chapters_tested,
            "total_chapters": self.total_chapters,
            "segments_tested": self.segments_tested,
            "accepted": self.accepted,
            "flagged": self.flagged,
            "repairs": self.repairs,
            "llm_calls": self.llm_calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_usd": self.cost_usd,
            "duration_s": self.duration_s,
            "type_distribution": dict(self.type_distribution),
            "strata": dict(self.strata),
            "est_cost_usd": self.est_cost_usd,
            "est_duration_s": self.est_duration_s,
            "est_llm_calls": self.est_llm_calls,
            "contamination": (
                None
                if self.contamination is None
                else {
                    "segments_probed": self.contamination.segments_probed,
                    "substitution_drop": self.contamination.substitution_drop,
                    "reconstruction_score": self.contamination.reconstruction_score,
                    "reconstructed_names": list(self.contamination.reconstructed_names),
                    "is_witness": self.contamination.is_witness,
                    "warnings": list(self.contamination.warnings),
                }
            ),
            "is_witness": self.is_witness,
            "probe_llm_calls": self.probe_llm_calls,
            "probe_cost_usd": self.probe_cost_usd,
            "second_chance_used": self.second_chance_used,
            "second_chance_attempts": self.second_chance_attempts,
            "second_chance_cost_usd": self.second_chance_cost_usd,
            "warnings": self.warnings(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BenchResult:
        """Inverse of `as_dict()`: reads back a persisted report (`bench` job, webui/CLI).

        `warnings` are recomputed (computed field, never stored) and the tuples of
        the contamination report are converted back from the JSON lists.
        """
        raw = data.get("contamination")
        contamination = (
            None
            if raw is None
            else ContaminationReport(
                segments_probed=int(raw["segments_probed"]),
                substitution_drop=float(raw["substitution_drop"]),
                reconstruction_score=float(raw["reconstruction_score"]),
                reconstructed_names=tuple(raw["reconstructed_names"]),
                is_witness=bool(raw["is_witness"]),
                warnings=tuple(raw["warnings"]),
            )
        )
        return cls(
            work_id=str(data["work_id"]),
            chapters_tested=int(data["chapters_tested"]),
            total_chapters=int(data["total_chapters"]),
            segments_tested=int(data["segments_tested"]),
            accepted=int(data["accepted"]),
            flagged=int(data["flagged"]),
            repairs=int(data["repairs"]),
            llm_calls=int(data["llm_calls"]),
            input_tokens=int(data["input_tokens"]),
            output_tokens=int(data["output_tokens"]),
            cost_usd=float(data["cost_usd"]),
            duration_s=float(data["duration_s"]),
            type_distribution=dict(data["type_distribution"]),
            strata=dict(data["strata"]),
            est_cost_usd=float(data["est_cost_usd"]),
            est_duration_s=float(data["est_duration_s"]),
            est_llm_calls=int(data["est_llm_calls"]),
            contamination=contamination,
            is_witness=bool(data["is_witness"]),
            probe_llm_calls=int(data["probe_llm_calls"]),
            probe_cost_usd=float(data["probe_cost_usd"]),
            # Backward compatible: reports persisted before second chance do
            # not have these keys (default 0, never a KeyError on read-back).
            second_chance_used=int(data.get("second_chance_used", 0)),
            second_chance_attempts=int(data.get("second_chance_attempts", 0)),
            second_chance_cost_usd=float(data.get("second_chance_cost_usd", 0.0)),
        )

    def summary(self) -> str:
        strata = " · ".join(f"{k}={v}" for k, v in sorted(self.strata.items())) or "vide"
        lines = [
            f"banc d'essai : {self.chapters_tested}/{self.total_chapters} chapitres, "
            f"{self.segments_tested} segments",
            f"  strates : {strata}",
            f"  qualité : {self.accepted} acceptés, {self.flagged} flaggés, {self.repairs} réparations",
            f"  LLM : {self.llm_calls} appels, {self.input_tokens} tokens in, "
            f"{self.output_tokens} tokens out, "
            f"{self.cost_usd:.4f} USD, {self.duration_s:.1f}s",
            f"  extrapolation ({self.total_chapters} chap.) : "
            f"{self.est_llm_calls} appels, {self.est_cost_usd:.4f} USD, {self.est_duration_s:.0f}s",
        ]
        if self.second_chance_attempts:
            lines.append(
                f"  seconde chance : {self.second_chance_used} segment(s) retenus, "
                f"{self.second_chance_attempts} tentative(s), "
                f"{self.second_chance_cost_usd:.4f} USD"
            )
        if self.contamination is not None:
            lines.append("  " + self.contamination.summary().replace("\n", "\n  "))
            lines.append(
                f"  coût des sondes (hors extrapolation) : {self.probe_cost_usd:.4f} USD, "
                f"{self.probe_llm_calls} appels"
            )
        lines.extend(f"  ! {w}" for w in self.warnings())
        return "\n".join(lines)


async def _llm_stats(session: AsyncSession, run_id: str) -> tuple[int, int, int, float]:
    row = (
        (
            await session.execute(
                select(
                    func.count(LlmCall.id),
                    func.coalesce(func.sum(LlmCall.input_tokens), 0),
                    func.coalesce(func.sum(LlmCall.output_tokens), 0),
                    func.coalesce(func.sum(LlmCall.cost_usd), 0.0),
                ).where(LlmCall.run_id == run_id)
            )
        )
        .one()
    )
    return int(row[0]), int(row[1]), int(row[2]), float(row[3])


async def run_bench(
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    work: Work,
    gateway: LlmGateway,
    settings: Settings,
    models: ModelsConfig,
    *,
    sample_size: int = DEFAULT_SAMPLE_SIZE,
    is_witness: bool = False,
    probe_size: int = DEFAULT_PROBE_SIZE,
    progress: ProgressFn | None = None,
) -> BenchResult:
    """Stratified bench + contamination probes, extrapolation to the whole work.

    The LLM stats (`cost_usd`, `llm_calls`, tokens) are stopped **before** the
    probes: their cost is isolated in `probe_cost_usd`/`probe_llm_calls`, and
    `duration_s` measures exactly what `cost_usd` covers (the sample alone).
    `progress` (fine W6): the sample phase, then the translation progress of the
    sample, then the contamination probes and the extrapolation.
    """
    total_chapters = len(work.chapters)
    bible = await persist.load_bible(session, work.id)
    alias_index = (
        AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
        if bible is not None
        else AliasIndex([])
    )
    decisions = {d.entity_id: d for d in bible.decisions} if bible is not None else {}
    await _report(progress, "échantillon", 0, 1)
    sampled, strata = sample_stratified(work, alias_index, sample_size)
    chapters_tested = len(sampled.chapters)
    await _report(
        progress,
        "échantillon",
        1,
        1,
        f"{chapters_tested} chapitre(s) retenus sur {total_chapters}",
    )

    type_dist: Counter[str] = Counter()
    for chapter in sampled.chapters:
        for seg in chapter.segments:
            type_dist[seg.type.value] += 1

    start = time.perf_counter()
    # Second-chance cost of **this** report: delta on the shared `bench-{work_id}`
    # run - a re-executed report reports only its own calls (the three ablation
    # fields cover the same scope).
    _sc_llm_calls_before, sc_cost_before = await role_usage(
        session, run_id=gateway.run_id or "", role=SECOND_CHANCE_ROLE
    )
    result = await translation_pipeline.run_translation(
        session, session_factory, sampled, gateway, settings, models, progress=progress
    )
    duration_s = time.perf_counter() - start
    # Bench stats only: the probes that follow must not pollute `cost_usd` or
    # the extrapolation (M2 cost pilot).
    llm_calls, input_tokens, output_tokens, cost_usd = await _llm_stats(session, gateway.run_id or "")
    # Dedicated role logged in `llm_calls` (invariant 9) - already included in
    # `cost_usd`, isolated for the ablation.
    _sc_llm_calls, sc_cost_after = await role_usage(
        session, run_id=gateway.run_id or "", role=SECOND_CHANCE_ROLE
    )
    sc_cost_usd = sc_cost_after - sc_cost_before

    contamination = None
    probe_llm_calls = 0
    probe_cost_usd = 0.0
    probes = _probe_segments(sampled, alias_index, probe_size)
    if probes:
        await _report(progress, "sondes de contamination", 0, 1, f"{len(probes)} sonde(s)")
        contamination = await run_contamination_probe(
            gateway,
            session,
            segments=probes,
            alias_index=alias_index,
            decisions=decisions,
            source_language=work.source_language,
            target_language=work.target_language,
            translator_model=models.get("translator").spec,
            judge_model=models.get("judge").spec,
            prompt_version=settings.prompts_version,
            is_witness=is_witness,
            session_factory=session_factory,
            concurrency=settings.llm_phase_concurrency,
        )
        probe_calls, _probe_in, _probe_out, probe_total = await _llm_stats(
            session, gateway.run_id or ""
        )
        probe_llm_calls = probe_calls - llm_calls
        probe_cost_usd = probe_total - cost_usd
        await _report(progress, "sondes de contamination", 1, 1, f"{len(probes)} sonde(s)")

    await _report(progress, "extrapolation", 0, 1)
    scale = total_chapters / chapters_tested if chapters_tested else 1.0
    await _report(progress, "extrapolation", 1, 1, "calculée")
    return BenchResult(
        work_id=work.id,
        chapters_tested=chapters_tested,
        total_chapters=total_chapters,
        segments_tested=result.total_segments,
        accepted=result.total_accepted,
        flagged=result.total_flagged,
        repairs=result.total_repairs,
        llm_calls=llm_calls,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_usd=cost_usd,
        duration_s=duration_s,
        type_distribution=dict(type_dist),
        strata=strata,
        est_cost_usd=cost_usd * scale,
        est_duration_s=duration_s * scale,
        est_llm_calls=int(round(llm_calls * scale)),
        contamination=contamination,
        is_witness=is_witness,
        probe_llm_calls=probe_llm_calls,
        probe_cost_usd=probe_cost_usd,
        second_chance_used=result.total_second_chance,
        second_chance_attempts=result.total_second_chance_attempts,
        second_chance_cost_usd=sc_cost_usd,
    )
