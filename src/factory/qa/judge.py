"""Multi-pass MQM judge (invariant 5, stage 2): localized grid + aggregation.

The `judge` role uses a model family different from the translator (self-preference
bias). It localizes defects without translating or rewriting.

C2.1: N independent passes (default 3, reinforced mode 10) with distinct
seeds (rotating inspection angle), aggregated **without loss** (B-4):
vote key `(segment_id, category)` - **one vote per key and per pass**, duplicates
within a pass vote only once; the retained severity is the **max** of the flagging
passes and the description that of the first pass that flags; **median score**
(confidence). An outcome survives if a strict majority of passes flags it, or -
conservation floor - if it is `critical` and seen by at least
`JUDGE_CONFIRM_FLOOR_DEFAULT` pass (2 in reinforced mode): kept outside the
majority, it is marked `needs_confirmation` and the **dedicated confirmation
pass** decides (confirms or infirms, with citation) before any repair.
`minor`/`cosmetic` in minority always fall. A `critical`/`major` severity carried
by a **minority of passes** is also marked for confirmation, even on a majority
key (section 9: "confirmation limited to critical/major with minority of
passes").

B-7: the judge receives the extended context - **arc** (`blocks[1]`),
**continuity** (`blocks[3]`) and **compact** scene analysis (batch speakers,
register) - the variable elements the translator already saw and without which
the judge could only score overall consistency with the window in view.

Idempotent: one key per pass (`context_hash` + translation fingerprint + judge
model + pass index + **total number of passes** + **fingerprint of the seed
table** + **prompt content fingerprint** + **message format version** +
**fingerprint of the compact scene block**). Messages carry
"(pass i/N)" and the pass seed: changing the pass count or editing the seeds or
the message format changes the prompt -> changes the key (invariant 6, no more
replay from cache under another prompt). The prompt content fingerprint makes the
in-place edit of `prompts/{version}/judge.md` exactly as visible as a version
change (section 6.1 of the quality plan). Models pinned in provenance: each pass
carries the effective judge spec (`JudgePass.judge_model`), persisted with the
result - the provider version drift of a model name remains traceable (invariant
9).

Seeds: at least one per pass of reinforced mode (`JUDGE_PASSES_REINFORCED`),
without redundant modulo (twin passes would inflate the majority). The pass count
is defined once - `qa.judge` - and imported by `config.Settings` (single source).

Anti-loop guard: the output of a pass is bounded (`sanitize_judge_result`) - a
degenerate generation that repeats the same issue dozens of times is an artifact,
not a signal; without this guard, a truncated output is "salvaged" by the adapter
and produces a **false verdict** silently accepted.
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
# Single source of pass counts (imported by `config.Settings`).
JUDGE_PASSES_DEFAULT = 3
JUDGE_PASSES_REINFORCED = 10

#: Version of the **message format** of the judge (`build_judge_messages`).
#:
#: B-7: the judge receives the extended context - arc block (`blocks[1]`),
#: continuity block (`blocks[3]`) and **compact** scene analysis (batch speakers,
#: register). These contents are covered by the `context_hash` (arc, continuity:
#: refs + versions + hashed verbatim lines) or by the dedicated scene fingerprint,
#: but the **structure** of the message belongs to the code: this version enters
#: `judge_key` so that a verdict cached by the old format is never replayed by
#: the new one (invariant 6).
#:
#: - `1` = historical format: style guide, summaries, entities, window,
#:   candidate translation;
#: - `2` = B-7: + arc, continuity, compact scene analysis.
JUDGE_MESSAGE_VERSION = 2

#: Conservation floor (B-4): a `critical` seen by at least one pass
#: (two in reinforced mode, where an isolated pass is too noisy) survives the
#: minority, marked `needs_confirmation` - the dedicated confirmation pass
#: decides before repair. Beyond the default mode, the floor rises.
JUDGE_CONFIRM_FLOOR_DEFAULT = 1
JUDGE_CONFIRM_FLOOR_REINFORCED = 2

# Distinct seeds per pass: rotating inspection angle (deterministic).
# The pass index enters the messages and the key - each pass is an independent,
# reproducible evaluation, properly cached. One seed per pass of reinforced mode
# at minimum: `judge_window` refuses a `passes` greater than the number of seeds
# rather than recycling an angle. B-4: the first 3 seeds (default mode) cover
# accuracy+completeness, terminology+names, residuals+fluency - source residuals
# are no longer relegated to the end of the table (observation A5).
_JUDGE_SEEDS = (
    "First angle: accuracy of meaning and completeness (omissions, additions, mistranslations, "
    "truncated segments, abandoned sentences), then the other axes.",
    "First angle: terminology and consistency of proper names (strict respect of "
    "bible decisions, titles, names), then the other axes.",
    "First angle: source-language residuals and target-language fluency "
    "(untranslated words, false friends, readability), then the other axes.",
    "First angle: style and register (voice, tone, dialogue), then the other axes.",
    "First angle: inter-segment consistency (transitions, chronology), then the other axes.",
    "First angle: punctuation and dialogue typography, then the other axes.",
    "First angle: politeness and address marks, then the other axes.",
    "First angle: numbers, units and cultural references, then the other axes.",
    "First angle: sentence structure (syntactic calques from the source), then the other axes.",
    "First angle: local conventions (dates, formats, units) and fit to the target audience "
    "(expected reading register), then the other axes.",
)

#: Pass cap = **distinct** seeds: `judge_window` refuses to go beyond (never two
#: twin passes). Single source of the bounds accepted by `config.Settings` and the
#: `SETTING_SCHEMAS` registry - two divergent bounds would let a value be set that
#: execution would refuse.
JUDGE_PASSES_MAX = len(_JUDGE_SEEDS)


def load_judge_prompt(prompts_dir: str | Path, version: str) -> str:
    path = Path(prompts_dir) / version / JUDGE_PROMPT_FILE
    return path.read_text(encoding="utf-8")


def load_judge_confirm_prompt(prompts_dir: str | Path, version: str) -> str | None:
    """Confirmation prompt (B-4) from `prompts/{version}/judge_confirm.md` (None if absent).

    Pattern `load_namer_prompt`: versions before the introduction of the file
    have no dedicated confirmation - defects kept outside the majority are then
    kept without arbitration (never discarded by default).
    """
    path = Path(prompts_dir) / version / JUDGE_CONFIRM_PROMPT_FILE
    if not path.is_file():
        return None
    return path.read_text(encoding="utf-8")


def _translations_digest(translations: dict[str, str]) -> str:
    payload = json.dumps(sorted(translations.items()), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _seeds_digest() -> str:
    """Fingerprint of the seed table: any edit of the angles re-judges."""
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
    """Idempotency key of a judge pass.

    `context_hash` + translation fingerprint + effective judge spec + pass index
    (C2.1: one key per pass) + total number of passes + fingerprint of the seed
    table + **prompt content fingerprint** (`judge_prompt`) + **message format
    version** (`JUDGE_MESSAGE_VERSION`, B-7) + **fingerprint of the compact scene
    block** (B-7: the block actually rendered for the context segments, never the
    object nor the raw text; `None` and an empty scene give the same fingerprint,
    as they give the same message). The judge spec enters the key: changing model
    or reasoning setting re-judges (invariant 6); changing `passes`, the seeds, the
    message format or the scene does too, since all of it appears in the prompt;
    editing `prompts/{version}/judge.md` in place re-judges likewise (the content
    fingerprint, not the version name alone - section 6.1 of the quality plan).
    Dynamic windowing adds the versioned fingerprint of the plan and the batch;
    fixed mode adds nothing.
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
    """**Compact** scene analysis for the judge (B-7): register, speakers.

    The translator receives the whole analysis (`scene_to_text`: implicits,
    references, at-risk segments); the judge only needs it along the MQM axes it
    scores: the **register** (`style` axis - the `judge.md` grid already refers to
    "the scene" for address marks) and the **speakers** of the batch. Restricted to
    the requested segments - the batch of `judge_window` - in schema order
    (deterministic): nothing to say about these segments -> empty block -> section
    omitted, message unchanged by a silent scene.
    """
    lines: list[str] = ["== SCENE ANALYSIS (compact) =="]
    if scene.register_info:
        lines.append(f"Register: {scene.register_info}")
    wanted = set(segment_ids)
    speakers = [s for s in scene.speakers if s.segment_id in wanted]
    if speakers:
        lines.append("Speakers:")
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
    """Idempotency key of the confirmation pass (B-4).

    Carries `(segment_id, category, prompt version, model)` and the **content**
    fingerprint of the effective confirmation prompt (template + default + texts
    of the segment actually sent - section 6.1 of the quality plan,
    `prompt_fingerprint`, digest **never the raw text**): editing
    `judge_confirm.md` in place, or re-checking a defect on a repaired
    translation, re-confirms; the reformulation of the defect or the segment text
    only enters the key as a digest.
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
    """Judge messages for a pass; the output language is declared (v3).

    The judge receives the **style guide**: it scores the `style` axis of the MQM
    grid ("unsuitable register, inconsistent voice, off tone") and can only
    observe a register gap relative to a reference - without it, this axis was not
    evaluable. It also receives the **work summary** (when the bible carries one):
    without the global diegesis, it can only score a segment's consistency with the
    window in view. Literary series: the **previous work summary** reaches it
    likewise, to score sequel consistency (continuity of the lexicon and diegesis
    from one volume to another).

    B-7 - extended context: **arc** (`blocks[1]`), **continuity** (`blocks[3]`) and
    **compact scene** (batch speakers, register) join the head of the messages,
    before the window and the candidate translation; the scene remains "silent"
    (block omitted) if the analysis has nothing to say about the context segments.
    `slice_context` keeps these blocks at the head of each batch, in the same order
    as the translator's variable blocks; without them, the judge could not observe
    a break in the narrative sequence nor re-read the address marks against the
    scene that carries them.
    """
    arc_block = context.blocks[1]
    continuity_block = context.blocks[3]
    window_block = context.blocks[4]
    entities_block = context.blocks[2]
    style_block = context.style_guide
    head_blocks = [style_block]
    # Unit conventions of the work: a conversion required by the policy
    # must never be flagged as an accuracy error. The block is
    # empty (hence absent) when the measurement policy is default.
    if context.measurement_block:
        head_blocks.append(context.measurement_block)
    if context.prior_work_summary:
        head_blocks.append(f"== SERIES (PREVIOUS WORK) ==\n{context.prior_work_summary}")
    if context.work_summary:
        head_blocks.append(f"== WORK SUMMARY ==\n{context.work_summary}")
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
        f"== CANDIDATE TRANSLATION ==\n{translations_block}\n\n"
        f"{amorce} (pass {pass_index + 1}/{passes})\n\n"
        f"Output language: {target_name}.\n\n"
        "Evaluate the candidate translation with the MQM grid and respond in JSON."
    )
    return [{"role": "system", "content": judge_prompt}, {"role": "user", "content": user}]


def build_confirmation_messages(
    context: AssembledContext,
    translations: dict[str, str],
    issue: QaIssue,
    confirm_prompt: str,
) -> list[dict[str, str]] | None:
    """Confirmation pass messages (B-4) for a specific defect.

    Shows the source and candidate translation of the segment, then the alleged
    defect (category, severity, description, excerpt): the judge confirms or
    infirms, with citation. `None` if the `segment_id` does not belong to the
    window (invented ID, prompt instruction violated) - the defect is then kept
    without arbitration, never discarded by default.
    """
    segment = next((s for s in context.window.segments if s.id == issue.segment_id), None)
    if segment is None:
        return None
    translation = translations.get(issue.segment_id, "")
    quote_block = f"quoted excerpt: {issue.quote}\n" if issue.quote else ""
    body = (
        f"== SEGMENT ==\n[{issue.segment_id}] {segment.source_text}\n\n"
        f"== CANDIDATE TRANSLATION ==\n[{issue.segment_id}] {translation}\n\n"
        "== REPORTED DEFECT ==\n"
        f"category: {issue.category}\n"
        f"severity: {issue.severity}\n"
        f"description: {issue.description}\n"
        f"{quote_block}\n"
        "Check this specific defect: confirm or infirm with a citation."
    )
    # Confirmation must see the same unit conventions as the main judge; the
    # block enters the message and therefore the key (fingerprint).
    user = (
        f"{context.measurement_block}\n\n{body}" if context.measurement_block else body
    )
    return [{"role": "system", "content": confirm_prompt}, {"role": "user", "content": user}]


#: Severity rank for the **max** of flagging passes (B-4) - never the MQM
#: weight (which lives in `qa.routing`): here only levels are compared.
_SEVERITY_RANK: dict[QaSeverity, int] = {
    QaSeverity.COSMETIC: 0,
    QaSeverity.MINOR: 1,
    QaSeverity.MAJOR: 2,
    QaSeverity.CRITICAL: 3,
}


def _majority_severity(
    severity_votes: dict[QaSeverity, int], majority: float
) -> QaSeverity | None:
    """Highest severity supported by a **majority** of passes (cumulative).

    A defect scored `critical` by one pass and `minor` by two others remains a
    `minor` defect in the eyes of the majority: this is the fallback applied if
    confirmation infirms the escalation ("lossless aggregation"). `None` if no
    severity reaches the majority - survival is then that of the floor alone, and
    the infirmation discards the defect.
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
    """Vote floor keeping a `critical` outside the majority (B-4)."""
    return JUDGE_CONFIRM_FLOOR_DEFAULT if passes <= JUDGE_PASSES_DEFAULT else JUDGE_CONFIRM_FLOOR_REINFORCED


