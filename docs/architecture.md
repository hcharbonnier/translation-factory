Architecture - Multilingual literary translation factory (POC, reference zh->fr)
Architecture document v1.0 - 15 October 2026 - Status: proposed, decisions settled
1. Context and objectives
Objective. Translate end to end, without human intervention, very large works (web-novels, more than 20,000 pages, on the order of 10M source tokens) from a source language to a target language - the Chinese pair (simplified/traditional) -> French being the reference case - with a quality as close as possible to a human translation.
Purpose of the POC. Produce 100% machine translations, traceable and reproducible, intended to be compared later, in another setting, with human translations.
Constraints.
- Powerful models, accessible through an OpenAI-compatible API (chat completions). No dependency on a single provider.
- Resume after failure over weeks of computation, with no loss and no duplicate billing.
- Controlled and predictable cost.
- Everything runs through Docker Compose, with a CLI as the entry point.
Non-objectives. No human in the loop (the pipeline remains runnable without anyone), no routing through a third-party pivot language. The control and editing web UI (`docs/plan-webui.md`) is **optional**: it displays flags and allows deliberate corrections, without becoming a mandatory link (invariant 5).
2. Decision register
#
Decision
Rejected alternatives
Reason
D1
Durable orchestration with Temporal (Python workers)
LangGraph, Celery, home-grown scripts
The problem is a batch workflow lasting several weeks: resume, retries, quotas, signals (pause, budget). An agent framework adds nothing here.
D2
PostgreSQL 16 as the single source of truth (pgvector optional, not enabled by default)
Neo4j, Qdrant
The useful relations (entities, aliases, dependencies) are relational. Proper names are found by exact matching, not by vector. pgvector, not provisioned in the default image, would only serve as an optional fallback (search for similar passages).
D3
No GraphRAG
Knowledge graph
Questionable gain, extraction errors, huge indexing cost at 10M tokens. Replaced by a structured translation bible plus deterministic context assembly.
D4
Direct source->target translation
Pivot through a third-party language
The pivot loses nuances (forms of address, register) and adds a point of drift.
D5
One strong translation pass, then targeted repair
Systematic "stylist" pass
Global rewriting smooths, causes drift and doubles the cost. Only what QA flags is touched up.
D6
LLM gateway = thin client to a **remote** OpenAI-compatible API (no LLM hosting in the project; config in the database, edited by the web UI - `docs/plan-migration-litellm.md`)
Direct calls per provider
Configurable model roles, fallback, cost logging, judge from a different family than the translator. Pinned version.
D7
Hybrid parallel: v0 bible frozen, arcs translated in parallel, global audit afterward
Purely sequential, fully parallel
Purely sequential = weeks of latency. Fully parallel = inconsistencies without a safety net.
D8
Idempotency key based on the hash of the context actually injected
Global bible version
A global version would invalidate everything on each modification. The context hash only invalidates the affected segments.
D9
Observability: llm_calls table in Postgres + Temporal UI + Grafana in phase 2
Langfuse
Langfuse v3 imposes several additional services. For a POC, a SQL table is enough and also serves cost analysis.
D10
Artifact storage: local content-addressed volume (SHA-256)
MinIO
Fewer moving parts. Abstraction interface kept to move to S3 later.
D11
Strict JSON-schema outputs, aligned by segment ID
Free text
Alignment, validation and repair per segment.
D12
Deterministic typography per target language profile (fr = reference), outside the LLM
Delegated to the model
Reproducible and testable.
D13
No translator notes in the body; optional glossary at the end of the volume
Generated footnotes
Consistency, and comparability with human translations that use them little.
D14
LLM-judge evaluation entrusted to another model family
Same family
Limits self-preference bias.
3. Overview
 CLI (translate-factory)
    │
    ▼
 Temporal (BookWorkflow → ArcWorkflow → ChapterWorkflow)
    │  Python activities (workers)
    │
    ├── 1. Ingestion         → IR segmented (stable IDs)
    ├── 2. Pre-pass corpus   → Translation bible v0 + style guide
    ├── 3. Translation       → scene windows, assembled context
    ├── 4. QA                → deterministic → judge → repair / flag
    ├── 5. Audit per arc     → targeted invalidation and re-translation
    └── 6. Export            → EPUB + typography per target language
    │
    ├──► Remote LLM API (OpenAI-compatible, outside project scope)
    ├──► PostgreSQL 16 (pgvector optional)
    └──► Artifact volume (content-addressed)
