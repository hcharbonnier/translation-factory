# translation-factory

Automatic web-novel translation pipeline from any source language to any target language,
driven by a durable orchestrator. The Chinese (Simplified/Traditional) -> French pair is the
reference case; language profiles (`src/factory/languages.py`) generalize ingestion, QA and
export rules to other pairs. The goal is editorial-quality, reproducible translation
comparable to human work, with full provenance and support for ablations.

```
CLI / Web UI
    |
    v
Durable orchestrator (Temporal)  <-->  LLM gateway (LiteLLM SDK, remote APIs)
    |
    +- 1. Ingestion           -> segmented intermediate representation (stable IDs)
    +- 2. Corpus pre-pass     -> bible v0 + style guide
    +- 3. Windowed translation (deterministic context assembly)
    +- 4. Deterministic QA + LLM judge -> targeted repair or flag
    +- 5. Arc consistency audit -> invalidation / re-translation
    +- 6. EPUB export + deterministic typography per target language
    |
    v
PostgreSQL (+ pgvector) = source of truth  |  object storage: artifacts, LLM logs
```

## Core design invariants

- **Stable IDs, never raw text.** Every segment, entity and term is addressed by a stable ID
  generated at ingestion. Cache keys, idempotency keys and context lookups are always computed
  from IDs and versions, never from raw text.
- **The bible decides before translation.** Key-term translations are fixed by the corpus
  pre-pass (map-reduce over the whole work, by frequency order), not by chapter 1. The bible
  is versioned; term decisions and the style guide are append-only. An identity fallback is
  never persisted as a decision: an entity without a deterministic rule stays explicitly
  undecided, and keeping a source form is a traced choice, never a silent default.
- **Deterministic context.** Alias detection uses exact matching (Aho-Corasick) on the alias
  table, not vectors. Character sheets are dated (no spoilers), summaries are hierarchical
  (chapter -> arc -> work), and a stable prefix (style guide + bible core) sits at the top of
  the translation prompt to benefit from prompt caching.
- **Direct source -> target translation, no pivot.** A scene analysis pass runs upstream, then
  the translator produces segment-aligned JSON. There is no systematic stylistic rewrite:
  targeted repair is reserved for segments with blocking deterministic findings, and flagged
  segments are published with their score.
- **Two-tier QA.** Deterministic checks (alignment, numbers, names vs bible, residual source
  script, length ratio, repetitions, omissions, dialogue punctuation) plus an LLM judge using
  an MQM grid. The judge is **consultative**: its verdicts signal and score only and never
  trigger automatic repair. Only blocking deterministic checks authorize targeted repair; a
  `warning` is reported without repair.
- **Build-like invalidation.** Each translation is keyed on `hash(source, bible version,
  prompt version and content fingerprint, model)`. A bible change invalidates only the
  dependent segments, which are re-translated.
- **Deterministic typographic export.** EPUB is rebuilt from the intermediate representation.
  Typography is driven by the target-language profile (the `fr` profile is the reference:
  non-breaking spaces, French quotes, conversion of Chinese quotes); other profiles start as
  identity. Determinism and idempotence apply to every profile.
- **Hybrid parallelism.** Bible v0 is frozen after the pre-pass, arcs are translated in
  parallel, then a global audit reopens and re-translates localized blocking findings, bounded
  by `audit_max_rounds` and stopped when findings stop decreasing.
- **Full provenance.** Model, prompt and bible versions, intermediate drafts and every LLM call
  are preserved, enabling cost analysis and ablations.

## Stack

| Need | Choice | Note |
|---|---|---|
| Durable workflow | Temporal | Retries, quotas, budget cap, crash recovery |
| LLM gateway | LiteLLM SDK (`litellm==1.106.3`, pinned) wrapped in `src/factory/llm/client.py` | `acompletion` / `responses`; native timeouts, usage and cost; applicative retries; multi-provider; no LLM hosting in this project |
| Database | PostgreSQL 16 + pgvector | Single source of truth; pgvector reserved for secondary similarity queries |
| ORM / migrations | SQLAlchemy 2.0 async + Alembic | `psycopg` driver |
| Validation | Pydantic v2 | Strict JSON schemas for LLM output |
| Web UI | FastAPI + React/TypeScript/Vite (`webui/`) | Pipeline control, bible editing, bilingual review, admin |
| Observability | `llm_calls` table + Temporal UI | Cost, latency, prompts and payloads per call; Grafana later |
| Alias matching | `pyahocorasick` | Exact matching on the alias table |
| Export | `ebooklib` + language profiles | EPUB and bilingual JSONL alignment |

## LLM roles

Roles are configured in the database and edited only from the webui admin screen ("Models":
backends, models, roles). There is no `models.yaml`; `.env` holds only `FACTORY_DB_URL` and
`FACTORY_SECRET_KEY`. API keys are encrypted at rest in the database.