def aggregate_judge_results(results: Sequence[JudgeResult]) -> JudgeResult:
    """Aggregate N independent judgments (C2.1) without loss (B-4): vote + max.

    The vote key is `(segment_id, category)` - **without severity**: a defect that
    two passes score differently (`major` then `critical`) votes once per pass,
    for the same key, and the retained severity is the **max** of the flagging
    passes (a severe defect never "diluted" by an indulgent pass). Each pass votes
    only once per key: a pass that emits the same issue twice does not weigh more
    than a pass that flags it once. The retained description is that of the first
    flagging pass (deterministic).

    Survival: a **strict majority** of passes, or - conservation floor (Q5) - a
    `critical` seen by at least `_confirmation_floor(n)` passes, which survives
    marked `needs_confirmation` for the dedicated confirmation pass (never
    repaired without arbitration). `minor`/`cosmetic` in minority fall. The
    aggregated confidence is the median of confidences; `notes` keeps the unique
    notes of the passes, in order.

    Arbitration (local review): a retained severity `critical`/`major` carried by
    a **minority of passes** (the key survives the majority, but the maximum level
    does not - e.g. two `minor` and one `critical`) is marked
    `needs_confirmation` even on a majority key: a single noisy judge never makes
    text be rewritten on its sole opinion (section 9: "confirmation limited to
    critical/major with minority of passes").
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
    """Merge the (already aggregated) results of each batch of a batched window.

    Each batch was judged independently (same seeds, same majority) and aggregated
    for itself by `aggregate_judge_results`: here the surviving issues are
    **concatenated** (deduplicated by vote key `(segment_id, category)` - a
    segment belongs to only one batch, but we stay cautious; the retained severity
    remains the max) and confidence (median of batch confidences) and notes are
    recombined, in batch order. A single-batch window therefore gives a result
    identical to the historical aggregation.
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


