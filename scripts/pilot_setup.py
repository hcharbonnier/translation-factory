"""Configuration LLM reproductible du pilote J1 (plan Annexe E) — sans appel LLM.

Usage (base dédiée, jamais `factory.db`) :

    $env:FACTORY_DB_URL = "sqlite+aiosqlite:///./pilot.db"
    uv run python scripts/pilot_setup.py

Crée (idempotent) le backend OpenRouter à partir de `FACTORY_LLM_BASE_URL` /
`FACTORY_LLM_API_KEY` (clé chiffrée par `FACTORY_SECRET_KEY`), enregistre les
modèles avec les métadonnées **publiées** (listing + models.dev + SDK), assigne les
rôles et pose les réglages du pilote. Seuls le listing public de modèles et
`models.dev` sont interrogés : aucun appel de génération, aucun coût.

**Garde anti-re-clé (30/10, incident `max_token`)** : un modèle déjà enregistré
et un rôle déjà assigné au même modèle sont **conservés tels quels** — jamais
réécrits. Le spec effectif d'un rôle (`model|max_token|thinking|…`) entre dans
toutes les clés d'idempotence : re-relancer ce script sur une base vivante
re-cléait tout l'historique (un changement de `max_token` invalide le corpus
comme un changement de modèle). Seul un **changement de modèle** (décision
explicite, ex. D-J1) réassigne un rôle ; pour tout autre ajustement de spec,
la webui admin est la seule voie.
"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass

from factory.config import get_settings
from factory.db.engine import ensure_schema, make_engine, make_session_factory, session_scope
from factory.llm import catalog as catalog_mod
from factory.llm import config_store as cs
from factory.llm.config_store import ConfigError

BACKEND_NAME = "openrouter"
ROLE_FALLBACK_REASON = "pilot-setup"


@dataclass(frozen=True)
class ModelSpec:
    thinking: bool | None
    effort: str | None = None


#: Modèles du pilote (décision de l'opérateur, plan Annexe E.0) — thinking porté par la ligne du modèle.
MODELS: dict[str, ModelSpec] = {
    "xiaomi/mimo-v2.6-pro": ModelSpec(thinking=True),
    "xiaomi/mimo-v2.6-flash": ModelSpec(thinking=False),
    "deepseek/deepseek-v4.1-flash-1017": ModelSpec(thinking=False),
    "qwen/qwen3.8-flash": ModelSpec(thinking=True),
    "z-ai/glm-5.3-flash": ModelSpec(thinking=True, effort="medium"),
    # D-J1/D-J6 (30/10) : juge — κ initial masqué par les contrôles non
    # recalibrés, re-mesuré après B-9/J2-bis.
    "openai/gpt-6.1-sol": ModelSpec(thinking=True),
}

#: rôle → (modèle, max_token). Familles : translator/analyst/council = xiaomi,
#: judge = openai (D-J6, 30/10 : re-mesuré sous contrôles recalibrés — son κ
#: initial était masqué par `names`/`ratio` ; ≠ translator ≠ annotateur
#: anthropic), namer = qwen, reviewer = z-ai (namer ≠ reviewer ≠ council).
ROLES: dict[str, tuple[str, int]] = {
    "translator": ("xiaomi/mimo-v2.6-pro", 32768),
    "analyst": ("xiaomi/mimo-v2.6-pro", 16384),
    "council": ("xiaomi/mimo-v2.6-pro", 16384),
    "extractor": ("xiaomi/mimo-v2.6-flash", 16384),
    "summarizer": ("xiaomi/mimo-v2.6-flash", 8192),
    "chapter_rule_generator": ("xiaomi/mimo-v2.6-flash", 4096),
    "judge": ("openai/gpt-6.1-sol", 16384),
    "namer": ("qwen/qwen3.8-flash", 16384),
    "reviewer": ("z-ai/glm-5.3-flash", 16384),
    # Rôle requis par `config_ready` ; le gate `second_chance_enabled` reste fermé.
    "second_chance_translator": ("z-ai/glm-5.3-flash", 32768),
}

#: Réglages du pilote (`.env` contient `FACTORY_SECOND_CHANCE=1` : la base prime, gate fermé).
SETTINGS: dict[str, object] = {
    "budget_usd": 10.0,
    "second_chance_enabled": False,
    "generic_lingua_enabled": False,
    "llm_timeout_s": 1800.0,
    "llm_max_concurrency": 8,
    "llm_phase_concurrency": 8,
}

def _check_families() -> None:
    family_of = {role: model.split("/")[0] for role, (model, _) in ROLES.items()}
    assert family_of["judge"] != family_of["translator"], "judge doit différer de translator"
    distinct = {family_of[r] for r in ("namer", "reviewer", "council")}
    assert len(distinct) == 3, "namer/reviewer/council distincts"
    assert family_of["second_chance_translator"] not in (family_of["translator"], family_of["judge"])


async def main() -> int:
    settings = get_settings()
    if "pilot" not in settings.db_url:
        print(f"refus : FACTORY_DB_URL ne désigne pas une base de pilote ({settings.db_url})")
        return 2
    if not settings.llm_api_key or not settings.secret_key:
        print("FACTORY_LLM_API_KEY et FACTORY_SECRET_KEY sont requis (.env)")
        return 2
    _check_families()
    engine = make_engine(settings)
    await ensure_schema(engine)
    sessions = make_session_factory(engine)
    try:
        async with session_scope(sessions) as session:
            backend = next((b for b in await cs.list_backends(session) if b.name == BACKEND_NAME), None)
            if backend is None:
                backend = await cs.create_backend(
                    session,
                    name=BACKEND_NAME,
                    provider="openrouter",
                    base_url=settings.llm_base_url,
                    api_key=settings.llm_api_key,
                    timeout_s=1800.0,
                    bump=False,
                )
                print(f"backend créé : {backend.id}")
            listing = await catalog_mod.fetch_provider_models(backend, api_key=settings.llm_api_key)
            dev_data = await catalog_mod.fetch_models_dev()
            existing_models = {
                m.model_name for m in await cs.list_models(session, backend_id=backend.id)
            }
            for name, spec in MODELS.items():
                if name not in listing["models"]:
                    print(f"ERREUR : modèle absent du listing OpenRouter : {name}")
                    return 1
                if name in existing_models:
                    # Garde anti-re-clé : le spec d'un modèle déjà enregistré
                    # porte des clés d'idempotence — jamais réécrit ici.
                    print(f"modèle {name} : déjà enregistré — conservé (jamais re-clé)")
                    continue
                enriched = catalog_mod.enrich_fields(
                    details=listing["details"].get(name),
                    dev=catalog_mod.models_dev_card(dev_data, name, bucket="openrouter"),
                    sdk=catalog_mod.model_card(name),
                )
                kwargs = dict(
                    source="manual",
                    active=True,
                    context_window=enriched["context_window"],
                    supports_structured_output=enriched["supports_structured_output"],
                    reasoning_options=enriched["reasoning_options"],
                    raw=enriched["raw"],
                    thinking=spec.thinking,
                    bump=False,
                )
                try:
                    await cs.upsert_model(
                        session, backend.id, model_name=name, reasoning_effort=spec.effort, **kwargs
                    )
                except ConfigError as exc:
                    print(f"  {name} : effort {spec.effort!r} refusé ({exc}) — thinking seul")
                    await cs.upsert_model(
                        session, backend.id, model_name=name, reasoning_effort=None, **kwargs
                    )
                print(
                    f"modèle {name} : contexte {enriched['context_window']}, "
                    f"structuré {enriched['supports_structured_output']}, "
                    f"profil {enriched['reasoning_options']}, thinking {spec.thinking}"
                )
            resolved = await cs.effective_models(session)
            for role, (model, max_token) in ROLES.items():
                current = resolved.roles.get(role)
                if current is not None and current.model == model:
                    # Garde anti-re-clé : un rôle déjà assigné au même modèle
                    # conserve son spec exact (max_token, thinking…) — le
                    # réécrire re-cléait tout l'historique (invariant 6).
                    print(f"rôle {role} : déjà assigné ({model}) — conservé (jamais re-clé)")
                    continue
                await cs.save_role(
                    session, role, backend_id=backend.id, model=model, max_token=max_token, bump=False
                )
            for key, value in SETTINGS.items():
                await cs.set_setting(session, key, value)
            await cs.bump_config_version(session, changed_by=None, reason=ROLE_FALLBACK_REASON)
            ready = await cs.config_ready(session)
            print(f"rôles assignés : {sorted(await cs.assigned_roles(session))}")
            print(f"configuration prête : {ready}")
            return 0 if ready else 1
    finally:
        await engine.dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
