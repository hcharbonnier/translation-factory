"""Pré-passe, guide de style (rôle `analyst`) : voix, temps, registre, conventions.

Un seul appel LLM sur l'œuvre (distribution des registres + extraits). Append-only :
une nouvelle version si le contenu change. Le schéma JSON est dérivé du modèle Pydantic.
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
    """Prompt du guide de style — rendu **neutre** (D-6).

    Les conventions sont celles du schéma (`idioms_fixed_expressions`,
    `address_and_names`…), jamais une règle linguistique en dur par langue
    (invariant : toute règle linguistique vit dans `factory/languages.py`).
    """
    src = get_profile(source_language).name
    tgt = get_profile(target_language).name
    return (
        f"Tu rédiges le guide de style d'un pipeline de traduction d'une œuvre en {src} vers "
        f"{tgt}. À partir des registres, des résumés et des extraits source fournis, définis : "
        "la voix narrative, le temps de narration, le registre par type de scène (dialogue, "
        "narration, poème, message système), les expressions idiomatiques et figées "
        "(`idioms_fixed_expressions`), la poésie, les onomatopées, les messages système, "
        "et les noms et formes d'appel (`address_and_names` : tutoiement, honorifiques, "
        "auto-désignations). Langue de sortie : les libellés du guide (voix, registres, "
        f"conventions) sont rédigés en {tgt}. "
        "Réponds UNIQUEMENT en JSON conforme au schéma."
    )


def _register_distribution(extractions: dict[int, ChapterExtraction]) -> dict[str, int]:
    counter: Counter[str] = Counter()
    for ext in extractions.values():
        counter[ext.register_info.dominant] += 1
    return dict(counter.most_common())


#: Version du format d'entrée du rédacteur du guide de style (clés d'idempotence).
#:
#: Comme `MAP_INPUT_VERSION` : le prompt et son échantillon sont construits en
#: code, sans fichier versionné — sans cette version, changer l'échantillonnage
#: ne changerait pas les clés et le cache servirait un guide produit par un autre
#: format d'entrée (invariant 6).
#:
#: - `1` = 3 extraits, les 3 premiers chapitres (biais de début d'œuvre) ;
#: - `2` = échantillon stratifié par registre dominant, réparti sur l'œuvre (R15) ;
#: - `3` = + guide hérité d'une œuvre de série en entrée (enrichissement plutôt
#:   que réécriture — la base stylistique est celle de la série, invariant 2).
#: - `4` = + extraits **source** stratifiés (`segment_id`, D-6) en plus des
#:   résumés ; libellés de schéma neutres (`idioms_fixed_expressions`,
#:   `address_and_names`).
STYLE_INPUT_VERSION = 4

#: Nombre maximal d'extraits (résumés de chapitre) fournis au rédacteur du guide.
#: R15 : 3 extraits (les 3 premiers chapitres) ne couvrent ni la distribution des
#: registres ni la longueur de l'œuvre — le guide était rédigé sur un échantillon
#: biaisé.
STYLE_SAMPLE_LIMIT = 12

#: Extraits **source** stratifiés (D-6) : 3 à 6, avec leur `segment_id`.
STYLE_EXCERPT_LIMIT = 6
STYLE_EXCERPT_CHARS = 200


def _spread(values: list[int], take: int) -> list[int]:
    """`take` valeurs réparties régulièrement sur `values` (début et fin inclus)."""
    if take >= len(values):
        return list(values)
    if take <= 1:
        return [values[0]] if values else []
    step = (len(values) - 1) / (take - 1)
    return [values[round(i * step)] for i in range(take)]


def sample_chapters(
    extractions: dict[int, ChapterExtraction], limit: int = STYLE_SAMPLE_LIMIT
) -> list[int]:
    """Échantillon de chapitres pour le guide de style (R15) : stratifié, réparti, déterministe.

    Stratifié par registre dominant (le guide doit couvrir tous les registres de
    l'œuvre), réparti dans chaque strate (début, milieu, fin — pas seulement les
    premiers chapitres), complété au besoin par une répartition régulière sur
    l'ensemble. Toujours trié croissant, jamais plus de `limit` chapitres.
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
    """Extraits source stratifiés avec `segment_id` (D-6, déterministe).

    Un extrait par chapitre de l'échantillon stratifié (registres répartis sur
    l'œuvre), tiré du segment le plus long du chapitre — le plus représentatif ;
    3 à 6 extraits, jamais plus.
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
        f"Chapitre {idx} (registre {extractions[idx].register_info.dominant}) : {extractions[idx].summary}"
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
        # Série littéraire : le guide de l'œuvre de référence est la **base** —
        # on l'enrichit et on l'adapte à ce tome, on ne le réécrit pas.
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
    """Dernier guide **hérité** de l'œuvre (copie d'une œuvre de série), si présent."""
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
    """Guide de style (rôle `analyst`).

    `model_plain` : spec du rôle **sans trace de raisonnement** — le repli d'une
    troncature (la trace peut boucler : w009, 21/10). C'est un *appel
    différent*, il porte donc sa propre clé d'idempotence (invariant 6).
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