#: Anti-loop guard on the output of a judge pass (invariant 5).
#:
#: A pass that repeats the same issue dozens of times is a generation artifact,
#: not a QA signal: measured on the `judge` role, a degenerate generation emits
#: the same JSON block in a loop until it saturates the backend context. Without
#: the guard, the truncated output is "salvaged" by `adapter.extract_json` and the
#: pipeline accepts a **false verdict** (0 defects, confidence 1.0) - costlier
#: than a crash, because invisible.
#:
#: Deduplication is lossless for aggregation: the vote key is
#: `(segment_id, category)` and a repetition within a pass already counts only one
#: vote (`aggregate_judge_results`) - the severity of the most severe duplicate is
#: kept (max), never overwritten by the first occurrence.
MAX_ISSUES_PER_PASS = 200


def sanitize_judge_result(result: JudgeResult) -> tuple[JudgeResult, int]:
    """Bound the output of a judge pass (anti-loop guard).

    Deduplicates issues by vote key `(segment_id, category)` - the first
    description is kept, as aggregation does, and the retained severity is the
    **max** of duplicates (B-4 harmonization: the vote key no longer has a
    severity, an overwrite would lose a `critical` signal) - then caps the number
    of issues. Returns `(bounded result, removed issues)`; a removed count > 0
    signals a degenerate pass.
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
    """Provenance of a judge pass: pinned spec, key, confidence, issues."""

    index: int
    judge_model: str
    idempotency_key: str
    confidence: float
    issue_count: int
    #: Issues removed by the anti-loop guard (> 0 = degenerate pass).
    dropped_issues: int = 0
    #: Index of the judged segment batch (0 = whole window, no batching).
    batch_index: int = 0
    #: Effective composition of the batch, including after a truncation split.
    segment_ids: tuple[str, ...] = ()
    #: Provenance of dynamic windowing; absent in historical fixed mode.
    batching_version: int | None = None
    batching_key: str | None = None
    #: Issue keys **of this pass** `(segment_id, category, severity)` (V-8a):
    #: sorted, deduplicated, **without description** (bounded volume). `None` =
    #: row written before V-8a (unknown); `()` = the pass flagged no defect.
    #: Provenance trace of the per-pass votes (B-4: `needs_confirmation` is
    #: decided on the level votes) and material of the `judge_agreement` probe.
    issue_keys: tuple[tuple[str, str, str], ...] | None = None
    #: Bounded unavailability code **of the pass** (`empty`), or `None` for a
    #: usable pass. A pass without issue and with confidence 0.0 is a generation
    #: failure, not a clean verdict: it does not vote and does not drag the
    #: aggregated confidence down (never a fabricated score). `None` is omitted
    #: from `to_dict` so as not to change the provenance of earlier rows.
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


#: Bounded code of an **empty** pass (no issue, confidence 0.0): the model did
#: not answer, it is not a confident "zero defect". Such a result is excluded from
#: aggregation; if all passes of a batch are empty, the batch is declared
#: unavailable (`JudgeUnavailableError`) without an invented score.
EMPTY_PASS_REASON = "empty"


def unavailable_reason(result: JudgeResult) -> str | None:
    """Bounded unavailability code of a judge pass, or `None`.

    **Structural** and language-agnostic test: a pass that flags no issue *and*
    declares `confidence == 0.0` is a generation failure (empty output accepted by
    the schema), never a clean verdict. An empty pass with positive confidence
    remains a legitimate "no defect".
    """
    if not result.issues and result.confidence <= 0.0:
        return EMPTY_PASS_REASON
    return None


def pass_issue_keys(issues: Sequence[QaIssue]) -> tuple[tuple[str, str, str], ...]:
    """`(segment_id, category, severity)` keys of a pass, sorted and deduplicated."""
    return tuple(
        sorted({(i.segment_id, i.category.value, i.severity.value) for i in issues})
    )


#: "`major+` defect" severities for inter-pass disagreement (B-6).
_MAJOR_PLUS: frozenset[str] = frozenset(
    {QaSeverity.MAJOR.value, QaSeverity.CRITICAL.value}
)

#: Inter-pass disagreement threshold triggering the reinforced re-judge (B-6),
#: **fixed before measurement on 29/10/2026** (plan section 6.3): a `flagged`
#: verdict of which at least this fraction of passes disagree on the presence of a
#: `major+` defect is only published after a reinforced re-judge. With
#: `JUDGE_PASSES_DEFAULT = 3`, any non-unanimous `major+` key (1/3 dissent)
#: reaches it - a single pass out of three is already an unstable signal. Single
#: source of the default: `config.Settings.judge_disagreement_rejudge`.
JUDGE_DISAGREEMENT_REJUDGE_DEFAULT = 1.0 / 3.0


def interpass_disagreement(passes: Sequence[JudgePass]) -> float:
    """Maximum fraction of passes disagreeing on the presence of a `major+` defect (B-6).

    For each key `(segment_id, category)` flagged `major+` by at least one pass,
    the dissent is `min(v, n - v) / n` where `v` = passes **of the same batch**
    having flagged the key at `major+` and `n` = passes of the batch - a segment
    belongs to only one batch, passes of other batches can neither see nor ignore
    the key (same majority rule as `aggregate_judge_results`). The window returns
    the **max** of keys, `0.0` without a `major+` key (unanimous absence). Raw
    material: `JudgePass.issue_keys` (V-8a) - never the self-declared confidence
    (H9 undecided). A batch with a pass prior to V-8a (`issue_keys is None`)
    returns `0.0` for that batch: disagreement not computable, never assumed. An
    **unavailable** pass (`unavailable`) votes neither for nor against a defect: it
    is excluded from the batch for this computation, as it is from aggregation.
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
    """Aggregated result + provenance of the passes (invariant 9)."""

    result: JudgeResult
    passes: list[JudgePass]


