# AGENTS.md - translation-factory

## Overview

Automatic translation pipeline for web-novels, from any source language to any target language, driven by a durable orchestrator. The Chinese pair (simplified/traditional) -> French is the reference case; the language profiles (`factory/languages.py`) generalize the ingestion, QA and export rules to any other pair. Goal: produce an editorial-quality translation, reproducible and comparable to a human translation (full provenance, possible ablations).

```
CLI / API
    │
    ▼
Durable orchestrator (Temporal)   ◄──►  LLM gateway (OpenAI-compatible API)
    │                                      roles: extractor · translator · judge
    ├─ 1. Ingestion → segmented intermediate representation (stable IDs)
    ├─ 2. Corpus pre-pass → Bible v0 + style guide
    ├─ 3. Translation per window (context assembled automatically)
    ├─ 4. Deterministic QA + judge → targeted repair or flag
    ├─ 5. Consistency audit per arc → invalidation / re-translation
    └─ 6. EPUB export + deterministic typography per target language
    │
    ▼
PostgreSQL 16 = source of truth (pgvector optional, not enabled by default)  ·   object storage: artifacts, LLM logs
```

## Documents

- `docs/architecture.md` - complete architecture (decisions D1-D14, data model, phases, risks, milestones).
- `docs/implementation-plan.md` - SOTA implementation plan (repository structure, versioned stack, workflows, per-phase detail, tests).
- `docs/plan.md` - **single plan in force** for all remaining work (pipeline quality, naming, hypothesis validation, evaluation): cross-cutting doctrines (thresholds, graduated controls, rendering versions), findings register, settled decisions, roadmap by milestones J1-J9, evaluation protocol. Replaces `plan-qualite-pipeline.md`, `plan-validation-hypotheses.md` and `plan-nommage-entites.md` (deleted on 27/10).
- `docs/CHECKLIST.md` - **single** progress checklist (state, to be updated at each step; follows `docs/plan.md`).
- `docs/rapport.md` - **consolidated report**: technical state, settled decisions, arbitrated contradictions (merge of the former analysis reports, deleted).
- `docs/plan-webui.md` - control and editing web UI (decisions D-W1-D-W5, screens, milestones W1-W5).
- `docs/rapport-ui.md` - UI/UX overhaul of the web UI (design system, unified pipeline view,
  100% parity): authoritative for the screen structure, ahead of section 4 of `plan-webui.md`.
- `docs/plan-ingestion-txt.md` - multilingual TXT ingestion (deterministic encoding, "never 0 chapters" fallbacks, chapter rule assistant).
- `docs/plan-migration-litellm.md` - migration of the LLM configuration to the LiteLLM SDK ecosystem (source of truth, web UI admin, assumed deletions): **completed**, authoritative for the LLM layer; its tracking is merged into `docs/CHECKLIST.md` section 9.
- `docs/deployment.md` - deployment (reverse proxy, hardening, `web` service).
- `docs/handover-judge.md`: judge investigation handover (state as of 04/12/2026, decisions D-J19 to D-J30, open hypotheses, artifacts and pitfalls); entry point to resume without redoing the closed experiments.
- `docs/preregistration-judge-confidence-v8.md`: preregistered protocol for the v8 experiment (per-segment confidence redesign, v7 severity preserved, enriched dataset), frozen before any call; not executed without operator approval.
- `docs/preregistration-judge-v8.1-payload-repair.md`: preregistered protocol for the v8.1 payload repair (17 candidate-only source lines over 11 batches, 33 repaired payloads, 456 identical), frozen before any call.

## Design Invariants (never violate)

1. **Stable IDs, never raw text.** Every segment, entity and term is addressed by a stable ID generated at ingestion. No query, prompt or cache key relies on raw text.
2. **The translation bible decides before translation.** The translations of key terms are fixed by the corpus pre-pass (map-reduce over the whole work, in order of frequency), not by chapter 1. The translation bible is versioned, continuously enriched (new terms, evolution of characters/relations) with a decision log. **A decision exists only if it has been made**: the "identity" fallback is never persisted as a decision (an entity without a deterministic rule remains explicitly undecided), mechanical transliteration (pinyin/Hepburn) is only a bounded **candidate** (indicative form and variants, never a decision), the `namer` decides **all** entities still undecided (a transliteration must reuse a candidate), and the per-work naming policy is **binding** (`keep` forced, `translate` routed to the council). The only persisted mechanical fallback is the visible degradation when the namer prompt is absent. Keeping a source form (`keep`) is a **traced choice** - strategy, justification, confidence, author - not a silent default. In a **literary series** (`work_relations`: `sequel` / `same_universe` / `prequel`), a volume's bible is seeded by **copy** from the reference work's bible (`auteur="inherited"`, provenance `origin_work_id`/`origin_ref_id`) - inherited decisions are never re-decided, a local divergence is assumed and never overwritten; summaries are **read through** (never copied) and the previous work's summary enters the `context_hash`.
3. **Deterministic context, no magic RAG.**
   - Term/character detection by exact matching on the alias table (Aho-Corasick) - more reliable than vector search for proper names.
   - Character sheets **as of a date**: only what has already been revealed in the narrative is disclosed to the translator.
   - Hierarchical summaries (chapter -> arc -> work) + last translated paragraphs in verbatim.
   - **Stable prefix** (style guide + bible core) at the head of the prompt to benefit from automatic prompt caching - critical given the volumes.