Docker Compose containers: temporal, temporal-ui, postgres (two databases: temporal and factory), worker (LLM activities, adjustable concurrency), cli, web. No LLM component: the connection to the model APIs is configured in the web UI (backends in the database, `docs/plan-migration-litellm.md`); `.env` only carries the default connection for calls without an attached backend. Optional later: grafana. The web UI (service `web`, plan `docs/plan-webui.md`) includes the bilingual review view; its System page checks real reachability (DB `SELECT 1`, Temporal health RPC, one HTTP probe per configured LLM backend - not per model), distinguishes `not_configured` from `down` and reports a global `degraded` status (D-W5, `docs/plan-webui.md`).
4. Ingestion and intermediate representation
Inputs: TXT (the common case for web-novels) and EPUB.
Source cleanup, applied by deterministic rules then audited:
- Unicode normalization, traditional->simplified conversion if necessary (OpenCC), full-width punctuation normalization;
- removal of ads, watermarks, links, "vote requests", author notes at the end of chapters (kept separately in author_notes, not translated);
- chapter detection (第X章, Arabic or Chinese numbering), duplicates, numbering gaps, truncated or merged chapters. Each anomaly is recorded in an ingestion report; the pipeline does not silently proceed over a gap.
Intermediate representation (IR):
- hierarchy work -> arc -> chapter -> segment;
- segment = paragraph, stable ID w{work}.c{chapter}.p{index};
- markup kept as inline tokens (<i>, <b>, <br/>, note anchors) whose balance is checked on output;
- each segment carries source_hash, type (narration, dialogue, poem, title, system/interface) detected by heuristic, and char_count.
Arcs. Splitting chapters into arcs of 50 to 100 chapters, first by natural boundaries (change of volume, of location spotted in the pre-pass), otherwise by fixed size. An arc is the unit of parallelism.
5. Data model (PostgreSQL)
Table
Essential content
works, arcs, chapters, segments
IR, hashes, ingestion statuses
entities
id, type (character, location, sect, technique, object, title, lore concept), canonical zh name, first_chapter, revealed_at_chapter per fact
aliases
entity_id, zh form (name, nickname, title, abbreviation), chapter range of validity, frequency
term_decisions
entity_id, French translation, strategy (transliteration, translation, hybrid, keep), justification, confidence, valid_from_chapter, valid_to_chapter, version, decision author (nomenclature, namer, council, human, inherited)
character_facts
gender, age, status, voice traits, revelation date (anti-disclosure)
address_matrix
(speaker, addressee) -> T/V distinction, form of address, chapter range
style_guide
narrative voice, tense, register per scene genre, punctuation rules, versioned
summaries
level (chapter, arc, work), text, version
segment_terms
segment <-> entity/decision dependency (feeds invalidation)
translations
segment_id, attempt, text, context_hash, idempotency_key, status (draft, accepted, flagged, stale)
qa_results
deterministic checks, MQM scores, verdict, judge used
llm_calls
role, model, prompt_version, tokens (input, output, cached), latency, cost, idempotency_key, archived request and response
runs
run manifest: model versions, prompts, bible, configuration
Versioning rule: term_decisions and style_guide are never modified in place. Any modification creates a new version and triggers the invalidation described in section 10.
6. Phase 2: corpus pre-pass
This is the most structuring step. A bad decision here propagates across the whole work.
Map. For each chapter, a structured extraction call (JSON schema): entities and aliases encountered, relations, character facts, lore terms, dialogue register, summary in 5 to 10 lines. These calls are independent, hence parallelizable and eligible for the Batch API.
Reduce.
1. Entity resolution: grouping of aliases (same character under several names, changing titles) by rules then LLM validation of ambiguous groupings.
2. Frequencies and first appearance per entity.
3. Term translation decision, in decreasing order of frequency, according to the three levels described below. Each decision is justified and recorded; an entity without a settled decision remains explicitly undecided.
4. Dated character sheets and address matrix.
5. Hierarchical summaries: chapter -> arc -> work.
6. Style guide: narrative voice, dominant tense, register per scene type, treatment of chengyu, poetry, onomatopoeia, and the "system messages" typical of the genre.
Entity naming: three explicitly separated levels (D-N1...D-N11, `docs/plan.md` section 4.2):
- Mechanical: deterministic transliteration per source profile (pinyin, Hepburn, none) - pinyin without tone marks, family name first in the reference case zh->fr. It produces a **bounded list of candidates** (default form first, order and spacing variants): **indicative, never a decision** in the normal pre-pass (D-N11).
- Editorial: contextual LLM decision in batches, `namer` role (optional, `analyst` fallback) - keep (`keep`), translate, transliterate or hybrid. The `namer` settles **all** still-undecided entities, including those that have a mechanical candidate (pinyin/Hepburn); an entity it omits remains explicitly undecided. A transliteration must **reuse a candidate**: a form outside the list is brought back to the default candidate (visible `transliteration_normalized` counter and log). The per-work naming policy is **binding**: `keep` is deterministically forced to the source form, `translate` is binding (any violation is routed to the council by the review), `meaningful` is judged by the `namer`, `auto` constrains nothing. A decision is written only if it has been settled: the "identity" fallback is never persisted, and keeping a source form is a **traced choice** (strategy, justification, confidence, author), not a silent default. The principles (person names never translated except a descriptive nickname; compound toponyms: proper name kept + generic translated; common nouns - factions, techniques, objects, titles, descriptive places -: stable semantic translation, a single form, optional short form; consistency between compound entities) live in the versioned prompt `prompts/v5/namer.md`, parameterized by the source and target languages - no per-language-pair table in the code. When in doubt, confidence is lowered rather than settled. The only path that still persists a mechanical decision is the **visible degraded fallback** when `prompts/{version}/namer.md` is absent (explicit job report).
- Check: cross-review (other model, full coverage - the cap of the 200 most frequent decisions is abolished) and risk-based routing to a "council" call on the strong model: disagreement with the proposed form, unconfirmed `keep` on a common type, violation of the per-work naming policy (an imposed `translate` not respected), confidence below threshold, collision, compound-entity inconsistency. Collisions (two entities, same translation; one entity, two translations) and compound entities (aliases included by substring, existing alias table) are detected mechanically; never automatic rewriting - an unsettled case remains visible in the report.
Decisions are persisted as append-only versions (`TermDecision`: strategy, justification, confidence, author); `confidence` is filled by the `namer` (zh/ja works after a fresh pre-pass, full scope seen by the `namer`) and remains a risk-routing signal, not a calibrated score. Already-persisted decisions (`human`, `inherited`, previous batches) are never re-settled: a backfill of old bibles requires `rename-entities` (a `rename` job, append-only, impact preview, targeted invalidation at the end of the run) or a new work, with no automatic replay.
Outside entity naming: kinship and status forms of address (师兄, 大哥, 前辈...) are decided per relation pair in `address_matrix` (descriptive form at first occurrence, then stable short form); the T/V distinction per pair (speaker, addressee) and per chapter range, not per scene; chengyu rendered by their meaning with as little gloss as possible, never an explanation in parentheses (style guide).
7. Phase 3: context assembly and translation
7.1 Deterministic context assembly
For each translation window (a scene or 2,000 to 4,000 Chinese characters, split on paragraph boundaries), the activity builds the prompt as follows:

**Implementation status (09/12)**: the translator splits a chapter into windows according to the estimated output budget (`translation/translator.plan_translation_windows`: role and model cap, safety margin, continuity via `window_tail`); a short chapter therefore remains a single window, a long chapter is subdivided. The historical 2,000-4,000 character target is not a splitting constant: the split is driven by technical limits and quality bounds. The dynamic batching of section 8.2 remains specific to the judge, not to the IR segmentation.
1. Stable prefix (identical for the whole work, placed at the top for prompt caching): instructions, style guide, work summary (fold of arc summaries, truncated to the prefix budget), bible core (main characters, naming rules).
2. Arc block: arc summary and arc glossary (change little).
3. Present entities: exact-match detection (Aho-Corasick) of aliases in the window; injection of translation decisions, dated sheets and relevant address_matrix rows.
4. Continuity: summary of the previous chapter and last translated lines of the previous window.
5. Source window with segment IDs.
The context_hash is computed over blocks 1 to 5 (including refs and versions of the arc and work summaries) plus the prompt version and the role configuration. It feeds the idempotency key (D8).
7.2 Scene analysis step
A short call upstream produces: speakers and addressees of each line, register, implicits, cultural references, risky passages (poetry, puns). This analysis is injected into the translation prompt and stored. If the model is strong enough, it can be merged with the translation in internal reasoning; it remains separate as long as the benchmark shows no difference.
7.3 Translation
- translator role, reasoning enabled.
- Output: JSON [{id, fr}], one object per source segment, with no paragraph merging or splitting.
- Dialogue rendering with neutral straight quotation marks in the model output; typographic conversion is done in post-processing (section 9).
- Explicit prohibitions: additions, omissions, explanations, adding notes.
- Low temperature. Fixed seed if the provider supports it (without relying on it for reproducibility).
8. Phase 4: QA and repair
8.1 Deterministic checks (all segments)
- Alignment: one output segment for each source segment.
- Inline markup balance.
- Residual CJK characters (outside allowed cases).
- fr/zh length ratio within a range calibrated per segment type.
- Numbers and units present on both sides.
- Proper names: each alias detected in the source must appear in its decided form in the translation.
- Repetitions and generation loops, truncated sentences.
- Dialogue punctuation (open/closed quotation marks).
- Detection of T/V distinction inconsistent with address_matrix (heuristic on pronouns and verb forms near the line).
8.2 LLM judge
- judge role, family different from the translator (D14).
- Simplified MQM grid: accuracy (error, omission, addition), terminology, fluency, style/register, consistency. Each error is localized by segment ID and classified by severity (minor, major, critical).
- MQM score **normalized by the source volume** (critical weight 25 / major 5 / minor 1 / cosmetic 0, stamped `score_version`); the judge's declared confidence is a **separate** signal, no longer mixed into the score. Verdict **per segment**, never for a whole chapter.
- **Lossless** multi-pass aggregation: vote key `(segment, category)`, severity = max of the passes, retention floor for a critical defect seen by a minority of passes, dedicated **confirmation pass** (same `judge` role) before repair (`docs/plan.md` section 4.3).
- Generic checks without an LLM (source copy, output script/language, encoding, meta-text, delimiters, repetitions), graduated `blocking`/`warning` according to the plan doctrine (section 2.2).
- Additional automatic quality estimation (COMET-type QE): **not planned**, subject to a written decision (`docs/plan.md` section 5/J9); a signal independent of the LLM, to be validated on the annotated set before any routing.
- The judge is calibrated on a human-annotated set (>= 60 segments per pair: 30 dev + 30 test, target 200), once during tuning (outside production, hence compatible with the 100% automated run); versioned thresholds (`ThresholdSet`, `docs/plan.md` section 2.1).