#: Historical fixed size, still available for explicit calls and compatibility
#: tests. The default path uses `plan_judge_batches`.
JUDGE_BATCH_SIZE = 25

#: Version of the dynamic plan: any change of estimate or bound must advance it,
#: because it enters the keys and the provenance of the passes.
JUDGE_WINDOWING_VERSION = 1

#: The estimates are deliberately conservative. Two UTF-8 bytes per token
#: overestimates current Latin and covers CJK better than a character ratio; the
#: 20% margin absorbs tokenizer differences.
JUDGE_UTF8_BYTES_PER_TOKEN = 2
JUDGE_CONTEXT_SAFETY_RATIO = 0.8
JUDGE_OUTPUT_SAFETY_RATIO = 0.8
JUDGE_STRUCTURED_REQUEST_TOKENS = 1024

#: Defaults when the model publishes nothing: they roughly reproduce the
#: historical size of 25 segments instead of assuming infinite capacity.
JUDGE_DEFAULT_CONTEXT_WINDOW = 32_768
JUDGE_DEFAULT_OUTPUT_CAP = 16_384

#: Quality bounds, independent of hardware maxima: an announced window is not a
#: window actually well exploited by the model. The variable load corresponds to
#: source + candidate, excluding bible/guide/summaries.
JUDGE_QUALITY_INPUT_TOKENS = 12_000
JUDGE_QUALITY_OUTPUT_CAP = 32_768

