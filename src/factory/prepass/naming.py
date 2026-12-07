"""Pré-passe, nommage éditorial : le rôle `namer` (plan nommage N2, D-N2).

Le `namer` tranche **toutes** les entités encore non décidées (D-N1/D-N2), pas
seulement celles qu'aucune règle mécanique n'a tranchées : la forme mécanique
(pinyin, Hepburn) est un **candidat** fourni au modèle, jamais une décision
persistée. Les décisions déjà persistées (humaines, héritées de série, lots
précédents) restent hors périmètre et ne sont jamais re-tranchées (D-N8).

Le `namer` décide par lot, avec les conventions de persistance de la
nomenclature (`TermDecision`, `auteur="namer"`, `version=1`, append-only,
idempotent par entité). Dégradations sûres (jamais d'entité perdue) :
- une entité absente de la réponse du lot reste **non décidée** ;
- une forme cible en collision exacte (dans le lot ou avec une forme déjà
  tranchée) est écartée, l'entité reste non décidée ;
- un `entity_id` inconnu ou une forme vide est écarté (validation mécanique) ;
- une translittération hors candidats est ramenée au candidat par défaut
  (normalisation observable), jamais perdue ;
- une politique `keep` force la forme source (choix tracé, D-N10). La politique
  `translate` n'est pas appliquée ici : la revue route les violations.

Idempotence : une clé par (œuvre, empreinte des IDs du lot, empreinte des
candidats mécaniques, version de prompt, modèle, version du format d'entrée) —
jamais de texte brut comme clé (invariant 1). La clé change avec les candidats
mécaniques.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.context.alias_index import AliasIndex
from factory.db.orm import Entity, StyleGuide, Summary, TermDecision
from factory.languages import get_profile
from factory.llm.client import CallPlan, LlmGateway, idempotency_key, prompt_fingerprint
from factory.llm.parallel import DEFAULT_PHASE_CONCURRENCY, fan_out, unit_limit, unit_session
from factory.models.ir import Work
from factory.models.prepass import NamingBatch
from factory.orchestration.progress import counter, progress_event
from factory.prepass.nomenclature import (
    MECHANICAL_CANDIDATE_VERSION,
    NomenclatureDecision,
    collision_rank_note,
    decide,
    mechanical_candidates,
)
from factory.prepass.reduce import ResolvedEntity, entity_id
from factory.translation_policy import (
    PolicyValue,
    entity_dimension,
    name_policy_fingerprint,
    normalize_policy,
    policy_block,
    policy_payload,
    value_for_entity,
)

logger = logging.getLogger(__name__)

NAMING_PROMPT_FILE = "namer.md"

#: Version du format d'entrée du nommage : entre dans la clé d'idempotence.
#: Changer la **forme** de l'entrée rejoue le nommage (invariant 1). Version 2 :
#: chaque entité porte la forme mécanique, sa stratégie et la liste bornée des
#: candidats (D-N2), et la clé inclut l'empreinte de ces candidats.
NAMING_INPUT_VERSION = 2

#: Entités par lot : borne la sortie du namer (une décision + justification
#: par entité, donc 30 entités restent loin des timeouts de passerelle).
NAMING_CHUNK = 30

#: Extraits d'occurrence par entité dans le lot (les premiers du corpus).
NAMING_EXCERPTS = 2

#: Marqueur de confiance de la justification **historique** (décisions du namer
#: persistées avant la colonne dédiée, N5 / migration `0020`) : relu à la reprise
#: quand la colonne est `NULL`, jamais réécrit.
_CONFIDENCE_RE = re.compile(r"Confiance : (\d+(?:\.\d+)?)")


def _confidence_from_justification(justification: str | None) -> float | None:
    """Confiance relue depuis la justification **historique** du namer (N5).

    Pont de reprise : les décisions persistées avant la colonne
    `term_decisions.confidence` (migration `0020`) portent leur confiance sous
    forme de marqueur « Confiance : 0.75. » — jamais re-tranchées, elles gardent
    leur routage par risque. Une ligne sans marqueur (autre auteur, format
    récent) rend `None` : la décision n'est alors jamais routée sur la
    confiance (N3 : dégradation sûre).
    """
    if not justification:
        return None
    match = _CONFIDENCE_RE.search(justification)
    return float(match.group(1)) if match is not None else None

#: Longueur maximale d'un extrait (caractères) : un repère, pas le chapitre.
NAMING_EXCERPT_CHARS = 200

#: Décisions déjà arrêtées annoncées au namer (cohérence du lot) : borné,
#: les plus fréquentes d'abord.
NAMING_PRIOR_DECISIONS = 200

Checkpoint = Callable[[], Awaitable[None]]
# Progression standard (W6) : `{phase, current, total, message}`.
NamingProgressFn = Callable[[dict[str, Any]], Awaitable[None]]


def load_namer_prompt(prompts_dir: str | Path, version: str) -> str | None:
    """Prompt système de nommage depuis `prompts/{version}/namer.md` (None si absent).

    Versionné comme tous les prompts : le label de version entre dans les clés
    d'idempotence (invariant 6).
    """
    path = Path(prompts_dir) / version / NAMING_PROMPT_FILE
    return path.read_text(encoding="utf-8") if path.is_file() else None


def format_namer_prompt(
    prompt_text: str, source_language: str = "zh-s", target_language: str = "fr"
) -> str:
    """Formate le prompt de nommage : libellés des profils de langue."""
    src = get_profile(source_language).name
    tgt = get_profile(target_language).name
    return prompt_text.replace("__SOURCE_LANGUAGE__", src).replace("__TARGET_LANGUAGE__", tgt)


def namer_system_prompt(
    prompts_dir: str | Path,
    version: str,
    source_language: str = "zh-s",
    target_language: str = "fr",
) -> str | None:
    """Prompt système du namer, ou `None` si la version n'embarque pas `namer.md`."""
    prompt_text = load_namer_prompt(prompts_dir, version)
    if prompt_text is None:
        return None
    return format_namer_prompt(prompt_text, source_language, target_language)


