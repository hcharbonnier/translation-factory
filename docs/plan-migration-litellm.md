# Plan - Migration of the LLM configuration to the LiteLLM SDK

Proposal document - **24 October 2026** - Status: **proposed** (reviewed on 23-24/10 - additional review of 24/10 integrated - **amended on 25/10**: complete removal of `models.yaml`, D-M29 - **amended on 25/10 (2)**: backend UX through presets, D-M30)
References: `AGENTS.md` (invariants), `docs/architecture.md` sections 12-13, `docs/rapport.md`,
`docs/plan-webui.md`, `docs/rapport-ui.md`, `docs/CHECKLIST.md`, `models.yaml` (version 8).
Progress tracking: folded into `docs/CHECKLIST.md` section 9 (the dedicated checklist was removed on 27/10).

> This plan **replaces** the position settled on 22/10 ("editing the config from the UI -
> not retained", `docs/CHECKLIST.md` sections 7/9 and `docs/rapport.md` section 8). The scope is wider
> than a UI: it is a **migration of the LLM layer to the LiteLLM SDK
> ecosystem** (provider registry, model catalog, call path), with
> configuration driven by the web UI and assumed simplifications decided at
> the review of 24/10 (see appendix 1: removal of the fallback model and of the whole
> family-conflict stack).

---

## 0. Request (summary, review of 24/10 included)

1. Move model configuration out of files; configuration **in the
   web UI**, in the **admin section**.
2. Admin space in **three screens**: (1) **Backends** - add backends
   (integrating LiteLLM: providers, model lists, thinking parameters,
   costs); (2) **Models** - add/configure as many models as wanted per
   backend; (3) **Roles** - assign a model to each role.
3. **Thinking**: a **guide card per role** explains the expected qualities;
   the admin chooses the thinking mode **among the options the provider publishes**
   for the model. Responsibility for the configuration lies with the admin.
4. **Family conflicts**: no more detection or management - the whole current stack
   is **removed** (appendix 1).
5. **Fallback model (`fallback`)**: feature **removed** - we want
   certainty about the model used.
6. Protocols: **OpenAI Compatible** and **OpenAI Responses**, through the SDK.
7. Manual specification of a model is still possible.
8. Set the CLI aside for configuration; remove what is no longer
   useful (version pinning, config restore).
9. **All settings from `.env` migrate to the admin section of the UI**,
   except `FACTORY_DB_URL` (+ `FACTORY_SECRET_KEY`, reported exception -
   section 6.3).

Additional review of 24/10 - execution decisions:

10. **Invalidation**: no transitional mechanism - the UI **visually marks**
    the stages whose translated corpus is deprecated ("deprecated
    corpus" badge) and **invites** a rerun; the rerun remains **optional**.
11. **Retries**: single **application-level** layer (D-M25 revised) - the SDK is emitted
    with `num_retries=0`, each attempt goes through the rate gate, and
    exhaustion surfaces as `LlmTransportError`.
12. **`app_settings` schema-typed**: each setting has a type, a default and
    constraints, validated on write (section 6.3).
13. **`.env` connection variables removed**: `FACTORY_LLM_BASE_URL`,
    `FACTORY_LLM_API_KEY`, `OPENAI_URL`, `OPENAI_APIKEY` are read only once
    by the import (section 8), then removed.
14. **Guide cards**: proposed content with SOTA recommendations (appendix 2),
    revisable by the operator.
15. **Cost pilot on 20 chapters** (instead of 100).

Review of 25/10 - **complete removal of `models.yaml`** (D-M29, repeals D-M2):

16. **`models.yaml` removed entirely**: the file, the startup fallback
    (former section 8.6) **and** the import (former section 8, `POST /api/llm/import`, import screen)
    disappear. Backends, models and roles are configured **only** through
    the web UI ("Models" screen); the database is the only config source, with no
    fallback and no second entry path.
17. **No migration mechanism**: configuration is entered in the web UI
    (Backends -> Models -> Roles); `GET /api/llm/export` (JSON without secrets)
    remains the only backup. An unassigned role fails on call with an
    explicit message ("assign a model in the web UI") - no more config
    served from a file.

---

## 1. Analysis of the proposal

### 1.1 What already exists

| Component | Location | Fate in the migration |
|---|---|---|
| Role model | `llm/roles.py` (`RoleConfig`, `ModelsConfig`) | kept, **minus** `fallback` |
| Effective identifier (`spec`) | `RoleConfig.spec` | kept, gains `backend:<id>` (D-M8) |
| Prices | `ModelPrice`, `estimate_cost()` | **removed** - native SDK cost; model off-map / local = **$0** (D-M22) |
| Family conflicts | `family_conflicts`, `_model_family`, `_same_family`, `_same_model_name`, `_VENDOR_PREFIXES`, `_validate_second_chance` | **REMOVED** (appendix 1) |
| Fallback model | `RoleConfig.fallback`, `gateway.py:778-779` (`models_to_try`), batch, manifest | **REMOVED** (appendix 1) |
| Reasoning escalation | `escalate_effort()`, `effort_ladder` (`roles.py:173`) | **kept** (section 7, "escalation" box) |
| `httpx` HTTP gateway | `llm/gateway.py` | **replaced** by the LiteLLM SDK (D-M5) |
| Homegrown thinking params | `gateway.reasoning_params` (double vocabulary `metadata.enable_thinking` + `reasoning`), `_WIRE_EFFORTS*` | **REMOVED** - compatibility handled natively by the SDK (D-M21) |
| Provenance log | `llm_calls` table | kept, gains `backend_id` |
| Run manifest | `runs.models` (`prepass/pipeline.py`) | kept, enriched (backend, `config_version`) |
| Existing web API | `web/routers/llm.py` (`/api/llm/config`, `/api/llm/test`) | extended, becomes the configuration API |
| Web UI display | `AuditPage` (`LlmConfigCard`) | summary + link to the admin space |

### 1.2 The exact gap

The configuration is **replicated in three places** and read by **16 sites**:

| Location | Content | Problem |
|---|---|---|
| `models.yaml` (version 8) | 9 roles, 5 prices, ~100 comment lines | models listed by hand; a model disappearing = discovered by failure |
| `.env` `FACTORY_LLM_BASE_URL` / `FACTORY_LLM_API_KEY` | **a single** backend, a single key | multi-backend impossible; secret in a text file |
| `.env` `OPENAI_URL` / `OPENAI_APIKEY` / `OPENAI_MODEL` | dev/test overlay | a single model for all roles |

The 16 reads: `cli.py` (168, 504), `bible/inherit.py` (795), `temporal/app.py`
(57), `web/routers/bible.py` (75), `orchestration/stages.py` (185, 228, 620, 741),
`orchestration/manager.py` (441), `web/routers/llm.py` (37, 71),
`web/routers/review.py` (780, 900, 944), `web/routers/system.py` (56).

The gateway carries **a single** `base_url` + **a single** `api_key`
(`gateway.py:513-514`): multi-backend requires pushing the endpoint down
to the role - which is precisely what the LiteLLM SDK already does (each call
carries its provider, its `api_base`, its key, its model).

### 1.3 Points of tension with the invariants

| Invariant | Tension | Arbitration |
|---|---|---|
| **1 - Stable IDs, never raw text** | an API key is a secret | encrypted secrets (section 4); model ids remain provider strings but never serve as cache keys |
| **5 - judge from another family** | no more detection or blocking | **invariant carried by the admin**: the guide card of the `judge` role recalls it (method), responsibility is assumed and traced (D-M9) - to be reflected in `AGENTS.md` |
| **6 - invalidation as in a build** | the `spec` contains only the model | the `spec` gains `backend:<id>` (D-M8); no version pinning: a new model version = a different model = a different `spec` (D-M18) |
| **9 - complete provenance** | the manifest does not say which endpoint served | enriched manifest (`backend`, `config_version`) + `llm_calls.backend_id` |
| **AGENTS.md "no LLM hosting"** | unchanged | we describe remote endpoints |

### 1.4 Verdict

Feasible, with three reinforcements from the review of 24/10:

1. **the database is the only source of truth** (the web UI is the only editor);
2. **secrets never leave the server**;
3. **simplification by removal**: fallback and family conflicts
   disappear (appendix 1) - less homegrown code, less ambiguity about the
   model actually used.

---

## 2. Decisions

| # | Decision | Arbitration and justification |
|---|---|---|
| **D-M1** | The LLM configuration lives **in the database**; the web UI is its only editor | a single source of truth, versioned, audited, consistent across web UI, Temporal worker and CLI |
| **D-M2** | *(repealed by D-M29)* `models.yaml` was to remain readable on import and exportable as JSON, without being read at runtime | - |
| **D-M3** | API key **encrypted at rest** (Fernet, `cryptography`), master key in `FACTORY_SECRET_KEY` (outside the repository) | no secret in clear in the database, nor in the logs, nor in backups |
| **D-M4** | The configuration version is an **application-level counter** never derived from the ciphertext | key rotation without translation invalidation |
| **D-M5** | **Maximum adoption of the LiteLLM SDK**: everything the SDK handles natively is **delegated to the SDK** - chat/responses transport, retries, timeouts, error mapping, usage, cost, registry and model listing. Our layer keeps only what the SDK ignores: role config, `spec`/idempotency keys, `llm_calls` enrichment (SDK callbacks), budget cap, `output_mode` envelope, artifacts, manifest | maintainability: multi-provider plumbing and protocols live in the SDK; the project invariants (idempotency, provenance, bounded cost) remain ours |
| **D-M6** | **LiteLLM = provider and metadata registry**: backend presets, model lists, published thinking parameters (`supported_openai_params`), costs (`model_cost`) | the "suggestions surfaced by the provider" come from the registry; the admin chooses |
| **D-M7** | The **thinking mode is chosen by the admin** among the **options the provider publishes** for the model - guided by the role's guide card, never derived automatically | the guide explains the expected qualities, the admin arbitrates and is responsible for it |
| **D-M8** | A role's `spec` gains `backend:<id>` (**stable id**, never the display name nor the `api_base`) | two backends serving the same model name are two different requests (invariant 6); renaming a backend invalidates nothing |
| **D-M9** | **No more detection or management of family conflicts**: the stack (`family_conflicts`, `FamilyConflict`, `_model_family`, `_same_family`, `_same_model_name`, `_normalized_model_name`, `_second_chance_family`, `_VENDOR_PREFIXES`, `_validate_second_chance`) is **removed** (appendix 1) | responsibility falls to the admin (D-M7); the guide card of the `judge` role carries the methodological reminder (invariant 5), without code |
| **D-M10** | The whole configuration space (backends, models, roles) is **reserved for `admin`**; `editor`+ keeps read and test access; **invalidation preview** before saving a role change | admin section; changing the translator model is a heavy act -> confirmation |
| **D-M11** | The API **never** returns a key: `key_set: bool` + hint (`...abcd`); never logged (`llm_calls`, `audit_log`, logs) | the secret never leaves the server |
| **D-M12** | Each run **pins** the `config_version` it uses; the UI alerts if a role has changed since the start of the run | already requested by the checklist ("model pinned in the manifest, alert on change during a run") |
| **D-M13** | Dev/test mode (override with a single model for all roles) is **kept but becomes an admin setting** (`app_settings.dev_override_model`), with a "dev/test mode" banner | do not break the dev/test loop; the override leaves `.env` (D-M23) |
| **D-M14** | The admin space has **three cascading screens**: Backends -> Models -> Roles; each screen depends only on the previous one | the "Roles" page only chooses among already validated objects |
| **D-M15** | A **guide card per role** describes the expected qualities (structured output reliability, reasoning, long context, cost) and the typical thinking; it is information, not a filter (appendix 2) | the admin chooses knowingly; **proposed** content (appendix 2, SOTA recommendations), revisable by the operator |
| **D-M16** | A model's thinking profile takes the `reasoning_options` form (`{"type":"effort","values":[…]}`, `{"type":"toggle"}`, `{"type":"budget_tokens"}`) ; `RoleConfig` gains `reasoning_budget: int\|None` | covers effort / toggle / budget without homegrown vocabulary; accepted values = those the provider publishes |
| **D-M17** | **The fallback model (`fallback`) is removed** (appendix 1): we want certainty about the model used; a failure remains a failure | retries (native to the SDK) but **never** a model switch; provenance always says exactly which model produced what |
| **D-M18** | **No model version pinning**: a new version = a different model (new provider id) = different `spec` = correct invalidation | no version mechanism to manage; the existing semantics suffice |
| **D-M19** | Backend renaming **allowed** (the stable id carries the `spec`); deleting a model = **allowed with a warning**, the assignments of the roles concerned are **removed with it** (revision of 26/10: `unassigned_roles` response, log - the role becomes "to assign" again); deleting a backend = refused (409) **as long as added models are registered on it** (catalog candidates leave with it, listing cache) and orphan assignments leave too; the configuration history is **viewable, without restore** | no restore: the database is the current truth, the history serves auditing; never a phantom assignment pointing to nothing |
| **D-M20** | Escalation (`effort_ladder`): kept **only for effort-based profiles**; a `toggle` or `budget` model does not escalate (budget set by the admin) | a single escalation mechanism = simple and robust; a parallel "budget" ladder is not justified today |
| **D-M21** | **Homegrown thinking params removed** (double vocabulary, `_WIRE_EFFORTS*`): multi-model compatibility is **natively handled by the SDK**. For a local model or a specific case, the admin adds the backend's **headers** (key/value) themselves - the configuration specific to each model is their responsibility | no more compatibility workaround in the code; the SDK maps the levers (`reasoning_effort`, `thinking`, budget) to each provider - **revision 01/11/2026**: false premise for the `thinking: false` kill-switch on OpenRouter (ignored, thinking runs and reasoning is billed - measured probe: 12 reasoning tokens for 3 output tokens); the **transport** now maps this kill-switch to the endpoint's native lever `reasoning: {"enabled": false}` (0 token measured) - targeted provider mapping of the SDK lever, outside the application dialect |
| **D-M22** | **No price override**: the cost comes from the SDK map; a model off-map or local is counted at **$0** | cost of local models assumed at 0; no price column to maintain; the budget remains bounded on the cost actually billed |
| **D-M23** | **All `.env` settings migrate to the admin section** (`app_settings` table), except `FACTORY_DB_URL` (requested exception) and `FACTORY_SECRET_KEY` (**reported exception**: the encryption key cannot live in the database it protects) | a single configuration surface; `.env` is reduced to two variables |
| **D-M24** | **No transitional mechanism for invalidation**: the stages whose translated corpus is deprecated are **visually marked** ("deprecated corpus" badge + segment volume) and **invited** to rerun; the rerun remains **optional** (never automatic) | continuity is not interrupted: the marking informs, the user arbitrates the pace and cost of reprocessing |
| **D-M25** | **Application-level retries, single layer** (revision of 05/12/2026): the SDK is emitted with `num_retries=0`; the gateway replays transient failures (408/409/425/429/5xx, connection, timeout) and each attempt goes through the rate gate. Settings `llm_max_attempts` (1..15, default 3), `llm_retry_base_delay_s` (default 1 s), `llm_retry_max_delay_s` (default 30 s) reintroduced in `app_settings`; `Retry-After` honored. Exhaustion surfaces as `LlmTransportError`, never as `LlmResponseError` | a single retry layer, each emission gated; no ambiguous interaction with Temporal resume |
| **D-M26** | **`app_settings` is schema-typed**: registry `SETTING_SCHEMAS` (key -> type, default, constraints); validation on write (400 on violation), typed read | no opaque value: an input error is refused on save, never discovered at runtime |
| **D-M27** | **The `.env` connection variables are removed** (`FACTORY_LLM_BASE_URL`, `FACTORY_LLM_API_KEY`, `OPENAI_URL`, `OPENAI_APIKEY`): read only once by the import (section 8), then removed | the connection lives in `llm_backends` (multi-backend); no endpoint or secret in `.env` |
| **D-M28** | **Cost pilot on 20 chapters** (instead of 100), `bench --witness`, real prices | price extrapolation sufficient at controlled cost; scaling remains conditioned by the project milestones |
| **D-M29** | **`models.yaml` removed entirely** (file, startup fallback, YAML import and its screen/API): backends, models and roles are configured **only** through the web UI; the database is the only source, with no file fallback - an unassigned role fails on call with an explicit message | review of 25/10: keeping the file (D-M2) maintained a second configuration source and a parallel entry path; the secret-free JSON export (section 6.4) remains the only backup, the "no restore" doctrine (D-M19) applies as is |
| **D-M30** | **The "Backends" screen offers the backends known to the LiteLLM SDK** (curated registry: provider, endpoint, protocol pre-filled and locked); **custom configuration** (free address, protocol, headers, provider key) is open only on the **"OpenAI Compatible"** entry. Self-hosted presets (Ollama, vLLM, LM Studio) keep their editable service address - it is a deployment parameter, like the API key | the admin no longer enters provider/protocol/address by hand for a known backend; choosing the type does the configuration; the custom type keeps the door open to specific cases |

---

## 3. Data model

### 3.1 New tables (migration `0015`)

```python
class LlmBackend(Base):
    """Un backend LLM (provider + adresse + secret)."""

    __tablename__ = "llm_backends"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)   # "bk_" + 12 hex — id stable, dans le `spec`
    name: Mapped[str] = mapped_column(String(120), unique=True)     # affiché, renommable (D-M19)
    provider: Mapped[str] = mapped_column(String(64))               # clé registre LiteLLM (ex. "openrouter", "openai", "ollama")
    base_url: Mapped[str] = mapped_column(String(512))
    protocol: Mapped[str] = mapped_column(String(32))               # openai_chat | openai_responses
    api_key_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    key_hint: Mapped[str | None] = mapped_column(String(8), nullable=True)      # "…abcd"
    key_cipher_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    extra_headers: Mapped[dict[str, Any] | None] = mapped_column(JsonType)   # clé/valeur, saisies par l'admin (cas spécifiques, modèles locaux — D-M21)
    timeout_s: Mapped[float] = mapped_column(Float, default=600.0)
    max_concurrency: Mapped[int] = mapped_column(Integer, default=0)  # 0 = illimité
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)


class LlmModel(Base):
    """Modèle enregistré sur un backend (choisi et configuré par l'admin)."""

    __tablename__ = "llm_models"
    __table_args__ = (UniqueConstraint("backend_id", "model_name", name="uq_llm_models_backend_model"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    backend_id: Mapped[str] = mapped_column(ForeignKey("llm_backends.id", ondelete="CASCADE"), index=True)
    model_name: Mapped[str] = mapped_column(String(256))     # id fournisseur (litellm "model")
    source: Mapped[str] = mapped_column(String(16))          # provider | manual | catalog
    context_window: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Pas de colonne de prix (D-M22) : coût = carte du SDK (`model_cost`),
    # affiché en info ; hors carte / local = 0 $.
    supports_structured_output: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # Profil de thinking (D-M16), forme `reasoning_options` :
    reasoning_options: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    # Choix de l'admin (D-M7) — le mode de thinking actif pour ce modèle :
    thinking: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    reasoning_effort: Mapped[str | None] = mapped_column(String(16), nullable=True)
    reasoning_budget: Mapped[int | None] = mapped_column(Integer, nullable=True)
    raw: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LlmRole(Base):
    """Affectation d'un modèle à un rôle."""

    __tablename__ = "llm_roles"

    role: Mapped[str] = mapped_column(String(32), primary_key=True)
    backend_id: Mapped[str] = mapped_column(ForeignKey("llm_backends.id"), index=True)
    model: Mapped[str] = mapped_column(String(256))
    max_token: Mapped[int | None] = mapped_column(Integer, nullable=True)
    effort_ladder: Mapped[list[str] | None] = mapped_column(JsonType)   # escalade (§7)
    output_mode: Mapped[str] = mapped_column(String(16), default="tool_call")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_by: Mapped[int | None] = mapped_column(Integer, nullable=True)


class AppSetting(Base):
    """Settings d'application (ex-`.env`, D-M23)."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)   # ex. "budget_usd", "judge_passes"
    value: Mapped[Any] = mapped_column(JsonType)                     # typé selon `SETTING_SCHEMAS` (§6.3, D-M26)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_by: Mapped[int | None] = mapped_column(Integer, nullable=True)


class LlmConfigVersion(Base):
    """Journal de configuration : audit + épinglage de run (D-M12). Pas de restore (D-M19)."""

    __tablename__ = "llm_config_versions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    version: Mapped[int] = mapped_column(Integer, unique=True, index=True)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JsonType)   # config effective (sans secret)
    changed_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
```

Thinking lives on the **model** (the admin's choice among the provider's
options, D-M7) and not on the role: two roles sharing the model share the
same mode, which guarantees that what the admin chose is what goes out in the
request. The role nonetheless remains the resolution key (`role -> model`).

### 3.2 Existing modifications (migration `0016`)

- `llm_calls.backend_id : str | None` (indexed) - provenance: which backend served.
- `runs.models` (manifest): `{role: {backend, backend_id, model, thinking,
  reasoning_effort, reasoning_budget, max_token, output_mode}}` + `runs.config_version`.
  The old manifests (with `fallback`) remain readable by the Provenance
  page (both forms are displayed).
- **Removed**: `fallback` everywhere (role fields, `gateway.models_to_try`,
  batch, `schemas.RoleConfigOut.fallback`, manifest) - appendix 1.

### 3.3 The configuration service

New module `src/factory/llm/config_store.py`:

```python
async def load_models_config(session) -> ModelsConfig          # rôles depuis la base
async def save_role(session, role, payload, user_id) -> ModelsConfig
async def effective_models(session) -> ModelsConfig
```

`ModelsConfig` remains the in-memory structure; `RoleConfig` loses `fallback`
and gains `backend_id`; no price map (D-M22: cost = SDK map). The `spec`:

```
<backend_id>:<model>|thinking:on|effort:high|max_token:4096|output:json_schema
```

`effort_ladder` remains excluded from the `spec` (it drives escalation, not
the base request); escalation produces a variant whose `spec` carries the
escalated effort (already the case today, invariant 6).

### 3.4 Consequence: mass invalidation on the switchover

Adding `backend:` to the `spec` changes the key of all translated segments. This is the
correct behavior (invariant 6); the switchover is **announced** and the UI displays the
impact radius before saving (section 7.4). *(The former "single imported backend"
scenario disappeared with the import - D-M29.)*

**No transitional mechanism (D-M24)**: deprecation is **visual and
optional**. The stages whose translated corpus is deprecated (cache key
changed) carry a **"deprecated corpus" badge** in the pipeline view, with the
volume of segments concerned and an invitation to rerun the stage. The rerun
is **never automatic**: the user decides the pace and cost of
reprocessing; nothing is erased, the old corpus remains viewable until the
reprocessing is actually done.

---

## 4. Secrets: API key storage

1. **Never in clear**: neither in the database, nor in the logs, nor in `audit_log`, nor in
   `llm_calls`, nor in backups.
2. **Encryption at rest**: `cryptography` (Fernet), master key in
   `FACTORY_SECRET_KEY` (outside the repository).
3. **No master key => no stored key**: the API refuses to save a
   key; backends without authentication (local inference) remain usable.
4. **Rotation**: `key_cipher_id` identifies the master key that encrypted each
   row; `POST /api/llm/secrets/rotate` re-encrypts everything. Rotation does not change
   the `config_version` (D-M4): no translation invalidated.
5. **Minimal API return**: `key_set: true`, `key_hint: "...abcd"`. Writing a
   key is "new value or absent": never a read-back.
6. Module `src/factory/llm/secrets.py`: `master_key()`, `encrypt()`,
   `decrypt()`, `hint()`.

| Endpoint | Response | Never |
|---|---|---|
| `GET /api/llm/backends` | `id, name, provider, protocol, base_url, key_set, key_hint, ...` | `api_key` |
| `POST /api/llm/backends/{id}/test` | `{ok, latency_ms, models_listed, error}` | the key, the headers |

---

## 5. LiteLLM SDK: the call path

### 5.1 What the SDK handles

| Need | LiteLLM tool | Note |
|---|---|---|
| Chat call | `litellm.acompletion(model=..., api_base=..., api_key=...)` | each call carries its backend |
| Responses call | `litellm.responses(...)` | OpenAI Responses without a homegrown adapter |
| Retries / timeouts / errors | application-level policy around the SDK | retries **application-level only** (D-M25 revised): `num_retries=0`, each attempt gated, bounded backoff and `Retry-After`; each attempt logged (section 5.2) |
| Usage (tokens, cached, reasoning) | native SDK usage | our homegrown parsing is **removed** |
| Call cost | `litellm.completion_cost` + `model_cost` | our homegrown price map is **removed**; off-map / local = $0 (D-M22) |
| Provider registry | `litellm_provider`, presets | feeds the "Backends" screen |
| Model list | registry + `litellm.model_cost` | feeds the "Models" screen |
| Thinking parameters | `supported_openai_params`, `reasoning_effort` | feeds the admin's choice (D-M7) |
| Costs / context | `model_cost` (4,261 entries) | feeds the model information card |
| Multi-providers | 100+ | OpenRouter, OpenAI, Ollama, vLLM, SGLang, DeepSeek, Mistral, Groq, Together, Azure, Bedrock, Vertex... |

### 5.2 What stays with us (the SDK does not touch it)

- `RoleConfig` / `spec` / idempotency keys (`translation_key`, `repair_key`,
  `judge_key`, `scene_key`);
- `llm_calls` log: **fed by the SDK callbacks** (each attempt,
  including retries), enriched with our fields (role, `spec`, `backend_id`,
  `prompt_version`, `bible_version`, `payload_ref`);
- **budget cap** (cost = SDK map; off-map / local = $0 - D-M22);
- `output_mode` envelope (`tool_call` / `json_schema` / `auto` with fallback) - the
  structured body is built by us, passed to the SDK;
- the admin's thinking choice (`thinking` / `reasoning_effort` /
  `reasoning_budget`) passed as is to the SDK params - **no homegrown
  dialect** (D-M21);
- artifacts (`payload_ref`), run manifest + `config_version` pinning;
- per-backend concurrency limiter (simple semaphore) and per-model affinity
  gate: **kept** - not handled natively by the SDK (specifics of our
  call path);
- batch path: **native SDK where the provider supports it**; otherwise no batch
  mode for that provider's models (settled, section 14.2).

### 5.3 Thinking: what the provider surfaces, what the admin chooses

1. The LiteLLM registry (+ `models.dev`, provider listing) publishes, **per
   model**, the thinking options (`reasoning_options`): list of efforts
   (`minimal/low/medium/high/xhigh/max`...), or `toggle` alone, or `budget_tokens`
   (with bounds).
2. The "Models" screen displays these options; the admin **chooses** the model's
   active mode (thinking on/off, effort, budget) - D-M7.
3. The role's guide card (appendix 2) explains the expected qualities to guide
   this choice; responsibility lies with the admin (D-M9).
4. The SDK **natively maps** the levers to each provider (D-M21) - no more
   homegrown dialect. Specific cases (local models, headers expected by a
   backend) fall under the **headers added by the admin** (`extra_headers`,
   key/value): the configuration specific to each model is their responsibility.

### 5.4 Reasoning escalation (what it is)

`effort_ladder` + `escalate_effort()` (`roles.py:173`): when a translation window
is flagged **difficult** (C2.2 signal or scene risk), the translator's reasoning
effort is **escalated** along an ordered ladder (default `low -> mid -> high -> xhigh`),
aiming at the second-to-last rung then the last. Goal: spend more reasoning
**only** on hard passages, without raising the effort everywhere (cost).
Escalation applies only to the `translator` role; the escalated variant carries
its own `spec` (hence its own idempotency key, invariant 6).

New rule with the `reasoning_options` profiles (D-M16) - **decision D-M20**:
escalation concerns only **effort-based** profiles; the `effort_ladder` is
filtered on the rungs published by the model. A `toggle` or
`budget_tokens` profile **does not escalate** (the budget is set by the admin): a single
escalation mechanism, without a parallel ladder. A budget escalation is not
justified today; it would remain a possible extension if the need arises.

| Model profile | Escalation |
|---|---|
| `effort` (list of rungs) | `effort_ladder` among the published rungs |
| `budget_tokens` | **none** (budget set by the admin) |
| `toggle` | **none** (nothing to grade) |

### 5.5 Pros / cons of integrating the LiteLLM SDK

| | Pros | Cons |
|---|---|---|
| Providers | 100+ providers; adding a provider = configuration, not code | heavy dependency (openai, tiktoken, ...): transitive tree, slower install and import |
| Protocols | `acompletion` **and** `responses` without a homegrown adapter | the mapping of our params to its own can silently differ from one version to the next |
| Metadata | `model_cost`, `supported_openai_params`, contexts: exactly what the UI asks for | map maintained by the community: cross-check with `models.dev` |
| Behavior | retries, timeouts, error mapping maintained upstream | opacity: internal retries duplicating ours, exceptions to reclassify |
| Code | removal of ~1,600 lines of transport (`gateway.py`, `batch.py`) | rewriting of the tests at the SDK boundary (`test_gateway.py`, ~1,200 lines) |
| Provenance | - | SDK drift: a version upgrade can alter the requests without changing the `spec` |
| Non-OpenAI providers | Bedrock, Vertex, Gemini native "for free" | new cases to test if we enable them |

**Decision of 24/10: maximum adoption of the SDK** - everything the SDK handles
natively is delegated (D-M5). The table above serves as a record of the arbitrations;
the "homegrown `httpx`" alternative is **discarded** (its interest - control of the request
body - is covered by the contract tests at the SDK boundary).

Safeguards of a maximum adoption:

1. `litellm` is imported only by `client.py` (dependency isolation);
2. **logging of each attempt via the SDK callbacks**: the SDK retries are adopted,
   each attempt (failure included) surfaces in `llm_calls` so that the budget and
   provenance remain exact - **native SDK support, assumed**;
3. the **SDK version is pinned (`litellm==0.106.3`) and recorded in the
   manifest** (`runs.config`): the drift of a version upgrade becomes visible
   in provenance;
4. contract tests at the SDK boundary + before/after comparison set at the
   switchover (M5): the requests produced must be identical to those of the
   `httpx` client on the test corpus.

---

## 6. HTTP API

Routing under `/api/llm`; writing reserved for `admin` (D-M10), tests for `editor`+,
read for `reader`.

### 6.1 Backends

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/llm/provider-presets` | known backends offered on the "Backends" screen (D-M30) |
| `GET` | `/api/llm/backends` | list (never a key) |
| `POST` | `/api/llm/backends` | creation (`name`, `provider`, `protocol`, `base_url`, `api_key`?, ...) |
| `PATCH` | `/api/llm/backends/{id}` | modification, **renaming allowed** (D-M19) |
| `DELETE` | `/api/llm/backends/{id}` | **refused** as long as **added models** are registered on it (409, explicit list); catalog candidates and orphan role assignments are removed with the backend (D-M19 revision, 26/10) |
| `POST` | `/api/llm/backends/{id}/test` | connectivity + capabilities test (logged) |
| `GET` | `/api/llm/backends/{id}/models` | registered models + cache |
| `POST` | `/api/llm/backends/{id}/models/refresh` | queries the registry/provider |
| `POST` | `/api/llm/backends/{id}/models` | **manual add** of a model |
| `DELETE` | `/api/llm/backends/{id}/models/{model_name}` | **allowed even if assigned to roles** - warning: response `{model_name, unassigned_roles}` (assignments **removed** with the model, role "to assign"), 404 if unknown model (D-M19 revision, 26/10) |

### 6.2 Roles

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/llm/roles` | roles + assignment + `spec` + guide card |
| `PUT` | `/api/llm/roles/{role}` | assignment of a model; **structural** validation only (D-M9) |
| `POST` | `/api/llm/roles/{role}/test` | minimal logged call |
| `GET` | `/api/llm/roles/{role}/impact` | invalidation radius of the projected change |

No more family-conflict endpoint (detection is removed).

### 6.3 Application settings (`.env` -> admin, D-M23)

`app_settings` table (key/value typed according to the `SETTING_SCHEMAS` schema,
D-M26; edited in the admin section, versioned in `llm_config_versions`) -
complete inventory of the current `.env`:

| `.env` variable | Destination |
|---|---|
| `FACTORY_DB_URL` | **stays in `.env`** - requested exception (bootstrap: the database must exist before the config) |
| `FACTORY_SECRET_KEY` | **stays in `.env`** - **reported exception**: the encryption key cannot live in the database it protects (D-M3) |
| `FACTORY_LLM_BASE_URL`, `FACTORY_LLM_API_KEY` | **removed** (D-M27) - read only once by the import (section 8) to create the default backend, then removed |
| `OPENAI_URL`, `OPENAI_APIKEY` | **removed** (D-M27) - same |
| `OPENAI_MODEL` | admin setting `dev_override_model` (D-M13) |
| `FACTORY_LLM_TIMEOUT`, `FACTORY_LLM_MAX_CONCURRENCY` | admin settings (global defaults; per-backend override) |
| `FACTORY_LLM_MAX_ATTEMPTS`, `FACTORY_LLM_RETRY_BACKOFF` | **removed**; replaced by the admin settings `llm_max_attempts`, `llm_retry_base_delay_s`, `llm_retry_max_delay_s` (D-M25 revised) |
| `FACTORY_LLM_PHASE_CONCURRENCY`, `FACTORY_ARC_CONCURRENCY` | admin settings |
| `FACTORY_BUDGET_USD` | admin setting (budget cap) |
| `FACTORY_BATCH` | admin setting (batch enabled; effect limited to supported providers) |
| `FACTORY_SECOND_CHANCE` | admin setting (gate) |
| `FACTORY_JUDGE_PASSES`, `FACTORY_JUDGE_PASSES_REINFORCED` | admin settings |
| `FACTORY_ARTIFACTS_DIR`, `FACTORY_PROMPTS_DIR`, `FACTORY_ARCHIVE_DIR`, `FACTORY_LOCALES_DIR` | admin settings (paths) |
| `FACTORY_LOG_LEVEL` | admin setting |
| `FACTORY_DEFAULT_TARGET_LANGUAGE` | admin setting |
| `FACTORY_TEMPORAL_ADDRESS` | admin setting `temporal_address` |
| `FACTORY_WEB_COOKIE_SECURE`, `FACTORY_WEB_SESSION_TTL_HOURS` | admin settings `web_cookie_secure`, `web_session_ttl_hours` |
| `FACTORY_MODELS_FILE` | **removed** - one-off import source (section 8) |

#### Typed schema (`SETTING_SCHEMAS`, D-M26)

Each key is described once and for all in an application registry
(`src/factory/llm/config_store.py::SETTING_SCHEMAS`): **type, default,
constraints**. The API validates every write against this registry (400 + plain-language
message on violation); the read returns the already typed value. The
form of the "Settings" screen is **generated from the registry** - no
double type/UI declaration.

| Key | Type | Default | Constraints |
|---|---|---|---|
| `budget_usd` | `float` | `100.0` | `>= 0` (0 = without cap) |
| `llm_timeout_s` | `float` | `600.0` | `> 0` |
| `llm_max_concurrency` | `int` | `0` | `>= 0` (0 = unlimited) |
| `llm_phase_concurrency` | `int` | `4` | `>= 0` (0 = unlimited) |
| `arc_concurrency` | `int` | `2` | `>= 1` |
| `batch_enabled` | `bool` | `false` | - |
| `second_chance_enabled` | `bool` | `false` | - |
| `judge_passes` | `int` | `3` | `>= 1`, `<= 10` |
| `judge_passes_reinforced` | `int` | `10` | `>= 1`, `<= 20` |
| `artifacts_dir` | `path` | `artifacts` | relative or absolute directory, without `..`, creatable |
| `prompts_dir` | `path` | `prompts` | same |
| `archive_dir` | `path` | `archive` | same |
| `locales_dir` | `path` | `locales` | same |
| `log_level` | `enum` | `INFO` | `DEBUG\|INFO\|WARNING\|ERROR\|CRITICAL` |
| `default_target_language` | `str` | `fr` | language code (known profile or BCP-47 code) |
| `temporal_address` | `str` | `localhost:7233` | `host:port` - applied at worker startup (restart required) |
| `web_cookie_secure` | `bool` | `true` | - |
| `web_session_ttl_hours` | `int` | `168` | `>= 1` |
| `dev_override_model` | `str\|null` | `null` | free model name; set = "dev/test mode" banner (D-M13) |

Common rules: strict type (no silent coercion from `str` to
`int`); numeric bounds checked; `enum` on closed values; `path`
relative accepted, absolute accepted only for the four root directories
(`artifacts_dir`, `prompts_dir`, `archive_dir`, `locales_dir`: a Docker
deployment mounts `/data/artifacts`), `..` refused in all cases; the anchoring of an
absolute path follows the platform (POSIX `/...`, Windows `C:/...`) without
cross-normalization; the sub-paths
provided by the user (artifact read/downloaded, export `output_dir`) keep
their own confinement guard, never weakened by this permissiveness;
any unknown key is refused (no `extra`). The registry also carries
the **display order** and the **help label** (i18n) of each setting.

Notes:

- **Bootstrap**: on first startup, `app_settings` is filled with the
  schema default values, then the import (section 8) can take over the values from the
  existing `.env`/`models.yaml`. A database configuration always takes precedence over
  `.env`.
- **Effect**: a setting change that affects requests (judge passes,
  budget, batch, dev override...) is logged and applied under the same regime
  as the config (`config_version` pinning, D-M12); `runs.config` records
  the effective snapshot.
- `.env.example` is reduced to the two variables above; `config.py` now carries
  only `db_url` + `secret_key` + reading of `app_settings` (typed).

### 6.4 Catalog, import/export, secrets

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/llm/catalog` | enriched catalog (sources, freshness) |
| `POST` | `/api/llm/catalog/refresh` | refreshes LiteLLM registry + `models.dev` (cache) |
| `GET` | `/api/llm/export` | JSON export (without secrets) |
| `GET` | `/api/llm/versions` | configuration history (viewing, **no restore** - D-M19) |
| `GET` | `/api/llm/secrets/status` | `{master_key_set, cipher_id}` |
| `POST` | `/api/llm/secrets/rotate` | re-encryption of keys |

**Structural** contracts (blocking): `max_token` integer > 0; `output_mode in
{tool_call, json_schema, auto}`; `effort_ladder` list >= 2 strictly increasing;
`reasoning_effort`/`reasoning_budget` conforming to the model profile; `thinking:
false` + `reasoning_effort` refused. The messages carry the vocabulary of the
configuration validation (`config_store`).

---

## 7. Interface

**`/models`** space ("Models"), "Operations" section of the rail. Three cascading
screens (D-M14), write access `admin`:

1. **Backends** - list: name, provider, protocol, `base_url`, `key_set` +
   `key_hint`, state, `models_count`, last query. Form:
   **known-backend selector (D-M30)** - LiteLLM registry presets
   (provider, endpoint, protocol pre-filled and locked; editable service
   address for self-hosted presets) or the **"OpenAI
   Compatible"** entry which alone opens the custom configuration: name, provider,
   protocol, `base_url`, key (write-only),
   **additional headers (key/value - D-M21)**, timeout, concurrency. Actions: test, refresh, duplicate, disable,
   delete (409 if used). "Missing master key" banner if
   `FACTORY_SECRET_KEY` is absent.
2. **Models** - for a backend: registered models + "add a model".
   Fields: model (registry + listing, **free entry always possible**),
   context, cost (**SDK map, read-only** - off-map / local = $0),
   **thinking profile** (options published by the provider -> admin's choice),
   structured output, active.
3. **Roles** - one card per role (9 roles), preceded by its **guide card**
   (appendix 2): backend, model (registered models + free entry), thinking,
   thinking mode (model options), budget, output cap, escalation
   ladder, output transport. No more "fallback" field (D-M17).

On the right: model information card (context, SDK map cost,
capabilities, freshness); off-map or local: "$0 cost" (D-M22).

Outside the cascade: a **"Settings"** screen carries the application settings (section 6.3,
former `.env`) - budget, judge passes, gates, paths, concurrency, retries, log
level, target language, dev override ("dev/test mode" banner when set).

### 7.1 Escalation (box in the "Roles" card)

The escalation ladder concerns only the translator; the UI explains its role
(section 5.4) and offers the rungs conforming to the model profile.

### 7.2 Manual selection

Free field with suggestions; an identifier outside the catalog is registered
`source="manual"` (unknown metadata tolerated), usable immediately.

### 7.3 Test and diagnosis

`POST /api/llm/roles/{role}/test` - minimal logged call (same as today);
result: ok/ko, model, latency, cost, excerpt, error.

### 7.4 Impact on invalidation

`GET /api/llm/roles/{role}/impact`: identical `spec` -> "no effect";
different -> number of chapters/segments invalidated + warning ("this
change reprocesses the role, as in a build"); for `translator`, global
impact -> explicit confirmation. The same finding feeds the **"deprecated
corpus" badge** of the pipeline/stage views (D-M24): the volume concerned is displayed
and a rerun is **offered**, never triggered.

### 7.5 Replacement of the existing

`AuditPage` -> `LlmConfigCard` kept read-only + link "Manage in
Models"; `GET /api/system/health` displays "N backends - N roles - config vN";
`SystemPage` "Models" box.

### 7.6 i18n and help

Keys `locales/parts/73-models.en.json`; help topics (`models.backends`,
`models.roles`, `models.thinking`, `models.impact`); help links and duplicates
checked by `i18n:check`; the other languages are generated on demand;
"simple words" mode respected.

---

## 8. Former migration from `models.yaml` - **removed (D-M29)**

The migration by file import (default backend from `.env`, writing
of the 9 roles from `roles:`, thinking convergence, settings takeover,
startup fallback) is **removed** with the file itself (review of
25/10). New regime:

1. Configuration is entered **only** in the web UI ("Models" screen):
   Backends -> Models -> Roles -> Settings. There is no other entry
   path (no more YAML import, no more file reading).
2. `GET /api/llm/export` produces a versionable JSON without secrets (section 6.4);
   no restore (D-M19): the export serves auditing and readable backup.
3. The `.env` settings remain readable as **base values** as long as no
   setting is entered in `app_settings` (D-M23); `.env` is reduced to
   `FACTORY_DB_URL` + `FACTORY_SECRET_KEY`, plus a residual default connection
   for calls without an attached backend (display, tests).
4. **No file fallback**: an unassigned role fails on call with an
   explicit message ("assign a model in the web UI"); the
   "Models" screen displays the "Incomplete configuration" banner as long as the
   9 roles are not assigned.

---

## 9. Roles, permissions, log

| Action | `reader` | `editor` | `admin` |
|---|---|---|---|
| Read backends / models / roles / catalog | yes | yes | yes |
| Test a role / a backend | no | yes | yes |
| Add / configure a model | no | no | yes |
| Assign a model to a role | no | no | yes |
| Create / modify / delete a backend | no | no | yes |
| Import / export the configuration | no | no | yes |
| Master key rotation | no | no | yes |

Audit (`audit_log`, invariant 9): `llm.backend.created|updated|deleted`,
`llm.backend.tested`, `llm.model.added|updated|deleted`, `llm.role.updated`
(old/new `spec`, without secrets, with `reason`), `llm.catalog.refreshed`,
`llm.config.imported`, `llm.secrets.rotated`. The detail never contains a key.

---

## 10. Tests

| Level | Subject |
|---|---|
| `tests/unit/test_secrets.py` | encryption/decryption, wrong key, `hint`, non-reversibility |
| `tests/unit/test_config_store.py` | read/write, version bump, structural validation, `spec` with `backend:`, typed `SETTING_SCHEMAS` schema (types, defaults, bounds, refusal of unknown keys) |
| `tests/unit/test_presets.py` | presets registry (D-M30): uniqueness, known LiteLLM keys, a single custom, consistent endpoints |
| `tests/unit/test_catalog.py` | LiteLLM registry, `/models`, `models.dev`, cache/TTL, manual entry |
| `tests/unit/test_effective_reasoning.py` + `tests/unit/test_llm_client.py` | `reasoning_options` profiles (effort/toggle/budget), mapping to SDK params, per-profile escalation (section 5.4) |
| `tests/unit/test_llm_client.py` | SDK envelope: call params (provider, `api_base`, model), `output_mode`, callbacks -> `llm_calls` (failed attempts included), SDK cost (0 off-map), budget |
| `tests/web/test_llm_config.py` (rewritten) | CRUD backends/models/roles, CSRF, 409 (backend/model in use), no key in responses, logged test, impact, secret-free export |
| `tests/web/test_config_import.py` | **removed** (D-M29: no more YAML import; the secret-free export test lives in `test_llm_config.py`) |
| `tests/integration/test_translation_pipeline.py` | run with DB config; invalidation by `spec` change |
| `tests/unit/test_freeze.py` (extended) | manifest: `backend` + `config_version`; reading of old manifests |

**Removed** (appendix 1, D-M29): the tests of the family stack and of the fallback
model (`test_gateway.py`, `test_batch.py`, `test_factory.py`: `fallback` blocks),
the `models.yaml` loading tests (`test_roles.py` rewritten on the in-memory
model) and the import tests (`test_config_import.py`). Non-regression
is assessed on the remaining scope (981 green tests on 25/10).

---

## 11. Execution order

| Milestone | Content | Completion criterion |
|---|---|---|
| **M1 - Foundation** | tables (section 3.1), migration `0015`, `secrets.py`, `config_store.py`, `cryptography` | DB CRUD + green unit tests |
| **M2 - Resolution** | `ModelsConfig` from the database; `RoleConfig.backend_id`; `spec` with `backend:`; **removal of fallback + family stack** (appendix 1); replacement of the 16 `load_models(...)` | the 16 sites read the database; no file fallback (D-M29) |
| **M3 - API** | section 6 endpoints; audit; `llm_calls.backend_id` (migration `0016`); enriched manifest | `tests/web/test_llm_config.py` green |
| **M4 - UI** | three screens (Backends/Models/Roles) + **Settings** screen (section 6.3), guide cards, thinking choice, manual entry, test, impact, English i18n + help (other languages on demand); Audit/System/health tweaks | green front build, green `i18n:check` |
| **M5 - LiteLLM SDK** | `litellm==0.106.3` dependency; `factory/llm/client.py` wrapping `acompletion`/`responses`; **callbacks -> `llm_calls`** (failed attempts included); native cost (0 off-map); removal of homegrown thinking params and homegrown transport (`gateway.py`, `batch.py` -> SDK batch) | green tests at the SDK boundary + before/after comparison |
| **M6 - Switchover** | JSON export, `.env.example`, docs (`architecture`, `rapport`, `CHECKLIST`, `AGENTS.md` - invariant 5 requalified), invalidation announcement | end-to-end run on the config entered in the web UI + **cost pilot on 20 chapters** (D-M28) |

M1->M2->M3 indispensable; M4 = business value; M5 = the SDK migration (core of the
title of this plan); M6 = final switchover. **M5 can be moved ahead of M4** if one
prefers to secure the call layer first.

---

## 12. Risks and safeguards

| Risk | Impact | Safeguard |
|---|---|---|
| Loss of the master key | unreadable keys | rotation + re-entry; the UI signals it |
| Mass invalidation on switchover | full retranslation | announced + impact radius; visual "deprecated corpus" marking, **optional** rerun (D-M24) |
| Behavior regression SDK vs homegrown `httpx` client | request differences (params, retries, errors) | tests at the SDK boundary; comparison on a set of requests before switchover (M5) |
| Undetected family conflict (stack removed) | self-preference bias (invariant 5) | **admin responsibility** (D-M9) + reminder in the `judge` role's guide card |
| Fallback model removed -> failure = failure | availability | native SDK retries; certainty of the model used prevails (D-M17) |
| Configuration error (wrong model/protocol) | failed calls | test before saving + impact preview |
| Secret leak | provider account compromise | encryption, never returned, never logged |
| Config changed during a run | inconsistent run | pinned `config_version` + alert (D-M12) |
| Web UI / Temporal worker drift | stale config | re-read at activity start (short cache, invalidation by version) |

---

## 13. Appendix proposals

1. **Configuration profiles**: named role sets ("cheap local",
   "remote quality") switchable in one click.
2. **Comparison table**: same role, different backends, side by side (context,
   cost, thinking, estimated cost).
3. **Spending cap per backend** in addition to the global cap.
4. **Capability probe**: automatically check `json_schema` vs `tool_call`
   and fill the backend's capability matrix.
5. **Cost per provider**: provenance (`llm_calls.backend_id`) allows
   measuring cost and drift per backend.
6. **Versioned export in the repository** (`llm-config.json`, without secrets): the database
   remains the execution source, the repository carries the readable history.

---

## 14. Remaining points to check

*(Points 12 to 18 of the review of 23/10 - all settled: 12 pinning -> **D-M18**;
13 escalation -> **section 5.4 / D-M20**; 14 fallback -> **D-M17**; 15 deleting a model
-> **D-M19**; 16 backend renaming -> **D-M19**; 17 restore -> **D-M19**;
18 guide cards -> **point 10** below.)*

1. **Exact SDK surface**: `litellm.responses()` (body `text.format` vs
   `response_format`, `reasoning.effort` per model) - to validate on a
   real provider.
2. **Batch** - **settled**: **native SDK** batch where the provider supports it;
   otherwise no batch mode for that provider's models (the homegrown `/files` +
   `/batches` client is removed).
3. **SDK callbacks** - **assumed**: natively supported by the SDK (failed
   attempts included); the topic is closed.
4. **Provider `supported_parameters`**: exact form of the published thinking
   options (to cross-check with `models.dev`).
5. **Tiered cost** (`cost.tiers`): delegated to the SDK (its map handles the tiers);
   only the rendering check remains for the models concerned.
6. **Catalog cache**: TTL (1 h provider, 24 h registry) - to adjust.
7. **Historical manifests**: rendering of the old `runs.models` (with `fallback`)
   on the Provenance page.
8. **Placement**: `/models` in the rail vs a "System" tab (ergonomics).
9. **Audit reason** for role changes: mandatory or optional.
10. **Content of the guide cards** (appendix 2): **proposed** (autonomous drafting of
    24/10, SOTA recommendations) - for each of the 9 roles: (a) the expected
    qualities of the model (structured output reliability, reasoning, long
    context, cost...), (b) the typical thinking (on/off, effort/budget), (c) the
    methodological note of the `judge` role (family different from the translator -
    reminder of invariant 5, without code). The operator's revision is desired
    but **non-blocking**: these texts are editable (UI/locales) without
    migration or impact on keys.

*(Out of scope of this migration, therefore removed: the behavior of JSON columns
on SQLite vs PostgreSQL - already covered by `JsonType`, used on both
engines today.)*

---

## 15. Files touched (forecast)

**New**: `src/factory/llm/secrets.py`, `src/factory/llm/config_store.py`,
`src/factory/llm/catalog.py`, `src/factory/llm/client.py` (SDK envelope),
`src/factory/web/routers/llm.py`, `webui/src/pages/ModelsPage.tsx`,
`locales/parts/73-models.en.json` (other languages generated on demand),
`tests/unit/test_{secrets,config_store,catalog,llm_client,effective_reasoning}.py`
(`tests/web/test_config_import.py`: **removed** with the import, D-M29).

**Removed** (appendix 1): the family stack of `llm/roles.py` (~120 lines) and its
tests; the `fallback` field of `RoleConfig`, `gateway.py` (`models_to_try`),
`batch.py`, `schemas.py`, manifest, `models.yaml` (**file, startup fallback
and import** - D-M29); the original application retries
(`config.py` `llm_max_attempts`/`llm_retry_backoff`), replaced by the
application policy of D-M25 revised (appendix 1f); associated tests.

**Modified**: `src/factory/db/orm.py` (+4 tables, +1 column), migrations
`0015`/`0016`, `llm/roles.py`, `llm/gateway.py` (replaced by `client.py`),
`llm/factory.py`, `llm/batch.py`, `prepass/pipeline.py` (manifest),
`orchestration/{manager,stages}.py`, `temporal/{app,deps}.py`,
`web/routers/{llm,system,review,bible}.py`, `bible/inherit.py`, `cli.py`,
`config.py` (reduced to `db_url` + `secret_key` + `app_settings` loader),
`pyproject.toml` (`cryptography`, `litellm`),
`webui/src/{App.tsx,api.ts,components/AppShell.tsx,pages/AuditPage.tsx,pages/SystemPage.tsx}`,
`docker-compose.yml` (removal of `FACTORY_LLM_MAX_ATTEMPTS` and consorts),
`docs/{architecture,rapport,rapport-ui,CHECKLIST}.md`, `AGENTS.md`,
`docs/deployment.md` (variable inventory), `.env.example` (reduced to
`FACTORY_DB_URL` + `FACTORY_SECRET_KEY`).

---

## Appendix 1 - What is removed (review of 24/10)

### a) The fallback model (`fallback`)

**Counterproductive** feature: we want certainty about the model used.

- `RoleConfig.fallback`, `models_to_try` (`gateway.py:778-779`), batch path,
  `schemas.RoleConfigOut.fallback`, `fallback` field of the manifest, `fallback`
  section of `models.yaml`: **removed**.
- A failure remains a failure: **application-level** retries (D-M25 revised), **never** a
  model switch. Provenance always says exactly which model produced what.
- No effect on the `spec` (the fallback was not in it): **no invalidation**.

### b) The family-conflict stack

Responsibility lies with the admin (D-M9) - **no more detection or management**:

- `family_conflicts`, `FamilyConflict`, `_model_family`, `_same_family`,
  `_same_model_name`, `_normalized_model_name`, `_second_chance_family`,
  `_VENDOR_PREFIXES`, `_MIN_FAMILY_LEN`, `_validate_second_chance`: **removed**.
- `llm/factory.py` stops emitting the associated warnings.
- The associated tests (`tests/unit/test_roles.py` - detections, second-chance
  constraints): **removed**.
- The `second_chance_translator` role **remains** (it is a business mechanism);
  invariant 5 becomes an **admin responsibility**, recalled in the
  `judge` role's guide card - `AGENTS.md` must reflect this requalification.

### c) The homegrown thinking params (D-M21)

The double reasoning dialect (`metadata.enable_thinking` for local inference
+ `reasoning` object for OpenRouter), `reasoning_params()`, `_WIRE_EFFORTS`,
`_WIRE_EFFORTS_OPENROUTER`: **removed** - it was a multi-model compatibility
workaround, now **native in the SDK**. For a specific case (local model,
expected header), the admin adds the backend headers themselves
(`extra_headers`, key/value): the configuration specific to each model is their
responsibility.

### d) The homegrown price map (D-M22)

`ModelPrice`, `estimate_cost()`, `pricing` section of `models.yaml`: **removed**.
The cost comes from the SDK map (`litellm.completion_cost`); a model off-map
or local is counted at **$0**. The budget cap remains applied to the cost
thus computed.

### e) The homegrown batch client (section 14.2 settled)

`llm/batch.py` (`/files` + `/batches`): **removed** - batch is **native to the SDK**
where the provider supports it; otherwise no batch mode for that provider's
models (the map pre-pass falls back to unit calls).

### f) The application retries (D-M25 revised, 05/12/2026)

`FACTORY_LLM_MAX_ATTEMPTS` and `FACTORY_LLM_RETRY_BACKOFF` remain removed,
but the single retry layer is now **application-level**: the SDK is emitted
with `num_retries=0` and the gateway replays transient failures
(408/409/425/429/5xx, connection, timeout). The admin settings
`llm_max_attempts` (1..15, default 3), `llm_retry_base_delay_s` (default 1 s) and
`llm_retry_max_delay_s` (default 30 s) carry the policy; `Retry-After` is
honored, capped by the maximum delay. Each attempt goes through the rate gate
just before its emission. After exhaustion, the failure surfaces as
`LlmTransportError` (never `LlmResponseError`): `complete_resilient` does not
launch a repair replay on a 429/5xx. No interaction with Temporal resume:
the call failure remains a window failure. No effect on the `spec`
(transport): **no invalidation**.

---

## Appendix 2 - Guide cards per role (proposed content, SOTA recommendations)

Displayed above each role on the "Roles" screen; information, never a
filter. Content proposed on 24/10 (autonomous drafting, section 14.10) - revisable
by the operator, without migration. The `namer` card arrived with the naming
plan (`docs/plan.md` section 4.2, N6, 27/10).

Cross-cutting SOTA recommendations:

- **One model per role, not one model for everything**: high-volume roles
  (`extractor`, `reviewer`) go to cheap models; quality concentrates
  on `translator`, `second_chance_translator`, `judge`, `analyst`.
- **Structured output**: favor a model whose
  `json_schema`/tool-call reliability is proven for structured-output roles
  (`extractor`, `analyst`, `chapter_rule_generator`, `judge`) - it is the
  most frequent breaking point, more than general "power".
- **Long context**: window >= payload of the window + summaries + bible +
  verbatim (count generously for `summarizer` and `extractor`); an announced window
  != an actually usable window.
- **Thinking**: enabled when the role reasons about choices (analysis,
  translation, arbitration); off when the role extracts/fills a template -
  thinking does not improve extraction at volume, it doubles the cost.
- **Prompt caching**: the stable prefix (invariant 3) is profitable with
  models that bill cached tokens cheaper - favor these
  providers for `translator` and `judge` (the most called with a long prefix).
- **Judge stability**: low temperature, independent passes already
  aggregated by the pipeline (majority/median) - do not raise the passes
  beyond what stability justifies.

| Role | Expected qualities | Typical thinking | Methodological note |
|---|---|---|---|
| `extractor` | long context (chapter + context), **absolute structured-output reliability** (alias, types, registers), minimal cost, low latency (most-called role) | **off** (or `minimal` effort if the model requires it) - extraction is template filling; thinking ON = cost x2 with no measured gain | low temperature; recent cheap model with reliable native tool-call; thinking ON = cost x2 with no measured gain; alias quality conditions everything downstream (bible, matching) |
| `analyst` | careful reasoning (alias, types, register, relations), reliable structured output, long context | **medium to high effort** (`medium`/`high`) - corpus analysis commits the bible v0 decisions | low volume (one pass per work): the cost of a strong model is amortized over the whole corpus; **the G-2 stylistic drift audit** (LLM stage sampled at arc boundaries) calls this `analyst` role |
| `summarizer` | real long context (arc window), faithful compression without hallucination, consistency of granularity | **medium effort** | summaries condition all downstream context; check the useful window (long-range recall), not only the announced window |
| `translator` | literary quality, respect for the bible and the style guide, consistency over the long run, long context + prompt caching | thinking **ON**, medium effort by default, **escalation ladder** on difficult windows (section 5.4) | **pivot role**: changing its model invalidates the whole translated corpus (section 7.4, D-M24); this is where the quality budget is spent |
| `second_chance_translator` | model **strictly stronger** than the base translator, guided by the flagged window + the judge note, pushed reasoning | thinking ON, **high** effort | **optional** role (gate `second_chance_enabled`); very low volume (flagged windows) -> aim for the best available model |
| `judge` | judgment quality, respect for the MQM grid in structured output, **stability across passes**, good score calibration | **off by default** (judging is batched: N passes x windows); **low** effort acceptable if published and if the budget follows - stability prevails over depth | **reminder of invariant 5**: choose a model of a **different family** than the translator - self-preference bias is the judge's main pitfall; admin responsibility (D-M9), no code checks it; calibrate on a small human-annotated set; **the `B-4` confirmation pass** (`prompts/v5/judge_confirm.md`) calls this `judge` role |
| `reviewer` | rigor in nomenclature review, attention to detail, reliable structured output (discrepancies + corrections) | off or low effort | conformity check, no creative reasoning; medium volume -> an exact cheap model rather than a powerful one |
| `council` | reasoned arbitration of disagreements (judge vs reviewer), respect for nomenclature rules, weighting of signals | off or low effort | called only on disagreement -> a stronger model remains possible without blowing up the cost; low temperature |
| `chapter_rule_generator` | reliable structured output (chaptering rules), understanding of multilingual chaptering conventions | off or low effort | one-off call per work (chapter rule assistant); structured-output reliability prevails over everything |
| `namer` | cultural and editorial knowledge of the language pair, reliable structured output (forms with strategy, confidence and justification), comfort in long context | **low** effort suffices (the decision is short and structured) but reasoning **kept**: a naming decision applies to the whole work and is expensive to undo | **optional** role (`analyst` fallback as long as it is not assigned, D-N9); decides names **once for the whole work** - a bad form propagates everywhere: favor quality; different family from `reviewer` and `council` (self-preference bias) |

---

## Appendix 3 - Constraints taken from the existing (reminder)

- `RoleConfig.spec`: `model|thinking:on|effort:high|max_token:N|output:json_schema`
  -> becomes `<backend_id>:<model>|...`; **without** `fallback` (D-M17).
- Reasoning efforts: the homegrown vocabulary (`REASONING_EFFORTS`, alias
  `mid -> medium`) is **removed** (D-M21); the accepted values are those of the
  model's `reasoning_options` profile (D-M16), passed as is to the SDK.
- `OUTPUT_MODES = ("tool_call", "json_schema", "auto")`; default `tool_call`.
- `DEFAULT_EFFORT_LADDER = ("low", "mid", "high", "xhigh")` - escalation (section 5.4),
  excluded from the base `spec`, escalated variant with a distinct `spec`.
- Cost: `litellm.completion_cost` (SDK); off-map / local = **$0** (D-M22);
  budget cap kept. No homegrown price.
- `runs.models`: append-only manifest per distinct manifest (`_freeze`).