#: Measurement F11: 88 segments produced up to 39,000 tokens and 645 issues.
#: 512 tokens/segment rounds this observation up; the base covers confidence,
#: notes and JSON envelope. The division fallback remains necessary: no estimate
#: mathematically bounds a model's verbosity.
JUDGE_OUTPUT_BASE_TOKENS = 512
JUDGE_OUTPUT_TOKENS_PER_SEGMENT = 512
JUDGE_REASONING_RESERVE_MAX = 4096


class JudgeWindowingError(ValueError):
    """An indivisible paragraph does not respect the technical budgets."""


@dataclass(frozen=True)
class JudgeBatchPlan:
    """Deterministic dynamic parameters + stable paragraph batches."""

    batches: tuple[tuple[str, ...], ...]
    #: Fingerprint of the planner parameters, not of the global partition: an
    #: unchanged batch keeps its key when a repair modifies neighboring batches.
    key: str
    context_window: int
    output_cap: int
    #: Retained reasoning reserve (effective budget or profile heuristic):
    #: exposed for provenance and tests, it enters `key`.
    reasoning_reserve: int = 0

    def batch_key(self, batch: Sequence[str]) -> str:
        """Fingerprint of the plan + real ordered composition of the batch (IDs only)."""
        membership = json.dumps(list(batch), ensure_ascii=False, separators=(",", ":"))
        return idempotency_key(self.key, membership)


