"""Pre-pass, style guide (role `analyst`): voice, tense, register, conventions.

A single LLM call over the work (register distribution + excerpts). Append-only:
a new version if the content changes. The JSON schema is derived from the Pydantic model.
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import StyleGuide
from factory.languages import get_profile
from factory.llm.client import CallPlan, LlmGateway, idempotency_key
from factory.models.ir import SegmentType, Work
from factory.models.prepass import ChapterExtraction, StyleGuideContent


def build_system_prompt(source_language: str = "zh-s", target_language: str = "fr") -> str:
    """Style guide prompt -- **neutral** rendering (D-6).

    The conventions are those of the schema (`idioms_fixed_expressions`,
    `address_and_names`...), never a hard-coded linguistic rule per language
    (invariant: every linguistic rule lives in `factory/languages.py`).
    """
    src = get_profile(source_language).name
    tgt = get_profile(target_language).name
    return (
        f"Tu rédiges le style guide d'un pipeline de traduction d'une œuvre en {src} vers "
        f"{tgt}. À partir des registres, des résumés et des extraits source fournis, définis : "
        "la voix narrative, le temps de narration, le registre par type de scène (dialogue, "
        "narration, poème, message système), les expressions idiomatiques et figées "
        "(`idioms_fixed_expressions`), la poésie, les onomatopées, les messages système, "
        "et les noms et formes d'appel (`address_and_names` : tutoiement, honorifiques, "
        "auto-désignations). Output language: les libellés du guide (voix, registres, "
        f"conventions) sont rédigés en {tgt}. "
        "Réponds UNIQUEMENT en JSON conforme au schéma."
    )


def _register_distribution(extractions: dict[int, ChapterExtraction]) -> dict[str, int]:
    counter: Counter[str] = Counter()
    for ext in extractions.values():
        counter[ext.register_info.dominant] += 1
    return dict(counter.most_common())


#: Version of the style guide writer input format (idempotency keys).
#:
#: Like `MAP_INPUT_VERSION`: the prompt and its sample are built in code,
#: without a versioned file -- without this version, changing the sampling would
#: not change the keys and the cache would serve a guide produced by another
#: input format (invariant 6).
#:
#: - `1` = 3 excerpts, the first 3 chapters (start-of-work bias);
#: - `2` = sample stratified by dominant register, spread over the work (R15);
#: - `3` = + inherited guide from a series work as input (enrichment rather
#:   than rewriting -- the stylistic base is that of the series, invariant 2).
#: - `4` = + stratified **source** excerpts (`segment_id`, D-6) in addition to
#:   the summaries; neutral schema labels (`idioms_fixed_expressions`,
#:   `address_and_names`).
STYLE_INPUT_VERSION = 4

#: Maximum number of excerpts (chapter summaries) provided to the guide writer.
#: R15: 3 excerpts (the first 3 chapters) cover neither the register
#: distribution nor the length of the work -- the guide was written on a biased
#: sample.
STYLE_SAMPLE_LIMIT = 12

#: Stratified **source** excerpts (D-6): 3 to 6, with their `segment_id`.
STYLE_EXCERPT_LIMIT = 6
STYLE_EXCERPT_CHARS = 200


def _spread(values: list[int], take: int) -> list[int]:
    """`take` values spread evenly over `values` (start and end included)."""
    if take >= len(values):
        return list(values)
    if take <= 1:
        return [values[0]] if values else []
    step = (len(values) - 1) / (take - 1)
    return [values[round(i * step)] for i in range(take)]


def sample_chapters(
    extractions: dict[int, ChapterExtraction], limit: int = STYLE_SAMPLE_LIMIT
) -> list[int]:
    """Chapter sample for the style guide (R15): stratified, spread, deterministic.

    Stratified by dominant register (the guide must cover every register of the
    work), spread within each stratum (start, middle, end -- not only the first
    chapters), completed if needed by an even spread over the whole. Always
    sorted ascending, never more than `limit` chapters.
    """
    by_register: dict[str, list[int]] = {}
    for idx in sorted(extractions):
        by_register.setdefault(extractions[idx].register_info.dominant, []).append(idx)
    registers = sorted(by_register, key=lambda r: (-len(by_register[r]), r))
    if not registers or limit <= 0:
        return []
    picked: set[int] = set()
    per_register = max(1, limit // len(registers))
    for register in registers:
        for idx in _spread(by_register[register], per_register):
            if len(picked) < limit:
                picked.add(idx)
    if len(picked) < limit:
        remaining = [idx for idx in sorted(extractions) if idx not in picked]
        picked.update(_spread(remaining, limit - len(picked)))
    return sorted(picked)


def source_excerpts(
    work: Work, extractions: dict[int, ChapterExtraction], limit: int = STYLE_EXCERPT_LIMIT
) -> list[str]:
    """Stratified source excerpts with `segment_id` (D-6, deterministic).

    One excerpt per chapter of the stratified sample (registers spread over the
    work), taken from the longest segment of the chapter -- the most
    representative; 3 to 6 excerpts, never more.
    """
    chapters_by_index = {c.index: c for c in work.chapters}
    picked = _spread(sample_chapters(extractions), max(3, limit))
    lines: list[str] = []
    for idx in picked[:limit]:
        chapter = chapters_by_index.get(idx)
        if chapter is None:
            continue
        segments = [s for s in chapter.segments if s.type is not SegmentType.TITLE] or list(
            chapter.segments
        )
        if not segments:
            continue
        seg = max(segments, key=lambda s: s.char_count)
        text = seg.source_text[:STYLE_EXCERPT_CHARS].replace("\n", " ").strip()
        if text:
            lines.append(f"[{seg.id}] {text}")
    return lines


def build_style_messages(
    work: Work,
    extractions: dict[int, ChapterExtraction],
    inherited_content: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    dist = _register_distribution(extractions)
    samples = [
        f"Chapter {idx} (registre {extractions[idx].register_info.dominant}): {extractions[idx].summary}"
        for idx in sample_chapters(extractions)
    ]
    excerpts = source_excerpts(work, extractions)
    user = (
        f"Œuvre : {work.title}\n"
        f"Distribution des registres : {dist}\n"
        f"Extraits :\n" + "\n".join(samples)
    )
    if excerpts:
        user += "\nExtraits source (segment_id) :\n" + "\n".join(excerpts)
    if inherited_content:
        # Literary series: the reference work's guide is the **base** --
        # it is enriched and adapted to this volume, not rewritten.
        user = (
            "Guide de style hérité de l'œuvre précédente de la série "
            "(à conserver tel quel sauf adaptation à ce tome) :\n"
            + json.dumps(inherited_content, ensure_ascii=False, sort_keys=True)
            + "\n\n"
            + user
        )
    return [
        {
            "role": "system",
            "content": build_system_prompt(work.source_language, work.target_language),
        },
        {"role": "user", "content": user},
    ]


async def inherited_style_content(session: AsyncSession, work_id: str) -> dict[str, Any] | None:
    """Latest **inherited** guide of the work (copy from a series work), if present."""
    row = (
        (
            await session.execute(
                select(StyleGuide)
                .where(StyleGuide.work_id == work_id, StyleGuide.auteur == "inherited")
                .order_by(StyleGuide.version.desc())
            )
        )
        .scalars()
        .first()
    )
    return dict(row.content) if row is not None else None


async def build_style_guide(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    extractions: dict[int, ChapterExtraction],
    *,
    prompt_version: str,
    model: str,
    model_plain: str | None = None,
) -> StyleGuideContent:
    """Style guide (role `analyst`).

    `model_plain`: spec of the role **without reasoning trace** -- the fallback
    for a truncation (the trace can loop: w009, 21/10). It is a *different
    call*, so it carries its own idempotency key (invariant 6).
    """
    key = idempotency_key("style", work.id, f"in{STYLE_INPUT_VERSION}", prompt_version, model)
    messages = build_style_messages(
        work, extractions, inherited_content=await inherited_style_content(session, work.id)
    )
    replays = (
        [
            CallPlan(
                role="analyst",
                messages=messages,
                key=idempotency_key(
                    "style", work.id, f"in{STYLE_INPUT_VERSION}", prompt_version, model_plain
                ),
                thinking=False,
            )
        ]
        if model_plain and model_plain != model
        else []
    )
    content, _call = await gateway.complete_resilient(
        session=session,
        plan=CallPlan(role="analyst", messages=messages, key=key),
        schema=StyleGuideContent,
        prompt_version=prompt_version,
        replays=replays,
    )
    await _store_style_guide(session, work.id, content)
    return content


async def _store_style_guide(
    session: AsyncSession, work_id: str, content: StyleGuideContent
) -> None:
    existing = (
        (
            await session.execute(
                select(StyleGuide)
                .where(StyleGuide.work_id == work_id)
                .order_by(StyleGuide.version.desc())
            )
        )
        .scalars()
        .first()
    )
    if existing is not None and existing.content == content.model_dump(mode="json"):
        return
    version = (existing.version if existing is not None else 0) + 1
    session.add(
        StyleGuide(work_id=work_id, version=version, content=content.model_dump(mode="json"))
    )
    await session.flush()
