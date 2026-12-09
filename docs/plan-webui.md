# Implementation plan - Web UI for steering and revision

Proposal document - 18 October 2026 - Status: **proposed**
References: `AGENTS.md` (invariants), `docs/architecture.md`, `docs/implementation-plan.md`, `docs/CHECKLIST.md`.

## 0. Request

A web UI to interact with the translation **after each important step**:
steer the pipeline (pause / resume / rerun of an already done step), **revise the bible**
with LLM assistance (synonym proposals), and manage the **authentication with
differentiated roles** (default account `admin`/`admin`).

Deployment context: the front will be exposed **publicly on the Internet** behind a
reverse proxy that handles HTTPS, rate limiting and network hardening. The application
keeps responsibility for authentication, authorization, input validation and
change traceability.

## 1. Analysis of the existing

### 1.1 Support points (already in place, to reuse as is)

| Element | Where | Use by the UI |
|---|---|---|
| Staged pipeline (ingest -> prepass -> translate -> audit -> export) | `cli.py`, `ingestion/`, `prepass/`, `translation/`, `audit/`, `export/` | Each step becomes a steerable action |
| `pause` / `resume` / `stop` signals + `state` query | `temporal/book_workflow.py` | Pause/resume/stop buttons on a run |
| Idempotency by `context_hash` + idempotency key | `translation/pipeline.py`, `llm/client.py` | Safe rerun of a step, resume without duplication |
| Append-only bible (version + `auteur` already planned: `human`) | `db/orm.py` (`term_decisions`, `style_guide`) | Human revision = new version, never overwriting |
| Hash invalidation (`stale` marking, retranslation queue) | `audit/invalidation.py` (`invalidate_stale`) | Triggered automatically after a bible revision |
| `llm_calls` log (role, model, cost, latency, prompt) | `llm/client.py` | Every LLM suggestion of the UI goes through the gateway -> traced |
| `runs`, `chapters.status` tables | `db/orm.py` | Foundation of the pipeline state exposed to the UI |
| Injectable LLM gateway (stub in test) | `tests/helpers.py` | API tests without network |

### 1.2 What does not exist

- No HTTP server, no API, no UI (the mention "read-only viewer, later" of `AGENTS.md` is replaced by this request).
- No user / session / role model.
- No **step execution** model: today a CLI command launches a step and blocks; a `jobs` table (or equivalent) is missing to track, pause and rerun a step from the outside.
- No human edition of translations or of the bible (the `auteur` field exists but is never set to `human`).
- The pre-pass is not orchestrated by Temporal (direct execution in CLI): pause/resume must therefore be carried by a common orchestration layer, not only by Temporal signals.

### 1.3 Applicable invariant constraints (non-negotiable)

1. **Invariant 1** - the API addresses only IDs; no cache or routing key computed on raw text.
2. **Invariant 2 / 6** - revising the bible creates a **new version** (append-only, `auteur="human"`) and **triggers invalidation** (`invalidate_stale`) of the dependent segments; retranslation is then re-plannable.
3. **Invariant 3** - the synonym assistant is a **traced** LLM call through the gateway (role `analyst`/`council`), never a silent external service.
4. **Invariant 5** - the UI does not impose a human in the QA loop: it **displays** flags and scores, and allows voluntary corrections; the pipeline remains executable without anyone.
5. **Invariant 9** - every human modification is traceable (user, timestamp, version, reason).

## 2. Architecture decisions

### D-W1 - Stack: FastAPI API + React/TypeScript SPA

- **Backend**: FastAPI (async, native with SQLAlchemy async + pydantic already in place, strict mypy, free OpenAPI for the contract with the front).
- **Frontend**: React + TypeScript + Vite, TanStack Query, Tailwind/shadcn components. Justification: public exposure + advanced features eventually (bible editor with version diff, side-by-side bilingual view, filterable tables, real-time feedback) - a simple server rendering would quickly plateau.
- **Real time**: **SSE** (not WebSocket) for the progress of runs and steps - a server->client stream is enough, simpler to operate behind a reverse proxy.
- The front is delivered as static assets (Vite build) served by the reverse proxy or by FastAPI in dev.

### D-W2 - Authentication: server sessions in the database + httpOnly cookies

