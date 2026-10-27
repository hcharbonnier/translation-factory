"""Juge MQM multi-pass (invariant 5, étage 2) : grille localisée + agrégation.

Le rôle `judge` est d'une famille de modèles différente du traducteur (biais
d'auto-préférence). Il localise les défauts sans traduire ni réécrire.

C2.1 : N passes indépendantes (défaut 3, mode renforcé 10) avec amorces
distinctes (angle d'inspection tournant), agrégées par **majorité des issues**
(clé de vote : `segment_id`, `category`, `severity` — **un vote par clé et par
passe**, les doublons d'une même passe ne votent qu'une fois ; la description
retenue est celle de la première passe qui signale) et **score médian**
(confiance).

Idempotent : une clé par passe (`context_hash` + empreinte de la traduction +
modèle juge + index de passe + **nombre total de passes** + **empreinte de la
table d'amorces** + **empreinte de contenu du prompt**). Les messages portent
« (passe i/N) » et l'amorce de la passe : changer le décompte de passes ou
éditer les amorces change le prompt → change la clé (invariant 6, plus de
rejeu en cache sous un autre prompt). L'empreinte de contenu du prompt rend
l'édition en place de `prompts/{version}/judge.md` exactement aussi visible
qu'un changement de version (§6.1 du plan qualité).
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

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.context.assembler import AssembledContext, slice_context
from factory.languages import get_profile
from factory.llm.client import (
    LlmGateway,
    LlmTruncatedError,
    find_llm_call,
    find_llm_call_errors,
    idempotency_key,
    prompt_fingerprint,
)
from factory.llm.parallel import DEFAULT_PHASE_CONCURRENCY, fan_out, unit_limit, unit_session
from factory.llm.roles import ModelWindowLimits, RoleConfig, positive_int
from factory.models.qa import JudgeResult, QaCategory, QaIssue, QaSeverity

JUDGE_PROMPT_FILE = "judge.md"
# Source unique des décomptes de passes (importés par `config.Settings`).
JUDGE_PASSES_DEFAULT = 3
JUDGE_PASSES_REINFORCED = 10

# Amorces distinctes par passe : angle d'inspection tournant (déterministe).
# L'index de passe entre dans les messages et dans la clé — chaque passe est une
# évaluation indépendante, reproductible, proprement mise en cache. Une amorce
# par passe du mode renforcé au minimum : `judge_window` refuse un `passes`
# supérieur au nombre d'amorces plutôt que de recycler un angle.
_JUDGE_SEEDS = (
    "Angle d'abord l'exactitude du sens (omissions, ajouts, contresens), puis les autres axes.",
    "Angle d'abord la terminologie (respect strict des décisions de la bible), puis les autres axes.",
    "Angle d'abord la fluidité et la lisibilité en langue cible, puis les autres axes.",
    "Angle d'abord le style et le registre (voix, ton, dialogues), puis les autres axes.",
    "Angle d'abord la complétude (segments tronqués, phrases abandonnées), puis les autres axes.",
    "Angle d'abord la cohérence des noms propres et des titres, puis les autres axes.",
    "Angle d'abord la cohérence inter-segments (enchaînements, chronologie), puis les autres axes.",
    "Angle d'abord la ponctuation et la typographie des dialogues, puis les autres axes.",
    "Angle d'abord les marques de politesse et d'adresse, puis les autres axes.",
    "Angle d'abord les nombres, unités et références culturelles, puis les autres axes.",
    "Angle d'abord la structure des phrases (calques syntaxiques de la source), puis les autres axes.",
    "Angle d'abord les résidus de la langue source (mots non traduits, faux amis), puis les autres axes.",
)

#: Plafond de passes = amorces **distinctes** : `judge_window` refuse d'aller
#: au-delà (jamais deux passes jumelles). Source unique des bornes acceptées
#: par `config.Settings` et le registre `SETTING_SCHEMAS` — deux bornes
#: divergentes laisseraient poser une valeur que l'exécution refuserait.
JUDGE_PASSES_MAX = len(_JUDGE_SEEDS)


def load_judge_prompt(prompts_dir: str | Path, version: str) -> str:
    path = Path(prompts_dir) / version / JUDGE_PROMPT_FILE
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
) -> str:
    """Clé d'idempotence d'une passe de juge.

    `context_hash` + empreinte de la traduction + spec effectif du juge + index
    de passe (C2.1 : une clé par passe) + nombre total de passes + empreinte de
    la table d'amorces + **empreinte de contenu du prompt** (`judge_prompt`).
    Le spec du juge entre dans la clé : changer de modèle ou de réglage de
    raisonnement re-juge (invariant 6) ; changer `passes` ou les amorces aussi,
    puisque « (passe i/N) » et l'amorce figurent dans le prompt ; éditer
    `prompts/{version}/judge.md` en place re-juge pareillement (l'empreinte de
    contenu, pas le seul nom de version — §6.1 du plan qualité).
    Le fenêtrage dynamique ajoute l'empreinte versionnée du plan et du lot ; le
    mode fixe n'ajoute rien.
    """
    parts = [
        "judge",
        context.context_hash,
        _translations_digest(translations),
        judge_model,
        str(pass_index),
        str(passes),
        _seeds_digest(),
        prompt_fingerprint(judge_prompt),
    ]
    if batching_key is not None:
        parts.append(batching_key)
    return idempotency_key(*parts)


def build_judge_messages(
    context: AssembledContext,
    translations: dict[str, str],
    judge_prompt: str,
    *,
    pass_index: int = 0,
    passes: int = 1,
    target_language: str = "fr",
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
    """
    window_block = context.blocks[4]
    entities_block = context.blocks[2]
    style_block = context.style_guide
    head_blocks = [style_block]
    if context.prior_work_summary:
        head_blocks.append(f"== SÉRIE (ŒUVRE PRÉCÉDENTE) ==\n{context.prior_work_summary}")
    if context.work_summary:
        head_blocks.append(f"== RÉSUMÉ DE L'ŒUVRE ==\n{context.work_summary}")
    head_blocks.append(entities_block)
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


