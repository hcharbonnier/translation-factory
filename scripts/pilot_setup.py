"""Reproducible LLM configuration for the J1 pilot (plan Appendix E) - no LLM call.

Usage (dedicated database, never `factory.db`):

    $env:FACTORY_DB_URL = "sqlite+aiosqlite:///./pilot.db"
    uv run python scripts/pilot_setup.py

Creates (idempotent) the OpenRouter backend from `FACTORY_LLM_BASE_URL` /
`FACTORY_LLM_API_KEY` (key encrypted by `FACTORY_SECRET_KEY`), registers the
models with the **published** metadata (listing + models.dev + SDK), assigns the
roles and sets the pilot settings. Only the public model listing and
`models.dev` are queried: no generation call, no cost.

**Anti-re-key guard (30/10, `max_token` incident)**: an already registered model
and a role already assigned to the same model are **kept as is** - never
rewritten. The effective spec of a role (`model|max_token|thinking|...`) enters
all idempotency keys: re-running this script on a live database
re-keyed the whole history (a `max_token` change invalidates the corpus
like a model change). Only a **model change** (explicit
decision, e.g. D-J1) reassigns a role; for any other spec adjustment,
the admin webui is the only path.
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


#: Pilot models (operator decision, plan Appendix E.0) - thinking carried by the model row.
MODELS: dict[str, ModelSpec] = {
    "xiaomi/mimo-v2.6-pro": ModelSpec(thinking=True),
    "xiaomi/mimo-v2.6-flash": ModelSpec(thinking=False),
    "deepseek/deepseek-v4.1-flash-1017": ModelSpec(thinking=False),
    "qwen/qwen3.8-flash": ModelSpec(thinking=True),
    "z-ai/glm-5.3-flash": ModelSpec(thinking=True, effort="medium"),
    # D-J1/D-J6 (30/10): judge - initial kappa masked by the non-recalibrated
    # controls, re-measured after B-9/J2-bis.
    "openai/gpt-6.1-sol": ModelSpec(thinking=True),
    # D-J11 (01/11): translator pivot - switches gemini on the paired A/B bench
    # at 100 pairs (majors 18 -> 11, -39 %, McNemar p ~ 0.12; 3 consistent runs).
    # Thinking active: this is the spec measured in the bench (`thinking:on` inherited
    # from the candidate database). D-J12: gemini stays registered (bench measurement
    # model), without a role - over budget in use (0.30 $/translated chapter).
    "google/gemini-3.1-pro-preview": ModelSpec(thinking=True),
    # D-J13 (01/11): judge switched to gemini-3.8-flash - the multi-pass QA
    # was the first cost item (450 gpt-6.1-sol calls = 11.29 $ on a
    # 2.5-chapter attempt). Families: google != z-ai (translator) !=
    # deepseek (second_chance) - D-M9 respected.
    "google/gemini-3.8-flash": ModelSpec(thinking=True),
    # D-J14 (01/11): gemini-3.8-flash (D-J13) still consumes too many credits
    # -> judge on qwen3.8-omni-flash (flash, low cost). Families: qwen != z-ai
    # (translator) != deepseek (second_chance) != anthropic (annotator) -
    # D-M9 respected; family sharing with the `namer` without a contrary rule.
    # D-J16: omni-flash **discarded** - structured output unreliable at volume
    # (issues stringified, truncated lists - 4 jobs killed) ->
    # `xiaomi/mimo-v2.6-flash`, holder of the "reliable structured output"
    # contract (extractor, most-called role), native `thinking:off`.
    "qwen/qwen3.8-omni-flash": ModelSpec(thinking=True),
}

#: role -> (model, max_token). Families: translator = z-ai (D-J12),
#: analyst/council = xiaomi, judge = qwen (D-J17, 03/11:
#: mimo-v2.6-flash|thinking:off discarded by the kappa requalification - major
#: recall 0/11, test kappa -0.084; != translator z-ai != annotator anthropic
#: != second_chance deepseek), namer = qwen (family sharing with the
#: judge without a contrary rule), reviewer = z-ai (namer != reviewer != council).
#: D-J12 (01/11): gemini-3.1-pro (D-J11) is over budget in use (0.30 $
#: for the single translation of a 90-segment chapter) -> pivot
#: `z-ai/glm-5.3-flash`, **assumed cost without measurement** choice (glm was never
#: measured as a translator - the 100-pair A/B = gemini vs mimo).
#: `max_token = None`: historical spec of the translator role (`max_token`
#: incident, 30/10), no arbitrary cap.
ROLES: dict[str, tuple[str, int | None]] = {
    "translator": ("z-ai/glm-5.3-flash", None),
    "analyst": ("xiaomi/mimo-v2.6-pro", 16384),
    "council": ("xiaomi/mimo-v2.6-pro", 16384),
    "extractor": ("xiaomi/mimo-v2.6-flash", 16384),
    "summarizer": ("xiaomi/mimo-v2.6-flash", 8192),
    "chapter_rule_generator": ("xiaomi/mimo-v2.6-flash", 4096),
    # D-J13/D-J14/D-J16/D-J17: the model change requalifies the guard
    # `judge_kappa_min` (0.30) - the kappa 0.323 measured on gpt-6.1-sol
    # (D-J6/D-J8) no longer holds, `calibrate --bar major` must re-measure the
    # new judge. `json_schema` transport (D-J16) via `ROLE_OUTPUT_MODES`.
    # D-J17 (03/11, operator): mimo-v2.6-flash|thinking:off discarded by the
    # kappa requalification (test kappa -0.084, major recall 0/11 - the thinking:off
    # is carried by the model, shared with extractor/summarizer: impossible
    # to re-enable for the judge alone) -> qwen/qwen3.8-flash (documented candidate
    # D-J16, proven `namer`, thinking:on). `max_token: 32768`: the model's thinking
    # (~15k tokens per verdict) ate all of `16384` (failure mode
    # D-J15, 13/15 calls truncated in the smoke test) - the cap is raised at the role,
    # never at the model (the `namer` shares qwen3.8-flash).
    "judge": ("qwen/qwen3.8-flash", 32768),
    "namer": ("qwen/qwen3.8-flash", 16384),
    "reviewer": ("z-ai/glm-5.3-flash", 16384),
    # Role required by `config_ready`; the `second_chance_enabled` gate stays closed.
    # D-J12: pivot glm-5.3-flash -> the second chance must be from **another
    # family** than the pivot and the judge (D-M9 guard): `deepseek-v4.1-flash`.
    # Doctrine "strictly stronger than translator" not established (deepseek
    # flash vs glm flash, neither measured as a translator) - gate closed,
    # zero cost; requalification (strength AND thinking disabled for the model) required before
    # any opening of the gate.
    "second_chance_translator": ("deepseek/deepseek-v4.1-flash-1017", 32768),
}

#: Structured output transport per role (default `tool_call`, `roles.py`).
#: Judge in `json_schema` (D-J16): the arguments of a tool call are not
#: grammar-constrained - `issues` was emitted there as a string, and the long
#: nested lists degraded there (4 jobs killed). The strict `response_format`
#: imposes the list form; the effective spec enters the idempotency keys
#: (invariant 6) - provisioning must reflect the documented spec, otherwise a
#: fresh database silently reintroduces the failing transport.
ROLE_OUTPUT_MODES: dict[str, str] = {"judge": "json_schema"}

#: Pilot settings (`.env` contains `FACTORY_SECOND_CHANCE=1`: the database prevails, gate closed).
SETTINGS: dict[str, object] = {
    # D-B1 (29/10): budget raised to 1000 on the pilot environment - the real
    # cost of the OpenRouter account does not matter for evaluation runs.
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
                    # Anti-re-key guard: the spec of an already registered model
                    # carries idempotency keys - never rewritten here.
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
                    # Anti-re-key guard: a role already assigned to the same model
                    # keeps its exact spec (max_token, thinking...) - rewriting it
                    # re-keyed the whole history (invariant 6).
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