- `users` + `sessions` tables (revocable), **argon2** hash (`argon2-cffi`).
- Session cookie `HttpOnly`, `SameSite=Lax`, `Secure` (HTTPS delegated to the proxy).
- **CSRF**: double-submit token required on any mutation (`X-CSRF-Token` header).
- Roles: `admin`, `editor`, `reader` (see section 5).
- Seed at first start: `admin`/`admin` (explicit requirement) + password change warning; no other default account.
- What remains delegated to the reverse proxy: TLS/HTTPS, rate limiting, IP allow/deny, compression, cache. On the other hand: strict input validation (pydantic), systematic authorization control per endpoint, logging of modification actions, application security headers (`X-Content-Type-Options`, `Referrer-Policy`).

### D-W3 - Step orchestration layer (`factory/orchestration/`)

Persisted `Job` model: `id, work_id, stage, status (pending|running|paused|stopping|failed|done|canceled), params JSON, triggered_by, workflow_id, error, started_at, finished_at`.

- Two executors behind the same interface:
  - **Temporal** (translation): `start_workflow(BookWorkflow)` + `pause`/`resume`/`stop` signals + `state` query - reuses M3 as is;
  - **local asyncio executor** (ingest, prepass, audit, export): between two work units (chapter / batch of chapters), consultation of a persisted pause flag -> cooperative pause, resume exactly where it stopped.
- The existing CLI keeps working (it goes through the same layer, without UI).
- States exposed to the UI: `chapters.status` + `jobs` + `runs` aggregated per step.

### D-W4 - REST API + SSE, OpenAPI contract

See section 6. Any mutation is logged in an `audit_log` table (user, action, entity, succinct before/after).

### D-W5 - Service health: real probes, never a fake `ok` (05/12/2026)

`GET /api/system/health` answers with three services (`db`, `temporal`, `llm`) and a
global status `degraded` as soon as a service is not `ok`.

- **DB**: real `SELECT 1`, not a simple pool state.
- **Temporal**: health RPC of the `WorkflowService`, ephemeral client and short timeout
  (`TEMPORAL_PROBE_TIMEOUT_S`, 3 s). `factory web` **always** builds the real bridge
  (`RealTemporalBridge`), so an absent server displays `down`, never a fake `ok`
  nor a misleading `not_configured`.
- **LLM**: one HTTP probe per **configured backend** (not per model), in parallel,
  without sending a secret. Any HTTP response (including 401/403/404/405) proves
  reachability; only DNS/TCP/TLS/timeout/transport count as `down`. No configured
  backend means `not_configured`, distinct from `down`. The UI displays the result per
  backend (HTTP status, latency, short detail without secret).
- The endpoint is **bounded** and does not probe in the background: each call performs its
  probes on demand, without polling or persistent state.
- The **durable mode** requires Temporal + worker + shared database (see
  `docker-compose.yml`); the single-container without Temporal remains usable locally,
  but the health honestly displays Temporal `down`.

## 3. Data model (migration `0008_webui.py`)

> Numbered `0008_webui.py` (and not `0005`): the revisions `0005`-`0007` already existed.
> The model adds `users.must_change_password` (carrying the warning of the `admin`/`admin`
> seed, section D-W2); the other tables are those described below.
> W2: `jobs.result` column added (migration `0009_jobs_result.py`) - execution
> summary of a step, kept beyond the ephemeral SSE events (invariant 9).

```
users        id · username UNIQUE · password_hash · role · is_active · created_at · last_login_at
sessions     id · user_id · token_hash · csrf_hash · expires_at · created_at · ip · user_agent
jobs         id · work_id · stage · status · params JSON · triggered_by · workflow_id · error · started_at · finished_at
audit_log    id · user_id · action · entity_type · entity_id · detail JSON · created_at
```

Minimal adaptations without breaking the existing:
- `translations`: use of the existing field - human edition = new row `attempt = max+1`, `model="human"`, `status="accepted"` (provenance intact, invariant 9);
- `term_decisions` / `style_guide`: human edition = new version, `auteur="human"` (the schema already provides for it);
- `chapters.status`: effective values of the code (`ingested`, `translated`, `flagged`, `stale` via invalidation); the pre-pass and the audit do not set a distinct chapter state.

