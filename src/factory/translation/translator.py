"""Passe de traduction forte (rôle `translator`) : sortie `[{id, target}]`.

Traduction directe source→cible (invariant 4), raisonnement, température basse, sortie
structurée en JSON schema, alignement par segment. Les termes de la bible sont
obligatoires (invariant 2). Idempotent : clé sur le `context_hash` + modèle.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from factory.context.assembler import AssembledContext, slice_context
from factory.db.orm import LlmCall
from factory.languages import get_profile
from factory.llm.client import (
    CallContext,
    CallPlan,
    LlmGateway,
    LlmResponseError,
    LlmTruncatedError,
    idempotency_key,
    prompt_fingerprint,
    thinking_replay,
)
from factory.llm.roles import ModelWindowLimits, RoleConfig, positive_int
from factory.llm.tokens import estimate_tokens
from factory.models.ir import Segment
from factory.models.translation import SceneAnalysis, TranslationOutput
from factory.translation.scene import scene_to_text

TRANSLATE_PROMPT_FILE = "translate.md"

#: Fragment de contraintes de traduction, partagé par `translate.md` et `repair.md`.
#:
#: F2 : la réparation devait suivre « les mêmes règles que la passe de traduction »
#: sans les porter — elle réintroduisait donc des défauts (balisage perdu,
#: guillemets typographiques) que les contrôles déterministes signalaient ensuite.
#: Un seul fragment versionné : les deux prompts ne peuvent plus dériver.
CONSTRAINTS_PROMPT_FILE = "translate-constraints.md"

#: Jeton d'inclusion du fragment dans les prompts (`translate.md`, `repair.md`).
CONSTRAINTS_TOKEN = "__TRANSLATE_CONSTRAINTS__"

# --- F-7 : fenêtrage adaptatif de la traduction ---

#: Version du découpage en sous-fenêtres : entre dans les clés des divisions,
#: un changement de règle ne réutilise jamais un ancien résultat.
TRANSLATE_WINDOWING_VERSION = 1

#: Enveloppe JSON par segment traduit (clé, ponctuation de structure).
TRANSLATE_OUTPUT_SEGMENT_OVERHEAD_TOKENS = 64
#: La cible peut être plus longue que la source (han → latin : ×3–5 en
#: caractères, ~1× en tokens estimés) — marge prise ici.
TRANSLATE_OUTPUT_EXPANSION = 1.5
#: Marge de sécurité sur le plafond de sortie.
TRANSLATE_OUTPUT_SAFETY_RATIO = 0.8
#: Repli quand ni le rôle ni le modèle ne publient de plafond de sortie.
TRANSLATE_DEFAULT_OUTPUT_CAP = 16_384


class TranslateWindowingError(ValueError):
    """Le budget de sortie du traducteur n'est pas exploitable (config)."""

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ValidatedTranslation:
    """Sortie validée avant toute construction de dictionnaire (A-3).

    La première occurrence d'un ID valide est conservée ; les doublons et les IDs
    inventés restent visibles pour le bilan au lieu d'être écrasés en silence.
    """

    translations: dict[str, str]
    missing_ids: list[str]
    duplicate_ids: list[str]
    extra_ids: list[str]


def normalize_segment_id(value: str) -> str:
    """Normalise un ID reçu : tolérance d'alignement, jamais de contenu.

    Un modèle qui renvoie les IDs **entre crochets** — la forme visuelle `[id]`
    de la source, observée sur `gemini-3.1-pro` (30/10, banc A/B) — est
    apparié après retrait des crochets. D-J11 : gemini parfois **annote** la
    clé d'un suffixe `|type` (observé chapitre 12 du banc, ex.
    `[wpilot.c0012.p00005|dialogue]`) ; un ID segment ne contient jamais `|`
    (`WORK_ID_PATTERN` `[A-Za-z0-9_-]`), seul le préfixe avant le premier `|`
    est retenu. Les IDs restent des IDs : aucune transformation de texte de
    traduction n'est permise ici.
    """
    seg_id = value.strip()
    if seg_id.startswith("[") and seg_id.endswith("]"):
        seg_id = seg_id[1:-1].strip()
    if "|" in seg_id:
        seg_id = seg_id.split("|", 1)[0].strip()
    return seg_id


