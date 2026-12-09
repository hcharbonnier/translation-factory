# Technical overview

This file holds the technical and operational detail that used to live in
`README.md`: the pipeline view, the design invariants, the LLM role map and
configuration model, the deployment summary and the repository layout.

Authoritative detail stays where it already lives. Architecture, decisions,
data model, evaluation, risks and roadmap are in
[`docs/architecture.md`](architecture.md); the module plan, stack and milestone
mapping are in [`docs/implementation-plan.md`](implementation-plan.md). The
binding project invariants are in [`AGENTS.md`](../AGENTS.md). This file links
there instead of duplicating that material.

## Table of contents

- [Pipeline overview](#pipeline-overview)
- [Core design invariants](#core-design-invariants)
- [Stack](#stack)
- [LLM roles](#llm-roles)
- [LLM configuration](#llm-configuration)
- [Deployment](#deployment)
- [Repository structure](#repository-structure)
- [CLI commands](#cli-commands)
- [Further documentation](#further-documentation)

## Pipeline overview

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
PostgreSQL 16 = source of truth (pgvector optional, not enabled in the default image)  |  object storage: artifacts, LLM logs
```

The authoritative overview, phase-by-phase description and ingestion /
translation / QA details are in [`docs/architecture.md`](architecture.md)
(sections 3, 4 to 9). The module-by-module build plan is in
[`docs/implementation-plan.md`](implementation-plan.md).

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

The complete, binding invariant set (including series bible inheritance, naming policy and
audit severity rules) is maintained in [`AGENTS.md`](../AGENTS.md). Decision records D1-D14
are in [`docs/architecture.md`](architecture.md) section 2.

## Stack

The stack and version choices are maintained in
[`docs/implementation-plan.md`](implementation-plan.md) section 2 (see also
[`docs/architecture.md`](architecture.md) section 2 decisions): Python 3.12 and `uv`, Temporal,
PostgreSQL 16 (pgvector optional, not provisioned in the default image), SQLAlchemy 2.0 async + Alembic, Pydantic v2, the LiteLLM SDK
(`litellm`, pinned), FastAPI + React/TypeScript/Vite for the web UI, `pyahocorasick` for alias
matching, and `ebooklib` for EPUB export. No LLM component is hosted in this project.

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

The role requirements in the original architecture chapter are in
[`docs/architecture.md`](architecture.md) section 12; the current role set above is the
maintained one, and the per-role guide card is in [`AGENTS.md`](../AGENTS.md).

## LLM configuration

The LLM layer is configured in the database (backends with an encrypted key, models, roles)
and edited only from the webui "Models" screen. `.env` (outside the repository, based on
`.env.example`) only carries `FACTORY_DB_URL` and `FACTORY_SECRET_KEY`; legacy connection
variables are read only as the default connection for calls with no attached backend. Retries
are applicative (the SDK runs with `num_retries=0`), the rate limit is a strict minimum
interval per backend, and the effective role identity (model + reasoning) enters
`context_hash`, idempotency keys and the run manifest, so changing a setting re-processes that
role.

The full configuration model and the migration that introduced it are in
[`docs/plan-migration-litellm.md`](plan-migration-litellm.md).

## Deployment

`docker-compose.yml` defines `temporal`, `temporal-ui`, `postgres` (databases `temporal` and
`factory`), `worker`, `cli` and `web`. No LLM component is hosted in this project: the
services call remote model APIs, configured only in the webui ("Models"), with encrypted keys
in the database. Bootstrap secrets come from `.env`, outside the repository.

```bash
docker compose up -d --build
```

`web` and `worker` apply database migrations at startup (idempotent);
`uv run translate-factory migrate` runs them explicitly. In production, expose `web` behind a
reverse proxy that terminates TLS and applies rate limiting.

For reverse-proxy configuration (Caddy, nginx), health checks, backup and restore, see
[`docs/deployment.md`](deployment.md). For the deployment section of the build plan, see
[`docs/implementation-plan.md`](implementation-plan.md) section 9.

## Repository structure

```
src/factory/     pipeline code: ingestion, prepass, context, translation, qa, audit,
                 export, llm, temporal, web, db, models
prompts/         versioned prompts (one directory per version)
tests/           unit, integration, qa, web, orchestration and eval tests
webui/           React/TypeScript/Vite front end served by FastAPI
docs/            architecture, plans, reports and operational documentation
```

The full, file-by-file layout is in [`docs/implementation-plan.md`](implementation-plan.md)
section 1.

## CLI commands

The `translate-factory` CLI (`translate-factory = "factory.cli:app"`) exposes the pipeline
steps:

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

`ingest` accepts TXT and EPUB and can declare a literary-series relation with
`--relation sequel|same_universe|prequel --of <work_id>`. Each command is idempotent;
`prepass` and `translate` run as jobs that the web UI can follow, pause and restart.

## Further documentation

- [`docs/architecture.md`](architecture.md) - full architecture, decisions D1-D14, data model,
  phases, evaluation protocol, risks and roadmap.
- [`docs/implementation-plan.md`](implementation-plan.md) - repository layout, stack, module
  plan and milestone mapping (M0-M6).
- [`docs/plan.md`](plan.md) - single active plan for pipeline quality, naming, hypothesis
  validation and evaluation.
- [`docs/CHECKLIST.md`](CHECKLIST.md) - project progress checklist.
- [`docs/rapport.md`](rapport.md) - consolidated technical report and settled decisions.
- [`docs/plan-webui.md`](plan-webui.md) - web UI decisions, screens and milestones.
- [`docs/rapport-ui.md`](rapport-ui.md) - UI/UX redesign and design system.
- [`docs/deployment.md`](deployment.md) - deployment, hardening, backup and restore.
- [`docs/plan-migration-litellm.md`](plan-migration-litellm.md) - LLM configuration model.
- [`docs/plan-ingestion-txt.md`](plan-ingestion-txt.md) - multilingual TXT ingestion.
- [`docs/handover-judge.md`](handover-judge.md) - judge investigation handover.