| Role | Task | Note |
|---|---|---|
| `extractor` | Structured extraction per chapter (map) | Most-called role; reliable structured output first |
| `analyst` | Corpus analysis (aliases, types, groupings) | Fallback for `namer` |
| `namer` | Editorial naming decisions | Optional; falls back to `analyst`; another family than `reviewer` and `council` |
| `summarizer` | Chapter -> arc -> work summaries | Useful window verified, not just announced |
| `translator` | Windowed translation | Pivot role: changing its model invalidates the translated corpus |
| `second_chance_translator` | Re-translation of flagged windows | Optional; strictly stronger than `translator` |
| `judge` | Multi-pass MQM scoring and confirmation of retained defects | Another family than `translator` (enforced by the admin, not the code) |
| `reviewer` | Review of bible decisions | Another family than `namer` |
| `council` | Arbitration of points to settle | Called only by risk routing |
| `chapter_rule_generator` | Chapter-rule assistant | One-off call per work |

## Getting started (development)

Prerequisites: [uv](https://docs.astral.sh/uv/) and Python 3.12 (managed by uv). Node.js is
only needed to build the web UI.

```bash
uv sync --all-groups          # install the environment (see uv.lock)
cp .env.example .env          # then edit the values
uv run pytest                 # unit and integration tests (SQLite, LLM stubbed)
uv run ruff check src tests   # lint
uv run mypy                   # strict typing
```

`.env.example` defaults to a local SQLite database, so the schema is created automatically.
For PostgreSQL, set `FACTORY_DB_URL` and run `uv run translate-factory migrate`.

Ingestion and pipeline commands:

```bash
uv run translate-factory ingest data/novel.txt                  # source language detected
uv run translate-factory ingest data/novel.txt --source-lang en --target-lang fr
uv run translate-factory status
uv run translate-factory prepass <work_id>
uv run translate-factory translate <work_id> --temporal         # durable orchestration
uv run translate-factory audit <work_id>
uv run translate-factory export <work_id>                       # EPUB + bilingual JSONL
uv run translate-factory export-glossary <work_id> --format json --output out/
```

`prepass` and `translate` run as jobs, so they can also be followed, paused and restarted
from the web UI. `ingest` accepts TXT and EPUB, and can declare a literary-series relation
with `--relation sequel|same_universe|prequel --of <work_id>`.

Build and start the web UI:

```bash
cd webui
npm ci
npm run build
cd ..
uv run translate-factory web --host 127.0.0.1 --port 8000
```

The first start seeds an `admin`/`admin` account and forces a password change at first login.
`uv run translate-factory web-user` creates or updates accounts outside the UI.

## Deployment

`docker-compose.yml` defines `temporal`, `temporal-ui`, `postgres` (databases `temporal` and
`factory`), `worker`, `cli` and `web`. No LLM component is hosted in this project: the
services call remote model APIs, configured only in the webui ("Models": backends, models and
roles, with encrypted keys in the database). Bootstrap secrets come from `.env`, outside the
repository.

```bash
docker compose up -d --build
```

`web` and `worker` apply database migrations at startup (idempotent);
`uv run translate-factory migrate` runs them explicitly. In production, expose `web` behind a reverse
proxy that terminates TLS and applies rate limiting; see [docs/deployment.md](docs/deployment.md)
for Caddy and nginx examples, health checks, backup and restore.

## Documentation

- [docs/architecture.md](docs/architecture.md) - full architecture, decisions D1-D14, data
  model, phases and risks.
- [docs/implementation-plan.md](docs/implementation-plan.md) - module-by-module implementation
  plan and milestone mapping.
- [docs/plan.md](docs/plan.md) - single active plan for pipeline quality, naming, hypothesis
  validation and evaluation.
- [docs/CHECKLIST.md](docs/CHECKLIST.md) - project progress checklist.
- [docs/rapport.md](docs/rapport.md) - consolidated technical report and settled decisions.
- [docs/plan-webui.md](docs/plan-webui.md) - web UI decisions, screens and milestones.
- [docs/rapport-ui.md](docs/rapport-ui.md) - UI/UX redesign and design system.
- [docs/deployment.md](docs/deployment.md) - deployment, hardening, backup and restore.
- [docs/handover-judge.md](docs/handover-judge.md) - judge investigation handover.

## License

Released under the MIT License. See [LICENSE](LICENSE) for the full text.

## Repository structure

```
src/factory/     pipeline code: ingestion, prepass, context, translation, qa, audit,
                 export, llm, temporal, web, db, models
prompts/         versioned prompts (one directory per version)
tests/           unit, integration, qa, web, orchestration and eval tests
webui/           React/TypeScript/Vite front end served by FastAPI
docs/            architecture, plans, reports and operational documentation
```