def validate_translation_output(
    expected_ids: list[str], output: TranslationOutput
) -> ValidatedTranslation:
    """Filtre une sortie structurée sur les IDs de la fenêtre, sans texte comme clé.

    Les IDs reçus passent par `normalize_segment_id` (crochets tolérés) avant
    appariement ; la première occurrence d'un ID valide est conservée, les
    doublons et les IDs inventés restent visibles (`_log_alignment_anomalies`).
    """
    expected = set(expected_ids)
    translations: dict[str, str] = {}
    duplicate_ids: list[str] = []
    extra_ids: list[str] = []
    for item in output.translations:
        seg_id = normalize_segment_id(item.id)
        if seg_id not in expected:
            if seg_id not in extra_ids:
                extra_ids.append(seg_id)
            continue
        if seg_id in translations:
            if seg_id not in duplicate_ids:
                duplicate_ids.append(seg_id)
            continue
        translations[seg_id] = item.target
    missing_ids = [segment_id for segment_id in expected_ids if segment_id not in translations]
    return ValidatedTranslation(translations, missing_ids, duplicate_ids, extra_ids)


def _log_alignment_anomalies(validated: ValidatedTranslation) -> None:
    if validated.duplicate_ids or validated.extra_ids:
        logger.warning(
            "sortie traducteur non conforme : doublons=%s ids_hors_fenetre=%s",
            validated.duplicate_ids,
            validated.extra_ids,
        )


def load_constraints_fragment(prompts_dir: str | Path, version: str) -> str:
    """Fragment de contraintes de traduction (`prompts/{version}/translate-constraints.md`)."""
    path = Path(prompts_dir) / version / CONSTRAINTS_PROMPT_FILE
    return path.read_text(encoding="utf-8").strip()


def expand_constraints(prompt_text: str, prompts_dir: str | Path, version: str) -> str:
    """Développe `__TRANSLATE_CONSTRAINTS__` dans un prompt.

    Sans le jeton, le texte est rendu inchangé (prompts v1–v3 figés). Avec le
    jeton, le fragment doit exister : un prompt ne part jamais avec un jeton nu.
    """
    if CONSTRAINTS_TOKEN not in prompt_text:
        return prompt_text
    return prompt_text.replace(CONSTRAINTS_TOKEN, load_constraints_fragment(prompts_dir, version))


def load_translate_prompt(prompts_dir: str | Path, version: str) -> str:
    path = Path(prompts_dir) / version / TRANSLATE_PROMPT_FILE
    return expand_constraints(path.read_text(encoding="utf-8"), prompts_dir, version)


def translation_key(
    context: AssembledContext, analyst_model: str, translator_model: str, *, translate_prompt: str
) -> str:
    """Clé d'idempotence de la passe de traduction (appel LLM, par fenêtre).

    Le `context_hash` capture déjà la fenêtre, les entités, la continuité, la version
    de bible, la version de prompt et le modèle traducteur ; on y ajoute le modèle
    analyste (l'analyse de scène conditionne la traduction) et l'empreinte de
    **contenu** du prompt effectif (`translate_prompt`, fragment de contraintes
    développé inclus) : une édition en place de `prompts/{version}/` re-traduit
    (invariant 6, §6.1) — jamais le texte brut dans la clé, seulement ce digest.
    """
    return idempotency_key(
        "translate",
        context.context_hash,
        analyst_model,
        translator_model,
        prompt_fingerprint(translate_prompt),
    )