async def decided_entity_ids(session: AsyncSession, work_id: str) -> set[str]:
    """Entités de l'œuvre déjà tranchées, tout auteur confondu.

    D-N8 : une décision héritée d'une série ou corrigée par un humain n'est
    **jamais** re-tranchée ; une reprise de pré-passe ne re-paie pas non plus
    les lots de nommage déjà aboutis. Le scoping par œuvre suit la jointure
    `entities` (l'ID d'entité embarque l'œuvre, les lignes héritées de série
    sont copiées **dans** l'œuvre enfante — scoping préservé).
    """
    rows = (
        await session.execute(
            select(TermDecision.entity_id)
            .join(Entity, Entity.id == TermDecision.entity_id)
            .where(Entity.work_id == work_id)
        )
    ).scalars().all()
    return set(rows)


def select_unnamed(
    work_id: str, entities: list[ResolvedEntity], decided_ids: set[str]
) -> list[ResolvedEntity]:
    """Entités sans décision (fréquence décroissante) — le périmètre du namer.

    Le tri `(-fréquence, forme canonique)` garantit des lots déterministes
    quel que soit l'ordre d'arrivée de la réduction (invariant 1).
    """
    unnamed = [
        e
        for e in entities
        if entity_id(work_id, e.canonical_form) not in decided_ids
    ]
    return sorted(unnamed, key=lambda e: (-e.frequency, e.canonical_form))


def _occurrences(
    work: Work, entities: list[ResolvedEntity]
) -> dict[str, list[dict[str, str]]]:
    """Premiers extraits par entité : un scan du corpus, déterministe.

    Aho-Corasick sur les formes canoniques et alias des entités du lot
    (invariant 3 : matching exact, pas de vectoriel) ; chapitres dans l'ordre,
    segments dans l'ordre — les `NAMING_EXCERPTS` premières occurrences
    seulement. Les extraits portent l'ID du segment (repère stable, jamais
    de texte brut comme clé).
    """
    wanted = {entity_id(work.id, e.canonical_form): e for e in entities}
    index = AliasIndex(
        [
            (alias, eid)
            for eid, e in wanted.items()
            for alias in (e.canonical_form, *e.aliases)
        ]
    )
    found: dict[str, list[dict[str, str]]] = {eid: [] for eid in wanted}
    remaining = len(wanted) * NAMING_EXCERPTS
    if remaining == 0:
        return found
    for chapter in sorted(work.chapters, key=lambda c: c.index):
        for seg in sorted(chapter.segments, key=lambda s: s.index):
            if remaining <= 0:
                return found
            for eid in sorted(index.entities_in(seg.source_text)):
                if len(found[eid]) < NAMING_EXCERPTS:
                    found[eid].append(
                        {
                            "segment_id": seg.id,
                            "excerpt": seg.source_text[:NAMING_EXCERPT_CHARS],
                        }
                    )
                    remaining -= 1
    return found