> **Note (22/10)**: the screen mockups of this section were superseded
> by the delivered UI/UX redesign - see `docs/rapport-ui.md` (design system, side-rail
> shell, unified pipeline view). The W1-W8 milestones remain the functional
> reference.

## 4. Screens

0. **Guide & help** (`/guide`) - contextual help: "first steps" path, explanation of
   each step, glossary of technical words, frequently asked questions. Full-text search and
   deep link (`#topic-<id>`) from the tooltips (see section 8, W7).
1. **Login** - login form, password change management.
2. **Dashboard** - works, progress status per step, cumulative cost (`llm_calls`), consumed budget, jobs running/paused/failed.
3. **Work page / pipeline** - step timeline with actions: launch, **pause**, **resume**, stop, **rerun an already done step** (with warning of the invalidation consequences). Live progress (SSE) per arc/chapter.
4. **Bible editor** (core of the request):
   - entities: filterable list (type, frequency, 1st appearance), aliases, character facts, address matrix, style guide;
   - terminology decision edition: target form, strategy, justification, validity bounds (chapters);
   - **synonym assistant**: "propose variants" button -> traced LLM call (role `analyst`, family != translator for the review) -> list of candidates with justification -> selection -> new version `auteur="human"`; **multi-model** mode (one section per backend/model, cost/latency/cache, failure isolated per model), "Use" only pre-fills the target form;
   - **source occurrences**: panel paginated per entity (chapter/segment, excerpt anchored on the form, translation status chip, empty/error/truncated states);
   - **decision review**: editor action "Re-evaluate this term" -> `reviewer`/council preview **advisory, without decision write**;
   - **filters**: "Undecided only" and "Undefined gender only", persisted in the URL (`?decision=&gender=`);
   - **impact preview** before validation: number of segments/chapters that will become `stale`; "validate and invalidate" button that creates the version then calls `invalidate_stale`;
   - version history + diff (v_n -> v_n+1).
   - **"Data quality" tab**: read-only audit grouped per entity (unused alias, occurrence outside alias range, decision after first use, target script foreign to the profile, nested alias, empty target form), counters, bounded chapter samples, truncation note, links to the editor; **no auto-fix or write action**.
5. **Translation review** - bilingual source/target view per chapter and per segment, deterministic QA results + judge verdict, manual edition of a segment (new `attempt`), targeted retranslation of a segment or a chapter, accepted/flagged marking.
6. **Audit** - findings (term variants, tu/vous, undecided entities), quick correction actions (jump to the bible editor), invalidation button.
7. **Export** - EPUB + JSONL trigger, artifact download.
8. **Administration** (admin) - user CRUD, roles, reactivation, session revocation, audit log.

## 5. Roles and rights

| Action | reader | editor | admin |
|---|---|---|---|
| View dashboards, bible, translations, QA, exports | yes | yes | yes |
| Launch / pause / resume / rerun a step | - | yes | yes |
| Revise bible (versions `human`, synonym assistant) | - | yes | yes |
| Edit / retranslate a segment | - | yes | yes |
| Trigger audit / invalidation / export | - | yes | yes |
| Manage users, roles, sessions, audit log | - | - | yes |

Family separation of models preserved: the synonym suggestions use the role
`analyst` (review/council), never `translator` (invariant 5 on the judge; same logic).

The values exchanged by the API are the ASCII slugs `admin` / `editor` / `reader`
(the labels of the table above).

## 6. API (excerpt from the contract)