def translation_row_key(
    context: AssembledContext,
    analyst_model: str,
    translator_model: str,
    segment_id: str,
    *,
    translate_prompt: str,
) -> str:
    """Clé d'idempotence d'une ligne de traduction (par segment, UNIQUE en base).

    Matériel de la clé d'appel (`translation_key`) + `segment_id` — dont
    l'empreinte de contenu du prompt : la ligne ne peut pas survivre à une
    édition du prompt sous laquelle elle n'a pas été produite.
    """
    return idempotency_key(
        "translate",
        context.context_hash,
        analyst_model,
        translator_model,
        segment_id,
        prompt_fingerprint(translate_prompt),
    )


def _estimated_output_tokens(text: str) -> int:
    return estimate_tokens(text)


def estimate_output_tokens(segments: Sequence[Segment]) -> int:
    """Tokens de sortie estimés d'une fenêtre (source × expansion + enveloppe)."""
    return sum(
        int(_estimated_output_tokens(segment.source_text) * TRANSLATE_OUTPUT_EXPANSION)
        + TRANSLATE_OUTPUT_SEGMENT_OVERHEAD_TOKENS
        for segment in segments
    )


def plan_translation_windows(
    segments: Sequence[Segment], *, role: RoleConfig, limits: ModelWindowLimits
) -> tuple[tuple[Segment, ...], ...]:
    """Découpage a priori des sous-fenêtres de traduction (F-7).

    Modèle `plan_judge_batches` : les segments sont emballés par ordre tant que
    la **sortie estimée** reste sous le budget (plafond du rôle ∧ plafond du
    modèle, marge de sécurité). Un segment seul au-dessus du budget reste dans
    sa propre fenêtre — le repli par division sur `LlmTruncatedError` est le
    filet : aucune estimation ne borne mathématiquement la verbosité d'un
    modèle. Déterministe : la partition ne dépend que des textes sources et des
    plafonds — le replay d'invalidation la rejoue à l'identique.
    """
    ordered = sorted(segments, key=lambda segment: segment.index)
    if not ordered:
        return ()
    output_caps = [
        value
        for value in (positive_int(role.max_token), positive_int(limits.max_output_tokens))
        if value is not None
    ]
    output_cap = min(output_caps) if output_caps else TRANSLATE_DEFAULT_OUTPUT_CAP
    # Budget de raisonnement effectif (profil `budget_tokens`, explicite ou
    # defaut resolu) : il consomme le meme plafond de sortie que la reponse.
    # Un profil `effort` n'a pas de montant de tokens : aucune reserve (comportement
    # historique), la marge de securite couvre l'incertitude.
    reasoning_reserve = positive_int(role.reasoning_budget) or 0
    budget = int(output_cap * TRANSLATE_OUTPUT_SAFETY_RATIO) - reasoning_reserve
    if budget <= 0:
        raise TranslateWindowingError(
            f"budget de sortie non exploitable : plafond {output_cap} tokens, "
            f"reserve de raisonnement {reasoning_reserve} tokens"
        )
    units: list[tuple[Segment, ...]] = []
    current: list[Segment] = []
    used = 0
    for segment in ordered:
        cost = estimate_output_tokens([segment])
        if current and used + cost > budget:
            units.append(tuple(current))
            current = []
            used = 0
        current.append(segment)
        used += cost
    if current:
        units.append(tuple(current))
    return tuple(units)


def translation_division_key(base_key: str, segment_ids: Sequence[str]) -> str:
    """Clé d'une division de fenêtre (F-7) : plan + composition ordonnée (IDs).

    Même régime que `JudgeBatchPlan.batch_key` : aucune division ne partage la
    clé d'une autre, aucun texte brut n'entre dans le matériau (invariant 1).
    """
    membership = json.dumps(list(segment_ids), ensure_ascii=False, separators=(",", ":"))
    return idempotency_key(base_key, str(TRANSLATE_WINDOWING_VERSION), membership)


