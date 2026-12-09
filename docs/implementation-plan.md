# Implementation plan - translation-factory

Implementation document v1.0 - 15 October 2026 - Status: proposed
Reference: `docs/architecture.md` (v1.0). This document turns the architecture into a concrete construction plan, module by module, with SOTA technical choices and the mapping onto milestones M0-M6.

> **Update note (25/10)** - original plan. The LLM layer has since been migrated:
> to a **LiteLLM SDK** client (`factory/llm/client.py`) and configuration
> **in the database** edited only by the web UI (backends, models, roles);
> `models.yaml`, its startup fallback, its import and the fallback model
> (`fallback`) are **removed** (`docs/plan-migration-litellm.md`,
> D-M5/D-M17/D-M29). The mentions of `models.yaml` / `gateway.py` below
> describe the original plan; the rest of the structure is current.

## 0. Construction principles

- **Single deployment**: a single `docker-compose.yml`, `translate-factory` CLI as the entry point.
- **Python 3.12**, package management with `uv` (lockfile `uv.lock`), fully typed code (mypy strict).
- **No magic**: each deterministic step is unit-testable without an LLM; each LLM call goes through the gateway and is logged.
- **The `AGENTS.md` invariants prevail**: stable IDs, versioned bible, deterministic context, invalidation by hash, typography outside the LLM.
- **Idempotency by construction**: every activity is re-executable without a double side effect (idempotency key consulted before any LLM call).

## 1. Repository structure

```
translation-factory/
├── AGENTS.md
├── README.md
├── pyproject.toml            # dépendances, ruff, mypy, pytest
├── uv.lock
├── docker-compose.yml
├── .env.example
├── .gitignore
├── (historique : `models.yaml` supprimé — configuration LLM en base, D-M29)
├── docs/
│   ├── architecture.md
│   ├── implementation-plan.md
│   └── CHECKLIST.md
├── prompts/                  # prompts versionnés (un sous-dossier par version)
│   └── v5/                   # version active (v1-v4 figées)
│       ├── extract.json      # JSON schema de l'extraction (pré-passe)
│       ├── extract.md
│       ├── scene.md
│       ├── translate.md
│       ├── translate-constraints.md
│       ├── judge.md
│       ├── judge_confirm.md
│       ├── repair.md
│       ├── namer.md
│       ├── style_audit.md
│       ├── synonyms.md
│       ├── ui_locales.md
│       └── chapter_rule.md
├── src/factory/
│   ├── cli.py                # translate-factory ingest|prepass|translate|audit|export|status|cost
│   ├── config.py             # pydantic-settings, .env
│   ├── languages.py          # profils de langue (ingestion, QA, export)
│   ├── models/               # Pydantic v2 : IR, bible, QA, sorties LLM
│   │   ├── ir.py
│   │   ├── bible.py
│   │   └── qa.py
│   ├── db/
│   │   ├── engine.py         # async engine (psycopg)
│   │   ├── orm.py            # SQLAlchemy 2.0 ORM
│   │   └── migrations/       # Alembic
│   ├── ingestion/
│   │   ├── parser.py         # TXT / EPUB
│   │   ├── cleaner.py        # pubs, filigranes, notes d'auteur
│   │   ├── normalizer.py     # Unicode, OpenCC, ponctuation pleine largeur
│   │   ├── segmenter.py      # construction de l'IR, IDs stables
│   │   ├── arcs.py           # découpage en arcs
│   │   └── report.py         # rapport d'anomalies (arrêt si trou)
│   ├── prepass/
│   │   ├── map.py            # extraction structurée par chapitre (Batch)
│   │   ├── reduce.py         # résolution d'entités, fréquences, 1re apparition
│   │   ├── nomenclature.py   # règles de nomenclature (pinyin, sémantique…)
│   │   ├── style_guide.py    # guide de style versionné
│   │   └── review.py         # contrôle croisé (2e famille) + conseil
│   ├── context/
│   │   ├── assembler.py      # assemblage déterministe du prompt
│   │   ├── alias_index.py    # Aho-Corasick sur la table d'alias
│   │   └── continuity.py     # résumés hiérarchiques + verbatim
│   ├── translation/
│   │   ├── scene.py          # analyse de scène
│   │   ├── translator.py     # passe forte, sortie JSON [{id, fr}]
│   │   └── repair.py         # réparation ciblée (max 2 tentatives)
│   ├── qa/
│   │   ├── deterministic.py  # contrôles déterministes
│   │   ├── judge.py          # juge LLM, grille MQM
│   │   └── routing.py        # accepted / flagged / repair
│   ├── audit/
│   │   ├── arc_audit.py      # cohérence par arc
│   │   └── invalidation.py   # recalcul context_hash, marquage stale
│   ├── export/
│   │   ├── typography.py     # typographie par profil de langue cible (fr = référence)
│   │   └── epub.py           # reconstruction EPUB + JSONL bilingue
│   ├── llm/
│   │   ├── client.py         # enveloppe SDK LiteLLM (acompletion / aresponses), écrit llm_calls
│   │   ├── roles.py          # résolution des rôles (configuration en base)
│   │   ├── adapter.py        # cache, raisonnement, Batch (drapeau)
│   │   └── budget.py         # plafond de budget, pause/arrêt
│   ├── orchestration/        # jobs, étapes, pont Temporal
│   ├── temporal/
│   │   ├── app.py            # worker + enregistrement des workflows
│   │   ├── book_workflow.py
│   │   ├── arc_workflow.py
│   │   ├── chapter_workflow.py
│   │   └── activities/
│   │       ├── translation.py
│   │       ├── audit.py
│   │       └── export.py
│   ├── web/                  # FastAPI : auth, routers, schemas
│   ├── evaluation/           # calibration, bancs, sondes, annotation
│   └── locales/              # bundles d'interface (i18n)
└── tests/
    ├── unit/                 # typographie, segmentation, invalidation, Aho-Corasick
    ├── integration/          # ingestion -> export sur corpus miniature
    ├── web/                  # contrats API et statique
    ├── orchestration/        # jobs, reprises, workflows
    ├── qa/                   # contrats multilingues QA
    └── eval/                 # bancs et calibration
```