4. **Direct source-to-target translation, without an intermediate pivot.** Upstream scene analysis stage (who speaks to whom, register, implicits, cultural references), then translation with reasoning enabled, structured output in JSON schema, per-segment alignment. Strong translation pass + targeted revisions on flagged segments - **no** systematic "stylist" rewriting (smoothing, drift, cost).
5. **Two-tier QA.**
    - Deterministic: paragraph alignment, numbers, names vs bible, residual source script, length ratio (per language pair), repetitions/loops, omissions, dialogue punctuation.
   - LLM judge with MQM grid (accuracy, terminology, fluency, style), **from a different model family than the translator** (self-preference bias). **Since the LiteLLM migration (D-M9), this safeguard is no longer detected or enforced by the code**: it is carried by the admin, recalled by the guide card of the `judge` role - the responsibility is assumed and traced.
   - **Advisory** judge (D-J30, in line with D-J27): its verdicts only **flag and score** (`flagged`); they **never** trigger automatic repair. Only **blocking deterministic checks** authorize a targeted repair; a deterministic `warning` failure flags without repairing. The flag implies no human: it is a comparison datum.
6. **Invalidation as in a build.** Each translation is keyed on `hash(source, bible version, prompt version, model)` - the "prompt version" is the version name **and** the **content** fingerprint of the effective prompt (`prompt_fingerprint`): any in-place edit of a file in `prompts/{version}/` replays exactly the affected stage, never served from cache. If a bible decision changes, dependent segments are invalidated and re-translated. Resume, idempotency, reproducibility.
7. **Deterministic typographic export.** Reconstruction of the EPUB from the intermediate representation. Typography driven by the target language profile: the `fr` profile (non-breaking spaces, quotation marks `« »`, conversion of Chinese quotes `“ ”` / `「 」`) is the reference profile; the other profiles are identity at first. Determinism and idempotency (excluding LLM) apply to all profiles.
8. **Hybrid parallelism.** Bible v0 frozen after the pre-pass -> translation of arcs in parallel (each starting from its summaries from the pre-pass, **not** from previous translations) -> global audit -> targeted re-translation of discrepancies. The loop has been closed since G-1 (06/11): the audit reopens the localized `blocking` segments (targeted invalidation, never the chapter), re-translates and re-audits them, bounded by `audit_max_rounds` (2) and stopped as soon as the discrepancies no longer decrease; each round is persisted in `audit_findings`. The stylistic drift audit is delivered (G-2, 06/11): deterministic stylometric metrics per arc (bounded z-score) and an LLM verdict sampled at arc boundaries, both `warning` - a drift is investigated, it is not automatically re-translated. The T/V distinction and names are audited **as of a date** and **per segment** (G-3, 06/11: dated call matrix, `segment_id` on T-V discrepancies, `valid_from/to` decisions respected). G-4 (06/11) centralizes severity: only localized `blocking` findings reopen, `warning` findings are reported, an unknown audit type remains `warning`. J8 is complete.
9. **Full provenance.** Model, prompt and bible versions, intermediate drafts preserved. Enables ablations (what is each stage worth?).

## Stack

| Need | Choice | Note |
|---|---|---|
| Durable workflow | Temporal | Retries, quotas, budget cap, resume after crash |
| LLM gateway | **LiteLLM SDK (`litellm==1.106.3`, pinned)** - wrapper `factory/llm/client.py` | `acompletion` / `responses`; retries, timeouts, error mapping, native usage and cost; multi-providers; **no LLM hosting in this project**. The configuration (backends, models, roles) lives **in the database**, edited by the web UI (D-M1); `.env` reduces to `FACTORY_DB_URL` + `FACTORY_SECRET_KEY` |
| Memory | PostgreSQL 16 (pgvector optional, not provisioned in the default image) | Neo4j and Qdrant only if graph queries become truly necessary |
| Observability | Langfuse or OpenTelemetry | Cost, latency and prompts per stage; log of each call |
| Cost | SDK map (`model_cost`) | Off-map / local = 0 $ assumed; no home-made tariff |
| UI | Control and editing web UI (FastAPI + React/TS/Vite, `webui/`) | No Open WebUI; built-in bilingual review view (W4); multilingual interface (W8): one JSON bundle per language (`locales/`), **English by default and source language**, translated by the configured model from the System screen |

