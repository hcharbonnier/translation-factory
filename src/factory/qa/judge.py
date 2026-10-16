"""Juge MQM (invariant 5, étage 2) : grille localisée + sévérité + score de confiance.

Le rôle `judge` est d'une famille de modèles différente du traducteur (biais
d'auto-préférence). Il localise les défauts sans traduire ni réécrire. Idempotent :
clé sur le `context_hash` + empreinte de la traduction + modèle juge.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from factory.context.assembler import AssembledContext
from factory.llm.gateway import LlmGateway, idempotency_key
from factory.models.qa import JudgeResult

JUDGE_PROMPT_FILE = "judge.md"


def load_judge_prompt(prompts_dir: str | Path, version: str) -> str:
    path = Path(prompts_dir) / version / JUDGE_PROMPT_FILE
    return path.read_text(encoding="utf-8")


def _translations_digest(translations: dict[str, str]) -> str:
    payload = json.dumps(sorted(translations.items()), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def judge_key(context: AssembledContext, translations: dict[str, str], judge_model: str) -> str:
    """Clé d'idempotence du juge (context_hash + empreinte de la traduction + modèle)."""
    return idempotency_key("judge", context.context_hash, _translations_digest(translations), judge_model)


def build_judge_messages(
    context: AssembledContext, translations: dict[str, str], judge_prompt: str
) -> list[dict[str, str]]:
    window_block = context.blocks[4]
    entities_block = context.blocks[2]
    translations_block = "\n".join(
        f"[{seg_id}] {fr}" for seg_id, fr in translations.items()
    )
    user = (
        f"{entities_block}\n\n{window_block}\n\n"
        f"== TRADUCTION CANDIDATE ==\n{translations_block}\n\n"
        "Évalue la traduction candidate avec la grille MQM et réponds en JSON."
    )
    return [{"role": "system", "content": judge_prompt}, {"role": "user", "content": user}]


async def judge_window(
    gateway: LlmGateway,
    session: AsyncSession,
    context: AssembledContext,
    translations: dict[str, str],
    *,
    judge_prompt: str,
    prompt_version: str,
    judge_model: str,
) -> JudgeResult:
    result, _call = await gateway.complete(
        session=session,
        role="judge",
        messages=build_judge_messages(context, translations, judge_prompt),
        schema=JudgeResult,
        idempotency_key=judge_key(context, translations, judge_model),
        prompt_version=prompt_version,
        temperature=0.0,
    )
    return result