```
POST /api/auth/login · /logout · GET /api/auth/me · POST /api/auth/password
GET/POST/PATCH /api/users                          [admin]
GET  /api/auth/sessions · DELETE /api/auth/sessions/{id}   (sessions personnelles)
GET  /api/works · GET /api/works/{id}              (état agrégé par étape)
POST /api/works/ingest                             upload multipart (TXT/EPUB) → job `ingest` (202 + progression) [éditeur]
GET  /api/works/{id}/ingestion-report              rapport d'ingestion reconstruit
DELETE /api/works/{id}                             archivage (marquage + copie source) [éditeur]
DELETE /api/works/{id}/purge                       suppression définitive (œuvre archivée, purge complète en base) [éditeur]
POST /api/works/{id}/jobs                          {stage, params} → lance une étape
POST /api/jobs/{id}/pause | /resume | /stop | /rerun
GET  /api/works/{id}/events                        SSE : progression jobs/chapitres
GET  /api/works/{id}/bible                         (entités, familles, style, versions)
GET  /api/works/{id}/bible/entities/{eid}
PATCH /api/works/{id}/bible/entities/{eid}         nouvelle version + invalidation optionnelle
POST /api/works/{id}/bible/entities/{eid}/synonyms {contexte} → candidats LLM tracés
POST /api/works/{id}/bible/entities/{eid}/synonyms/multi {contexte, model_ids?} → propositions multi-modèles
GET  /api/works/{id}/bible/entities/{eid}/occurrences  occurrences source paginées (bornées)
POST /api/works/{id}/bible/entities/{eid}/review       aperçu de relecture (aucune écriture de décision)
GET  /api/works/{id}/bible/quality                     audit de qualité lecture seule, borné
POST/PATCH /api/works/{id}/bible/aliases[/{ref}]   famille alias (versionné, human) [éditeur]
POST/PATCH /api/works/{id}/bible/facts[/{ref}]     famille faits (supersede) [éditeur]
POST/PATCH /api/works/{id}/bible/address-rules[/{ref}]  matrice d'appel [éditeur]
POST/PATCH /api/works/{id}/bible/relations[/{ref}] famille relations [éditeur]
PATCH /api/works/{id}/bible/style                  guide de style (nouvelle version) [éditeur]
GET  /api/works/{id}/chapters/{n}/segments         (bilingue + QA)
PATCH /api/segments/{id}                           édition humaine (nouvelle attempt)
POST /api/segments/{id}/retranslate · /api/chapters/{n}/retranslate
GET  /api/works/{id}/audit · POST /api/works/{id}/invalidate
POST /api/works/{id}/export · GET /api/artifacts/{id}
POST /api/works/{id}/bench · GET /api/works/{id}/bench     banc d'essai (job + résultat)
POST /api/calibrate                                jeu annoté JSONL → accord + seuil [éditeur]
GET  /api/llm-calls                                coûts, par étape
GET  /api/llm-calls/detail                         journal paginé (filtres rôle/run/statut)
GET  /api/llm-calls/{id}/payload                   brouillon intermédiaire (artefact décodé)
GET  /api/works/{id}/runs                          manifestes de run (modèles, prompts, commit)
GET  /api/budget · POST /api/budget/{pause|resume|stop}   plafond/consommé + commandes [éditeur]
GET  /api/system/health                            DB (SELECT 1) · Temporal (RPC borné) · backends LLM (une sonde HTTP chacun)
```

Pause/stop/resume/rerun semantics:
- **Pause**: Temporal signals (translation) or persisted flag (other steps) consulted between work units; no unit is cut in the middle (idempotency covers the case of a crash).
- **Stop**: **hard** stop - the work in progress is interrupted. Local executor: the execution task is canceled, so the in-flight LLM requests are abandoned and no new ones are launched. Durable mode: the Temporal workflow is canceled, which cancels the in-progress activities (and their LLM requests). The interrupted attempt is logged (`llm_calls.status="canceled"`, invariant 9); the interrupted work unit is resumed at rerun (idempotency). A job launched by another process cannot be hard-canceled: the persisted flag is then taken into account at the next unit (cooperative stop).
- **Resume**: resume at the next unfinished unit - the idempotency keys guarantee zero duplication.
- **Rerun**: `rerun` on a finished step. Consequences displayed before confirmation: rerunning the pre-pass creates a new bible version -> cascade invalidation; rerunning the translation of a chapter only processes what is `stale` or forced (`force=true` = new `attempt`).

## 7. Security - application / reverse proxy split

| Layer | Application | Reverse proxy |
|---|---|---|
| HTTPS / TLS | `Secure` headers on cookies | yes |
| Rate limiting (login, API) | light account lockout (optional) | yes |
| Authentication | yes (argon2, revocable sessions) | - |
| Authorization (roles) | yes (per endpoint, matrix section 5) | - |
| CSRF | yes (double-submit) | - |
| Input validation | yes (pydantic, max upload sizes) | - |
| Traceability | yes (`audit_log` + `llm_calls`) | access logs |
| Secrets | `.env` outside the repository (already in place) | - |

