"""Pré-passe, guide de style (rôle `analyst`) : voix, temps, registre, conventions.

Un seul appel LLM sur l'œuvre (distribution des registres + extraits). Append-only :
une nouvelle version si le contenu change. Le schéma JSON est dérivé du modèle Pydantic.
"""

from __future__ import annotations

from collections import Counter

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import StyleGuide
from factory.languages import get_profile
from factory.llm.gateway import CallPlan, LlmGateway, idempotency_key
from factory.models.ir import Work
from factory.models.prepass import ChapterExtraction, StyleGuideContent


def build_system_prompt(source_language: str = "zh-s", target_language: str = "fr") -> str:
    src = get_profile(source_language).name
    tgt = get_profile(target_language).name
    conventions = ""
    if source_language.startswith("zh"):
        conventions = (
            " la convention pour les chengyu (expressions de quatre caractères), "
            "la poésie, les onomatopées,"
        )
    elif source_language == "ja":
        conventions = (
            " la convention pour les suffixes honorifiques (-san, -sama, -kun, -chan…), "
            "les onomatopées (gitaigo/giongo),"
        )
    return (
        f"Tu rédiges le guide de style d'un pipeline de traduction d'une œuvre en {src} vers "
        f"{tgt}. À partir des registres et des extraits fournis, définis : la voix narrative, le "
        "temps de narration, le registre par type de scène (dialogue, narration, poème, message "
        f"système){conventions} et les messages système. Langue de sortie : les libellés du "
        f"guide (voix, registres, conventions) sont rédigés en {tgt}. "
        "Réponds UNIQUEMENT en JSON conforme au schéma."
    )


def _register_distribution(extractions: dict[int, ChapterExtraction]) -> dict[str, int]:
    counter: Counter[str] = Counter()
    for ext in extractions.values():
        counter[ext.register_info.dominant] += 1
    return dict(counter.most_common())


def build_style_messages(
    work: Work, extractions: dict[int, ChapterExtraction]
) -> list[dict[str, str]]:
    dist = _register_distribution(extractions)
    samples = [
        f"Chapitre {idx} (registre {extractions[idx].register_info.dominant}) : {extractions[idx].summary}"
        for idx in sorted(extractions)[:3]
    ]
    user = (
        f"Œuvre : {work.title}\n"
        f"Distribution des registres : {dist}\n"
        f"Extraits :\n" + "\n".join(samples)
    )
    return [
        {
            "role": "system",
            "content": build_system_prompt(work.source_language, work.target_language),
        },
        {"role": "user", "content": user},
    ]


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
    key = idempotency_key("style", work.id, prompt_version, model)
    messages = build_style_messages(work, extractions)
    replays = (
        [
            CallPlan(
                role="analyst",
                messages=messages,
                key=idempotency_key("style", work.id, prompt_version, model_plain),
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
