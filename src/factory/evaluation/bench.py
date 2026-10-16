"""Banc d'essai interne (M2) : échantillon stratifié + extrapolation de coût.

Exécute le pipeline de traduction sur un bloc contigu de chapitres (représentatif,
continuité préservée) et extrapole coût, durée et volume d'appels à l'œuvre entière.
Critère M2 : banc d'essai passé, coût et durée extrapolés (pilote 100 chapitres).
"""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.config import Settings
from factory.db.orm import LlmCall
from factory.llm.gateway import LlmGateway
from factory.llm.roles import ModelsConfig
from factory.models.ir import Work
from factory.translation import pipeline as translation_pipeline

DEFAULT_SAMPLE_SIZE = 10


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
    est_cost_usd: float
    est_duration_s: float
    est_llm_calls: int

    def summary(self) -> str:
        return (
            f"banc d'essai : {self.chapters_tested}/{self.total_chapters} chapitres, "
            f"{self.segments_tested} segments\n"
            f"  qualité : {self.accepted} acceptés, {self.flagged} flaggés, {self.repairs} réparations\n"
            f"  LLM : {self.llm_calls} appels, {self.input_tokens} tokens in, "
            f"{self.output_tokens} tokens out, "
            f"{self.cost_usd:.4f} USD, {self.duration_s:.1f}s\n"
            f"  extrapolation ({self.total_chapters} chap.) : "
            f"{self.est_llm_calls} appels, {self.est_cost_usd:.4f} USD, {self.est_duration_s:.0f}s"
        )


def _sample_work(work: Work, sample_size: int, start_index: int = 1) -> Work:
    """Bloc contigu de chapitres (continuité préservée), à partir de `start_index`."""
    chapters = sorted(work.chapters, key=lambda c: c.index)
    sampled = [c for c in chapters if c.index >= start_index][:sample_size]
    return Work(
        id=work.id,
        title=work.title,
        author=work.author,
        source_language=work.source_language,
        target_language=work.target_language,
        source_file=work.source_file,
        source_sha256=work.source_sha256,
        chapters=sampled,
        arcs=work.arcs,
    )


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
    start_index: int = 1,
) -> BenchResult:
    """Exécute le banc d'essai sur un échantillon et extrapole à l'œuvre entière."""
    total_chapters = len(work.chapters)
    sampled = _sample_work(work, sample_size, start_index)
    chapters_tested = len(sampled.chapters)

    type_dist: Counter[str] = Counter()
    for chapter in sampled.chapters:
        for seg in chapter.segments:
            type_dist[seg.type.value] += 1

    start = time.perf_counter()
    result = await translation_pipeline.run_translation(
        session, session_factory, sampled, gateway, settings, models
    )
    duration_s = time.perf_counter() - start

    llm_calls, input_tokens, output_tokens, cost_usd = await _llm_stats(session, gateway.run_id or "")

    scale = total_chapters / chapters_tested if chapters_tested else 1.0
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
        est_cost_usd=cost_usd * scale,
        est_duration_s=duration_s * scale,
        est_llm_calls=int(round(llm_calls * scale)),
    )
