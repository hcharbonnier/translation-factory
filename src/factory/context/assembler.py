"""Assemblage déterministe du contexte de traduction (invariant 3).

Cinq blocs, dans l'ordre :
1. préfixe stable (guide de style + résumé de l'œuvre + noyau de bible) — stable
   sur l'œuvre, en tête pour le prompt caching ;
2. bloc d'arc (résumé de l'arc issu du pré-passe) ;
3. entités présentes (décisions + fiches à date + matrice d'appel) ;
4. continuité (résumé du chapitre précédent + dernières lignes traduites) ;
5. fenêtre source avec IDs.

Le **résumé de l'œuvre** (`scope="work"`, fold des résumés d'arc du pré-passe)
est injecté dans le préfixe stable : stable sur toute l'œuvre, il donne au
traducteur le cadre global (intrigue, personnages, ton) que ni le résumé d'arc
ni le résumé du chapitre précédent ne portent — en particulier au chapitre 1 et
aux frontières d'arc. Absent de la bible, la section est omise (le préfixe et
l'empreinte restent identiques à l'ancien format).

Le `context_hash` est calculé sur les blocs 1–5 + version de prompt + config de
rôle, en s'appuyant uniquement sur des IDs et des versions (invariant 1 : jamais
de texte brut dans une clé de cache). L'empreinte scène (`scene_hash`) couvre les
entrées **réelles** du message de scène (R12/F10 : sans le guide de style — F-4 :
l'extrait voix/temps injecté est couvert par son empreinte de contenu —, sans
le modèle traducteur).
"""

from __future__ import annotations

import hashlib
import json
import weakref
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from factory.context.alias_index import AliasIndex
from factory.languages import get_profile, truncate_head
from factory.llm.roles import RoleConfig, escalate_effort
from factory.llm.tokens import estimate_tokens
from factory.models.bible import (
    ENTITY_TYPE_WEIGHTS,
    FACT_CARD_LIMIT,
    GENDER_LABELS,
    AddressRule,
    Alias,
    Bible,
    CharacterFact,
    Entity,
    EntityRelation,
    SegmentRisk,
    Summary,
    TermDecision,
    genders_at_date,
)
from factory.models.ir import Arc, Segment, SegmentType
from factory.translation_policy import (
    has_measurement_policy,
    measurement_policy_block,
    measurements_for,
    resolve_time_format,
    time_policy_block,
    times_for,
)

CORE_DECISION_LIMIT = 50
LAST_LINES_LIMIT = 3

#: Version du **rendu** des blocs du contexte (`_block_*`).
#:
#: Les clés d'idempotence portent des IDs et des versions (invariant 1) : le
#: `context_hash` couvre les *entrées* des blocs, pas la façon de les rendre.
#: Comme `prepass.map.MAP_INPUT_VERSION` pour l'entrée du map, cette version
#: entre dans l'empreinte : un changement de rendu change le prompt, il doit
#: donc changer les clés et re-traiter (invariant 6), pas servir des résultats
#: produits par l'ancien format.
#:
#: - `1` = rendu historique (guide de style en repr Python de dict ; préfixe de
#:   scène identique au préfixe de traduction) ;
#: - `2` = guide de style structuré (sections, `register_by_scene` en lignes —
#:   F9/R13) et préfixe-scène sans guide de style (F10/R12).
# : 3 = A-1/A-2 + D-1/F-3/A-7 (hash alias/noyau/résumés, anti-spoiler,
#   type de segment et typos de rendu ; montée groupée documentée par les plans).
# : 4 = pré-passe v2 (J5) : fiche de faits bornée (D-5), guide de style sur
#   extraits (D-6), facettes statut/camp.
# : 5 = rendu de genre et matrice d'appel dirigée (J6, C-3/P9) : ligne
#   `genre :` / pronoms attendus, lien d'alias daté consommé (D-1), état de fin
#   d'arc (D-7), noyau composite et budget de préfixe (D-8).
# : 6 = F-4 (J7, campagne 2) : le préfixe-scène porte l'extrait voix/temps du
#   guide de style. Les autres changements de rendu de la campagne 2 (F-8)
#   montent **cumulativement** dans cette version — la re-traduction est groupée
#   en fin de campagne, aucun changement intermédiaire n'a besoin d'une clé
#   distincte.
# : 7 = convention horaire (06/12) : bloc toujours injecté au traducteur (règle
#   universelle des heures en chiffres), donc tout le préfixe stable change.
#   Montée de rendu explicite en plus de la clé `times` du `context_hash` ;
#   `scene_prefix` et le juge restent sans ce bloc.
CONTEXT_RENDER_VERSION = 7

#: Budget de base du résumé de l'œuvre dans le préfixe stable (caractères).
#:
#: Le résumé de l'œuvre est un fold des résumés d'arc (plafonné à
#: `prepass.summaries.MAX_SUMMARY_CHARS`) : envoyé en entier à chaque chapitre,
#: il gonflerait le préfixe stable hors de toute proportion avec l'ancrage
#: global qu'il apporte. Troncature déterministe **par la tête** (D-7).
WORK_SUMMARY_CHARS = 2000
#: Plafond de résumé d'œuvre **proportionnel** (D-7) : +N caractères par arc
#: supplémentaire, plafonné. Valeurs de départ pré-enregistrées, à calibrer.
WORK_SUMMARY_CHARS_PER_ARC = 400
WORK_SUMMARY_MAX_CHARS = 3200
#: Plancher du résumé d'œuvre dans le repli partagé (caractères) : inchangé
#: depuis la pré-fix. La coupe peut encore passer sous ce seuil après recalage
#: sur une fin de phrase (aucun `min_chars` n'est imposé à l'œuvre).
WORK_MIN_CHARS = 200
#: Budget du résumé de série (œuvre de référence, lu à travers).
PRIOR_SUMMARY_CHARS = 2000
#: Plancher **utilisable** du résumé de série sous budget de préfixe (D-8,
#: 08/12/2026) : dès qu'un résumé de série est présent, le repli partagé ne le
#: réduit plus sous ce seuil. Le noyau puis le résumé d'œuvre cèdent avant lui
#: (le guide de style reste jamais dégradé). Sans ce plancher, `truncate_head`
#: recalait la coupe sur une fin de phrase et ne laissait que 104 à 183
#: caractères visibles pour des résumés de 729 à 3047 caractères. Valeur de
#: départ pré-enregistrée, à calibrer.
PRIOR_MIN_CHARS = 1000
#: Budget du préfixe stable en tokens (D-8) : guide de style + résumé de série +
#: résumé de l'œuvre + noyau de bible. Au-delà, dégradation déterministe —
#: noyau périphérique d'abord, puis résumés — jamais de troncature silencieuse.
#: Valeur de départ pré-enregistrée, à calibrer.
PREFIX_BUDGET_TOKENS = 4000
#: Entités actives rendues dans l'état de fin d'arc (D-7), bornées au critère
#: composite du noyau (D-8).
ARC_STATE_ENTITY_LIMIT = 20

# Types de segments signalant une fenêtre difficile (C2.2 : escalade d'effort).
HARD_SEGMENT_TYPES = (SegmentType.POEM, SegmentType.SYSTEM)

#: Part de segments durs à partir de laquelle une fenêtre est escaladée (F-9,
#: T9) : une fenêtre n'est plus déclarée difficile par **un seul** segment
#: `poem`/`system`, mais quand ces segments pèsent réellement dans le chapitre.
#: Valeur de départ pré-enregistrée le 06/11/2026 (plan §6.3).
HARD_WINDOW_SHARE = 0.2
#: Part à partir de laquelle l'escalade va jusqu'au sommet de l'échelle (deux
#: crans au lieu d'un) — proportionnalité de l'effort, pas seulement du signal.
HARD_WINDOW_FULL_SHARE = 0.5


@dataclass(frozen=True)
class Window:
    """Fenêtre de traduction : les segments d'un chapitre (IDs + source)."""

    work_id: str
    chapter_index: int
    segments: tuple[Segment, ...]

    @property
    def text(self) -> str:
        return "\n".join(s.source_text for s in self.segments)

    @property
    def segment_ids(self) -> list[str]:
        return [s.id for s in self.segments]