def build_translate_messages(
    context: AssembledContext,
    scene: SceneAnalysis,
    translate_prompt: str,
    *,
    target_language: str = "fr",
) -> list[dict[str, str]]:
    """Messages de traduction ; la langue de sortie est déclarée (v3).

    R11 : la forme JSON n'est plus décrite en prose — le transport contraint déjà
    la sortie (schéma strict, `output_mode`) et décrire le schéma dans le prompt
    provoquait un écho du schéma dans les champs de sortie (§2.2).
    """
    target_name = get_profile(target_language).name
    user = (
        f"{context.stable_prefix}\n\n{context.variable_blocks}\n\n"
        f"{scene_to_text(scene)}\n\n"
        f"Langue de sortie : {target_name}.\n"
        "Traduis la fenêtre source (bloc FENÊTRE SOURCE). Réponds UNIQUEMENT avec le JSON."
    )
    return [{"role": "system", "content": translate_prompt}, {"role": "user", "content": user}]


async def translate_window(
    gateway: LlmGateway,
    session: AsyncSession,
    context: AssembledContext,
    scene: SceneAnalysis,
    *,
    translate_prompt: str,
    prompt_version: str,
    analyst_model: str,
    translator_model: str,
    reasoning_effort: str | None = None,
    target_language: str = "fr",
    bible_version: int | None = None,
    call_context: CallContext | None = None,
) -> dict[str, str]:
    """Traduit la fenêtre ; retourne {segment_id: texte cible}.

    `reasoning_effort` est l'escalade d'effort de la fenêtre difficile (C2.2) ;
    elle est déjà reflétée par `translator_model` (spec effectif) dans la clé —
    l'override ne fait qu'appliquer le levier côté requête. Les IDs sont validés
    avant toute persistance ; une seconde requête bornée ne vise que les manquants.

    F-7 : la fenêtre est d'abord tentée en une passe ; sur `LlmTruncatedError`
    (replays épuisés), elle est **divisée en deux** et chaque moitié reprend
    avec sa propre clé (`translation_division_key`) — un chapitre long ne
    échoue plus entièrement ; une unité indivisible re-lève la troncature.

    Frontiere d'etape : la session est commitee avant chaque reprise et chaque
    partie divisee (les lignes `llm_calls` deja flushees sont validees). Elle
    doit donc etre dediee a la traduction et configuree avec
    `expire_on_commit=False` (comme `make_session_factory`). Une unite en
    echec ne laisse aucune ligne `translations` : seuls les journaux des
    unites terminees restent acquis (reprise).
    """
    return await _translate_divided(
        gateway,
        session,
        context,
        scene,
        segment_ids=list(context.window.segment_ids),
        base_key=translation_key(
            context, analyst_model, translator_model, translate_prompt=translate_prompt
        ),
        windowing_key=None,
        translate_prompt=translate_prompt,
        prompt_version=prompt_version,
        translator_model=translator_model,
        reasoning_effort=reasoning_effort,
        target_language=target_language,
        bible_version=bible_version,
        call_context=call_context,
    )


