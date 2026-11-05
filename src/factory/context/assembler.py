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
entrées **réelles** du message de scène (R12/F10 : sans le guide de style, sans
le modèle traducteur).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass, field

from factory.context.alias_index import AliasIndex
from factory.llm.roles import RoleConfig, escalate_effort
from factory.models.bible import (
    FACT_CARD_LIMIT,
    AddressRule,
    Alias,
    Bible,
    CharacterFact,
    Entity,
    EntityRelation,
    SegmentRisk,
    Summary,
    TermDecision,
)
from factory.models.ir import Arc, Segment, SegmentType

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
CONTEXT_RENDER_VERSION = 4

#: Budget du résumé de l'œuvre dans le préfixe stable (caractères).
#:
#: Le résumé de l'œuvre est un fold des résumés d'arc (plafonné à
#: `prepass.summaries.MAX_SUMMARY_CHARS`) : envoyé en entier à chaque chapitre,
#: il gonflerait le préfixe stable hors de toute proportion avec l'ancrage
#: global qu'il apporte. Troncature déterministe sur une fin de phrase.
WORK_SUMMARY_CHARS = 2000

# Types de segments signalant une fenêtre difficile (C2.2 : escalade d'effort).
HARD_SEGMENT_TYPES = (SegmentType.POEM, SegmentType.SYSTEM)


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
    last_translated: tuple[tuple[str, str], ...] = field(default_factory=tuple)  # (segment_id, fr)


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
    #: guide de style** (R12/F10 : le style est l'affaire du traducteur et du
    #: juge, pas de l'analyste de scène).
    scene_prefix: str = ""
    #: Empreinte des **entrées réelles** du message de scène (clé de
    #: `translation.scene.scene_key`) : mêmes refs/versions que le
    #: `context_hash`, moins le guide de style (absent du préfixe-scène) et moins
    #: le modèle traducteur (l'appel est identifié par le modèle analyste). Sans
    #: cette empreinte dédiée, une retouche de style changeait la clé de scène et
    #: re-payait l'analyse pour un message identique.
    scene_hash: str = ""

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
    """Filtre post-détection : ni alias futur ni entité non révélée n'entre au contexte."""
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
    return sorted(present)