## 8. Implementation phasing

### W1 - API foundation + authentication
- Migration `0008_webui.py`, `users/sessions/audit_log` models, `admin`/`admin` seed.
- FastAPI app (`src/factory/web/`), session + CSRF + role control middleware.
- Login screen + application shell (routing, role guard).
- Tests: rights matrix per endpoint, login/logout/revocation, CSRF.

### W2 - Pipeline steering (pause / resume / rerun)
- `jobs` model + `factory/orchestration/` layer (local executor + Temporal executor).
- Jobs endpoints + progress SSE; light redesign of `cli.py` on the same layer.
- Screens: dashboard, work page / step timeline.
- Tests: pause/resume of a simulated pre-pass without loss or duplication; step rerun; crash recovery.

### W3 - Bible editor + synonym assistant
- Bible endpoints (read, versioned `human` edition), `invalidate_stale` wired.
- `/synonyms` endpoint: dedicated prompt `prompts/v5/synonyms.md` (the active version of the
  prompts is v5, and not v3 as initially indicated), structured JSON output,
  traced call (role `analyst`).
- Screens: entity editor, impact preview, version history/diff.
- Tests: edition -> new version -> `stale` marking; synonym suggestions with stub gateway; never overwriting a version.

### W4 - Translation review, audit, export
- Screens: segment/chapter bilingual view, QA panel, manual edition (new `attempt`), targeted retranslation, audit + actions, export/download.
- Tests: human edition = `attempt+1`; targeted retranslation; idempotent export.

### W5 - Hardening and documentation
- Application security review (headers, sizes, sessions, audit log), seeds and role migration.
- Update `AGENTS.md` (UI row of the stack table), `docs/CHECKLIST.md` (new milestone **M7 - Web UI**), `docker-compose.yml` (`web` service), example reverse proxy config (Caddy/nginx) in appendix.
- Light end-to-end tests (login -> pause -> bible revision -> resume journey).

### W7 - Ergonomics and contextual help (non-technical user)

Objective: make the web UI usable **without technical culture**, **without removing any
functionality**. The help is *additive*: nothing is hidden, the advanced options and the
technical details remain accessible at all times.

Front deliverable (no API contract change):

- **Help foundation** (`webui/src/help/`):
  - `content.ts` - single source of truth: ~90 topics (plain language + technical complement
    + steps + warning + related topics) and ~60 interface labels;
  - `index.tsx` - components: `HelpTip` ("?" button on hover/click, floating panel
    positioned in `fixed`, keyboard navigation, `Échap` to close), `HelpField` (label +
    tooltip + explanation sentence), `HelpNote` (explanation box), `Term` (clickable
    technical word), `ErrorNote` (error + action advice), `useConfirm` / `usePrompt`
    (explanatory dialogs that replace `window.confirm` / `window.prompt`);
  - `SimpleModeProvider` + `useT()` - **"Simple words"** toggle: it only changes the
    wording of the labels (steps, states, roles, columns, buttons) and the display of the
    line explanations; the advanced options, identifiers, raw data and the
    logs remain accessible in both modes. Preference remembered in
    `localStorage` (no server effect).
- **"Guide & help" screen** (`/guide`): quick start (the six steps), long explanation
  of each step and each screen, glossary, frequently asked questions, full-text search,
  deep link from each tooltip (`/guide#topic-<id>`).
- **Onboarding**: "Welcome" card (dismissible, `localStorage`) on the dashboard and
  "Next" column that indicates, for each work, **what remains to be done** and why
  (`webui/src/pages/nextStep.ts`).
- **Annotations of all the screens**: each field, option, button, column and error message
  carries a contextual explanation; the consequences of a risky action
  (archiving, purge, invalidation, step rerun, account deletion) are detailed
  *before* confirmation, with the list of effects.

Constraints met: the help content is a compile-time constant of the front (invariant 1:
no cache or routing key computed on free text server-side); no existing action
is removed or disabled; the pipeline remains executable without anyone in the
loop (invariant 5).