## 2. Technical stack (target versions)

| Need | Choice | Note |
|---|---|---|
| Language | Python 3.12 | `uv` for the environment and the lockfile |
| Orchestration | Temporal (Python SDK) | Python workers, `continue-as-new` |
| LLM gateway | LiteLLM SDK (`factory/llm/client.py`) to a **remote** API | No LLM hosting in the project; config **in the database**, edited by the web UI (D-M29) |
| Database | PostgreSQL 16 (pgvector optional, not provisioned in the default image) | two databases: `temporal` and `factory` |
| ORM / migrations | SQLAlchemy 2.0 (async) + Alembic | `psycopg` as driver |
| Validation | Pydantic v2 | JSON schemas of LLM outputs |
| Alias matching | `pyahocorasick` | Aho-Corasick, no vector |
| Conversion | OpenCC (traditional->simplified) | via binary or `opencc-python-reimplemented` |
| EPUB | `ebooklib` | reconstruction from the IR |
| Typing / lint | mypy strict, ruff | local CI |
| Tests | pytest + pytest-asyncio | unit / integration / web / orchestration / qa / eval |
| Observability | `llm_calls` table + Temporal UI | Grafana in phase 2 |

## 3. Data model (reference DDL)

Implemented via Alembic, one migration per milestone. Tables (see `architecture.md` section 5):

- `works`, `arcs`, `chapters`, `segments` - IR, `source_hash`, `char_count`, `type`, ingestion status.
- `entities` - `id`, `type`, `canonical_form`, `first_chapter`, `revealed_at_chapter`.
- `aliases` - `entity_id`, `alias_form`, `from_chapter`/`to_chapter`, `frequency`.
- `term_decisions` - `entity_id`, `target_form`, `strategie`, `justification`, `valid_from_chapter`, `valid_to_chapter`, `version`, `auteur`.
- `character_facts`, `address_matrix`, `style_guide`, `summaries` - versioned, never modified in place.
- `segment_terms` - segment <-> entity/decision dependency (feeds invalidation).
- `translations` - `segment_id`, `attempt`, `texte`, `context_hash`, `idempotency_key`, `status`.
- `qa_results` - checks, MQM scores, verdict, judge.
- `llm_calls` - role, model, `prompt_version`, tokens, latency, cost, `idempotency_key`, archived payload.
- `runs` - manifest (models, prompts, bible, config, Git commit).

**Key constraints**: `translations.idempotency_key` UNIQUE; index on `segment_terms(entity_id)`; `term_decisions` and `style_guide` append-only (new version = new row).