def _core_decisions(
    bible: Bible, limit: int = CORE_DECISION_LIMIT, chapter_index: int | None = None
) -> list[TermDecision]:
    """Décisions du noyau, ordonnées par fréquence et filtrées à date."""
    freq: dict[str, int] = {}
    for alias in bible.aliases:
        freq[alias.entity_id] = max(freq.get(alias.entity_id, 0), alias.frequency)
    decisions = sorted(
        _decision_by_entity(bible, chapter_index).values(),
        key=lambda decision: (-freq.get(decision.entity_id, 0), decision.entity_id),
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


def is_hard_window(window: Window, bible: Bible) -> bool:
    """Signal de difficulté d'une fenêtre (C2.2), décidé avant assemblage.

    Segments `poem`/`system` dans la fenêtre OU notes de risque du pré-passe
    persistées pour la fenêtre. Indépendant de `scene.risk_segments` (post-
    analyse de scène) : ce dernier arrive après l'assemblage et ne peut
    escalader que la réparation.
    """
    return any(seg.type in HARD_SEGMENT_TYPES for seg in window.segments) or bool(
        window_risk_notes(window, bible)
    )


def effective_translator(
    cfg: RoleConfig, window: Window, bible: Bible
) -> tuple[RoleConfig, str | None]:
    """Spec effectif du traducteur pour la fenêtre (C2.2) + effort à envoyer.

    Fenêtre difficile → escalade d'effort (`escalate_effort`, échelle
    None/low/mid → `high`, `high` → `xhigh`) ; le spec escaladé entre dans les
    clés d'idempotence et dans le `context_hash` via
    `assemble_context(translator_model=...)` — la clé diffère de la passe basse
    (invariant 6). Partagé avec `audit.invalidation._recompute_hash` : mêmes
    entrées, mêmes sorties, sinon tout paraît stale en permanence.
    """
    if not is_hard_window(window, bible):
        return cfg, None
    return escalate_effort(cfg)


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


def _block_core_decisions(
    bible: Bible, limit: int = CORE_DECISION_LIMIT, chapter_index: int | None = None
) -> str:
    """Bloc « noyau de la bible » : terminologie obligatoire (entités fréquentes)."""
    parts = ["== NOYAU DE LA BIBLE (terminologie obligatoire) =="]
    entities = _entity_by_id(bible)
    decisions = _core_decisions(bible, limit, chapter_index)
    if decisions:
        for d in decisions:
            ent = entities.get(d.entity_id)
            label = ent.canonical_form if ent is not None else d.entity_id
            etype = ent.type.value if ent is not None else "?"
            parts.append(f"- {label} → {d.target_form} ({etype})")
    else:
        parts.append("(aucune décision)")
    return "\n".join(parts)


def _clip_summary(text: str, limit: int = WORK_SUMMARY_CHARS) -> str:
    """Troncature déterministe d'un résumé : coupe sur la dernière fin de phrase.

    La borne retenue est la position **maximale** sur tous les séparateurs, pas
    le premier séparateur rencontré — sinon une abréviation (`« M. »`, `« No. »`)
    en tête du budget l'emportait sur de vraies fins de phrase et le résumé
    s'effondrait à quelques caractères. La coupe inclut la ponctuation finale
    (y compris l'espacement français de `« ! »` / `« ? »`), jamais le blanc
    de séparation qui suit.
    """
    if len(text) <= limit:
        return text
    cut = text[:limit]
    best_end = 0
    for sep in (". ", ".\n", "。", "！", "？", " !", " ?", "…"):
        index = cut.rfind(sep)
        if index > 0:
            end = index + len(sep.rstrip())
            if end > best_end:
                best_end = end
    return cut[:best_end] if best_end > 0 else cut


def _block_work_summary(work_summary: WorkSummary) -> str:
    """Bloc « résumé de l'œuvre » : cadre global de la diégèse (intrigue, ton).

    Injecté dans le préfixe stable : constant sur l'œuvre, il ancre aussi le
    chapitre 1 et les débuts d'arc, que la continuité laisse nus (`(début de
    l œuvre)`).
    """
    parts = ["== RÉSUMÉ DE L'ŒUVRE =="]
    parts.append(_clip_summary(work_summary.text or ""))
    return "\n".join(parts)


def _block_prior_work_summary(bible: Bible) -> str:
    """Bloc « série » : résumé de l'œuvre de référence (lu à travers, jamais copié).

    Série littéraire : en `sequel`, c'est la continuité directe (résumé du tome
    précédent) ; en `same_universe`, un contexte d'univers. Constant sur l'œuvre
    → préfixe stable. Libellé selon la nature de la relation.
    """
    summary = bible.prior_summary
    if summary is None or not summary.text:
        return ""
    label = (
        "RÉSUMÉ DE L'ŒUVRE PRÉCÉDENTE"
        if bible.prior_kind is not None and bible.prior_kind.value == "sequel"
        else "CONTEXTE DU MÊME UNIVERS"
    )
    return "\n".join([f"== {label} ==", _clip_summary(summary.text)])


def _block_scene_prefix(
    bible: Bible,
    work_summary: WorkSummary,
    core_limit: int = CORE_DECISION_LIMIT,
    chapter_index: int | None = None,
) -> str:
    """Préfixe de l'analyse de scène : résumé de l'œuvre + noyau de bible.

    Identique au préfixe stable **moins le guide de style** (R12/F10) : le
    prompt de scène demande locuteurs, registre, implicites, références et
    risques — pas de style. Retirer le guide (~1 370 tok) allège l'appel de
    ~15 % sans rien retirer d'utile à l'analyste.
    """
    parts = []
    prior = _block_prior_work_summary(bible)
    if prior:
        parts.append(prior)
    if work_summary.text:
        parts.append(_block_work_summary(work_summary))
    parts.append(_block_core_decisions(bible, core_limit, chapter_index))
    return "\n\n".join(parts)


def _block_prefix(
    bible: Bible,
    work_summary: WorkSummary,
    core_limit: int = CORE_DECISION_LIMIT,
    chapter_index: int | None = None,
) -> str:
    """Préfixe stable : guide de style + résumé de l'œuvre + noyau de la bible.

    Sans résumé d'œuvre, la section est omise : le préfixe reste identique à
    l'ancien format (et l'empreinte du contexte inchangée, invariant 6).
    """
    return "\n\n".join(
        [
            _block_style_guide(bible),
            _block_scene_prefix(bible, work_summary, core_limit, chapter_index),
        ]
    )


def _block_arc(arc: Arc | None, arc_summary: str | None) -> str:
    parts = ["== ARC =="]
    if arc is not None:
        name = arc.name or f"arc {arc.index}"
        parts.append(f"Nom : {name} (chapitres {arc.chapter_start}–{arc.chapter_end})")
    else:
        parts.append("(arc inconnu)")
    parts.append(f"Résumé : {arc_summary or '(aucun résumé d’arc)'}")
    return "\n".join(parts)


def _block_entities(
    bible: Bible,
    present: list[str],
    chapter_index: int,
    relations: list[EntityRelation],
    risks: list[SegmentRisk],
) -> str:
    entities = _entity_by_id(bible)
    decisions = _decision_by_entity(bible, chapter_index)
    aliases_by_entity = _aliases_by_entity(bible, chapter_index)
    parts = ["== ENTITÉS PRÉSENTES (terminologie obligatoire) =="]
    if present:
        for eid in present:
            ent = entities.get(eid)
            label = ent.canonical_form if ent is not None else eid
            etype = ent.type.value if ent is not None else "?"
            dec = decisions.get(eid)
            fr = dec.target_form if dec is not None else "(non décidé)"
            # Les alias sont les formes **réellement présentes dans le texte** ;
            # la forme canonique n'en est qu'une. Sans eux, l'analyse de scène ne
            # peut pas produire l'`entity` « alias exact » que son schéma exige,
            # et le traducteur ne peut pas relier la forme du texte à la
            # décision de terminologie.
            forms = aliases_by_entity.get(eid, [])
            alias_part = f" — alias : {', '.join(forms)}" if forms else ""
            parts.append(f"- {label} → {fr} ({etype}){alias_part}")
            facts = _facts_a_date(bible, eid, chapter_index)
            statut = next((f.statut for f in facts if f.statut), None)
            camp = next((f.camp for f in facts if f.camp), None)
            if statut:
                parts.append(f"    statut : {statut}")
            if camp:
                parts.append(f"    camp : {camp}")
            for fact in facts:
                parts.append(f"    fait : {fact.fact}")
    else:
        parts.append("(aucune entité connue dans la fenêtre)")
    parts.append("")
    parts.append("== MATRICE D'APPEL (tu/vous) ==")
    rules = _address_rules_a_date(bible, set(present), chapter_index)
    if rules:
        for r in rules:
            a = entities.get(r.entity_a)
            b = entities.get(r.entity_b)
            la = a.canonical_form if a is not None else r.entity_a
            lb = b.canonical_form if b is not None else r.entity_b
            parts.append(f"- {la} ↔ {lb} : {r.form}")
    else:
        parts.append("(aucune règle d'appel applicable)")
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
    if continuity.last_translated:
        parts.append("Dernières lignes traduites (verbatim) :")
        for seg_id, fr in continuity.last_translated:
            parts.append(f"[{seg_id}] {fr}")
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
    )