**Dynamic batching of judge calls (26/10)**: the IR paragraphs and their IDs remain unchanged; only their call groups vary. Each batch is contiguous and simultaneously bounded by the model context, the minimum of the role's `max_token` and the published `max_output_tokens`, the actual fixed prompt, a conservative estimate of source + candidate, a reasoning reserve and quality bounds independent of the hardware maxima. The metadata is pinned in `ModelsConfig.window_limits`, the configuration snapshots and the manifests; their absence in an old manifest is tolerated during comparison in order to preserve the idempotency of the freeze at deployment. In the absence of metadata, conservative values approximately reproduce the former batch of 25 segments (`JUDGE_BATCH_SIZE` remains the explicit fixed compatibility mode). The plan is versioned; its key depends only on its parameters and the batch IDs, so that a split elsewhere does not invalidate an unchanged batch. On structured truncation, all faulty batches of the sweep are split with new keys; successes already obtained are kept without re-review, then taken from the cache on a new invocation. A parent already logged as truncated is pre-split without a new call, including if an older cancellation shares its key. A single truncated paragraph remains an explicit failure.

8.3 Routing
translated segment
   ├─ deterministic `blocking` failure      → targeted repair (max 2 attempts)
   ├─ major/critical defect (confirmed)     → targeted repair (max 2 attempts)
   ├─ `warning` failure alone / doubt       → `flagged` status + published score
   └─ otherwise                             → `accepted`
   (status computed **per segment**; window = aggregate of the worst segment for repair)
