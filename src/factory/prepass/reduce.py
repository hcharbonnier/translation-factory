"""Pré-passe, phase reduce : résolution d'entités, variantes, fréquences, 1re apparition.

Regroupement en deux étages (toutes langues, aucune règle par paire) :

1. **Variante orthographique** (règle) : casse non significative partout ; espaces
   et apostrophes non significatifs **seulement en script sans espaces** (D-2) —
   « 林 黛 玉 » ≡ « 林黛玉 », mais « Ma Ry » ≢ « Mary ».
2. **Variante par contenance** (validée par LLM, rôle `analyst`) : une forme
   courte contenue dans une forme longue (`黛玉` ⊂ `林黛玉`) peut être un surnom
   de la même entité — ou une entité distincte (`Han` ⊂ `Hannah`). Chaque fusion
   est décidée par le LLM, jamais par la règle (invariant 2 : la bible décide) ;
   les validations sont traitées **par lots** (D-3) avec contexte (extraits,
   relations, faits) et bilan du reliquat — aucun plafond silencieux.

Puis : séparation des homonymes (D-4, validation LLM `split` sur
désambiguïsants divergents), liens d'alias **datés** (`alias_of` : la date de la
fusion est le chapitre de révélation de l'identité), genre réduit (C-2 : vote
majoritaire pondéré par les preuves, une transition explicite l'emporte à date),
fréquences et 1re apparition. La forme canonique est la surface la plus fréquente
du groupe (déterministe) ; toutes les surfaces du groupe deviennent des alias.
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
    PersonMarker,
    SegmentRisk,
    SegmentTerm,
    TermDecision,
    current_fact_rows,
)
from factory.languages import (
    alias_form_word_bounded_anywhere,
    alias_match_word_bounded,
    compact_form_key,
    get_profile,
)
from factory.llm.client import CallPlan, LlmGateway, idempotency_key
from factory.llm.parallel import DEFAULT_PHASE_CONCURRENCY, fan_out, unit_limit, unit_session
from factory.models.bible import FACT_CARD_LIMIT, EntityType, reduce_gender
from factory.models.ir import Work
from factory.models.prepass import (
    AliasBatchResolution,
    ChapterExtraction,
    EntitySplit,
    FactFold,
    TypeResolution,
)
from factory.orchestration.progress import counter, progress_event

#: Forme courte minimale d'une paire de fusion, repli hors profil (D-3).
_MIN_VARIANT_LEN = 2
#: Taille d'un lot de validation de variantes (D-3 : traitement par lots —
#: un appel couvre plusieurs paires, la traîne n'est plus coupée par un plafond).
_VARIANT_BATCH_SIZE = 10
#: Extrait de contexte par forme dans les messages de fusion (D-3).
_FORM_EXCERPT_LIMIT = 3
#: Longueur maximale d'un extrait de contexte (autour de la première occurrence).
_EXCERPT_RADIUS = 60

# Palier de progression de la réduction : événement `{phase, current, total, message}`.
ReduceProgressFn = Callable[[dict[str, Any]], Awaitable[None]]


async def _reduce_report(
    progress: ReduceProgressFn | None, current: int, total: int, message: str
) -> None:
    """Segment de progression de la réduction : repart à zéro par type de requête."""
    if progress is not None:
        await progress(
            progress_event(
                "réduction",
                current,
                total,
                message,
                task=counter(current, total, "calls", "reduction"),
            )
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
    # C-2 : genre réduit (régime courant) + chapitre d'entrée du régime.
    gender: str | None = None
    gender_from_chapter: int | None = None
    # D-8 : rôle narratif réduit (heuristique de priorité du noyau de bible).
    role: str | None = None
    # D-4 : discriminant d'homonyme et lien d'alias daté (forme cible, chapitre
    # de révélation — la cible est résolue en ID à la persistance).
    disambiguator: str | None = None
    alias_of_form: str | None = None
    alias_of_chapter: int | None = None


@dataclass
class _Mention:
    form: str
    type: EntityType
    chapter: int
    role: str
    # C-1/D-4 : genre observé (avec preuve) et désambiguïsant de la surface.
    gender: str = "unknown"
    gender_evidence: str = ""
    disambiguator: str = ""


@dataclass
class _AliasLinkObs:
    """Observation d'un lien `alias_of` (D-4) : (forme cible, chapitres de révélation)."""

    target_form: str
    chapters: list[int] = field(default_factory=list)


@dataclass
class _RelObs:
    """Observations d'une relation (couple + libellé) : chapitres et preuves datées."""

    chapters: list[int] = field(default_factory=list)
    evidence: list[tuple[int, str]] = field(default_factory=list)  # (chapitre, citation)


@dataclass
class VariantVerdicts:
    """Verdicts de fusion par contenance : confirmées, rejetées, sans verdict.

    `undecided` = le **reliquat** (D-3, A-8) : paires jamais tranchées (lot
    échoué, verdict manquant) — jamais fusionnées, comptées au bilan.
    """

    merges: dict[str, str] = field(default_factory=dict)  # courte -> longue
    rejected: set[tuple[str, str]] = field(default_factory=set)
    undecided: list[tuple[str, str]] = field(default_factory=list)


class ResolvedEntities(list[ResolvedEntity]):
    """Entités résolues + bilan du reliquat de variantes (D-3).

    Liste simple (les appels historiques la consomment telle quelle) portant
    `reliquat` = paires de variantes sans verdict, jamais fusionnées (A-8), et
    `filtered_generic` = mentions de personnages écartées comme labels
    descriptifs génériques (w002, point 5).
    """

    reliquat: int = 0
    filtered_generic: int = 0


def entity_id(work_id: str, canonical_form: str) -> str:
    """ID d'entité stable et borné, dérivé de la forme canonique (pas de texte brut).

    Dérivé de la **clé compacte** : deux graphies d'une même surface
    (« Lin Daiyu » / « LIN DAIYU ») partagent le même ID — l'orthographe affichée
    peut évoluer sans cascade d'invalidation (invariant 6).
    """
    digest = hashlib.sha256(_compact(canonical_form).encode("utf-8")).hexdigest()[:16]
    return f"{work_id}.e{digest}"


def _compact(form: str) -> str:
    """Clé de variante orthographique (D-2, `languages.compact_form_key`).

    Casse non significative partout ; apostrophes et espaces internes non
    significatifs **seulement en script sans espaces** : « Lin Daiyu » ≢
    « LinDaiyu », « Ma Ry » ≢ « Mary », mais « 林 黛 玉 » ≡ « 林黛玉 ». La clé
    dérive les IDs d'entité : sa stabilité est celle de l'invariant 6.
    """
    return compact_form_key(form)


#: Préfixe d'identifiant de segment dans l'entrée du map : `[w001.c0002.p00012]`.
_SEGMENT_ID_PREFIX = re.compile(r"^\[[^\[\]\n]{1,120}\]\s*")

#: Délimiteurs décoratifs appariés retirés d'une **forme d'entité** (w002) :
#: les titres d'œuvre (`《X》`) et les citations (`“X”`, `「X」`…) ne changent pas
#: l'identité de la surface. `《X》` et `X` sont la même entité ; le retrait est
#: déterministe et n'a lieu que si les deux bornes sont présentes.
_DECORATIVE_WRAPPERS: tuple[tuple[str, str], ...] = (
    ("《", "》"),
    ("〈", "〉"),
    ("「", "」"),
    ("『", "』"),
    ("“", "”"),
    ("‘", "’"),
)

