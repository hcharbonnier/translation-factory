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
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.db.orm import (
    AddressRule,
    Alias,
    CharacterFact,
    Entity,
    EntityRelation,
    SegmentRisk,
    SegmentTerm,
    TermDecision,
)
from factory.llm.client import CallPlan, LlmGateway, idempotency_key
from factory.llm.parallel import DEFAULT_PHASE_CONCURRENCY, fan_out, unit_limit, unit_session
from factory.models.bible import EntityType
from factory.models.ir import Work
from factory.models.prepass import AliasResolution, ChapterExtraction, TypeResolution

# Bornes de coût de la validation de variantes (le reste reste non fusionné).
_MIN_VARIANT_LEN = 2
_MAX_VARIANT_VALIDATIONS = 100

# Palier de progression de la réduction : événement `{phase, current, total, message}`.
ReduceProgressFn = Callable[[dict[str, Any]], Awaitable[None]]


async def _reduce_report(
    progress: ReduceProgressFn | None, current: int, total: int, message: str
) -> None:
    """Segment de progression de la réduction : repart à zéro par type de requête."""
    if progress is not None:
        await progress(
            {"phase": "réduction", "current": current, "total": total, "message": message}
        )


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
    """Observations d'une relation (couple + libellé) : chapitres et preuves datées."""

    chapters: list[int] = field(default_factory=list)
    evidence: list[tuple[int, str]] = field(default_factory=list)  # (chapitre, citation)


