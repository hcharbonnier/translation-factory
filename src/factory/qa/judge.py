"""Juge MQM multi-pass (invariant 5, étage 2) : grille localisée + agrégation.

Le rôle `judge` est d'une famille de modèles différente du traducteur (biais
d'auto-préférence). Il localise les défauts sans traduire ni réécrire.

C2.1 : N passes indépendantes (défaut 3, mode renforcé 10) avec amorces
distinctes (angle d'inspection tournant), agrégées **sans perte** (B-4) :
clé de vote `(segment_id, category)` — **un vote par clé et par passe**, les
doublons d'une même passe ne votent qu'une fois ; la sévérité retenue est le
**max** des passes signalantes et la description celle de la première passe
qui signale ; **score médian** (confiance). Une issue survit si une majorité
stricte des passes la signale, ou — plancher de conservation — si elle est
`critical` et verra au moins `JUDGE_CONFIRM_FLOOR_DEFAULT` passe (2 en mode
renforcé) : conservée hors majorité, elle est marquée `needs_confirmation` et
la **passe de confirmation dédiée** tranche (confirme ou infirme, avec
citation) avant toute réparation. `minor`/`cosmetic` à minorité tombent
toujours. Une sévérité `critical`/`major` portée par une **minorité de
passes** est elle aussi marquée pour la confirmation, même sur une clé
majoritaire (§9 : « confirmation limitée aux critical/major à minorité de
passes »).

B-7 : le juge reçoit le contexte étendu — **arc** (`blocks[1]`), **continuité**
(`blocks[3]`) et analyse de scène **compacte** (locuteurs du lot, registre) —
les éléments variables que le traducteur voyait déjà et sans lesquels le juge
ne pouvait noter la cohérence d'ensemble qu'avec la fenêtre sous les yeux.

Idempotent : une clé par passe (`context_hash` + empreinte de la traduction +
modèle juge + index de passe + **nombre total de passes** + **empreinte de la
table d'amorces** + **empreinte de contenu du prompt** + **version du format
des messages** + **empreinte du bloc scène compacte**). Les messages portent
« (passe i/N) » et l'amorce de la passe : changer le décompte de passes ou
éditer les amorces ou le format des messages change le prompt → change la clé
(invariant 6, plus de rejeu en cache sous un autre prompt). L'empreinte de
contenu du prompt rend l'édition en place de `prompts/{version}/judge.md`
exactement aussi visible qu'un changement de version (§6.1 du plan qualité).
Modèles épinglés dans la provenance : chaque passe porte le spec effectif du
juge (`JudgePass.judge_model`), persisté avec le résultat — la dérive de version
fournisseur d'un nom de modèle reste traçable (invariant 9).

Amorces : au moins une par passe du mode renforcé (`JUDGE_PASSES_REINFORCED`),
sans modulo redondant (des passes jumelles gonfleraient la majorité). Le
décompte de passes est défini une seule fois — `qa.judge` — et importé par
`config.Settings` (source unique).

Garde-fou anti-boucle : la sortie d'une passe est bornée
(`sanitize_judge_result`) — une génération dégénérée qui répète la même issue
des dizaines de fois est un artefact, pas un signal ; sans ce garde-fou, une
sortie tronquée est « salvage » par l'adaptateur et produit un **verdict
faux** silencieusement accepté.
"""

from __future__ import annotations

import hashlib
import json
import statistics
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.context.assembler import AssembledContext, slice_context
from factory.languages import get_profile
from factory.llm.client import (
    CallContext,
    LlmGateway,
    LlmResponseError,
    LlmSchemaError,
    LlmTruncatedError,
    find_llm_call,
    find_llm_call_errors,
    idempotency_key,
    prompt_fingerprint,
)
from factory.llm.parallel import DEFAULT_PHASE_CONCURRENCY, fan_out, unit_limit, unit_session
from factory.llm.roles import ModelWindowLimits, RoleConfig, positive_int, without_thinking
from factory.models.qa import ConfirmationResult, JudgeResult, QaCategory, QaIssue, QaSeverity
from factory.models.translation import SceneAnalysis, Speaker

JUDGE_PROMPT_FILE = "judge.md"
JUDGE_CONFIRM_PROMPT_FILE = "judge_confirm.md"
# Source unique des décomptes de passes (importés par `config.Settings`).
JUDGE_PASSES_DEFAULT = 3
JUDGE_PASSES_REINFORCED = 10

#: Version du **format des messages** du juge (`build_judge_messages`).
#:
#: B-7 : le juge reçoit le contexte étendu — bloc d'arc (`blocks[1]`), bloc de
#: continuité (`blocks[3]`) et analyse de scène **compacte** (locuteurs du lot,
#: registre). Ces contenus sont couverts par le `context_hash` (arc, continuité :
#: refs + versions + lignes verbatim hachées) ou par l'empreinte dédiée de la
#: scène, mais la **structure** du message relève du code : cette version entre
#: dans `judge_key` pour qu'un verdict mis en cache par l'ancien format ne soit
#: jamais rejoué par le nouveau (invariant 6).
#:
#: - `1` = format historique : guide de style, résumés, entités, fenêtre,
#:   traduction candidate ;
#: - `2` = B-7 : + arc, continuité, analyse de scène compacte.
JUDGE_MESSAGE_VERSION = 2

#: Plancher de conservation (B-4) : un `critical` vu par au moins une passe
#: (deux en mode renforcé, où une passe isolée est trop bruyante) survit à la
#: minorité, marqué `needs_confirmation` — la passe de confirmation dédiée
#: tranche avant réparation. Au-delà du mode par défaut, le plancher monte.
JUDGE_CONFIRM_FLOOR_DEFAULT = 1
JUDGE_CONFIRM_FLOOR_REINFORCED = 2

# Amorces distinctes par passe : angle d'inspection tournant (déterministe).
# L'index de passe entre dans les messages et dans la clé — chaque passe est une
# évaluation indépendante, reproductible, proprement mise en cache. Une amorce
# par passe du mode renforcé au minimum : `judge_window` refuse un `passes`
# supérieur au nombre d'amorces plutôt que de recycler un angle. B-4 : les
# 3 premières amorces (mode par défaut) couvrent exactitude+complétude,
# terminologie+noms, résidus+fluidité — les résidus de source ne sont plus
# jamais relégués en fin de table (constat A5).
_JUDGE_SEEDS = (
    "Angle d'abord l'exactitude du sens et la complétude (omissions, ajouts, contresens, "
    "segments tronqués, phrases abandonnées), puis les autres axes.",
    "Angle d'abord la terminologie et la cohérence des noms propres (respect strict des "
    "décisions de la bible, titres, noms), puis les autres axes.",
    "Angle d'abord les résidus de la langue source et la fluidité en langue cible "
    "(mots non traduits, faux amis, lisibilité), puis les autres axes.",
    "Angle d'abord le style et le registre (voix, ton, dialogues), puis les autres axes.",
    "Angle d'abord la cohérence inter-segments (enchaînements, chronologie), puis les autres axes.",
    "Angle d'abord la ponctuation et la typographie des dialogues, puis les autres axes.",
    "Angle d'abord les marques de politesse et d'adresse, puis les autres axes.",
    "Angle d'abord les nombres, unités et références culturelles, puis les autres axes.",
    "Angle d'abord la structure des phrases (calques syntaxiques de la source), puis les autres axes.",
    "Angle d'abord les conventions locales (dates, formats, unités) et l'adéquation au public "
    "cible (registre de lecture attendu), puis les autres axes.",
)

#: Plafond de passes = amorces **distinctes** : `judge_window` refuse d'aller
#: au-delà (jamais deux passes jumelles). Source unique des bornes acceptées
#: par `config.Settings` et le registre `SETTING_SCHEMAS` — deux bornes
#: divergentes laisseraient poser une valeur que l'exécution refuserait.
JUDGE_PASSES_MAX = len(_JUDGE_SEEDS)


def load_judge_prompt(prompts_dir: str | Path, version: str) -> str:
    path = Path(prompts_dir) / version / JUDGE_PROMPT_FILE
    return path.read_text(encoding="utf-8")