### W8 - Localizable interface (English delivered, other languages generated on demand)

One interface language = **one JSON file** (`locales/<code>.json`), translatable
by the configured model.

- **Bundle format** (`webui/src/i18n/types.ts`, TS mirror of `factory/locales/bundle.py`):
  `strings` (strings), `labels` (simple/technical labels), `help` (contextual help
  topics). **Each string carries its usage context (`context`) and
  the link to its contextual help (`help`)** - it is this link that allows the
  model to understand in which case a label is used (511 strings out of 599
  are linked to a help topic; the others carry at least their context).
- **Sources**: `locales/parts/<partie>.<langue>.json` (one part per screen,
  reviewable), merged by `npm run i18n:bundle` (`webui/scripts/merge-locales.mjs`)
  into `locales/en.json` (source language, **the only delivered bundle**). The merge controls
  the help links and the duplicates; the other languages are generated on demand.
- **Front runtime** (`webui/src/i18n/`): `useI18n()` exposes `t(key, params?)`,
  `label(key)` (simple/technical), `help(topic)`, `locale`/`setLocale`. Only the
  `en` bundle is imported at compile time (no network call at startup);
  the generated translations are loaded from the API. The default language
  is **English**, the preference is remembered in the browser.
- **Adding a language** (System screen, editor+ role): `POST /api/locales`
  translates the source bundle **by batches** through the gateway (role `translator`,
  prompt `prompts/v5/ui_locales.md`), logs each call (`llm_calls`:
  role, model, prompt version, cost, latency - invariant 9) and writes
  `locales/<code>.json`. The translation is asynchronous (several minutes):
  progress is tracked by `GET /api/locales/{code}/progress`; an idempotency
  key computed on the source + target + batch makes rerunning
  resume the already paid calls. `DELETE /api/locales/{code}` (administrator)
  removes a generated language; the source language is protected.
- **Security**: validated language code (no path traversal), public list and reading
  of bundles (the login screen chooses its language before
  any authentication), write reserved for editors+.

### W10 - Slot-guided model plan (06/12/2026)

**Additive** addition to the admin "Models" space: a **"Model plan"** tab is the
normal path for configuring models per *capability slot* - no preset, no
derivation from the current roles, a new plan is **empty**. The **per-role editor** is no
longer a main tab: it opens from the **"Advanced settings"** action of the plan
("Open the per-role editor") as a **dedicated view**, with a "Back to the model plan"
return to the plan. The plan does not replace this editor: it propagates the backend/model pair and the
tri-state `thinking` of the slot (`Inherit`/`On`/`Off`) to the roles of the slot.

| Slot | Roles served | Expected qualities |
|---|---|---|
| `main` | `translator`, `extractor`, `summarizer`, `analyst`, `chapter_rule_generator`, `namer`, `reviewer`, `council` | translation quality in the target language, reliable structured output, long context, cost/volume |
| `judge` | `judge` | family different from the main model, reasoning and structured output, MQM calibration |
| `second_chance` (optional) | `second_chance_translator` | strictly stronger than the main model, another model/family; fallback to the `main` slot if it is empty |

Assumed trade-off of the balanced mode: `main` also serves `namer`, `reviewer` and `council` with
the **same** model, which reduces the independence expected by D-J35 (naming vs
review/council, anti-self-preference). It is an **explicit operator choice**, documented
here **without a warning** in the UI; a role override (`Advanced settings`) allows
giving a role a distinct model.

- **Two distinct actions**: *Save* persists the plan without writing any role
  (`PUT /api/llm/model-plan`, inert, `config_version` unchanged); *Apply*
  (`POST /api/llm/model-plan/apply`) writes the roles **atomically** after validation of
  the D-J35 reasoning guard and of the effort scale, ignores the overridden roles,
  keeps the other role parameters and confirms the invalidation radius before writing.
