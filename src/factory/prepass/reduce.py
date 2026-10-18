"""Pré-passe, phase reduce : résolution d'entités, variantes, fréquences, 1re apparition.

Regroupement en deux étages (toutes langues, aucune règle par paire) :

1. **Variante orthographique** (règle) : casse, espaces et apostrophes non
   significatifs — « Lin Daiyu » ≡ « LIN DAIYU » ≡ « LinDaiyu ».
2. **Variante par contenance** (validée par LLM, rôle `analyst`) : une forme
   courte contenue dans une forme longue (`黛玉` ⊂ `林黛玉`) peut être un surnom
   de la même entité — ou une entité distincte (`Han` ⊂ `Hannah`). Chaque fusion
   est décidée par le LLM, jamais par la règle (invariant 2 : la bible décide).

Puis résolution de type (règle d'abord, validation LLM des conflits), fréquences
et 1re apparition. La forme canonique est la surface la plus fréquente du
groupe (déterministe) ; toutes les surfaces du groupe deviennent des alias.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import AddressRule, Alias, CharacterFact, Entity, EntityRelation, SegmentRisk
from factory.llm.gateway import LlmGateway, idempotency_key
from factory.models.bible import EntityType
from factory.models.ir import Work
from factory.models.prepass import AliasResolution, ChapterExtraction, TypeResolution

# Bornes de coût de la validation de variantes (le reste reste non fusionné).
_MIN_VARIANT_LEN = 2
_MAX_VARIANT_VALIDATIONS = 100


@dataclass
class ResolvedEntity:
    canonical_form: str
    type: EntityType
    first_chapter: int
    revealed_at_chapter: int
    frequency: int
    chapters: list[int] = field(default_factory=list)
    # Toutes les surfaces du groupe (canonique incluse) → chapitres d'apparition.
    aliases: dict[str, list[int]] = field(default_factory=dict)


@dataclass
class _Mention:
    form: str
    type: EntityType
    chapter: int
    role: str


@dataclass
class _RelObs:
    """Observations d'une relation (couple + libellé) : chapitres et preuves."""

    chapters: list[int] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)


def entity_id(work_id: str, canonical_form: str) -> str:
    """ID d'entité stable et borné, dérivé de la forme canonique (pas de texte brut).

    Dérivé de la **clé compacte** : deux graphies d'une même surface
    (« Lin Daiyu » / « LIN DAIYU ») partagent le même ID — l'orthographe affichée
    peut évoluer sans cascade d'invalidation (invariant 6).
    """
    digest = hashlib.sha256(_compact(canonical_form).encode("utf-8")).hexdigest()[:16]
    return f"{work_id}.e{digest}"


def _compact(form: str) -> str:
    """Clé de variante orthographique : casse, espaces et apostrophes non significatifs.

    Neutre en langue : « Lin Daiyu » ≡ « LinDaiyu » ≡ « LIN DAIYU » ; « l'Ordre »
    ≡ « l’Ordre » ; « 林 黛 玉 » ≡ « 林黛玉 ».
    """
    form = form.replace("\u2019", "'").replace("\u02bc", "'")
    return re.sub(r"\s+", "", form).casefold()


def _collect_mentions(extractions: dict[int, ChapterExtraction]) -> list[_Mention]:
    mentions: list[_Mention] = []
    for chapter_index in sorted(extractions):
        for ent in extractions[chapter_index].entities:
            mentions.append(_Mention(form=ent.form, type=ent.type, chapter=chapter_index, role=ent.role))
    return mentions


def group_by_form(mentions: list[_Mention]) -> dict[str, list[_Mention]]:
    """Regroupement par variante orthographique (clé compacte)."""
    groups: dict[str, list[_Mention]] = {}
    for m in mentions:
        groups.setdefault(_compact(m.form), []).append(m)
    return groups


def is_ambiguous(group: list[_Mention]) -> bool:
    """Ambiguïté : même forme, mais types en conflit entre chapitres."""
    return len({m.type for m in group}) > 1


def variant_candidates(groups: dict[str, list[_Mention]]) -> list[tuple[str, str]]:
    """Paires (courte, longue) en contenance stricte — candidats de fusion.

    Unicité de la paire, tri déterministe par fréquence décroissante puis formes.
    Les formes trop courtes (1 caractère) sont exclues : bruit dans toutes les
    langues.
    """
    keys = sorted(groups)
    pairs: set[tuple[str, str]] = set()
    for short in keys:
        if len(short) < _MIN_VARIANT_LEN:
            continue
        for long in keys:
            if short != long and short in long:
                pairs.add((short, long))

    def rank(pair: tuple[str, str]) -> tuple[int, str, str]:
        short, long = pair
        freq = min(len(groups[short]), len(groups[long]))
        return (-freq, short, long)

    return sorted(pairs, key=rank)