def build_naming_payload(
    work: Work,
    batch: list[ResolvedEntity],
    occurrences: dict[str, list[dict[str, str]]],
    *,
    work_summary: str | None = None,
    style_guide: dict[str, Any] | None = None,
    prior_decisions: list[dict[str, str]] | None = None,
    translation_policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Corps du message utilisateur pour un lot de nommage.

    En-tête (cohérence éditoriale) : résumé d'œuvre, guide de style, formes
    cibles déjà arrêtées (héritées de série, lots précédents). Puis une entrée
    par entité du lot : les extraits donnent la matière des décisions ; une
    entité sans extrait (forme hallucinée par l'extraction) reste présentée : le
    namer tranche sur la forme seule.

    Chaque entité porte en plus la forme mécanique par défaut (`forme_mecanique`),
    sa stratégie (`strategie_mecanique`) et la liste bornée des candidats
    déterministes (`formes_mecaniques_candidates`, forme par défaut en tête) :
    ce sont des **candidats** (D-N2), jamais des décisions. Les profils sans
    translittération rendent `None` et une liste vide.

    La politique de noms du travail est jointe a chaque entite : une contrainte
    par categorie (personnages, organisations, lieux) accompagne la forme, pour
    que le namer ne l'applique jamais au mauvais type.
    """
    policy = normalize_policy(
        translation_policy if translation_policy is not None else work.translation_policy
    )
    entities_payload = []
    for e in batch:
        dimension = entity_dimension(e.type)
        candidates = mechanical_candidates(e, work.source_language)
        default_form = candidates[0] if candidates else None
        strategy = decide(e, work.source_language).strategie if default_form is not None else None
        entities_payload.append(
            {
                "entity_id": entity_id(work.id, e.canonical_form),
                "canonical_form": e.canonical_form,
                "type": e.type.value,
                "frequency": e.frequency,
                "first_chapter": e.first_chapter,
                "aliases": sorted(e.aliases),
                "occurrences": occurrences.get(entity_id(work.id, e.canonical_form), []),
                "politique_de_traduction_des_noms": (
                    policy[dimension.value] if dimension is not None else "auto"
                ),
                "forme_mecanique": default_form,
                "strategie_mecanique": strategy,
                "formes_mecaniques_candidates": candidates,
            }
        )
    return {
        "oeuvre": work.title,
        "source": get_profile(work.source_language).name,
        "cible": get_profile(work.target_language).name,
        "resume_oeuvre": work_summary,
        "guide_de_style": style_guide,
        "decisions_deja_arrettees": prior_decisions or [],
        "politique_de_traduction_des_noms": policy_payload(policy),
        "entites_a_trancher": entities_payload,
    }


def _lot_digest(
    work_id: str, batch: list[ResolvedEntity], source_language: str = "zh-s"
) -> str:
    """Empreinte des IDs du lot et des candidats mécaniques (triés).

    La clé ne porte jamais de texte brut : seules des empreintes sont concaténées
    par `idempotency_key`. L'empreinte des candidats change dès qu'un candidat
    (forme ou ordre) change, ce qui rejoue le nommage (D-N2, invariant 6).
    """
    entries = [
        {
            "entity_id": entity_id(work_id, e.canonical_form),
            "candidates": mechanical_candidates(e, source_language),
        }
        for e in sorted(batch, key=lambda item: entity_id(work_id, item.canonical_form))
    ]
    payload = json.dumps(
        {
            "v": NAMING_INPUT_VERSION,
            "candidate_version": MECHANICAL_CANDIDATE_VERSION,
            "entities": entries,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _with_collision_note(decision: Any, note: str) -> Any:
    """Ajoute un marquage interne de collision à la justification d'une décision."""
    justification = (decision.justification or "").strip()
    separator = " ; " if justification else ""
    return decision.model_copy(
        update={"justification": f"{justification}{separator}{note}"}
    )


def _validate_batch(
    work_id: str,
    batch: list[ResolvedEntity],
    result: NamingBatch,
    taken_forms: set[str],
    *,
    source_language: str = "zh-s",
    translation_policy: dict[str, Any] | None = None,
    stats: dict[str, int] | None = None,
    resolve_collisions: bool = False,
    existing_forms: set[str] | None = None,
) -> list[tuple[ResolvedEntity, Any]]:
    """Validation mécanique d'une réponse du namer (jamais d'entité perdue).

    - `entity_id` inconnu : écarté ;
    - `target_form` vide : écarté (le schéma l'exige déjà, la validation est
      redondante **volontairement** : le schéma est la frontière LLM, la
      mécanique est la frontière du système) ;
    - `transliterate` hors candidats : la forme est ramenée au candidat par
      défaut (liste vide : aucune contrainte), l'entité n'est jamais écartée ;
      le compteur `transliteration_normalized` et un log rendent l'écart visible ;
    - politique `keep` applicable au type : la stratégie et la forme source sont
      forcées (choix explicite, D-N10), compteur `policy_kept` ;
    - collision exacte dans le lot : la première entité par ordre de fréquence
      l'emporte, les suivantes restent non décidées ;
    - collision avec une forme déjà tranchée (`taken_forms`) : écartée ;
    - `short_form` hors personnage : ignoré.

    `resolve_collisions` (routage automatique des entités `delta`, w003) : une
    collision n'écarte plus la décision. La forme reste inchangée, la
    justification porte le rang déterministe (intra-périmètre, calculé après
    validation) ou la mention d'une décision existante (hors périmètre, jamais
    modifiée). Le namer termine donc toujours sur son périmètre ; la revue
    ciblée route ensuite les collisions au conseil.

    `existing_forms` : formes déjà décidées **hors périmètre** (pour distinguer,
    dans le marquage, une collision avec une décision existante d'une collision
    avec une décision du run courant acceptée dans un lot précédent).

    La politique `translate` n'est **pas** appliquée ici : la revue route les
    violations ; `meaningful`/`auto` ne contraignent rien.

    Retourne les couples (entité, décision) validés, dans l'ordre du lot.
    """
    by_id = {entity_id(work_id, e.canonical_form): e for e in batch}
    policy = normalize_policy(translation_policy)
    existing_forms = existing_forms or set()
    seen_forms: set[str] = set()
    validated: list[tuple[ResolvedEntity, Any]] = []
    for decision in result.decisions:
        entity = by_id.get(decision.entity_id)
        if entity is None:
            continue
        if value_for_entity(policy, entity.type) == PolicyValue.KEEP:
            forced = decision.strategie != "keep" or (
                decision.target_form.strip() != entity.canonical_form
            )
            if forced and stats is not None:
                stats["policy_kept"] = stats.get("policy_kept", 0) + 1
            decision = decision.model_copy(
                update={"strategie": "keep", "target_form": entity.canonical_form}
            )
        form = decision.target_form.strip()
        if not form:
            continue
        if decision.strategie == "transliterate":
            candidates = mechanical_candidates(entity, source_language)
            if candidates and form not in candidates:
                default = candidates[0]
                if stats is not None:
                    stats["transliteration_normalized"] = (
                        stats.get("transliteration_normalized", 0) + 1
                    )
                logger.warning(
                    "transliteration namer normalisée vers le candidat mécanique "
                    "par défaut",
                    extra={
                        "entity_id": decision.entity_id,
                        "returned_form": form,
                        "candidate": default,
                    },
                )
                decision = decision.model_copy(update={"target_form": default})
                form = default
        if form in seen_forms or form in taken_forms:
            if not resolve_collisions:
                continue
            if form in existing_forms and form not in seen_forms:
                decision = _with_collision_note(
                    decision,
                    f"collision de forme cible « {form} » avec une décision "
                    "existante ; marquage interne (décision existante conservée)",
                )
        seen_forms.add(form)
        validated.append((entity, decision))
    return validated


def _decision_row(
    work: Work, entity: ResolvedEntity, decision: Any
) -> NomenclatureDecision:
    """Décision de nomenclature équivalente (revue et persistance communes).

    `confidence` voyage en donnée (routage par risque de la revue, N3) et vit
    en colonne à la persistance (N5, migration `0020`) — plus de marqueur dans
    la justification, qui reste le raisonnement seul ; `mechanical_form` reste
    `None` — une décision éditoriale n'a pas de forme mécanique (D-N2 niveau 1).
    """
    parts = [decision.justification.strip()]
    if decision.short_form and entity.type.value == "character":
        parts.append(f"Diminutif : {decision.short_form}.")
    return NomenclatureDecision(
        entity=entity,
        target_form=decision.target_form.strip(),
        strategie=f"namer : {decision.strategie}",
        justification=" ".join(parts),
        mechanical_form=None,
        confidence=decision.confidence,
    )


async def _persist_naming_decisions(
    session: AsyncSession, work: Work, decisions: list[NomenclatureDecision]
) -> None:
    """Persiste les décisions du namer (`version=1`, append-only, idempotent).

    Mêmes conventions que `nomenclature.persist_decisions` : une entité déjà
    tranchée (tout auteur) n'est jamais re-tranchée ici.
    """
    for d in decisions:
        eid = entity_id(work.id, d.entity.canonical_form)
        existing = (
            (
                await session.execute(
                    select(TermDecision).where(
                        TermDecision.entity_id == eid, TermDecision.version == 1
                    )
                )
            )
            .scalars()
            .first()
        )
        if existing is not None:
            continue
        session.add(
            TermDecision(
                entity_id=eid,
                target_form=d.target_form,
                strategie=d.strategie,
                justification=d.justification,
                valid_from_chapter=d.entity.first_chapter,
                version=1,
                auteur="namer",
                confidence=d.confidence,
            )
        )
    await session.flush()


def _annotate_collision_ranks(
    work_id: str,
    validated_batches: list[list[tuple[ResolvedEntity, Any]]],
) -> list[list[tuple[ResolvedEntity, Any]]]:
    """Marque les collisions de forme cible intra-périmètre (w003).

    Le rang est calculé sur l'ensemble du périmètre validé, pas lot par lot :
    l'ordre est `-fréquence`, puis forme canonique — le même que
    `nomenclature.disambiguate_collisions`. La forme cible n'est jamais
    modifiée ; seule la justification porte le marquage interne.
    """
    entries: list[tuple[str, int, str, str]] = []
    for validated in validated_batches:
        for entity, decision in validated:
            entries.append(
                (
                    entity_id(work_id, entity.canonical_form),
                    entity.frequency,
                    entity.canonical_form,
                    decision.target_form.strip(),
                )
            )
    by_form: dict[str, list[tuple[str, int, str, str]]] = {}
    for entry in entries:
        by_form.setdefault(entry[3], []).append(entry)
    notes: dict[tuple[str, str], str] = {}
    for form, group in by_form.items():
        if len(group) < 2:
            continue
        ordered = sorted(group, key=lambda item: (-item[1], item[2]))
        total = len(ordered)
        for rank, (eid, _frequency, _canonical, _form) in enumerate(ordered, start=1):
            notes[(eid, form)] = collision_rank_note(form, rank, total)
    if not notes:
        return validated_batches
    annotated: list[list[tuple[ResolvedEntity, Any]]] = []
    for validated in validated_batches:
        annotated.append(
            [
                (
                    entity,
                    _with_collision_note(
                        decision,
                        notes[
                            (
                                entity_id(work_id, entity.canonical_form),
                                decision.target_form.strip(),
                            )
                        ],
                    )
                    if (
                        entity_id(work_id, entity.canonical_form),
                        decision.target_form.strip(),
                    )
                    in notes
                    else decision,
                )
                for entity, decision in validated
            ]
        )
    return annotated


async def _work_summary(session: AsyncSession, work_id: str) -> str | None:
    """Résumé d'œuvre le plus récent (`scope="work"`), s'il existe."""
    row = (
        (
            await session.execute(
                select(Summary)
                .where(
                    Summary.work_id == work_id,
                    Summary.scope == "work",
                )
                .order_by(Summary.version.desc())
                .limit(1)
            )
        )
        .scalars()
        .first()
    )
    return row.text if row is not None else None


async def _style_guide(session: AsyncSession, work_id: str) -> dict[str, Any] | None:
    """Guide de style le plus récent, s'il existe (nécessairement : le nommage
    vient après l'étape guide de style dans la chaîne de pré-passe)."""
    row = (
        (
            await session.execute(
                select(StyleGuide)
                .where(StyleGuide.work_id == work_id)
                .order_by(StyleGuide.version.desc())
                .limit(1)
            )
        )
        .scalars()
        .first()
    )
    return row.content if row is not None else None


async def name_entities(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    entities: list[ResolvedEntity],
    *,
    system_prompt: str,
    prompt_version: str,
    model: str,
    role: str = "namer",
    decided_ids: set[str] | None = None,
    checkpoint: Checkpoint | None = None,
    progress: NamingProgressFn | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = DEFAULT_PHASE_CONCURRENCY,
) -> list[NomenclatureDecision]:
    """Nomme les entités encore non décidées (rôle `namer`, plan N2).

    Depuis D-N2, le périmètre est **toutes** les entités sans décision, pas
    seulement celles qu'aucune règle mécanique n'a tranchées : la forme
    mécanique est un candidat fourni au payload, jamais une décision persistée.

    `role` : `namer` si configuré, repli `analyst` (le pipeline tranche) ; le
    `model` effectif entre dans la clé d'idempotence (invariant 6).
    `decided_ids` : entités déjà tranchées **hors base** (décisions d'un appel
    antérieur du run) — les décisions en base sont lues ici (D-N8). Les lots
    sont indépendants : ils tournent en parallèle (une session par lot), les
    décisions validées sont agrégées dans l'ordre des lots, jamais à l'arrivée.

    Retour : **toutes** les décisions du namer en base pour ces entités (celles
    du run courant et celles d'une reprise antérieure), enveloppées en
    `NomenclatureDecision` (revue et persistance partagent les conventions de
    la nomenclature). La cohérence inter-lots est tenue par la validation
    séquentielle dans l'ordre des lots : les formes déjà tranchées, puis celles
    acceptées par les lots précédents, sont exclues des collisions.
    """
    if decided_ids is None:
        decided_ids = set()
    decided_ids = decided_ids | await decided_entity_ids(session, work.id)
    unnamed = select_unnamed(work.id, entities, decided_ids)
    if not unnamed:
        return await stored_naming_decisions(session, work, entities)
    batches = [
        unnamed[i : i + NAMING_CHUNK] for i in range(0, len(unnamed), NAMING_CHUNK)
    ]
    await _naming_report(
        progress, 0, len(batches), "nommage des entités non décidées"
    )
    # En-têtes du lot : résumé d'œuvre et guide de style existent déjà à cette
    # étape de la chaîne ; les formes déjà tranchées bornent la cohérence
    # (toutes versions confondues — une forme jamais utilisée est plus sûre
    # qu'une forme réutilisée).
    work_summary = await _work_summary(session, work.id)
    style_guide = await _style_guide(session, work.id)
    # Politique de noms : bloc systeme explicite + copie dans chaque entite du
    # lot. L'empreinte entre dans la cle : un changement de politique rejoue le
    # nommage des entites **encore non decidees**, jamais les decisions prises.
    policy = normalize_policy(work.translation_policy)
    system_with_policy = f"{system_prompt}\n\n{policy_block(policy)}"
    policy_print = name_policy_fingerprint(policy)
    decided_rows = (
        (
            await session.execute(
                select(TermDecision)
                .join(Entity, Entity.id == TermDecision.entity_id)
                .where(Entity.work_id == work.id)
                .order_by(TermDecision.entity_id)
            )
        )
        .scalars()
        .all()
    )
    all_decided_forms: dict[str, str] = {
        d.target_form: d.strategie or "" for d in decided_rows
    }
    done = 0

    async def _one(indexed: tuple[int, list[ResolvedEntity]]) -> NamingBatch:
        nonlocal done
        lot, batch = indexed
        if checkpoint is not None:
            await checkpoint()
        payload = build_naming_payload(
            work,
            batch,
            _occurrences(work, batch),
            work_summary=work_summary,
            style_guide=style_guide,
            prior_decisions=[
                {"target_form": form, "strategie": strategie}
                for form, strategie in sorted(all_decided_forms.items())[
                    :NAMING_PRIOR_DECISIONS
                ]
            ],
            translation_policy=policy,
        )
        user = json.dumps(payload, ensure_ascii=False)
        key = idempotency_key(
            "naming",
            work.id,
            f"b{lot}.{_lot_digest(work.id, batch, work.source_language)}",
            prompt_version,
            model,
            prompt_fingerprint(system_with_policy),
            policy_print,
        )
        plan = CallPlan(
            role=role,
            messages=[
                {"role": "system", "content": system_with_policy},
                {"role": "user", "content": user},
            ],
            key=key,
        )
        # Réparation d'une réponse inexploitable (boucle de raisonnement,
        # sortie tronquée) : demande resserrée + mention de l'échec — appel
        # différent, clé propre (invariant 6, motif des pliages).
        repair_messages = [dict(message) for message in plan.messages]
        repair_messages[-1]["content"] += (
            "\n\nTa réponse précédente était inutilisable (trop longue ou tronquée). "
            "Réponds brièvement et directement avec le JSON du schéma demandé, "
            "sans commentaire ni détour."
        )
        repair = CallPlan(
            role=role,
            messages=repair_messages,
            key=idempotency_key(key, "repair"),
            thinking=False,
        )
        async with unit_session(session_factory, session) as s:
            result, _call = await gateway.complete_resilient(
                session=s,
                plan=plan,
                schema=NamingBatch,
                prompt_version=prompt_version,
                replays=[repair],
            )
            await s.commit()
        done += 1
        await _naming_report(progress, done, len(batches), f"lot {lot + 1}/{len(batches)}")
        return result

    # Les appels LLM des lots sont parallèles ; la **validation et la
    # persistance** sont séquentielles, dans l'ordre des lots : les formes
    # acceptées d'un lot alimentent `taken_forms` pour les suivants, donc deux
    # entités de lots différents ne reçoivent jamais la même forme cible, et
    # la gagnante est déterministe (ordre des lots, jamais d'arrivée).
    results = await fan_out(
        list(enumerate(batches)), _one, limit=unit_limit(session_factory, concurrency)
    )
    taken_forms = set(all_decided_forms)
    validation_stats: dict[str, int] = {}
    for batch, result in zip(batches, results, strict=True):
        validated = _validate_batch(
            work.id,
            batch,
            result,
            taken_forms,
            source_language=work.source_language,
            translation_policy=policy,
            stats=validation_stats,
        )
        lot_decisions = [_decision_row(work, e, d) for e, d in validated]
        await _persist_naming_decisions(session, work, lot_decisions)
        await session.commit()
        taken_forms.update(d.target_form for d in lot_decisions)
    return await stored_naming_decisions(session, work, entities)


async def _persist_rename_decisions(
    session: AsyncSession, work: Work, decisions: list[NomenclatureDecision]
) -> None:
    """Persiste les décisions du renommage : **v+1** par entité, append-only.

    Contrairement à la pré-passe (`_persist_naming_decisions`, version 1), la
    migration écrit une nouvelle version **au-dessus** de l'historique : la
    décision « identité » d'origine reste consultable (provenance complète,
    invariant 9). La sélection en amont garantit qu'aucune ligne plus récente
    n'existe — un re-jeu ne re-sélectionne jamais une entité déjà re-tranchée
    (idempotent, plan nommage N7).
    """
    for d in decisions:
        eid = entity_id(work.id, d.entity.canonical_form)
        max_version = (
            (
                await session.execute(
                    select(func.max(TermDecision.version)).where(
                        TermDecision.entity_id == eid
                    )
                )
            ).scalar_one()
        )
        session.add(
            TermDecision(
                entity_id=eid,
                target_form=d.target_form,
                strategie=d.strategie,
                justification=d.justification,
                valid_from_chapter=d.entity.first_chapter,
                version=int(max_version or 0) + 1,
                auteur="namer",
                confidence=d.confidence,
            )
        )
    await session.flush()


async def rename_entities(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    scope: list[ResolvedEntity],
    *,
    system_prompt: str,
    prompt_version: str,
    model: str,
    role: str = "namer",
    taken_forms: dict[str, str] | None = None,
    checkpoint: Checkpoint | None = None,
    progress: NamingProgressFn | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = DEFAULT_PHASE_CONCURRENCY,
    progress_message: str = "re-nommage des décisions identité héritées",
    resolve_collisions: bool = False,
) -> list[NomenclatureDecision]:
    """Re-tranche un périmètre **fixé** (migration N7) : le namer écrit une v+1.

    Même lot, même payload, même validation mécanique que `name_entities`
    (quel que soit l'auteur de la décision remplacée) — trois différences
    seulement :
    - le périmètre est **donné** (les décisions « identité » de repli
      sélectionnées par `bible.rename`), pas dérivé des entités sans
      décision ;
    - `taken_forms` vient de l'appelant : les formes cibles déjà prises par
      les entités **hors périmètre** (mécaniques, héritées, humaines) — les
      formes du périmètre sont remplacées, elles ne comptent pas comme prises ;
    - la persistance écrit une **v+1** append-only (l'historique reste, D-N8).

    L'en-tête « décisions déjà arrêtées » n'annonce que les formes hors
    périmètre : présenter la justification de repli « identité » au namer
    réintroduirait le biais d'acquiescement que N1/D-N1 a supprimé.

    Dégradation sûre : une entité absente de la réponse, une forme vide, un ID
    inconnu ou une forme en collision **garde sa décision courante** (jamais
    d'entité perdue, jamais de forme vide) — le run suivant la re-sélectionne.
    `resolve_collisions` (routage delta, w003) : une collision n'écarte plus la
    décision, elle est conservée et marquée dans sa justification (rang
    déterministe intra-périmètre, ou décision existante hors périmètre jamais
    modifiée) ; le namer termine toujours, la revue route au conseil.
    La réponse d'un lot est mise en cache par sa clé (invariant 6) : un re-jeu
    de même contenu re-paie le lot.

    Retour : les décisions re-tranchées, enveloppées en `NomenclatureDecision`
    (matière de la revue ciblée, même conventions que la pré-passe).
    """
    ordered = sorted(scope, key=lambda e: (-e.frequency, e.canonical_form))
    if not ordered:
        return []
    retained = dict(taken_forms or {})
    batches = [
        ordered[i : i + NAMING_CHUNK] for i in range(0, len(ordered), NAMING_CHUNK)
    ]
    await _naming_report(progress, 0, len(batches), progress_message)
    work_summary = await _work_summary(session, work.id)
    style_guide = await _style_guide(session, work.id)
    policy = normalize_policy(work.translation_policy)
    system_with_policy = f"{system_prompt}\n\n{policy_block(policy)}"
    policy_print = name_policy_fingerprint(policy)
    done = 0

    async def _one(indexed: tuple[int, list[ResolvedEntity]]) -> NamingBatch:
        nonlocal done
        lot, batch = indexed
        if checkpoint is not None:
            await checkpoint()
        payload = build_naming_payload(
            work,
            batch,
            _occurrences(work, batch),
            work_summary=work_summary,
            style_guide=style_guide,
            prior_decisions=[
                {"target_form": form, "strategie": strategie}
                for form, strategie in sorted(retained.items())[:NAMING_PRIOR_DECISIONS]
            ],
            translation_policy=policy,
        )
        user = json.dumps(payload, ensure_ascii=False)
        key = idempotency_key(
            "naming",
            work.id,
            f"b{lot}.{_lot_digest(work.id, batch, work.source_language)}",
            prompt_version,
            model,
            prompt_fingerprint(system_with_policy),
            policy_print,
        )
        plan = CallPlan(
            role=role,
            messages=[
                {"role": "system", "content": system_with_policy},
                {"role": "user", "content": user},
            ],
            key=key,
        )
        # Réparation d'une réponse inexploitable (boucle de raisonnement,
        # sortie tronquée) : demande resserrée + mention de l'échec — appel
        # différent, clé propre (invariant 6, motif des pliages).
        repair_messages = [dict(message) for message in plan.messages]
        repair_messages[-1]["content"] += (
            "\n\nTa réponse précédente était inutilisable (trop longue ou tronquée). "
            "Réponds brièvement et directement avec le JSON du schéma demandé, "
            "sans commentaire ni détour."
        )
        repair = CallPlan(
            role=role,
            messages=repair_messages,
            key=idempotency_key(key, "repair"),
            thinking=False,
        )
        async with unit_session(session_factory, session) as s:
            result, _call = await gateway.complete_resilient(
                session=s,
                plan=plan,
                schema=NamingBatch,
                prompt_version=prompt_version,
                replays=[repair],
            )
            await s.commit()
        done += 1
        await _naming_report(progress, done, len(batches), f"lot {lot + 1}/{len(batches)}")
        return result

    results = await fan_out(
        list(enumerate(batches)), _one, limit=unit_limit(session_factory, concurrency)
    )
    taken = set(retained)
    renamed: list[NomenclatureDecision] = []
    validation_stats: dict[str, int] = {}
    validated_batches: list[list[tuple[ResolvedEntity, Any]]] = []
    for batch, result in zip(batches, results, strict=True):
        validated = _validate_batch(
            work.id,
            batch,
            result,
            taken,
            source_language=work.source_language,
            translation_policy=policy,
            stats=validation_stats,
            resolve_collisions=resolve_collisions,
            existing_forms=set(retained),
        )
        validated_batches.append(validated)
        taken.update(decision.target_form.strip() for _entity, decision in validated)
    if resolve_collisions:
        validated_batches = _annotate_collision_ranks(work.id, validated_batches)
    for validated in validated_batches:
        lot_decisions = [_decision_row(work, e, d) for e, d in validated]
        await _persist_rename_decisions(session, work, lot_decisions)
        await session.commit()
        renamed.extend(lot_decisions)
    return renamed


async def stored_naming_decisions(
    session: AsyncSession, work: Work, entities: list[ResolvedEntity]
) -> list[NomenclatureDecision]:
    """Décisions du namer **en base** (`auteur="namer"`, `version=1`) pour ces entités.

    Source de vérité du périmètre de revue : après une reprise (lots déjà
    commités avant un crash), les décisions du namer persistées par un run
    précédent doivent être relues comme celles du run courant. Ordre
    déterministe `(-fréquence, forme canonique)`.
    """
    rows = (
        (
            await session.execute(
                select(TermDecision)
                .join(Entity, Entity.id == TermDecision.entity_id)
                .where(
                    Entity.work_id == work.id,
                    TermDecision.auteur == "namer",
                    TermDecision.version == 1,
                )
            )
        )
        .scalars()
        .all()
    )
    by_entity_id = {entity_id(work.id, e.canonical_form): e for e in entities}
    out: list[NomenclatureDecision] = []
    for row in rows:
        entity = by_entity_id.get(row.entity_id)
        if entity is None:
            continue
        out.append(
            NomenclatureDecision(
                entity=entity,
                target_form=row.target_form,
                strategie=row.strategie or "namer",
                justification=row.justification or "",
                mechanical_form=None,
                # Colonne d'abord (N5, migration 0020) ; marqueur historique en
                # repli pour les lignes persistées avant la colonne — jamais de
                # re-tranchement, le routage par risque garde sa matière.
                confidence=(
                    row.confidence
                    if row.confidence is not None
                    else _confidence_from_justification(row.justification)
                ),
            )
        )
    return sorted(out, key=lambda d: (-d.entity.frequency, d.entity.canonical_form))


async def _naming_report(
    progress: NamingProgressFn | None, current: int, total: int, message: str
) -> None:
    """Segment de progression du nommage : repart à zéro par lot."""
    if progress is not None:
        await progress(
            progress_event(
                "nommage",
                current,
                total,
                message,
                task=counter(current, total, "calls", "naming"),
            )
        )