- **Tri-state thinking per slot**: each selection carries `thinking` - `Inherit` (**default**,
  field absent or `null`: each role keeps its stored thinking), `On` (forces thinking)
  or `Off` (cuts it). The tri-state is transported as is in the save body (`PUT`)
  and in the **live preview**; a change of thinking **alone** triggers the preview.
  `Off` is a **hard bound**: applying erases `reasoning_effort` and `reasoning_budget`
  from the role in the same write (the effort scale remains stored but **inert**). On an
  `on_off` profile, `On` is **unbounded** (`reasoning_toggle_unbounded` warning), whereas
  `Off` is a hard bound: the on/off warning is then **masked** so as not to
  contradict the state. Changing model keeps the explicit tri-state of the slot. An empty
  `second_chance` slot inherits the model **and** the `thinking` of the `main` slot; an
  inherited `Inherit` lets each role keep its own stored thinking.
- **v3 persistence**: the plan remains a **single JSON value** `app_settings.model_plan`,
  now in version **3** (balanced structure `main`/`judge`/`second_chance`). Reading
  remains **tolerant of old plans**: `main` is read from the old `translator` slot
  if present, `judge`/`second_chance` keep their identifier, and the old `naming`/`utility`
  slots are **ignored** - the roles concerned keep their current model until the
  next apply (no silent override). No migration or rewrite before the next *Save* (which
  rewrites in v3).
- **Non-persistent live preview**: `POST /api/llm/model-plan/preview` accepts the **same body**
  as the PUT (`slots`, `overrides`) and returns the **same** view (slots, projected roles,
  warnings) **without writing** `app_settings`, any role, or `config_version` - and without
  an audit entry. The UI calls it **debounced** (~400 ms) on each selection/override (including
  a change of `thinking` alone) and ignores stale responses (request
  sequence): the projected conflicts and the `toggle` warning appear **before** any
  Save. *Save* remains inert, *Apply* keeps its semantics (pre-flight +
  confirmation) and uses the **persisted plan**: the button is **disabled as long as the local
  plan is modified** (Save required).
- **Single bound vocabulary**: `reasoning_compatibility` exposes `bound_kind` -
  `hard` (token budget, graduated bound), `indicative` (effort, soft bound), `on_off`
  (reliable toggle: thinking ON not capped), `none` (unknown profile or imposed reasoning) -
  plus `can_disable` and `can_bound_reasoning` (true only for a **graduated**
  `hard` bound). UI badges: "hard bound", "indicative bound", "on/off only", "incompatible";
  a `toggle` model is **never** called "bounded". The plan text becomes
  "on/off only: thinking ON is unbounded; thinking OFF is a hard bound...".
- **Advanced rules**: per-role override (the plan skips the role), kept in the
  "Advanced settings" section of the plan, and **dedicated view of the per-role editor**
  opened from this section; a back button returns to the plan. The editor keeps **all**
  its fine settings (model, tri-state thinking, effort, budget, max_token, temperature, effort
  scale, output_mode, test, impact preview). Selections that have become unavailable are disabled.
- **Warnings** non-blocking (judge/`main` family, second chance identical or of the same
  family as `main`, `toggle` reasoning on/off only, and **reduced independence** of
  naming/review/council); block the application the errors `reasoning_incompatible` and
  `selection_unavailable`. `reasoning_incompatible` covers the **projected** settings of the
  role (incompatible published profile - e.g. `toggle` + `reasoning_effort` - and refused
  effort scale), exactly those that `role_impact` and `save_role` refuse: the view, the
  preview and the application share the same validation. The family is derived from the
  provider prefix, never guessed. The warning `reasoning_toggle_unbounded` is **masked**
  when the slot forces `thinking: off` (hard bound).
- Contract and tests in `tests/unit/test_model_plan.py` (default tri-state, Inherit/On/Off
  projection, Off bound), `tests/web/test_model_plan.py` (non-persistent preview, projected
  conflicts, apply Off/On/Inherit, second chance inheritance, v1/v2 plans tolerated,
  `translator`->`main` mapping, single bump), and
  on the UI side `webui/tests/model-plan.test.tsx` (2 slots + second chance, persisted
  tri-state, live preview including thinking alone, `on/off only` badge, debounce/race) and
  `webui/tests/models-roles-advanced.test.tsx` ("Roles" tab removed, dedicated view from
  the plan, per-role edition); milestone hover in `docs/CHECKLIST.md` section 9.