def _context_hashes(
    *,
    window: Window,
    present: list[str],
    decisions: dict[str, TermDecision],
    aliases: list[Alias],
    core_decisions: list[TermDecision],
    facts: list[CharacterFact],
    address_rules: list[AddressRule],
    relations: list[EntityRelation],
    risks: list[SegmentRisk],
    continuity: Continuity,
    arc_summary: ArcSummary,
    work_summary: WorkSummary,
    prior_summary: WorkSummary,
    prior_kind: str | None,
    bible_version: int,
    prompt_version: str,
    translator_model: str,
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
    mêmes refs, mais **sans le guide de style** (absent du préfixe-scène — la
    version agrégée de la bible la maxe, elle est remplacée par la composante
    décisions + faits) et **sans le modèle traducteur** (l'appel de scène est
    identifié par le modèle analyste dans `scene_key`). Sinon une retouche de
    style changeait la clé de scène et re-payait l'analyse pour un message
    identique. Le modèle traducteur et la version agrégée restent couverts par
    `context_hash` (le préfixe stable porte le guide de style).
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

    entity_refs = sorted(
        (
            {
                "id": eid,
                "v": decisions[eid].version if eid in decisions else 0,
                "fv": fact_versions.get(eid, 0),
                "a": _alias_ref(eid),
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
            {"id": seg_id, "h": hashlib.sha256(fr.encode("utf-8")).hexdigest()}
            for seg_id, fr in continuity.last_translated
        ),
        key=lambda r: r["id"],
    )
    refs = {
        "work_id": window.work_id,
        "chapter_index": window.chapter_index,
        "window": [s.source_hash for s in window.segments],
        "entities": entity_refs,
        "core": [
            {"id": decision.entity_id, "v": decision.version}
            for decision in core_decisions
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
) -> AssembledContext:
    """Assemble les cinq blocs du contexte et calcule le `context_hash`."""
    present = _present_entities_at_date(alias_index, window, bible)
    decisions = _decision_by_entity(bible, window.chapter_index)
    core_decisions = _core_decisions(bible, core_limit, window.chapter_index)
    address_rules = _address_rules_a_date(bible, set(present), window.chapter_index)
    relations = _relations_a_date(bible, set(present), window.chapter_index)
    risks = window_risk_notes(window, bible)
    arc_sum = arc_summary if arc_summary is not None else ArcSummary()
    # Résumé d'œuvre dérivé de la bible : les deux chemins d'appel (traduction et
    # invalidation) passent par `assemble_context` — la parité de l'empreinte est
    # structurelle, pas conventionnelle.
    work_sum = work_summary_for(bible, window.work_id)
    # Série littéraire : résumé de l'œuvre de référence, lu à travers par
    # `load_bible` (jamais copié) — même troncature que le préfixe.
    prior_sum = (
        WorkSummary(
            ref=bible.prior_summary.ref_id,
            version=bible.prior_summary.version,
            text=_clip_summary(bible.prior_summary.text),
        )
        if bible.prior_summary is not None and bible.prior_summary.text
        else WorkSummary()
    )
    prior_kind = bible.prior_kind.value if bible.prior_kind is not None else None

    blocks = [
        _block_prefix(bible, work_sum, core_limit, window.chapter_index),
        _block_arc(arc, arc_sum.text),
        _block_entities(bible, present, window.chapter_index, relations, risks),
        _block_continuity(continuity, prior_sum.text),
        _block_window(window),
    ]
    context_hash, scene_hash = _context_hashes(
        window=window,
        present=present,
        decisions=decisions,
        aliases=bible.aliases,
        core_decisions=core_decisions,
        facts=bible.facts,
        address_rules=address_rules,
        relations=relations,
        risks=risks,
        continuity=continuity,
        arc_summary=arc_sum,
        work_summary=work_sum,
        prior_summary=prior_sum,
        prior_kind=prior_kind,
        bible_version=bible.version,
        prompt_version=prompt_version,
        translator_model=translator_model,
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
        work_summary=_clip_summary(work_sum.text or "") if work_sum.text else "",
        prior_work_summary=prior_sum.text or "",
        scene_prefix=_block_scene_prefix(bible, work_sum, core_limit, window.chapter_index),
        scene_hash=scene_hash,
    )