## LLM Access (development and test)

The LLM configuration lives **in the database** (LiteLLM migration, D-M1): backends (address
+ encrypted key), models and roles are edited **only** in the admin part of
the web UI ("Models" screen) - there is no model configuration file
(`models.yaml` deleted with its fallback and its import, D-M29). For
dev/test, the `.env` file (outside the repository, in the format of `.env.example`) carries
`FACTORY_DB_URL` and `FACTORY_SECRET_KEY`; the former connection variables
(`FACTORY_LLM_BASE_URL` / `FACTORY_LLM_API_KEY`, or `OPENAI_URL` /
`OPENAI_APIKEY`) are no longer a configuration path: they are only still read
as the default connection for calls without an attached backend (display,
tests). This file remains functional for any test requiring real access to the
LLM (end-to-end smoke test, judge calibration). Do not commit it, do not
log its content.

LLM rate: `llm_rate_limit_per_second` (admin setting, default 1 call/s, 0 =
unlimited) imposes a **strict** minimum interval between two real emissions,
per backend, with nullable override `llm_backends.rate_limit_per_second`. The
registry is **process-local**: shared by all gateways of a
process (Temporal worker, job manager), never distributed (no
Redis/DB). Retries are **application-level** (D-M25 revised): the SDK is emitted
with `num_retries=0` and each attempt, retries and fallbacks included, passes through
this gate. This is not the concurrency bound (`llm_max_concurrency`).
`llm_phase_concurrency` (default 4, 0 = unlimited) launches the independent units
of a phase; the real bound remains `llm_max_concurrency` and the rate gate.

## LLM Roles (database config, per-role guide card - appendix 2 of the LiteLLM plan)

| Role | Task | Note |
|---|---|---|
| `extractor` | structured extraction per chapter (map) | most-called role; reliable structured output above all |
| `analyst` | corpus analysis (aliases, types, groupings) | fallback of the `namer` |
| `namer` | editorial naming decisions (levels 2 and 3 of invariant 2) | **optional** (D-N9), `analyst` fallback; different family from `reviewer` and `council` |
| `summarizer` | summaries chapter -> arc -> work | useful window verified, not merely announced |
| `translator` | translation of windows | pivot role: changing its model invalidates the whole translated corpus |
| `second_chance_translator` | re-translation of flagged windows | optional (gate `second_chance_enabled`), strictly stronger than `translator` |
| `judge` | multi-pass MQM scoring + confirmation of defects kept outside majority | different family from `translator` (D-M9: carried by the admin, not by the code) |
| `reviewer` | review of bible decisions | different family from the `namer` |
| `council` | arbitration of points to settle (council) | invoked only by risk-based routing |
| `chapter_rule_generator` | chapter rule assistant | one-off call per work |

## Evaluation Protocol (designed now)

- Stratified sampling (dialogue, action, poetry, dense lore).
- Blind review, identical MQM grid for human and machine.
- **Contamination trap**: famous web-novels are probably in the model's training data, sometimes with their fan translations. Choose at least one little-distributed work as a control, otherwise one measures memorization rather than translation.

## Risks to Address Early

- **Cost**: pilot of 20 chapters to extrapolate to the real rate, before any scaling.
- **Stylistic drift** over the long run: measure via samples reviewed at regular intervals.
- **Pre-pass quality**: a bad term decision propagates everywhere - this stage deserves the largest QA investment.
- **LLM judge bias**: calibrate on a small human-annotated dataset.

## Roadmap

1. Ingestion and database schema.
2. Pre-pass and bible on 20 chapters.
3. Translation, QA and metrics on these 20 chapters, with a cost pilot.
4. Durable orchestration and per-arc parallelism.
5. Consistency audit and invalidation.
6. Export and human comparison protocol.

## Working Conventions

- The code must respect the invariants above; in case of conflict between an implementation idea and an invariant, the invariant wins - report the conflict rather than working around it.
- Every LLM call must be logged (role, model, prompt version, bible version, cost, latency) via the observability layer.
- Cache and idempotency keys are always computed on IDs and versions, never on raw text.
- Tests cover in priority: determinism of the assembled context, invalidation by hash, export typography (per target language profile), and deterministic QA checks.
- No vector dependency for entity detection (Aho-Corasick on the alias table); pgvector remains an optional capability (not provisioned in the default image) for secondary similarity queries.
- All expensive tests and checks are launched on the remote machine `ai` (see `.kilo/rules/remote-build-and-test.md`).