Targeted repair sends back to the model only the faulty segments, with the error described by the judge and the starting context. It does not rewrite the whole window. A flagged segment is published as is, with its score: it is data for the future comparison, not a request for review.
9. Phase 6: export and typography per target language profile
Deterministic post-processing, covered by a unit test suite:
- French quotation marks « » with inner non-breaking spaces, nested quotation marks “ ”;
- conversion of Chinese quotes (“ ”, 「 」, 『 』) to the chosen convention;
- non-breaking space before : and thin non-breaking space before ; ! ? » ;
- ellipses, dashes, typographic apostrophes;
- normalization of numbers, units and ordinals (1er, 2e);
- consistency of chapter title case.
EPUB reconstruction from the IR: metadata, table of contents, preserved markup, optional glossary in an appendix (D13), bilingual alignment file in JSONL for comparison.
10. Consistency, invalidation and resume
10.1 Per-arc audit
After translating an arc, an activity queries the database:
- the same term translated in several ways (search for variants in accepted translations);
- divergent names or deviant spellings;
- inconsistent T/V distinctions;
- appearance of new entities without a recorded decision;
- style drift measured on samples (average sentence length, lexicon, punctuation).

Since G-1, the audit is no longer read-only: localized `blocking` deviations are invalidated at the segment level, re-translated with the same safeguards as production then re-audited, bounded by `audit_max_rounds` (2) and stopped as soon as deviations stop decreasing. The rounds are persisted (`audit_findings`); `warning`s are reported without rewriting. G-2 adds stylistic drift: deterministic metrics per chapter and per arc (sentence length, dialogue share, target/source ratio, lexical richness, punctuation) compared arc to arc by bounded z-score, and a sampled LLM verdict at arc boundaries (`analyst` role, style guide) - both as `warning`, without automatic re-translation. G-3 dates the checks: entities revealed and decisions valid at the chapter, address matrix in force, and each T/V deviation carries its `segment_id` - it is therefore reopenable by the closed loop.
10.2 Build-system-style invalidation
If a bible decision changes (new version of a term_decision, of an address rule, of the style guide), the system:
1. finds the dependent segments via segment_terms;
2. recomputes their context_hash;
3. marks stale those whose hash changes;
4. queues their re-translation, by priority (impact, size).
Only segments whose injected context changes are reprocessed (D8). A decision change on a rare term therefore costs very little.
10.3 Resume and idempotency
- Idempotency key: hash(source_hash, context_hash, prompt_version, role_config).
- Before any LLM call, the activity consults llm_calls and translations: if the key exists with a valid response, it reuses it without a new call.
- Temporal provides retries with backoff, per-activity timeouts, and resume after a worker or container crash.
- Bounded Temporal history: workflows handle IDs, never large content; ChapterWorkflow is a child workflow, and BookWorkflow uses continue-as-new to avoid saturating the history over thousands of chapters.
11. Parallelism and scheduling
1. Pre-pass (map): massively parallel, capped by the rate budget. `llm_phase_concurrency` bounds the independent units in flight per phase (default 4); 0 = unlimited, bounded only by the number of items, `llm_max_concurrency` and the rate.
2. Freezing of the v0 bible after reduce and quality check.
3. Arcs in parallel: up to N simultaneous arcs (N configurable). Within an arc, chapters are sequential to guarantee continuity with the last translated lines.
4. Starting an arc: since the previous arc is not yet translated, the initial continuity comes from the pre-pass summary and the last source paragraph of the previous arc. A stitching pass later re-translates the first two or three chapters of each arc with the real last translated lines of the previous arc.
5. Global audit then targeted re-translation of deviations (section 10).
Rate control: Temporal job queue with per-worker concurrency, **application-level call limiter per second per backend** (strict minimum interval, shared by all gateways of a process - Temporal worker and job manager; process-local scope, no distributed limiter), rate tokens (RPM/TPM) on the provider/external proxy side, dollar budget cap per run (Temporal signal: automatic pause at 90%, stop at 100%).
12. LLM gateway and model roles