def load_judge_confirm_prompt(prompts_dir: str | Path, version: str) -> str | None:
    """Prompt de confirmation (B-4) depuis `prompts/{version}/judge_confirm.md` (None si absent).

    Patron `load_namer_prompt` : les versions antérieures à l'introduction du
    fichier n'ont pas de confirmation dédiée — les défauts conservés hors
    majorité sont alors gardés sans arbitrage (jamais écartés par défaut).
    """
    path = Path(prompts_dir) / version / JUDGE_CONFIRM_PROMPT_FILE
    if not path.is_file():
        return None
    return path.read_text(encoding="utf-8")


def _translations_digest(translations: dict[str, str]) -> str:
    payload = json.dumps(sorted(translations.items()), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _seeds_digest() -> str:
    """Empreinte de la table d'amorces : toute édition des angles re-juge."""
    payload = json.dumps(_JUDGE_SEEDS, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def judge_key(
    context: AssembledContext,
    translations: dict[str, str],
    judge_model: str,
    pass_index: int = 0,
    *,
    passes: int = 1,
    batching_key: str | None = None,
    judge_prompt: str,
    scene: SceneAnalysis | None = None,
) -> str:
    """Clé d'idempotence d'une passe de juge.

    `context_hash` + empreinte de la traduction + spec effectif du juge + index
    de passe (C2.1 : une clé par passe) + nombre total de passes + empreinte de
    la table d'amorces + **empreinte de contenu du prompt** (`judge_prompt`) +
    **version du format des messages** (`JUDGE_MESSAGE_VERSION`, B-7) +
    **empreinte du bloc scène compacte** (B-7 : le bloc réellement rendu pour
    les segments du contexte, jamais l'objet ni le texte brut ; `None` et une
    scène vide donnent la même empreinte, comme elles donnent le même message).
    Le spec du juge entre dans la clé : changer de modèle ou de réglage de
    raisonnement re-juge (invariant 6) ; changer `passes`, les amorces, le
    format des messages ou la scène aussi, puisque tout cela figure dans le
    prompt ; éditer `prompts/{version}/judge.md` en place re-juge pareillement
    (l'empreinte de contenu, pas le seul nom de version — §6.1 du plan
    qualité).
    Le fenêtrage dynamique ajoute l'empreinte versionnée du plan et du lot ; le
    mode fixe n'ajoute rien.
    """
    scene_block = judge_scene_block(scene, context.window.segment_ids) if scene is not None else ""
    parts = [
        "judge",
        context.context_hash,
        _translations_digest(translations),
        judge_model,
        str(pass_index),
        str(passes),
        _seeds_digest(),
        prompt_fingerprint(judge_prompt),
        str(JUDGE_MESSAGE_VERSION),
        prompt_fingerprint(scene_block) if scene_block else "scene:none",
    ]
    if batching_key is not None:
        parts.append(batching_key)
    return idempotency_key(*parts)


def _speaker_line(speaker: Speaker) -> str:
    target = f" → {speaker.addressed_to}" if speaker.addressed_to else ""
    return f"  [{speaker.segment_id}] {speaker.entity}{target} ({speaker.politeness})"


def judge_scene_block(scene: SceneAnalysis, segment_ids: Sequence[str]) -> str:
    """Analyse de scène **compacte** pour le juge (B-7) : registre, locuteurs.

    Le traducteur reçoit l'analyse entière (`scene_to_text` : implicites,
    références, segments à risque) ; le juge n'en a besoin qu'au fil des axes
    MQM qu'il note : le **registre** (axe `style` — la grille de `judge.md`
    renvoie déjà à « la scène » pour les marques d'adresse) et les
    **locuteurs** du lot. Restreinte aux segments demandés — le lot de
    `judge_window` — dans l'ordre du schéma (déterministe) : rien à dire sur
    ces segments → bloc vide → section omise, message inchangé par une scène
    muette.
    """
    lines: list[str] = ["== ANALYSE DE SCÈNE (compacte) =="]
    if scene.register_info:
        lines.append(f"Registre : {scene.register_info}")
    wanted = set(segment_ids)
    speakers = [s for s in scene.speakers if s.segment_id in wanted]
    if speakers:
        lines.append("Locuteurs :")
        lines.extend(_speaker_line(s) for s in speakers)
    if len(lines) == 1:
        return ""
    return "\n".join(lines)


def judge_confirm_key(
    segment_id: str,
    category: QaCategory | str,
    prompt_version: str,
    judge_model: str,
    *,
    confirm_prompt: str,
    user_message: str,
) -> str:
    """Clé d'idempotence de la passe de confirmation (B-4).

    Porte `(segment_id, category, version de prompt, modèle)` et l'empreinte de
    **contenu** du prompt de confirmation effectif (template + défaut + textes
    du segment réellement envoyés — §6.1 du plan qualité, `prompt_fingerprint`,
    digest **jamais le texte brut**) : éditer `judge_confirm.md` en place, ou
    re-vérifier un défaut sur une traduction réparée, re-confirme ; la
    reformulation du défaut ou le texte du segment ne pénètre jamais la clé
    qu'en digest.
    """
    return idempotency_key(
        "judge_confirm",
        segment_id,
        str(category),
        prompt_version,
        judge_model,
        prompt_fingerprint(confirm_prompt, user_message),
    )


def build_judge_messages(
    context: AssembledContext,
    translations: dict[str, str],
    judge_prompt: str,
    *,
    pass_index: int = 0,
    passes: int = 1,
    target_language: str = "fr",
    scene: SceneAnalysis | None = None,
) -> list[dict[str, str]]:
    """Messages du juge pour une passe ; la langue de sortie est déclarée (v3).

    Le juge reçoit le **guide de style** : il note l'axe `style` de la grille
    MQM (« registre inadapté, voix incohérente, ton décalé ») et ne peut
    constater un écart de registre que par rapport à un référentiel — sans lui,
    cet axe n'était pas évaluable. Il reçoit aussi le **résumé de l'œuvre**
    (quand la bible en porte un) : sans la diégèse globale, il ne peut noter la
    cohérence d'un segment qu'avec la fenêtre sous les yeux. Série littéraire :
    le **résumé de l'œuvre précédente** lui parvient de même, pour noter la
    cohérence de suite (continuité du lexique et de la diégèse d'un tome à
    l'autre).

    B-7 — contexte étendu : **arc** (`blocks[1]`), **continuité** (`blocks[3]`)
    et **scène compacte** (locuteurs du lot, registre) rejoignent la tête des
    messages, avant la fenêtre et la traduction candidate ; la scène reste
    « muette » (bloc omis) si l'analyse n'a rien à dire sur les segments du
    contexte. `slice_context` garde ces blocs en tête de chaque lot, dans le
    même ordre que les blocs variables du traducteur ; sans eux, le juge ne
    pouvait pas constater de rupture dans l'enchaînement du récit ni relire
    les marques d'adresse contre la scène qui les porte.
    """
    arc_block = context.blocks[1]
    continuity_block = context.blocks[3]
    window_block = context.blocks[4]
    entities_block = context.blocks[2]
    style_block = context.style_guide
    head_blocks = [style_block]
    # Conventions d'unites de l'oeuvre : une conversion exigee par la politique
    # ne doit jamais etre signalee comme une erreur d'exactitude. Le bloc est
    # vide (donc absent) quand la politique de mesures est par defaut.
    if context.measurement_block:
        head_blocks.append(context.measurement_block)
    if context.prior_work_summary:
        head_blocks.append(f"== SÉRIE (ŒUVRE PRÉCÉDENTE) ==\n{context.prior_work_summary}")
    if context.work_summary:
        head_blocks.append(f"== RÉSUMÉ DE L'ŒUVRE ==\n{context.work_summary}")
    head_blocks.append(arc_block)
    head_blocks.append(entities_block)
    head_blocks.append(continuity_block)
    if scene is not None:
        scene_block = judge_scene_block(scene, context.window.segment_ids)
        if scene_block:
            head_blocks.append(scene_block)
    head_blocks.append(window_block)
    target_name = get_profile(target_language).name
    translations_block = "\n".join(f"[{seg_id}] {fr}" for seg_id, fr in translations.items())
    amorce = _JUDGE_SEEDS[pass_index % len(_JUDGE_SEEDS)]
    user = (
        "\n\n".join(head_blocks) + "\n\n"
        f"== TRADUCTION CANDIDATE ==\n{translations_block}\n\n"
        f"{amorce} (passe {pass_index + 1}/{passes})\n\n"
        f"Langue de sortie : {target_name}.\n\n"
        "Évalue la traduction candidate avec la grille MQM et réponds en JSON."
    )
    return [{"role": "system", "content": judge_prompt}, {"role": "user", "content": user}]


def build_confirmation_messages(
    context: AssembledContext,
    translations: dict[str, str],
    issue: QaIssue,
    confirm_prompt: str,
) -> list[dict[str, str]] | None:
    """Messages de la passe de confirmation (B-4) pour un défaut précis.

    Montre la source et la traduction candidate du segment, puis le défaut
    allégué (catégorie, sévérité, description, extrait) : le juge confirme ou
    infirme, avec citation. `None` si le `segment_id` n'appartient pas à la
    fenêtre (ID inventé, consigne du prompt violée) — le défaut est alors
    conservé sans arbitrage, jamais écarté par défaut.
    """
    segment = next((s for s in context.window.segments if s.id == issue.segment_id), None)
    if segment is None:
        return None
    translation = translations.get(issue.segment_id, "")
    quote_block = f"extrait cité : {issue.quote}\n" if issue.quote else ""
    body = (
        f"== SEGMENT ==\n[{issue.segment_id}] {segment.source_text}\n\n"
        f"== TRADUCTION CANDIDATE ==\n[{issue.segment_id}] {translation}\n\n"
        "== DÉFAUT SIGNALÉ ==\n"
        f"catégorie : {issue.category}\n"
        f"sévérité : {issue.severity}\n"
        f"description : {issue.description}\n"
        f"{quote_block}\n"
        "Vérifie ce défaut précis : confirme ou infirme avec citation."
    )
    # La confirmation doit voir les memes conventions d'unites que le juge
    # principal ; le bloc entre dans le message donc dans la cle (fingerprint).
    user = (
        f"{context.measurement_block}\n\n{body}" if context.measurement_block else body
    )
    return [{"role": "system", "content": confirm_prompt}, {"role": "user", "content": user}]


#: Rang de sévérité pour le **max** des passes signalantes (B-4) — jamais le
#: poids MQM (qui vit dans `qa.routing`) : ici on ne compare que des niveaux.
_SEVERITY_RANK: dict[QaSeverity, int] = {
    QaSeverity.COSMETIC: 0,
    QaSeverity.MINOR: 1,
    QaSeverity.MAJOR: 2,
    QaSeverity.CRITICAL: 3,
}


def _majority_severity(
    severity_votes: dict[QaSeverity, int], majority: float
) -> QaSeverity | None:
    """Sévérité la plus haute soutenue par une **majorité** de passes (cumulée).

    Un défaut noté `critical` par une passe et `minor` par deux autres reste
    un défaut `minor` aux yeux de la majorité : c'est le repli appliqué si la
    confirmation infirme l'escalade (« agrégation sans perte »). `None` si
    aucune sévérité n'atteint la majorité — la survie est celle du plancher
    seul, l'infirmation écarte alors le défaut.
    """
    cumulative = 0
    for level in (
        QaSeverity.CRITICAL,
        QaSeverity.MAJOR,
        QaSeverity.MINOR,
        QaSeverity.COSMETIC,
    ):
        cumulative += severity_votes.get(level, 0)
        if cumulative > majority:
            return level
    return None


def _confirmation_floor(passes: int) -> int:
    """Plancher de votes conservant un `critical` hors majorité (B-4)."""
    return JUDGE_CONFIRM_FLOOR_DEFAULT if passes <= JUDGE_PASSES_DEFAULT else JUDGE_CONFIRM_FLOOR_REINFORCED


def aggregate_judge_results(results: Sequence[JudgeResult]) -> JudgeResult:
    """Agrège N jugements indépendants (C2.1) sans perte (B-4) : vote + max.

    La clé de vote est `(segment_id, category)` — **sans la sévérité** : un
    défaut que deux passes notent différemment (`major` puis `critical`) vote
    une seule fois par passe, pour la même clé, et la sévérité retenue est le
    **max** des passes signalantes (un défaut grave jamais « dilué » par une
    passe indulgente). Chaque passe ne vote qu'une fois par clé : une passe qui
    émet la même issue en double ne pèse pas plus qu'une passe qui la signale
    une fois. La description retenue est celle de la première passe signante
    (déterministe).

    Survie : une **majorité stricte** des passes, ou — plancher de conservation
    (Q5) — un `critical` vu par au moins `_confirmation_floor(n)` passes, qui
    survit marqué `needs_confirmation` pour la passe de confirmation dédiée
    (jamais réparé sans arbitrage). `minor`/`cosmetic` à minorité tombent. La
    confiance agrégée est la médiane des confiances ; `notes` conserve les
    notes uniques des passes, dans l'ordre.

    Arbitrage (revue locale) : une sévérité retenue `critical`/`major` portée
    par une **minorité de passes** (la clé survit à la majorité, mais le
    niveau maximal ne l'est pas — ex. deux `minor` et un `critical`) est
    marquée `needs_confirmation` même sur une clé majoritaire : un seul juge
    bruyant ne fait jamais réécrire du texte de son seul avis (§9 :
    « confirmation limitée aux critical/major à minorité de passes »).
    """
    if not results:
        return JudgeResult()
    votes: dict[tuple[str, QaCategory], int] = {}
    severity_votes: dict[tuple[str, QaCategory], dict[QaSeverity, int]] = {}
    first: dict[tuple[str, QaCategory], QaIssue] = {}
    severity: dict[tuple[str, QaCategory], QaSeverity] = {}
    order: list[tuple[str, QaCategory]] = []
    for res in results:
        pass_rating: dict[tuple[str, QaCategory], QaSeverity] = {}
        for issue in res.issues:
            key = (issue.segment_id, issue.category)
            if key not in votes:
                votes[key] = 0
                severity_votes[key] = {}
                first[key] = issue
                severity[key] = issue.severity
                order.append(key)
            elif _SEVERITY_RANK[issue.severity] > _SEVERITY_RANK[severity[key]]:
                severity[key] = issue.severity
            if (
                key not in pass_rating
                or _SEVERITY_RANK[issue.severity] > _SEVERITY_RANK[pass_rating[key]]
            ):
                pass_rating[key] = issue.severity
        for key, rated in pass_rating.items():
            votes[key] += 1
            severity_votes[key][rated] = severity_votes[key].get(rated, 0) + 1
    majority = len(results) / 2
    floor = _confirmation_floor(len(results))
    kept: list[QaIssue] = []
    for key in order:
        survived = votes[key] > majority or (
            severity[key] == QaSeverity.CRITICAL and votes[key] >= floor
        )
        if not survived:
            continue
        update: dict[str, Any] = {"severity": severity[key]}
        if (
            severity[key] in (QaSeverity.CRITICAL, QaSeverity.MAJOR)
            and severity_votes[key].get(severity[key], 0) <= majority
        ):
            update["needs_confirmation"] = True
        fallback = _majority_severity(severity_votes[key], majority)
        if fallback is not None and fallback != severity[key]:
            update["fallback_severity"] = fallback
        kept.append(first[key].model_copy(update=update))
    notes = "; ".join(dict.fromkeys(r.notes for r in results if r.notes))
    return JudgeResult(
        issues=kept,
        confidence=float(statistics.median(r.confidence for r in results)),
        notes=notes or None,
    )


def merge_judge_results(results: Sequence[JudgeResult]) -> JudgeResult:
    """Fusionne les résultats (déjà agrégés) de chaque lot d'une fenêtre lotie.

    Chaque lot a été jugé indépendamment (mêmes amorces, même majorité) et
    agrégé pour lui-même par `aggregate_judge_results` : ici on **concatène**
    les issues survivantes (dédoublonnées par clé de vote `(segment_id,
    category)` — un segment n'appartient qu'à un lot, mais on reste prudent ;
    la sévérité retenue reste le max) et on recombine la confiance (médiane des
    confiances de lot) et les notes, dans l'ordre des lots. Une fenêtre d'un
    seul lot donne donc un résultat identique à l'agrégation historique.
    """
    if not results:
        return JudgeResult()
    seen: dict[tuple[str, QaCategory], int] = {}
    issues: list[QaIssue] = []
    for res in results:
        for issue in res.issues:
            key = (issue.segment_id, issue.category)
            if key in seen:
                previous = issues[seen[key]]
                if _SEVERITY_RANK[issue.severity] > _SEVERITY_RANK[previous.severity]:
                    issues[seen[key]] = previous.model_copy(update={"severity": issue.severity})
                continue
            seen[key] = len(issues)
            issues.append(issue)
    notes = "; ".join(dict.fromkeys(r.notes for r in results if r.notes))
    return JudgeResult(
        issues=issues,
        confidence=float(statistics.median(r.confidence for r in results)),
        notes=notes or None,
    )


#: Garde-fou anti-boucle sur la sortie d'une passe de juge (invariant 5).
#:
#: Une passe qui répète la même issue des dizaines de fois est un artefact de
#: génération, pas un signal de QA : mesuré sur le rôle `judge`, une génération
#: dégénérée émet le même bloc JSON en boucle jusqu'à saturer le contexte du
#: backend. Sans garde-fou, la sortie tronquée est « salvage » par
#: `adapter.extract_json` et le pipeline accepte un **verdict faux** (0 défaut,
#: confiance 1.0) — plus coûteux qu'un plantage, car invisible.
#:
#: La déduplication est sans perte pour l'agrégation : la clé de vote est
#: `(segment_id, category)` et une répétition dans une passe ne compte déjà
#: qu'un vote (`aggregate_judge_results`) — la sévérité du doublon la plus
#: grave est conservée (max), jamais écrasée par la première occurrence.
MAX_ISSUES_PER_PASS = 200


def sanitize_judge_result(result: JudgeResult) -> tuple[JudgeResult, int]:
    """Borne la sortie d'une passe de juge (garde-fou anti-boucle).

    Dédoublonne les issues par clé de vote `(segment_id, category)` — la
    première description est conservée, comme le fait l'agrégation, et la
    sévérité retenue est le **max** des doublons (harmonisation B-4 : la clé
    de vote n'a plus de sévérité, un écrasement perdrait un signal `critical`)
    — puis plafonne le nombre d'issues. Retourne `(résultat borné, issues
    retirées)` ; un nombre retiré > 0 signale une passe dégénérée.
    """
    seen: dict[tuple[str, QaCategory], int] = {}
    kept: list[QaIssue] = []
    for issue in result.issues:
        key = (issue.segment_id, issue.category)
        if key in seen:
            previous = kept[seen[key]]
            if _SEVERITY_RANK[issue.severity] > _SEVERITY_RANK[previous.severity]:
                kept[seen[key]] = previous.model_copy(update={"severity": issue.severity})
            continue
        if len(kept) >= MAX_ISSUES_PER_PASS:
            continue
        seen[key] = len(kept)
        kept.append(issue)
    dropped = len(result.issues) - len(kept)
    if dropped == 0:
        return result, 0
    return result.model_copy(update={"issues": kept}), dropped


@dataclass(frozen=True)
class JudgePass:
    """Provenance d'une passe de juge : spec épinglé, clé, confiance, issues."""

    index: int
    judge_model: str
    idempotency_key: str
    confidence: float
    issue_count: int
    #: Issues retirées par le garde-fou anti-boucle (> 0 = passe dégénérée).
    dropped_issues: int = 0
    #: Index du lot de segments jugé (0 = fenêtre entière, sans lotissement).
    batch_index: int = 0
    #: Composition effective du lot, y compris après une division sur troncature.
    segment_ids: tuple[str, ...] = ()
    #: Provenance du fenêtrage dynamique ; absents en mode fixe historique.
    batching_version: int | None = None
    batching_key: str | None = None
    #: Clés d'issues **de cette passe** `(segment_id, category, severity)` (V-8a) :
    #: triées, dédupliquées, **sans description** (volume borné). `None` = ligne
    #: écrite avant V-8a (inconnu) ; `()` = la passe n'a signalé aucun défaut.
    #: Trace de provenance des votes par passe (B-4 : `needs_confirmation` se
    #: décide sur les votes de niveau) et matière de la sonde `judge_agreement`.
    issue_keys: tuple[tuple[str, str, str], ...] | None = None
    #: Code borné d'indisponibilité **de la passe** (`empty`), ou `None` pour une
    #: passe exploitable. Une passe sans issue et de confiance 0.0 est un échec
    #: de génération, pas un verdict propre : elle ne vote pas et ne tire pas la
    #: confiance agrégée vers le bas (jamais de score fabriqué). `None` est omis
    #: de `to_dict` pour ne pas changer la provenance des lignes antérieures.
    unavailable: str | None = None

    def to_dict(self) -> dict[str, object]:
        data = asdict(self)
        data["segment_ids"] = list(self.segment_ids)
        if self.batching_key is None:
            data.pop("batching_version", None)
            data.pop("batching_key", None)
        if self.issue_keys is None:
            data.pop("issue_keys", None)
        else:
            data["issue_keys"] = [list(key) for key in self.issue_keys]
        if self.unavailable is None:
            data.pop("unavailable", None)
        return data


#: Code borné d'une passe **vide** (aucune issue, confiance 0.0) : le modèle
#: n'a pas répondu, ce n'est pas un « zéro défaut » confiant. Un tel résultat
#: est écarté de l'agrégation ; si toutes les passes d'un lot sont vides, le
#: lot est déclaré indisponible (`JudgeUnavailableError`) sans score inventé.
EMPTY_PASS_REASON = "empty"


def unavailable_reason(result: JudgeResult) -> str | None:
    """Code borné d'indisponibilité d'une passe de juge, ou `None`.

    Test **structurel** et agnostique à la langue : une passe qui ne signale
    aucune issue *et* déclare `confidence == 0.0` est un échec de génération
    (sortie vide acceptée par le schéma), jamais un verdict propre. Une passe
    vide de confiance positive reste un « aucun défaut » légitime.
    """
    if not result.issues and result.confidence <= 0.0:
        return EMPTY_PASS_REASON
    return None


def pass_issue_keys(issues: Sequence[QaIssue]) -> tuple[tuple[str, str, str], ...]:
    """Clés `(segment_id, category, severity)` d'une passe, triées et dédupliquées."""
    return tuple(
        sorted({(i.segment_id, i.category.value, i.severity.value) for i in issues})
    )


#: Sévérités « défaut `major+` » pour le désaccord inter-passes (B-6).
_MAJOR_PLUS: frozenset[str] = frozenset(
    {QaSeverity.MAJOR.value, QaSeverity.CRITICAL.value}
)

#: Seuil de désaccord inter-passes déclenchant le re-juge renforcé (B-6),
#: **fixé avant mesure le 29/10/2026** (plan §6.3) : un verdict `flagged` dont
#: au moins cette fraction de passes est en désaccord sur la présence d'un
#: défaut `major+` n'est publié qu'après re-juge en mode renforcé. Avec
#: `JUDGE_PASSES_DEFAULT = 3`, toute clé `major+` non unanime (dissidence 1/3)
#: l'atteint — une seule passe sur trois est déjà un signal instable. Source
#: unique du défaut : `config.Settings.judge_disagreement_rejudge`.
JUDGE_DISAGREEMENT_REJUDGE_DEFAULT = 1.0 / 3.0


def interpass_disagreement(passes: Sequence[JudgePass]) -> float:
    """Fraction maximale de passes en désaccord sur la présence d'un défaut `major+` (B-6).

    Pour chaque clé `(segment_id, category)` signalée `major+` par au moins une
    passe, la dissidence est `min(v, n − v) / n` où `v` = passes **du même lot**
    ayant signalé la clé à `major+` et `n` = passes du lot — un segment
    n'appartient qu'à un lot, les passes des autres lots ne peuvent ni voir ni
    ignorer la clé (même règle de majorité que `aggregate_judge_results`). La
    fenêtre rend le **max** des clés, `0.0` sans clé `major+` (absence unanime).
    Matière première : `JudgePass.issue_keys` (V-8a) — jamais la confiance
    auto-déclarée (H9 non tranchée). Un lot dont une passe est antérieure à
    V-8a (`issue_keys is None`) rend `0.0` pour ce lot : désaccord non
    calculable, jamais supposé. Une passe **indisponible** (`unavailable`) ne
    vote ni pour ni contre un défaut : elle est exclue du lot pour ce calcul,
    comme elle l'est de l'agrégation.
    """
    by_batch: dict[int, list[JudgePass]] = {}
    for p in passes:
        if p.unavailable is not None:
            continue
        by_batch.setdefault(p.batch_index, []).append(p)
    worst = 0.0
    for batch_passes in by_batch.values():
        n = len(batch_passes)
        if n < 2 or any(p.issue_keys is None for p in batch_passes):
            continue
        votes: dict[tuple[str, str], int] = {}
        for p in batch_passes:
            assert p.issue_keys is not None
            seen: set[tuple[str, str]] = set()
            for seg_id, category, severity in p.issue_keys:
                if severity in _MAJOR_PLUS and (seg_id, category) not in seen:
                    seen.add((seg_id, category))
                    votes[(seg_id, category)] = votes.get((seg_id, category), 0) + 1
        for v in votes.values():
            worst = max(worst, min(v, n - v) / n)
    return worst


@dataclass(frozen=True)
class JudgeOutcome:
    """Résultat agrégé + provenance des passes (invariant 9)."""

    result: JudgeResult
    passes: list[JudgePass]


#: Taille fixe historique, encore disponible pour les appels explicites et les
#: tests de compatibilité. Le chemin par défaut utilise `plan_judge_batches`.
JUDGE_BATCH_SIZE = 25

#: Version du plan dynamique : tout changement d'estimation ou de borne doit la
#: faire avancer, car elle entre dans les clés et la provenance des passes.
JUDGE_WINDOWING_VERSION = 1

#: Les estimations sont volontairement conservatrices. Deux octets UTF-8 par
#: token surestiment le latin courant et couvrent mieux le CJK qu'un ratio en
#: caractères ; la marge de 20 % absorbe les différences de tokenizer.
JUDGE_UTF8_BYTES_PER_TOKEN = 2
JUDGE_CONTEXT_SAFETY_RATIO = 0.8
JUDGE_OUTPUT_SAFETY_RATIO = 0.8
JUDGE_STRUCTURED_REQUEST_TOKENS = 1024

#: Défauts quand le modèle ne publie rien : ils reproduisent à peu près la
#: taille historique de 25 segments au lieu de supposer une capacité infinie.
JUDGE_DEFAULT_CONTEXT_WINDOW = 32_768
JUDGE_DEFAULT_OUTPUT_CAP = 16_384

#: Bornes qualité, indépendantes des maxima matériels : une fenêtre annoncée
#: n'est pas une fenêtre effectivement bien exploitée par le modèle. La charge
#: variable correspond au source + candidat, hors bible/guide/résumés.
JUDGE_QUALITY_INPUT_TOKENS = 12_000
JUDGE_QUALITY_OUTPUT_CAP = 32_768

#: Mesure F11 : 88 segments ont produit jusqu'à 39 000 tokens et 645 issues.
#: 512 tokens/segment arrondit cette observation à la hausse ; le socle couvre
#: confiance, notes et enveloppe JSON. Le repli par division reste nécessaire :
#: aucune estimation ne borne mathématiquement la verbosité d'un modèle.
JUDGE_OUTPUT_BASE_TOKENS = 512
JUDGE_OUTPUT_TOKENS_PER_SEGMENT = 512
JUDGE_REASONING_RESERVE_MAX = 4096


class JudgeWindowingError(ValueError):
    """Un paragraphe indivisible ne respecte pas les budgets techniques."""


@dataclass(frozen=True)
class JudgeBatchPlan:
    """Paramètres dynamiques déterministes + lots de paragraphes stables."""

    batches: tuple[tuple[str, ...], ...]
    #: Empreinte des paramètres du planificateur, pas de la partition globale : un
    #: lot inchangé garde sa clé quand une réparation modifie les lots voisins.
    key: str
    context_window: int
    output_cap: int
    #: Réserve de raisonnement retenue (budget effectif ou heuristique de profil) :
    #: exposée pour la provenance et les tests, elle entre dans `key`.
    reasoning_reserve: int = 0

    def batch_key(self, batch: Sequence[str]) -> str:
        """Empreinte du plan + composition ordonnée réelle du lot (IDs seulement)."""
        membership = json.dumps(list(batch), ensure_ascii=False, separators=(",", ":"))
        return idempotency_key(self.key, membership)


@dataclass(frozen=True)
class _TruncatedUnit:
    """Marque un lot divisible à diviser pour une **dégradation de schéma**
    (`LlmSchemaError`) — la troncature, elle, n'est plus divisée : elle reçoit un
    unique repli « pensée coupée » borné (voir `_one`)."""

    batch_index: int


#: Classes re-levées depuis le mémo de défaillance de longueur, par
#: `error_type` journalisé : la reprise re-lève la **bonne** classe (jamais une
#: troncature pour une dégradation). La troncature mène au repli borné, la
#: dégradation de schéma à la division d'un lot divisible.
_KNOWN_FAILURE_CLASSES: dict[str, type[LlmResponseError]] = {
    "LlmTruncatedError": LlmTruncatedError,
    "LlmSchemaError": LlmSchemaError,
}

#: Namespace de la clé du repli « pensée coupée » (troncature) : le repli est un
#: **appel différent** (invariant 6) et sa clé dérivée est mémorisée avec lui —
#: un second run ne refacture ni ne rejoue la tentative déjà consignée.
_JUDGE_TRUNCATION_RETRY_NAMESPACE = "sans-pensée"


class JudgeUnavailableError(RuntimeError):
    """Le juge n'a produit aucun verdict exploitable (dégradation bornée).

    Le juge est **consultatif** (D-J30/D-J33) : son indisponibilité ne bloque ni
    la traduction ni la publication. `reason` est un code borné — `truncated`,
    `schema`, `response` ou `empty` (passe vide, confiance 0.0 sans issue) —
    jamais le texte brut du modèle (invariant 9 : aucune donnée narrative hors
    des artefacts contrôlés).
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _unavailable_reason(error: BaseException) -> str:
    """Code borné d'indisponibilité pour une défaillance de réponse du juge."""
    if isinstance(error, LlmTruncatedError):
        return "truncated"
    if isinstance(error, LlmSchemaError):
        return "schema"
    return "response"


def _unavailable_reason_for_class(error_cls: type[BaseException]) -> str:
    """Comme `_unavailable_reason`, depuis une classe journalisée (mémo d'échec)."""
    if issubclass(error_cls, LlmTruncatedError):
        return "truncated"
    if issubclass(error_cls, LlmSchemaError):
        return "schema"
    return "response"


async def _known_truncation(
    gateway: LlmGateway, session: AsyncSession, key: str
) -> tuple[type[LlmResponseError], str] | None:
    """Défaillance de longueur déjà journalisée pour cette requête exacte.

    Les erreurs ne sont pas un cache de succès : cette preuve déterministe
    (troncature ou sortie dégradée) sert à **ne pas rejouer** l'appel parent à
    l'identique — la troncature passe directement au repli « pensée coupée »
    borné, la dégradation de schéma divise le lot. Sa classe d'origine est
    conservée pour ne jamais confondre les deux. Une panne, un artefact absent
    ou un autre type d'erreur suit le chemin normal de la passerelle.
    """
    existing = await find_llm_call(session, key)
    if existing is None or existing.status == "ok":
        return None
    for attempt in await find_llm_call_errors(session, key):
        if not attempt.payload_ref:
            continue
        try:
            payload = gateway.artifacts.load(attempt.payload_ref)
        except (OSError, ValueError, AssertionError):
            continue
        error_type = str(payload.get("error_type"))
        error_cls = _KNOWN_FAILURE_CLASSES.get(error_type)
        if error_cls is not None:
            default = (
                "réponse structurée tronquée"
                if error_type == "LlmTruncatedError"
                else "sortie structurée dégradée"
            )
            return error_cls, str(payload.get("error") or default)
    return None


def judge_batches(segment_ids: Sequence[str], batch_size: int = JUDGE_BATCH_SIZE) -> list[list[str]]:
    """Découpe fixe historique (ordre conservé), disponible via `batch_size`."""
    if batch_size < 1:
        raise ValueError("batch_size doit être >= 1")
    ids = list(segment_ids)
    return [ids[i : i + batch_size] for i in range(0, len(ids), batch_size)] or [[]]


def _estimated_tokens(text: str) -> int:
    if not text:
        return 0
    size = len(text.encode("utf-8"))
    return (size + JUDGE_UTF8_BYTES_PER_TOKEN - 1) // JUDGE_UTF8_BYTES_PER_TOKEN


def _request_tokens(messages: list[dict[str, str]]) -> int:
    # Le schéma strict/outil n'est pas dans `messages` : sa réserve est comptée ici.
    return JUDGE_STRUCTURED_REQUEST_TOKENS + sum(
        4 + _estimated_tokens(message.get("content", "")) for message in messages
    )


def _judge_output_estimate(segment_count: int) -> int:
    return JUDGE_OUTPUT_BASE_TOKENS + segment_count * JUDGE_OUTPUT_TOKENS_PER_SEGMENT


def plan_judge_batches(
    context: AssembledContext,
    translations: dict[str, str],
    *,
    judge_prompt: str,
    passes: int,
    target_language: str,
    role: RoleConfig,
    limits: ModelWindowLimits,
    scene: SceneAnalysis | None = None,
) -> JudgeBatchPlan:
    """Emballe des paragraphes entiers selon les budgets d'entrée et de sortie.

    Le lot doit satisfaire simultanément : contexte (prompt + sortie estimée +
    raisonnement), plafond de sortie effectif et bornes qualité. Un paragraphe
    seul peut dépasser les bornes **qualité** (il reste indivisible), jamais les
    limites techniques estimées. Le dernier lot isolé est rééquilibré quand les
    budgets le permettent. Aucun texte brut n'entre dans la clé du plan.

    B-7 : le contexte étendu compte au budget — l'arc et la continuité via le
    contexte vide (`base_input` les porte, ils ne dépendent pas du lot), la
    scène par son **registre** dans `base_input` et ses **locuteurs** dans le
    poids de chaque segment (`_speaker_line`) ; l'empreinte du bloc de fenêtre
    entière entre dans la clé du plan (provenance : deux scènes différentes ne
    partagent jamais un plan).
    """
    if passes < 1:
        raise ValueError("passes doit être >= 1")

    context_window = positive_int(limits.context_window) or JUDGE_DEFAULT_CONTEXT_WINDOW
    output_caps = [
        value
        for value in (positive_int(role.max_token), positive_int(limits.max_output_tokens))
        if value is not None
    ]
    output_cap = min(output_caps) if output_caps else JUDGE_DEFAULT_OUTPUT_CAP
    quality_output_cap = min(output_cap, JUDGE_QUALITY_OUTPUT_CAP)

    effective_budget = positive_int(role.reasoning_budget)
    reasoning_enabled = role.thinking is not False and (
        role.thinking is True
        or role.reasoning_effort is not None
        or effective_budget is not None
        or limits.default_reasoning_effort is not None
    )
    if effective_budget is not None:
        # Budget effectif (explicite ou defaut resolu, profil `budget_tokens`) :
        # c'est exactement ce que la requete envoie (`thinking_params`).
        reasoning_reserve = effective_budget
    elif reasoning_enabled:
        # Profils sans budget de tokens (`effort`/`toggle`) : reserve
        # heuristique bornee, faute de montant publie.
        reasoning_reserve = min(JUDGE_REASONING_RESERVE_MAX, quality_output_cap // 4)
    else:
        reasoning_reserve = 0

    context_budget = int(context_window * JUDGE_CONTEXT_SAFETY_RATIO)
    output_budget = int(output_cap * JUDGE_OUTPUT_SAFETY_RATIO) - reasoning_reserve
    quality_output_budget = int(quality_output_cap * JUDGE_OUTPUT_SAFETY_RATIO) - reasoning_reserve

    empty_context = slice_context(context, [])
    # Les amorces ont des longueurs différentes : retenir le pire cas des passes.
    base_input = max(
        _request_tokens(
            build_judge_messages(
                empty_context,
                {},
                judge_prompt,
                pass_index=pass_index,
                passes=passes,
                target_language=target_language,
                scene=scene,
            )
        )
        for pass_index in range(passes)
    )
    # Locuteurs de la scène : une ligne par locuteur, au segment qui la porte
    # (B-7 : le poids du lot suit ce que le message rend réellement).
    scene_speaker_tokens: dict[str, int] = {}
    if scene is not None:
        for speaker in scene.speakers:
            line = _speaker_line(speaker) + "\n"
            scene_speaker_tokens[speaker.segment_id] = (
                scene_speaker_tokens.get(speaker.segment_id, 0) + _estimated_tokens(line)
            )
    weights = [
        _estimated_tokens(f"[{segment.id}] {segment.source_text}\n")
        + _estimated_tokens(f"[{segment.id}] {translations.get(segment.id, '')}\n")
        + scene_speaker_tokens.get(segment.id, 0)
        for segment in context.window.segments
    ]

    def fits(batch: Sequence[int], *, allow_quality_overflow: bool = False) -> bool:
        variable_input = sum(weights[index] for index in batch)
        estimated_output = _judge_output_estimate(len(batch))
        technical = (
            base_input + variable_input + estimated_output + reasoning_reserve <= context_budget
            and estimated_output <= output_budget
        )
        quality = variable_input <= JUDGE_QUALITY_INPUT_TOKENS and estimated_output <= quality_output_budget
        return technical and (quality or allow_quality_overflow)

    indexed_batches: list[list[int]] = []
    current: list[int] = []
    for index, segment in enumerate(context.window.segments):
        if not current:
            current = [index]
            if not fits(current, allow_quality_overflow=True):
                raise JudgeWindowingError(
                    f"segment {segment.id} : un seul paragraphe + le contexte fixe dépasse "
                    f"les budgets du juge (contexte={context_window}, sortie={output_cap}, "
                    "marge=20 %). Augmentez les limites effectives du modèle ou son plafond "
                    "de sortie."
                )
            continue
        candidate = [*current, index]
        if fits(candidate):
            current = candidate
        else:
            indexed_batches.append(current)
            current = [index]
            if not fits(current, allow_quality_overflow=True):
                raise JudgeWindowingError(
                    f"segment {segment.id} : un seul paragraphe + le contexte fixe dépasse "
                    f"les budgets du juge (contexte={context_window}, sortie={output_cap}, "
                    "marge=20 %). Augmentez les limites effectives du modèle ou son plafond "
                    "de sortie."
                )
    if current:
        indexed_batches.append(current)
    elif not indexed_batches:
        if not fits([], allow_quality_overflow=True):
            raise JudgeWindowingError(
                "fenêtre vide : le contexte fixe et la réponse structurée dépassent "
                f"les budgets du juge (contexte={context_window}, sortie={output_cap})."
            )
        indexed_batches.append([])

    # Évite un reliquat d'un seul paragraphe quand le lot précédent peut en céder
    # un sans enfreindre les bornes qualité. Les IDs restent contigus et ordonnés.
    if len(indexed_batches) >= 2 and len(indexed_batches[-1]) == 1 and len(indexed_batches[-2]) > 1:
        previous, last = indexed_batches[-2], indexed_batches[-1]
        candidate = [previous[-1], last[0]]
        if fits(candidate):
            previous.pop()
            indexed_batches[-1] = candidate

    ids = context.window.segment_ids
    batches = tuple(tuple(ids[index] for index in batch) for batch in indexed_batches)
    scene_block = judge_scene_block(scene, ids) if scene is not None else ""
    key_payload = {
        "version": JUDGE_WINDOWING_VERSION,
        "context_window": context_window,
        "output_cap": output_cap,
        "reasoning_reserve": reasoning_reserve,
        "base_input": base_input,
        "quality_input": JUDGE_QUALITY_INPUT_TOKENS,
        "quality_output_cap": quality_output_cap,
        "message_version": JUDGE_MESSAGE_VERSION,
        "scene": prompt_fingerprint(scene_block) if scene_block else "none",
    }
    key = idempotency_key(
        "judge-windowing",
        json.dumps(key_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
    )
    return JudgeBatchPlan(
        batches=batches,
        key=key,
        context_window=context_window,
        output_cap=output_cap,
        reasoning_reserve=reasoning_reserve,
    )


async def _confirm_pending(
    gateway: LlmGateway,
    session: AsyncSession,
    context: AssembledContext,
    translations: dict[str, str],
    merged: JudgeResult,
    *,
    confirm_prompt: str | None,
    prompt_version: str,
    judge_model: str,
    bible_version: int | None,
    session_factory: async_sessionmaker[AsyncSession] | None,
    concurrency: int,
    call_context: CallContext | None = None,
) -> JudgeResult:
    """Passe de confirmation dédiée (B-4) : tranche avant toute réparation.

    Chaque défaut marqué `needs_confirmation` (conservé hors majorité par le
    plancher `critical`, ou escaladé `critical`/`major` par une minorité de
    passes) est vérifié par le même rôle `judge` avec le prompt
    « vérifie ce défaut précis : confirme ou infirme avec citation ». Confirmé
    → conservé, la marque reste (provenance : conservé hors majorité, validé
    par la passe dédiée). Infirmé → **repli** sur `fallback_severity` (la
    sévérité qu'une majorité de passes soutenait) quand elle existe — jamais
    de perte d'un défaut que la majorité a vu — sinon écarté (survie par le
    plancher seul). Sans prompt de confirmation (prompts antérieurs à son
    apparition), les défauts marqués sont conservés sans arbitrage — jamais
    écartés par défaut.
    """
    pending = [issue for issue in merged.issues if issue.needs_confirmation]
    if not pending or confirm_prompt is None:
        return merged

    async def _one(issue: QaIssue) -> bool:
        messages = build_confirmation_messages(context, translations, issue, confirm_prompt)
        if messages is None:
            return True
        key = judge_confirm_key(
            issue.segment_id,
            issue.category,
            prompt_version,
            judge_model,
            confirm_prompt=confirm_prompt,
            user_message=messages[1]["content"],
        )
        retry_key = idempotency_key(key, _JUDGE_TRUNCATION_RETRY_NAMESPACE)
        async with unit_session(session_factory, session) as s:
            known_failure = await _known_truncation(gateway, s, key)
            verdict: ConfirmationResult | None = None
            if known_failure is not None:
                error_cls, _ = known_failure
                if not issubclass(error_cls, LlmTruncatedError):
                    # Dégradation de schéma déjà consignée : défaut conservé,
                    # jamais bloquant (le juge est consultatif).
                    return True
                # Troncature déjà consignée : passer directement au repli.
            else:
                try:
                    verdict, _call = await gateway.complete(
                        session=s,
                        role="judge",
                        messages=messages,
                        schema=ConfirmationResult,
                        idempotency_key=key,
                        prompt_version=prompt_version,
                        bible_version=bible_version,
                        call_context=call_context,
                    )
                except LlmTruncatedError:
                    verdict = None
                except LlmResponseError:
                    # Schéma/réponse vide : le défaut est conservé, jamais bloquant.
                    return True
            if verdict is None:
                # Même remède borné que `_one` : une seule tentative « pensée
                # coupée ». Si elle est déjà consignée en échec, ne pas la
                # refacturer ; si elle échoue encore, conserver le défaut
                # (jamais écarté ni bloquant) — le juge reste consultatif.
                retry_failure = await _known_truncation(gateway, s, retry_key)
                if retry_failure is not None:
                    return True
                try:
                    verdict, _call = await gateway.complete(
                        session=s,
                        role="judge",
                        messages=messages,
                        schema=ConfirmationResult,
                        idempotency_key=retry_key,
                        prompt_version=prompt_version,
                        thinking=False,
                        bible_version=bible_version,
                        call_context=call_context,
                    )
                except LlmResponseError:
                    return True
            await s.commit()
        assert verdict is not None, "une confirmation rend un verdict ou conserve le défaut"
        return bool(verdict.confirmed)

    outcomes = await fan_out(pending, _one, limit=unit_limit(session_factory, concurrency))
    decisions = {(i.segment_id, i.category): ok for i, ok in zip(pending, outcomes, strict=True)}
    kept: list[QaIssue] = []
    downgraded = 0
    for issue in merged.issues:
        if not issue.needs_confirmation or decisions[(issue.segment_id, issue.category)]:
            kept.append(issue)
            continue
        if issue.fallback_severity is not None:
            kept.append(
                issue.model_copy(
                    update={"severity": issue.fallback_severity, "needs_confirmation": False}
                )
            )
            downgraded += 1
    confirmed_count = sum(1 for ok in decisions.values() if ok)
    infirmed_count = len(pending) - confirmed_count
    fragment = f"confirmation : {confirmed_count} confirmé(s), {infirmed_count} infirmé(s)"
    if downgraded:
        fragment += f", dont {downgraded} replié(s) sur la sévérité majoritaire"
    notes = f"{merged.notes}; {fragment}" if merged.notes else fragment
    return merged.model_copy(update={"issues": kept, "notes": notes})


async def judge_window(
    gateway: LlmGateway,
    session: AsyncSession,
    context: AssembledContext,
    translations: dict[str, str],
    *,
    judge_prompt: str,
    confirm_prompt: str | None,
    prompt_version: str,
    judge_model: str,
    passes: int = JUDGE_PASSES_DEFAULT,
    target_language: str = "fr",
    bible_version: int | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = DEFAULT_PHASE_CONCURRENCY,
    batch_size: int | None = None,
    scene: SceneAnalysis | None = None,
    call_context: CallContext | None = None,
) -> JudgeOutcome:
    """Juge la fenêtre en N passes indépendantes agrégées (C2.1, sans perte B-4).

    Par défaut, les lots sont dimensionnés dynamiquement sur les limites du
    modèle, `max_token` du rôle, les prompts réels et une estimation prudente du
    source + candidat. `batch_size` conserve le découpage fixe historique pour
    les appels de compatibilité. Chaque lot est jugé indépendamment (mêmes
    amorces, même majorité), puis les résultats sont concaténés. Les défauts
    conservés hors majorité par le plancher `critical` sont arbitrés par la
    passe de confirmation dédiée (`confirm_prompt`) **avant** toute réparation.

    Une **troncature** ne divise plus le lot : elle reçoit un unique repli
    « pensée coupée » (même requête, clé dérivée) ; s'il échoue, le juge est
    déclaré indisponible (`JudgeUnavailableError`, borné) et le pipeline continue
    avec un verdict consultatif absent. Une **dégradation de schéma**
    (`LlmSchemaError`) divise encore les lots de plus d'un segment (sortie plus
    courte) ; un singleton qui la reproduit est lui aussi indisponible, jamais
    bloquant. Les succès du balayage courant sont conservés par le cache
    d'idempotence, sans relancer les lots inchangés.

    Une passe **vide** (aucune issue, `confidence == 0.0`) est un échec de
    génération : elle est écartée de l'agrégation (elle ne vote pas, ne tire pas
    la confiance) et sa provenance porte `unavailable="empty"`. Si toutes les
    passes d'un lot sont vides, le lot est indisponible (`empty`) — jamais un
    score `1.0` fabriqué.

    `scene` (B-7) : analyse de scène de la fenêtre — le juge la reçoit en
    version **compacte** (locuteurs du lot, registre) dans chaque passe ; `None`
    (ou une scène muette) n'ajoute aucun bloc. L'empreinte du bloc entre dans
    les clés : changer de scène re-juge, jamais de verdict servi sous une
    autre scène (invariant 6).
    """
    if passes < 1:
        raise ValueError("passes doit être >= 1")
    if passes > JUDGE_PASSES_MAX:
        raise ValueError(
            f"passes={passes} > {JUDGE_PASSES_MAX} amorces : chaque passe exige un angle distinct"
        )

    plan: JudgeBatchPlan | None = None
    if batch_size is None:
        role_cfg = gateway.models.get("judge")
        limits = gateway.models.window_limits.get("judge")
        if limits is None:
            # Configs construites manuellement (tests/outils) : résolution ponctuelle.
            # La configuration chargée depuis la base épingle déjà ces métadonnées.
            from factory.llm.config_store import resolve_model_window_limits

            limits = await resolve_model_window_limits(session, role_cfg)
        plan = plan_judge_batches(
            context,
            translations,
            judge_prompt=judge_prompt,
            passes=passes,
            target_language=target_language,
            role=role_cfg,
            limits=limits,
            scene=scene,
        )
        batches = [list(batch) for batch in plan.batches]
    else:
        batches = judge_batches(context.window.segment_ids, batch_size)

    async def _one(
        pass_index: int, batch_index: int, batch: Sequence[str]
    ) -> tuple[JudgeResult, JudgePass] | _TruncatedUnit:
        # Contexte et traductions restreints au lot : le juge ne voit que les
        # segments du lot (source + candidat), comme avant pour la fenêtre
        # entière quand elle tient dans un lot.
        batch_context = slice_context(context, batch)
        batch_translations = {sid: translations[sid] for sid in batch if sid in translations}
        batching_key = plan.batch_key(batch) if plan is not None else None
        key = judge_key(
            batch_context,
            batch_translations,
            judge_model,
            pass_index,
            passes=passes,
            batching_key=batching_key,
            judge_prompt=judge_prompt,
            scene=scene,
        )
        # Provenance par passe : le contexte d'appel porte l'unite de travail
        # (job, chapitre, fenetre) et la raison de fenetre difficile ; la passe
        # et le lot sont derives ici, sans muter l'objet recu.
        pass_context = replace(
            call_context if call_context is not None else CallContext(),
            pass_index=pass_index,
            judge_passes=passes,
            batch_index=batch_index,
        )
        messages = build_judge_messages(
            batch_context,
            batch_translations,
            judge_prompt,
            pass_index=pass_index,
            passes=passes,
            target_language=target_language,
            scene=scene,
        )
        # Le repli « pensée coupée » est un **appel différent** (invariant 6) :
        # clé dérivée, mémorisée avec l'issue de l'appel (succès ou échec).
        retry_key = idempotency_key(key, _JUDGE_TRUNCATION_RETRY_NAMESPACE)
        pass_key = key
        pass_model = judge_model
        async with unit_session(session_factory, session) as s:
            known_failure = await _known_truncation(gateway, s, key)
            result: JudgeResult | None = None
            if known_failure is not None:
                error_cls, _ = known_failure
                if error_cls is LlmSchemaError:
                    # D-J16 : une dégradation de schéma sur un lot divisible est
                    # récupérée par division (sortie plus courte) ; un singleton
                    # qui la reproduit rend le juge indisponible, jamais bloquant.
                    if len(batch) > 1:
                        return _TruncatedUnit(batch_index)
                    raise JudgeUnavailableError("schema")
                # Troncature déjà journalisée : ne pas rejouer le parent à
                # l'identique (coût inutile), passer directement au repli borné.
            else:
                try:
                    result, _call = await gateway.complete(
                        session=s,
                        role="judge",
                        messages=messages,
                        schema=JudgeResult,
                        idempotency_key=key,
                        prompt_version=prompt_version,
                        bible_version=bible_version,
                        call_context=pass_context,
                    )
                    # Au fil de l'eau : la passe (et son cache idempotent) survit à un arrêt.
                    await s.commit()
                except LlmTruncatedError:
                    # Troncature (finish_reason=length, content=null) : **aucune**
                    # division de lot. Un seul repli « pensée coupée », même
                    # messages, même schéma, clé dérivée — puis indisponibilité.
                    result = None
                except LlmSchemaError as exc:
                    if len(batch) > 1:
                        return _TruncatedUnit(batch_index)
                    raise JudgeUnavailableError("schema") from exc
            if result is None:
                # Une seule tentative de repli : si elle est déjà consignée en
                # échec, ne pas refacturer un appel identique (reprise).
                retry_failure = await _known_truncation(gateway, s, retry_key)
                if retry_failure is not None:
                    raise JudgeUnavailableError(_unavailable_reason_for_class(retry_failure[0]))
                try:
                    result, _call = await gateway.complete(
                        session=s,
                        role="judge",
                        messages=messages,
                        schema=JudgeResult,
                        idempotency_key=retry_key,
                        prompt_version=prompt_version,
                        thinking=False,
                        bible_version=bible_version,
                        call_context=pass_context,
                    )
                    await s.commit()
                except LlmResponseError as exc:
                    # Le repli borné a échoué : le juge est indisponible, le
                    # pipeline continue (avis consultatif, D-J30/D-J33).
                    raise JudgeUnavailableError(_unavailable_reason(exc)) from exc
                # Provenance : la passe a été obtenue par le spec « pensée coupée ».
                pass_key = retry_key
                pass_model = without_thinking(gateway.models.get("judge")).spec
        assert result is not None, "un verdict ou une indisponibilité est toujours rendu"
        # Garde-fou anti-boucle : une passe dégénérée (même issue répétée) est
        # bornée avant d'entrer dans l'agrégation et la réparation.
        bounded, dropped = sanitize_judge_result(result)
        return bounded, JudgePass(
            index=pass_index,
            judge_model=pass_model,
            idempotency_key=pass_key,
            confidence=bounded.confidence,
            issue_count=len(bounded.issues),
            dropped_issues=dropped,
            batch_index=batch_index,
            segment_ids=tuple(batch),
            batching_version=JUDGE_WINDOWING_VERSION if plan is not None else None,
            batching_key=batching_key,
            issue_keys=pass_issue_keys(bounded.issues),
            unavailable=unavailable_reason(bounded),
        )

    # Les succès du balayage courant sont conservés par (passe, composition) :
    # une division ne relit ni ne relance les lots inchangés. Les dégradations
    # de schéma divisibles sont collectées pour diviser tous les lots fautifs au
    # même balayage (la troncature ne divise plus).
    completed: dict[tuple[int, tuple[str, ...]], tuple[JudgeResult, JudgePass]] = {}
    while True:
        tasks = [
            (pass_index, batch_index, batch)
            for batch_index, batch in enumerate(batches)
            for pass_index in range(passes)
            if (pass_index, tuple(batch)) not in completed
        ]
        if not tasks:
            break
        sweep = await fan_out(
            tasks, lambda task: _one(*task), limit=unit_limit(session_factory, concurrency)
        )
        truncated: set[int] = set()
        for (pass_index, batch_index, batch), outcome in zip(tasks, sweep, strict=True):
            if isinstance(outcome, _TruncatedUnit):
                truncated.add(batch_index)
            else:
                completed[(pass_index, tuple(batch))] = outcome
        if not truncated:
            break
        for batch_index in sorted(truncated, reverse=True):
            batch = batches[batch_index]
            for pass_index in range(passes):
                completed.pop((pass_index, tuple(batch)), None)
            midpoint = len(batch) // 2
            # `midpoint >= 1` : `_one` ne signale la division que si len > 1.
            batches[batch_index : batch_index + 1] = [
                batch[:midpoint],
                batch[midpoint:],
            ]

    # Restaure l'ordre lot × passe et les index finaux après les divisions.
    outcomes: list[tuple[JudgeResult, JudgePass]] = []
    for batch_index, batch in enumerate(batches):
        for pass_index in range(passes):
            result, pass_info = completed[(pass_index, tuple(batch))]
            outcomes.append((result, replace(pass_info, batch_index=batch_index)))

    provenance = [p for _result, p in outcomes]
    # Agrégation **par lot** (C2.1) : la majorité d'une issue se décide sur les
    # P passes du lot qui contient son segment. Aplatir les B×P résultats avant
    # d'agréger gonflerait la majorité à (B×P)/2 et, dès B≥2, aucune issue ne
    # pourrait plus l'atteindre (une issue n'est émise que par les passes de son
    # propre lot) : le juge se tairait dès qu'il y aurait plusieurs lots et un
    # segment défectueux serait accepté faute d'issue.
    by_batch: dict[int, list[JudgeResult]] = {}
    for result, p in outcomes:
        # Une passe vide (confiance 0.0, aucune issue) est indisponible : elle ne
        # vote ni ne tire la confiance agrégée. Elle reste dans la provenance.
        if p.unavailable is not None:
            continue
        by_batch.setdefault(p.batch_index, []).append(result)
    aggregated: list[JudgeResult] = []
    for batch_index in range(len(batches)):
        available = by_batch.get(batch_index)
        if not available:
            # Aucune passe exploitable pour ce lot : verdict absent, borné —
            # jamais un « zéro défaut » fabriqué avec une confiance nulle.
            raise JudgeUnavailableError(EMPTY_PASS_REASON)
        aggregated.append(aggregate_judge_results(available))
    merged = await _confirm_pending(
        gateway,
        session,
        context,
        translations,
        merge_judge_results(aggregated),
        confirm_prompt=confirm_prompt,
        prompt_version=prompt_version,
        judge_model=judge_model,
        bible_version=bible_version,
        session_factory=session_factory,
        concurrency=concurrency,
        call_context=call_context,
    )
    return JudgeOutcome(result=merged, passes=provenance)