## 4. LLM gateway

- `llm/client.py` wraps the **LiteLLM SDK** (`acompletion` / `aresponses`); no provider-specific call in the business code.
- The configuration (backends, models, roles `extractor`, `analyst`, `translator`, `judge`, `council`...) lives **in the database**, edited by the web UI ("Models" screen); there is no longer a `models.yaml` or a `fallback` (D-M29).
- `llm/adapter.py` encapsulates the differences (prompt caching, reasoning, seed) behind a single interface, covered by `tests/unit/` (adapter, client, factory).
- Robustness: **application-level** retries (D-M25 revise; SDK emitted with `num_retries=0`, each attempt gated); detection of empty / truncated / schema-non-conforming responses -> bounded new attempt, then flag (no role fallback).
- `llm/budget.py`: dollar cap per run; Temporal signal `pause` at 90%, `stop` at 100%.

## 5. Temporal workflows

- **BookWorkflow**: sequence of arcs, `continue-as-new` on each arc to bound the history (thousands of chapters). Handles IDs only.
- **ArcWorkflow**: child, run in parallel (configurable concurrency `N`). Inside, chapters are sequential (continuity).
- **ChapterWorkflow**: child of the arc, one scene at a time; assembles the context, translates, QA, repair.
- **Activities**: stateless, idempotent, timeout + retry with backoff. Each activity computes its idempotency key and consults `llm_calls` / `translations` before any LLM call.
- **Stitching**: after an arc, a stitching activity re-translates the first 2-3 chapters of the next arc with the real last translated lines of the previous arc.

## 6. Detail per phase

### 6.1 Ingestion (M0)
1. `parser.py`: TXT (common case) and EPUB -> plain text + markup.
2. `normalizer.py`: Unicode NFC, OpenCC if traditional, full-width punctuation.
3. `cleaner.py`: ads, watermarks, links, vote requests, author notes (-> `author_notes`, not translated).
4. `segmenter.py`: hierarchy work->arc->chapter->segment, ID `w{work}.c{chapter}.p{index}`, `source_hash`, `type`, inline tokens `<i>/<b>/<br/>` with balance check.
5. `arcs.py`: splitting 50-100 chapters (natural boundaries first, otherwise fixed size).
6. `report.py`: anomalies (duplicates, gaps, truncated, merged) -> report; **the pipeline stops on a gap**.

### 6.2 Pre-pass (M1)
1. `map.py`: per chapter, structured extraction (JSON schema `prompts/v5/extract.json`): entities, aliases, relations, facts, register, 5-10 line summary. Independent -> parallelized, Batch-eligible. Each phase parallelizes its independent units via `fan_out` (`llm_phase_concurrency`, default 4, 0 = unlimited); the real bound remains `llm_max_concurrency` and the rate.
2. `reduce.py`: entity resolution (rules then LLM validation of ambiguous groupings), frequencies, first appearance.
3. `nomenclature.py`: decisions in decreasing order of frequency, default rules (pinyin without tones, family name first; places pinyin + translated generic; sects/techniques stable semantics; forms of address via `address_matrix`; T/V distinction per pair + range; chengyu without gloss).
4. `style_guide.py`: voice, tense, register per scene type, chengyu, poetry, onomatopoeia, system messages.
5. `review.py`: second family reviews the 200 most frequent decisions + collisions; disagreements -> `council` call.
6. Freezing of the v0 bible (version + manifest).

### 6.3 Context + translation (M2)
1. `alias_index.py`: Aho-Corasick on `aliases`; exact detection of aliases in the window.
2. `assembler.py`: stable prefix (instructions + guide + work summary + bible core) -> arc block -> present entities (decisions + dated sheets + `address_matrix`) -> continuity (previous chapter summary + last translated lines) -> source window with IDs. `context_hash` over blocks 1-5 (including refs/versions of the arc and work summaries) + prompt version + role config.
3. `scene.py`: scene analysis (speakers, register, implicits, references, risky passages); injected into the translation prompt.
4. `translator.py`: `translator` role, reasoning, output `[{id, fr}]`, low temperature, neutral straight quotation marks, explicit prohibitions.

### 6.4 QA (M2)
1. `deterministic.py`: alignment, markup balance, residual CJK, fr/zh ratio per type, numbers/units, names vs bible, loops/truncations, dialogue punctuation, T/V distinction vs `address_matrix`.
2. `judge.py`: `judge` role (family != translator), MQM grid localized by ID + severity, confidence score.
3. `routing.py`: deterministic failure or major/critical error -> `repair.py` (max 2); persistent low score -> `flagged` + score; otherwise `accepted`.

