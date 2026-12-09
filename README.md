# translation-factory

Automatic web-novel translation pipeline from any source language to any target language,
driven by a durable orchestrator, with a reference Chinese (Simplified/Traditional) -> French
pair.

## What it does

- Ingests TXT and EPUB web-novels into a segmented intermediate representation with stable IDs.
- Builds a versioned "bible" (terminology, names, style guide) from a corpus pre-pass before any
  translation.
- Translates window by window with deterministic context assembly and a direct source -> target
  pass (no pivot language).
- Runs two-tier QA: deterministic checks plus a consultative LLM judge, with targeted repair for
  blocking findings only.
- Audits arc consistency with build-like invalidation and re-translates only the affected
  segments.
- Exports EPUB with deterministic typography per target language, plus a bilingual JSONL
  alignment.

## Prerequisites

- [uv](https://docs.astral.sh/uv/) (Python 3.12 is managed by uv).
- Node.js, only to build the web UI.

## Installation

```bash
git clone https://github.com/hcharbonnier/translation-factory.git
cd translation-factory
uv sync --all-groups          # install the environment (see uv.lock)
cp .env.example .env          # then edit the values
```

`.env.example` defaults to a local SQLite database, so the schema is created automatically. For
PostgreSQL, set `FACTORY_DB_URL` and run `uv run translate-factory migrate`.

## Quick start

```bash
uv run translate-factory ingest data/novel.txt                  # source language detected
uv run translate-factory prepass <work_id>
uv run translate-factory translate <work_id> --temporal         # durable orchestration
uv run translate-factory status
uv run translate-factory export <work_id>                       # EPUB + bilingual JSONL
```

`ingest` accepts TXT and EPUB, and can declare a literary-series relation with
`--relation sequel|same_universe|prequel --of <work_id>`. `prepass` and `translate` run as
jobs, so they can also be followed, paused and restarted from the web UI.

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

For a Docker Compose deployment (`temporal`, `postgres`, `worker`, `cli`, `web`), see
[docs/deployment.md](docs/deployment.md).

## Docker

The image is published as `sharky172/translation-factory` with tags `v0.1` and `latest` (same
image, digest `sha256:be7aa0a0399380332fbaa4a236a6222950df08908a22f47cfd2bbfbc8afea461`). It is a
multi-stage build that bundles the built React web UI with the Python CLI, and its entrypoint is
`uv run`.

The recommended path is `docker compose up` from the repository root. The bundled
`docker-compose.yml` starts `postgres`, `temporal` (with a `temporal-ui`), `worker`, `cli` and
`web`. A host `.env` next
to the compose file must supply at least `FACTORY_SECRET_KEY` (the master key used to encrypt API
keys). LLM backends, models and roles are not configured through environment variables: they live
in the database and are edited in the web UI ("Models" screen).

Standalone web UI:

```bash
docker run -d --name translation-factory-web \
  -p 8000:8000 \
  -v tf_artifacts:/data/artifacts \
  -e FACTORY_DB_URL='postgresql+psycopg://factory:factory@<postgres-host>:5432/factory' \
  -e FACTORY_TEMPORAL_ADDRESS='<temporal-host>:7233' \
  -e FACTORY_SECRET_KEY='<master-encryption-key>' \
  sharky172/translation-factory:v0.1 translate-factory web --host 0.0.0.0 --port 8000
```

Runtime prerequisites:

- PostgreSQL 16 with two databases, `factory` and `temporal`.
- A Temporal server reachable at `FACTORY_TEMPORAL_ADDRESS`.
- `FACTORY_SECRET_KEY` set to a stable master key; it is mandatory and never baked into the image.
- A persistent volume mounted at `/data/artifacts`.

See [docs/deployment.md](docs/deployment.md) for the full deployment, hardening, backup and
restore, and [docs/technical-overview.md](docs/technical-overview.md) for the pipeline view.

## Configuration

LLM backends, models and roles live in the database and are edited only from the web UI admin
screen ("Models"); API keys are encrypted at rest. `.env` holds only `FACTORY_DB_URL` and
`FACTORY_SECRET_KEY`. See [docs/technical-overview.md](docs/technical-overview.md) for the role
map and [docs/plan-migration-litellm.md](docs/plan-migration-litellm.md) for the configuration
model.

## Project status

Alpha, active research POC. The core pipeline (ingestion, pre-pass, translation, QA, audit,
export, orchestration, web UI, series support and the LiteLLM layer) is implemented and tested.
The reference zh->fr pilot (20 chapters) and an annotated zh->fr evaluation set exist; judge
calibration and human review of the set remain open. See
[docs/CHECKLIST.md](docs/CHECKLIST.md) for current progress.

## Contributing

Contributions are welcome via pull requests. Keep the design invariants in [AGENTS.md](AGENTS.md)
intact and report conflicts rather than working around them; prefer one focused change per pull
request. Before submitting, run:

```bash
uv run pytest                 # unit and integration tests (SQLite, LLM stubbed)
uv run ruff check src tests   # lint
uv run mypy                   # strict typing
```

## License

Released under the MIT License. See [LICENSE](LICENSE) for the full text.

## Documentation

- [docs/technical-overview.md](docs/technical-overview.md) - pipeline view, design invariants,
  LLM roles and configuration, deployment and repository layout.
- [docs/architecture.md](docs/architecture.md) - full architecture, decisions D1-D14, data
  model, phases, evaluation, risks and roadmap.
- [docs/implementation-plan.md](docs/implementation-plan.md) - repository layout, stack,
  module-by-module implementation plan and milestone mapping.
- [docs/plan.md](docs/plan.md) - single active plan for pipeline quality, naming, hypothesis
  validation and evaluation.
- [docs/CHECKLIST.md](docs/CHECKLIST.md) - project progress checklist.
- [docs/rapport.md](docs/rapport.md) - consolidated technical report and settled decisions.
- [docs/plan-webui.md](docs/plan-webui.md) - web UI decisions, screens and milestones.
- [docs/rapport-ui.md](docs/rapport-ui.md) - UI/UX redesign and design system.
- [docs/plan-migration-litellm.md](docs/plan-migration-litellm.md) - LLM configuration model.
- [docs/plan-ingestion-txt.md](docs/plan-ingestion-txt.md) - multilingual TXT ingestion.
- [docs/deployment.md](docs/deployment.md) - deployment, hardening, backup and restore.
- [docs/handover-judge.md](docs/handover-judge.md) - judge investigation handover.