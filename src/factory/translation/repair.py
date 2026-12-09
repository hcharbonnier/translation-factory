"""Targeted repair (`translator` role): faulty segments only.

Only modifies the flagged segments (invariant 5: targeted repair, no systematic
rewriting). Bible terms remain mandatory. Up to `MAX_REPAIR_ATTEMPTS` **repair
rounds** (attempts numbered 1..`MAX_REPAIR_ATTEMPTS`): if the first does not fix
the defect, a second round retries, never a third.

F-5: the messages carry the **full frame of the translation pass** - stable
prefix, arc, entities, continuity, **scene analysis**, then the faulty segments
with their **neighborhood +-2** (source + current translation). The `goal`
differentiates repair ("fix the defect") from targeted re-translation W4
(`retranslate_segments`: "another formulation, same fidelity") - two distinct
requests, two distinct keys.

Idempotent: key on the `context_hash` + faulty segments + defects + attempt
+ model + `goal` + **fingerprint of the rendered scene block** + **fingerprint of
the rendered neighboring translations** (injected neighbor IDs and hash of their
text, never the raw text). The defect digest carries only **IDs and categories**
(segment, category, severity, names of failing checks) - never the judge's free
description (LLM text, non-deterministic from one pass to another); the
persistence row key derives from the **same pre-repair material** as the call
key, plus the segment ID (invariant 1 and invariant 6).

The same mechanism serves the **second chance** attempt for flagged segments
(`repair_window(role=SECOND_CHANCE_ROLE, key_namespace="second_chance")`): same
targeting by issues, but a dedicated model (role
`second_chance_translator`) and keys `second_chance_key` / `second_chance_row_key`.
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

# Maximum number of repair rounds (attempts numbered 1..N).
MAX_REPAIR_ATTEMPTS = 2


@dataclass(frozen=True)
class TermConstraint:
    """Bible decision passed to a guided term-gap repair.

    `source_form` -> `target_form` is the **exact** decision (invariant 2): it is
    rendered in the prompt and verified in the output after the repair. `mode` is
    the profile match mode (`term_check.mode_for`, value of `MatchMode`):
    characters and places in `exact`, concepts in `preferred`.
    """

    source_form: str
    target_form: str
    mode: str = "inflectable"


def _term_constraints_digest(
    constraints: Mapping[str, Sequence[TermConstraint]] | None,
    segment_ids: Sequence[str],
) -> str:
    """Deterministic fingerprint of the constraints rendered for an attempt.

    The source/target forms are bible decisions (already covered by the
    `context_hash`), but the subset of constrained segments and the mode are part
    of the message: an added or removed constraint replays the attempt (invariant
    6). Never translation text.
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


#: Goal of a guided attempt (F-5): `repair` = fix the flagged defect;
#: `reformulate` = targeted re-translation (W4) - another formulation, same fidelity.
RepairGoal = Literal["repair", "reformulate"]

#: Prohibition of addition and omission, common to the repair instructions.
#: Observation w008: the strict reprise of the imposed term (`p00075`) had added a
#: clause ("... that is what the Old Man made me swear."), flagged `critical`
#: in accuracy by the advisory judge. The only modifiable portion is the faulty
#: portion (imposed term, variant, number); everything else in the segment is
#: kept identical.
NO_ADDITION_RULE = (
    "Add nothing, omit nothing, do not add any clause, parenthetical remark or "
    "explanation, do not reorder; keep all other words and sentence "
    "boundaries. Only the faulty portion (imposed term, variant, "
    "number) may change."
)

#: Version of the **message format** of repair (pattern `JUDGE_MESSAGE_VERSION`).
#: The format (injected context blocks) appears in the key only through this
#: constant: changing it replays every attempt (never a replay of a repair
#: produced with another message format - invariant 6). v2 adds to the entities
#: block the stable prefix (style, bible core), the arc, the continuity and the
#: direct neighbors of the faulty segments (observation step 2: repair blind to
#: style/neighborhood introduced defects). v3 (F-5) adds the scene analysis (full
#: frame of the translation pass), extends the neighborhood to +-2 segments with
#: their current translation, and opens the `reformulate` goal (targeted
#: re-translation: another formulation, same fidelity). v4 (term enforcement)
#: adds the exact decisions block (`source -> target`) and the strict reprise of
#: `term_variant`. v5 (w008) forbids any addition/omission in the repair
#: instruction: the strict reprise can no longer reformulate "the rest of the
#: sentence", which had introduced a clause (`critical` judge). The preservation
#: rule is rendered in the message, so the message version replays the attempts.
ATTEMPT_MESSAGE_VERSION = 5


def load_repair_prompt(prompts_dir: str | Path, version: str) -> str:
    """Repair prompt, constraints fragment included (F2, R7).

    The `__TRANSLATE_CONSTRAINTS__` fragment is shared with `translate.md`: repair
    carries the **same** constraints (inline markup, straight quotes, rhythm) as
    the translation pass - without them, it reintroduced defects that a second
    round then had to fix.
    """
    path = Path(prompts_dir) / version / REPAIR_PROMPT_FILE
    return expand_constraints(path.read_text(encoding="utf-8"), prompts_dir, version)