### W11 - Bible: occurrences, review and data quality (06/12/2026)

**Additive** extension of the bible editor (W3), without modifying the write invariants
(append-only, `auteur="human"`, hash invalidation).

- **Multi-model synonyms**: the assistant calls
  `POST .../synonyms/multi` (`{context, model_ids?}`) and renders **one section per
  backend/model** with candidates, justification, cost, latency, cache state and failure
  isolated per model. By default, all the active models on an enabled backend are
  proposed; an explicit selection is validated (404 unknown, 409 inactive/backend
  disabled, 400 empty selection, duplicates deduplicated). The result is **ephemeral**:
  no decision,
  no job; "Use" only pre-fills the target form, the existing Save remains the only
  write. A partial failure returns 200 with the successful proposals; 502 only if
  all the models fail. Each call is logged (`analyst`, real model/backend,
  cost, latency) and audited (`bible.synonyms_multi` with the `llm_call_ids`).
- **Source occurrences**: `GET .../occurrences` scans the source segments (never
  `segment_terms`), pre-filters by form, confirms via the alias index, applies the alias
  date bounds and returns one occurrence per segment. The panel loads by pages,
  displays chapter/segment, an **anchored** excerpt (`match_start`/`match_end`, `<mark>`
  rendering without raw HTML), an optional translation status chip, and the empty/error/
  truncated states. `total` is capped and `truncated` signals the early stop.
- **Decision review**: editor button "Re-evaluate this term" ->
  `POST .../review`, which reuses the `reviewer`/council internals (role `reviewer`, otherwise
  `judge`), builds the decision from the current decision and the possible overrides,
  uses the complete table of target forms for collisions and **writes no
  decision**. The UI displays agreement/disagreement, proposed form, reason, council correction,
  a pre-filling "Use this form" and the explicit mention "advisory, no write";
  400/404/409/502 errors mapped. No automatic LLM call after a Save.
- **Filters and URL**: "Undecided only" and "Undefined gender only", persisted via
  `useSearchParams` (`?decision=&gender=`, default values removed, never written),
  with an empty state specific to the filter and an "Unknown/Undefined" label for the gender. The
  unknown-gender counter uses the same predicate as the filter.
- **Data quality**: "Data quality" tab and `GET .../bible/quality` (reader),
  bounded **read-only** audit (`QUALITY_SCAN_FORMS=200`, `QUALITY_SEGMENT_SCAN_CAP=20000`,
  `QUALITY_MAX_ISSUES=100`, 5 sampled chapters) grouped per entity: unused alias,
  occurrence outside alias range, decision after first use, target script foreign to the
  profile (`expected_scripts`, inert if empty), alias nested in a longer word
  (profiles without boundaries: ignored), empty target form. The shared forms are
  handled cautiously, a `keep`/identity target is not reported as a foreign
  script; a truncation removes the absence
  conclusions and remains visible. No auto-fix, no alias/decision write. Assumed
  limit: the check verifies the **script**, not the language (an English Latin target
  in a French work is not reported).

Evidence: `tests/web/test_bible.py` (multi-model, provenance, validation, failures),
`tests/unit/test_review.py` (`meaningful` policy, review without write, collision
digest), `tests/unit/test_occurrences.py` (bounds, dates, anchors),
`tests/unit/test_bible_quality.py`, `tests/web/test_bible_review_occurrences.py`,
`webui/tests/bible-multi-occurrences-review.test.tsx` and
`webui/tests/bible-detail-filters.test.tsx`.

## 9. Points of attention

- **Edition concurrency** on the bible: optimistic lock (version number as precondition on `PATCH`) to avoid losses between two editors.
- **Cost of the synonym assistant**: each click is a traced LLM call; debounce + short cache per `(entity_id, version)` to avoid identical repeated calls.
- **The pre-pass is not under Temporal**: pause/resume of this step goes through the local executor; if the pre-pass later migrates to Temporal activities, the API does not change (`orchestration` layer invariant).
- **Conflict with the current doc**: `AGENTS.md` (stack table, UI row) and `architecture.md` ("no editorial review interface") are contradicted by this request - doc correction made in W5, without touching invariants 1-9 (the webui remains optional: the pipeline runs without anyone in the loop).