@dataclass(frozen=True)
class _TruncatedUnit:
    """Marks a divisible batch to split for a **schema degradation**
    (`LlmSchemaError`) - truncation, for its part, is no longer split: it gets a
    single bounded "cut thought" fallback (see `_one`)."""

    batch_index: int


#: Classes re-raised from the length failure memo, by logged `error_type`: the
#: resume re-raises the **right** class (never a truncation for a degradation).
#: Truncation leads to the bounded fallback, schema degradation to the split of a
#: divisible batch.
_KNOWN_FAILURE_CLASSES: dict[str, type[LlmResponseError]] = {
    "LlmTruncatedError": LlmTruncatedError,
    "LlmSchemaError": LlmSchemaError,
}

#: Key namespace of the "cut thought" fallback (truncation): the fallback is a
#: **different** call (invariant 6) and its derived key is memoized with it - a
#: second run neither re-bills nor replays the attempt already recorded.
_JUDGE_TRUNCATION_RETRY_NAMESPACE = "sans-pensée"


class JudgeUnavailableError(RuntimeError):
    """The judge produced no usable verdict (bounded degradation).

    The judge is **advisory** (D-J30/D-J33): its unavailability blocks neither
    translation nor publication. `reason` is a bounded code - `truncated`,
    `schema`, `response` or `empty` (empty pass, confidence 0.0 without issue) -
    never the model's raw text (invariant 9: no narrative data outside controlled
    artifacts).
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _unavailable_reason(error: BaseException) -> str:
    """Bounded unavailability code for a judge response failure."""
    if isinstance(error, LlmTruncatedError):
        return "truncated"
    if isinstance(error, LlmSchemaError):
        return "schema"
    return "response"


def _unavailable_reason_for_class(error_cls: type[BaseException]) -> str:
    """Like `_unavailable_reason`, from a logged class (failure memo)."""
    if issubclass(error_cls, LlmTruncatedError):
        return "truncated"
    if issubclass(error_cls, LlmSchemaError):
        return "schema"
    return "response"


async def _known_truncation(
    gateway: LlmGateway, session: AsyncSession, key: str
) -> tuple[type[LlmResponseError], str] | None:
    """Length failure already logged for this exact request.

    Errors are not a success cache: this deterministic proof (truncation or
    degraded output) serves to **not replay** the parent call identically - the
    truncation goes directly to the bounded "cut thought" fallback, schema
    degradation splits the batch. Its original class is kept so as never to
    confuse the two. An outage, an absent artifact or another error type follows
    the gateway's normal path.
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
    """Historical fixed split (order preserved), available via `batch_size`."""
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
    # The strict/tool schema is not in `messages`: its reserve is counted here.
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
    """Pack whole paragraphs according to the input and output budgets.

    The batch must simultaneously satisfy: context (prompt + estimated output +
    reasoning), effective output cap and quality bounds. A single paragraph can
    exceed the **quality** bounds (it remains indivisible), never the estimated
    technical limits. The last isolated batch is rebalanced when budgets allow.
    No raw text enters the plan key.

    B-7: the extended context counts toward the budget - the arc and continuity
    via the empty context (`base_input` carries them, they do not depend on the
    batch), the scene by its **register** in `base_input` and its **speakers** in
    the weight of each segment (`_speaker_line`); the fingerprint of the whole
    window block enters the plan key (provenance: two different scenes never share
    a plan).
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
        # Effective budget (explicit or resolved default, `budget_tokens` profile):
        # this is exactly what the request sends (`thinking_params`).
        reasoning_reserve = effective_budget
    elif reasoning_enabled:
        # Profiles without a token budget (`effort`/`toggle`): bounded heuristic
        # reserve, for lack of a published amount.
        reasoning_reserve = min(JUDGE_REASONING_RESERVE_MAX, quality_output_cap // 4)
    else:
        reasoning_reserve = 0

    context_budget = int(context_window * JUDGE_CONTEXT_SAFETY_RATIO)
    output_budget = int(output_cap * JUDGE_OUTPUT_SAFETY_RATIO) - reasoning_reserve
    quality_output_budget = int(quality_output_cap * JUDGE_OUTPUT_SAFETY_RATIO) - reasoning_reserve

    empty_context = slice_context(context, [])
    # The seeds have different lengths: retain the worst case of the passes.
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
    # Scene speakers: one line per speaker, at the segment that carries it
    # (B-7: the batch weight follows what the message actually renders).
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

    # Avoid a single-paragraph remainder when the previous batch can yield one
    # without violating the quality bounds. IDs remain contiguous and ordered.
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
    """Dedicated confirmation pass (B-4): decides before any repair.

    Each defect marked `needs_confirmation` (kept outside the majority by the
    `critical` floor, or escalated `critical`/`major` by a minority of passes) is
    verified by the same `judge` role with the prompt
    "check this specific defect: confirm or infirm with citation". Confirmed
    -> kept, the mark remains (provenance: kept outside majority, validated by the
    dedicated pass). Infirmed -> **fallback** on `fallback_severity` (the severity
    a majority of passes supported) when it exists - never a loss of a defect the
    majority saw - otherwise discarded (survival by the floor alone). Without a
    confirmation prompt (prompts prior to its appearance), the marked defects are
    kept without arbitration - never discarded by default.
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
                    # Schema degradation already recorded: defect kept, never
                    # blocking (the judge is advisory).
                    return True
                # Truncation already recorded: go directly to the fallback.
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
                    # Schema/empty response: the defect is kept, never blocking.
                    return True
            if verdict is None:
                # Same bounded remedy as `_one`: a single "cut thought" attempt.
                # If it is already recorded as failed, do not re-bill it; if it
                # fails again, keep the defect (never discarded nor blocking) - the
                # judge remains advisory.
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
    """Judge the window in N independent aggregated passes (C2.1, lossless B-4).

    By default, batches are sized dynamically on the model limits, the role
    `max_token`, the real prompts and a prudent estimate of the source + candidate.
    `batch_size` keeps the historical fixed split for compatibility calls. Each
    batch is judged independently (same seeds, same majority), then results are
    concatenated. Defects kept outside the majority by the `critical` floor are
    arbitrated by the dedicated confirmation pass (`confirm_prompt`) **before** any
    repair.

    A **truncation** no longer splits the batch: it gets a single "cut thought"
    fallback (same request, derived key); if it fails, the judge is declared
    unavailable (`JudgeUnavailableError`, bounded) and the pipeline continues with
    an absent advisory verdict. A **schema degradation** (`LlmSchemaError`) still
    splits batches of more than one segment (shorter output); a singleton that
    reproduces it is also unavailable, never blocking. The successes of the
    current sweep are kept by the idempotency cache, without re-running unchanged
    batches.

    An **empty** pass (no issue, `confidence == 0.0`) is a generation failure: it
    is excluded from aggregation (it does not vote, does not drag the confidence)
    and its provenance carries `unavailable="empty"`. If all passes of a batch are
    empty, the batch is unavailable (`empty`) - never a fabricated `1.0` score.

    `scene` (B-7): scene analysis of the window - the judge receives it in
    **compact** version (batch speakers, register) in each pass; `None` (or a
    silent scene) adds no block. The block fingerprint enters the keys: changing
    scene re-judges, never a verdict served under another scene (invariant 6).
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
            # Manually built configs (tests/tools): one-off resolution.
            # The configuration loaded from the database already pins these metadata.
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
        # Context and translations restricted to the batch: the judge only sees the
        # segments of the batch (source + candidate), as before for the whole
        # window when it fits in one batch.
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
        # Per-pass provenance: the call context carries the work unit
        # (job, chapter, window) and the hard window reason; the pass
        # and the batch are derived here, without mutating the received object.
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
        # The "cut thought" fallback is a **different** call (invariant 6):
        # derived key, memoized with the call outcome (success or failure).
        retry_key = idempotency_key(key, _JUDGE_TRUNCATION_RETRY_NAMESPACE)
        pass_key = key
        pass_model = judge_model
        async with unit_session(session_factory, session) as s:
            known_failure = await _known_truncation(gateway, s, key)
            result: JudgeResult | None = None
            if known_failure is not None:
                error_cls, _ = known_failure
                if error_cls is LlmSchemaError:
                    # D-J16: a schema degradation on a divisible batch is
                    # recovered by splitting (shorter output); a singleton that
                    # reproduces it makes the judge unavailable, never blocking.
                    if len(batch) > 1:
                        return _TruncatedUnit(batch_index)
                    raise JudgeUnavailableError("schema")
                # Truncation already logged: do not replay the parent
                # identically (useless cost), go directly to the bounded fallback.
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
                    # Along the way: the pass (and its idempotent cache) survives a stop.
                    await s.commit()
                except LlmTruncatedError:
                    # Truncation (finish_reason=length, content=null): **no**
                    # batch split. A single "cut thought" fallback, same
                    # messages, same schema, derived key - then unavailability.
                    result = None
                except LlmSchemaError as exc:
                    if len(batch) > 1:
                        return _TruncatedUnit(batch_index)
                    raise JudgeUnavailableError("schema") from exc
            if result is None:
                # A single fallback attempt: if it is already recorded as failed,
                # do not re-bill an identical call (resume).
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
                    # The bounded fallback failed: the judge is unavailable, the
                    # pipeline continues (advisory opinion, D-J30/D-J33).
                    raise JudgeUnavailableError(_unavailable_reason(exc)) from exc
                # Provenance: the pass was obtained with the "cut thought" spec.
                pass_key = retry_key
                pass_model = without_thinking(gateway.models.get("judge")).spec
        assert result is not None, "un verdict ou une indisponibilité est toujours rendu"
        # Anti-loop guard: a degenerate pass (same issue repeated) is
        # bounded before entering aggregation and repair.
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

    # The successes of the current sweep are kept by (pass, composition): a split
    # neither re-reads nor re-runs unchanged batches. Divisible schema
    # degradations are collected to split all faulty batches in the same sweep
    # (truncation no longer splits).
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
            # `midpoint >= 1`: `_one` only signals the split if len > 1.
            batches[batch_index : batch_index + 1] = [
                batch[:midpoint],
                batch[midpoint:],
            ]

    # Restore the batch x pass order and the final indices after splits.
    outcomes: list[tuple[JudgeResult, JudgePass]] = []
    for batch_index, batch in enumerate(batches):
        for pass_index in range(passes):
            result, pass_info = completed[(pass_index, tuple(batch))]
            outcomes.append((result, replace(pass_info, batch_index=batch_index)))

    provenance = [p for _result, p in outcomes]
    # Aggregation **per batch** (C2.1): the majority of an issue is decided on the
    # P passes of the batch containing its segment. Flattening the B x P results
    # before aggregating would inflate the majority to (B x P)/2 and, as soon as
    # B >= 2, no issue could reach it anymore (an issue is emitted only by the
    # passes of its own batch): the judge would fall silent as soon as there were
    # several batches and a faulty segment would be accepted for lack of issue.
    by_batch: dict[int, list[JudgeResult]] = {}
    for result, p in outcomes:
        # An empty pass (confidence 0.0, no issue) is unavailable: it neither
        # votes nor drags the aggregated confidence. It remains in the provenance.
        if p.unavailable is not None:
            continue
        by_batch.setdefault(p.batch_index, []).append(result)
    aggregated: list[JudgeResult] = []
    for batch_index in range(len(batches)):
        available = by_batch.get(batch_index)
        if not available:
            # No usable pass for this batch: verdict absent, bounded -
            # never a "zero defect" fabricated with zero confidence.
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
