"""Strong translation pass (`translator` role): output `[{id, target}]`.

Direct source-to-target translation (invariant 4), reasoning, low temperature,
structured JSON schema output, per-segment alignment. Bible terms are mandatory
(invariant 2). Idempotent: key on the `context_hash` + model.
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

#: Translation constraints fragment, shared by `translate.md` and `repair.md`.
#:
#: F2: repair had to follow "the same rules as the translation pass" without
#: carrying them - it therefore reintroduced defects (lost markup, typographic
#: quotes) that deterministic checks then flagged. A single versioned fragment:
#: the two prompts can no longer drift.
CONSTRAINTS_PROMPT_FILE = "translate-constraints.md"

#: Inclusion token of the fragment in the prompts (`translate.md`, `repair.md`).
CONSTRAINTS_TOKEN = "__TRANSLATE_CONSTRAINTS__"

# --- F-7: adaptive windowing of translation ---

#: Version of the sub-window split: enters the division keys, a rule change
#: never reuses an old result.
TRANSLATE_WINDOWING_VERSION = 1

#: JSON envelope per translated segment (key, structural punctuation).
TRANSLATE_OUTPUT_SEGMENT_OVERHEAD_TOKENS = 64
#: The target can be longer than the source (han -> latin: x3-5 in characters,
#: ~1x in estimated tokens) - margin taken here.
TRANSLATE_OUTPUT_EXPANSION = 1.5
#: Safety margin on the output cap.
TRANSLATE_OUTPUT_SAFETY_RATIO = 0.8
#: Fallback when neither the role nor the model publishes an output cap.
TRANSLATE_DEFAULT_OUTPUT_CAP = 16_384


class TranslateWindowingError(ValueError):
    """The translator output budget is not usable (config)."""

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ValidatedTranslation:
    """Validated output before any dictionary construction (A-3).

    The first occurrence of a valid ID is kept; duplicates and invented IDs
    remain visible for the report instead of being silently overwritten.
    """

    translations: dict[str, str]
    missing_ids: list[str]
    duplicate_ids: list[str]
    extra_ids: list[str]


def normalize_segment_id(value: str) -> str:
    """Normalize a received ID: alignment tolerance, never content.

    A model that returns IDs **in brackets** - the visual form `[id]` of the
    source, observed on `gemini-3.1-pro` (30/10, A/B bench) - is matched after
    removing the brackets. D-J11: gemini sometimes **annotates** the key with a
    `|type` suffix (observed chapter 12 of the bench, e.g.
    `[wpilot.c0012.p00005|dialogue]`); a segment ID never contains `|`
    (`WORK_ID_PATTERN` `[A-Za-z0-9_-]`), only the prefix before the first `|`
    is kept. IDs remain IDs: no transformation of translation text is allowed
    here.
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
    """Filter a structured output on the window IDs, without text as key.

    Received IDs pass through `normalize_segment_id` (brackets tolerated) before
    matching; the first occurrence of a valid ID is kept, duplicates and invented
    IDs remain visible (`_log_alignment_anomalies`).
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
    """Translation constraints fragment (`prompts/{version}/translate-constraints.md`)."""
    path = Path(prompts_dir) / version / CONSTRAINTS_PROMPT_FILE
    return path.read_text(encoding="utf-8").strip()


def expand_constraints(prompt_text: str, prompts_dir: str | Path, version: str) -> str:
    """Expand `__TRANSLATE_CONSTRAINTS__` in a prompt.

    Without the token, the text is returned unchanged (frozen v1-v3 prompts).
    With the token, the fragment must exist: a prompt never leaves with a bare
    token.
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
    """Idempotency key of the translation pass (LLM call, per window).

    The `context_hash` already captures the window, entities, continuity, bible
    version, prompt version and translator model; the analyst model is added
    (the scene analysis conditions translation) along with the **content**
    fingerprint of the effective prompt (`translate_prompt`, expanded constraints
    fragment included): an in-place edit of `prompts/{version}/` re-translates
    (invariant 6, section 6.1) - never raw text in the key, only this digest.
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
    """Idempotency key of a translation row (per segment, UNIQUE in the database).

    Material of the call key (`translation_key`) + `segment_id` - including the
    prompt content fingerprint: the row cannot survive an edit of the prompt
    under which it was not produced.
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
    """Estimated output tokens of a window (source x expansion + envelope)."""
    return sum(
        int(_estimated_output_tokens(segment.source_text) * TRANSLATE_OUTPUT_EXPANSION)
        + TRANSLATE_OUTPUT_SEGMENT_OVERHEAD_TOKENS
        for segment in segments
    )


