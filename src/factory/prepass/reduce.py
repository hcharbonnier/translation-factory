"""Pré-passe, phase reduce : résolution d'entités, fréquences, 1re apparition.

Règles d'abord (regroupement exact sur la forme normalisée), puis validation LLM
(rôle `analyst`) des regroupements ambigus (même forme, types en conflit).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import Alias, CharacterFact, Entity
from factory.llm.gateway import LlmGateway, idempotency_key
from factory.models.bible import EntityType
from factory.models.ir import Work
from factory.models.prepass import ChapterExtraction, TypeResolution


@dataclass
class ResolvedEntity:
    canonical_form: str
    type: EntityType
    first_chapter: int
    revealed_at_chapter: int
    frequency: int
    chapters: list[int] = field(default_factory=list)


@dataclass
class _Mention:
    form: str
    type: EntityType
    chapter: int
    role: str


def entity_id(work_id: str, canonical_form: str) -> str:
    """ID d'entité stable et borné, dérivé de la forme canonique (pas de texte brut)."""
    digest = hashlib.sha256(canonical_form.encode("utf-8")).hexdigest()[:16]
    return f"{work_id}.e{digest}"


def _normalize(zh: str) -> str:
    return "".join(zh.split())


def _collect_mentions(extractions: dict[int, ChapterExtraction]) -> list[_Mention]:
    mentions: list[_Mention] = []
    for chapter_index in sorted(extractions):
        for ent in extractions[chapter_index].entities:
            mentions.append(_Mention(form=ent.form, type=ent.type, chapter=chapter_index, role=ent.role))
    return mentions


def group_by_form(mentions: list[_Mention]) -> dict[str, list[_Mention]]:
    groups: dict[str, list[_Mention]] = {}
    for m in mentions:
        groups.setdefault(_normalize(m.form), []).append(m)
    return groups


def is_ambiguous(group: list[_Mention]) -> bool:
    """Ambiguïté : même forme, mais types en conflit entre chapitres."""
    return len({m.type for m in group}) > 1


async def resolve_entities(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    extractions: dict[int, ChapterExtraction],
    *,
    prompt_version: str,
    model: str,
) -> list[ResolvedEntity]:
    mentions = _collect_mentions(extractions)
    groups = group_by_form(mentions)
    resolved: list[ResolvedEntity] = []
    for zh, group in groups.items():
        types = {m.type for m in group}
        if len(types) == 1:
            etype = next(iter(types))
        else:
            etype = await _validate_type(gateway, session, work, zh, group, prompt_version, model)
        chapters = sorted({m.chapter for m in group})
        first = chapters[0]
        resolved.append(
            ResolvedEntity(
                canonical_form=zh,
                type=etype,
                first_chapter=first,
                revealed_at_chapter=first,
                frequency=len(chapters),
                chapters=chapters,
            )
        )
    # Ordre décroissant de fréquence (stabilité : puis forme canonique).
    resolved.sort(key=lambda e: (-e.frequency, e.canonical_form))
    return resolved


async def _validate_type(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    zh: str,
    group: list[_Mention],
    prompt_version: str,
    model: str,
) -> EntityType:
    types = sorted({m.type.value for m in group})
    messages = [
        {
            "role": "system",
            "content": (
                "Tu résous une entité ambiguë d'une œuvre narrative. Une même forme "
                "apparaît avec plusieurs types. Choisis le type le plus probable."
            ),
        },
        {"role": "user", "content": f"Forme : {zh}. Types observés : {types}."},
    ]
    key = idempotency_key("reduce-type", work.id, _normalize(zh), prompt_version, model)
    decision, _call = await gateway.complete(
        session=session,
        role="analyst",
        messages=messages,
        schema=TypeResolution,
        idempotency_key=key,
        prompt_version=prompt_version,
        temperature=0.0,
    )
    return decision.type


async def persist_entities(
    session: AsyncSession, work: Work, entities: list[ResolvedEntity]
) -> None:
    """Persiste les entités et alias (idempotent).

    Les alias et faits sont re-dérivés (remplacés) ; les entités sont upsertées et
    les décisions de terminologie (append-only) sont préservées.
    """
    existing_ids = (
        (await session.execute(select(Entity.id).where(Entity.work_id == work.id))).scalars().all()
    )
    if existing_ids:
        await session.execute(delete(Alias).where(Alias.entity_id.in_(existing_ids)))
        await session.execute(delete(CharacterFact).where(CharacterFact.entity_id.in_(existing_ids)))
        await session.flush()

    for ent in entities:
        eid = entity_id(work.id, ent.canonical_form)
        existing = await session.get(Entity, eid)
        if existing is None:
            session.add(
                Entity(
                    id=eid,
                    work_id=work.id,
                    type=ent.type.value,
                    canonical_form=ent.canonical_form,
                    first_chapter=ent.first_chapter,
                    revealed_at_chapter=ent.revealed_at_chapter,
                )
            )
        else:
            existing.type = ent.type.value
            existing.canonical_form = ent.canonical_form
            existing.first_chapter = ent.first_chapter
            existing.revealed_at_chapter = ent.revealed_at_chapter
        session.add(
            Alias(
                entity_id=eid,
                alias_form=ent.canonical_form,
                from_chapter=min(ent.chapters),
                to_chapter=max(ent.chapters),
                frequency=ent.frequency,
            )
        )
    await session.flush()


async def persist_facts(
    session: AsyncSession, work: Work, extractions: dict[int, ChapterExtraction]
) -> None:
    """Persiste les faits de personnages (idempotent : pas de doublon entité + fait)."""
    existing = (await session.execute(select(CharacterFact))).scalars().all()
    seen = {(f.entity_id, f.fact) for f in existing}
    for chapter_index in sorted(extractions):
        for fact in extractions[chapter_index].facts:
            eid = entity_id(work.id, fact.entity)
            if (eid, fact.fact) in seen:
                continue
            session.add(
                CharacterFact(
                    entity_id=eid,
                    fact=fact.fact,
                    revealed_at_chapter=chapter_index,
                )
            )
            seen.add((eid, fact.fact))
    await session.flush()