> **Update 25/10** - this chapter describes the original `httpx` gateway and
> file-based configuration. The LiteLLM migration (`docs/plan-migration-litellm.md`)
> replaced it: the configuration (backends, models, roles) lives **in the database**,
> edited only by the web UI ("Models" screen - `models.yaml` removed along with
> its fallback and its import, D-M29); calls go through the LiteLLM SDK
> (native thinking params, D-M21); the fallback model (`fallback`) is
> removed (D-M17). The invariants (specs, manifest, provenance, invalidation)
> are unchanged.
Roles configurable in the database (`llm_roles`, edited in the web UI; the effective `spec` of each role is included in the run manifest):
Role
Requirements
extractor
Reliable structured outputs, low cost, parallelizable (Batch)
analyst
Medium reasoning, corpus analysis (aliases, types, groupings), `namer` fallback
namer
Editorial naming decisions (optional), family distinct from `reviewer` and `council`
summarizer
Chapter -> arc -> work summaries
translator
Best available model, long context, reasoning enabled
second_chance_translator
Re-translation of flagged windows (optional), strictly stronger than `translator`
judge
Different family from the translator, structured outputs, MQM calibration
reviewer
Review of bible decisions, family distinct from `namer`
council
Strongest model, for rare arbitrations
chapter_rule_generator
Chapter-rule assistant (one-off call per work)
Required provider capabilities: OpenAI-compatible API (chat completions or Responses), strict JSON schema, context of at least 200,000 tokens, prompt caching. Desired: Batch API, deterministic seed.
OpenAI compatibility: calls go through the LiteLLM SDK, in chat completions (`litellm.acompletion`) or in the Responses protocol (`litellm.aresponses`) depending on the configured backend. No provider-specific call in the business code. The differences (cache, reasoning) are encapsulated in the gateway (`factory/llm/client.py`) and the adapter, tested by a contract suite.
Reasoning per role: the model and role settings in the database (`llm_models`, `llm_roles`, edited in the web UI) drive the thinking of hybrid models - `thinking: true|false` (per-request thinking toggle) and `reasoning_effort: low|mid|high|xhigh` sent only if set (otherwise the backend chooses its level; "mid" normalized to "medium"). The toggle and the effort are emitted in **two vocabularies**, because backends do not speak the same language: `metadata.enable_thinking` (local inference: vLLM/SGLang/llama.cpp) and `reasoning` (unified OpenRouter object: `enabled` + `effort`). A backend that ignores an unknown field loses nothing; `thinking: false` is thus actually operative on both (measured: `metadata` alone is ignored by OpenRouter, which produced 122 reasoning tokens per judge call; with `reasoning`: 0). An endpoint that **requires** reasoning (OpenRouter: "Reasoning is mandatory") sees the request relaxed rather than the call failing - assumed delivery degradation, remembered per model. Synchronous and batch voices identical. The effective role identifier (model + reasoning) enters `context_hash`, the idempotency keys and the manifest: changing a setting reprocesses the role, as in a build (D8).
Robustness: detection of empty, truncated or schema-non-conforming responses, raised as typed errors (`LlmResponseError`, `LlmTruncatedError`) and repaired by a different call (`complete_resilient`, each fallback carrying its own idempotency key); no model fallback (D-M17). Retries are a single **application** layer (D-M25 revise): the SDK is emitted with `num_retries=0`, the gateway replays transient failures with bounded backoff and `Retry-After`, and exhaustion surfaces as `LlmTransportError` (never `LlmResponseError`, hence no repair replay). The admin settings `llm_max_attempts` (1..15, default 3), `llm_retry_base_delay_s` (default 1 s) and `llm_retry_max_delay_s` (default 30 s) carry the policy. The number of in-flight requests to the backend is capped by the gateway (FACTORY_LLM_MAX_CONCURRENCY, 0 = unlimited): excess calls wait in a queue before emission, the limiter being shared by all gateways of the Temporal worker. **Rate** is capped separately (FACTORY_LLM_RATE_LIMIT_PER_SECOND, default 1 call/s per backend, 0 = unlimited; nullable per-backend override in `llm_backends.rate_limit_per_second`): a **strict** minimum interval between two emissions of the same bucket, shared by all gateways of a process (Temporal worker, job manager), with no distributed limiter. Each attempt, retries and transport fallbacks included, passes this gate just before its emission. Each call is bounded by FACTORY_LLM_TIMEOUT (600 s by default, aligned with the `request_timeout` of common OpenAI-compatible proxies; connection 10 s): in non-streaming, the response arrives only at the end of generation, so the bound must cover the slowest windows - it is a transport lever, with no effect on idempotency keys (invariant 6). The connection and settings come from the database (`llm_backends`, `llm_models`, `llm_roles`, edited in the web UI); `.env` only provides the default connection for calls without an attached backend.
13. Observability and costs
- Each call is logged in llm_calls: role, model, prompt version, tokens (input, output, cached, reasoning), latency, cost, idempotency key, archived payload.
- Dashboards (Grafana in phase 2, SQL queries first): cost per phase, per arc and per chapter; repair rate; flagged segment rate; cache hit rate; latency.
- Budget model (to be calibrated on the pilot): processed tokens ~ source x [pre-pass ~1.2 + translation (source + context ~0.5 + output ~1.5) + judge ~2.5 + repairs ~15%]. That is an order of magnitude of 8 to 10 times the source volume, most of it in cacheable inputs. The real figure depends on rates and cache hit rate and must come from the pilot, not from this estimate.
- Mandatory pilot: 20 chapters end to end before any scale-up, with cost and duration extrapolation.
14. Evaluation and preparation for human comparison
- Run manifest: models, prompts, bible versions, configuration, Git commit. Every translation is reproducible and attributable.
- Drafts kept: initial translation, repairs, final version, to conduct ablations (value of the pre-pass, the scene, the judge, the repair).
- Internal benchmark: 10 to 20 stratified excerpts (dialogue, action, poetry, dense lore, humor) to compare prompt and model versions during development. Ideally with published human references when they exist.
- Future comparison protocol: identical stratified sampling for human and machine, blind review, common MQM grid, measured inter-annotator agreement, statistical tests on the deviations.
- Contamination: at least one little-distributed work as a control; a famous work measures not only translation, but also memorization. Record for each work its degree of fame.
- Stylistic drift: measured automatically (section 10.1) and by samples at regular intervals.
15. Deployment
- Single docker-compose.yml, variables in .env, secrets outside the repository.
- Images pinned by digest; Python dependencies locked (lockfile); Temporal version frozen during a run; the LLM endpoint remains external (no version to freeze in this project).
- Volumes: pgdata, artifacts.
- Backup: scheduled pg_dump and copy of the artifact volume; restore test before the pilot.
- CLI: translate-factory ingest|prepass|translate|audit|export|status|cost, each command idempotent.
16. Legal and ethical aspects
Web-novels are protected works. The research and comparison POC remains internal: no publication of translations without authorization from the rights holders. Also check the LLM providers' terms of use for the content sent. Data is kept only locally.
17. Main risks
Risk
Impact
Mitigation
Bad bible decision
Propagation across the whole work
Cross-review, targeted invalidation, audit
Cost above forecast
Project halt
Pilot, budget cap, Batch, caching
LLM judge bias
Illusory QA
Different family, calibration, deterministic checks
Long-distance style drift
Heterogeneous work
Style guide, measurements, stitching passes
Dirty or incomplete source
Structural errors
Ingestion report, halt on anomaly
Provider rate limits
Delays
Rate tokens, backoff, fallback
Provider unavailable or model change during a run
Inconsistency
Model pinned in the manifest, alert on change
Training-data contamination
Biased measurement
Little-known control work
18. Roadmap
Milestone
Content
Exit criterion
M0
Postgres schema, ingestion, IR, anomaly report
3 works ingested without loss, alignment tests green
M1
Pre-pass on 20 chapters, v0 bible, cross-review
Collisions resolved, decisions justified
M2
Translation, deterministic QA, judge, repair on these 20 chapters
Benchmark passed, cost and duration extrapolated
M3
Complete Temporal, idempotency, crash resume, budget
Cutoff test mid-run without duplicate
M4
Per-arc parallelism, stitching pass, audit, invalidation
Full run on a work of 1,000+ chapters
M5
EPUB export, typography, alignment JSONL
Valid EPUB, typography test suite green
M6
Human comparison protocol, stratified sampling
Evaluation set ready
19. Hypotheses to confirm
- The chosen provider offers strict JSON schema, a context of at least 200,000 tokens and a prompt cache; otherwise section 7 and the budget (section 13) must be revised.
- Reference case: the works are in Chinese (simplified, or traditional converted without loss) and the target is French; generalization to any pair relies on the language profiles (`factory/languages.py`).
- Reference case: the target French is France French, with the typography of French publishing (profile `fr`); other targets are identity at first.
- The execution infrastructure is a single machine or a small host; scaling to a cluster only changes the deployment of Temporal and Postgres.