async def translate_segment_proposal(
    gateway: LlmGateway,
    session: AsyncSession,
    context: AssembledContext,
    scene: SceneAnalysis,
    *,
    key: str,
    translate_prompt: str,
    prompt_version: str,
    analyst_model: str,
    translator_model: str,
    reasoning_effort: str | None = None,
    target_language: str = "fr",
    bible_version: int | None = None,
    call_context: CallContext | None = None,
) -> tuple[str, LlmCall]:
    """Une passe de traduction sur **un** segment, pour une proposition IA.

    Même prompt et même sortie structurée que la production ; aucune
    persistance de traduction n'est faite par la couche appelante. `key` est
    fournie par l'appelant (IDs, versions, empreintes — jamais de texte brut) :
    une demande répétée est servie par le cache d'idempotence du gateway. Une
    réponse qui omet le segment est rejouée **une fois** sous une clé dérivée
    (même régime borné que `_translate_call`), puis échoue explicitement.

    Frontiere d'etape : la session est commitee avant la reprise, apres
    validation de la ligne `llm_calls` du premier appel. Elle doit donc etre
    dediee a cette proposition et configuree avec `expire_on_commit=False`.
    """
    segment_ids = list(context.window.segment_ids)
    if len(segment_ids) != 1:
        raise ValueError("proposition IA : un seul segment attendu")
    segment_id = segment_ids[0]
    messages = build_translate_messages(
        context, scene, translate_prompt, target_language=target_language
    )
    plan = CallPlan(
        role="translator",
        messages=messages,
        key=key,
        reasoning_effort=reasoning_effort,
    )
    output, call = await gateway.complete_resilient(
        session=session,
        plan=plan,
        schema=TranslationOutput,
        prompt_version=prompt_version,
        bible_version=bible_version,
        replays=[thinking_replay(plan)],
        call_context=call_context,
    )
    validated = validate_translation_output(segment_ids, output)
    _log_alignment_anomalies(validated)
    if segment_id not in validated.translations:
        retry_messages = [dict(message) for message in messages]
        retry_messages[-1]["content"] += (
            "\n\nLa réponse précédente était incomplète. "
            "Traduis uniquement le segment manquant, identifié par : "
            + segment_id
            + ". Ne renvoie aucun autre segment."
        )
        retry_plan = CallPlan(
            role="translator",
            messages=retry_messages,
            key=idempotency_key(
                "ai-proposal-missing",
                key,
                prompt_version,
                translator_model,
                analyst_model,
                segment_id,
            ),
            reasoning_effort=reasoning_effort,
        )
        # Frontiere d'etape : la ligne `llm_calls` du premier appel est
        # flushee. On la commit avant l'appel de reprise, sinon le verrou
        # d'ecriture SQLite est tenu pendant tout le second appel. Seule la
        # provenance du journal est commitee ; la proposition n'est pas
        # persistee ici.
        await session.commit()
        retry_output, retry_call = await gateway.complete_resilient(
            session=session,
            plan=retry_plan,
            schema=TranslationOutput,
            prompt_version=prompt_version,
            bible_version=bible_version,
            replays=[thinking_replay(retry_plan)],
            call_context=call_context,
        )
        retried = validate_translation_output([segment_id], retry_output)
        _log_alignment_anomalies(retried)
        validated.translations.update(retried.translations)
        call = retry_call
    text = validated.translations.get(segment_id)
    if text is None:
        raise LlmResponseError(
            f"proposition IA : segment {segment_id} absent de la sortie du traducteur"
        )
    return text, call