def _issues_digest(failed_ids: list[str], issues: list[QaIssue], failures: list[DeterministicCheck]) -> str:
    """Deterministic digest of the defects: stable IDs + categories, never free text.

    `QaIssue.description` is excluded (invariant 1): it is the formulation of the
    first flagging pass, a function of the seed rotation - two identical sets of
    defects (same segments, categories, severities, checks) must share the same
    key.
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
    """Neighbor IDs rendered for a segment (message order, shared dedup)."""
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
    """Fingerprint of the rendered neighbors (IDs + translation text), never raw.

    The repair message injects the current translations of the neighbors
    (message window): a variation of this block with a constant identity key
    must replay the attempt (invariant 6). `None` (no window) remains a marker
    distinct from a window without neighbors.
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
    """Fingerprint of the scene block **as rendered** in the message (F-5).

    Same regime as `judge_key` (B-7): the block actually injected enters the key,
    never the object nor the raw text. `None` (no block) and an empty scene
    (bare block `== SCENE ANALYSIS ==`) are **not** equivalent here - and do not
    render the same message: the fingerprints differ, as they should. Without it,
    a renewed scene analysis (edit of `scene.md`, new revelation) let a served
    attempt produced with another block.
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
    """Idempotency key of a guided attempt (repair **or** second chance).

    `namespace` separates the two mechanisms (`"repair"` / `"second_chance"`):
    the same defect material processed by the translator then by the second
    chance model produces two distinct keys (and two `translations` rows). With
    `segment_id`, the key becomes a row key (per segment). The **content**
    fingerprint of the repair prompt (`repair_prompt`, expanded constraints
    fragment included) enters the key: an in-place edit of
    `prompts/{version}/repair.md` replays the attempt (invariant 6, section 6.1).
    F-5: the `goal` (fix vs reformulate) and the rendered scene block enter the
    material - two different requests are two calls, never a replay. The rendered
    neighborhood (IDs + hash of injected translations) also enters the material:
    an edit of a neighbor replays the attempt (invariant 6). The term decisions
    (`term_constraints_by_segment`) and the `strict` reprise mark also enter: an
    exact constraint or a stricter reprise is never served by the cache of a
    previous attempt.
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
    """Idempotency key of a repair round (LLM call, per window).

    `failed_ids`, `issues` and `failures` are the **pre-repair** material of the
    round: the row key (`repair_row_key`) derives from it, plus the segment ID -
    never post-repair QA.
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
    """Idempotency key of a repair row (per segment, UNIQUE in the database).

    Material of the call key (`repair_key`) + `segment_id`: the row and the call
    share the same pre-repair inputs, so a divergent replay persists the text
    from the cached call.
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
    """Idempotency key of the second chance attempt (LLM call, per window).

    Like `repair_key`, but in the `second_chance` namespace: the spec of the
    dedicated role (`second_chance_translator`) and the attempt index enter the
    key (invariant 6) - the same defect material re-translated by the second
    chance model is **another** call, never a replay of the repair.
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
    """Idempotency key of a second chance row (per segment, UNIQUE in the database).

    Material of the call key (`second_chance_key`) + `segment_id`: the row
    carries the spec that actually produced it (invariant 9) and the attempt
    index (`attempt = max + 1`, `persist.next_attempt`).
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
    """Key of the **second targeted call** for the scene at-risk segments (F-9).

    `scene.risk_segments` is known before the translation pass but after the
    context assembly: the escalated spec cannot enter the `context_hash` of the
    initial pass. The second call is therefore a distinct guided attempt
    (namespace `scene_risk`, goal `reformulate`, empty defect material) - never
    a replay of the QA repair.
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
    """Row key of the second targeted call (provenance of the published text, F-9)."""
    return _attempt_key(
        "scene_risk", context, failed_ids, issues, failures, attempt, translator_model, segment_id,
        repair_prompt=repair_prompt, scene=scene, goal=goal,
        window=window, translations=translations,
        term_constraints_by_segment=term_constraints_by_segment, strict=strict,
    )


#: Construction of the call keys per namespace: `repair_window` goes through the
#: public API (`repair_key` / `second_chance_key` / `scene_risk_key`), never
#: `_attempt_key` directly - the key contract pinned by the tests is the one
#: executed in production. An unknown namespace is an error (never a silent
#: fallback).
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
    """Call key of a guided attempt, delegated to the namespace's public builder."""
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
    """Repair messages; the output language is declared (v4) and the segments
    suspected by deterministic checks are named.

    Since `ATTEMPT_MESSAGE_VERSION` 2, the frame is **that of the translation
    pass**: stable prefix (instructions, style guide, bible core), arc block,
    entities (decisions + address matrix), continuity - then the faulty segments
    with their **direct neighbors** (source + current translation, "do not
    modify"). Without this frame, repair fixed the flagged defect while breaking
    the style, politeness or register consistency it could not see (observation
    step 2, split test).

    `ATTEMPT_MESSAGE_VERSION` 3 (F-5) adds the **scene analysis** (the same block
    as the translation pass, after continuity), extends the neighborhood to
    **+-2 segments** with their current translation, and opens `goal`:
    `repair` = "Fix ONLY the listed segments"; `reformulate` (targeted
    re-translation W4) = "another formulation, same fidelity" - the request is
    not the same, so is the idempotency key.

    v4 renders the **exact decisions** of term gaps
    (`term_constraints_by_segment`): source form, target form and the obligation
    of literal presence. `strict=True` marks the single reprise after a first
    repair that did not insert the decided term.

    v5 (w008) adds `NO_ADDITION_RULE` to every repair instruction
    (`goal="repair"`): add nothing, omit nothing, insert no
    clause/incise/explanation, do not reorder, keep sentence boundaries. The
    strict reprise no longer asks to reformulate "the rest of the sentence" -
    that permission had produced the addition flagged `critical`.
    """
    segment_by_id = {s.id: s for s in window.segments}
    failed_set = set(failed_ids)
    rendered_neighbors: set[str] = set()
    ordered_ids = [s.id for s in window.segments]
    issue_by_segment: dict[str, list[str]] = {}
    for issue in issues:
        if issue.segment_id in failed_set:
            issue_by_segment.setdefault(issue.segment_id, []).append(
                f"{issue.category.value}/{issue.severity.value}: {issue.description}"
            )
    failure_labels = [
        f"{c.name} (suspect segments: {', '.join(c.segment_ids)})" if c.segment_ids else c.name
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
        parts.append("== MANDATORY TERMS (bible decision, exact target form) ==")
        for seg_id in failed_ids:
            for constraint in constraints.get(seg_id, ()):
                parts.append(
                    f"[{seg_id}] {constraint.source_form} -> {constraint.target_form}."
                )
        parts.append("")
    if goal == "repair":
        parts.append("== SEGMENTS TO FIX (neighbors for consistency, do not modify) ==")
    else:
        parts.append("== SEGMENTS TO REWORD (neighbors for consistency, do not modify) ==")
    for seg_id in failed_ids:
        seg = segment_by_id.get(seg_id)
        if seg is None:
            continue
        for neighbor_id in _neighbor_ids(
            seg_id, ordered_ids, failed_set, rendered_neighbors
        ):
            neighbor = segment_by_id[neighbor_id]
            parts.append(
                f"[{neighbor_id}] neighbor: {neighbor.source_text} "
                f"-> {translations.get(neighbor_id, '')}"
            )
        parts.append(f"[{seg_id}] source: {seg.source_text}")
        parts.append(f"[{seg_id}] current translation: {translations.get(seg_id, '')}")
        for desc in issue_by_segment.get(seg_id, []):
            parts.append(f"[{seg_id}] defect: {desc}")
        for constraint in constraints.get(seg_id, ()):
            parts.append(
                f"[{seg_id}] imposed term: {constraint.source_form} -> "
                f"\"{constraint.target_form}\" (exact target form mandatory)"
            )
    if failure_labels:
        parts.append(f"Failing deterministic checks: {', '.join(failure_labels)}")
    parts.append("")
    if goal == "repair":
        instruction = "Fix ONLY the listed segments."
    else:
        instruction = (
            "Reword ONLY the listed segments: another formulation, same fidelity "
            "(same information, same style, same length)."
        )
    if constraints:
        instruction = (
            "Each listed translation MUST literally contain the target form of the "
            "imposed term for its segment (no variant, no synonym). "
            + instruction
        )
        if strict:
            instruction = (
                "STRICT REPRISE: the previous attempt did not insert the imposed term. "
                "Insert it now as written, without reformulating the rest of the sentence: "
                "change only what is strictly necessary to insert it. "
                + instruction
            )
    if goal == "repair":
        instruction = instruction + " " + NO_ADDITION_RULE
    instruction = instruction + " Respond ONLY with the JSON."
    parts.append(f"Output language: {target_name}.\n{instruction}")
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
    """Repair the faulty segments; return {segment_id: corrected text}.

    **Guided** attempt, never free rewriting: the judge issues and the
    deterministic checks target the segments to re-translate. `attempt`: the
    attempt number (repair rounds 1..`MAX_REPAIR_ATTEMPTS`, or the `max + 1`
    index of second chance). `reasoning_effort` carries the effort escalation
    (C2.2): hard window and/or `scene.risk_segments` - already reflected by
    `translator_model` (effective spec) in the key.

    `role` / `key_namespace` reuse the same mechanism for second chance
    (`role=SECOND_CHANCE_ROLE`, `key_namespace="second_chance"`): the role is
    logged as-is in `llm_calls` (invariant 9) and the idempotency key remains in
    its namespace (`second_chance_key`), with the dedicated role spec and the
    attempt index (invariant 6).

    `scene` carries the scene analysis of the window (F-5) - the same block as
    the translation pass; `goal="reformulate"` asks for an **other formulation
    at equal fidelity** (targeted re-translation W4) instead of fixing a defect.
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
