"""Banc d'essai interne (M2 + C2.4) : échantillon stratifié + extrapolation + sondes.

Exécute le pipeline de traduction sur un échantillon **stratifié** par type de
segment (dialogues, action, poésie, système, lore dense — protocole `AGENTS.md`)
et extrapole coût, durée et volume d'appels à l'œuvre entière. Les sondes de
contamination (`evaluation/contamination.py`) mesurent si le modèle *reconnaît*
l'œuvre plutôt qu'il ne la traduit ; l'opérateur déclare l'œuvre témoin peu
diffusée (`is_witness`) — sinon la mesure peut refléter une mémorisation.
Critère M2 : banc d'essai passé, coût et durée extrapolés (pilote 100 chapitres).
"""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.config import Settings
from factory.context.alias_index import AliasIndex
from factory.db import persist
from factory.db.orm import LlmCall
from factory.evaluation.contamination import ContaminationReport, run_contamination_probe
from factory.llm.gateway import LlmGateway
from factory.llm.roles import ModelsConfig
from factory.models.ir import Chapter, Segment, SegmentType, Work
from factory.translation import pipeline as translation_pipeline

DEFAULT_SAMPLE_SIZE = 10
DEFAULT_PROBE_SIZE = 5

# Strates d'échantillonnage (protocole `AGENTS.md` : dialogues, action, poésie,
# lore dense). `lore` = narration dense en entités connues — densité mesurée par
# la table d'alias (Aho-Corasick), pas par une heuristique de langue : neutre
# vis-à-vis du multilingue (voir `AGENTS.md`, conventions de travail).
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
    """Allocation entière par plus fort reste (déterministe, par nom de strate)."""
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
    """Échantillon de chapitres stratifié par type de segment (C2.4).

    Remplace le bloc contigu `_sample_work` : chaque strate est servie par ses
    chapitres les plus denses, le reliquat prend les chapitres les plus fournis.
    Déterministe : tri par densité puis index de chapitre.
    """
    chapters = sorted(work.chapters, key=lambda c: c.index)
    if sample_size >= len(chapters):
        sampled = chapters
    else:
        per_chapter = {c.index: chapter_strata(c, alias_index) for c in chapters}
        weights = {
            s: sum(counts.get(s, 0) for counts in per_chapter.values()) for s in STRATA
        }
        quotas = _alloc_quotas(weights, sample_size)
        picked: set[int] = set()
        for stratum in STRATA:
            already = sum(1 for i in picked if per_chapter[i].get(stratum, 0) > 0)
            ranked = sorted(
                (
                    c
                    for c in chapters
                    if c.index not in picked and per_chapter[c.index].get(stratum, 0) > 0
                ),
                key=lambda c: (-per_chapter[c.index].get(stratum, 0), c.index),
            )
            for chapter in ranked:
                if already >= quotas[stratum]:
                    break
                picked.add(chapter.index)
                already += 1
        # Reliquat : chapitres les plus fournis en segments.
        for chapter in sorted(chapters, key=lambda c: (-len(c.segments), c.index)):
            if len(picked) >= sample_size:
                break
            picked.add(chapter.index)
        sampled = [c for c in chapters if c.index in picked][:sample_size]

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
    """Segments sondeables (au moins une entité connue), tri déterministe."""
    with_entities = [
        seg
        for chapter in work.chapters
        for seg in chapter.segments
        if alias_index.entities_in(seg.source_text)
    ]
    with_entities.sort(key=lambda s: (s.chapter_index, s.id))
    return with_entities[:probe_size]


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

    def warnings(self) -> list[str]:
        out = [] if self.contamination is None else list(self.contamination.warnings)
        if self.chapters_tested == 0:
            out.append("aucun chapitre échantillonné : extrapolation non fiable")
        return out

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
        if self.contamination is not None:
            lines.append("  " + self.contamination.summary().replace("\n", "\n  "))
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
) -> BenchResult:
    """Banc stratifié + sondes de contamination, extrapolation à l'œuvre entière."""
    total_chapters = len(work.chapters)
    bible = await persist.load_bible(session, work.id)
    alias_index = (
        AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
        if bible is not None
        else AliasIndex([])
    )
    decisions = {d.entity_id: d for d in bible.decisions} if bible is not None else {}
    sampled, strata = sample_stratified(work, alias_index, sample_size)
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

    contamination = None
    probes = _probe_segments(sampled, alias_index, probe_size)
    if probes:
        contamination = await run_contamination_probe(
            gateway,
            session,
            segments=probes,
            alias_index=alias_index,
            decisions=decisions,
            target_language=work.target_language,
            translator_model=models.get("translator").spec,
            judge_model=models.get("judge").spec,
            prompt_version=settings.prompts_version,
            is_witness=is_witness,
        )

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
        strata=strata,
        est_cost_usd=cost_usd * scale,
        est_duration_s=duration_s * scale,
        est_llm_calls=int(round(llm_calls * scale)),
        contamination=contamination,
        is_witness=is_witness,
    )