#: Guillemets symétriques ASCII retirés quand ils entourent toute la forme.
_SYMMETRIC_WRAPPERS: tuple[str, ...] = ('"', "'")

#: Préfixe quantifié d'un label descriptif générique (`一名阔少`, `两名阔少`,
#: `几个修士`…) : un quantificateur ou un démonstratif suivi d'un classificateur.
_GENERIC_QUANTIFIER_RE = re.compile(
    r"^(?:[一二两俩三四五六七八九十几数十百千万半]|这|那|哪|每|各|某|几|数)\s*"
    r"(?:名|位|个|群|伙|帮|批|拨|干|员|众)"
)

#: Suffixes de noms communs de personne (`体操男`, `中年修真者`…) : un label qui
#: se termine par l'un d'eux et dont le préfixe est un descripteur générique est
#: retiré des personnages (jalon w002, point 5).
_GENERIC_PERSON_SUFFIXES: tuple[str, ...] = (
    "修真者",
    "修炼者",
    "修行者",
    "武者",
    "修士",
    "强者",
    "高手",
    "少年",
    "少女",
    "老者",
    "老人",
    "汉子",
    "妇人",
    "女子",
    "男子",
    "青年",
    "阔少",
    "男",
    "女",
    "者",
)

#: Descripteurs qui, accolés à un suffixe générique, forment un label (âge,
#: apparence, rôle) — jamais un nom propre.
_GENERIC_DESCRIPTIVE_PREFIXES: frozenset[str] = frozenset(
    {
        "中年",
        "老年",
        "少年",
        "青年",
        "年轻",
        "年迈",
        "高大",
        "瘦小",
        "矮小",
        "魁梧",
        "肥胖",
        "陌生",
        "神秘",
        "黑衣",
        "白衣",
        "青衣",
        "灰衣",
        "红衣",
        "锦衣",
        "光头",
        "独眼",
        "独臂",
        "瘸腿",
        "英俊",
        "丑陋",
        "美丽",
        "漂亮",
        "体操",
        "练武",
        "习武",
        "修仙",
        "富家",
        "贫穷",
        "贵族",
        "平民",
        "强",
        "弱",
    }
)

#: Labels génériques autonomes (sans préfixe) retirés des personnages.
_GENERIC_STANDALONE: frozenset[str] = frozenset(
    {
        "阔少",
        "少年",
        "少女",
        "老者",
        "老人",
        "汉子",
        "妇人",
        "女子",
        "男子",
        "青年",
        "修士",
        "武者",
    }
)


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


def normalize_entity_form(form: str) -> str:
    """Forme d'entité normalisée : préfixe de segment et délimiteurs décoratifs.

    w002 (point 1) : `《X》` et `X` sont la **même** surface. Les bornes
    décoratives appariées (titres d'œuvre, citations) sont retirées tant qu'il en
    reste, puis les guillemets symétriques ASCII. Le retrait n'est appliqué que
    si les deux bornes sont présentes (jamais une forme tronquée), et la forme
    résultante reste une sous-chaîne du texte source (invariant 3).
    """
    text = strip_segment_id_prefix(form)
    changed = True
    while changed and len(text) >= 2:
        changed = False
        for opener, closer in _DECORATIVE_WRAPPERS:
            if text.startswith(opener) and text.endswith(closer):
                text = text[len(opener) : -len(closer)].strip()
                changed = True
    while len(text) >= 2 and text[0] == text[-1] and text[0] in _SYMMETRIC_WRAPPERS:
        text = text[1:-1].strip()
    return text


def is_generic_descriptive_label(form: str, entity_type: EntityType) -> bool:
    """Vrai si `form` est un label descriptif générique, jamais un personnage.

    w002 (point 5) : la sur-extraction produit des **descriptions** (`一名阔少`,
    `两名阔少`, `体操男`, `中年修真者`) qui ne sont pas des noms propres. Le
    filtre est déterministe et borné aux personnages : quantificateur + classi-
    ficateur, suffixe de nom commun précédé d'un descripteur connu, ou label
    autonome (`阔少`). Aucun nom propre plausible n'est filtré (la règle ne
    s'applique qu'aux personnages et exige un marqueur structurel).
    """
    if entity_type != EntityType.CHARACTER:
        return False
    text = normalize_entity_form(form)
    if not text:
        return False
    if _GENERIC_QUANTIFIER_RE.match(text):
        return True
    if text in _GENERIC_STANDALONE:
        return True
    for suffix in _GENERIC_PERSON_SUFFIXES:
        if not text.endswith(suffix) or len(text) <= len(suffix):
            continue
        if text[: -len(suffix)] in _GENERIC_DESCRIPTIVE_PREFIXES:
            return True
    return False


def _canonical_of(canonical_by_key: dict[str, str], form: str) -> str | None:
    """Forme canonique d'une forme extraite (préfixe d'ID et bornes retirés).

    L'entrée du map préfixe chaque segment par son identifiant ; le modèle peut
    rendre ce préfixe dans une forme d'entité, de fait, de relation ou de
    forme d'appel. Sans retrait, la forme ne serait plus une sous-chaîne du
    texte source et l'index Aho-Corasick ne la trouverait jamais. Les bornes
    décoratives (`《X》`) sont retirées par la même normalisation que le
    regroupement (w002) : un fait sur `《X》` rejoint l'entité `X`.
    """
    return canonical_by_key.get(_compact(normalize_entity_form(form)))


def _canonical_index(entities: list[ResolvedEntity]) -> dict[str, str]:
    """Variante compacte → forme canonique ; homonymes scindés → majoritaire (D-4).

    Les deux partitions d'un split couvrent les mêmes surfaces ; une forme nue
    (fait, relation, marqueur) rejoint le sous-groupe majoritaire, comme les
    mentions nues — déterministe (fréquence décroissante, puis forme canonique).
    """
    index: dict[str, str] = {}
    for ent in sorted(entities, key=lambda e: (-e.frequency, e.canonical_form)):
        for form in ent.aliases:
            index.setdefault(_compact(form), ent.canonical_form)
    return index