@dataclass
class VariantVerdicts:
    """Verdicts de fusion par contenance : confirmées et rejetées (LLM)."""

    merges: dict[str, str] = field(default_factory=dict)  # courte -> longue
    rejected: set[tuple[str, str]] = field(default_factory=set)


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
    ≡ « lOrdre » ≡ « l’Ordre » (apostrophe droite, courbe ou ʼ) ; « 林 黛 玉 » ≡
    « 林黛玉 ». Les apostrophes sont retirées comme les espaces : l'équivalence
    doit être complète, pas à moitié.
    """
    form = form.replace("\u2019", "'").replace("\u02bc", "'")
    return re.sub(r"[\s']+", "", form).casefold()


#: Préfixe d'identifiant de segment dans l'entrée du map : `[w001.c0002.p00012]`.
_SEGMENT_ID_PREFIX = re.compile(r"^\[[^\[\]\n]{1,120}\]\s*")


def strip_segment_id_prefix(form: str) -> str:
    """Retire le préfixe d'identifiant de segment d'une forme extraite.

    L'entrée du map préfixe chaque segment par son identifiant (pour que le
    modèle puisse désigner un segment à risque) ; le modèle peut rendre ce
    préfixe dans une forme d'entité. Or la forme doit être une **sous-chaîne
    exacte du texte source** : conservée telle quelle, elle ne serait jamais
    trouvée par l'index Aho-Corasick et l'entité disparaîtrait du contexte.

    Le retrait est déterministe et borné : un seul préfixe en tête, `[` … `]`
    sans crochet ni saut de ligne à l'intérieur.
    """
    return _SEGMENT_ID_PREFIX.sub("", form).strip()


def _canonical_of(canonical_by_key: dict[str, str], form: str) -> str | None:
    """Forme canonique d'une forme extraite (préfixe d'ID de segment retiré).

    L'entrée du map préfixe chaque segment par son identifiant ; le modèle peut
    rendre ce préfixe dans une forme d'entité, de fait, de relation ou de
    forme d'appel. Sans retrait, la forme ne serait plus une sous-chaîne du
    texte source et l'index Aho-Corasick ne la trouverait jamais.
    """
    return canonical_by_key.get(_compact(strip_segment_id_prefix(form)))


def _collect_mentions(extractions: dict[int, ChapterExtraction]) -> list[_Mention]:
    mentions: list[_Mention] = []
    for chapter_index in sorted(extractions):
        for ent in extractions[chapter_index].entities:
            mentions.append(
                _Mention(
                    form=strip_segment_id_prefix(ent.form),
                    type=ent.type,
                    chapter=chapter_index,
                    role=ent.role,
                )
            )
    return mentions


def group_by_form(mentions: list[_Mention]) -> dict[str, list[_Mention]]:
    """Regroupement par variante orthographique (clé compacte)."""
    groups: dict[str, list[_Mention]] = {}
    for m in mentions:
        groups.setdefault(_compact(m.form), []).append(m)
    return groups


def mention_groups(extractions: dict[int, ChapterExtraction]) -> dict[str, list[_Mention]]:
    """Regroupement des mentions extraites par variante (pur, sans LLM).

    Même construction que la réduction : le plafond de variantes mesuré ici
    (`variant_pairs_dropped`) est exactement celui appliqué par
    `_validate_variants` (A-8, D-Q9).
    """
    return group_by_form(_collect_mentions(extractions))


def variant_pairs_dropped(groups: dict[str, list[_Mention]]) -> int:
    """Paires de fusion jamais examinées par le plafond `_MAX_VARIANT_VALIDATIONS`.

    Le plafond coupe la longue traîne des candidats de fusion (par fréquence
    décroissante) : les paires écartées ne sont **jamais** validées par le LLM.
    Cette fonction rend la coupe visible dans le bilan du job (A-8) — même
    liste de candidats, même plafond que `_validate_variants`.
    """
    candidates = variant_candidates(groups)
    return max(0, len(candidates) - _MAX_VARIANT_VALIDATIONS)


def unfound_forms(work: Work, extractions: dict[int, ChapterExtraction]) -> list[str]:
    """Formes d'entité extraites introuvables dans le texte de leur chapitre (A-8).

    Le prompt d'extraction exige des sous-chaînes exactes du texte ; une forme
    hallucinée n'est jamais retrouvée par l'index d'alias : l'entité existe en
    bible mais reste invisible du contexte et de la QA. Le préfixe d'ID de
    segment est retiré (même nettoyage que `_collect_mentions`). Retourne les
    formes distinctes, triées (déterministe).
    """
    text_by_chapter = {
        chapter.index: "\n".join(seg.source_text for seg in chapter.segments)
        for chapter in work.chapters
    }
    unfound: set[str] = set()
    for chapter_index, extraction in extractions.items():
        text = text_by_chapter.get(chapter_index, "")
        for ent in extraction.entities:
            form = strip_segment_id_prefix(ent.form)
            if form and form not in text:
                unfound.add(form)
    return sorted(unfound)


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
    groups: dict[str, list[_Mention]],
    merge_map: dict[str, str],
    rejected: set[tuple[str, str]] | None = None,
) -> dict[str, list[_Mention]]:
    """Applique les fusions validées (union par forme canonique la plus longue).

    Une paire **rejetée** par le LLM ne peut jamais se retrouver dans le même
    groupe, même transitivement : si `Han` ⊂ `Hannah` est rejetée, accepter
    `(Han, Ha)` et `(Ha, Hannah)` ne fusionne pas `Han` avec `Hannah` — l'union
    qui franchirait la paire rejetée est ignorée (ordre déterministe : tri des
    paires acceptées).
    """
    rejected = rejected or set()
    root: dict[str, str] = {k: k for k in groups}
    members: dict[str, set[str]] = {k: {k} for k in groups}

    def _find(key: str) -> str:
        target = root.get(key, key)
        while target in root and root[target] != target:
            target = root[target]
        return target

    def _crosses_rejection(r1: str, r2: str) -> bool:
        for x in members.get(r1, {r1}):
            for y in members.get(r2, {r2}):
                if (x, y) in rejected or (y, x) in rejected:
                    return True
        return False

    for short, long in sorted(merge_map.items()):
        rs, rl = _find(short), _find(long)
        if rs == rl or rs not in root or rl not in root:
            continue
        if _crosses_rejection(rs, rl):
            continue
        root[rs] = rl
        members[rl] = members.get(rl, {rl}) | members.pop(rs, {rs})

    merged: dict[str, list[_Mention]] = {}
    for key, group in groups.items():
        merged.setdefault(_find(key), []).extend(group)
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
    model_plain: str | None = None,
    progress: ReduceProgressFn | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = DEFAULT_PHASE_CONCURRENCY,
) -> VariantVerdicts:
    """Fusion par contenance validée par LLM (rôle `analyst`).

    Retourne les verdicts : `{forme courte: forme longue}` pour chaque fusion
    confirmée (la **première** candidate confirmée l'emporte — ordre de fréquence
    déterministe, jamais la dernière assignée) et les paires explicitement
    rejetées (qui bloquent toute fusion transitive dans `merge_groups`).
    Chaque paire est une décision unique et idempotente
    (`(work, paire, prompt_version, model)`) — jamais de fusion automatique
    (`Han` ⊂ `Hannah` n'est pas une variante).

    `model_plain` : spec du rôle **sans trace de raisonnement** — le repli d'une
    troncature (la trace peut boucler : w009, 21/10). C'est un *appel
    différent*, il porte donc sa propre clé d'idempotence (invariant 6).
    """
    verdicts = VariantVerdicts()
    candidates = variant_candidates(groups)
    if len(candidates) > _MAX_VARIANT_VALIDATIONS:
        candidates = candidates[:_MAX_VARIANT_VALIDATIONS]
    await _reduce_report(progress, 0, len(candidates), "validation des variantes")
    done = 0

    async def _one(indexed: tuple[int, tuple[str, str]]) -> tuple[str, str, bool]:
        nonlocal done
        _rank, (short, long) = indexed
        key = idempotency_key("reduce-alias", work.id, f"{short}->{long}", prompt_version, model)
        messages = _alias_messages(groups, short, long)
        replays = (
            [
                CallPlan(
                    role="analyst",
                    messages=messages,
                    key=idempotency_key(
                        "reduce-alias", work.id, f"{short}->{long}", prompt_version, model_plain
                    ),
                    thinking=False,
                )
            ]
            if model_plain and model_plain != model
            else []
        )
        async with unit_session(session_factory, session) as s:
            decision, _call = await gateway.complete_resilient(
                session=s,
                plan=CallPlan(role="analyst", messages=messages, key=key),
                schema=AliasResolution,
                prompt_version=prompt_version,
                replays=replays,
            )
            # Au fil de l'eau : la validation (et son cache) survit à un arrêt.
            await s.commit()
        done += 1
        await _reduce_report(progress, done, len(candidates), f"variante {short} ⊂ {long}")
        return short, long, decision.same_entity

    # Paires indépendantes (clé par paire) : validation en parallèle, verdicts
    # collectés dans l'ordre de fréquence — la **première** candidate confirmée
    # l'emporte, jamais la première revenue du réseau.
    resolved_pairs = await fan_out(
        list(enumerate(candidates)), _one, limit=unit_limit(session_factory, concurrency)
    )
    for short, long, same_entity in resolved_pairs:
        if same_entity:
            if short not in verdicts.merges:
                verdicts.merges[short] = long
        else:
            verdicts.rejected.add((short, long))
    return verdicts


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
    model_plain: str | None = None,
    progress: ReduceProgressFn | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = DEFAULT_PHASE_CONCURRENCY,
) -> list[ResolvedEntity]:
    mentions = _collect_mentions(extractions)
    groups = group_by_form(mentions)
    verdicts = await resolve_variants(
        gateway,
        session,
        work,
        groups,
        prompt_version=prompt_version,
        model=model,
        model_plain=model_plain,
        progress=progress,
        session_factory=session_factory,
        concurrency=concurrency,
    )
    groups = merge_groups(groups, verdicts.merges, verdicts.rejected)
    ambiguous_groups = [
        (_key, group) for _key, group in groups.items() if len({m.type for m in group}) > 1
    ]
    await _reduce_report(progress, 0, len(ambiguous_groups), "validation des types")
    type_done = 0

    async def _one(item: tuple[str, list[_Mention]]) -> tuple[str, bool, EntityType]:
        nonlocal type_done
        _key, group = item
        # Conflit de type dans un groupe compact : la fusion orthographique n'est
        # validée par règle QUE sans conflit ; sinon le LLM tranche (même entité ?
        # et lequel des types) — jamais d'écrasement silencieux (invariant 2).
        canonical = _canonical_surface(group)
        async with unit_session(session_factory, session) as s:
            same_entity, etype = await _validate_type(
                gateway, s, work, canonical, group, prompt_version, model, model_plain
            )
            await s.commit()
        type_done += 1
        await _reduce_report(progress, type_done, len(ambiguous_groups), f"type : {canonical}")
        return _key, same_entity, etype

    # Groupes indépendants : validations en parallèle, puis résolution dans
    # l'ordre des groupes (jamais à l'arrivée).
    verdicts_by_key = {
        key: (same_entity, etype)
        for key, same_entity, etype in await fan_out(
            ambiguous_groups, _one, limit=unit_limit(session_factory, concurrency)
        )
    }
    resolved: list[ResolvedEntity] = []
    for _key, group in groups.items():
        types = {m.type for m in group}
        if len(types) == 1:
            resolved.append(_resolved_from_group(group, next(iter(types))))
            continue
        same_entity, etype = verdicts_by_key[_key]
        if same_entity:
            resolved.append(_resolved_from_group(group, etype))
        else:
            for t in sorted(types, key=lambda t: t.value):
                resolved.append(_resolved_from_group([m for m in group if m.type == t], t))
    # Ordre décroissant de fréquence (stabilité : puis forme canonique).
    resolved.sort(key=lambda e: (-e.frequency, e.canonical_form))
    return resolved


def _resolved_from_group(group: list[_Mention], etype: EntityType) -> ResolvedEntity:
    chapters = sorted({m.chapter for m in group})
    aliases: dict[str, list[int]] = {}
    for m in group:
        aliases.setdefault(m.form, [])
        if m.chapter not in aliases[m.form]:
            aliases[m.form].append(m.chapter)
    for form in aliases:
        aliases[form].sort()
    return ResolvedEntity(
        canonical_form=_canonical_surface(group),
        type=etype,
        first_chapter=chapters[0],
        revealed_at_chapter=chapters[0],
        frequency=len(chapters),
        chapters=chapters,
        aliases=aliases,
    )


async def _validate_type(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    source: str,
    group: list[_Mention],
    prompt_version: str,
    model: str,
    model_plain: str | None = None,
) -> tuple[bool, EntityType]:
    """Conflit de type sur un groupe compact : même entité ? et lequel des types ?

    Retourne `(same_entity, type)` ; si `same_entity` est faux, le groupe est
    scindé par type en amont (chaque sous-groupe garde son type observé).
    `model_plain` : repli sans trace de raisonnement (troncature, invariant 6).
    """
    types = sorted({m.type.value for m in group})
    surfaces = sorted({m.form for m in group})
    messages = [
        {
            "role": "system",
            "content": (
                "Tu résous une entité ambiguë d'une œuvre narrative. Une même surface "
                "(variantes orthographiques) apparaît avec plusieurs types. Décide "
                "d'abord s'il s'agit de la même entité ; si oui, choisis le type le "
                "plus probable."
            ),
        },
        {
            "role": "user",
            "content": f"Formes : {surfaces}. Types observés : {types}.",
        },
    ]
    key = idempotency_key("reduce-type", work.id, _compact(source), prompt_version, model)
    replays = (
        [
            CallPlan(
                role="analyst",
                messages=messages,
                key=idempotency_key(
                    "reduce-type", work.id, _compact(source), prompt_version, model_plain
                ),
                thinking=False,
            )
        ]
        if model_plain and model_plain != model
        else []
    )
    decision, _call = await gateway.complete_resilient(
        session=session,
        plan=CallPlan(role="analyst", messages=messages, key=key),
        schema=TypeResolution,
        prompt_version=prompt_version,
        replays=replays,
    )
    return decision.same_entity, decision.type


async def persist_entities(
    session: AsyncSession, work: Work, entities: list[ResolvedEntity]
) -> None:
    """Persiste les entités et tous leurs alias (idempotent, reconstruit).

    Chaque surface du groupe devient une ligne `aliases` (l'index Aho-Corasick
    matche alors les variantes). Les alias sont re-dérivés à chaque exécution ;
    les **faits** sont append-only (`persist_facts`) et les décisions de
    terminologie (append-only) sont préservées.

    Les entités absentes du dérivé sont **élaguées** (avec leurs alias, faits,
    décisions, règles d'appel, relations et occurrences de segments) : sans cet
    élagage, un changement de dérivation d'ID ou une décision de fusion modifiée
    laisse des doublons fantômes dans `load_bible`. Le journal de gel (`runs`)
    reste lui append-only (invariant 9).

    **Héritage de série** : les entités copiées depuis une œuvre de référence
    (`origin_work_id`) sont hors périmètre de l'élagage et ne sont jamais
    re-écrites — la re-dérivation d'un tome ne supprime ni ne mutile le lexique
    hérité (append-only, invariant 9) ; au pire elle cesse de le re-dériver, il
    reste servi tel quel. Leurs alias `human`/`inherited` survivent à la
    reconstruction de la projection `prepass`, comme les éditions webui.
    """
    derived_ids = {entity_id(work.id, ent.canonical_form) for ent in entities}
    existing_rows = (
        (
            await session.execute(
                select(Entity.id, Entity.origin_work_id).where(Entity.work_id == work.id)
            )
        )
        .all()
    )
    inherited_ids = {eid for eid, origin in existing_rows if origin is not None}
    existing_ids = [eid for eid, _origin in existing_rows]
    stale_ids = [
        eid for eid in existing_ids if eid not in derived_ids and eid not in inherited_ids
    ]
    if stale_ids:
        for model in (Alias, CharacterFact, TermDecision, SegmentTerm):
            await session.execute(delete(model).where(model.entity_id.in_(stale_ids)))
        await session.execute(
            delete(AddressRule).where(
                or_(
                    AddressRule.entity_a.in_(stale_ids),
                    AddressRule.entity_b.in_(stale_ids),
                )
            )
        )
        await session.execute(
            delete(EntityRelation).where(
                or_(
                    EntityRelation.subject_id.in_(stale_ids),
                    EntityRelation.object_id.in_(stale_ids),
                )
            )
        )
        await session.execute(delete(Entity).where(Entity.id.in_(stale_ids)))
    if existing_ids:
        keep_ids = [eid for eid in existing_ids if eid in derived_ids]
        if keep_ids:
            # Les alias édités depuis la webui (`auteur="human"`) et les alias
            # hérités d'une série (`auteur="inherited"`) sont conservés : seule la
            # projection dérivée du pré-passe est re-construite (même régime que
            # les lignes `human` de la matrice d'appel).
            await session.execute(
                delete(Alias).where(Alias.entity_id.in_(keep_ids), Alias.auteur == "prepass")
            )
        await session.flush()

    eid_list = [entity_id(work.id, ent.canonical_form) for ent in entities]
    protected_forms = {
        (a.entity_id, a.alias_form)
        for a in (
            (
                await session.execute(
                    select(Alias).where(
                        Alias.entity_id.in_(eid_list), Alias.auteur.in_(("human", "inherited"))
                    )
                )
            )
            .scalars()
            .all()
        )
    }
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
        elif existing.origin_work_id is None:
            existing.type = ent.type.value
            existing.canonical_form = ent.canonical_form
            existing.first_chapter = ent.first_chapter
            existing.revealed_at_chapter = ent.revealed_at_chapter
        for form, chapters in ent.aliases.items():
            if (eid, form) in protected_forms:
                continue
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
    """Persiste les faits de personnages (append-only, versions 1..n par entité).

    La forme du fait est rattachée à l'entité par sa variante (canonique) — un fait
    portant un surnom rejoint l'entité fusionnée. Une forme **non résolue** est
    ignorée (pas d'ID orphelin fabriqué, invariant 3), comme les relations et les
    risques. Idempotent : un fait déjà présent n'est pas réécrit ; un fait
    nouveau ou révisé est ajouté en `max(version) + 1` — la version alimente la
    `bible_version` et les refs du `context_hash` (invariant 6).
    """
    canonical_by_key = {
        _compact(form): ent.canonical_form for ent in entities for form in ent.aliases
    }
    eid_by_canonical = {
        ent.canonical_form: entity_id(work.id, ent.canonical_form) for ent in entities
    }
    if not eid_by_canonical:
        return
    existing = (
        (
            await session.execute(
                select(CharacterFact).where(CharacterFact.entity_id.in_(tuple(eid_by_canonical.values())))
            )
        )
        .scalars()
        .all()
    )
    seen = {(f.entity_id, f.fact) for f in existing}
    next_version: dict[str, int] = {}
    for f in existing:
        next_version[f.entity_id] = max(next_version.get(f.entity_id, 0), f.version) + 1
    for chapter_index in sorted(extractions):
        for fact in extractions[chapter_index].facts:
            canonical = _canonical_of(canonical_by_key, fact.entity)
            if canonical is None or canonical not in eid_by_canonical:
                continue
            eid = eid_by_canonical[canonical]
            if (eid, fact.fact) in seen:
                continue
            version = next_version.get(eid, 1)
            next_version[eid] = version + 1
            session.add(
                CharacterFact(
                    entity_id=eid,
                    fact=fact.fact,
                    revealed_at_chapter=chapter_index,
                    version=version,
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
    """Persiste la matrice d'appel extraite (versions 1..n, `auteur="prepass"`).

    Les formes extraites (`subject`/`object`) sont rattachées aux entités par leur
    variante (canonique), comme les faits. Distinction T-V : `form` porte
    l'étiquette canonique (`tu` = informel, `vous` = formel) ; les marqueurs de
    surface appartiennent au profil de langue cible.

    Les plages sont calculées **par chapitre** (forme en vigueur = dernière
    observée au ou avant le chapitre, égalité → dernière entrée de l'extraction)
    puis compressées : une alternance tu/vous/tu produit trois plages correctes,
    pas une attribution fausse à `vous` pour toujours. Idempotent : une matrice
    inchangée n'est pas réécrite ; une matrice **changée** remplace les lignes
    `prepass` du couple (projection dérivée, comme les alias) — les lignes
    `human` (webui) sont conservées.
    """
    canonical_by_key = {
        _compact(form): ent.canonical_form for ent in entities for form in ent.aliases
    }
    eid_by_canonical = {
        ent.canonical_form: entity_id(work.id, ent.canonical_form) for ent in entities
    }
    # (couple) -> {chapitre -> forme en vigueur ce chapitre-là} (dernière gagne).
    per_chapter: dict[tuple[str, str], dict[int, str]] = {}
    for chapter_index in sorted(extractions):
        for addr in extractions[chapter_index].address_forms:
            a = _canonical_of(canonical_by_key, addr.subject)
            b = _canonical_of(canonical_by_key, addr.object)
            if a is None or b is None or a == b:
                continue
            key = (eid_by_canonical[a], eid_by_canonical[b])
            per_chapter.setdefault(key, {})[chapter_index] = addr.form

    written = 0
    for (eid_a, eid_b), by_chapter in sorted(per_chapter.items()):
        ranges = _form_ranges(by_chapter)
        pair_rows = (
            (
                await session.execute(
                    select(AddressRule)
                    .where(AddressRule.entity_a == eid_a, AddressRule.entity_b == eid_b)
                    .order_by(AddressRule.version)
                )
            )
            .scalars()
            .all()
        )
        # Seule la projection `prepass` est re-dérivée ; les lignes `human` et
        # `inherited` survivent — et leurs numéros de version restent réservés
        # (contrainte unique (entity_a, entity_b, version)).
        existing = [r for r in pair_rows if r.auteur == "prepass"]
        current = [(r.form, r.from_chapter, r.to_chapter) for r in existing]
        if current == ranges:
            continue
        if existing:
            await session.execute(
                delete(AddressRule).where(
                    AddressRule.entity_a == eid_a,
                    AddressRule.entity_b == eid_b,
                    AddressRule.auteur == "prepass",
                )
            )
        start = max((r.version for r in pair_rows), default=0) + 1
        for version, (form, from_chapter, to_chapter) in enumerate(ranges, start=start):
            session.add(
                AddressRule(
                    entity_a=eid_a,
                    entity_b=eid_b,
                    form=form,
                    from_chapter=from_chapter,
                    to_chapter=to_chapter,
                    version=version,
                    auteur="prepass",
                )
            )
            written += 1
    await session.flush()
    return written


def _form_ranges(by_chapter: dict[int, str]) -> list[tuple[str, int | None, int | None]]:
    """Compresse {chapitre: forme} en plages contiguës `(forme, de, à)`.

    La forme en vigueur d'un chapitre sans observation est celle du chapitre
    observé le plus proche en amont (report avant) ; la dernière plage reste
    ouverte (`à = None`). Ordre déterministe : croissant par chapitre.
    """
    if not by_chapter:
        return []
    chapters = sorted(by_chapter)
    ranges: list[tuple[str, int | None, int | None]] = []
    current_form = by_chapter[chapters[0]]
    current_start = chapters[0]
    for ch in chapters[1:]:
        form = by_chapter[ch]
        if form == current_form:
            continue
        ranges.append((current_form, current_start, ch - 1))
        current_form = form
        current_start = ch
    ranges.append((current_form, current_start, None))
    return ranges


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
    `context_hash` (subject, object, version) unique.

    Les preuves sont stockées **datées** (JSON `[{"c": chapitre, "q": citation"}]`)
    — l'assemblage les filtre à date (invariant 3 : pas de spoiler futur).
    Idempotent : un contenu identique n'est pas réécrit ; un contenu différent
    (nouveau libellé, nouvelles citations, apparition plus précoce) est ajouté en
    `max(version) + 1` — jamais de perte sur re-exécution incrémentale.
    """
    canonical_by_key = {
        _compact(form): ent.canonical_form for ent in entities for form in ent.aliases
    }
    eid_by_canonical = {
        ent.canonical_form: entity_id(work.id, ent.canonical_form) for ent in entities
    }
    if not eid_by_canonical:
        return 0
    observed: dict[tuple[str, str], dict[str, _RelObs]] = {}
    for chapter_index in sorted(extractions):
        for rel in extractions[chapter_index].relations:
            a = _canonical_of(canonical_by_key, rel.subject)
            b = _canonical_of(canonical_by_key, rel.object)
            if a is None or b is None or a == b:
                continue
            key = (eid_by_canonical[a], eid_by_canonical[b])
            obs = observed.setdefault(key, {}).setdefault(rel.relation, _RelObs())
            if chapter_index not in obs.chapters:
                obs.chapters.append(chapter_index)
            if rel.evidence and (chapter_index, rel.evidence) not in obs.evidence:
                obs.evidence.append((chapter_index, rel.evidence))

    work_ids = tuple(eid_by_canonical.values())
    existing_rows = (
        (
            await session.execute(
                select(EntityRelation).where(
                    EntityRelation.subject_id.in_(work_ids),
                    EntityRelation.object_id.in_(work_ids),
                )
            )
        )
        .scalars()
        .all()
    )
    seen: set[tuple[str, str, str, int | None, str]] = set()
    next_version: dict[tuple[str, str], int] = {}
    for r in existing_rows:
        pair = (r.subject_id, r.object_id)
        next_version[pair] = max(next_version.get(pair, 0), r.version) + 1
        seen.add((r.subject_id, r.object_id, r.relation, r.from_chapter, r.evidence or ""))

    written = 0
    for (eid_a, eid_b), by_rel in sorted(observed.items()):
        pair = (eid_a, eid_b)
        ordered = sorted(by_rel.items(), key=lambda kv: (min(kv[1].chapters), kv[0]))
        for relation, obs in ordered:
            evidence_json = (
                json.dumps(
                    [{"c": c, "q": q} for c, q in sorted(obs.evidence)],
                    ensure_ascii=False,
                    sort_keys=True,
                )
                if obs.evidence
                else None
            )
            identity = (eid_a, eid_b, relation, min(obs.chapters), evidence_json or "")
            if identity in seen:
                continue
            version = next_version.get(pair, 1)
            next_version[pair] = version + 1
            session.add(
                EntityRelation(
                    subject_id=eid_a,
                    object_id=eid_b,
                    relation=relation,
                    evidence=evidence_json,
                    from_chapter=min(obs.chapters),
                    version=version,
                    auteur="prepass",
                )
            )
            seen.add(identity)
            written += 1
    await session.flush()
    return written


async def persist_risks(
    session: AsyncSession, work: Work, extractions: dict[int, ChapterExtraction]
) -> int:
    """Persiste les notes de risque du pré-passe (append-only, `auteur="prepass"`).

    Le `segment_id` est déjà un ID stable (invariant 1) : les IDs inconnus sont
    ignorés (extraction hallucinée), comme les formes non résolues ailleurs.
    `chapter_index` est celui du **segment** (pas celui de l'extraction qui a
    produit la note) ; la recherche d'existant est bornée aux segments de
    l'œuvre. Idempotent : un contenu (segment, note) identique n'est pas
    réécrit ; une note nouvelle est ajoutée en `max(version) + 1` — les versions
    1..n par segment rendent la ref de `context_hash` (segment_id, version)
    unique et évolutives.
    """
    chapter_of: dict[str, int] = {}
    for chapter in work.chapters:
        for seg in chapter.segments:
            chapter_of[seg.id] = chapter.index
    if not chapter_of:
        return 0
    existing = (
        (
            await session.execute(
                select(SegmentRisk).where(SegmentRisk.segment_id.in_(tuple(chapter_of)))
            )
        )
        .scalars()
        .all()
    )
    seen = {(r.segment_id, r.note) for r in existing}
    next_version: dict[str, int] = {}
    for r in existing:
        next_version[r.segment_id] = max(next_version.get(r.segment_id, 0), r.version) + 1

    notes: dict[str, list[str]] = {}
    for chapter_index in sorted(extractions):
        for risk in extractions[chapter_index].risks:
            if risk.segment_id not in chapter_of:
                continue
            lst = notes.setdefault(risk.segment_id, [])
            if risk.note not in lst:
                lst.append(risk.note)

    written = 0
    for segment_id in sorted(notes):
        for note in notes[segment_id]:
            if (segment_id, note) in seen:
                continue
            version = next_version.get(segment_id, 1)
            next_version[segment_id] = version + 1
            session.add(
                SegmentRisk(
                    segment_id=segment_id,
                    note=note,
                    chapter_index=chapter_of[segment_id],
                    version=version,
                    auteur="prepass",
                )
            )
            seen.add((segment_id, note))
            written += 1
    await session.flush()
    return written

