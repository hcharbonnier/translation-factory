"""Analyse de scène (rôle `analyst`) : locuteurs, registre, implicites, références, risques.

Étape en amont de la traduction (invariant 4 : analyse de scène avant traduction).
N'utilise que le contexte assemblé (fiches à date : rien de non révélé n'est divulgué).
Idempotent : clé sur le `context_hash` + modèle analyste + version de prompt.
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from factory.context.assembler import AssembledContext
from factory.llm.gateway import LlmGateway, idempotency_key
from factory.models.translation import SceneAnalysis

SCENE_PROMPT_FILE = "scene.md"


def load_scene_prompt(prompts_dir: str | Path, version: str) -> str:
    path = Path(prompts_dir) / version / SCENE_PROMPT_FILE
    return path.read_text(encoding="utf-8")


def scene_key(context: AssembledContext, analyst_model: str) -> str:
    """Clé d'idempotence de l'analyse de scène (context_hash + modèle analyste)."""
    return idempotency_key("scene", context.context_hash, analyst_model)


def build_scene_messages(context: AssembledContext, scene_prompt: str) -> list[dict[str, str]]:
    user = (
        f"{context.stable_prefix}\n\n{context.variable_blocks}\n\n"
        "Analyse la scène de la fenêtre source (bloc FENÊTRE SOURCE) et réponds en JSON."
    )
    return [{"role": "system", "content": scene_prompt}, {"role": "user", "content": user}]


def scene_to_text(scene: SceneAnalysis) -> str:
    """Rend l'analyse de scène en texte pour injection dans le prompt de traduction."""
    lines = ["== ANALYSE DE SCÈNE =="]
    if scene.register_info:
        lines.append(f"Registre : {scene.register_info}")
    if scene.speakers:
        lines.append("Locuteurs :")
        for s in scene.speakers:
            target = f" → {s.addressed_to}" if s.addressed_to else ""
            lines.append(f"  [{s.segment_id}] {s.entity}{target} ({s.politeness})")
    if scene.implicits:
        lines.append("Implicites :")
        for i in scene.implicits:
            lines.append(f"  - {i}")
    if scene.references:
        lines.append("Références :")
        for r in scene.references:
            note = f" — {r.note}" if r.note else ""
            lines.append(f"  [{r.segment_id}] {r.reference} ({r.intent}){note}")
    if scene.risk_segments:
        lines.append(f"Segments à risque : {', '.join(scene.risk_segments)}")
    return "\n".join(lines)


async def analyze_scene(
    gateway: LlmGateway,
    session: AsyncSession,
    context: AssembledContext,
    *,
    scene_prompt: str,
    prompt_version: str,
    analyst_model: str,
    bible_version: int | None = None,
) -> SceneAnalysis:
    analysis, _call = await gateway.complete(
        session=session,
        role="analyst",
        messages=build_scene_messages(context, scene_prompt),
        schema=SceneAnalysis,
        idempotency_key=scene_key(context, analyst_model),
        prompt_version=prompt_version,
        temperature=0.0,
        bible_version=bible_version,
    )
    return analysis
