"""Assistant synonymes (webui W3) : appels LLM **tracés**, rôle `analyst` (invariant 3).

Jamais un service externe muet : chaque appel passe par la passerelle (journal
`llm_calls`, coût, latence, version de prompt et de bible). La clé d'idempotence
— IDs, versions et hash de contenu du contexte (même convention que le map du
pré-passe avec `chapter_hash`) — sert de cache court : un même clic répété ne
relance pas le modèle (plan §9).

La variante multi-modèles (`suggest_synonyms_multi`) interroge **chaque modèle
actif sur un backend disponible**, quel que soit son rôle assigné : une
passerelle par modèle, une clé d'idempotence par `spec` effectif (backend +
modèle + leviers), et une isolation d'échec par modèle. Les propositions restent
éphémères : aucune décision de bible n'est écrite.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.db.orm import LlmCall
from factory.llm.client import LlmGateway, find_llm_call, prompt_fingerprint
from factory.llm.parallel import fan_out, unit_limit, unit_session
from factory.llm.proposals import build_proposal_config
from factory.llm.roles import RoleConfig
from factory.orchestration.errors import JobCanceled

SYNONYMS_PROMPT_FILE = "synonyms.md"
SYNONYMS_ROLE = "analyst"

#: Longueur maximale de `llm_calls.idempotency_key` (`String(128)`).
IDEMPOTENCY_KEY_MAX = 128


class SynonymCandidate(BaseModel):
    """Variante proposée pour la forme cible, avec sa justification."""

    form: str = Field(min_length=1, max_length=512)
    justification: str = Field(default="", max_length=2000)


class SynonymSuggestions(BaseModel):
    candidates: list[SynonymCandidate] = Field(default_factory=list)


@dataclass(frozen=True)
class SynonymModelTarget:
    """Modèle actif sélectionné pour une proposition multi-modèles.

    `reasoning_options` est le profil publié du modèle (`llm_models`) : il borne
    les leviers de raisonnement de l'appel, jamais le choix du modèle.
    """

    model_id: int
    model_name: str
    backend_id: str
    backend_name: str
    reasoning_options: dict[str, Any] | None = None


@dataclass(frozen=True)
class SynonymProposal:
    """Résultat d'un modèle : candidats ou erreur isolée (jamais les deux)."""

    model_id: int
    model_name: str
    backend_id: str
    backend_name: str
    candidates: list[SynonymCandidate]
    cost_usd: float | None
    latency_ms: int
    cached: bool
    error: str | None = None
    llm_call_id: int | None = None


def load_synonyms_prompt(prompts_dir: str | Path, version: str) -> str:
    path = Path(prompts_dir) / version / SYNONYMS_PROMPT_FILE
    return path.read_text(encoding="utf-8")


def synonyms_idempotency_key(
    entity_id: str,
    decision_version: int,
    prompt_version: str,
    context: str,
    prompt_text: str,
    *,
    model_spec: str | None = None,
) -> str:
    """Clé d'idempotence/cache : IDs + versions + hash de contenu (jamais le texte brut).

    L'empreinte de **contenu** du prompt (`prompt_text`) entre dans la clé : le
    fichier peut être édité en place sous la même étiquette de version, une
    réponse issue de l'ancien prompt n'est pas rejouée (invariant 6, §6.1).

    `model_spec` (multi-modèles) ajoute l'empreinte stable du modèle effectif
    (backend + modèle + leviers) : sans elle, une clé partagée ferait lire la
    réponse du premier modèle pour tous les suivants. L'empreinte est réduite à
    16 hex ; si la clé dépassait `IDEMPOTENCY_KEY_MAX`, elle est compactée en un
    digest du préimage (qui contient déjà l'empreinte du modèle).
    """
    digest = hashlib.sha256(context.encode("utf-8")).hexdigest()[:16]
    key = (
        f"synonyms:{entity_id}:v{decision_version}:{prompt_version}:{digest}"
        f":{prompt_fingerprint(prompt_text)[:16]}"
    )
    if model_spec is None:
        return key
    model_digest = hashlib.sha256(model_spec.encode("utf-8")).hexdigest()[:16]
    key = f"{key}:{model_digest}"
    if len(key) > IDEMPOTENCY_KEY_MAX:
        compact = hashlib.sha256(key.encode("utf-8")).hexdigest()[:64]
        key = f"synonyms-multi:{compact}"
    return key


def synonyms_messages(
    *,
    entity_id: str,
    canonical_form: str,
    entity_type: str,
    aliases: list[str],
    target_form: str,
    strategie: str | None,
    decision_version: int,
    context: str,
    system_prompt: str,
) -> list[dict[str, str]]:
    """Messages de l'assistant synonymes (prompt fichier + payload JSON stable)."""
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
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
    ]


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
    model_spec: str | None = None,
) -> tuple[SynonymSuggestions, LlmCall]:
    """Propose des variantes de la forme cible (rôle `analyst`, jamais `translator`)."""
    system_prompt = load_synonyms_prompt(prompts_dir, prompt_version)
    messages = synonyms_messages(
        entity_id=entity_id,
        canonical_form=canonical_form,
        entity_type=entity_type,
        aliases=aliases,
        target_form=target_form,
        strategie=strategie,
        decision_version=decision_version,
        context=context,
        system_prompt=system_prompt,
    )
    return await gateway.complete(
        session=session,
        role=SYNONYMS_ROLE,
        messages=messages,
        schema=SynonymSuggestions,
        idempotency_key=synonyms_idempotency_key(
            entity_id,
            decision_version,
            prompt_version,
            context,
            system_prompt,
            model_spec=model_spec,
        ),
        prompt_version=prompt_version,
        bible_version=bible_version,
    )