def merge_groups(
    groups: dict[str, list[_Mention]], merge_map: dict[str, str]
) -> dict[str, list[_Mention]]:
    """Applique les fusions validées (union par forme canonique la plus longue)."""
    root: dict[str, str] = {k: k for k in groups}
    for short, long in merge_map.items():
        root[short] = root.get(long, long)
    # Écrasement des chemins : chaque forme rejoint la racine de sa cible.
    for key in list(root):
        seen: set[str] = set()
        target = root[key]
        while target in root and root[target] != target and target not in seen:
            seen.add(target)
            target = root[target]
        root[key] = target

    merged: dict[str, list[_Mention]] = {}
    for key, group in groups.items():
        merged.setdefault(root[key], []).extend(group)
    return merged


def _canonical_surface(group: list[_Mention]) -> str:
    """Surface canonique du groupe : la plus complète (nom entier), puis la plus
    fréquente — déterministe, indépendant de l'ordre d'ingestion.

    Ex. fusion `黛玉`/`林黛玉` : la forme longue (`林黛玉`) est canonique, la
    forme courte devient alias — la nomenclature romanise le nom complet.
    """
    counts: dict[str, int] = {}
    for m in group:
        counts[m.form] = counts.get(m.form, 0) + 1
    return sorted(counts.items(), key=lambda kv: (-len(_compact(kv[0])), -kv[1], kv[0]))[0][0]


async def resolve_variants(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    groups: dict[str, list[_Mention]],
    *,
    prompt_version: str,
    model: str,
) -> dict[str, str]:
    """Fusion par contenance validée par LLM (rôle `analyst`).

    Retourne `{forme courte: forme longue}` pour chaque fusion confirmée.
    Chaque paire est une décision unique et idempotente
    (`(work, paire, prompt_version, model)`) — jamais de fusion automatique
    (`Han` ⊂ `Hannah` n'est pas une variante).
    """
    merges: dict[str, str] = {}
    candidates = variant_candidates(groups)
    if len(candidates) > _MAX_VARIANT_VALIDATIONS:
        candidates = candidates[:_MAX_VARIANT_VALIDATIONS]
    for short, long in candidates:
        key = idempotency_key("reduce-alias", work.id, f"{short}->{long}", prompt_version, model)
        decision, _call = await gateway.complete(
            session=session,
            role="analyst",
            messages=_alias_messages(groups, short, long),
            schema=AliasResolution,
            idempotency_key=key,
            prompt_version=prompt_version,
            temperature=0.0,
        )
        if decision.same_entity:
            merges[short] = long
    return merges