def aggregate_judge_results(results: Sequence[JudgeResult]) -> JudgeResult:
    """Agrège N jugements indépendants (C2.1) : majorité des issues, score médian.

    Une issue survit si une **majorité stricte** des passes la signale. La clé de
    vote est `(segment_id, category, severity)` et **chaque passe ne vote
    qu'une fois par clé** : une passe qui émet la même issue en double ne pèse
    pas plus qu'une passe qui la signale une fois. Deux passes qui décrivent le
    même défaut avec des mots différents votent pour la même issue, et la
    description retenue est celle de la première passe signante (déterministe).
    La confiance agrégée est la médiane des confidences ; `notes` conserve les
    notes uniques des passes, dans l'ordre.
    """
    if not results:
        return JudgeResult()
    votes: dict[tuple[str, QaCategory, QaSeverity], int] = {}
    first: dict[tuple[str, QaCategory, QaSeverity], QaIssue] = {}
    order: list[tuple[str, QaCategory, QaSeverity]] = []
    for res in results:
        seen_in_pass: set[tuple[str, QaCategory, QaSeverity]] = set()
        for issue in res.issues:
            key = (issue.segment_id, issue.category, issue.severity)
            if key not in votes:
                votes[key] = 0
                first[key] = issue
                order.append(key)
            if key not in seen_in_pass:
                votes[key] += 1
                seen_in_pass.add(key)
    majority = len(results) / 2
    kept = [first[key] for key in order if votes[key] > majority]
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
    les issues survivantes (dédoublonnées par clé de vote — un segment
    n'appartient qu'à un lot, mais on reste prudent) et on recombine la
    confiance (médiane des confiances de lot) et les notes, dans l'ordre des
    lots. Une fenêtre d'un seul lot donne donc un résultat identique à
    l'agrégation historique.
    """
    if not results:
        return JudgeResult()
    seen: set[tuple[str, QaCategory, QaSeverity]] = set()
    issues: list[QaIssue] = []
    for res in results:
        for issue in res.issues:
            key = (issue.segment_id, issue.category, issue.severity)
            if key in seen:
                continue
            seen.add(key)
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
#: `(segment_id, category, severity)` et une répétition dans une passe ne compte
#: déjà qu'un vote (`aggregate_judge_results`).
MAX_ISSUES_PER_PASS = 200


def sanitize_judge_result(result: JudgeResult) -> tuple[JudgeResult, int]:
    """Borne la sortie d'une passe de juge (garde-fou anti-boucle).

    Dédoublonne les issues par clé de vote `(segment_id, category, severity)` —
    la première description est conservée, comme le fait l'agrégation — puis
    plafonne le nombre d'issues. Retourne `(résultat borné, issues retirées)` ;
    un nombre retiré > 0 signale une passe dégénérée.
    """
    seen: set[tuple[str, QaCategory, QaSeverity]] = set()
    kept: list[QaIssue] = []
    for issue in result.issues:
        key = (issue.segment_id, issue.category, issue.severity)
        if key in seen:
            continue
        seen.add(key)
        kept.append(issue)
        if len(kept) >= MAX_ISSUES_PER_PASS:
            break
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

    def to_dict(self) -> dict[str, object]:
        data = asdict(self)
        data["segment_ids"] = list(self.segment_ids)
        if self.batching_key is None:
            data.pop("batching_version", None)
            data.pop("batching_key", None)
        return data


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

    def batch_key(self, batch: Sequence[str]) -> str:
        """Empreinte du plan + composition ordonnée réelle du lot (IDs seulement)."""
        membership = json.dumps(list(batch), ensure_ascii=False, separators=(",", ":"))
        return idempotency_key(self.key, membership)


@dataclass(frozen=True)
class _TruncatedUnit:
    """Marque un lot divisible ayant atteint le plafond de sortie."""

    batch_index: int


async def _known_truncation(gateway: LlmGateway, session: AsyncSession, key: str) -> str | None:
    """Événement de troncature déjà journalisé pour cette requête exacte.

    Les erreurs ne sont pas un cache de succès : seule cette preuve déterministe
    est utilisée pour pré-diviser un lot. Une panne, un artefact absent ou un
    autre type d'erreur suit le chemin normal de la passerelle.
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
        if payload.get("error_type") == "LlmTruncatedError":
            return str(payload.get("error") or "réponse structurée tronquée")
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
) -> JudgeBatchPlan:
    """Emballe des paragraphes entiers selon les budgets d'entrée et de sortie.

    Le lot doit satisfaire simultanément : contexte (prompt + sortie estimée +
    raisonnement), plafond de sortie effectif et bornes qualité. Un paragraphe
    seul peut dépasser les bornes **qualité** (il reste indivisible), jamais les
    limites techniques estimées. Le dernier lot isolé est rééquilibré quand les
    budgets le permettent. Aucun texte brut n'entre dans la clé du plan.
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

    reasoning_enabled = role.thinking is not False and (
        role.thinking is True
        or role.reasoning_effort is not None
        or role.reasoning_budget is not None
        or limits.default_reasoning_effort is not None
    )
    if role.reasoning_budget is not None:
        reasoning_reserve = role.reasoning_budget
    elif reasoning_enabled:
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
            )
        )
        for pass_index in range(passes)
    )
    weights = [
        _estimated_tokens(f"[{segment.id}] {segment.source_text}\n")
        + _estimated_tokens(f"[{segment.id}] {translations.get(segment.id, '')}\n")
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
    key_payload = {
        "version": JUDGE_WINDOWING_VERSION,
        "context_window": context_window,
        "output_cap": output_cap,
        "reasoning_reserve": reasoning_reserve,
        "base_input": base_input,
        "quality_input": JUDGE_QUALITY_INPUT_TOKENS,
        "quality_output_cap": quality_output_cap,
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
    )


async def judge_window(
    gateway: LlmGateway,
    session: AsyncSession,
    context: AssembledContext,
    translations: dict[str, str],
    *,
    judge_prompt: str,
    prompt_version: str,
    judge_model: str,
    passes: int = JUDGE_PASSES_DEFAULT,
    target_language: str = "fr",
    bible_version: int | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    concurrency: int = DEFAULT_PHASE_CONCURRENCY,
    batch_size: int | None = None,
) -> JudgeOutcome:
    """Juge la fenêtre en N passes indépendantes agrégées (C2.1).

    Par défaut, les lots sont dimensionnés dynamiquement sur les limites du
    modèle, `max_token` du rôle, les prompts réels et une estimation prudente du
    source + candidat. `batch_size` conserve le découpage fixe historique pour
    les appels de compatibilité. Chaque lot est jugé indépendamment (mêmes
    amorces, même majorité), puis les résultats sont concaténés.

    Une troncature divise tous les lots fautifs du balayage, sans relancer les
    succès déjà obtenus ; lors d'une nouvelle invocation, ceux-ci reprennent le
    cache d'idempotence. Un seul paragraphe tronqué reste un échec explicite,
    jamais un verdict sauvagement reconstruit. `passes` reste borné par le
    nombre d'amorces distinctes.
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
        )
        try:
            async with unit_session(session_factory, session) as s:
                known_truncation = await _known_truncation(gateway, s, key)
                if known_truncation is not None:
                    if len(batch) > 1:
                        return _TruncatedUnit(batch_index)
                    raise LlmTruncatedError(known_truncation)
                result, _call = await gateway.complete(
                    session=s,
                    role="judge",
                    messages=build_judge_messages(
                        batch_context,
                        batch_translations,
                        judge_prompt,
                        pass_index=pass_index,
                        passes=passes,
                        target_language=target_language,
                    ),
                    schema=JudgeResult,
                    idempotency_key=key,
                    prompt_version=prompt_version,
                    temperature=0.0,
                    bible_version=bible_version,
                )
                # Au fil de l'eau : la passe (et son cache idempotent) survit à un arrêt.
                await s.commit()
        except LlmTruncatedError:
            if len(batch) <= 1:
                raise
            return _TruncatedUnit(batch_index)
        # Garde-fou anti-boucle : une passe dégénérée (même issue répétée) est
        # bornée avant d'entrer dans l'agrégation et la réparation.
        bounded, dropped = sanitize_judge_result(result)
        return bounded, JudgePass(
            index=pass_index,
            judge_model=judge_model,
            idempotency_key=key,
            confidence=bounded.confidence,
            issue_count=len(bounded.issues),
            dropped_issues=dropped,
            batch_index=batch_index,
            segment_ids=tuple(batch),
            batching_version=JUDGE_WINDOWING_VERSION if plan is not None else None,
            batching_key=batching_key,
        )

    # Les succès du balayage courant sont conservés par (passe, composition) :
    # une division ne relit ni ne relance les lots inchangés. Les troncatures
    # sont collectées pour diviser tous les lots fautifs au même balayage.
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
        by_batch.setdefault(p.batch_index, []).append(result)
    aggregated = [aggregate_judge_results(by_batch[i]) for i in range(len(batches))]
    return JudgeOutcome(result=merge_judge_results(aggregated), passes=provenance)
