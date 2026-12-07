"""Réparation ciblée (rôle `translator`) : segments fautifs uniquement.

Ne modifie que les segments signalés (invariant 5 : réparation ciblée, pas de
réécriture systématique). Les termes de la bible restent obligatoires. Jusqu'à
`MAX_REPAIR_ATTEMPTS` **rondes de réparation** (tentatives numérotées
1..`MAX_REPAIR_ATTEMPTS`) : si la première ne corrige pas le défaut, une
seconde ronde relance, jamais une troisième.

F-5 : les messages portent le **cadre complet de la passe de traduction** —
préfixe stable, arc, entités, continuité, **analyse de scène**, puis les
segments fautifs avec leur **voisinage ±2** (source + traduction courante). Le
`goal` différencie la réparation (« corrige le défaut ») de la re-traduction
ciblée W4 (`retranslate_segments` : « autre formulation, même fidélité ») —
deux demandes distinctes, deux clés distinctes.

Idempotent : clé sur le `context_hash` + segments fautifs + défauts + tentative
+ modèle + `goal` + **empreinte du bloc scène rendu** + **empreinte des
traductions voisines rendues** (IDs voisins injectes et hash de leur texte,
jamais le texte brut). Le digest des défauts ne
porte que des **IDs et catégories** (segment, catégorie, gravité, noms des
contrôles en échec) — jamais la description libre du juge (texte LLM, non
déterministe d'une passe à l'autre) ; la clé de ligne de persistance dérive du
**même matériel pré-réparation** que la clé d'appel, plus l'ID du segment
(invariant 1 et invariant 6).

La même mécanique sert la tentative de **seconde chance** des segments flaggés
(`repair_window(role=SECOND_CHANCE_ROLE, key_namespace="second_chance")`) :
même ciblage par les issues, mais modèle dédié (rôle
`second_chance_translator`) et clés `second_chance_key` / `second_chance_row_key`.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from factory.context.assembler import AssembledContext, Window
from factory.languages import get_profile
from factory.llm.client import (
    CallContext,
    CallPlan,
    LlmGateway,
    idempotency_key,
    prompt_fingerprint,
    thinking_replay,
)
from factory.models.qa import DeterministicCheck, QaIssue
from factory.models.translation import SceneAnalysis, TranslationOutput
from factory.translation.scene import scene_to_text
from factory.translation.translator import expand_constraints, normalize_segment_id

REPAIR_PROMPT_FILE = "repair.md"

# Nombre maximal de rondes de réparation (tentatives numérotées 1..N).
MAX_REPAIR_ATTEMPTS = 2


@dataclass(frozen=True)
class TermConstraint:
    """Décision de bible transmise à une réparation guidée d'écart de terme.

    `source_form` -> `target_form` est la décision **exacte** (invariant 2) :
    elle est rendue dans le prompt et vérifiée dans la sortie après la
    réparation. `mode` est le mode de correspondance du profil
    (`term_check.mode_for`, valeur de `MatchMode`) : personnages et lieux en
    `exact`, concepts en `preferred`.
    """

    source_form: str
    target_form: str
    mode: str = "inflectable"


def _term_constraints_digest(
    constraints: Mapping[str, Sequence[TermConstraint]] | None,
    segment_ids: Sequence[str],
) -> str:
    """Empreinte déterministe des contraintes rendues pour une tentative.

    Les formes source/cible sont des décisions de bible (déjà couvertes par le
    `context_hash`), mais le sous-ensemble de segments contraints et le mode
    font partie du message : une contrainte ajoutée ou retirée rejoue la
    tentative (invariant 6). Jamais de texte de traduction.
    """
    if not constraints:
        return ""
    material = [
        [seg_id, constraint.source_form, constraint.target_form, constraint.mode]
        for seg_id in segment_ids
        for constraint in constraints.get(seg_id, ())
    ]
    if not material:
        return ""
    payload = json.dumps(material, ensure_ascii=False, sort_keys=True)
    return "terms:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


#: But d'une tentative guidée (F-5) : `repair` = corriger le défaut signalé ;
#: `reformulate` = re-traduction ciblée (W4) — autre formulation, même fidélité.
RepairGoal = Literal["repair", "reformulate"]

#: Interdiction d'ajout et d'omission, commune aux consignes de réparation.
#: Constat w008 : la reprise stricte du terme imposé (`p00075`) avait ajouté une
#: clause (« ... c'est ce que le Vieux m'a fait jurer. »), signalée `critical`
#: en exactitude par le juge consultatif. La seule portion modifiable est la
#: portion défectueuse (terme imposé, variante, nombre) ; tout le reste du
#: segment est conservé à l'identique.
NO_ADDITION_RULE = (
    "Ne rien ajouter, ne rien omettre, ne pas ajouter de clause, d'incise ni "
    "d'explication, ne pas réordonner ; conserve tous les autres mots et les "
    "frontières de phrase. Seule la portion défectueuse (terme imposé, variante, "
    "nombre) peut changer."
)

#: Version du **format des messages** de réparation (patron `JUDGE_MESSAGE_VERSION`).
#: Le format (blocs de contexte injectés) ne figure dans la clé qu'à travers
#: cette constante : la changer re-joue toute tentative (jamais un rejeu d'une
#: réparation produite avec un autre format de message — invariant 6). La v2
#: ajoute au bloc entités le préfixe stable (style, noyau de bible), l'arc, la
#: continuité et les voisins directs des segments fautifs (constat étape 2 :
#: la réparation aveugle au style/voisinage introduisait des défauts). La v3
#: (F-5) ajoute l'analyse de scène (cadre complet de la passe de traduction),
#: étend le voisinage à ±2 segments avec leur traduction courante, et ouvre le
#: but `reformulate` (re-traduction ciblée : autre formulation, même fidélité).
#: La v4 (enforcement des termes) ajoute le bloc des décisions exactes
#: (`source -> cible`) et la reprise stricte des `term_variant`.
#: La v5 (w008) interdit tout ajout/omission dans la consigne de réparation :
#: la reprise stricte ne peut plus reformuler « le reste de la phrase », ce qui
#: avait introduit une clause (juge `critical`). La règle de préservation est
#: rendue dans le message, donc la version de message re-joue les tentatives.
ATTEMPT_MESSAGE_VERSION = 5


def load_repair_prompt(prompts_dir: str | Path, version: str) -> str:
    """Prompt de réparation, fragment de contraintes inclus (F2, R7).

    Le fragment `__TRANSLATE_CONSTRAINTS__` est partagé avec `translate.md` : la
    réparation porte les **mêmes** contraintes (balisage inline, guillemets
    droits, rythme) que la passe de traduction — sans elles, elle réintroduisait
    des défauts qu'une seconde ronde devait ensuite corriger.
    """
    path = Path(prompts_dir) / version / REPAIR_PROMPT_FILE
    return expand_constraints(path.read_text(encoding="utf-8"), prompts_dir, version)


def _issues_digest(failed_ids: list[str], issues: list[QaIssue], failures: list[DeterministicCheck]) -> str:
    """Digest déterministe des défauts : IDs stables + catégories, jamais de texte libre.

    `QaIssue.description` est exclue (invariant 1) : c'est la formulation de la
    première passe signante, fonction de la rotation des amorces — deux séries de
    défauts identiques (mêmes segments, catégories, gravités, contrôles) doivent
    partager la même clé.
    """
    payload = json.dumps(
        {
            "segments": sorted(failed_ids),
            "issues": [
                {"id": seg_id, "c": category, "s": severity}
                for seg_id, category, severity in sorted(
                    {(i.segment_id, i.category.value, i.severity.value) for i in issues}
                )
            ],
            "failures": sorted(c.name for c in failures if not c.passed),
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _neighbor_ids(
    seg_id: str,
    ordered_ids: list[str],
    failed_set: set[str],
    rendered: set[str],
) -> list[str]:
    """IDs voisins rendus pour un segment (ordre du message, dedup partage)."""
    if seg_id not in ordered_ids:
        return []
    pos = ordered_ids.index(seg_id)
    selected: list[str] = []
    for offset in (-2, -1, 1, 2):
        index = pos + offset
        if not 0 <= index < len(ordered_ids):
            continue
        neighbor_id = ordered_ids[index]
        if neighbor_id in failed_set or neighbor_id in rendered:
            continue
        rendered.add(neighbor_id)
        selected.append(neighbor_id)
    return selected


def _neighbor_fingerprint(
    window: Window | None,
    failed_ids: list[str],
    translations: dict[str, str] | None,
) -> str:
    """Empreinte des voisins rendus (IDs + texte de traduction), jamais le brut.

    Le message de reparation injecte les traductions courantes des voisins
    (fenetre du message) : une variation de ce bloc a cle d'identite constante
    doit rejouer la tentative (invariant 6). `None` (aucune fenetre) reste un
    marqueur distinct d'une fenetre sans voisin.
    """
    if window is None:
        return "neighbors:none"
    texts = translations or {}
    ordered_ids = [s.id for s in window.segments]
    failed_set = set(failed_ids)
    rendered: set[str] = set()
    material: list[list[str]] = []
    for seg_id in failed_ids:
        for neighbor_id in _neighbor_ids(seg_id, ordered_ids, failed_set, rendered):
            text = texts.get(neighbor_id, "")
            material.append([neighbor_id, prompt_fingerprint(text)])
    payload = json.dumps(material, ensure_ascii=False)
    return "neighbors:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _scene_block_fingerprint(scene: SceneAnalysis | None) -> str:
    """Empreinte du bloc scène **tel que rendu** dans le message (F-5).

    Même régime que `judge_key` (B-7) : le bloc réellement injecté entre dans la
    clé, jamais l'objet ni le texte brut. `None` (aucun bloc) et une scène vide
    (bloc nu `== ANALYSE DE SCÈNE ==`) **ne** sont **pas** équivalents ici — et
    ne rendent pas le même message : les empreintes diffèrent, comme il faut.
    Sans elle, une analyse de scène renouvelée (édition de `scene.md`, nouvelle
    révélation) laissait servir une tentative produite avec un autre bloc.
    """
    return prompt_fingerprint(scene_to_text(scene)) if scene is not None else "scene:none"


def _attempt_key(
    namespace: str,
    context: AssembledContext,
    failed_ids: list[str],
    issues: list[QaIssue],
    failures: list[DeterministicCheck],
    attempt: int,
    translator_model: str,
    segment_id: str | None = None,
    *,
    repair_prompt: str,
    scene: SceneAnalysis | None = None,
    goal: RepairGoal = "repair",
    window: Window | None = None,
    translations: dict[str, str] | None = None,
    term_constraints_by_segment: Mapping[str, Sequence[TermConstraint]] | None = None,
    strict: bool = False,
) -> str:
    """Clé d'idempotence d'une tentative guidée (réparation **ou** seconde chance).

    `namespace` sépare les deux mécanismes (`"repair"` / `"second_chance"`) :
    le même matériel de défauts traité par le traducteur puis par le modèle de
    seconde chance produit deux clés distinctes (et deux lignes `translations`).
    Avec `segment_id`, la clé devient une clé de ligne (par segment).
    L'empreinte de **contenu** du prompt de réparation (`repair_prompt`, fragment
    de contraintes développé inclus) entre dans la clé : une édition en place de
    `prompts/{version}/repair.md` re-joue la tentative (invariant 6, §6.1).
    F-5 : le `goal` (corriger vs reformuler) et le bloc scène rendu entrent dans
    le matériel — deux demandes différentes sont deux appels, jamais un rejeu.
    Le voisinage rendu (IDs + hash des traductions injectees) entre aussi dans
    le matériel : une retouche d'un voisin rejoue la tentative (invariant 6).
    Les décisions de terme (`term_constraints_by_segment`) et la marque de
    reprise `strict` entrent aussi : une contrainte exacte ou une reprise plus
    stricte n'est jamais servie par le cache d'une tentative antérieure.
    """
    parts = [
        namespace,
        context.context_hash,
        _issues_digest(failed_ids, issues, failures),
        str(attempt),
        translator_model,
        prompt_fingerprint(repair_prompt),
        f"msg:{ATTEMPT_MESSAGE_VERSION}",
        f"goal:{goal}",
        _scene_block_fingerprint(scene),
        _neighbor_fingerprint(window, failed_ids, translations),
    ]
    term_digest = _term_constraints_digest(term_constraints_by_segment, failed_ids)
    if term_digest:
        parts.append(term_digest)
    if strict:
        parts.append("strict:1")
    if segment_id is not None:
        parts.append(segment_id)
    return idempotency_key(*parts)


def repair_key(
    context: AssembledContext,
    failed_ids: list[str],
    issues: list[QaIssue],
    failures: list[DeterministicCheck],
    attempt: int,
    translator_model: str,
    *,
    repair_prompt: str,
    scene: SceneAnalysis | None = None,
    goal: RepairGoal = "repair",
    window: Window | None = None,
    translations: dict[str, str] | None = None,
    term_constraints_by_segment: Mapping[str, Sequence[TermConstraint]] | None = None,
    strict: bool = False,
) -> str:
    """Clé d'idempotence d'une ronde de réparation (appel LLM, par fenêtre).

    `failed_ids`, `issues` et `failures` sont le matériel **pré-réparation** de
    la ronde : la clé de ligne (`repair_row_key`) en dérive, plus l'ID du
    segment — jamais le QA post-réparation.
    """
    return _attempt_key(
        "repair", context, failed_ids, issues, failures, attempt, translator_model,
        repair_prompt=repair_prompt, scene=scene, goal=goal,
        window=window, translations=translations,
        term_constraints_by_segment=term_constraints_by_segment, strict=strict,
    )


def repair_row_key(
    context: AssembledContext,
    failed_ids: list[str],
    issues: list[QaIssue],
    failures: list[DeterministicCheck],
    attempt: int,
    translator_model: str,
    segment_id: str,
    *,
    repair_prompt: str,
    scene: SceneAnalysis | None = None,
    goal: RepairGoal = "repair",
    window: Window | None = None,
    translations: dict[str, str] | None = None,
    term_constraints_by_segment: Mapping[str, Sequence[TermConstraint]] | None = None,
    strict: bool = False,
) -> str:
    """Clé d'idempotence d'une ligne de réparation (par segment, UNIQUE en base).

    Matériel de la clé d'appel (`repair_key`) + `segment_id` : la ligne et
    l'appel partagent les mêmes entrées pré-réparation, un rejeu divergent
    persiste donc le texte issu de l'appel mis en cache.
    """
    return _attempt_key(
        "repair", context, failed_ids, issues, failures, attempt, translator_model, segment_id,
        repair_prompt=repair_prompt, scene=scene, goal=goal,
        window=window, translations=translations,
        term_constraints_by_segment=term_constraints_by_segment, strict=strict,
    )


def second_chance_key(
    context: AssembledContext,
    failed_ids: list[str],
    issues: list[QaIssue],
    failures: list[DeterministicCheck],
    attempt: int,
    translator_model: str,
    *,
    repair_prompt: str,
    scene: SceneAnalysis | None = None,
    goal: RepairGoal = "repair",
    window: Window | None = None,
    translations: dict[str, str] | None = None,
    term_constraints_by_segment: Mapping[str, Sequence[TermConstraint]] | None = None,
    strict: bool = False,
) -> str:
    """Clé d'idempotence de la tentative de seconde chance (appel LLM, par fenêtre).

    Comme `repair_key`, mais dans le namespace `second_chance` : le spec du rôle
    dédié (`second_chance_translator`) et l'index de tentative entrent dans la
    clé (invariant 6) — un même matériel de défauts re-traduit par le modèle de
    seconde chance est un **autre** appel, jamais un rejeu de la réparation.
    """
    return _attempt_key(
        "second_chance", context, failed_ids, issues, failures, attempt, translator_model,
        repair_prompt=repair_prompt, scene=scene, goal=goal,
        window=window, translations=translations,
        term_constraints_by_segment=term_constraints_by_segment, strict=strict,
    )


def second_chance_row_key(
    context: AssembledContext,
    failed_ids: list[str],
    issues: list[QaIssue],
    failures: list[DeterministicCheck],
    attempt: int,
    translator_model: str,
    segment_id: str,
    *,
    repair_prompt: str,
    scene: SceneAnalysis | None = None,
    goal: RepairGoal = "repair",
    window: Window | None = None,
    translations: dict[str, str] | None = None,
    term_constraints_by_segment: Mapping[str, Sequence[TermConstraint]] | None = None,
    strict: bool = False,
) -> str:
    """Clé d'idempotence d'une ligne de seconde chance (par segment, UNIQUE en base).

    Matériel de la clé d'appel (`second_chance_key`) + `segment_id` : la ligne
    porte le spec qui l'a réellement produite (invariant 9) et l'index de
    tentative (`attempt = max + 1`, `persist.next_attempt`).
    """
    return _attempt_key(
        "second_chance", context, failed_ids, issues, failures, attempt, translator_model, segment_id,
        repair_prompt=repair_prompt, scene=scene, goal=goal,
        window=window, translations=translations,
        term_constraints_by_segment=term_constraints_by_segment, strict=strict,
    )


def scene_risk_key(
    context: AssembledContext,
    failed_ids: list[str],
    issues: list[QaIssue],
    failures: list[DeterministicCheck],
    attempt: int,
    translator_model: str,
    *,
    repair_prompt: str,
    scene: SceneAnalysis | None = None,
    goal: RepairGoal = "repair",
    window: Window | None = None,
    translations: dict[str, str] | None = None,
    term_constraints_by_segment: Mapping[str, Sequence[TermConstraint]] | None = None,
    strict: bool = False,
) -> str:
    """Clé du **second appel ciblé** des segments à risque de la scène (F-9).

    `scene.risk_segments` est connu avant la passe de traduction mais après
    l'assemblage du contexte : le spec escaladé ne peut pas entrer dans le
    `context_hash` de la passe initiale. Le second appel est donc une tentative
    guidée distincte (namespace `scene_risk`, goal `reformulate`, matériel de
    défauts vide) — jamais un rejeu de la réparation QA.
    """
    return _attempt_key(
        "scene_risk", context, failed_ids, issues, failures, attempt, translator_model,
        repair_prompt=repair_prompt, scene=scene, goal=goal,
        window=window, translations=translations,
        term_constraints_by_segment=term_constraints_by_segment, strict=strict,
    )


def scene_risk_row_key(
    context: AssembledContext,
    failed_ids: list[str],
    issues: list[QaIssue],
    failures: list[DeterministicCheck],
    attempt: int,
    translator_model: str,
    segment_id: str,
    *,
    repair_prompt: str,
    scene: SceneAnalysis | None = None,
    goal: RepairGoal = "repair",
    window: Window | None = None,
    translations: dict[str, str] | None = None,
    term_constraints_by_segment: Mapping[str, Sequence[TermConstraint]] | None = None,
    strict: bool = False,
) -> str:
    """Clé de ligne du second appel ciblé (provenance du texte publié, F-9)."""
    return _attempt_key(
        "scene_risk", context, failed_ids, issues, failures, attempt, translator_model, segment_id,
        repair_prompt=repair_prompt, scene=scene, goal=goal,
        window=window, translations=translations,
        term_constraints_by_segment=term_constraints_by_segment, strict=strict,
    )


#: Construction des clés d'appel par namespace : `repair_window` passe par l'API
#: publique (`repair_key` / `second_chance_key` / `scene_risk_key`), jamais
#: `_attempt_key` directement — le contrat de clés épinglé par les tests est
#: celui exécuté en production. Un namespace inconnu est une erreur (jamais un
#: repli silencieux).
_ATTEMPT_KEY_BUILDERS: dict[str, Callable[..., str]] = {
    "repair": repair_key,
    "second_chance": second_chance_key,
    "scene_risk": scene_risk_key,
}


def attempt_key_for(
    key_namespace: str,
    context: AssembledContext,
    failed_ids: list[str],
    issues: list[QaIssue],
    failures: list[DeterministicCheck],
    attempt: int,
    translator_model: str,
    *,
    repair_prompt: str,
    scene: SceneAnalysis | None = None,
    goal: RepairGoal = "repair",
    window: Window | None = None,
    translations: dict[str, str] | None = None,
    term_constraints_by_segment: Mapping[str, Sequence[TermConstraint]] | None = None,
    strict: bool = False,
) -> str:
    """Clé d'appel d'une tentative guidée, déléguée au constructeur public du namespace."""
    builder = _ATTEMPT_KEY_BUILDERS.get(key_namespace)
    if builder is None:
        raise ValueError(f"namespace de clé inconnu : {key_namespace!r}")
    return builder(
        context, failed_ids, issues, failures, attempt, translator_model,
        repair_prompt=repair_prompt, scene=scene, goal=goal,
        window=window, translations=translations,
        term_constraints_by_segment=term_constraints_by_segment, strict=strict,
    )


def build_repair_messages(
    context: AssembledContext,
    window: Window,
    failed_ids: list[str],
    translations: dict[str, str],
    issues: list[QaIssue],
    failures: list[DeterministicCheck],
    repair_prompt: str,
    *,
    scene: SceneAnalysis | None = None,
    target_language: str = "fr",
    goal: RepairGoal = "repair",
    term_constraints_by_segment: Mapping[str, Sequence[TermConstraint]] | None = None,
    strict: bool = False,
) -> list[dict[str, str]]:
    """Messages de réparation ; la langue de sortie est déclarée (v4) et les
    segments suspects des contrôles déterministes sont nommés.

    Depuis `ATTEMPT_MESSAGE_VERSION` 2, le cadre est **celui de la passe de
    traduction** : préfixe stable (consignes, guide de style, noyau de bible),
    bloc d'arc, entités (décisions + matrice d'appel), continuité — puis les
    segments fautifs avec leurs **voisins directs** (source + traduction
    actuelle, « ne pas modifier »). Sans ce cadre, la réparation corrigeait le
    défaut signalé en cassant le style, la politesse ou la cohérence de registre
    qu'elle ne pouvait pas voir (constat étape 2, split test).

    `ATTEMPT_MESSAGE_VERSION` 3 (F-5) ajoute l'**analyse de scène** (le même
    bloc que la passe de traduction, après la continuité), étend le voisinage à
    **±2 segments** avec leur traduction courante, et ouvre `goal` :
    `repair` = « Corrige UNIQUEMENT les segments listés » ; `reformulate`
    (re-traduction ciblée W4) = « autre formulation, même fidélité » — la
    demande n'est pas la même, la clé d'idempotence ne l'est pas non plus.

    La v4 rend les **décisions exactes** des écarts de terme
    (`term_constraints_by_segment`) : forme source, forme cible et obligation
    de présence littérale. `strict=True` marque la reprise unique après une
    première réparation qui n'a pas inséré le terme décidé.

    La v5 (w008) ajoute `NO_ADDITION_RULE` à toute consigne de réparation
    (`goal="repair"`) : ne rien ajouter, ne rien omettre, ne pas insérer de
    clause/incise/explication, ne pas réordonner, conserver les frontières de
    phrase. La reprise stricte ne demande plus de reformuler « le reste de la
    phrase » — cette permission avait produit l'ajout signalé `critical`.
    """
    segment_by_id = {s.id: s for s in window.segments}
    failed_set = set(failed_ids)
    rendered_neighbors: set[str] = set()
    ordered_ids = [s.id for s in window.segments]
    issue_by_segment: dict[str, list[str]] = {}
    for issue in issues:
        if issue.segment_id in failed_set:
            issue_by_segment.setdefault(issue.segment_id, []).append(
                f"{issue.category.value}/{issue.severity.value} : {issue.description}"
            )
    failure_labels = [
        f"{c.name} (segments suspects : {', '.join(c.segment_ids)})" if c.segment_ids else c.name
        for c in failures
        if not c.passed
    ]
    target_name = get_profile(target_language).name
    constraints = term_constraints_by_segment or {}

    parts = [context.blocks[0], "", context.blocks[1], ""]
    parts.append(context.blocks[2])
    parts.append("")
    parts.append(context.blocks[3])
    parts.append("")
    if scene is not None:
        parts.append(scene_to_text(scene))
        parts.append("")
    if constraints:
        parts.append("== TERMES IMPOSÉS (décision de bible, forme cible exacte) ==")
        for seg_id in failed_ids:
            for constraint in constraints.get(seg_id, ()):
                parts.append(
                    f"[{seg_id}] {constraint.source_form} → « {constraint.target_form} »"
                )
        parts.append("")
    if goal == "repair":
        parts.append("== SEGMENTS À CORRIGER (voisins pour la cohérence, ne pas modifier) ==")
    else:
        parts.append("== SEGMENTS À REFORMULER (voisins pour la cohérence, ne pas modifier) ==")
    for seg_id in failed_ids:
        seg = segment_by_id.get(seg_id)
        if seg is None:
            continue
        for neighbor_id in _neighbor_ids(
            seg_id, ordered_ids, failed_set, rendered_neighbors
        ):
            neighbor = segment_by_id[neighbor_id]
            parts.append(
                f"[{neighbor_id}] voisin : {neighbor.source_text} "
                f"→ {translations.get(neighbor_id, '')}"
            )
        parts.append(f"[{seg_id}] source : {seg.source_text}")
        parts.append(f"[{seg_id}] traduction actuelle : {translations.get(seg_id, '')}")
        for desc in issue_by_segment.get(seg_id, []):
            parts.append(f"[{seg_id}] défaut : {desc}")
        for constraint in constraints.get(seg_id, ()):
            parts.append(
                f"[{seg_id}] terme imposé : {constraint.source_form} → "
                f"« {constraint.target_form} » (forme cible exacte obligatoire)"
            )
    if failure_labels:
        parts.append(f"Contrôles déterministes en échec : {', '.join(failure_labels)}")
    parts.append("")
    if goal == "repair":
        instruction = "Corrige UNIQUEMENT les segments listés."
    else:
        instruction = (
            "Reformule UNIQUEMENT les segments listés : autre formulation, même fidélité "
            "(mêmes informations, même style, même longueur)."
        )
    if constraints:
        instruction = (
            "Chaque traduction listée DOIT contenir littéralement la forme cible du "
            "terme imposé pour son segment (aucune variante, aucun synonyme). "
            + instruction
        )
        if strict:
            instruction = (
                "REPRISE STRICTE : la tentative précédente n'a pas inséré le terme imposé. "
                "Insère-le maintenant tel qu'écrit, sans reformuler le reste de la phrase : "
                "ne change que ce qui est strictement nécessaire pour l'insérer. "
                + instruction
            )
    if goal == "repair":
        instruction = instruction + " " + NO_ADDITION_RULE
    instruction = instruction + " Réponds UNIQUEMENT avec le JSON."
    parts.append(f"Langue de sortie : {target_name}.\n{instruction}")
    return [{"role": "system", "content": repair_prompt}, {"role": "user", "content": "\n".join(parts)}]


async def repair_window(
    gateway: LlmGateway,
    session: AsyncSession,
    context: AssembledContext,
    window: Window,
    failed_ids: list[str],
    translations: dict[str, str],
    issues: list[QaIssue],
    failures: list[DeterministicCheck],
    *,
    repair_prompt: str,
    prompt_version: str,
    translator_model: str,
    attempt: int,
    reasoning_effort: str | None = None,
    target_language: str = "fr",
    bible_version: int | None = None,
    role: str = "translator",
    key_namespace: str = "repair",
    scene: SceneAnalysis | None = None,
    goal: RepairGoal = "repair",
    call_context: CallContext | None = None,
    term_constraints_by_segment: Mapping[str, Sequence[TermConstraint]] | None = None,
    strict: bool = False,
) -> dict[str, str]:
    """Répare les segments fautifs ; retourne {segment_id: texte corrigé}.

    Tentative **guidée**, jamais une réécriture libre : les issues du juge et
    les checks déterministes ciblent les segments à retraduire. `attempt` : le
    numéro de tentative (rondes de réparation 1..`MAX_REPAIR_ATTEMPTS`, ou
    l'index `max + 1` de la seconde chance). `reasoning_effort` porte l'escalade
    d'effort (C2.2) : fenêtre difficile et/ou `scene.risk_segments` — déjà
    reflétée par `translator_model` (spec effectif) dans la clé.

    `role` / `key_namespace` réutilisent la même mécanique pour la seconde
    chance (`role=SECOND_CHANCE_ROLE`, `key_namespace="second_chance"`) : le
    rôle est journalisé tel quel dans `llm_calls` (invariant 9) et la clé
    d'idempotence reste dans son namespace (`second_chance_key`), avec le spec
    du rôle dédié et l'index de tentative (invariant 6).

    `scene` porte l'analyse de scène de la fenêtre (F-5) — le même bloc que la
    passe de traduction ; `goal="reformulate"` demande une **autre formulation à
    fidélité égale** (re-traduction ciblée W4) au lieu de corriger un défaut.
    """
    plan = CallPlan(
        role=role,
        messages=build_repair_messages(
            context,
            window,
            failed_ids,
            translations,
            issues,
            failures,
            repair_prompt,
            scene=scene,
            target_language=target_language,
            goal=goal,
            term_constraints_by_segment=term_constraints_by_segment,
            strict=strict,
        ),
        key=attempt_key_for(
            key_namespace, context, failed_ids, issues, failures, attempt, translator_model,
            repair_prompt=repair_prompt, scene=scene, goal=goal,
            window=window, translations=translations,
            term_constraints_by_segment=term_constraints_by_segment, strict=strict,
        ),
        reasoning_effort=reasoning_effort,
    )
    output, _call = await gateway.complete_resilient(
        session=session,
        plan=plan,
        schema=TranslationOutput,
        prompt_version=prompt_version,
        bible_version=bible_version,
        replays=[thinking_replay(plan)],
        call_context=call_context,
    )
    return {normalize_segment_id(item.id): item.target for item in output.translations}