### 6.5 Audit + invalidation (M4)
1. `arc_audit.py`: variants of the same term, divergent names, inconsistent T/V distinctions, new entities without a decision, style drift on samples.
2. `invalidation.py`: on each new decision version -> `segment_terms` -> `context_hash` recomputation -> `stale` if changed -> prioritized re-translation queue.

### 6.6 Export (M5)
1. `typography.py`: dispatch per target language profile (profile `fr` = reference, others = identity); profile `fr`: quotation marks « » (inner non-breaking spaces), nested “ ”, conversion of Chinese quotes, non-breaking space before `:`, thin non-breaking space before `; ! ? »`, ellipses/dashes/apostrophes, numbers/ordinals, title case. Complete unit test suite (idempotency included).
2. `epub.py`: EPUB reconstruction (metadata, TOC, preserved markup, optional glossary) + bilingual alignment JSONL.

### 6.7 Language-pair extension pilot (outside milestones, before any new pair)
For each new language pair, a pilot on a little-distributed work (contamination trap, cf. `architecture.md` section 18) before any scale-up. In particular for ja->fr (`ja` profile implemented: kana detection, `第N話` chapters, Hepburn naming):
1. Calibration of the `RATIO_BOUNDS` bounds of the deterministic QA on the real measurements of the pair (the `(0.5, 3.0)` fallback is not calibrated outside zh->fr).
2. Cost re-pilot (risk R8): the M2 pilot extrapolation is calibrated for zh->fr; the source/target token ratio varies strongly by pair - extrapolate from the calls logged in `llm_calls`.
3. Review of the Hepburn readings of proper names (automatic romanization, arbitrary readings) on the pilot sample.

## 7. Testing strategy

- **Unit** (without LLM): typography (per target language profile), segmentation and IDs, Aho-Corasick, invalidation by hash, deterministic checks, naming.
- **Contract**: gateway contract suite (strict schema, cache, reasoning, Batch) - allows changing provider without breaking the business code.
- **Integration**: ingestion->export pipeline on a miniature corpus (a few chapters) with an LLM stub.
- **Internal benchmark**: 10-20 stratified excerpts to compare prompt/model versions during development.

## 8. Observability

- Each call -> `llm_calls` (role, model, `prompt_version`, input/output/cached/reasoning tokens, latency, cost, `idempotency_key`, archived payload).
- Cost SQL queries first (per phase/arc/chapter, repair rate, flagged rate, cache hit rate, latency); Grafana in phase 2.
- Run manifest in `runs` (models, prompts, bible, config, Git commit) -> reproducibility and ablations.

## 9. Deployment

- `docker-compose.yml`: `temporal`, `temporal-ui`, `postgres` (databases `temporal` + `factory`), `worker` (adjustable concurrency), `cli`, `web`. Optional: `grafana`. No LLM component: the connection to the model APIs is configured in the web UI (backends in the database, D-M29); `.env` only carries the bootstrap (database and encryption key).
- Images pinned by digest; `uv.lock`; Temporal version frozen during a run.
- Volumes `pgdata`, `artifacts` (content-addressed SHA-256). Scheduled `pg_dump` + restore test before the pilot.
- `.env` for the bootstrap (database URL, encryption key); secrets outside the repository.

## 10. Milestone mapping

| Milestone | Deliverables | Exit criterion |
|---|---|---|
| M0 | Postgres schema, ingestion, IR, anomaly report | 3 works ingested without loss, alignment tests green |
| M1 | Pre-pass 20 chapters, v0 bible, cross-review | Collisions resolved, decisions justified |
| M2 | Translation, deterministic QA, judge, repair (100 chapters) | Benchmark passed, cost and duration extrapolated |
| M3 | Complete Temporal, idempotency, resume, budget | Cutoff test mid-run without duplicate |
| M4 | Per-arc parallelism, stitching, audit, invalidation | Full run on a work of 1,000+ chapters |
| M5 | EPUB export, typography, JSONL | Valid EPUB, typography suite green |
| M6 | Human comparison protocol, sampling | Evaluation set ready |

The operational detail of each milestone, with checkboxes, is in `docs/CHECKLIST.md`.
