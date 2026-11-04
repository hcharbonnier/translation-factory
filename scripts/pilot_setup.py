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
from factory.llm.roles import DEFAULT_OUTPUT_MODE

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
    # D-J11 (01/11) : pivot traducteur — bascule gemini sur le banc A/B apparié
    # à 100 paires (majeurs 18 → 11, −39 %, McNemar p ≈ 0,12 ; 3 runs cohérents).
    # Thinking actif : c'est le spec mesuré dans le banc (`thinking:on` hérité
    # de la base du candidat). D-J12 : gemini reste enregistré (modèle de mesure
    # du banc), sans rôle — hors budget à l'usage (0,30 $/chapitre traduit).
    "google/gemini-3.1-pro-preview": ModelSpec(thinking=True),
    # D-J13 (01/11) : juge basculé sur gemini-3.8-flash — la QA multi-passes
    # était le premier poste de coût (450 appels gpt-6.1-sol = 11,29 $ sur une
    # tentative de 2,5 chapitres). Families : google ≠ z-ai (translator) ≠
    # deepseek (second_chance) — D-M9 respectée.
    "google/gemini-3.8-flash": ModelSpec(thinking=True),
    # D-J14 (01/11) : gemini-3.8-flash (D-J13) consomme encore trop de crédits
    # → juge sur qwen3.8-omni-flash (flash, bas coût). Familles : qwen ≠ z-ai
    # (translator) ≠ deepseek (second_chance) ≠ anthropic (annotateur) —
    # D-M9 respectée ; partage de famille avec le `namer` sans règle contraire.
    # D-J16 : omni-flash **écarté** — sortie structurée non fiable à volume
    # (issues stringifyé, listes tronquées — 4 jobs tués) →
    # `xiaomi/mimo-v2.6-flash`, porteur du contrat « sortie structurée
    # fiable » (extracteur, rôle le plus appelé), `thinking:off` natif.
    "qwen/qwen3.8-omni-flash": ModelSpec(thinking=True),
}

#: rôle → (modèle, max_token). Familles : translator = z-ai (D-J12),
#: analyst/council = xiaomi, judge = qwen (D-J17, 03/11 :
#: mimo-v2.6-flash|thinking:off écarté par la requalification κ — rappel
#: majeur 0/11, κ test −0,084 ; ≠ translator z-ai ≠ annotateur anthropic
#: ≠ second_chance deepseek), namer = qwen (partage de famille avec le
#: juge sans règle contraire), reviewer = z-ai (namer ≠ reviewer ≠ council).
#: D-J12 (01/11) : gemini-3.1-pro (D-J11) est hors budget à l'usage (0,30 $
#: pour la seule traduction d'un chapitre de 90 segments) → pivot
#: `z-ai/glm-5.3-flash`, choix **coût assumé sans mesure** (glm n'a jamais
#: été mesuré comme traducteur — l'A/B 100 paires = gemini vs mimo).
#: `max_token = None` : spec historique du rôle translator (incident
#: `max_token`, 30/10), aucun cap arbitraire.
ROLES: dict[str, tuple[str, int | None]] = {
    "translator": ("z-ai/glm-5.3-flash", None),
    "analyst": ("xiaomi/mimo-v2.6-pro", 16384),
    "council": ("xiaomi/mimo-v2.6-pro", 16384),
    "extractor": ("xiaomi/mimo-v2.6-flash", 16384),
    "summarizer": ("xiaomi/mimo-v2.6-flash", 8192),
    "chapter_rule_generator": ("xiaomi/mimo-v2.6-flash", 4096),
    # D-J13/D-J14/D-J16/D-J17 : le changement de modèle requalifie la garde
    # `judge_kappa_min` (0,30) — la κ 0,323 mesurée sur gpt-6.1-sol
    # (D-J6/D-J8) ne porte plus, `calibrate --bar major` doit re-mesurer le
    # nouveau juge. Transport `json_schema` (D-J16) via `ROLE_OUTPUT_MODES`.
    # D-J17 (03/11, opérateur) : mimo-v2.6-flash|thinking:off écarté par la
    # requalification κ (κ test −0,084, rappel majeur 0/11 — le thinking:off
    # est porté par le modèle, partagé avec extractor/summarizer : impossible
    # à réactiver pour le seul juge) → qwen/qwen3.8-flash (candidat documenté
    # D-J16, `namer` prouvé, thinking:on). `max_token: 32768` : la pensée du
    # modèle (~15k tokens par verdict) mangeait `16384` entier (mode de panne
    # D-J15, 13/15 appels tronqués en fumée) — le plafond est levé au rôle,
    # jamais au modèle (le `namer` partage qwen3.8-flash).
    "judge": ("qwen/qwen3.8-flash", 32768),
    "namer": ("qwen/qwen3.8-flash", 16384),
    "reviewer": ("z-ai/glm-5.3-flash", 16384),
    # Rôle requis par `config_ready` ; le gate `second_chance_enabled` reste fermé.
    # D-J12 : pivot glm-5.3-flash → le second chance doit être d'une **autre
    # famille** que le pivot et le juge (garde D-M9) : `deepseek-v4.1-flash`.
    # Doctrine « strictement plus fort que translator » non établie (deepseek
    # flash vs glm flash, aucun des deux mesuré comme traducteur) — gate fermé,
    # coût nul ; requalification (force ET pensée coupée du modèle) exigée avant
    # toute ouverture du gate.
    "second_chance_translator": ("deepseek/deepseek-v4.1-flash-1017", 32768),
}

#: Transport de sortie structurée par rôle (défaut `tool_call`, `roles.py`).
#: Juge en `json_schema` (D-J16) : les arguments d'un tool call ne sont pas
#: contraints par grammaire — `issues` y était émis en chaîne, et les longues
#: listes imbriquées y dégradaient (4 jobs tués). Le `response_format` strict
#: impose la forme liste ; le spec effectif entre dans les clés d'idempotence
#: (invariant 6) — le provisioning doit refléter le spec documenté, sinon une
#: base fraîche réintroduit silencieusement le transport défaillant.
ROLE_OUTPUT_MODES: dict[str, str] = {"judge": "json_schema"}

#: Réglages du pilote (`.env` contient `FACTORY_SECOND_CHANCE=1` : la base prime, gate fermé).
SETTINGS: dict[str, object] = {
    # D-B1 (29/10) : budget levé à 1000 sur l'environnement pilote — le coût
    # réel du compte OpenRouter n'a pas d'importance pour les runs d'évaluation.
    "budget_usd": 1000.0,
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
                    session,
                    role,
                    backend_id=backend.id,
                    model=model,
                    max_token=max_token,
                    output_mode=ROLE_OUTPUT_MODES.get(role, DEFAULT_OUTPUT_MODE),
                    bump=False,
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
