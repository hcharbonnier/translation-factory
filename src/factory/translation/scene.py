"""Scene analysis (`analyst` role): speakers, register, implicits, references, risks.

Upstream step of translation (invariant 4: scene analysis before translation).
Uses only the assembled context (dated cards: nothing unrevealed is disclosed).
Idempotent: key on the scene fingerprint (`scene_hash`, which carries the prompt
version) + analyst model + prompt content fingerprint (`scene.md`).
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from factory.context.assembler import AssembledContext
from factory.llm.client import CallPlan, LlmGateway, idempotency_key, prompt_fingerprint
from factory.models.translation import SceneAnalysis

SCENE_PROMPT_FILE = "scene.md"


def load_scene_prompt(prompts_dir: str | Path, version: str) -> str:
    path = Path(prompts_dir) / version / SCENE_PROMPT_FILE
    return path.read_text(encoding="utf-8")


def scene_key(context: AssembledContext, analyst_model: str, *, scene_prompt: str) -> str:
    """Idempotency key of the scene analysis (scene fingerprint + analyst model).

    The `AssembledContext.scene_hash` fingerprint covers the **real** entries of
    the scene message (R12/F10: without the full style guide - F-4: the injected
    voice/tense excerpt is covered by its content fingerprint) - an edit of the
    guide facets absent from the message must not re-pay the analysis for an
    identical message. The translator model does not enter the key: the call is
    carried by the analyst model, bound here. The **content** fingerprint of the
    prompt (`scene_prompt`) invalidates the analysis on an in-place edit of
    `prompts/{version}/scene.md` (invariant 6, section 6.1).
    """
    return idempotency_key(
        "scene", context.scene_hash, analyst_model, prompt_fingerprint(scene_prompt)
    )


def build_scene_messages(context: AssembledContext, scene_prompt: str) -> list[dict[str, str]]:
    # R12/F10: the scene analysis receives the scene prefix, style guide reduced
    # to the voice/tense excerpt (F-4) - the full guide (~1 370 tok) represented
    # 15% of the call input without ever being useful there; it remains the
    # translator's and judge's business.
    user = (
        f"{context.scene_prefix}\n\n{context.variable_blocks}\n\n"
        "Analyze the scene of the source window (SOURCE WINDOW block) and respond in JSON."
    )
    return [{"role": "system", "content": scene_prompt}, {"role": "user", "content": user}]


def scene_to_text(scene: SceneAnalysis) -> str:
    """Render the scene analysis as text for injection into the translation prompt."""
    lines = ["== SCENE ANALYSIS =="]
    if scene.register_info:
        lines.append(f"Register: {scene.register_info}")
    if scene.speakers:
        lines.append("Speakers:")
        for s in scene.speakers:
            target = f" → {s.addressed_to}" if s.addressed_to else ""
            lines.append(f"  [{s.segment_id}] {s.entity}{target} ({s.politeness})")
    if scene.implicits:
        lines.append("Implicits:")
        for i in scene.implicits:
            lines.append(f"  - {i}")
    if scene.references:
        lines.append("References:")
        for r in scene.references:
            note = f" — {r.note}" if r.note else ""
            lines.append(f"  [{r.segment_id}] {r.reference} ({r.intent}){note}")
    if scene.risk_segments:
        lines.append(f"At-risk segments: {', '.join(scene.risk_segments)}")
    return "\n".join(lines)


async def analyze_scene(
    gateway: LlmGateway,
    session: AsyncSession,
    context: AssembledContext,
    *,
    scene_prompt: str,
    prompt_version: str,
    analyst_model: str,
    analyst_model_plain: str | None = None,
    bible_version: int | None = None,
) -> SceneAnalysis:
    """Scene analysis (`analyst` role).

    `analyst_model_plain`: role spec **without reasoning trace** - the fallback
    of a truncation (the trace can loop: w009, 21/10). This is a *different
    call*, so it carries its own idempotency key (invariant 6).
    """
    messages = build_scene_messages(context, scene_prompt)
    replays = (
        [
            CallPlan(
                role="analyst",
                messages=messages,
                key=scene_key(context, analyst_model_plain, scene_prompt=scene_prompt),
                thinking=False,
            )
        ]
        if analyst_model_plain and analyst_model_plain != analyst_model
        else []
    )
    analysis, _call = await gateway.complete_resilient(
        session=session,
        plan=CallPlan(
            role="analyst",
            messages=messages,
            key=scene_key(context, analyst_model, scene_prompt=scene_prompt),
        ),
        schema=SceneAnalysis,
        prompt_version=prompt_version,
        replays=replays,
        bible_version=bible_version,
    )
    return analysis
