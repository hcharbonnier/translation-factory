"""D-9 — découverte delta d'entités (entre deux lots d'arcs et en fin de run).

La bible est « enrichie en continu » (invariant 2) sans contredire le gel d'un
lot (invariant 8) : le delta s'exécute **entre** deux lots d'arcs et en fin de
run, jamais pendant qu'un lot lit la bible. Deux canaux de découverte :

1. **Locuteurs de la scène** : les `speakers[].entity` de l'analyse de scène qui
   ne se rattachent à aucun alias connu (F-2 : le prompt de scène rend la forme
   de surface des locuteurs non rattachés — ces surfaces deviennent des
   candidats).
2. **Balayage d'extraction delta** : un appel `extractor` léger par chapitre du
   lot (`prompts/{version}/delta-extract.md`, sorties structurées
   `DeltaExtraction`), diffé contre les formes connues de la bible.

Sémantique d'écriture (append-only, invariant 9) :

- Chaque forme nouvelle devient une entité (`Entity`) + une ligne d'alias
  `auteur="delta"`, **datée par balayage du texte source** (première/dernière
  occurrence réelle, même appariement que la détection de présence —
  l'anti-spoiler est exact, jamais approximatif).
- Aucune décision de terminologie n'est écrite : une entité `delta` reste
  **non décidée** jusqu'au `namer` (jamais de repli « identité »).
- Aucune décision existante n'est modifiée ; les lignes `delta` survivent à
  toute re-dérivation du pré-passe (comme les lignes `inherited`).
- `invalidate_stale` ne marque que les fenêtres dont le texte contient la
  nouvelle forme : le `context_hash` ne porte que les entités `present`
  (déjà vrai par construction) et les lignes `delta` sont écrites en `version`
  1, sans faire avancer le `bible_version` agrégé.

Écarts assumés : une fusion de variantes arbitraire n'est pas tentée (`Han` ⊂
`Hannah` n'est pas une variante). Seule une forme nue reliée à une forme plus
spécifique par un bord **purement quantifié** (`野马GT` ⊂ `11款野马GT`, w003) est
fusionnée comme alias ; toute autre contenance (`福特野马GT`, `野马GT赛车`) reste
deux entités que le namer tranche. Les surfaces décorées (`《X》`) sont
normalisées à l'entrée, comme dans le pré-passe.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.audit.invalidation import invalidate_stale
from factory.bible.quality import foreign_script_chars
from factory.config import Settings
from factory.context.alias_index import AliasIndex
from factory.db import persist
from factory.db.orm import Alias, Entity, TermDecision
from factory.languages import (
    alias_form_word_bounded_anywhere,
    alias_match_word_bounded,
    compact_form_key,
    form_uses_spaces,
    get_profile,
)
from factory.llm.budget import BudgetExceeded
from factory.llm.client import CallPlan, LlmGateway, idempotency_key, prompt_fingerprint
from factory.llm.parallel import fan_out, unit_limit, unit_session
from factory.llm.roles import ModelsConfig
from factory.models.bible import EntityType
from factory.models.ir import Chapter, Work, chapter_hash
from factory.models.prepass import DeltaExtraction
from factory.models.translation import SceneAnalysis
from factory.orchestration.errors import JobCanceled
from factory.prepass.map import MAP_INPUT_VERSION, ProgressFn, _chapter_text
from factory.prepass.reduce import entity_id, normalize_entity_form

logger = logging.getLogger(__name__)

#: Provenance des lignes découvertes par le delta (append-only, invariant 9).
DELTA_AUTHOR = "delta"

DELTA_EXTRACT_PROMPT_FILE = "delta-extract.md"

#: Formes de repli de `Speaker.entity` : aucun rattachement connu, aucune
#: surface exploitable — jamais un candidat delta.
_NON_FORMS = frozenset({"unknown", "inconnu", "inconnue", "inconnus", "inconnues"})

#: Pronoms et mots grammaticaux courants : jamais une forme d'entité (F-2). Une
#: surface pronominale — sous-chaîne pour les scripts sans espaces — matcherait
#: presque tout le corpus, créerait une entité parasite et invaliderait le
#: corpus entier (`new_entity_chapters`). Clés compactes.
_NON_NAME_FORMS = frozenset(
    {
        "我", "你", "您", "他", "她", "它", "牠", "祂", "咱", "俺",
        "我们", "你们", "他们", "她们", "它们", "咱们",
        "私", "僕", "彼", "彼女", "あなた",
        "i", "me", "we", "us", "you", "he", "him", "she", "her", "it",
        "they", "them",
        "je", "tu", "il", "elle", "on", "nous", "vous", "ils", "elles",
        "ich", "du", "er", "sie", "es", "wir", "ihr",
    }
)

#: Longueur maximale d'une surface candidate (garde-fou anti-bruit).
_MAX_FORM_LEN = 120

#: Bord quantifié d'une forme plus spécifique (w003) : millésime, édition,
#: numéro de modèle (`11款野马GT`, `2011款野马GT`, `三代野马GT`). Seul un bord
#: fait exclusivement d'un nombre et, éventuellement, d'un classificateur
#: borné relie une forme nue à une forme plus spécifique ; tout autre ajout
#: (`福特野马GT`, `野马GT赛车`) est un vrai désaccord de surface que le namer
#: tranche.
_QUANTIFIED_EDGE_RE = re.compile(
    r"^\s*(?:第\s*)?(?:[0-9０-９]+|[一二两俩三四五六七八九十百千万几数]+)\s*"
    r"(?:款|年|式|代|型|届|号|期|版|季|批)?\s*$"
)


@dataclass(frozen=True)
class DeltaObservation:
    """Une observation de forme datée : un locuteur de scène ou une surface du balayage."""

    form: str
    chapter: int
    source: str = "scene"  # scene | sweep
    type: str = EntityType.CHARACTER.value


@dataclass
class _Candidate:
    """Groupe de surfaces par clé compacte : la future entité delta."""

    canonical_form: str
    type: str
    forms: list[str]
    first_chapter: int


@dataclass
class DeltaPersistResult:
    new_entity_ids: list[str] = field(default_factory=list)
    new_forms: list[str] = field(default_factory=list)
    #: Chapitres dont le texte contient une forme d'une **nouvelle** entité :
    #: seuls ceux-là peuvent changer de `context_hash` (invalidation ciblée).
    new_entity_chapters: list[int] = field(default_factory=list)
    #: Une variante exacte a été rattachée à une entité connue : toute fenêtre
    #: où cette entité est présente change de ref d'alias (invalidation large).
    added_aliases: bool = False
    #: Formes candidates rejetées faute d'occurrence dans le texte source
    #: (surface cible, translittération ou périphrase). Jamais persistées.
    dropped_forms: list[str] = field(default_factory=list)

    @property
    def dropped_count(self) -> int:
        """Nombre de formes candidates rejetées (observabilité)."""
        return len(self.dropped_forms)


@dataclass
class DeltaPhaseResult:
    """Bilan de la phase delta (jamais silencieux — A-8)."""

    work_id: str
    new_entity_ids: list[str] = field(default_factory=list)
    new_forms: list[str] = field(default_factory=list)
    invalidated_chapters: list[int] = field(default_factory=list)
    #: Échecs du balayage par chapitre (`(index, cause)`) — jamais bloquants.
    sweep_failures: list[tuple[int, str]] = field(default_factory=list)
    #: Balayage sauté (prompt absent de `prompts/{version}/`) : canal 2 inactif.
    sweep_skipped: bool = False
    #: Formes candidates rejetées faute d'occurrence dans le texte source.
    dropped_forms: list[str] = field(default_factory=list)

    @property
    def dropped_count(self) -> int:
        """Nombre de formes candidates rejetées (observabilité)."""
        return len(self.dropped_forms)


def clean_form(raw: str) -> str | None:
    """Normalise une surface candidate : `None` si non exploitable.

    Même normalisation de surface que le pré-passe (`normalize_entity_form`) :
    préfixe d'identifiant de segment et délimiteurs décoratifs (`《X》`, `「X」`,
    guillemets) retirés. Sans elle, le delta créait une forme canonique
    `《修真40000年》` distincte de la mention `修真40000年` (w003) : deux
    entités pour une seule surface, puis collision au nommage.
    """
    form = normalize_entity_form(raw or "").strip()
    if not form or form.casefold() in _NON_FORMS:
        return None
    if "\n" in form or len(form) > _MAX_FORM_LEN:
        return None
    key = compact_form_key(form)
    if not key or key in _NON_NAME_FORMS:
        return None
    # Scripts sans espaces : un caractère isolé (他, kana) est un pronom ou une
    # particule, jamais un nom — deux caractères est le minimum crédible, même
    # seuil que `TermRules.variant_min_len` (D-3).
    if not form_uses_spaces(form) and len(key) < 2:
        return None
    return form


def is_quantified_variant(short_key: str, long_key: str) -> bool:
    """Vrai si `short_key` est une forme nue d'une forme plus spécifique (w003).

    `long_key` doit être `short_key` précédé ou suivi d'un bord **purement
    quantifié** (`_QUANTIFIED_EDGE_RE`) : `野马GT` ⊂ `11款野马GT` est une
    variante de surface (millésime), tandis que `福特野马GT` (marque) ou
    `野马GT赛车` (modèle distinct) restent deux entités que le namer tranche.

    Gardes de sûreté : la forme nue porte au moins une lettre (un nombre seul
    n'est jamais fusionné), sa clé compacte fait au moins deux caractères, et
    une forme de script à espaces doit être un **mot entier** de la forme
    longue (`GT` ⊂ `GTX` n'est pas une variante).
    """
    if not short_key or short_key == long_key or len(short_key) < 2:
        return False
    if not any(char.isalpha() for char in short_key):
        return False
    if len(long_key) <= len(short_key) or short_key not in long_key:
        return False
    if long_key.endswith(short_key):
        extra = long_key[: len(long_key) - len(short_key)]
    elif long_key.startswith(short_key):
        extra = long_key[len(short_key) :]
    else:
        return False
    if not extra or _QUANTIFIED_EDGE_RE.match(extra) is None:
        return False
    if not alias_match_word_bounded(short_key):
        return True
    return alias_form_word_bounded_anywhere(long_key, short_key)


def _merge_quantified_groups(
    groups: dict[str, list[DeltaObservation]],
) -> dict[str, list[DeltaObservation]]:
    """Fusionne les groupes reliés par un bord quantifié (union déterministe)."""
    keys = sorted(groups)
    parent = {key: key for key in keys}

    def find(key: str) -> str:
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    for index, first in enumerate(keys):
        for second in keys[index + 1 :]:
            if not (
                is_quantified_variant(first, second)
                or is_quantified_variant(second, first)
            ):
                continue
            root_first, root_second = find(first), find(second)
            if root_first != root_second:
                parent[root_first] = root_second
    merged: dict[str, list[DeltaObservation]] = {}
    for key in keys:
        merged.setdefault(find(key), []).extend(groups[key])
    return merged


def _is_foreign_surface(form: str, source_language: str | None) -> bool:
    """Vrai si toutes les lettres de la forme sont hors des scripts source.

    Conservateur : une forme mixte (script source + lettres etrangeres) n'est
    pas "clairement" une surface cible et reste candidate. Un profil sans
    script declare rend le controle inerte (aucune regle inventee).
    """
    if not source_language:
        return False
    expected = get_profile(source_language).expected_scripts
    if not expected:
        return False
    foreign = foreign_script_chars(form, expected)
    if not foreign:
        return False
    letters = [char for char in form if char.isalpha()]
    return bool(letters) and all(char in foreign for char in letters)


def speaker_observations(
    scene: SceneAnalysis,
    chapter_index: int,
    *,
    source_text: str,
    source_language: str | None = None,
) -> list[DeltaObservation]:
    """Canal 1 : formes de locuteurs non triviales de l'analyse de scene.

    F-2 : `Speaker.entity` porte la forme de surface des locuteurs non
    rattaches. Defense en profondeur : la forme doit etre une sous-chaine
    verbatim du texte source du chapitre et ne peut pas etre entierement dans
    un script etranger au profil source ; une reponse cible (traduction,
    romanisation, periphrase) est rejetee avant de devenir candidate. Ce
    controle est une sous-chaine du chapitre ; le balayage de persistance reste
    `form_usage` (oeuvre entiere, memes frontieres que `from_chapter`). Le diff
    contre les formes connues reste fait par `persist_delta_entities` (la
    bible peut avoir change entre la traduction et la frontiere de lot).
    """
    observations: list[DeltaObservation] = []
    seen: set[str] = set()
    for speaker in scene.speakers:
        form = clean_form(speaker.entity)
        if form is None or form in seen:
            continue
        if form not in source_text:
            continue
        if _is_foreign_surface(form, source_language):
            continue
        seen.add(form)
        observations.append(
            DeltaObservation(form=form, chapter=chapter_index, source="scene")
        )
    return observations


def sweep_observations(
    extraction: DeltaExtraction, chapter_index: int
) -> list[DeltaObservation]:
    """Canal 2 : surfaces du balayage d'extraction delta, datées du chapitre balayé."""
    observations: list[DeltaObservation] = []
    seen: set[str] = set()
    for ent in extraction.entities:
        form = clean_form(ent.form)
        if form is None or form in seen:
            continue
        seen.add(form)
        observations.append(
            DeltaObservation(
                form=form, chapter=chapter_index, source="sweep", type=ent.type.value
            )
        )
    return observations


def candidate_entities(
    observations: list[DeltaObservation], known_forms: set[str]
) -> list[_Candidate]:
    """Diff déterministe : groupes par clé compacte, formes connues écartées.

    Règle de surface canonique identique au pré-passe (`_canonical_surface`) :
    la forme la plus complète, puis la plus fréquente, ex æquo lexicographique.
    Le type est choisi à la majorité, ex æquo par valeur d'énumération —
    déterministe, indépendant de l'ordre des canaux.
    """
    groups: dict[str, list[DeltaObservation]] = {}
    for obs in observations:
        key = compact_form_key(obs.form)
        if not key or key in known_forms:
            continue
        groups.setdefault(key, []).append(obs)
    # Quasi-doublons générique/spécifique (w003) : une forme nue reliée à une
    # forme plus spécifique par un bord quantifié rejoint le même candidat.
    # Les groupes restent triés par clé, donc le résultat est indépendant de
    # l'ordre des canaux.
    groups = _merge_quantified_groups(groups)
    candidates: list[_Candidate] = []
    for key in sorted(groups):
        obs_group = groups[key]
        counts = Counter(o.form for o in obs_group)
        canonical = sorted(
            counts.items(),
            key=lambda kv: (-len(compact_form_key(kv[0])), -kv[1], kv[0]),
        )[0][0]
        type_counts = Counter(o.type for o in obs_group)
        entity_type = sorted(type_counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        candidates.append(
            _Candidate(
                canonical_form=canonical,
                type=entity_type,
                forms=sorted(counts),
                first_chapter=min(o.chapter for o in obs_group),
            )
        )
    return candidates


def form_usage(work: Work, forms: list[str]) -> dict[str, list[int]]:
    """Occurrences de chaque forme dans le texte source, par chapitre croissant.

    Balayage déterministe avec **le même appariement** que la détection de
    présence (`AliasIndex`, frontières de mot par profil source) : les dates
    d'alias sont exactes, l'anti-spoiler ne devine jamais.
    """
    unique = [f for f in dict.fromkeys(forms) if f]
    usage: dict[str, list[int]] = {f: [] for f in unique}
    if not unique:
        return usage
    index = AliasIndex(
        [(f, f) for f in unique], source_language=work.source_language
    )
    for chapter in sorted(work.chapters, key=lambda c: c.index):
        found: set[str] = set()
        for seg in chapter.segments:
            for match in index.detect(seg.source_text):
                found.add(match.form)
        for form in found:
            usage[form].append(chapter.index)
    return usage


async def known_form_targets(session: AsyncSession, work_id: str) -> dict[str, list[str]]:
    """Clé compacte → IDs des entités connues, alias et formes canoniques.

    Une clé partagée par plusieurs entités signale un homonyme scindé (D-4) :
    le delta ne rattache jamais de variante à un groupe ambigu.
    """
    alias_rows = (
        await session.execute(
            select(Alias.alias_form, Alias.entity_id)
            .join(Entity, Alias.entity_id == Entity.id)
            .where(Entity.work_id == work_id)
        )
    ).all()
    canonical_rows = (
        await session.execute(
            select(Entity.canonical_form, Entity.id).where(Entity.work_id == work_id)
        )
    ).all()
    targets: dict[str, set[str]] = {}
    for form, eid in (*alias_rows, *canonical_rows):
        # Même normalisation que `clean_form` : une surface historique décorée
        # (`《X》`) et sa mention nue partagent la clé — un re-jeu sur une bible
        # créée avant le correctif n'ajoute pas un doublon (w003).
        key = compact_form_key(normalize_entity_form(form))
        if key:
            targets.setdefault(key, set()).add(eid)
    return {key: sorted(ids) for key, ids in targets.items()}


async def known_entity_forms(session: AsyncSession, work_id: str) -> set[str]:
    """Clés compactes de toutes les formes déjà connues (alias + formes canoniques)."""
    return set(await known_form_targets(session, work_id))


def known_quantified_target(
    candidate: _Candidate, targets: dict[str, list[str]]
) -> str | None:
    """Entité connue dont le candidat est une variante quantifiée (w003).

    Retourne l'ID unique si exactement une entité connue est reliée au candidat
    par `is_quantified_variant` (forme nue vs forme millésimée). Un homonyme
    partagé (plusieurs IDs) reste ambigu : aucun rattachement, le namer tranche.
    """
    candidate_key = compact_form_key(candidate.canonical_form)
    matches: set[str] = set()
    for key, ids in targets.items():
        if len(ids) != 1:
            continue
        if is_quantified_variant(candidate_key, key) or is_quantified_variant(
            key, candidate_key
        ):
            matches.add(ids[0])
    return matches.pop() if len(matches) == 1 else None


async def delta_undecided_entity_ids(
    session: AsyncSession, work_id: str
) -> list[str]:
    """Entités **créées par le delta** encore sans décision courante.

    Une entité est « issue du delta » dès qu'au moins un de ses alias porte
    `auteur="delta"` (provenance append-only, invariant 9). Elle n'entre dans le
    routage automatique que si elle n'a **aucune** décision courante
    (`load_bible` n'expose que la dernière version) : une décision héritée,
    humaine, namer, conseil ou mécanique n'est jamais re-tranchée (invariant 2).
    Tri stable par ID (invariant 1).
    """
    decided = select(TermDecision.entity_id)
    rows = (
        await session.execute(
            select(Entity.id)
            .join(Alias, Alias.entity_id == Entity.id)
            .where(
                Entity.work_id == work_id,
                Alias.auteur == DELTA_AUTHOR,
                Entity.id.not_in(decided),
            )
            .distinct()
            .order_by(Entity.id)
        )
    ).scalars().all()
    return list(rows)


async def _known_alias_forms(session: AsyncSession, work_id: str) -> set[str]:
    """Formes exactes déjà présentes dans la table d'alias (détection Aho-Corasick)."""
    return set(
        (
            await session.execute(
                select(Alias.alias_form)
                .join(Entity, Alias.entity_id == Entity.id)
                .where(Entity.work_id == work_id)
            )
        )
        .scalars()
        .all()
    )


async def persist_delta_entities(
    session: AsyncSession, work: Work, observations: list[DeltaObservation]
) -> DeltaPersistResult:
    """Persiste les entités découvertes (append-only, idempotent, non décidées).

    Une entité par clé compacte ; les alias sont datés par balayage du texte
    (`form_usage`), `auteur="delta"` en `version` 1 (jamais de saut du
    `bible_version` agrégé → aucune stale fantôme). Une entité déjà présente
    n'est jamais modifiée.

    Une surface **exacte** nouvelle dont la clé compacte ne désigne qu'une
    entité connue (ex. `WANG LIN` pour `Wang Lin`) est rattachée à cette entité
    comme alias `delta` : sans cette ligne, la détection exacte ne verrait pas
    la graphie et la fiche manquerait dans ces fenêtres. Une forme nue reliée à
    une entité connue par un bord quantifié (`野马GT` pour `11款野马GT`, w003)
    suit la même voie : alias, jamais un doublon d'entité. Les clés connues
    sont normalisées (`《X》` ≡ `X`), donc un re-jeu sur une bible créée avant
    le correctif ne recrée pas la forme décorée.

    Garde source (defense en profondeur) : une forme candidate sans aucune
    occurrence dans le texte source (surface cible, translitteration,
    periphrase) est rejetee avant toute ecriture. Le balayage de presence est
    celui de `form_usage` (toute l'oeuvre, appariement de `from_chapter`) ; le
    canal scene filtre en amont sur le texte du chapitre. Le rejet est
    journalise (work/chapitre/formes) et expose dans `dropped_forms`.
    """
    targets = await known_form_targets(session, work.id)
    known = set(targets)
    alias_forms = await _known_alias_forms(session, work.id)
    # Défense en profondeur : la normalisation est déjà faite par les canaux,
    # mais `persist_delta_entities` est aussi appelé avec des observations
    # construites directement (tests, reprises). Sans elle, `《X》` et `X`
    # resteraient deux candidats (w003).
    normalized: list[DeltaObservation] = []
    for obs in observations:
        form = clean_form(obs.form)
        if form is None:
            continue
        normalized.append(
            DeltaObservation(
                form=form, chapter=obs.chapter, source=obs.source, type=obs.type
            )
        )
    observations = normalized
    candidates = candidate_entities(observations, known)
    variants: dict[str, list[str]] = {}
    for obs in observations:
        if not obs.form or obs.form in alias_forms:
            continue
        ids = targets.get(compact_form_key(obs.form))
        if not ids or len(ids) != 1:
            continue
        forms = variants.setdefault(ids[0], [])
        if obs.form not in forms:
            forms.append(obs.form)
    # Quasi-doublon d'une entité **connue** (w003) : la forme découverte
    # rejoint l'entité existante comme alias daté au lieu de créer un doublon.
    # Le rattachement est refusé si la clé connue est ambiguë (homonymes).
    unlinked: list[_Candidate] = []
    for cand in candidates:
        linked = known_quantified_target(cand, targets)
        if linked is None:
            unlinked.append(cand)
            continue
        forms = variants.setdefault(linked, [])
        for form in cand.forms:
            if form not in alias_forms and form not in forms:
                forms.append(form)
    candidates = unlinked
    if not candidates and not variants:
        return DeltaPersistResult()
    usage = form_usage(
        work,
        [
            *(form for cand in candidates for form in cand.forms),
            *(form for forms in variants.values() for form in forms),
        ],
    )
    result = DeltaPersistResult()
    for cand in candidates:
        eid = entity_id(work.id, cand.canonical_form)
        if await session.get(Entity, eid) is not None:
            continue
        firsts = [usage[f][0] for f in cand.forms if usage.get(f)]
        if not firsts:
            # Aucune forme du candidat n'existe dans la source : surface cible
            # (traduction, romanisation, periphrase). Jamais d'entite pour un
            # candidat entierement absent ; un candidat conserve garde la
            # semantique d'alias inchangee (forme absente -> from_chapter=None).
            result.dropped_forms.extend(cand.forms)
            logger.warning(
                "delta: candidat sans occurrence dans le texte source rejete",
                extra={
                    "work_id": work.id,
                    "chapter": cand.first_chapter,
                    "forms": cand.forms,
                },
            )
            continue
        session.add(
            Entity(
                id=eid,
                work_id=work.id,
                type=cand.type,
                canonical_form=cand.canonical_form,
                first_chapter=min(firsts),
                # Jamais deviné : genre, rôle et liens restent non décidés
                # (invariant 2) — le namer et les éditions tranchent.
                gender=None,
                gender_from_chapter=None,
                role=None,
                disambiguator=None,
                alias_of=None,
                alias_of_from_chapter=None,
            )
        )
        for form in cand.forms:
            chapters = usage.get(form) or []
            session.add(
                Alias(
                    entity_id=eid,
                    alias_form=form,
                    from_chapter=min(chapters) if chapters else None,
                    to_chapter=max(chapters) if chapters else None,
                    frequency=max(len(chapters), 1),
                    version=1,
                    auteur=DELTA_AUTHOR,
                )
            )
            result.new_entity_chapters.extend(chapters)
        result.new_entity_ids.append(eid)
        result.new_forms.append(cand.canonical_form)
    for eid in sorted(variants):
        for form in sorted(variants[eid]):
            chapters = usage.get(form) or []
            if not chapters:
                # Surface observée mais absente du texte balayé : aucun lien de
                # détection possible, on n'écrit pas d'alias fantôme.
                continue
            session.add(
                Alias(
                    entity_id=eid,
                    alias_form=form,
                    from_chapter=min(chapters),
                    to_chapter=max(chapters),
                    frequency=max(len(chapters), 1),
                    version=1,
                    auteur=DELTA_AUTHOR,
                )
            )
            result.added_aliases = True
            result.new_forms.append(form)
    result.new_entity_chapters = sorted(set(result.new_entity_chapters))
    await session.flush()
    return result


def load_delta_extract_prompt(prompts_dir: str | Path, version: str) -> str | None:
    """Prompt système du balayage delta depuis `prompts/{version}/delta-extract.md`."""
    path = Path(prompts_dir) / version / DELTA_EXTRACT_PROMPT_FILE
    return path.read_text(encoding="utf-8") if path.is_file() else None


def format_delta_prompt(
    prompt_text: str, source_language: str = "zh-s", target_language: str = "fr"
) -> str:
    """Formate le prompt du balayage : langues source et cible."""
    return (
        prompt_text.replace("__SOURCE_LANGUAGE__", get_profile(source_language).name)
        .replace("__TARGET_LANGUAGE__", get_profile(target_language).name)
    )


def build_delta_messages(
    chapter: Chapter,
    *,
    system_prompt: str,
) -> list[dict[str, str]]:
    """Messages du balayage : même entrée segmentée que le map, prompt delta."""
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": f"Chapitre {chapter.index} :\n{_chapter_text(chapter)}"},
    ]


def _delta_key(
    work: Work, chapter: Chapter, prompt_version: str, model: str, *, system_prompt: str
) -> str:
    """Clé d'idempotence du balayage d'un chapitre, sur IDs/versions (invariant 1)."""
    return idempotency_key(
        "delta-sweep",
        work.id,
        f"c{chapter.index:04d}",
        chapter_hash(chapter),
        f"in{MAP_INPUT_VERSION}",
        prompt_version,
        model,
        prompt_fingerprint(system_prompt),
    )


async def sweep_chapter(
    gateway: LlmGateway,
    session: AsyncSession,
    work: Work,
    chapter: Chapter,
    *,
    prompt_version: str,
    model: str,
    system_prompt: str,
) -> DeltaExtraction:
    """Balayage delta d'un chapitre (rôle `extractor`, idempotent, température 0)."""
    messages = build_delta_messages(chapter, system_prompt=system_prompt)
    key = _delta_key(work, chapter, prompt_version, model, system_prompt=system_prompt)
    plan = CallPlan(role="extractor", messages=messages, key=key)
    repair_messages = [dict(message) for message in messages]
    repair_messages[-1]["content"] += (
        "\n\nTa réponse précédente était inutilisable (JSON absent ou mal formé). "
        "Réponds UNIQUEMENT avec le JSON du schéma demandé, sans commentaire. "
        "Les champs d'énumération prennent leurs valeurs exactement comme elles "
        "figurent dans le schéma (en anglais) — ne les traduis jamais."
    )
    repair = CallPlan(
        role="extractor",
        messages=repair_messages,
        key=idempotency_key(key, "repair"),
    )
    extraction, _call = await gateway.complete_resilient(
        session=session,
        plan=plan,
        schema=DeltaExtraction,
        prompt_version=prompt_version,
        replays=[repair],
    )
    return extraction


async def run_delta_phase(
    session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    work: Work,
    chapters: list[Chapter],
    *,
    speaker_observations: list[DeltaObservation],
    gateway: LlmGateway,
    settings: Settings,
    models: ModelsConfig,
    progress: ProgressFn | None = None,
) -> DeltaPhaseResult:
    """Phase delta complète : balayage + diff + persistance + invalidation ciblée.

    Exécutée à chaque frontière de lot et en fin de run (le balayage de chaque
    lot s'exécute à sa frontière, dernière comprise — « entre deux lots et en
    fin de run »). Idempotent : un re-jeu ne redécouvre rien (balayage caché
    par clé, persistance filtrée sur les formes connues).
    """
    result = DeltaPhaseResult(work_id=work.id)
    prompt_version = settings.prompts_version
    system_prompt_text = load_delta_extract_prompt(settings.prompts_dir, prompt_version)
    observations = list(speaker_observations)
    if system_prompt_text is None:
        # Canal 2 inactif (déploiement sans le prompt) : jamais bloquant,
        # annoncé dans le bilan — le canal 1 reste servi.
        result.sweep_skipped = True
    else:
        system_prompt = format_delta_prompt(
            system_prompt_text, work.source_language, work.target_language
        )
        model = models.get("extractor").spec
        sweep_total = len(chapters)
        sweep_done = 0
        # Frontière d'étape : le balayage ouvre des sessions parallèles — la
        # session appelante ne doit retenir aucune transaction ouverte (verrou
        # SQLite partagé = deadlock, discipline de commit du pipeline).
        await session.commit()

        async def _one(chapter: Chapter) -> tuple[int, DeltaExtraction | str]:
            nonlocal sweep_done
            async with unit_session(session_factory, session) as unit:
                try:
                    extraction = await sweep_chapter(
                        gateway,
                        unit,
                        work,
                        chapter,
                        prompt_version=prompt_version,
                        model=model,
                        system_prompt=system_prompt,
                    )
                    await unit.commit()
                    outcome: DeltaExtraction | str = extraction
                except (BudgetExceeded, JobCanceled):
                    # Plafond de budget / annulation : jamais un « échec de
                    # chapitre » best-effort — le run doit s'arrêter.
                    await unit.rollback()
                    raise
                except Exception as exc:
                    # Balayage best-effort : un échec de chapitre est annoncé
                    # dans le bilan (`sweep_failures`), jamais bloquant.
                    await unit.rollback()
                    outcome = f"{type(exc).__name__}: {exc}"
            sweep_done += 1
            if progress is not None:
                await progress(
                    {
                        "phase": "delta",
                        "current": sweep_done,
                        "total": sweep_total,
                        "message": f"chapitre {chapter.index}",
                    }
                )
            return chapter.index, outcome

        for index, outcome in await fan_out(
            sorted(chapters, key=lambda c: c.index),
            _one,
            limit=unit_limit(session_factory, settings.llm_phase_concurrency),
        ):
            if isinstance(outcome, str):
                result.sweep_failures.append((index, outcome))
                continue
            observations.extend(sweep_observations(outcome, index))

    persisted = await persist_delta_entities(session, work, observations)
    result.new_entity_ids = persisted.new_entity_ids
    result.new_forms = persisted.new_forms
    result.dropped_forms = persisted.dropped_forms

    # Persistance et invalidation dans la **même transaction** : si l'activité
    # est rejouée (timeout, redémarrage), le retry ne peut pas trouver les
    # formes déjà connues et sauter silencieusement l'invalidation.
    if persisted.new_entity_ids or persisted.added_aliases:
        bible = await persist.load_bible(session, work.id)
        if bible is not None:
            alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
            # Entités nouvelles : seules les fenêtres dont le texte contient
            # une de leurs formes peuvent changer. Variante ajoutée à une
            # entité connue : la ref d'alias de l'entité change dans **toutes**
            # les fenêtres où elle est présente — invalidation non bornée.
            scope = None if persisted.added_aliases else persisted.new_entity_chapters
            if scope is None or scope:
                result.invalidated_chapters = await invalidate_stale(
                    session,
                    work.id,
                    bible,
                    alias_index,
                    models.get("translator"),
                    prompt_version,
                    chapter_indices=scope,
                )
    await session.commit()
    return result
