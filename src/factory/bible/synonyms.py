"""Assistant synonymes (webui W3) : appel LLM **tracé**, rôle `analyst` (invariant 3).

Jamais un service externe muet : l'appel passe par la passerelle (journal
`llm_calls`, coût, latence, version de prompt et de bible). La clé d'idempotence
— IDs, versions et hash de contenu du contexte (même convention que le map du
pré-passe avec `chapter_hash`) — sert de cache court : un même clic répété ne
relance pas le modèle (plan §9).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import LlmCall
from factory.llm.client import LlmGateway, prompt_fingerprint

SYNONYMS_PROMPT_FILE = "synonyms.md"
SYNONYMS_ROLE = "analyst"


class SynonymCandidate(BaseModel):
    """Variante proposée pour la forme cible, avec sa justification."""

    form: str = Field(min_length=1, max_length=512)
    justification: str = Field(default="", max_length=2000)


class SynonymSuggestions(BaseModel):
    candidates: list[SynonymCandidate] = Field(default_factory=list)


def load_synonyms_prompt(prompts_dir: str | Path, version: str) -> str:
    path = Path(prompts_dir) / version / SYNONYMS_PROMPT_FILE
    return path.read_text(encoding="utf-8")


def synonyms_idempotency_key(
    entity_id: str, decision_version: int, prompt_version: str, context: str, prompt_text: str
) -> str:
    """Clé d'idempotence/cache : IDs + versions + hash de contenu (jamais le texte brut).

    L'empreinte de **contenu** du prompt (`prompt_text`) entre dans la clé : le
    fichier peut être édité en place sous la même étiquette de version, une
    réponse issue de l'ancien prompt n'est pas rejouée (invariant 6, §6.1).
    """
    digest = hashlib.sha256(context.encode("utf-8")).hexdigest()[:16]
    return (
        f"synonyms:{entity_id}:v{decision_version}:{prompt_version}:{digest}"
        f":{prompt_fingerprint(prompt_text)[:16]}"
    )


async def suggest_synonyms(
    session: AsyncSession,
    gateway: LlmGateway,
    *,
    entity_id: str,
    canonical_form: str,
    entity_type: str,
    aliases: list[str],
    target_form: str,
    strategie: str | None,
    decision_version: int,
    context: str,
    prompts_dir: str | Path,
    prompt_version: str,
    bible_version: int | None = None,
) -> tuple[SynonymSuggestions, LlmCall]:
    """Propose des variantes de la forme cible (rôle `analyst`, jamais `translator`)."""
    system_prompt = load_synonyms_prompt(prompts_dir, prompt_version)
    user_payload = {
        "entity": {
            "id": entity_id,
            "type": entity_type,
            "canonical_form": canonical_form,
            "aliases": aliases,
        },
        "decision": {
            "target_form": target_form,
            "strategie": strategie,
            "version": decision_version,
        },
        "context": context,
    }
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
    ]
    return await gateway.complete(
        session=session,
        role=SYNONYMS_ROLE,
        messages=messages,
        schema=SynonymSuggestions,
        idempotency_key=synonyms_idempotency_key(
            entity_id, decision_version, prompt_version, context, system_prompt
        ),
        prompt_version=prompt_version,
        bible_version=bible_version,
    )