async def _latest_call(
    session: AsyncSession, key: str, *, after_id: int
) -> LlmCall | None:
    """Dernière ligne `llm_calls` **créée par cet appel** (id > `after_id`).

    Le filtre d'id évite d'attribuer à un échec courant une ancienne ligne
    d'erreur de la même clé (budget refusé avant tout journal). Best-effort :
    l'échec LLM est déjà rapporté dans la proposition ; une panne de cette
    lecture de provenance ne doit pas masquer le résultat.
    """
    try:
        return await session.scalar(
            select(LlmCall)
            .where(LlmCall.idempotency_key == key, LlmCall.id > after_id)
            .order_by(LlmCall.id.desc())
            .limit(1)
        )
    except Exception:  # noqa: BLE001 — provenance best-effort, jamais un second échec
        return None


async def suggest_synonyms_multi(
    session: AsyncSession,
    *,
    gateway_factory: Callable[[str], Awaitable[LlmGateway]],
    targets: Sequence[SynonymModelTarget],
    analyst_cfg: RoleConfig,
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
    concurrency: int = 4,
    run_id: str,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> list[SynonymProposal]:
    """Interroge chaque `(backend, modèle)` sélectionné, en isolant les échecs.

    Une **passerelle par modèle** (jamais de mutation d'une passerelle partagée
    entre appels concurrents) reçoit la config effective du modèle choisi,
    construite depuis la base `analyst` (modèle + backend + leviers compatibles).
    La clé d'idempotence inclut le `spec` effectif : deux modèles ne partagent
    jamais un cache. Un échec (budget, schéma, troncature, transport) devient une
    proposition `error` pour ce seul modèle ; les autres résultats sont rendus.
    """
    system_prompt = load_synonyms_prompt(prompts_dir, prompt_version)

    async def _one(target: SynonymModelTarget) -> SynonymProposal:
        async with unit_session(session_factory, session) as unit:
            key: str | None = None
            before_id = 0
            try:
                cfg, _fallback, _note = await build_proposal_config(
                    unit,
                    analyst_cfg,
                    model=target.model_name,
                    backend_id=target.backend_id,
                    reasoning_options=target.reasoning_options,
                )
                key = synonyms_idempotency_key(
                    entity_id,
                    decision_version,
                    prompt_version,
                    context,
                    system_prompt,
                    model_spec=cfg.spec,
                )
                existing = await find_llm_call(unit, key)
                before_id = existing.id if existing is not None else 0
                cached = (
                    existing is not None
                    and existing.status == "ok"
                    and existing.payload_ref is not None
                )
                gateway = await gateway_factory(run_id)
                gateway.models = replace(
                    gateway.models,
                    roles={**gateway.models.roles, SYNONYMS_ROLE: cfg},
                )
                suggestions, call = await suggest_synonyms(
                    unit,
                    gateway,
                    entity_id=entity_id,
                    canonical_form=canonical_form,
                    entity_type=entity_type,
                    aliases=aliases,
                    target_form=target_form,
                    strategie=strategie,
                    decision_version=decision_version,
                    context=context,
                    prompts_dir=prompts_dir,
                    prompt_version=prompt_version,
                    bible_version=bible_version,
                    model_spec=cfg.spec,
                )
                # Frontière d'écriture : chaque modèle commite son appel avant
                # que le suivant ne partage le verrou (SQLite) — la provenance
                # d'un modèle réussi n'est jamais perdue par l'échec d'un autre.
                await unit.commit()
                return SynonymProposal(
                    model_id=target.model_id,
                    model_name=target.model_name,
                    backend_id=target.backend_id,
                    backend_name=target.backend_name,
                    candidates=list(suggestions.candidates),
                    cost_usd=call.cost_usd,
                    latency_ms=call.latency_ms,
                    cached=cached,
                    llm_call_id=call.id,
                )
            except JobCanceled:
                raise
            except Exception as exc:  # noqa: BLE001 — isolation par modèle
                # La passerelle a déjà journalisé et commité sa ligne `error`
                # (invariant 9) : l'échec est rapporté, jamais avalé. On récupère
                # sa provenance (id, coût, latence) même en échec.
                failed = (
                    None
                    if key is None
                    else await _latest_call(unit, key, after_id=before_id)
                )
                return SynonymProposal(
                    model_id=target.model_id,
                    model_name=target.model_name,
                    backend_id=target.backend_id,
                    backend_name=target.backend_name,
                    candidates=[],
                    cost_usd=failed.cost_usd if failed is not None else 0.0,
                    latency_ms=failed.latency_ms if failed is not None else 0,
                    cached=False,
                    error=f"{type(exc).__name__}: {exc}",
                    llm_call_id=failed.id if failed is not None else None,
                )

    return await fan_out(list(targets), _one, limit=unit_limit(session_factory, concurrency))