async def _translate_divided(
    gateway: LlmGateway,
    session: AsyncSession,
    context: AssembledContext,
    scene: SceneAnalysis,
    *,
    segment_ids: list[str],
    base_key: str,
    windowing_key: str | None,
    translate_prompt: str,
    prompt_version: str,
    translator_model: str,
    reasoning_effort: str | None,
    target_language: str,
    bible_version: int | None,
    call_context: CallContext | None = None,
) -> dict[str, str]:
    """Traduit un sous-ensemble ; division par deux sur `LlmTruncatedError` (F-7).

    Repli par division (modèle `plan_judge_batches`) : chaque moitié est un
    appel **différent**, avec sa propre clé — la composition ordonnée des IDs
    entre dans le matériau (jamais de texte brut, invariant 1). La continuité
    reste celle de la fenêtre parente (le `context_hash` aussi : les lignes
    sont persistées sous la fenêtre de traduction, pas sous la division).
    """
    key = windowing_key or base_key
    sub_context = (
        context
        if segment_ids == list(context.window.segment_ids)
        else slice_context(context, segment_ids)
    )
    try:
        return await _translate_call(
            gateway,
            session,
            sub_context,
            scene,
            key=key,
            translate_prompt=translate_prompt,
            prompt_version=prompt_version,
            translator_model=translator_model,
            reasoning_effort=reasoning_effort,
            target_language=target_language,
            bible_version=bible_version,
            call_context=call_context,
        )
    except LlmTruncatedError:
        if len(segment_ids) < 2:
            raise
        half = len(segment_ids) // 2
        logger.warning(
            "sortie tronquée : division de la fenêtre (%d segments) en deux moitiés",
            len(segment_ids),
        )
        # Frontiere d'etape : la tentative tronquee a deja flushe sa ligne
        # `llm_calls`. On la commit avant que la premiere partie ne lance son
        # propre appel LLM, pour ne pas tenir le verrou d'ecriture SQLite.
        await session.commit()
        results: dict[str, str] = {}
        for part in (segment_ids[:half], segment_ids[half:]):
            results.update(
                await _translate_divided(
                    gateway,
                    session,
                    context,
                    scene,
                    segment_ids=part,
                    base_key=base_key,
                    windowing_key=translation_division_key(base_key, part),
                    translate_prompt=translate_prompt,
                    prompt_version=prompt_version,
                    translator_model=translator_model,
                    reasoning_effort=reasoning_effort,
                    target_language=target_language,
                    bible_version=bible_version,
                    call_context=call_context,
                )
            )
            # Commit par partie : l'appel LLM suivant ne doit pas tourner
            # pendant que la ligne de journal de cette partie tient le verrou.
            # Les parties precedentes restent commitees (reprise) ; un echec
            # ulterieur ne persiste aucune ligne `translations`, seulement la
            # provenance du journal.
            await session.commit()
        return results


async def _translate_call(
    gateway: LlmGateway,
    session: AsyncSession,
    context: AssembledContext,
    scene: SceneAnalysis,
    *,
    key: str,
    translate_prompt: str,
    prompt_version: str,
    translator_model: str,
    reasoning_effort: str | None,
    target_language: str,
    bible_version: int | None,
    call_context: CallContext | None = None,
) -> dict[str, str]:
    """Une passe de traduction (une clé) : appel, validation, rejeu des manquants."""
    messages = build_translate_messages(
        context, scene, translate_prompt, target_language=target_language
    )
    plan = CallPlan(
        role="translator",
        messages=messages,
        key=key,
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
    validated = validate_translation_output(context.window.segment_ids, output)
    _log_alignment_anomalies(validated)
    if not validated.missing_ids:
        return validated.translations

    logger.warning(
        "traduction incomplète : segments manquants=%s ids reçus=%s",
        validated.missing_ids,
        [item.id for item in output.translations],
    )
    retry_messages = [dict(message) for message in messages]
    retry_messages[-1]["content"] += (
        "\n\nLa réponse précédente était incomplète. "
        "Traduis uniquement les segments manquants, identifiés par : "
        + ", ".join(validated.missing_ids)
        + ". Ne renvoie aucun autre segment."
    )
    retry_plan = CallPlan(
        role="translator",
        messages=retry_messages,
        key=idempotency_key(
            "translate-missing",
            key,
            prompt_version,
            translator_model,
            *validated.missing_ids,
        ),
        reasoning_effort=reasoning_effort,
    )
    # Frontiere d'etape : la ligne `llm_calls` du premier appel est flushee.
    # On la commit avant l'appel de reprise, sinon le verrou d'ecriture SQLite
    # est tenu pendant tout le second appel. Seule la provenance du journal est
    # commitee ; les lignes `translations` sont persistees par l'appelant apres
    # le retour de tous les appels LLM.
    await session.commit()
    retry_output, _retry_call = await gateway.complete_resilient(
        session=session,
        plan=retry_plan,
        schema=TranslationOutput,
        prompt_version=prompt_version,
        bible_version=bible_version,
        replays=[thinking_replay(retry_plan)],
        call_context=call_context,
    )
    retried = validate_translation_output(validated.missing_ids, retry_output)
    _log_alignment_anomalies(retried)
    validated.translations.update(retried.translations)
    return validated.translations