def plan_translation_windows(
    segments: Sequence[Segment], *, role: RoleConfig, limits: ModelWindowLimits
) -> tuple[tuple[Segment, ...], ...]:
    """A priori split of translation sub-windows (F-7).

    Model `plan_judge_batches`: segments are packed in order as long as the
    **estimated output** stays under the budget (role cap AND model cap, safety
    margin). A single segment above the budget remains in its own window - the
    division fallback on `LlmTruncatedError` is the net: no estimate
    mathematically bounds a model's verbosity. Deterministic: the partition
    depends only on the source texts and caps - the invalidation replay replays
    it identically.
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
    # Effective reasoning budget (`budget_tokens` profile, explicit or resolved
    # default): it consumes the same output cap as the response. An `effort`
    # profile has no token amount: no reserve (historical behavior), the safety
    # margin covers the uncertainty.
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
    """Key of a window division (F-7): plan + ordered composition (IDs).

    Same regime as `JudgeBatchPlan.batch_key`: no division shares another's key,
    no raw text enters the material (invariant 1).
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
    """Translation messages; the output language is declared (v3).

    R11: the JSON form is no longer described in prose - the transport already
    constrains the output (strict schema, `output_mode`) and describing the
    schema in the prompt caused the schema to echo in the output fields
    (section 2.2).
    """
    target_name = get_profile(target_language).name
    user = (
        f"{context.stable_prefix}\n\n{context.variable_blocks}\n\n"
        f"{scene_to_text(scene)}\n\n"
        f"Output language: {target_name}.\n"
        "Translate the source window (SOURCE WINDOW block). Respond ONLY with the JSON."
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
    """Translate the window; return {segment_id: target text}.

    `reasoning_effort` is the effort escalation of the hard window (C2.2); it is
    already reflected by `translator_model` (effective spec) in the key - the
    override only applies the lever on the request side. IDs are validated before
    any persistence; a second bounded request targets only the missing ones.

    F-7: the window is first attempted in one pass; on `LlmTruncatedError`
    (replays exhausted), it is **split in two** and each half resumes with its own
    key (`translation_division_key`) - a long chapter no longer fails entirely;
    an indivisible unit re-raises the truncation.

    Step boundary: the session is committed before each resume and each divided
    part (already flushed `llm_calls` rows are validated). It must therefore be
    dedicated to translation and configured with `expire_on_commit=False` (like
    `make_session_factory`). A failing unit leaves no `translations` row: only
    the logs of completed units remain acquired (resume).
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
    """One translation pass on **one** segment, for an AI proposal.

    Same prompt and same structured output as production; no translation
    persistence is done by the calling layer. `key` is provided by the caller
    (IDs, versions, fingerprints - never raw text): a repeated request is served
    by the gateway idempotency cache. A response that omits the segment is
    replayed **once** under a derived key (same bounded regime as
    `_translate_call`), then fails explicitly.

    Step boundary: the session is committed before the resume, after validation
    of the `llm_calls` row of the first call. It must therefore be dedicated to
    this proposal and configured with `expire_on_commit=False`.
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
            "\n\nThe previous response was incomplete. "
            "Translate only the missing segment, identified by: "
            + segment_id
            + ". Return no other segment."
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
        # Step boundary: the `llm_calls` row of the first call is flushed. It is
        # committed before the resume call, otherwise the SQLite write lock is
        # held during the whole second call. Only the log provenance is
        # committed; the proposal is not persisted here.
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
    """Translate a subset; split in two on `LlmTruncatedError` (F-7).

    Division fallback (model `plan_judge_batches`): each half is a **different**
    call, with its own key - the ordered composition of IDs enters the material
    (never raw text, invariant 1). Continuity remains that of the parent window
    (so does the `context_hash`: rows are persisted under the translation
    window, not under the division).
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
        # Step boundary: the truncated attempt has already flushed its
        # `llm_calls` row. It is committed before the first part launches its own
        # LLM call, to avoid holding the SQLite write lock.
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
            # Commit per part: the next LLM call must not run while this part's
            # log row holds the lock. Previous parts remain committed (resume);
            # a later failure persists no `translations` row, only the log
            # provenance.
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
    """One translation pass (one key): call, validation, replay of the missing ones."""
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
        "\n\nThe previous response was incomplete. "
        "Translate only the missing segments, identified by: "
        + ", ".join(validated.missing_ids)
        + ". Return no other segment."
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
    # Step boundary: the `llm_calls` row of the first call is flushed. It is
    # committed before the resume call, otherwise the SQLite write lock is held
    # during the whole second call. Only the log provenance is committed; the
    # `translations` rows are persisted by the caller after all LLM calls return.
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
