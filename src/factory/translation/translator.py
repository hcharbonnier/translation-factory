"""Passe de traduction forte (rôle `translator`) : sortie `[{id, target}]`.

Traduction directe source→cible (invariant 4), raisonnement, température basse, sortie
structurée en JSON schema, alignement par segment. Les termes de la bible sont
obligatoires (invariant 2). Idempotent : clé sur le `context_hash` + modèle.
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from factory.context.assembler import AssembledContext
from factory.languages import get_profile
from factory.llm.client import LlmGateway, idempotency_key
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

# Température basse : la traduction doit être stable et reproductible.
TRANSLATE_TEMPERATURE = 0.2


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


def translation_key(context: AssembledContext, analyst_model: str, translator_model: str) -> str:
    """Clé d'idempotence de la passe de traduction (appel LLM, par fenêtre).

    Le `context_hash` capture déjà la fenêtre, les entités, la continuité, la version
    de bible, la version de prompt et le modèle traducteur ; on y ajoute le modèle
    analyste (l'analyse de scène conditionne la traduction).
    """
    return idempotency_key("translate", context.context_hash, analyst_model, translator_model)


def translation_row_key(
    context: AssembledContext, analyst_model: str, translator_model: str, segment_id: str
) -> str:
    """Clé d'idempotence d'une ligne de traduction (par segment, UNIQUE en base)."""
    return idempotency_key("translate", context.context_hash, analyst_model, translator_model, segment_id)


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
) -> dict[str, str]:
    """Traduit la fenêtre ; retourne {segment_id: texte français}.

    `reasoning_effort` est l'escalade d'effort de la fenêtre difficile (C2.2) ;
    elle est déjà reflétée par `translator_model` (spec effectif) dans la clé —
    l'override ne fait qu'appliquer le levier côté requête.
    """
    output, _call = await gateway.complete(
        session=session,
        role="translator",
        messages=build_translate_messages(
            context, scene, translate_prompt, target_language=target_language
        ),
        schema=TranslationOutput,
        idempotency_key=translation_key(context, analyst_model, translator_model),
        prompt_version=prompt_version,
        temperature=TRANSLATE_TEMPERATURE,
        reasoning_effort=reasoning_effort,
        bible_version=bible_version,
    )
    return {item.id: item.target for item in output.translations}
