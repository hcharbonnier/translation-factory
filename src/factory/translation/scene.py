"""Analyse de scène (rôle `analyst`) : locuteurs, registre, implicites, références, risques.

Étape en amont de la traduction (invariant 4 : analyse de scène avant traduction).
N'utilise que le contexte assemblé (fiches à date : rien de non révélé n'est divulgué).
Idempotent : clé sur l'empreinte scène (`scene_hash`, qui porte la version de
prompt) + modèle analyste + empreinte de contenu du prompt (`scene.md`).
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
    """Clé d'idempotence de l'analyse de scène (empreinte scène + modèle analyste).

    L'empreinte `AssembledContext.scene_hash` couvre les entrées **réelles** du
    message de scène (R12/F10 : sans le guide de style complet — F-4 : l'extrait
    voix/temps injecté est couvert par son empreinte de contenu) — une retouche
    des facettes du guide absentes du message ne doit pas re-payer l'analyse
    pour un message identique. Le modèle traducteur
    n'entre pas dans la clé : l'appel est porté par le modèle analyste, lié ici.
    L'empreinte de **contenu** du prompt (`scene_prompt`) invalide l'analyse lors
    d'une édition en place de `prompts/{version}/scene.md` (invariant 6, §6.1).
    """
    return idempotency_key(
        "scene", context.scene_hash, analyst_model, prompt_fingerprint(scene_prompt)
    )


def build_scene_messages(context: AssembledContext, scene_prompt: str) -> list[dict[str, str]]:
    # R12/F10 : l'analyse de scène reçoit le préfixe-scène, guide de style réduit
    # à l'extrait voix/temps (F-4) — le guide complet (~1 370 tok) représentait
    # 15 % de l'entrée de l'appel sans jamais y être utile ; il reste l'affaire
    # du traducteur et du juge.
    user = (
        f"{context.scene_prefix}\n\n{context.variable_blocks}\n\n"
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
    analyst_model_plain: str | None = None,
    bible_version: int | None = None,
) -> SceneAnalysis:
    """Analyse de scène (rôle `analyst`).

    `analyst_model_plain` : spec du rôle **sans trace de raisonnement** — le
    repli d'une troncature (la trace peut boucler : w009, 21/10). C'est un
    *appel différent*, il porte donc sa propre clé d'idempotence (invariant 6).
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