def _collect_mentions(
    extractions: dict[int, ChapterExtraction],
    *,
    stats: dict[str, int] | None = None,
) -> list[_Mention]:
    mentions: list[_Mention] = []
    for chapter_index in sorted(extractions):
        for ent in extractions[chapter_index].entities:
            form = normalize_entity_form(ent.form)
            if not form:
                continue
            if is_generic_descriptive_label(form, ent.type):
                if stats is not None:
                    stats["generic_labels"] = stats.get("generic_labels", 0) + 1
                continue
            mentions.append(
                _Mention(
                    form=form,
                    type=ent.type,
                    chapter=chapter_index,
                    role=ent.role,
                    gender=ent.gender,
                    gender_evidence=ent.gender_evidence,
                    disambiguator=ent.disambiguator.strip(),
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


def variant_candidates(
    groups: dict[str, list[_Mention]], *, min_len: int = _MIN_VARIANT_LEN
) -> list[tuple[str, str]]:
    """Paires (courte, longue) en contenance stricte — candidats de fusion.

    Unicité de la paire, tri déterministe par fréquence décroissante puis formes.
    Seuil de longueur par script (D-3, `TermRules.variant_min_len`) : les formes
    trop courtes sont exclues (bruit dans toutes les langues). Frontières de mot
    (D-2) : une forme n'est candidate que si elle apparaît comme **mot entier**
    dans la longue (« Han » ⊂ « Hannah » n'est même pas un candidat — « Daiyu »
    ⊂ « Lin Daiyu » le reste) ; les scripts sans espaces gardent la contenance
    brute.
    """
    keys = sorted(groups)
    pairs: set[tuple[str, str]] = set()
    for short in keys:
        if len(short) < min_len:
            continue
        for long in keys:
            if short == long or short not in long:
                continue
            # D-2 : frontières de mot pour les formes de script à espaces
            # (« Han » ⊂ « Hannah » n'est pas candidat) ; sous-chaîne brute pour
            # les scripts sans espaces (« 黛玉 » ⊂ « 林黛玉 »).
            if alias_match_word_bounded(short) and not alias_form_word_bounded_anywhere(
                long, short
            ):
                continue
            pairs.add((short, long))

    def rank(pair: tuple[str, str]) -> tuple[int, str, str]:
        short, long = pair
        freq = min(len(groups[short]), len(groups[long]))
        return (-freq, short, long)

    return sorted(pairs, key=rank)


def variant_batch_plan(
    candidates: list[tuple[str, str]], *, batch_size: int = _VARIANT_BATCH_SIZE
) -> list[list[tuple[str, str]]]:
    """Partition déterministe des candidats en lots de validation (D-3).

    Couverture **totale** : aucune paire n'est écartée par le plan de lots (le
    reliquat ne peut venir que d'un lot sans verdict, jamais d'un plafond).
    """
    return [candidates[i : i + batch_size] for i in range(0, len(candidates), batch_size)]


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
            form = normalize_entity_form(ent.form)
            if form and form not in text:
                unfound.add(form)
    return sorted(unfound)


def is_ambiguous(group: list[_Mention]) -> bool:
    """Ambiguïté : même forme, mais types en conflit entre chapitres."""
    return len({m.type for m in group}) > 1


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
    extractions: dict[int, ChapterExtraction],
    *,
    prompt_version: str,
    model: str,
    model_plain: str | None = None,
    progress: ReduceProgressFn | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = DEFAULT_PHASE_CONCURRENCY,
    excerpt_cache: dict[tuple[str, int], list[str]] | None = None,
) -> VariantVerdicts:
    """Fusion par contenance validée par LLM (rôle `analyst`), **par lots** (D-3).

    Tous les candidats sont couverts par le plan de lots — aucun plafond
    silencieux ; le reliquat (paires sans verdict) est compté, jamais fusionné.
    Chaque lot porte, par paire, 2–3 extraits (`segment_id` + court texte) et
    les relations/faits déjà extraits pour ces formes. Retourne les verdicts :
    `{forme courte: forme longue}` pour chaque fusion confirmée (la
    **première** candidate confirmée l'emporte — ordre de fréquence
    déterministe) et les paires explicitement rejetées (qui bloquent toute
    fusion transitive dans `merge_groups`). Chaque lot est une décision unique
    et idempotente (`(work, lot, prompt_version, model)`) — jamais de fusion
    automatique (`Han` ⊂ `Hannah` n'est pas une variante).

    `model_plain` : spec du rôle **sans trace de raisonnement** — le repli d'une
    troncature (la trace peut boucler : w009, 21/10). C'est un *appel
    différent*, il porte donc sa propre clé d'idempotence (invariant 6).
    """
    verdicts = VariantVerdicts()
    min_len = get_profile(work.source_language).term_rules.variant_min_len
    candidates = variant_candidates(groups, min_len=min_len)
    batches = variant_batch_plan(candidates)
    await _reduce_report(progress, 0, len(batches), "validation des variantes")
    done = 0

    async def _one(batch: list[tuple[str, str]]) -> list[tuple[str, str, bool | None]]:
        nonlocal done
        digest = hashlib.sha256(
            "\n".join(f"{short}->{long}" for short, long in batch).encode("utf-8")
        ).hexdigest()[:16]
        messages = _alias_messages(work, extractions, groups, batch, excerpt_cache=excerpt_cache)
        key = idempotency_key("reduce-alias-batch", work.id, digest, prompt_version, model)
        replays = (
            [
                CallPlan(
                    role="analyst",
                    messages=messages,
                    key=idempotency_key(
                        "reduce-alias-batch", work.id, digest, prompt_version, model_plain
                    ),
                    thinking=False,
                )
            ]
            if model_plain and model_plain != model
            else []
        )
        async with unit_session(session_factory, session) as s:
            result, _call = await gateway.complete_resilient(
                session=s,
                plan=CallPlan(role="analyst", messages=messages, key=key),
                schema=AliasBatchResolution,
                prompt_version=prompt_version,
                replays=replays,
            )
            # Au fil de l'eau : la validation (et son cache) survit à un arrêt.
            await s.commit()
        done += 1
        await _reduce_report(progress, done, len(batches), f"lot de {len(batch)} paire(s)")
        answered: dict[tuple[str, str], bool] = {}
        for verdict in result.verdicts:
            pair = (verdict.short, verdict.long)
            answered.setdefault(pair, verdict.same_entity)
            answered.setdefault((pair[1], pair[0]), verdict.same_entity)
        return [(short, long, answered.get((short, long))) for short, long in batch]

    # Lots indépendants (clé par lot) : validation en parallèle, verdicts
    # collectés dans l'ordre de fréquence — la **première** candidate confirmée
    # l'emporte, jamais la première revenue du réseau.
    resolved_batches = await fan_out(
        batches, _one, limit=unit_limit(session_factory, concurrency)
    )
    for batch in resolved_batches:
        for short, long, same_entity in batch:
            if same_entity is None:
                verdicts.undecided.append((short, long))
            elif same_entity:
                if short not in verdicts.merges:
                    verdicts.merges[short] = long
            else:
                verdicts.rejected.add((short, long))
    # Paires jamais planifiées (traînées d'un plafond ressuscité, lot omis) :
    # sans verdict, jamais fusionnées — comptées au reliquat (D-3, A-8).
    scheduled = {pair for batch in batches for pair in batch}
    verdicts.undecided.extend(pair for pair in candidates if pair not in scheduled)
    return verdicts


def _form_excerpts(
    work: Work,
    form: str,
    limit: int = _FORM_EXCERPT_LIMIT,
    cache: dict[tuple[str, int], list[str]] | None = None,
) -> list[str]:
    """Extraits `[segment_id] …texte…` contenant la forme (D-3, déterministe).

    2–3 extraits courts autour de la première occurrence de chaque segment, dans
    l'ordre des segments : le LLM décide sur du contexte daté, pas sur des
    surfaces nues. `cache` (clé `(forme, limite)`) évite de re-parcourir tout le
    corpus à chaque appel : une même surface est demandée par paire, par lot et
    par phase (lecture seule — le résultat n'est jamais muté par les appelants).
    """
    if not form:
        return []
    cache_key = (form, limit)
    if cache is not None and cache_key in cache:
        return cache[cache_key]
    excerpts: list[str] = []
    for chapter in work.chapters:
        for seg in chapter.segments:
            index = seg.source_text.find(form)
            if index < 0:
                continue
            start = max(0, index - _EXCERPT_RADIUS)
            end = min(len(seg.source_text), index + len(form) + _EXCERPT_RADIUS)
            fragment = seg.source_text[start:end].replace("\n", " ").strip()
            excerpts.append(f"[{seg.id}] …{fragment}…")
            if len(excerpts) >= limit:
                break
        if len(excerpts) >= limit:
            break
    if cache is not None:
        cache[cache_key] = excerpts
    return excerpts


def _form_extracted_context(
    extractions: dict[int, ChapterExtraction], surfaces: set[str], limit: int = 6
) -> list[str]:
    """Relations/faits déjà extraits mentionnant les formes (D-3, borné)."""
    lines: list[str] = []
    for chapter_index in sorted(extractions):
        extraction = extractions[chapter_index]
        for rel in extraction.relations:
            if rel.subject in surfaces or rel.object in surfaces:
                lines.append(
                    f"relation ch.{chapter_index} : {rel.subject} — {rel.relation} → "
                    f"{rel.object} ({rel.evidence})"
                )
        for fact in extraction.facts:
            if fact.entity in surfaces:
                suffix = ""
                if fact.statut:
                    suffix += f" [statut : {fact.statut}]"
                if fact.camp:
                    suffix += f" [camp : {fact.camp}]"
                lines.append(f"fait ch.{chapter_index} : {fact.fact}{suffix}")
        if len(lines) >= limit:
            break
    return lines[:limit]


def _alias_messages(
    work: Work,
    extractions: dict[int, ChapterExtraction],
    groups: dict[str, list[_Mention]],
    batch: list[tuple[str, str]],
    *,
    excerpt_cache: dict[tuple[str, int], list[str]] | None = None,
) -> list[dict[str, str]]:
    """Messages de validation d'un lot de paires (D-3).

    Par paire : description des deux groupes, 2–3 extraits source datés
    (`segment_id`) et les relations/faits déjà extraits pour ces formes.
    """

    def describe(key: str) -> str:
        group = groups[key]
        types = sorted({m.type.value for m in group})
        chapters = sorted({m.chapter for m in group})
        surfaces = sorted({m.form for m in group})
        return (
            f"formes {surfaces}, types {types}, "
            f"{len(chapters)} chapitre(s) {chapters[:12]}"
        )

    def side_context(key: str) -> str:
        surfaces = sorted({m.form for m in groups[key]})
        excerpts: list[str] = []
        for surface in surfaces[:2]:
            excerpts.extend(_form_excerpts(work, surface, cache=excerpt_cache))
        rendered = " | ".join(excerpts) if excerpts else "(aucun)"
        lines = [f"extraits : {rendered}"]
        extracted = _form_extracted_context(extractions, set(surfaces))
        if extracted:
            lines.append("contexte extrait : " + " ; ".join(extracted))
        return "\n".join(lines)

    pairs_text = "\n\n".join(
        f"Paire {index + 1} —\n"
        f"Forme courte : {describe(short)}\n{side_context(short)}\n"
        f"Forme longue : {describe(long)}\n{side_context(long)}\n"
        f"→ même entité ?"
        for index, (short, long) in enumerate(batch)
    )
    verdicts_text = "\n".join(
        f'- short: "{short}", long: "{long}", same_entity: true|false'
        for short, long in batch
    )
    return [
        {
            "role": "system",
            "content": (
                "Tu résous des variantes de noms d'entités dans une œuvre narrative, "
                "quelle que soit la langue. Deux formes extraites peuvent désigner la "
                "même entité (surnom, forme abrégée, variante) ou deux entités "
                "distinctes (homonymes). Pour chaque paire, décide si les deux formes "
                "désignent la même entité, en t'appuyant sur les extraits et le "
                "contexte fournis. Réponds avec un verdict pour **chaque** paire, "
                "identifiée par ses formes exactes (short/long) :"
                f"\n{verdicts_text}"
            ),
        },
        {
            "role": "user",
            "content": pairs_text,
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
) -> ResolvedEntities:
    stats: dict[str, int] = {}
    mentions = _collect_mentions(extractions, stats=stats)
    groups = group_by_form(mentions)
    # Un seul cache d'extraits pour toute la réduction : chaque surface est
    # scannée une fois dans le corpus, partagée entre variantes, splits et types.
    excerpt_cache: dict[tuple[str, int], list[str]] = {}
    verdicts = await resolve_variants(
        gateway,
        session,
        work,
        groups,
        extractions,
        prompt_version=prompt_version,
        model=model,
        model_plain=model_plain,
        progress=progress,
        session_factory=session_factory,
        concurrency=concurrency,
        excerpt_cache=excerpt_cache,
    )
    groups = merge_groups(groups, verdicts.merges, verdicts.rejected)
    groups = await _split_homonyms(
        gateway,
        session,
        work,
        extractions,
        groups,
        prompt_version=prompt_version,
        model=model,
        model_plain=model_plain,
        progress=progress,
        session_factory=session_factory,
        concurrency=concurrency,
        excerpt_cache=excerpt_cache,
    )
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
                gateway,
                s,
                work,
                extractions,
                canonical,
                group,
                prompt_version,
                model,
                model_plain,
                excerpt_cache=excerpt_cache,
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
        # Une clé composée (`\0` séparateur, D-4) marque une partition de split
        # d'homonymes : le désambiguïsant doit distinguer les identités.
        split = "\0" in _key
        types = {m.type for m in group}
        if len(types) == 1:
            resolved.append(_resolved_from_group(group, next(iter(types)), split=split))
            continue
        same_entity, etype = verdicts_by_key[_key]
        if same_entity:
            resolved.append(_resolved_from_group(group, etype, split=split))
        else:
            for t in sorted(types, key=lambda t: t.value):
                resolved.append(
                    _resolved_from_group([m for m in group if m.type == t], t, split=split)
                )
    resolved = deduplicate_resolved(resolved)
    _apply_alias_links(resolved, extractions)
    # Ordre décroissant de fréquence (stabilité : puis forme canonique).
    resolved.sort(key=lambda e: (-e.frequency, e.canonical_form))
    outcome = ResolvedEntities(resolved)
    outcome.reliquat = len(verdicts.undecided)
    outcome.filtered_generic = stats.get("generic_labels", 0)
    return outcome


def _resolved_from_group(
    group: list[_Mention], etype: EntityType, *, split: bool = False
) -> ResolvedEntity:
    chapters = sorted({m.chapter for m in group})
    aliases: dict[str, list[int]] = {}
    for m in group:
        aliases.setdefault(m.form, [])
        if m.chapter not in aliases[m.form]:
            aliases[m.form].append(m.chapter)
    for form in aliases:
        aliases[form].sort()
    gender, gender_from = reduce_gender(
        [(m.chapter, m.gender, 2 if m.gender_evidence else 1) for m in group]
    )
    role = _reduce_role(group)
    disambiguators = [m.disambiguator for m in group if m.disambiguator]
    disambiguator: str | None = None
    if disambiguators:
        distinct = sorted(set(disambiguators))
        disambiguator = max(distinct, key=lambda d: (disambiguators.count(d), d))
    canonical = _canonical_surface(group)
    # D-4 : les partitions d'un split d'homonymes partagent la même surface — le
    # désambiguïsant entre dans la forme canonique (donc dans la dérivation de
    # `entity_id`) pour que les deux entités restent **distinctes** à la
    # persistance, chacune avec ses alias et ses faits à date.
    if split and disambiguator:
        canonical = f"{canonical} {disambiguator}"
    return ResolvedEntity(
        canonical_form=canonical,
        type=etype,
        first_chapter=chapters[0],
        revealed_at_chapter=chapters[0],
        frequency=len(chapters),
        chapters=chapters,
        aliases=aliases,
        gender=gender,
        gender_from_chapter=gender_from,
        role=role,
        disambiguator=disambiguator,
    )


_ROLE_RANK = {"protagonist": 3, "antagonist": 2, "secondary": 1, "mention": 0}


def deduplicate_resolved(entities: list[ResolvedEntity]) -> list[ResolvedEntity]:
    """Dédoublonne les entités résolues et fusionne leurs alias (w002, point 2).

    Deux entités de **même clé compacte et même type** sont la même entité :
    elles fusionnent (alias, chapitres, fréquence, genre, rôle) au lieu de
    dériver le même `entity_id` et de s'écraser à la persistance. Les entités de
    même surface mais de **types distincts** restent séparées ; leur forme
    canonique reçoit un suffixe de type explicite (`X [place]`) pour que leurs
    IDs restent distincts — jamais deux identités qui s'écrasent en silence.

    La fusion est déterministe (ordre `-fréquence, forme, type`) : le survivant
    ne dépend pas de l'ordre d'ingestion.
    """
    ordered = sorted(
        entities, key=lambda e: (-e.frequency, e.canonical_form, e.type.value)
    )
    merged: dict[tuple[str, EntityType], ResolvedEntity] = {}
    out: list[ResolvedEntity] = []
    for ent in ordered:
        key = (_compact(ent.canonical_form), ent.type)
        survivor = merged.get(key)
        if survivor is None:
            merged[key] = ent
            out.append(ent)
            continue
        for form, chapters in ent.aliases.items():
            target = survivor.aliases.setdefault(form, [])
            for chapter in chapters:
                if chapter not in target:
                    target.append(chapter)
            target.sort()
        for chapter in ent.chapters:
            if chapter not in survivor.chapters:
                survivor.chapters.append(chapter)
        survivor.chapters.sort()
        survivor.frequency = len(survivor.chapters)
        survivor.first_chapter = min(survivor.first_chapter, ent.first_chapter)
        survivor.revealed_at_chapter = min(
            survivor.revealed_at_chapter, ent.revealed_at_chapter
        )
        if survivor.gender is None:
            survivor.gender = ent.gender
            survivor.gender_from_chapter = ent.gender_from_chapter
        if survivor.role is None:
            survivor.role = ent.role
        if survivor.disambiguator is None:
            survivor.disambiguator = ent.disambiguator
    canonical_counts: dict[str, int] = {}
    for ent in out:
        key = _compact(ent.canonical_form)
        canonical_counts[key] = canonical_counts.get(key, 0) + 1
    for ent in out:
        if canonical_counts[_compact(ent.canonical_form)] > 1:
            ent.canonical_form = f"{ent.canonical_form} [{ent.type.value}]"
    return out


def _reduce_role(group: list[_Mention]) -> str | None:
    """Rôle narratif réduit (D-8) : majorité simple, ex æquo → rang le plus haut.

    Heuristique de priorisation du noyau de bible (« priorité
    `role == protagonist` ») — jamais une décision de terminologie.
    """
    counts: dict[str, int] = {}
    for mention in group:
        counts[mention.role] = counts.get(mention.role, 0) + 1
    if not counts:
        return None
    return max(counts, key=lambda role: (counts[role], _ROLE_RANK.get(role, -1)))


async def _split_homonyms(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    extractions: dict[int, ChapterExtraction],
    groups: dict[str, list[_Mention]],
    *,
    prompt_version: str,
    model: str,
    model_plain: str | None = None,
    progress: ReduceProgressFn | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = DEFAULT_PHASE_CONCURRENCY,
    excerpt_cache: dict[tuple[str, int], list[str]] | None = None,
) -> dict[str, list[_Mention]]:
    """Séparation d'homonymes (D-4) : même forme, désambiguïsants divergents.

    Un groupe compact portant plusieurs désambiguïsants non vides est un
    candidat d'homonymie (« Han le mendiant » ≠ « Han l'empereur ») : le LLM
    valide la **séparation** (`EntitySplit`, avec extraits et contexte) — jamais
    de scission automatique, jamais de fusion silencieuse (invariant 2). Si
    `split`, le groupe est partitionné par désambiguïsant ; les mentions nues
    (sans discriminant) rejoignent le sous-groupe majoritaire (déterministe).
    """
    candidates: list[tuple[str, list[str]]] = []
    for key, group in groups.items():
        distinct = sorted({m.disambiguator for m in group if m.disambiguator})
        if len(distinct) > 1:
            candidates.append((key, distinct))
    if not candidates:
        return groups
    await _reduce_report(progress, 0, len(candidates), "validation des homonymes")
    done = 0

    async def _one(item: tuple[str, list[str]]) -> tuple[str, bool]:
        nonlocal done
        key, distinct = item
        async with unit_session(session_factory, session) as s:
            split = await _validate_split(
                gateway,
                s,
                work,
                extractions,
                groups[key],
                distinct,
                prompt_version,
                model,
                model_plain,
                excerpt_cache=excerpt_cache,
            )
            await s.commit()
        done += 1
        await _reduce_report(progress, done, len(candidates), f"homonymes : {groups[key][0].form}")
        return key, split

    split_by_key = dict(
        await fan_out(candidates, _one, limit=unit_limit(session_factory, concurrency))
    )
    out = dict(groups)
    for key, distinct in candidates:
        if not split_by_key.get(key):
            continue
        group = out.pop(key)
        counts = {d: sum(1 for m in group if m.disambiguator == d) for d in distinct}
        home = max(sorted(counts), key=lambda d: (counts[d], d))
        for m in group:
            bucket = m.disambiguator if m.disambiguator in counts else home
            out.setdefault(f"{key}\u0000{bucket}", []).append(m)
    return out


async def _validate_split(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    extractions: dict[int, ChapterExtraction],
    group: list[_Mention],
    disambiguators: list[str],
    prompt_version: str,
    model: str,
    model_plain: str | None = None,
    excerpt_cache: dict[tuple[str, int], list[str]] | None = None,
) -> bool:
    """Validation LLM de séparation d'homonymes (D-4) : `split` = deux entités."""
    surfaces = sorted({m.form for m in group})
    excerpts: list[str] = []
    for surface in surfaces[:2]:
        excerpts.extend(_form_excerpts(work, surface, cache=excerpt_cache))
    context = _form_extracted_context(extractions, set(surfaces))
    content = (
        f"Forme : {surfaces}. Désambiguïsants observés : {disambiguators}.\n"
        f"Extraits : {' | '.join(excerpts) if excerpts else '(aucun)'}\n"
        f"Contexte extrait : {' ; '.join(context) if context else '(aucun)'}\n"
        "Ces désambiguïsants désignent-ils deux entités distinctes (homonymes) ? "
        "Réponds split=true pour deux entités distinctes, split=false pour une seule."
    )
    messages = [
        {
            "role": "system",
            "content": (
                "Tu résous une ambiguïté d'entité dans une œuvre narrative : une même "
                "surface forme avec plusieurs désambiguïsants (« le mendiant » / "
                "« l'empereur ») peut désigner un homonyme (deux entités) ou une seule "
                "entité décrite de deux façons."
            ),
        },
        {"role": "user", "content": content},
    ]
    key = idempotency_key(
        "reduce-split", work.id, _compact(surfaces[0]), prompt_version, model
    )
    replays = (
        [
            CallPlan(
                role="analyst",
                messages=messages,
                key=idempotency_key(
                    "reduce-split", work.id, _compact(surfaces[0]), prompt_version, model_plain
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
        schema=EntitySplit,
        prompt_version=prompt_version,
        replays=replays,
    )
    return decision.split


def _apply_alias_links(
    resolved: list[ResolvedEntity], extractions: dict[int, ChapterExtraction]
) -> None:
    """Liens d'alias datés (D-4) : `alias_of` = révélation d'identité, datée.

    Une extraction « cette forme est un alias de la forme X » (chapitre c) crée
    un lien **daté** entre les deux entités résolues : la date du lien est le
    chapitre de révélation `c` (jamais la première occurrence de la surface).
    Le lien n'est pas une fusion : les deux entités restent distinctes (chacune
    garde ses alias et ses faits à date) — c'est le consommateur du lien (rendu
    à date) qui décide de les présenter comme une identité à partir de `c`.
    Un lien dont les deux formes aboutissent à la **même** entité est ignoré
    (déjà fusionnées) ; une forme non résolue est ignorée (invariant 3).
    """
    canonical_by_key = _canonical_index(resolved)
    by_canonical = {ent.canonical_form: ent for ent in resolved}
    links: dict[str, _AliasLinkObs] = {}
    for chapter_index in sorted(extractions):
        for ent in extractions[chapter_index].entities:
            if not ent.alias_of:
                continue
            source = canonical_by_key.get(_compact(strip_segment_id_prefix(ent.form)))
            target = canonical_by_key.get(_compact(strip_segment_id_prefix(ent.alias_of)))
            if source is None or target is None or source == target:
                continue
            obs = links.setdefault(source, _AliasLinkObs(target_form=target))
            if chapter_index not in obs.chapters:
                obs.chapters.append(chapter_index)
    for source, obs in links.items():
        entity = by_canonical.get(source)
        if entity is None:
            continue
        entity.alias_of_form = obs.target_form
        entity.alias_of_chapter = min(obs.chapters)


async def _validate_type(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    extractions: dict[int, ChapterExtraction],
    source: str,
    group: list[_Mention],
    prompt_version: str,
    model: str,
    model_plain: str | None = None,
    excerpt_cache: dict[tuple[str, int], list[str]] | None = None,
) -> tuple[bool, EntityType]:
    """Conflit de type sur un groupe compact : même entité ? et lequel des types ?

    Retourne `(same_entity, type)` ; si `same_entity` est faux, le groupe est
    scindé par type en amont (chaque sous-groupe garde son type observé).
    D-3 : le message porte les extraits (`segment_id` + court texte) et les
    relations/faits déjà extraits pour ces formes.
    `model_plain` : repli sans trace de raisonnement (troncature, invariant 6).
    """
    types = sorted({m.type.value for m in group})
    surfaces = sorted({m.form for m in group})
    excerpts: list[str] = []
    for surface in surfaces[:2]:
        excerpts.extend(_form_excerpts(work, surface, cache=excerpt_cache))
    context = _form_extracted_context(extractions, set(surfaces))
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
            "content": (
                f"Formes : {surfaces}. Types observés : {types}.\n"
                f"Extraits : {' | '.join(excerpts) if excerpts else '(aucun)'}\n"
                f"Contexte extrait : {' ; '.join(context) if context else '(aucun)'}"
            ),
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

    **Découverte delta (D-9)** : même régime que l'héritage — les entités
    découvertes entre lots d'arcs (`auteur="delta"`) sont hors périmètre de
    l'élagage et leurs alias survivent à toute reconstruction : la
    re-dérivation ne détruit jamais une découverte (append-only, invariant 9).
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
    delta_ids = set(
        (
            await session.execute(
                select(Alias.entity_id).where(
                    Alias.entity_id.in_(existing_ids), Alias.auteur == "delta"
                )
            )
        ).scalars()
    ) if existing_ids else set()
    stale_ids = [
        eid
        for eid in existing_ids
        if eid not in derived_ids and eid not in inherited_ids and eid not in delta_ids
    ]
    if stale_ids:
        for model in (Alias, CharacterFact, PersonMarker, TermDecision, SegmentTerm):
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
            # Les alias édités depuis la webui (`auteur="human"`), les alias
            # hérités d'une série (`auteur="inherited"`) et les alias découverts
            # par le delta (`auteur="delta"`, D-9) sont conservés : seule la
            # projection dérivée du pré-passe est re-construite (même régime que
            # les lignes `human` de la matrice d'appel).
            await session.execute(
                delete(Alias).where(Alias.entity_id.in_(keep_ids), Alias.auteur == "prepass")
            )
        await session.flush()

    eid_list = [entity_id(work.id, ent.canonical_form) for ent in entities]
    # Une édition humaine du genre (C-5, marqueur `auteur="human"`) est une
    # **décision** (invariant 2) : jamais re-tranchée par une re-dérivation du
    # pré-passe — le régime humain est conservé tel quel.
    human_gender_ids = set(
        (
            await session.execute(
                select(PersonMarker.entity_id).where(
                    PersonMarker.entity_id.in_(eid_list),
                    PersonMarker.kind == "gender",
                    PersonMarker.auteur == "human",
                )
            )
        ).scalars()
    )
    protected_forms = {
        (a.entity_id, a.alias_form)
        for a in (
            (
                await session.execute(
                    select(Alias).where(
                        Alias.entity_id.in_(eid_list),
                        Alias.auteur.in_(("human", "inherited", "delta")),
                    )
                )
            )
            .scalars()
            .all()
        )
    }
    for ent in entities:
        eid = entity_id(work.id, ent.canonical_form)
        alias_of_id: str | None = None
        if ent.alias_of_form is not None:
            candidate = entity_id(work.id, ent.alias_of_form)
            if candidate in derived_ids and candidate != eid:
                alias_of_id = candidate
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
                    gender=ent.gender,
                    gender_from_chapter=ent.gender_from_chapter,
                    role=ent.role,
                    disambiguator=ent.disambiguator,
                    alias_of=alias_of_id,
                    alias_of_from_chapter=ent.alias_of_chapter if alias_of_id else None,
                )
            )
        elif existing.origin_work_id is None:
            existing.type = ent.type.value
            existing.canonical_form = ent.canonical_form
            existing.first_chapter = ent.first_chapter
            existing.revealed_at_chapter = ent.revealed_at_chapter
            if eid not in human_gender_ids:
                existing.gender = ent.gender
                existing.gender_from_chapter = ent.gender_from_chapter
            existing.role = ent.role
            existing.disambiguator = ent.disambiguator
            existing.alias_of = alias_of_id
            existing.alias_of_from_chapter = ent.alias_of_chapter if alias_of_id else None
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
    canonical_by_key = _canonical_index(entities)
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
                    statut=fact.statut or None,
                    camp=fact.camp or None,
                )
            )
            seen.add((eid, fact.fact))
    await session.flush()

async def persist_person_markers(
    session: AsyncSession,
    work: Work,
    extractions: dict[int, ChapterExtraction],
    entities: list[ResolvedEntity],
) -> int:
    """Persiste les marqueurs de personne (C-2, append-only, `auteur="prepass"`).

    Une ligne par observation datée : genre (`kind="gender"`, `gender`,
    `evidence` = preuve source), auto-désignation (`kind="self_ref"`,
    `register`) et honorifique (`kind="honorific"`, `peer_entity_id` = locuteur,
    entité = interlocuteur). Les formes sont rattachées aux entités par leur
    variante (canonique) ; une forme non résolue est ignorée (invariant 3).
    Idempotent : une observation déjà présente n'est pas réécrite (identité =
    entité, nature, forme, chapitre) ; les versions 1..n par observation
    rendent la ref de `context_hash` (marqueur, version) unique.
    """
    canonical_by_key = _canonical_index(entities)
    eid_by_canonical = {
        ent.canonical_form: entity_id(work.id, ent.canonical_form) for ent in entities
    }
    if not eid_by_canonical:
        return 0
    observations: list[tuple[str, str, str, int, str | None, str | None, str | None, str]] = []
    # (eid, kind, form, chapter, gender, register, peer, evidence)
    for chapter_index in sorted(extractions):
        extraction = extractions[chapter_index]
        for ent in extraction.entities:
            canonical = _canonical_of(canonical_by_key, ent.form)
            if canonical is None or ent.gender == "unknown":
                continue
            observations.append(
                (
                    eid_by_canonical[canonical],
                    "gender",
                    normalize_entity_form(ent.form),
                    chapter_index,
                    ent.gender,
                    None,
                    None,
                    ent.gender_evidence,
                )
            )
        for self_ref in extraction.self_refs:
            canonical = _canonical_of(canonical_by_key, self_ref.entity)
            if canonical is None or not self_ref.form:
                continue
            observations.append(
                (
                    eid_by_canonical[canonical],
                    "self_ref",
                    self_ref.form,
                    chapter_index,
                    None,
                    self_ref.register_info or None,
                    None,
                    "",
                )
            )
        for addr in extraction.address_forms:
            if not addr.honorific:
                continue
            addressee = _canonical_of(canonical_by_key, addr.object)
            speaker = _canonical_of(canonical_by_key, addr.subject)
            if addressee is None or speaker is None:
                continue
            observations.append(
                (
                    eid_by_canonical[addressee],
                    "honorific",
                    addr.honorific,
                    chapter_index,
                    None,
                    None,
                    eid_by_canonical[speaker],
                    addr.evidence,
                )
            )

    eid_list = tuple(eid_by_canonical.values())
    existing = (
        (
            await session.execute(
                select(PersonMarker).where(PersonMarker.entity_id.in_(eid_list))
            )
        )
        .scalars()
        .all()
    )
    seen = {
        (m.entity_id, m.kind, m.form, m.chapter, m.gender, m.register, m.peer_entity_id)
        for m in existing
    }
    next_version: dict[tuple[str, str, str], int] = {}
    for m in existing:
        key = (m.entity_id, m.kind, m.form)
        next_version[key] = max(next_version.get(key, 0), m.version) + 1

    written = 0
    for eid, kind, form, chapter, gender, register, peer, evidence in observations:
        identity = (eid, kind, form, chapter, gender, register, peer)
        if identity in seen:
            continue
        key = (eid, kind, form)
        version = next_version.get(key, 1)
        next_version[key] = version + 1
        session.add(
            PersonMarker(
                entity_id=eid,
                kind=kind,
                form=form,
                chapter=chapter,
                gender=gender,
                register=register,
                peer_entity_id=peer,
                evidence=evidence,
                version=version,
            )
        )
        seen.add(identity)
        written += 1
    await session.flush()
    return written


async def fold_facts(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    entities: list[ResolvedEntity],
    *,
    prompt_version: str,
    model: str,
    model_plain: str | None = None,
    fact_limit: int = FACT_CARD_LIMIT,
    progress: ReduceProgressFn | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = DEFAULT_PHASE_CONCURRENCY,
) -> int:
    """Fold périodique des fiches (D-5) : plafond `fact_limit`, contradictions.

    Pour chaque entité dont les faits **courants** dépassent le plafond, un appel
    `analyst` (idempotent par (œuvre, entité, contenu, prompt, modèle)) retourne
    un condensé borné et les contradictions : le fait `replacement` survit tel
    quel (daté comme au départ), le fait `superseded` sort de la vue. Les
    condensés remplacent le reste du lot (`supersedes_ids` = le lot replié,
    append-only) et sont datés du **plus grand** chapitre de leurs sources —
    jamais antérieur (invariant 3). Un condensé vide est un no-op (jamais de
    perte sèche). Retourne le nombre d'écritures.
    """
    eid_list = tuple(entity_id(work.id, ent.canonical_form) for ent in entities)
    if not eid_list:
        return 0
    rows = (
        (
            await session.execute(
                select(CharacterFact).where(CharacterFact.entity_id.in_(eid_list))
            )
        )
        .scalars()
        .all()
    )
    current_by_entity: dict[str, list[CharacterFact]] = {}
    for f in current_fact_rows(rows):
        current_by_entity.setdefault(f.entity_id, []).append(f)
    all_by_entity: dict[str, list[CharacterFact]] = {}
    for f in rows:
        all_by_entity.setdefault(f.entity_id, []).append(f)
    targets: list[tuple[str, list[CharacterFact], list[CharacterFact]]] = [
        (eid, sorted(facts, key=lambda f: (f.revealed_at_chapter, f.id or 0)), all_by_entity[eid])
        for eid, facts in sorted(current_by_entity.items())
        if len(facts) > fact_limit
    ]
    if not targets:
        return 0
    await _reduce_report(progress, 0, len(targets), "fold des fiches de faits")
    done = 0

    async def _one(item: tuple[str, list[CharacterFact], list[CharacterFact]]) -> int:
        nonlocal done
        eid, facts, all_rows = item
        digest = hashlib.sha256(
            "\n".join(f"{f.id}:{f.fact}" for f in facts).encode("utf-8")
        ).hexdigest()[:16]
        messages = _fact_fold_messages(facts, fact_limit)
        key = idempotency_key("reduce-fact-fold", work.id, eid, digest, prompt_version, model)
        replays = (
            [
                CallPlan(
                    role="analyst",
                    messages=messages,
                    key=idempotency_key(
                        "reduce-fact-fold", work.id, eid, digest, prompt_version, model_plain
                    ),
                    thinking=False,
                )
            ]
            if model_plain and model_plain != model
            else []
        )
        async with unit_session(session_factory, session) as s:
            fold, _call = await gateway.complete_resilient(
                session=s,
                plan=CallPlan(role="analyst", messages=messages, key=key),
                schema=FactFold,
                prompt_version=prompt_version,
                replays=replays,
            )
            written = _apply_fact_fold(s, eid, facts, fold, all_rows)
            await s.commit()
        done += 1
        await _reduce_report(progress, done, len(targets), f"fiche : {facts[0].fact[:24]}…")
        return written

    written = await fan_out(targets, _one, limit=unit_limit(session_factory, concurrency))
    return sum(written)


def _fact_fold_messages(
    facts: list[CharacterFact], fact_limit: int
) -> list[dict[str, str]]:
    listed = "\n".join(f"- ({f.revealed_at_chapter}) {f.fact}" for f in facts)
    return [
        {
            "role": "system",
            "content": (
                "Tu entretiens une fiche de personnage d'une œuvre narrative : une "
                "liste de faits datés. Tu condenses les faits anciens en un nombre "
                "borné de faits fidèles (même langue que les faits), et tu repères "
                "les contradictions : quand deux faits se contredisent, seul le vrai "
                "survit (`replacement`), l'autre est remplacé (`superseded`)."
            ),
        },
        {
            "role": "user",
            "content": (
                f"Faits (chapitre) :\n{listed}\n\n"
                f"Condense en au plus {fact_limit} faits (`condensed`), couvrant "
                "l'information de la liste ; pour chaque condensé, "
                "`revealed_at_chapter` = le plus grand chapitre des faits qu'il "
                "condense. Liste `superseded` : les contradictions (le texte de "
                "`replacement` doit être un fait de la liste ou de `condensed`)."
            ),
        },
    ]


def _apply_fact_fold(
    session: AsyncSession,
    eid: str,
    facts: list[CharacterFact],
    fold: FactFold,
    all_rows: list[CharacterFact],
) -> int:
    """Application d'un fold de faits (D-5) : survivants, condensés, contradictions.

    Les faits cités comme `replacement` survivent tels quels (datés comme au
    départ) ; le reste du lot est replié par les condensés, datés du **plus
    grand** chapitre replié — jamais antérieur (invariant 3). Une contradiction
    hors condensé insère une copie du survivant qui remplace le contraduit.
    Un condensé vide est un no-op (jamais de perte sèche). Idempotent : une
    écriture déjà présente (même texte, mêmes lignes remplacées) n'est pas
    réécrite.
    """
    existing_identity = {
        (f.fact, tuple(sorted(f.supersedes_ids or ()))) for f in all_rows if f.supersedes_ids
    }
    next_version = max((f.version for f in all_rows), default=0) + 1
    survivors_text = {link.replacement for link in fold.superseded}
    survivor_rows = {f.fact: f for f in facts if f.fact in survivors_text}
    written = 0

    # Contradictions : le survivant est ré-écrit pour remplacer le contraduit.
    replaced_by_text: dict[str, list[int]] = {}
    for link in fold.superseded:
        for f in facts:
            if f.fact == link.superseded and f.id is not None:
                replaced_by_text.setdefault(link.replacement, []).append(f.id)
    contradicted_ids: set[int] = set()
    for replacement_text, replaced_ids in sorted(replaced_by_text.items()):
        survivor = survivor_rows.get(replacement_text)
        if survivor is None or survivor.id is None:
            continue
        target = sorted({*replaced_ids, survivor.id})
        contradicted_ids.update(replaced_ids)
        if (replacement_text, tuple(target)) in existing_identity:
            continue
        session.add(
            CharacterFact(
                entity_id=eid,
                fact=survivor.fact,
                revealed_at_chapter=survivor.revealed_at_chapter,
                version=next_version,
                statut=survivor.statut,
                camp=survivor.camp,
                supersedes_ids=target,
            )
        )
        existing_identity.add((replacement_text, tuple(target)))
        next_version += 1
        written += 1

    if not fold.condensed:
        return written
    folded = [
        f
        for f in facts
        if f.fact not in survivors_text and f.id not in contradicted_ids and f.id is not None
    ]
    if not folded:
        return written
    folded_ids = sorted(f.id for f in folded if f.id is not None)
    max_chapter = max(f.revealed_at_chapter for f in folded)
    for condensed in fold.condensed:
        if (condensed.fact, tuple(folded_ids)) in existing_identity:
            continue
        session.add(
            CharacterFact(
                entity_id=eid,
                fact=condensed.fact,
                # Invariant 3 : jamais antérieur au plus grand chapitre replié —
                # la borne est appliquée ici, jamais confiée au seul prompt.
                revealed_at_chapter=max(condensed.revealed_at_chapter or 0, max_chapter),
                version=next_version,
                statut=condensed.statut or None,
                camp=condensed.camp or None,
                supersedes_ids=list(folded_ids),
            )
        )
        existing_identity.add((condensed.fact, tuple(folded_ids)))
        next_version += 1
        written += 1
    return written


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
    canonical_by_key = _canonical_index(entities)
    eid_by_canonical = {
        ent.canonical_form: entity_id(work.id, ent.canonical_form) for ent in entities
    }
    # (couple) -> {chapitre -> (forme, niveau) en vigueur ce chapitre-là}.
    per_chapter: dict[tuple[str, str], dict[int, tuple[str, str]]] = {}
    for chapter_index in sorted(extractions):
        for addr in extractions[chapter_index].address_forms:
            a = _canonical_of(canonical_by_key, addr.subject)
            b = _canonical_of(canonical_by_key, addr.object)
            if a is None or b is None or a == b:
                continue
            key = (eid_by_canonical[a], eid_by_canonical[b])
            per_chapter.setdefault(key, {})[chapter_index] = (addr.form, addr.niveau)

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
        current = [(r.form, r.niveau, r.from_chapter, r.to_chapter) for r in existing]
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
        for version, (form, niveau, from_chapter, to_chapter) in enumerate(
            ranges, start=start
        ):
            session.add(
                AddressRule(
                    entity_a=eid_a,
                    entity_b=eid_b,
                    form=form,
                    niveau=niveau,
                    from_chapter=from_chapter,
                    to_chapter=to_chapter,
                    version=version,
                    auteur="prepass",
                )
            )
            written += 1
    await session.flush()
    return written


def _form_ranges(
    by_chapter: dict[int, tuple[str, str]],
) -> list[tuple[str, str, int | None, int | None]]:
    """Compresse {chapitre: (forme, niveau)} en plages contiguës `(forme, niveau, de, à)`.

    La forme en vigueur d'un chapitre sans observation est celle du chapitre
    observé le plus proche en amont (report avant) ; la dernière plage reste
    ouverte (`à = None`). Ordre déterministe : croissant par chapitre. P9 : le
    niveau de registre participe de l'identité de la plage — une alternance de
    niveau découpe la plage comme une alternance de forme.
    """
    if not by_chapter:
        return []
    chapters = sorted(by_chapter)
    ranges: list[tuple[str, str, int | None, int | None]] = []
    current_form, current_niveau = by_chapter[chapters[0]]
    current_start = chapters[0]
    for ch in chapters[1:]:
        form, niveau = by_chapter[ch]
        if (form, niveau) == (current_form, current_niveau):
            continue
        ranges.append((current_form, current_niveau, current_start, ch - 1))
        current_form, current_niveau = form, niveau
        current_start = ch
    ranges.append((current_form, current_niveau, current_start, None))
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
    canonical_by_key = _canonical_index(entities)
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