@dataclass(frozen=True)
class Continuity:
    """Bloc de continuité : résumé du chapitre précédent + dernières lignes traduites."""

    prev_summary_ref: str | None = None
    prev_summary_version: int | None = None
    prev_summary_text: str | None = None
    # `(segment_id, texte, traduit)` — F-8 : un repli sur la source est étiqueté
    # « source non traduite », jamais présenté comme une traduction.
    last_translated: tuple[tuple[str, str, bool], ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class ArcSummary:
    """Résumé d'arc : texte + référence + version (pour l'empreinte du contexte).

    Le résumé d'arc est injecté dans le prompt de **chaque** chapitre de l'arc :
    sa version doit donc figurer dans le `context_hash` — sans elle, une
    correction du résumé ne ré-invalidait pas les traductions de l'arc (trou
    de l'invariant 6, comme celui du résumé de chapitre).
    """

    ref: str | None = None
    version: int | None = None
    text: str | None = None


@dataclass(frozen=True)
class WorkSummary:
    """Résumé d'œuvre : texte + référence + version (pour l'empreinte du contexte).

    Fold des résumés d'arc (pré-passe), injecté dans le **préfixe stable** :
    sa version doit figurer dans le `context_hash` — sans elle, une correction
    du résumé d'œuvre ne ré-invalidait pas les traductions (invariant 6, comme
    pour le résumé de chapitre et le résumé d'arc).
    """

    ref: str | None = None
    version: int | None = None
    text: str | None = None


def arc_summary_for(bible: Bible, work_id: str, arc: Arc | None) -> ArcSummary:
    """Résumé d'arc depuis la bible (`scope="arc"`, ref `{work_id}.a{index:02d}`).

    Plusieurs versions d'une même ref (append-only) : la **dernière** l'emporte,
    comme dans `_latest_summaries` du pré-passe.
    """
    if arc is None:
        return ArcSummary()
    arc_id = f"{work_id}.a{arc.index:02d}"
    best: Summary | None = None
    for s in bible.summaries:
        if s.scope == "arc" and s.ref_id == arc_id and (best is None or s.version > best.version):
            best = s
    if best is None:
        return ArcSummary()
    return ArcSummary(ref=best.ref_id, version=best.version, text=best.text)


def work_summary_for(bible: Bible, work_id: str) -> WorkSummary:
    """Résumé d'œuvre depuis la bible (`scope="work"`, ref `{work_id}`).

    Même régime que `arc_summary_for` : dernière version de la ref.
    """
    best: Summary | None = None
    for s in bible.summaries:
        if s.scope == "work" and s.ref_id == work_id and (best is None or s.version > best.version):
            best = s
    if best is None:
        return WorkSummary()
    return WorkSummary(ref=best.ref_id, version=best.version, text=best.text)


@dataclass
class AssembledContext:
    work_id: str
    chapter_index: int
    window: Window
    blocks: list[str]  # 5 blocs de texte, dans l'ordre
    context_hash: str
    present_entity_ids: list[str]
    translator_model: str
    prompt_version: str
    bible_version: int
    #: Bloc « guide de style » seul (hors noyau de bible) : le juge le reçoit,
    #: il note l'axe `style` de la grille MQM.
    style_guide: str = ""
    #: Résumé de l'œuvre (tronqué au budget du préfixe) : le juge le reçoit pour
    #: noter la cohérence avec la diégèse globale.
    work_summary: str = ""
    #: Série littéraire : résumé de l'œuvre de référence (tronqué) — le juge le
    #: reçoit pour noter la cohérence de suite / d'univers.
    prior_work_summary: str = ""
    #: Préfixe de l'analyse de scène : identique au préfixe stable **moins le
    #: guide de style**, plus l'extrait **voix/temps** (F-4) — le guide complet
    #: reste l'affaire du traducteur et du juge (R12/F10 : ~1 370 tok sans
    #: utilité mesurée côté analyste), mais la voix et le temps du récit
    #: conditionnent l'analyse de registre.
    scene_prefix: str = ""
    #: Empreinte des **entrées réelles** du message de scène (clé de
    #: `translation.scene.scene_key`) : mêmes refs/versions que le
    #: `context_hash`, moins le guide de style (absent du préfixe-scène — la
    #: version agrégée de la bible la maxe, elle est remplacée par la composante
    #: décisions + faits, plus l'empreinte de contenu de l'extrait voix/temps
    #: F-4) et moins le modèle traducteur (l'appel est identifié par le modèle
    #: analyste). Sans cette empreinte dédiée, une retouche de style changeait
    #: la clé de scène et re-payait l'analyse pour un message identique.
    scene_hash: str = ""
    #: Conventions d'unites de l'oeuvre (politique de mesures non par defaut) :
    #: bloc contraignant ajoute au prefixe stable, et transmis au juge pour
    #: qu'une conversion exigee ne soit pas signalee comme une erreur.
    #: Vide quand toutes les dimensions valent ``original`` (aucun changement de
    #: prefixe ni de `context_hash` pour les oeuvres existantes).
    measurement_block: str = ""
    #: Convention horaire de l'oeuvre (toujours injectee : la regle "une heure
    #: s'ecrit en chiffres" est universelle). Bloc contraignant du prefixe
    #: stable, transmis au traducteur et au chemin de reparation ; absent du
    #: prompt du namer et de l'analyse de scene.
    time_block: str = ""

    @property
    def stable_prefix(self) -> str:
        return self.blocks[0]

    @property
    def variable_blocks(self) -> str:
        return "\n\n".join(self.blocks[1:])


def _entity_by_id(bible: Bible) -> dict[str, Entity]:
    return {e.id: e for e in bible.entities}


def _decision_by_entity(bible: Bible, chapter_index: int | None = None) -> dict[str, TermDecision]:
    """Dernière décision valide à la date demandée, par entité."""
    out: dict[str, TermDecision] = {}
    for decision in bible.decisions:
        if chapter_index is not None:
            if decision.valid_from_chapter is not None and decision.valid_from_chapter > chapter_index:
                continue
            if decision.valid_to_chapter is not None and decision.valid_to_chapter < chapter_index:
                continue
        current = out.get(decision.entity_id)
        if current is None or decision.version > current.version:
            out[decision.entity_id] = decision
    return out


def _aliases_by_entity(bible: Bible, chapter_index: int | None = None) -> dict[str, list[str]]:
    """Alias visibles à date, forme canonique en première position."""
    by_entity: dict[str, list[str]] = {}
    for alias in bible.aliases:
        if chapter_index is not None:
            if alias.from_chapter is not None and alias.from_chapter > chapter_index:
                continue
            if alias.to_chapter is not None and alias.to_chapter < chapter_index:
                continue
        forms = by_entity.setdefault(alias.entity_id, [])
        if alias.alias_form not in forms:
            forms.append(alias.alias_form)
    canonical = {e.id: e.canonical_form for e in bible.entities}
    for eid, forms in by_entity.items():
        head = canonical.get(eid)
        if head is not None and head in forms:
            forms.remove(head)
            forms.insert(0, head)
    return by_entity


def _alias_visible(alias: Alias, chapter_index: int) -> bool:
    return not (
        (alias.from_chapter is not None and alias.from_chapter > chapter_index)
        or (alias.to_chapter is not None and alias.to_chapter < chapter_index)
    )


def _present_entities_at_date(alias_index: AliasIndex, window: Window, bible: Bible) -> list[str]:
    """Filtre post-détection : ni alias futur ni entité non révélée n'entre au contexte.

    D-1 (reste) : une entité liée par `alias_of` **révèle** sa cible à partir du
    chapitre de révélation — la détection de « le vieux mendiant » amène alors
    aussi la fiche de « l'Empereur ». Avant la révélation, les deux entités
    restent distinctes (l'anti-spoiler ne consomme jamais un lien futur) : le
    filtre date sur la révélation, pas sur la première occurrence des surfaces.
    """
    entities = {entity.id: entity for entity in bible.entities}
    aliases = {(alias.entity_id, alias.alias_form): alias for alias in bible.aliases}
    present: set[str] = set()
    for match in alias_index.detect(window.text):
        entity = entities.get(match.entity_id)
        alias = aliases.get((match.entity_id, match.form))
        if entity is None or alias is None or not _alias_visible(alias, window.chapter_index):
            continue
        if entity.first_chapter is not None and entity.first_chapter > window.chapter_index:
            continue
        if entity.revealed_at_chapter is not None and entity.revealed_at_chapter > window.chapter_index:
            continue
        present.add(match.entity_id)
        if (
            entity.alias_of
            and entity.alias_of_from_chapter is not None
            and entity.alias_of_from_chapter <= window.chapter_index
        ):
            target = entities.get(entity.alias_of)
            if target is not None and _entity_visible(target, window.chapter_index):
                present.add(target.id)
    return sorted(present)


def _entity_visible(entity: Entity, chapter_index: int) -> bool:
    if entity.first_chapter is not None and entity.first_chapter > chapter_index:
        return False
    return not (
        entity.revealed_at_chapter is not None
        and entity.revealed_at_chapter > chapter_index
    )


def _genders_a_date(bible: Bible, chapter_index: int) -> dict[str, str | None]:
    """Régimes de genre par entité au chapitre demandé (C-3, invariant 3).

    Matière : les marqueurs de personne datés (`genders_at_date`, un seul
    balayage) — jamais de fuite d'un régime ultérieur. Repli : le régime
    courant de la colonne `entities.gender` pour les entités sans marqueurs
    (héritage de série, constructions directes), à date de son entrée. Un
    `unknown` explicite (décision humaine d'effacement) n'est pas un « non
    observé » : il ne déclenche pas le repli.
    """
    resolved = genders_at_date(bible.person_markers, chapter_index)
    genders: dict[str, str | None] = {}
    for entity in bible.entities:
        value = resolved.get(entity.id)
        if value is None and entity.gender and (
            entity.gender_from_chapter is None or entity.gender_from_chapter <= chapter_index
        ):
            value = entity.gender
        genders[entity.id] = value
    return genders


def _gender_line(gender: str | None, target_language: str) -> str | None:
    """Ligne `genre :` + pronoms attendus (C-3) ; rien si non décidé.

    Les pronoms viennent du profil de la **cible** (`GenderRules.pronouns`) :
    ce sont eux que la traduction doit respecter (C-6). Un genre `unknown` ou
    non décidé ne rend aucune ligne — jamais deviné.
    """
    label = GENDER_LABELS.get(gender or "")
    if label is None:
        return None
    rules = get_profile(target_language).gender_rules
    pronouns = rules.pronouns.get(gender or "", ()) if rules is not None else ()
    if pronouns:
        return f"    genre : {label} — pronoms attendus : {', '.join(pronouns)}"
    return f"    genre : {label}"


def _identity_line(bible: Bible, entity: Entity, chapter_index: int) -> str | None:
    """Lien d'alias daté consommé (D-1) : alias de X, dès la révélation.

    Avant `alias_of_from_chapter`, rien n'est rendu : les deux entités restent
    distinctes (anti-spoiler) — la date est celle de la révélation de
    l'identité, jamais la première occurrence de la surface (D-4).
    """
    if not entity.alias_of or entity.alias_of_from_chapter is None:
        return None
    if entity.alias_of_from_chapter > chapter_index:
        return None
    target = _entity_by_id(bible).get(entity.alias_of)
    label = target.canonical_form if target is not None else entity.alias_of
    return f"    identité : alias de {label} (révélé au chapitre {entity.alias_of_from_chapter})"


def _entity_card_lines(
    bible: Bible,
    entity: Entity,
    chapter_index: int,
    *,
    target_language: str,
    decisions: dict[str, TermDecision],
    aliases_by_entity: dict[str, list[str]],
    genders: dict[str, str | None],
) -> list[str]:
    """Fiche d'entité partagée : décision, alias, genre, identité, statut/camp, faits.

    Rendue pour les entités présentes (bloc 3) et pour l'état de fin d'arc
    (D-7) — une seule implémentation de la fiche.
    """
    label = entity.canonical_form
    etype = entity.type.value
    dec = decisions.get(entity.id)
    fr = dec.target_form if dec is not None else "(non décidé)"
    # Les alias sont les formes **réellement présentes dans le texte** ;
    # la forme canonique n'en est qu'une. Sans eux, l'analyse de scène ne
    # peut pas produire l'`entity` « alias exact » que son schéma exige,
    # et le traducteur ne peut pas relier la forme du texte à la
    # décision de terminologie.
    forms = aliases_by_entity.get(entity.id, [])
    alias_part = f" — alias : {', '.join(forms)}" if forms else ""
    lines = [f"- {label} → {fr} ({etype}){alias_part}"]
    gender = genders.get(entity.id)
    gender_line = _gender_line(gender, target_language)
    if gender_line:
        lines.append(gender_line)
    identity = _identity_line(bible, entity, chapter_index)
    if identity:
        lines.append(identity)
    facts = _facts_a_date(bible, entity.id, chapter_index)
    statut = next((f.statut for f in facts if f.statut), None)
    camp = next((f.camp for f in facts if f.camp), None)
    if statut:
        lines.append(f"    statut : {statut}")
    if camp:
        lines.append(f"    camp : {camp}")
    for fact in facts:
        lines.append(f"    fait : {fact.fact}")
    return lines


def _core_decisions(
    bible: Bible, limit: int = CORE_DECISION_LIMIT, chapter_index: int | None = None
) -> list[TermDecision]:
    """Décisions du noyau, ordonnées par le critère composite (D-8), filtrées à date.

    Critère : chapitres distincts × poids du type (`ENTITY_TYPE_WEIGHTS`),
    priorité `role == protagonist` ; ex æquo par ID d'entité (déterministe).
    La périphérie est en **queue** : le budget de préfixe (D-8) la retire en
    premier, sans jamais toucher le cœur.
    """
    freq: dict[str, int] = {}
    for alias in bible.aliases:
        freq[alias.entity_id] = max(freq.get(alias.entity_id, 0), alias.frequency)
    entities = _entity_by_id(bible)

    def rank(decision: TermDecision) -> tuple[int, int, str]:
        ent = entities.get(decision.entity_id)
        weight = ENTITY_TYPE_WEIGHTS.get(ent.type.value, 1) if ent is not None else 1
        protagonist = 1 if ent is not None and ent.role == "protagonist" else 0
        score = freq.get(decision.entity_id, 0) * weight
        return (-protagonist, -score, decision.entity_id)

    decisions = sorted(
        _decision_by_entity(bible, chapter_index).values(),
        key=rank,
    )
    return decisions[: max(0, limit)]


def _facts_a_date(bible: Bible, entity_id: str, chapter_index: int) -> list[CharacterFact]:
    """Faits de l'entité révélés à date, fiche **bornée** (D-5).

    Dernière version de chaque fait courant, du plus récent au plus ancien à
    date ; au-delà de `FACT_CARD_LIMIT`, le surplus ancien est écarté (borne
    visible et partagée avec le fold de la pré-passe — jamais un plafond
    silencieux).
    """
    facts = [
        f
        for f in bible.facts
        if f.entity_id == entity_id
        and f.revealed_at_chapter is not None
        and f.revealed_at_chapter <= chapter_index
    ]
    facts.sort(key=lambda f: (-f.revealed_at_chapter, -(f.version or 1), -(f.id or 0)))
    return facts[:FACT_CARD_LIMIT]


def _address_rules_a_date(bible: Bible, present: set[str], chapter_index: int) -> list[AddressRule]:
    matching = []
    for r in bible.address_rules:
        if r.entity_a not in present or r.entity_b not in present:
            continue
        if r.from_chapter is not None and chapter_index < r.from_chapter:
            continue
        if r.to_chapter is not None and chapter_index > r.to_chapter:
            continue
        matching.append(r)
    # Une seule règle par couple pour le chapitre. Les plages légitimes d'un couple
    # sont disjointes (compressées par le pré-passe) ; un chevauchement vient d'une
    # édition append-only (W6) : la ligne `human` l'emporte sur la projection
    # `prepass`, puis la plus haute version.
    winners: dict[tuple[str, str], AddressRule] = {}
    for r in matching:
        key = (r.entity_a, r.entity_b)
        cur = winners.get(key)
        if cur is None or (r.auteur == "human", r.version) > (cur.auteur == "human", cur.version):
            winners[key] = r
    return sorted(winners.values(), key=lambda r: (r.entity_a, r.entity_b, -r.version))


def _relations_a_date(bible: Bible, present: set[str], chapter_index: int) -> list[EntityRelation]:
    """Relations entre entités présentes, révélées à date (invariant 3).

    Une seule version par (subject, object, libellé) : la **dernière** (les
    versions antérieures d'un même libellé sont des révisions, append-only).
    Deux libellés successifs (`enemy` puis `ally`) coexistent et se lisent comme
    une évolution, chacun daté de son `from_chapter`.
    """
    latest: dict[tuple[str, str, str], EntityRelation] = {}
    for r in bible.relations:
        if r.subject_id not in present or r.object_id not in present:
            continue
        if r.from_chapter is not None and chapter_index < r.from_chapter:
            continue
        key = (r.subject_id, r.object_id, r.relation)
        cur = latest.get(key)
        if cur is None or r.version > cur.version:
            latest[key] = r
    return sorted(
        latest.values(),
        key=lambda r: (r.subject_id, r.object_id, r.version),
    )


def _evidence_a_date(rel: EntityRelation, chapter_index: int) -> list[str]:
    """Citations de preuve révélées au plus tard au chapitre traduit.

    Une citation extraite du chapitre 200 n'entre jamais dans le prompt d'un
    chapitre antérieur (invariant 3 : pas de spoiler futur).
    """
    return [ev.quote for ev in rel.evidence if ev.chapter <= chapter_index]


def window_risk_notes(window: Window, bible: Bible) -> list[SegmentRisk]:
    """Notes de risque du pré-passe persistées pour les segments de la fenêtre."""
    ids = set(window.segment_ids)
    return sorted(
        (r for r in bible.risks if r.segment_id in ids),
        key=lambda r: (r.segment_id, r.version),
    )


def hard_segment_share(window: Window) -> float:
    """Part des segments `poem`/`system` dans la fenêtre (F-9, T9).

    Le signal de difficulté est **proportionnel** : un poème isolé dans une
    fenêtre longue ne fait pas basculer tout le chapitre ; une fenêtre où ils
    pèsent au moins `HARD_WINDOW_SHARE` est escaladée. Fenêtre vide → 0.
    """
    total = len(window.segments)
    if not total:
        return 0.0
    hard = sum(1 for segment in window.segments if segment.type in HARD_SEGMENT_TYPES)
    return hard / total


def hard_window_steps(window: Window, bible: Bible) -> int:
    """Crans d'escalade d'effort d'une fenêtre (C2.2, F-9) : 0, 1 ou 2.

    - 0 : ni part de segments durs suffisante, ni note de risque persistée ;
    - 1 : signal présent (`HARD_WINDOW_SHARE`) ou note de risque ;
    - 2 : part `poem`/`system` ≥ `HARD_WINDOW_FULL_SHARE` — l'effort va au
      sommet de l'échelle du rôle (`escalate_effort(..., steps=2)`).

    Une note de risque est déjà un signal **localisé** : elle vaut toujours au
    moins un cran, jamais deux à elle seule.
    """
    share = hard_segment_share(window)
    risk = bool(window_risk_notes(window, bible))
    if share < HARD_WINDOW_SHARE and not risk:
        return 0
    return 2 if share >= HARD_WINDOW_FULL_SHARE else 1


def is_hard_window(window: Window, bible: Bible) -> bool:
    """Signal de difficulté d'une fenêtre (C2.2), décidé avant assemblage.

    Part de segments `poem`/`system` au seuil `HARD_WINDOW_SHARE` OU notes de
    risque du pré-passe persistées pour la fenêtre. Indépendant de
    `scene.risk_segments` (post-analyse de scène), qui peut escalader la passe
    initiale par un second appel ciblé (F-9) et la réparation.
    """
    return hard_window_steps(window, bible) > 0


def effective_translator(
    cfg: RoleConfig, window: Window, bible: Bible
) -> tuple[RoleConfig, str | None]:
    """Spec effectif du traducteur pour la fenêtre (C2.2) + effort à envoyer.

    Fenêtre difficile → escalade **proportionnelle** (`hard_window_steps`) :
    un cran (`escalate_effort`, échelle None/low/mid → `high`, `high` →
    `xhigh`) pour un signal modéré, deux crans (sommet de l'échelle) quand les
    segments durs pèsent la moitié de la fenêtre. Le spec escaladé entre dans
    les clés d'idempotence et dans le `context_hash` via
    `assemble_context(translator_model=...)` — la clé diffère de la passe basse
    (invariant 6). Partagé avec `audit.invalidation._recompute_hash` : mêmes
    entrées, mêmes sorties, sinon tout paraît stale en permanence.
    """
    steps = hard_window_steps(window, bible)
    if not steps:
        return cfg, None
    return escalate_effort(cfg, steps=steps)


#: Champs du guide de style (`StyleGuideContent`), dans l'ordre de rendu, avec
#: leur libellé. Les champs inconnus (évolution future du modèle) sont rendus
#: ensuite, par ordre alphabétique.
_STYLE_GUIDE_FIELDS: tuple[tuple[str, str], ...] = (
    ("voice", "voix"),
    ("tense", "temps"),
    ("register_by_scene", "registres par scène"),
    # D-6 : libellé neutre (l'ancienne clé zh-specific `chengyu` reste lisible —
    # `_block_style_guide` la normalise en `idioms_fixed_expressions`).
    ("idioms_fixed_expressions", "expressions idiomatiques et figées"),
    ("poetry", "poésie"),
    ("onomatopoeia", "onomatopées"),
    ("system_messages", "messages système"),
    ("address_and_names", "noms et formes d'appel"),
)


def _style_field_lines(label: str, value: object) -> list[str]:
    """Rendu d'un champ du guide de style : section pour un mapping, ligne sinon.

    R13/F9 : `register_by_scene` est un `dict[str, str]` — l'ancien rendu
    `f"{key}: {value}"` l'injectait en repr Python (`{'dialogue': '…'}`), illisible
    pour le modèle. Chaque sous-clé devient une ligne.
    """
    if isinstance(value, dict):
        lines = [f"{label} :"]
        for sub_key in sorted(value):
            if value[sub_key]:
                lines.append(f"  - {sub_key} : {value[sub_key]}")
        return lines if len(lines) > 1 else []
    return [f"{label} : {value}"]


def _block_style_guide(bible: Bible) -> str:
    """Bloc « guide de style » : voix, temps, registres, conventions.

    Isolé du noyau de bible pour être transmis au **juge**, qui note l'axe
    `style` de la grille MQM : sans référentiel, cet axe n'était pas
    évaluable (le juge ne recevait que les entités et la fenêtre).
    """
    parts = ["== GUIDE DE STYLE =="]
    content = dict(bible.style_guide.content) if bible.style_guide is not None else {}
    # Lecture tolérante des anciens guides (D-6) : la clé historique `chengyu`
    # est l'ancien nom de `idioms_fixed_expressions`.
    if "idioms_fixed_expressions" not in content and "chengyu" in content:
        content["idioms_fixed_expressions"] = content.pop("chengyu")
    if not content:
        parts.append("(aucun guide de style)")
        return "\n".join(parts)
    known = {key for key, _ in _STYLE_GUIDE_FIELDS}
    for key, label in _STYLE_GUIDE_FIELDS:
        value = content.get(key)
        if value:
            parts.extend(_style_field_lines(label, value))
    for key in sorted(content):
        if key not in known and content[key]:
            parts.extend(_style_field_lines(key, content[key]))
    return "\n".join(parts)


#: Facettes du guide de style utiles à l'analyse de scène (F-4) : voix et temps
#: du récit — « au moins voice/tense » (plan J7), le guide complet reste hors du
#: préfixe-scène (R12/F10).
_SCENE_STYLE_FIELDS: tuple[tuple[str, str], ...] = (("voice", "voix"), ("tense", "temps"))


def _style_voice_tense_block(bible: Bible) -> str:
    """Extrait voix/temps du guide de style pour le préfixe-scène (F-4).

    Rendu **strictement identique** pour le message de scène et l'empreinte de
    contenu qui le couvre (`scene_hash`) : une seule source de vérité, jamais
    deux rendus qui pourraient diverger.
    """
    content = dict(bible.style_guide.content) if bible.style_guide is not None else {}
    lines = ["== VOIX ET TEMPS DU RÉCIT =="]
    for key, label in _SCENE_STYLE_FIELDS:
        value = content.get(key)
        if value:
            lines.extend(_style_field_lines(label, value))
    return "\n".join(lines) if len(lines) > 1 else ""


def _core_line(
    bible: Bible,
    decision: TermDecision,
    chapter_index: int | None,
    aliases_by_entity: dict[str, list[str]],
) -> str:
    """Ligne du noyau avec alias et stratégie (D-8) : la terminologie imposée."""
    ent = _entity_by_id(bible).get(decision.entity_id)
    label = ent.canonical_form if ent is not None else decision.entity_id
    etype = ent.type.value if ent is not None else "?"
    forms = aliases_by_entity.get(decision.entity_id, [])
    alias_part = f" — alias : {', '.join(forms)}" if forms else ""
    strategy_part = (
        f" — stratégie : {decision.strategie}" if decision.strategie else ""
    )
    return f"- {label} → {decision.target_form} ({etype}){alias_part}{strategy_part}"


def _clip_summary(
    text: str, limit: int = WORK_SUMMARY_CHARS, *, min_chars: int = 0
) -> str:
    """Troncature déterministe **par la tête** (D-7) : la fin du résumé est gardée.

    Implémentation partagée (`languages.truncate_head`) avec la borne de repli
    des pliages — jamais deux troncatures qui divergeraient. `min_chars` borne
    le plancher après recalage sur une fin de phrase (repli sur une queue dure).
    """
    return truncate_head(text, limit, min_chars=min_chars)[0]


def _work_summary_budget(bible: Bible) -> int:
    """Plafond **proportionnel** du résumé d'œuvre (D-7) : base + par arc.

    Le budget croît avec le nombre d'arcs repliés dans le résumé, plafonné :
    une œuvre courte garde le budget de base, une longue saga obtient la place
    proportionnelle à sa masse — sans gonfler sans borne.
    """
    arcs = {s.ref_id for s in bible.summaries if s.scope == "arc"}
    return min(
        WORK_SUMMARY_MAX_CHARS,
        WORK_SUMMARY_CHARS + WORK_SUMMARY_CHARS_PER_ARC * max(0, len(arcs) - 1),
    )


def _prior_work_label(bible: Bible) -> str:
    return (
        "RÉSUMÉ DE L'ŒUVRE PRÉCÉDENTE"
        if bible.prior_kind is not None and bible.prior_kind.value == "sequel"
        else "CONTEXTE DU MÊME UNIVERS"
    )


@dataclass(frozen=True)
class PrefixParts:
    """Préfixe stable décomposé (D-8) : sections tronquées, noyau tenu, notes.

    `core_decisions` porte exactement les décisions **rendues** (après
    dégradation du budget) : leur ref entre dans le `context_hash` — une
    dégradation change donc la clé, jamais servie d'un ancien budget.
    """

    style_guide: str
    prior_block: str
    work_block: str
    core_lines: tuple[str, ...]
    core_decisions: tuple[TermDecision, ...]
    notes: tuple[str, ...] = ()
    work_text: str = ""
    prior_text: str = ""


_CORE_HEADER = "== NOYAU DE LA BIBLE (terminologie obligatoire) =="


def _render_prefix_parts(parts: PrefixParts, *, with_style: bool) -> str:
    blocks = []
    if with_style:
        blocks.append(parts.style_guide)
    if parts.prior_block:
        blocks.append(parts.prior_block)
    if parts.work_block:
        blocks.append(parts.work_block)
    core = [_CORE_HEADER, *(parts.core_lines or ["(aucune décision)"])]
    blocks.append("\n".join(core))
    if parts.notes:
        blocks.append("\n".join(parts.notes))
    return "\n\n".join(block for block in blocks if block)


def _build_prefix_parts(
    bible: Bible,
    work_summary: WorkSummary,
    *,
    core_limit: int,
    chapter_index: int,
    budget_tokens: int = PREFIX_BUDGET_TOKENS,
) -> PrefixParts:
    """Préfixe stable sous **budget de tokens** (D-8) : dégradation visible.

    `budget_tokens` peut etre reduit pour reserver la place d'un bloc
    contraignant ajoute au prefixe (conventions de mesures et convention
    horaire).

    Quatre composantes : guide de style (jamais dégradé), résumé de série,
    résumé de l'œuvre, noyau de bible. Au-delà de `PREFIX_BUDGET_TOKENS`, la
    périphérie du noyau cède **en premier** (l'ordre composite garde le cœur),
    puis le résumé de l'œuvre, puis le résumé de série, qui conserve toutefois
    un plancher utilisable (`PRIOR_MIN_CHARS`) : au-delà, il ne cède plus, même
    si le préfixe reste au-dessus du budget (réservation bornée par
    `PRIOR_SUMMARY_CHARS`). Chaque retrait est annoncé par une note : jamais de
    troncature silencieuse (A-8).

    Borne du dépassement : si le guide de style (jamais dégradé) plus les
    planchers dépasse encore le budget, le préfixe reste au-dessus. Le
    dépassement est alors majoré par `tokens(guide) + tokens(bloc série au
    plancher PRIOR_MIN_CHARS) + tokens(bloc œuvre au plancher WORK_MIN_CHARS) +
    en-têtes, notes et blocs contraignants - PREFIX_BUDGET_TOKENS`. Le résumé de
    série est plafonné à `PRIOR_SUMMARY_CHARS`, donc rien ne croît sans borne ;
    rapporté à la pré-fix, la réservation ajoute au plus `PRIOR_MIN_CHARS`
    caractères.
    """
    style = _block_style_guide(bible)
    work_text = (
        _clip_summary(work_summary.text or "", _work_summary_budget(bible))
        if work_summary.text
        else ""
    )
    prior_text = (
        _clip_summary(
            bible.prior_summary.text,
            PRIOR_SUMMARY_CHARS,
            min_chars=PRIOR_MIN_CHARS,
        )
        if bible.prior_summary is not None and bible.prior_summary.text
        else ""
    )
    work_block = "\n".join(["== RÉSUMÉ DE L'ŒUVRE ==", work_text]) if work_text else ""
    prior_block = (
        "\n".join([f"== {_prior_work_label(bible)} ==", prior_text]) if prior_text else ""
    )
    decisions = list(_core_decisions(bible, core_limit, chapter_index))
    aliases_by_entity = _aliases_by_entity(bible, chapter_index)
    core_lines = [
        _core_line(bible, d, chapter_index, aliases_by_entity) for d in decisions
    ]

    dropped = False
    work_degraded = False
    prior_degraded = False

    def render() -> tuple[str, PrefixParts]:
        notes = []
        if dropped:
            notes.append(
                f"NOTE : noyau de bible réduit à {len(core_lines)} entrées"
                " (budget de préfixe, D-8)."
            )
        if work_degraded:
            notes.append("NOTE : résumé de l'œuvre tronqué (budget de préfixe, D-8).")
        if prior_degraded:
            notes.append("NOTE : résumé de série tronqué (budget de préfixe, D-8).")
        parts = PrefixParts(
            style_guide=style,
            prior_block=prior_block,
            work_block=work_block,
            core_lines=tuple(core_lines),
            core_decisions=tuple(decisions),
            notes=tuple(notes),
            work_text=work_text,
            prior_text=prior_text,
        )
        return _render_prefix_parts(parts, with_style=True), parts

    text, parts = render()
    # 1. Noyau périphérique d'abord (la queue de l'ordre composite).
    while core_lines and estimate_tokens(text) > budget_tokens:
        core_lines.pop()
        decisions.pop()
        dropped = True
        text, parts = render()
    # 2. Puis les résumés : l'œuvre cède avant la série. Le résumé de série
    #    garde un plancher utilisable : une fois PRIOR_MIN_CHARS atteint, il ne
    #    cède plus (le préfixe peut alors rester au-dessus du budget, voir la
    #    borne documentée dans la docstring). Le résumé d'œuvre garde son
    #    plancher historique WORK_MIN_CHARS.
    for _which in ("work", "prior"):
        floor = PRIOR_MIN_CHARS if _which == "prior" else WORK_MIN_CHARS
        while estimate_tokens(text) > budget_tokens:
            over = estimate_tokens(text) - budget_tokens
            source = work_text if _which == "work" else prior_text
            if not source:
                break
            shrunk = _clip_summary(
                source,
                max(floor, len(source) - 3 * over),
                min_chars=floor if _which == "prior" else 0,
            )
            if len(shrunk) >= len(source):
                break
            if _which == "work":
                work_text = shrunk
                work_block = "\n".join(["== RÉSUMÉ DE L'ŒUVRE ==", work_text])
                work_degraded = True
            else:
                prior_text = shrunk
                prior_block = "\n".join(
                    [f"== {_prior_work_label(bible)} ==", prior_text]
                )
                prior_degraded = True
            text, parts = render()
    return parts


def _address_matrix_lines(
    bible: Bible, present: Sequence[str], chapter_index: int
) -> list[str]:
    """Matrice d'appel **dirigée** (P9) : forme employée par A vers B, niveau."""
    rules = _address_rules_a_date(bible, set(present), chapter_index)
    if not rules:
        return ["(aucune règle d'appel applicable)"]
    entities = _entity_by_id(bible)
    lines = []
    for r in rules:
        a = entities.get(r.entity_a)
        b = entities.get(r.entity_b)
        la = a.canonical_form if a is not None else r.entity_a
        lb = b.canonical_form if b is not None else r.entity_b
        niveau = f" ({r.niveau})" if r.niveau else ""
        lines.append(f"- {la} → {lb} : {r.form}{niveau}")
    return lines


#: Cache borné de l'état de fin d'arc : `(bible, arc précédent, langue)`.
#: Clé = identité (`id`) + version de la bible : un même objet est **immuable**
#: entre les fenêtres d'un balayage (les éditions repassent par des bibles
#: relues) — l'état n'est donc calculé qu'une fois par (bible, arc), pas par
#: fenêtre. La valeur porte une `weakref` : la bible n'est jamais retenue en
#: mémoire (R7) et un `id` réutilisé après collecte est un raté, jamais un faux
#: positif (référence morte → recalcul).
_ARC_STATE_CACHE_LIMIT = 32
_ARC_STATE_CACHE: dict[
    tuple[int, int, int, int, int, str],
    tuple[weakref.ReferenceType[Bible], tuple[str, ...]],
] = {}


def _arc_end_state_lines(
    bible: Bible, prev_arc: Arc, target_language: str
) -> list[str]:
    """État de fin d'arc structuré (D-7), mémoïsé par bible.

    Le rendu ne dépend que de `(bible, arc précédent, langue cible)` : il est
    partagé par toutes les fenêtres d'un même balayage (`_render_arc_end_state`).
    """
    key = (
        id(bible),
        bible.version,
        prev_arc.index,
        prev_arc.chapter_start,
        prev_arc.chapter_end,
        target_language,
    )
    cached = _ARC_STATE_CACHE.get(key)
    if cached is not None and cached[0]() is bible:
        return list(cached[1])
    lines = _render_arc_end_state(bible, prev_arc, target_language)
    _ARC_STATE_CACHE[key] = (weakref.ref(bible), tuple(lines))
    while len(_ARC_STATE_CACHE) > _ARC_STATE_CACHE_LIMIT:
        _ARC_STATE_CACHE.pop(next(iter(_ARC_STATE_CACHE)))
    return lines


def _render_arc_end_state(
    bible: Bible, prev_arc: Arc, target_language: str
) -> list[str]:
    """État de fin d'arc structuré (D-7) : entités actives, fiches, matrice.

    Point de départ des arcs parallèles (invariant 8) : calculé à la fin de
    l'arc précédent depuis la bible **à cette date** (jamais depuis ses
    traductions), il amorce l'arc suivant sans spoiler au-delà de la date.
    Entités actives : mention dont la plage chevauche l'arc, visibles à sa fin ;
    bornées au critère composite (D-8) — jamais un plafond silencieux.
    """
    end = prev_arc.chapter_end
    decisions = _decision_by_entity(bible, end)
    aliases_by_entity = _aliases_by_entity(bible, end)
    genders = _genders_a_date(bible, end)
    aliases_by_ent: dict[str, list[Alias]] = {}
    for alias in bible.aliases:
        aliases_by_ent.setdefault(alias.entity_id, []).append(alias)

    def overlaps(alias: Alias) -> bool:
        return (alias.from_chapter is None or alias.from_chapter <= end) and (
            alias.to_chapter is None or alias.to_chapter >= prev_arc.chapter_start
        )

    active = [
        ent
        for ent in bible.entities
        if _entity_visible(ent, end)
        and any(overlaps(alias) for alias in aliases_by_ent.get(ent.id, ()))
    ]

    def rank(ent: Entity) -> tuple[int, int, str]:
        freq = max(
            (alias.frequency for alias in aliases_by_ent.get(ent.id, ())), default=0
        )
        protagonist = 1 if ent.role == "protagonist" else 0
        return (
            -protagonist,
            -(freq * ENTITY_TYPE_WEIGHTS.get(ent.type.value, 1)),
            ent.id,
        )

    active.sort(key=rank)
    kept = active[:ARC_STATE_ENTITY_LIMIT]
    lines = [f"== ÉTAT DE FIN DE L'ARC PRÉCÉDENT (jusqu'au chapitre {end}) =="]
    if kept:
        for ent in kept:
            lines.extend(
                _entity_card_lines(
                    bible,
                    ent,
                    end,
                    target_language=target_language,
                    decisions=decisions,
                    aliases_by_entity=aliases_by_entity,
                    genders=genders,
                )
            )
    else:
        lines.append("(aucune entité active à la fin de l'arc)")
    lines.append("")
    lines.append("Matrice d'appel :")
    lines.extend(_address_matrix_lines(bible, [ent.id for ent in kept], end))
    return lines


def _block_arc(
    arc: Arc | None,
    arc_summary: str | None,
    end_state_lines: Sequence[str] = (),
) -> str:
    parts = ["== ARC =="]
    if arc is not None:
        name = arc.name or f"arc {arc.index}"
        parts.append(f"Nom : {name} (chapitres {arc.chapter_start}–{arc.chapter_end})")
    else:
        parts.append("(arc inconnu)")
    parts.append(f"Résumé : {arc_summary or '(aucun résumé d’arc)'}")
    if end_state_lines:
        parts.append("")
        parts.extend(end_state_lines)
    return "\n".join(parts)


def _block_entities(
    bible: Bible,
    present: list[str],
    chapter_index: int,
    relations: list[EntityRelation],
    risks: list[SegmentRisk],
    *,
    target_language: str = "fr",
) -> str:
    entities = _entity_by_id(bible)
    decisions = _decision_by_entity(bible, chapter_index)
    aliases_by_entity = _aliases_by_entity(bible, chapter_index)
    genders = _genders_a_date(bible, chapter_index)
    parts = ["== ENTITÉS PRÉSENTES (terminologie obligatoire) =="]
    if present:
        for eid in present:
            ent = entities.get(eid)
            if ent is None:
                parts.append(f"- {eid} → (non décidé) (?)")
                continue
            parts.extend(
                _entity_card_lines(
                    bible,
                    ent,
                    chapter_index,
                    target_language=target_language,
                    decisions=decisions,
                    aliases_by_entity=aliases_by_entity,
                    genders=genders,
                )
            )
    else:
        parts.append("(aucune entité connue dans la fenêtre)")
    parts.append("")
    parts.append("== MATRICE D'APPEL (A → B : forme employée par A vers B) ==")
    parts.extend(_address_matrix_lines(bible, present, chapter_index))
    parts.append("")
    parts.append("== REPÈRES DE TRADUCTION ==")
    if relations or risks:
        for rel in relations:
            a = entities.get(rel.subject_id)
            b = entities.get(rel.object_id)
            la = a.canonical_form if a is not None else rel.subject_id
            lb = b.canonical_form if b is not None else rel.object_id
            born = f" (dès le chapitre {rel.from_chapter})" if rel.from_chapter is not None else ""
            quotes = _evidence_a_date(rel, chapter_index)
            ev = f" — {' ; '.join(quotes)}" if quotes else ""
            parts.append(f"- {la} → {lb} : {rel.relation}{born}{ev}")
        for risk in risks:
            parts.append(f"- [{risk.segment_id}] risque : {risk.note}")
    else:
        parts.append("(aucun repère)")
    return "\n".join(parts)


def _block_continuity(continuity: Continuity, prior_text: str | None = None) -> str:
    parts = ["== CONTINUITÉ =="]
    if continuity.prev_summary_text:
        parts.append(f"Résumé du chapitre précédent : {continuity.prev_summary_text}")
    elif prior_text:
        # Série littéraire : en chapitre 1 d'une suite (ou début d'arc sans
        # résumé local), la continuité vient de l'œuvre précédente — le début
        # n'est jamais nu (invariant 3).
        parts.append(f"Résumé de l'œuvre précédente : {prior_text}")
    else:
        parts.append("Résumé du chapitre précédent : (début de l’œuvre)")
    # F-8 : au **premier passage** (rien n'est encore traduit avant la fenêtre —
    # N-1 en cours ou arcs parallèles), la section entière est omise : du source
    # nu n'aide pas la continuité de style. Le mélange (partiellement traduit)
    # reste affiché, repli étiqueté.
    has_translated = any(translated for _id, _text, translated in continuity.last_translated)
    if continuity.last_translated and has_translated:
        parts.append("Dernières lignes traduites (verbatim) :")
        for seg_id, fr, translated in continuity.last_translated:
            # F-8 : un repli sur la source est étiqueté, jamais présenté comme
            # une traduction (arcs parallèles : N-1 pas encore traduit).
            label = "" if translated else " (source non traduite)"
            parts.append(f"[{seg_id}]{label} {fr}")
    return "\n".join(parts)


def _block_window(window: Window) -> str:
    parts = ["== FENÊTRE SOURCE (à traduire) =="]
    for seg in window.segments:
        parts.append(f"[{seg.id}|{seg.type.value}] {seg.source_text}")
    return "\n".join(parts)


def slice_context(context: AssembledContext, segment_ids: Sequence[str]) -> AssembledContext:
    """Restreint le contexte à un sous-ensemble de segments (lot de travail).

    Le contexte parent est réutilisé tel quel — préfixe stable, arc, entités
    présentes, continuité : ils décrivent l'œuvre et la fenêtre, pas le lot — ;
    seule la **fenêtre source** est restreinte aux segments demandés (dans
    l'ordre du contexte parent).

    Le `context_hash` reste celui de la fenêtre complète : il couvre le source
    et la bible, donc toute modification de l'un ou l'autre change la clé
    d'idempotence. Les limites du lot sont elles aussi couvertes : la clé d'une
    passe de juge inclut l'empreinte des traductions du lot (invariant 1).
    """
    wanted = list(segment_ids)
    kept = tuple(seg for seg in context.window.segments if seg.id in set(wanted))
    window = Window(
        work_id=context.window.work_id,
        chapter_index=context.window.chapter_index,
        segments=kept,
    )
    blocks = list(context.blocks)
    blocks[4] = _block_window(window)
    return AssembledContext(
        work_id=context.work_id,
        chapter_index=context.chapter_index,
        window=window,
        blocks=blocks,
        context_hash=context.context_hash,
        present_entity_ids=list(context.present_entity_ids),
        translator_model=context.translator_model,
        prompt_version=context.prompt_version,
        bible_version=context.bible_version,
        style_guide=context.style_guide,
        work_summary=context.work_summary,
        prior_work_summary=context.prior_work_summary,
        scene_prefix=context.scene_prefix,
        # Même régime que le `context_hash` : l'empreinte reste celle de la
        # fenêtre complète (l'analyse de scène ne tourne que sur des fenêtres
        # entières, jamais sur un lot).
        scene_hash=context.scene_hash,
        measurement_block=context.measurement_block,
        time_block=context.time_block,
    )


@dataclass(frozen=True)
class ArcEndState:
    """État de fin d'arc (D-7) : ref de l'arc précédent + texte rendu.

    Dérivé de la bible à la date de fin d'arc (pas de version stockée) : la ref
    du `context_hash` digère le texte rendu — toute variation visible
    re-traite, une variation invisible non (invariant 6 sans sur-invalidation).
    """

    ref: str | None = None
    text: str | None = None


def _gender_identity_refs(
    bible: Bible,
    entity: Entity | None,
    chapter_index: int,
    target_language: str,
    genders: dict[str, str | None],
) -> dict[str, object]:
    """Refs `gv` (genre) et `ao` (lien d'alias daté) — clés **que si** rendues.

    Le genre n'a pas de version de ligne (`entities` est mise à jour en place) :
    la ref digère la ligne **rendue** (C-3), comme le `h` des alias — toute
    variante visible change la clé, une variante invisible non. Le lien d'alias
    porte sa cible et sa date (D-1 : consommés à la révélation, pas avant).
    """
    refs: dict[str, object] = {}
    if entity is None:
        return refs
    gender_line = _gender_line(genders.get(entity.id), target_language)
    if gender_line is not None:
        refs["gv"] = {"h": hashlib.sha256(gender_line.encode("utf-8")).hexdigest()}
    identity = _identity_line(bible, entity, chapter_index)
    if identity is not None:
        refs["ao"] = {
            "t": entity.alias_of,
            "c": entity.alias_of_from_chapter,
            "h": hashlib.sha256(identity.encode("utf-8")).hexdigest(),
        }
    return refs


def _context_hashes(
    *,
    window: Window,
    present: list[str],
    decisions: dict[str, TermDecision],
    aliases: list[Alias],
    core_decisions: Sequence[TermDecision],
    facts: list[CharacterFact],
    address_rules: list[AddressRule],
    relations: list[EntityRelation],
    risks: list[SegmentRisk],
    continuity: Continuity,
    arc_summary: ArcSummary,
    arc_state: ArcEndState | None,
    work_summary: WorkSummary,
    prior_summary: WorkSummary,
    prior_kind: str | None,
    bible_version: int,
    prompt_version: str,
    translator_model: str,
    bible: Bible,
    target_language: str,
    core_lines: Sequence[str],
    voice_tense_block: str,
    measurements: Mapping[str, str] | None = None,
    times: Mapping[str, str] | None = None,
) -> tuple[str, str]:
    """Empreintes du contexte : `(context_hash, scene_hash)`.

    `context_hash` : blocs 1–5 + version de prompt + config de rôle.

    Calculée uniquement sur des IDs et des versions (invariant 1). Les refs des
    relations (subject, object, version + empreintes des citations révélées),
    des risques (segment_id, version), des faits (version max par entité à date),
    des plages d'appel (bornes de chapitres), du **résumé d'arc** et du
    **résumé d'œuvre** (ref, version) sont incluses : sans elles, un changement
    de risque, de relation, de fait, de matrice ou de résumé ne ré-invalidait
    pas (trou invariant 6). Les citations sont hachées (sha256), jamais mises en
    clair dans la clé.

    `context_render` porte la **version de rendu** des blocs
    (`CONTEXT_RENDER_VERSION`) : les entrées sont couvertes par les refs, pas la
    façon de les rendre — un changement de format de bloc doit re-traiter, comme
    un changement d'entrée (invariant 6).

    `scene_hash` couvre les **entrées réelles du message de scène** (R12/F10) :
    mêmes refs, mais **sans le guide de style complet** (absent du préfixe-scène
    — la version agrégée de la bible la maxe, elle est remplacée par la
    composante décisions + faits) et **sans le modèle traducteur** (l'appel de
    scène est identifié par le modèle analyste dans `scene_key`). L'extrait
    voix/temps injecté (F-4) entre par son **empreinte de contenu** (`vt`, même
    régime que les citations hachées) : une retouche de `voice`/`tense` re-paie
    l'analyse (le message change), une retouche des autres facettes du guide
    non (message identique — R12/F10 préservé). Le modèle traducteur et la
    version agrégée restent couverts par `context_hash` (le préfixe stable porte
    le guide de style).
    """
    fact_versions: dict[str, int] = {}
    for f in facts:
        if f.entity_id not in present:
            continue
        if f.revealed_at_chapter is not None and f.revealed_at_chapter > window.chapter_index:
            continue
        fact_versions[f.entity_id] = max(fact_versions.get(f.entity_id, 0), f.version)
    def _alias_ref(entity_id: str) -> dict[str, object]:
        rendered = sorted(
            (
                alias
                for alias in aliases
                if alias.entity_id == entity_id and _alias_visible(alias, window.chapter_index)
            ),
            key=lambda alias: (alias.alias_form, alias.version),
        )
        return {
            "v": max((alias.version for alias in rendered), default=0),
            "h": _digest(
                [
                    {"form": alias.alias_form, "f": alias.from_chapter, "t": alias.to_chapter}
                    for alias in rendered
                ]
            ),
        }

    entity_map = _entity_by_id(bible)
    genders = _genders_a_date(bible, window.chapter_index)
    entity_refs = sorted(
        (
            {
                "id": eid,
                # Le type est rendu dans la fiche (`({type})`) : ref exacte.
                "t": entity_map[eid].type.value if eid in entity_map else None,
                "v": decisions[eid].version if eid in decisions else 0,
                "fv": fact_versions.get(eid, 0),
                "a": _alias_ref(eid),
                **_gender_identity_refs(
                    bible,
                    entity_map.get(eid),
                    window.chapter_index,
                    target_language,
                    genders,
                ),
            }
            for eid in present
        ),
        key=lambda r: str(r["id"]),
    )
    address_refs = [
        {"a": r.entity_a, "b": r.entity_b, "v": r.version, "f": r.from_chapter, "t": r.to_chapter}
        for r in sorted(address_rules, key=lambda r: (r.entity_a, r.entity_b, r.version))
    ]
    relation_refs = [
        {
            "a": rel.subject_id,
            "b": rel.object_id,
            "v": rel.version,
            "ev": [
                {"c": ev.chapter, "h": hashlib.sha256(ev.quote.encode("utf-8")).hexdigest()}
                for ev in sorted(rel.evidence, key=lambda ev: (ev.chapter, ev.quote))
                if ev.chapter <= window.chapter_index
            ],
        }
        for rel in sorted(relations, key=lambda rel: (rel.subject_id, rel.object_id, rel.version))
    ]
    risk_refs = [
        {"id": risk.segment_id, "v": risk.version}
        for risk in sorted(risks, key=lambda risk: (risk.segment_id, risk.version))
    ]
    last_refs = sorted(
        (
            {
                "id": seg_id,
                "h": hashlib.sha256(f"{int(translated)}|{fr}".encode()).hexdigest(),
            }
            for seg_id, fr, translated in continuity.last_translated
        ),
        key=lambda r: r["id"],
    )
    refs = {
        "work_id": window.work_id,
        "chapter_index": window.chapter_index,
        "window": [s.source_hash for s in window.segments],
        "entities": entity_refs,
        # Noyau : la ref digère la ligne **rendue** (D-8 : alias et stratégie
        # des entités non présentes — hors des `a` refs de `entities`).
        "core": [
            {
                "id": decision.entity_id,
                "v": decision.version,
                "h": hashlib.sha256(
                    (core_lines[index] if index < len(core_lines) else "").encode("utf-8")
                ).hexdigest(),
            }
            for index, decision in enumerate(core_decisions)
        ],
        "address": address_refs,
        "relations": relation_refs,
        "risks": risk_refs,
        "prev_summary": (
            {
                "ref": continuity.prev_summary_ref,
                "v": continuity.prev_summary_version,
                "h": hashlib.sha256((continuity.prev_summary_text or "").encode("utf-8")).hexdigest(),
            }
            if (
                continuity.prev_summary_ref is not None
                or continuity.prev_summary_version is not None
                or continuity.prev_summary_text is not None
            )
            else None
        ),
        "last_translated": last_refs,
        "arc_summary": (
            {
                "ref": arc_summary.ref,
                "v": arc_summary.version,
                "h": hashlib.sha256((arc_summary.text or "").encode("utf-8")).hexdigest(),
            }
            if arc_summary.ref is not None or arc_summary.text is not None
            else None
        ),
        # État de fin d'arc (D-7) : la clé n'existe que si l'état est injecté —
        # dérivé de la bible, sa ref digère le texte rendu (invariant 6 exact).
        **(
            {
                "arc_state": {
                    "ref": arc_state.ref,
                    "h": hashlib.sha256((arc_state.text or "").encode("utf-8")).hexdigest(),
                }
            }
            if arc_state is not None and arc_state.text
            else {}
        ),
        # Résumé d'œuvre : la clé n'existe que si la section est injectée (même
        # condition que `_block_prefix`) — sans résumé, ni le prompt ni
        # l'empreinte ne changent, donc pas de stale fantôme (invariant 6).
        **(
            {
                "work_summary": {
                    "ref": work_summary.ref,
                    "v": work_summary.version,
                    "h": hashlib.sha256(work_summary.text.encode("utf-8")).hexdigest(),
                }
            }
            if work_summary.text
            else {}
        ),
        # Série littéraire : résumé de l'œuvre de référence (lu à travers). Même
        # régime — et la nature de la relation entre dans la clé : le libellé du
        # bloc et la continuité du chapitre 1 en dépendent.
        **(
            {
                "prior_work": {
                    "ref": prior_summary.ref,
                    "v": prior_summary.version,
                    "kind": prior_kind,
                    "h": hashlib.sha256(prior_summary.text.encode("utf-8")).hexdigest(),
                }
            }
            if prior_summary.text
            else {}
        ),
    }
    context_payload = {
        **refs,
        # Conventions de mesures : la cle n'existe que si la politique n'est pas
        # par defaut ; une oeuvre sans choix explicite garde exactement le hash
        # historique (invariant 6), un changement de dimension l'invalide.
        **({"measurements": dict(measurements)} if measurements is not None else {}),
        # Convention horaire : la cle existe toujours (bloc toujours injecte) —
        # un changement de format explicite ou de profil cible l'invalide.
        **({"times": dict(times)} if times is not None else {}),
        "bible_version": bible_version,
        "prompt_version": prompt_version,
        "translator_model": translator_model,
        "context_render": CONTEXT_RENDER_VERSION,
    }
    # Composante décisions + faits de la version de bible (hors guide de style) :
    # même régime que la version agrégée de `db.persist.load_bible`, moins le
    # style — couvre le noyau de bible du préfixe-scène sans le guide.
    data_version = max(
        max((d.version for d in decisions.values()), default=0),
        max((f.version for f in facts), default=0),
    )
    scene_payload = {
        "kind": "scene",
        **refs,
        "bible_data_version": data_version,
        # Extrait voix/temps du préfixe-scène (F-4) : empreinte de contenu du
        # bloc **tel que rendu** — une retouche de `voice`/`tense` change le
        # message de scène, elle doit re-payer l'analyse ; les autres facettes
        # du guide, absentes du message, ne le doivent pas (R12/F10).
        "vt": {"h": hashlib.sha256(voice_tense_block.encode("utf-8")).hexdigest()},
        "prompt_version": prompt_version,
        "context_render": CONTEXT_RENDER_VERSION,
    }
    return _digest(context_payload), _digest(scene_payload)


def _digest(payload: object) -> str:
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def assemble_context(
    *,
    window: Window,
    bible: Bible,
    alias_index: AliasIndex,
    arc: Arc | None,
    arc_summary: ArcSummary | None,
    continuity: Continuity,
    translator_model: str,
    prompt_version: str,
    core_limit: int = CORE_DECISION_LIMIT,
    prev_arc: Arc | None = None,
    target_language: str = "fr",
    translation_policy: Mapping[str, Any] | None = None,
) -> AssembledContext:
    """Assemble les cinq blocs du contexte et calcule le `context_hash`.

    `prev_arc` : l'arc qui précède l'arc courant — son **état de fin** (D-7)
    amorce l'arc (point de départ des arcs parallèles, invariant 8). Les deux
    chemins d'appel (traduction et invalidation) passent par ici : la parité de
    l'empreinte est structurelle, pas conventionnelle.

    `translation_policy` : politique de l'oeuvre. Ses conventions de mesures
    n'entrent dans le prefixe stable et dans le `context_hash` que si au moins
    une dimension n'est pas ``original`` ; une politique par defaut (ou absente)
    reproduit exactement le prefixe et le hash historiques. La convention
    horaire, elle, est **toujours** injectee (regle universelle des heures en
    chiffres) : introduire ce bloc change deliberement le prefixe et le
    `context_hash` de toute oeuvre, donc re-traduit l'existant.
    """
    present = _present_entities_at_date(alias_index, window, bible)
    decisions = _decision_by_entity(bible, window.chapter_index)
    address_rules = _address_rules_a_date(bible, set(present), window.chapter_index)
    relations = _relations_a_date(bible, set(present), window.chapter_index)
    risks = window_risk_notes(window, bible)
    arc_sum = arc_summary if arc_summary is not None else ArcSummary()
    # Résumé d'œuvre dérivé de la bible ; le préfixe (D-8) tronque sous budget.
    work_sum = work_summary_for(bible, window.work_id)
    # Conventions d'unites : bloc contraignant dans le prefixe stable uniquement
    # quand la politique n'est pas par defaut. Le payload de hash suit la meme
    # condition : une oeuvre existante garde prefixe et hash historiques. Le
    # budget du prefixe est reduit d'autant pour ne pas depasser D-8.
    measurement_block = (
        measurement_policy_block(translation_policy)
        if has_measurement_policy(translation_policy)
        else ""
    )
    measurements = measurements_for(translation_policy) if measurement_block else None
    # Convention horaire : toujours presente (regle universelle des chiffres).
    # Le format effectif resolu entre dans le hash avec le choix stocke.
    time_block = time_policy_block(translation_policy, target_language)
    times = {
        "setting": times_for(translation_policy),
        "format": resolve_time_format(translation_policy, target_language),
    }
    parts = _build_prefix_parts(
        bible,
        work_sum,
        core_limit=core_limit,
        chapter_index=window.chapter_index,
        budget_tokens=(
            PREFIX_BUDGET_TOKENS
            - estimate_tokens(measurement_block)
            - estimate_tokens(time_block)
        ),
    )
    prior_sum = (
        WorkSummary(
            ref=bible.prior_summary.ref_id,
            version=bible.prior_summary.version,
            text=parts.prior_text,
        )
        if bible.prior_summary is not None and bible.prior_summary.text
        else WorkSummary()
    )
    prior_kind = bible.prior_kind.value if bible.prior_kind is not None else None
    # D-7 : état de fin de l'arc précédent, dérivé de la bible à sa date.
    state_lines: list[str] = []
    arc_state: ArcEndState | None = None
    if prev_arc is not None:
        state_lines = _arc_end_state_lines(bible, prev_arc, target_language)
        arc_state = ArcEndState(
            ref=f"{window.work_id}.a{prev_arc.index:02d}",
            text="\n".join(state_lines),
        )
    work_for_hash = WorkSummary(
        ref=work_sum.ref, version=work_sum.version, text=parts.work_text
    )
    # F-4 : extrait voix/temps du guide, en tête du préfixe-scène (à la place
    # du guide complet). Rendu unique partagé avec l'empreinte `scene_hash`.
    voice_tense = _style_voice_tense_block(bible)
    prefix = _render_prefix_parts(parts, with_style=True)
    if measurement_block:
        prefix = f"{prefix}\n\n{measurement_block}"
    if time_block:
        prefix = f"{prefix}\n\n{time_block}"

    blocks = [
        prefix,
        _block_arc(arc, arc_sum.text, state_lines),
        _block_entities(
            bible,
            present,
            window.chapter_index,
            relations,
            risks,
            target_language=target_language,
        ),
        _block_continuity(continuity, parts.prior_text),
        _block_window(window),
    ]
    context_hash, scene_hash = _context_hashes(
        window=window,
        present=present,
        decisions=decisions,
        aliases=bible.aliases,
        core_decisions=parts.core_decisions,
        core_lines=parts.core_lines,
        facts=bible.facts,
        address_rules=address_rules,
        relations=relations,
        risks=risks,
        continuity=continuity,
        arc_summary=arc_sum,
        arc_state=arc_state,
        work_summary=work_for_hash,
        prior_summary=prior_sum,
        prior_kind=prior_kind,
        bible_version=bible.version,
        prompt_version=prompt_version,
        translator_model=translator_model,
        bible=bible,
        target_language=target_language,
        voice_tense_block=voice_tense,
        measurements=measurements,
        times=times,
    )
    return AssembledContext(
        work_id=window.work_id,
        chapter_index=window.chapter_index,
        window=window,
        blocks=blocks,
        context_hash=context_hash,
        present_entity_ids=present,
        translator_model=translator_model,
        prompt_version=prompt_version,
        bible_version=bible.version,
        style_guide=_block_style_guide(bible),
        work_summary=parts.work_text,
        prior_work_summary=parts.prior_text,
        scene_prefix="\n\n".join(
            block
            for block in (voice_tense, _render_prefix_parts(parts, with_style=False))
            if block
        ),
        scene_hash=scene_hash,
        measurement_block=measurement_block,
        time_block=time_block,
    )