def _alias_messages(
    groups: dict[str, list[_Mention]], short: str, long: str
) -> list[dict[str, str]]:
    def describe(key: str) -> str:
        group = groups[key]
        types = sorted({m.type.value for m in group})
        chapters = sorted({m.chapter for m in group})
        surfaces = sorted({m.form for m in group})
        return (
            f"formes {surfaces}, types {types}, "
            f"{len(chapters)} chapitre(s) {chapters[:12]}"
        )

    return [
        {
            "role": "system",
            "content": (
                "Tu résous des variantes de noms d'entités dans une œuvre narrative, "
                "quelle que soit la langue. Deux formes extraites peuvent désigner la "
                "même entité (surnom, forme abrégée, variante) ou deux entités "
                "distinctes (homonymes). Décide si les deux formes désignent la même "
                "entité."
            ),
        },
        {
            "role": "user",
            "content": (
                f"Forme courte : {describe(short)}.\n"
                f"Forme longue : {describe(long)}.\n"
                "S'agit-il de la même entité ?"
            ),
        },
    ]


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
    merge_map = await resolve_variants(
        gateway, session, work, groups, prompt_version=prompt_version, model=model
    )
    groups = merge_groups(groups, merge_map)
    resolved: list[ResolvedEntity] = []
    for _key, group in groups.items():
        types = {m.type for m in group}
        if len(types) == 1:
            etype = next(iter(types))
        else:
            canonical = _canonical_surface(group)
            etype = await _validate_type(gateway, session, work, canonical, group, prompt_version, model)
        chapters = sorted({m.chapter for m in group})
        first = chapters[0]
        aliases: dict[str, list[int]] = {}
        for m in group:
            aliases.setdefault(m.form, [])
            if m.chapter not in aliases[m.form]:
                aliases[m.form].append(m.chapter)
        for form in aliases:
            aliases[form].sort()
        resolved.append(
            ResolvedEntity(
                canonical_form=_canonical_surface(group),
                type=etype,
                first_chapter=first,
                revealed_at_chapter=first,
                frequency=len(chapters),
                chapters=chapters,
                aliases=aliases,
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
    key = idempotency_key("reduce-type", work.id, _compact(zh), prompt_version, model)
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
    """Persiste les entités et tous leurs alias (idempotent).

    Chaque surface du groupe devient une ligne `aliases` (l'index Aho-Corasick
    matche alors les variantes). Les faits sont re-dérivés ; les entités sont
    upsertées et les décisions de terminologie (append-only) sont préservées.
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
        for form, chapters in ent.aliases.items():
            session.add(
                Alias(
                    entity_id=eid,
                    alias_form=form,
                    from_chapter=min(chapters),
                    to_chapter=max(chapters),
                    frequency=len(chapters),
                )
            )
    await session.flush()


async def persist_facts(
    session: AsyncSession,
    work: Work,
    extractions: dict[int, ChapterExtraction],
    entities: list[ResolvedEntity],
) -> None:
    """Persiste les faits de personnages (idempotent : pas de doublon entité + fait).

    La forme du fait est rattachée à l'entité par sa variante (canonique) — un fait
    portant un surnom rejoint l'entité fusionnée, pas un ID orphelin.
    """
    canonical_by_key = {
        _compact(form): ent.canonical_form for ent in entities for form in ent.aliases
    }
    existing = (await session.execute(select(CharacterFact))).scalars().all()
    seen = {(f.entity_id, f.fact) for f in existing}
    for chapter_index in sorted(extractions):
        for fact in extractions[chapter_index].facts:
            canonical = canonical_by_key.get(_compact(fact.entity), fact.entity)
            eid = entity_id(work.id, canonical)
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

async def persist_address_rules(
    session: AsyncSession,
    work: Work,
    extractions: dict[int, ChapterExtraction],
    entities: list[ResolvedEntity],
) -> int:
    """Persiste la matrice d'appel extraite (append-only, `auteur="prepass"`).

    Les formes extraites (`subject`/`object`) sont rattachées aux entités par leur
    variante (canonique), comme les faits. Distinction T-V : `form` porte
    l'étiquette canonique (`tu` = informel, `vous` = formel) ; les marqueurs de
    surface appartiennent au profil de langue cible.

    Un changement de forme en cours d'œuvre crée une règle par forme, bornée par
    sa plage de chapitres (la dernière forme reste ouverte) — comme l'exige
    `_address_rules_a_date`. Idempotent : un couple déjà présent n'est pas réécrit.
    """
    canonical_by_key = {
        _compact(form): ent.canonical_form for ent in entities for form in ent.aliases
    }
    eid_by_canonical = {
        ent.canonical_form: entity_id(work.id, ent.canonical_form) for ent in entities
    }
    # Observations (couple) -> {forme -> chapitres}.
    observed: dict[tuple[str, str], dict[str, list[int]]] = {}
    for chapter_index in sorted(extractions):
        for addr in extractions[chapter_index].address_forms:
            a = canonical_by_key.get(_compact(addr.subject))
            b = canonical_by_key.get(_compact(addr.object))
            if a is None or b is None or a == b:
                continue
            key = (eid_by_canonical[a], eid_by_canonical[b])
            by_form = observed.setdefault(key, {})
            chapters = by_form.setdefault(addr.form, [])
            if chapter_index not in chapters:
                chapters.append(chapter_index)

    written = 0
    for (eid_a, eid_b), by_form in sorted(observed.items()):
        existing = (
            (
                await session.execute(
                    select(AddressRule).where(
                        AddressRule.entity_a == eid_a, AddressRule.entity_b == eid_b
                    )
                )
            )
            .scalars()
            .all()
        )
        if existing:
            continue
        # Formes ordonnées par première apparition : version 1..n, plages consécutives.
        ordered = sorted(by_form.items(), key=lambda kv: min(kv[1]))
        for version, (form, chapters) in enumerate(ordered, start=1):
            next_start = min(ordered[version][1]) if version < len(ordered) else None
            session.add(
                AddressRule(
                    entity_a=eid_a,
                    entity_b=eid_b,
                    form=form,
                    from_chapter=min(chapters),
                    to_chapter=None if next_start is None else next_start - 1,
                    version=version,
                    auteur="prepass",
                )
            )
            written += 1
    await session.flush()
    return written


async def persist_relations(
    session: AsyncSession,
    work: Work,
    extractions: dict[int, ChapterExtraction],
    entities: list[ResolvedEntity],
) -> int:
    """Persiste les relations entre entités (append-only, `auteur="prepass"`).

    Comme les faits et la matrice d'appel, les formes extraites (`subject`/
    `object`) sont rattachées aux entités par leur variante (canonique) — pas
    d'ID orphelin. Chaque couple porte ses relations en versions 1..n (ordre
    déterministe : première apparition, puis libellé), ce qui rend la ref de
    `context_hash` (subject, object, version) unique. Idempotent : un couple
    déjà présent n'est pas réécrit.
    """
    canonical_by_key = {
        _compact(form): ent.canonical_form for ent in entities for form in ent.aliases
    }
    eid_by_canonical = {
        ent.canonical_form: entity_id(work.id, ent.canonical_form) for ent in entities
    }
    observed: dict[tuple[str, str], dict[str, _RelObs]] = {}
    for chapter_index in sorted(extractions):
        for rel in extractions[chapter_index].relations:
            a = canonical_by_key.get(_compact(rel.subject))
            b = canonical_by_key.get(_compact(rel.object))
            if a is None or b is None or a == b:
                continue
            key = (eid_by_canonical[a], eid_by_canonical[b])
            obs = observed.setdefault(key, {}).setdefault(rel.relation, _RelObs())
            if chapter_index not in obs.chapters:
                obs.chapters.append(chapter_index)
            if rel.evidence and rel.evidence not in obs.evidence:
                obs.evidence.append(rel.evidence)

    written = 0
    for (eid_a, eid_b), by_rel in sorted(observed.items()):
        existing = (
            (
                await session.execute(
                    select(EntityRelation).where(
                        EntityRelation.subject_id == eid_a, EntityRelation.object_id == eid_b
                    )
                )
            )
            .scalars()
            .all()
        )
        if existing:
            continue
        ordered = sorted(by_rel.items(), key=lambda kv: (min(kv[1].chapters), kv[0]))
        for version, (relation, obs) in enumerate(ordered, start=1):
            session.add(
                EntityRelation(
                    subject_id=eid_a,
                    object_id=eid_b,
                    relation=relation,
                    evidence="; ".join(obs.evidence) if obs.evidence else None,
                    from_chapter=min(obs.chapters),
                    version=version,
                    auteur="prepass",
                )
            )
            written += 1
    await session.flush()
    return written


async def persist_risks(
    session: AsyncSession, work: Work, extractions: dict[int, ChapterExtraction]
) -> int:
    """Persiste les notes de risque du pré-passe (append-only, `auteur="prepass"`).

    Le `segment_id` est déjà un ID stable (invariant 1) : les IDs inconnus sont
    ignorés (extraction hallucinée), comme les formes non résolues ailleurs.
    Idempotent : un segment déjà noté n'est pas réécrit ; ses notes portent les
    versions 1..n (ordre de l'extraction), ce qui rend la ref de `context_hash`
    (segment_id, version) unique.
    """
    known_segments = {seg.id for chapter in work.chapters for seg in chapter.segments}
    existing = (await session.execute(select(SegmentRisk))).scalars().all()
    seen_segments = {r.segment_id for r in existing}
    written = 0
    for chapter_index in sorted(extractions):
        notes: dict[str, list[str]] = {}
        for risk in extractions[chapter_index].risks:
            if risk.segment_id not in known_segments or risk.segment_id in seen_segments:
                continue
            lst = notes.setdefault(risk.segment_id, [])
            if risk.note not in lst:
                lst.append(risk.note)
        for segment_id in sorted(notes):
            for version, note in enumerate(notes[segment_id], start=1):
                session.add(
                    SegmentRisk(
                        segment_id=segment_id,
                        note=note,
                        chapter_index=chapter_index,
                        version=version,
                        auteur="prepass",
                    )
                )
                written += 1
            seen_segments.add(segment_id)
    await session.flush()
    return written

