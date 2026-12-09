# Consolidated report - technical state, decisions and open points

> **Update 27/10/2026** - the remaining work (pipeline quality, naming, validation,
> evaluation, advanced SOTA C3) is carried by the **single plan `docs/plan.md`** and the checklist
> `docs/CHECKLIST.md`. The tables of this report (section 1, section 3.4, section 10) are snapshots of
> 22/10: in case of discrepancy, `docs/plan.md` and `docs/CHECKLIST.md` make reference. The current
> non-regression counter is the one in the CHECKLIST.

**translation-factory** - state as of **22/10/2026** - merge of six analysis reports and
three checklists (see section 11 Sources). This document is **the** project report:
it replaces the reports `rapport-audit-sota`, `rapport-multilingue`,
`rapport-parallelisation-llm`, `rapport-parite-webui`, `rapport-regroupement-modeles`,
`rapport-schemas-et-contexte-llm` and the checklists `CHECKLIST-sota`,
`CHECKLIST-multilingue` (absorbed then deleted). The item-by-item progress
is carried by `docs/CHECKLIST.md` (single checklist).

**Method note**: every statement of the source reports was re-verified against
the code and the tests on 22/10/2026. A "done" status means code **and** test
present; a "measured" status requires a run that the consolidation did not
replay (marked "measurement not replayed"). Counter at the date of 22/10:
**964 green tests** (1 skip), `mypy --strict` and `ruff` clean, webui build
(`tsc` + `vite`) and `i18n:check` green - 22/10.

---

## 1. Summary by domain

| Domain | State | What remains |
|---|---|---|
| Multilingual TXT/EPUB ingestion | **Done** (deterministic encoding, "never 0 chapter" fallbacks, local language codes, volumes, LLM assistant for the `chapter_regex` rule) | - |
| Pre-pass / bible | **Done** (map-reduce, reduction + LLM validations, naming, style guide, arc/work summaries, `reviewer` review + batched council, versioned freeze) | resolution (not mere reporting) of residual collisions |
| Translation / QA | **Done** (scene analysis, segmented translation, multi-pass MQM judge, bounded targeted repair, accepted/flagged routing) | source-anchored refine (C3.1) |
| Orchestration / resume | **Done** (Temporal + `JobManager`, pause/resume, **hard stop**, retry with backoff, crash recovery, incremental full pipeline) | none (resume harmonized on 02/12, section 4) |
| LLM parallelism | **Done** (`fan_out` everywhere, `FACTORY_LLM_PHASE_CONCURRENCY`, M4 stabilization) | impact measurements (section 4) |
| Export / typography | **Done** (rebuilt EPUB, bilingual JSONL, glossary, typography per language profile) | - |
| Webui (W1-W8) | **Done** (auth, control, editable bible, review, audit, export, evaluation, provenance, budget, system, help, English i18n; other languages generated on demand) | config editing: out of UI, **accepted** |
| Literary series | **MVP done** (P0-P5: relations, lexicon inheritance, summary read through, webui) | outside MVP: cross-work drift audit, series context in prompts (`v5`) |
| LLM models / costs | **Done** (grouping O1-O8, affinity gate, real prices, budget, batch discount) | hardware gates and calibration (section 6) |
| Output schemas / context | **Done** (F1-F15 handled or accepted, `v5` prompts, `output_mode`) | quantitative validation measurements (section 7) |
| Advanced SOTA | **To do** (C3.1-C3.4, triage QE) | see section 3 |
| Human protocol (M6) | **Tooling ready** (stratified bench, probes, kappa calibration, manifests, drafts) | operator execution (section 10) |

### 1.1 Batches merged at `537771a` (02/12/2026)

Five merged batches, verified against the code; the PostgreSQL verification (PG suite 1815/0,
migrations 0001->0029, restore) remains that of the previous docs batch, not duplicated here.

- **V-9 (instrument)**: probe `judge_length_bias` and subcommand `probe judge-length-bias`
  (`--stub` biased/neutral, `--threshold`, `--max-items`); **real LLM measurement (02/12,
  n = 60 pairs)**: probe `alert` (p = 0,0048, longer scores lower), signed paired test
  p = 0,132 (exact t p = 0,052, permutation p = 0,052) -> bias not confirmed, remains open;
  substitute judge `deepseek/deepseek-v4.1-flash-1017` (`thinking:off`), `qwen/qwen3.8-flash`
  unusable (600-850 s/call, repeated errors); 1 pass (production: 3), effective sample
  39 wpilot / 21 wwitness (instead of 30/30), anti-conservative p of the probe under
  paired design (120 items from 60 pairs).
- **V-13 (Latin corpus)**: fixture `v13-latin-copy-corpus.jsonl` (copy 0/25/50/100 %), test
  detection 100 % / 0 %, `target_script` fix and additive detail `copy_similarity`;
  promotion decision pending measurement.
- **Budget guard**: `budget_token_cap` opt-in (`int | null`, disabled by default, order 11),
  `BudgetExceeded` non-retryable naming the cap, single warning per run on
  models without catalog cost when `budget_usd` is armed.
- **Repair neighborhood**: the attempt keys of repair / second chance / `scene_risk`
  include a stable fingerprint of the rendered neighboring translations (hashes only, never the
  raw text); `scene_risk` uses a snapshot before mutation. Re-key accepted.
- **systemd backup** (merge `16f5b11`): `deploy/factory-backup.service` +
  `deploy/factory-backup.timer` (daily 03:17 UTC, `EnvironmentFile`
  `/etc/factory/backup.env`, `User=factory`, destination `0700`, installation documented);
  not installed on a host.
- **Bounded budget guard**: the single warning per run for models without catalog cost
  remains deduplicated over 1024 recent runs (FIFO), behavior unchanged.

---

## 2. Settled - what must not be called into question

1. **Stable IDs, never raw text**: every cache / idempotency key is computed
   on IDs + versions (`translation_key`, `repair_key`, `judge_key`, `scene_key`,
   `_map_key`, `_inputs_digest`, `_context_hashes`). Accepted exception: `reduce-alias` /
   `reduce-type` on compact forms (semantics of the original document).
2. **The bible decides before translation** (corpus pre-pass, frequency order), regime
   **append-only** versioned (`auteur`, `supersedes_id`), inherited decisions never
   re-decided.
3. **Deterministic context**: exact Aho-Corasick matching (`AliasIndex`), dated sheets,
   hierarchical summaries, stable prefix (prompt caching).
4. **Direct source->target translation**, no pivot; upstream scene analysis, strict
   JSON structured output (two equivalent transports, section 7).
5. **Judge from another model family than the translator** (self-preference
   bias); never judgment nor repair by the translator.
   Since the LiteLLM migration (D-M9), the family rule is no longer detected nor
   blocked by the code: it is carried by the admin and recalled by the guide card
   of the `judge` role - responsibility accepted and traced.
6. **Invalidation like a build**: `context_hash` on IDs/versions; a change
   of bible, model or context marks `stale` (re-translation is an operator decision
   with `impact_preview`). A **prompt** change (version name **or**
   content fingerprint of `prompts/v5/`) changes the call and line keys: a rerun
   replays exactly the concerned stage, without marking `stale` the translations already published
   (`docs/plan.md` section 2.3). Since 02/12, the neighboring translations rendered in the
   repair message also enter the attempt key (stable fingerprint of IDs and hashes,
   never the raw text); re-key accepted for existing attempts.
7. **Deterministic typographic export** per language profile; EPUB rebuild
   from the IR.
8. **Hybrid parallelism**: frozen bible -> arcs in parallel -> audit -> targeted re-translation.
9. **Complete provenance**: `llm_calls` (errors, cancellations, truncations included),
   `runs` manifests, consultable content-addressed payloads (webui Provenance).
10. **Entity naming - a decision only exists if it was decided**
    (D-N1...D-N11, `docs/plan.md` section 4.2, delivered 27/10, D-N11 on 05/12):
    - **D-N1**: the "identity" fallback is never persisted as a decision; without
      deterministic rule, the entity remains **undecided** (`(undecided)` - already
      tolerated downstream by the assembler and `check_names`).
    - **D-N2**: three separate levels - *mechanical* (transliteration per source
      profile, indicative form), *editorial* (`namer` role, in batches, contextual),
      *control* (cross-review + council, route by risk).
    - **D-N3**: the `namer` proposes and justifies; it never detects the entities
      at runtime (Aho-Corasick, invariant 3) and only sees stable IDs and
      excerpts referenced by segment ID (invariant 1).
    - **D-N4**: no table or rule per language pair in the code - the
      naming principles live in the versioned prompt `prompts/v5/namer.md`,
      parameterized by the source and target languages; the language profiles only carry
      the mechanical transliteration.
    - **D-N5**: keeping (`keep`) is a **traced choice** (strategy,
      justification, confidence, author), never a silent default.
    - **D-N6**: full-coverage review and route by risk: `keep` unconfirmed
      on a common type, low confidence or collision go to the council
      even if the reviewer agrees.
    - **D-N7**: consistency of compound entities checked mechanically (aliases
      included by substring, alias table), reported to the reviewer; never
      automatic rewriting.
    - **D-N8**: complete provenance - `namer` in `llm_calls`, idempotency keys
      on IDs + versions; `human` and `inherited` rows are never
      re-decided.
    - **D-N9**: the `namer` role is **optional** with `analyst` fallback: no
      existing configuration is broken.
    - **D-N10**: the per-work naming policy (`characters`/`organizations`/
      `places`, `auto`/`translate`/`keep`/`meaningful`) enters the context and
      the `namer` key; in series, copy from the parent if the child is
      `NULL`/`auto`, local choice never overwritten.
    - **D-N11 (05/12/2026)**: mechanical transliteration is a **bounded candidate**,
      never a decision in normal pre-pass; the `namer` decides all
      undecided entities, `transliterate` reuses a candidate and the
      naming policy is binding (`keep` forced, `translate` routed to the
      council). Only the degraded fallback (`namer.md` prompt absent) still persists
      a mechanical decision, visibly. Persisted decisions are never
      re-decided; `confidence` is filled for zh/ja after fresh pre-pass,
      with unchanged semantics (declared, not calibrated). The J1 caveat
      "empty namer scope" is closed (ablation 17,3 % vs 97,1 %).

Versioned benches and measurement tools: `scripts/bench_llm_schema.py`,
`scripts/bench_judge_output.py`, `evaluation/bench.py`, `evaluation/calibration.py`,
`evaluation/contamination.py`.

---

## 3. SOTA audit - gaps, fixes made, what remains

### 3.1 Initial gaps (18/10) - state

| Gap | Object | State |
|---|---|---|
| A1 | deterministic audit without QA, no MQM judge | **Settled** since M2 |
| A2 | no literary metric | **Remains** (C3.3) |
| A3 | unspecified repair | **Settled** (`repair_window`, 2 attempts max) |
| A4 | no judge calibration | **Settled** (tooling) - operator measurement open |
| A5 | QE (quota quality/effort) absent | **Remains** (P2 deferred) |
| B5 | bench 20 segments, pre-pass review TOP_N=200 not reviewed | **Residual**: stratified bench + contamination settled; review beyond 200 and **resolution** of residual collisions remain to be handled |
| C1 | style-language visible to translator | **Settled** (context assembled upstream) |
| C2 | no source-anchored refine | **Remains** (C3.1) |
| C3 | glossary not propagated in translation | **Settled** (bible core top-50, section 7 F5) |
| C4 | no style examples in prompt | **Remains** (C3.2) |
| D1 | reactive QA, no style drift | **Settled** for term drift (`check_term_variants`) - stylistic drift measurement = continuous monitoring |
| D2 | no per-arc audit | **Settled** (`audit/arc_audit.py`) |
| D3 | no fine end-of-arc enrichment of the sheets | **Remains** (C3.4) |
| E | opaque LLM errors | **Settled** (detailed log + committed errors) |
| F | cost not out of budget | **Settled** (`models.yaml` prices, `estimate_cost`, CLI `cost`) |

### 3.2 C1 fixes (P0) - **done** (18/10)

C1.1 alias resolution/entity merge (variants + bounded LLM validation, cap 100) -
C1.2 arc/work summaries (folded map-reduce, bounded, repaired) - C1.3 real costs + budget
(per-model prices, 90 %/100 % thresholds) - C1.4 logging of LLM failures -
C1.5 mechanical check of inflected terms (word boundaries, CJK by classes,
`preferred` fallback) - C1.6 automatic call matrix (extracted address forms -
field `address_forms` in `prompts/v3|v4/extract.json` **and not v2**, reference error of
the source report corrected here).

### 3.3 C2 fixes (P1) - **done** (18/10), measurements open

C2.1 multi-pass MQM judge (majority/median, reinforced mode) + calibration tool
(`factory calibrate`, `POST /api/calibrate`, Cohen's kappa, suggested threshold) - **the
agreement measurement remains to be produced** (section 10); C2.2 adaptive routing (effort
escalation on stakes windows, repair driven by reporting, call matrix); C2.3 omission
detection (window median, per source profile); C2.4 stratified bench (`STRATA`,
quotas) + **contamination trap** (pseudonyms, name mask, marked witness).

### 3.4 Advanced SOTA C3 (P2) - **to do**

- **C3.1 Source-anchored refine**: controlled "polish" pass by source excerpt
  (`translation/refine.py`), reserved for stakes windows, versioned structured output.
- **C3.2 Style examples**: 2-4 source->target pairs as demonstrations (block 4bis),
  chosen by register similarity, **absent from the `context_hash`** (no invalidation).
- **C3.3 Literary metrics**: literality/diversity (FastKASSIM style), QA-based
  metric (TREQA style, correlation to be measured vs human), BWS/ESA protocol for
  human preferences, expiry threshold "stylistic drift".
- **C3.4 Fine end-of-arc enrichment of the sheets**: light activity updating the
  `character_facts` (`revealed_at_chapter`) at end of arc, append-only + `invalidate_stale`.
- **Triage QE** (quality/effort cascade): deferred, upstream of C3.1.

---

## 4. LLM call parallelism - done, measurements open

**Original finding** (20/10): `FACTORY_LLM_MAX_CONCURRENCY` only **caps**
in-flight requests; sequential loops never saturated it. Hence the
distinction now in place: `FACTORY_LLM_MAX_CONCURRENCY` **caps**,
`FACTORY_LLM_PHASE_CONCURRENCY` (default 4, `Settings.llm_phase_concurrency`, 0 = unlimited) **launches**.

**Done**: single helper `factory/llm/parallel.py` (`fan_out` - results **in the order
of the units**, `unit_session` - DB session per unit, `unit_limit`) wired to the ten
identified sites: judge review batches, council arbitration, variant/type validations,
arc and batch folds, MQM judge passes (/3 to /10), contamination
probes, arcs of `run_translation`, waves of `retranslate_segments`. Fixes
revealed: uncommitted `llm_calls` logs, **SQLite deadlock** (commits at step
boundaries), over-signing of translations from a previous context (a single final line
per segment), sized connection pool (`db/engine.py`). **M4 stabilization**:
multi-arc works close each run on a **fixed point** - a full re-run no longer
re-translates anything (`test_run_translation_multi_arc_reaches_fixed_point`). The
dependencies (N-1->N continuity, repair rounds, final fold) remain
sequential **on purpose**.

**Resume harmonized (02/12)**: both paths share `resume_stabilization_order`
(all chapters in dependency order); Temporal gains an end-of-run fixed point
patched (`resume-harmonization-fixpoint`) that revalidates already-finished arcs, and the
pipeline translation skip replays the window hashes before declaring translations up to date.
A stable resume makes no LLM call.

**Impact measurements not yet produced**: latency per chapter /2 (R0+R2+R3), input
tokens 36 200 -> < 25 000 per chapter, risk channel coverage (> 0; stakes
windows >= 5 %), council share < 20 % of total output, model-switch counter
(section 6).

---

## 5. Multilingual - state and decisions

**Done**: `factory/languages.py` is the only place for language rules (profiles
`zh-s`, `zh-t`, `ja`, `fr`, `en` + `other` fallback, `normalize_language_code`,
dominant-script detection); politeness in free text (no closed enumeration);
naming **identity** outside zh (conditional pinyin/hepburn); typography per
profile (identity outside fr); residual and ratio bounds **per pair** (`RATIO_BOUNDS`,
fallback 0,5-3,0); ingestion: deterministic encoding (BOM -> strict UTF-8 ->
bounded charset-normalizer), "never 0 chapter" fallbacks (TXT **and** EPUB), local
language codes (`en_US` -> `en`), volumes (`volume_rules`); export: `DC:language`, `lang=`,
chapter/glossary labels per target language; **Japanese** extension (hepburn,
kana, reading review).

**Decisions**: no intermediate pivot; the export labels (`_CHAPTER_LABEL`,
`_GLOSSARY_LABEL` in `export/epub.py`) are an **export catalog**, not a language
rule - exemption decided to the rule "nothing hardcoded outside `languages.py`".

**Open**: non-Chinese E2E smoke (EN->FR then FR->EN); cost re-pilot per pair and
`RATIO_BOUNDS` calibration on ja->fr (R8); dedicated Arabic/Cyrillic transliterations
(R4); editorial formatting per profile (R5).

The coherence attestation of post-migration data `0004` on PostgreSQL (R1) is **closed,
not applicable** (operator decision of 02/12/2026): no real/production instance of the
product was ever deployed; to reopen only if such an instance came to exist.

---

## 6. LLM models, grouping and costs

**Retained configuration** (`models.yaml` **version 7** - version 6 + the second-chance role below): a single **writer**
(`NVIDIA-Nemotron-3.5-Lightning-30B-A3B-UD-Q4_K_XL`: scene, translation, repair,
council, extraction) and a dedicated small **judge without reasoning** -
**`lfm2.5-8b-a1b`** (family `lfm` != `nvidia`, invariant 5 held). Auxiliary roles:
`reviewer` (naming review, `judge` fallback), `summarizer` (folding, thinking
off), `chapter_rule_generator`. **General family** rule (the base family
appears in the derived name) + `family_conflicts` safeguards on `judge`/`translator`
**and** `reviewer`/`analyst`. Real prices per model (`pricing`), batch discount x0.5,
budget (`FACTORY_BUDGET_USD`, pause 90 %/stop 100 %, persistent operator state).

**Grouping options**: O1 contamination probes in two waves - **done** -
O2 bounded model affinity gate in fairness (`llm/affinity.py`, batch = 8, no
blocking at head of queue) - **done** - O3 per-model endpoint - **excluded** (reexamination
only if the other levers do not suffice) - O4 QA grouped by window batch -
**deferred** (after pilot measurement) - O5 rule recorded in `models.yaml` - **done** -
O6 two permanently resident weights - **config done**, GPU residence not applicable (no
LLM hosting in this project) -
O7 single writer - **done** ("scene role" variant not retained) - O8 dedicated small
judge - **done in principle**, calibration open.

**Hardware gates closed (not applicable)**: effective VRAM, keeping both weights + KV caches
and acceptance of the Nemotron template (`metadata.enable_thinking`, `effort_ladder` scale) do
not apply -- this project hosts no LLM, the models are called by API; these gates
are closed as such. **Remain open**: judge calibration; impact metric
"number of switches" (future code).

**Reasoning vocabulary - two dialects, one setting** (23/10): the
`thinking: false` switch was only sent in `metadata.enable_thinking`, convention of
local inference (vLLM/SGLang/llama.cpp). **OpenRouter ignores this field**: the
judge (historical: `qwen/qwen3.8-flash`, `default_enabled: true`, replaced since 02/12/2026, cf. section 6.2) kept its reasoning -
measured **122 reasoning tokens for 11 content tokens** per judge call,
i.e. an unbudgeted trace on the most solicited role of the pipeline. The OpenRouter
backend speaks the other dialect (`reasoning`: `enabled` + `effort`). The
gateway now emits **both** (a backend that ignores an unknown field loses
nothing): `thinking: false` is finally operative on both backends, measured at
**0 reasoning tokens** on the OpenRouter side, unchanged on the local side. Corollary
discovered along the way: some OpenRouter endpoints **require** reasoning
("Reasoning is mandatory", 400) - the gateway then relaxes the request rather than
failing the call (delivery degradation remembered per model).

**Alert not to lose**: changing the writer's model changes the role `spec`,
hence the idempotency keys -> **the whole translated corpus is invalidated and re-translated**.
Intended behavior (invariant 6) but to announce before the 20-chapter pilot.

**Second chance on flagged segments** (22/10, role `second_chance_translator`):
when the QA routing of a window would lead to `flagged` (confidence < threshold, > 3
minor defects, or `MAX_REPAIR_ATTEMPTS` exhausted), one - and only one - **guided**
re-translation attempt (judge + check issues, targeted mechanics of
`translation/repair.py`, never a free rewrite) is offered (execution
**deferred** and grouped at end of run, see below) with a dedicated
stronger model - **`unsloth/qwen3.8-27b`** (family `qwen` != `nvidia` writer !=
`lfm` judge; third-party candidates documented: `index-translate-35b-a3b-preview`) - then
**full re-QA** (two stages, reinforced passes if the window is "hard", same
rule as the normal flow). We keep the **best** candidate, never against the verdict
of the judge (`routing.is_better`: `accepted` > `flagged` > `repair`, at equal decision the
highest `routing.score()`, at strict equality status quo): if the second chance
improves nothing, the initial candidate is kept and the flag is published as before -
the flag remains a comparison datum (invariant 5) and the human review screen
remains the safety (two-step flow unchanged).

- **Deferred and grouped execution** (23/10): the eligible windows (gate open +
  flagged window) are collected during translation then processed at end of run
  (`_run_second_chance_phase`, after the windows and the seam, before the consistency
  audit) - a single **contiguous batch** of the dedicated model, no longer interleaved
  window by window with the translator (avoids model alternations, hot-swap).
  An **anti-overwrite guard** applies before any write of the phase: a
  segment is processed only if the final line published by the translation pass is
  still the current line, still `flagged`, without pending human draft -
  a human edit or proposal always wins. Accepted behavior: the
  translator now sees the **pre-second-chance** state of the previous chapter in
  N-1 continuity (before, the N-1 attempt was already applied).
- **Gate, never a default**: the configured role **and** `FACTORY_SECOND_CHANCE=1`
  (`settings.second_chance`, off by default) - objective: measurable A/B ablation
  before any default activation.
- **Constraints validated at load** (`load_models` -> `RoleConfigError`): model
  != translator model; != translator availability fallback (the fallback is an
  availability fallback, never a quality vote); family != judge family **and**
  != translator family (invariant 5 - self-preference bias). The same checks
  are **reported** by `family_conflicts` (warning regime) for in-memory configs -
  the dev/test override of the `.env` file remains tolerated.
- **Provenance** (invariant 9): each call is logged under the dedicated role in
  `llm_calls`; each attempt is a `translations` line (keys
  `second_chance_key` / `second_chance_row_key`, `attempt = max + 1` like human
  editing, previous lines kept) - the **discarded** attempt is kept
  `superseded`, never published, with its re-QA attached.
- **Counters**: `second_chance_used` (segments whose published text comes from the
  attempt), attempts (at most one per window) and role cost, visible in the
  job results (`orchestration/stages.py`), the bench (`evaluation/bench.py`)
  and `BookSummary` - for the pilot cost extrapolation.
- **Before adoption (ablation)**: replay the **judge calibration**
  (`POST /api/calibrate`) on outputs of the second-chance model (the windows
  saved change the distribution of scored candidates); then measure in A/B
  (`FACTORY_SECOND_CHANCE` 0/1): **rate of flagged resolved without human**, **cost per
  accepted segment**, **blind MQM score** (blind human review, identical
  grid - protocol section 8, contamination trap section 9).

### 6.1 Provider hardening (02/12/2026)

- **Cost**: `client.sdk_cost` prefers the cost reported by the provider (`usage.cost`, then
  `usage.cost_details`, then the SDK cached parameters), falls back on
  `litellm.completion_cost` with the original provider id, and returns `None` if the cost is
  unknown. An unknown cost leaves `llm_calls.cost_usd` at 0,0 and logs a single warning
  per run and per model: the USD budget becomes effective again for OpenRouter.
- **Responses**: `openai_responses` works with `mcp==2.2.0` pinned in
  `pyproject.toml`/`uv.lock` (litellm 1.106.3 imports `litellm.responses.mcp.*` on this path
  before `_skip_mcp_handler`); `uv lock --check` passes on 128 packages.
- **OpenRouter policy imposed** (operator decision of 02/12/2026): `llm_data_collection`
  is `deny` by default and `llm_zdr` is `true` by default. The body carries
  `provider.data_collection: "deny"` and `provider.zdr: true` only for the exact host
  `openrouter.ai` or `*.openrouter.ai`. Both settings disabled (`null` + `false`)
  send no `provider` block; no non-OpenRouter backend ever receives it.

### 6.2 Judge: deepseek (02/12/2026)

The `judge` role is `deepseek/deepseek-v4.1-flash-1017` (thinking off) since
02/12/2026. `qwen/qwen3.8-flash` is abandoned: 600-850 s latency per call and
repeated errors during the 02/12 campaigns make it unusable. The role
line in the DB (`pilot.db`) carries the backend `bk_8257aa914bdc`, `max_token:32768` and
`output:json_schema`; effective spec:
`bk_8257aa914bdc:deepseek/deepseek-v4.1-flash-1017|thinking:off|max_token:32768|output:json_schema`.
A smoke via the gateway returns analyzable JSON in ~10,9 s for 1,29e-05 USD.
D-M9 is satisfied: the translator is `z-ai/glm-5.3-flash`, deepseek is another
family (safeguard carried by the admin, not by the code). H8/V-9, the kappa
requalification and the second-chance A/B are measured with this judge; any earlier
measurement must name its judge. The D-J19 requalification (02/12/2026) measures kappa dev -0,066 /
test 0,138 (major bar) and kappa test 0,076 with ECE 0,715 (informative E.6 bar);
the capacity guard 0,30 is not crossed (**NOT ELIGIBLE**): verdicts under
human control. The proxy labels are treated as human reference (single
annotator, hence no inter-annotator kappa). Operational item **resolved on 02/12/2026**: the
root `.venv` had a truncated `litellm` package (`litellm.__file__` was `None`), repaired
by `uv sync` then `uv sync --reinstall-package litellm` (real file, version 1.106.3 via
`importlib.metadata`, `uv run translate-factory --help` exits 0, `pyproject.toml`/`uv.lock`
unchanged, 52 configuration tests green). Residual: other packages may have been
silently damaged, use `uv sync --reinstall` if another component misbehaves.

---

## 7. Output schemas and LLM context (`v5` prompts)

**Defaults handled**: F1 dead risk channel (prefixed segment IDs, `MAP_INPUT_VERSION=2`,
measured 3/3 scores kept) - F2 translation constraints absent from `repair.md`
(shared fragment `translate-constraints.md`) - F3 judge without style guide (guide +
work summary + series summary) - F4 aliases absent from the scene analysis -
F6 council one disagreement per call (-> batches of 15, thinking off) - F7 arc summary outside
`context_hash` (-> `arc_summary` + `work_summary` in the fingerprints) - F9 style guide
in Python repr (`CONTEXT_RENDER_VERSION` = 7 today, 2 at the time of the defect) - F10 guide injected into the scene
(-> `scene_prefix`, -1 370 tok, own `scene_hash`) - F11 judge window not bounded
(-> dynamic batching by context/output budgets, fixed mode 25 kept for
compatibility) - F12 no output cap (`max_token` per role) -
F13 incompatible `tools` transport (`output_mode: tool_call|json_schema|auto`, remembered
fallback, in the `spec`) - F15 silent false verdicts (de-duplication, cap 200,
refusal of truncated outputs `LlmTruncatedError` + repair).

**Judge dynamic windowing (26/10)**: splitting never changes the IR
paragraphs nor their IDs. Call batches are computed on the model's pinned limits,
the role's `max_token`, the fixed prompt, the source + candidate, the reasoning reserve
and quality bounds; 20 % margins and cautious defaults if the cards are silent.
Larger batches therefore remain possible without targeting maximum capacity. A
truncation divides all faulty batches of the sweep with new keys, without rereading
the successes already obtained; on a new invocation, these remain cached and
the typed errors prevent replaying a known parent, even after an older
cancellation. Adding `window_limits` does not break the idempotency of the old freeze
manifests. Translation remains at window = chapter: the analysis/translation fallback of a
technically too-large chapter is explicitly a separate workstream. The quality of
dynamic windowing must be validated in A/B against fixed 25 on the real corpus (MQM,
omissions, repairs, cost, latency) before tuning its bounds further. Switching
from the default to dynamic mode changes the judge keys: the initial re-judging of the windows
resumed after deployment is a cost announced before the pilot, and a run must not
mix old and new workers.

**Deliberately not fixed**: F5 global top-50 bible core (accepted) - F8 prefix
re-paid without cache (backend constraint: never simulate, monitor
`prompt_tokens_details`) - F14 `maxItems` ignored by the decoder (not applicable).

**Recommendations**: R0-R7, R9-R15 implemented (detail: F above); R8 (conditioning
the bible core on the window) = F5 accepted. Accepted implementation gaps: council
batches 15 + thinking off (R3 proposed 20-40 + reduced effort), output caps
above the measured sizes (R5).

**Current versions**: `prompts_version = "v5"` (v1-v4 frozen, each bump invalidates
the keys, invariant 6), `CONTEXT_RENDER_VERSION = 7`, `MAP_INPUT_VERSION = 2`,
`STYLE_INPUT_VERSION = 3` (addition of the series-inherited guide).

**Validation measurements to produce** (protocol of the source report section 10): latency/chapter
/2, input tokens < 25 000, risk channel > 0, council share < 20 %.

---

## 8. Webui - action parity

All business actions are controllable from the webui (inventory updated on
22/10, beyond the original parity report): asynchronous work import (TXT/EPUB upload,
`chapter_regex`, ingestion report), pipeline control (pause/resume/
hard stop/rerun, SSE, fine progress, advanced options), **full pipeline in one
click** (22/10: incremental chaining, stop at first error, "Stop and launch" on
active job), complete editable bible (5 families, versioned regime, optimistic
lock, invalidation), bilingual review (human editing, targeted re-translation),
audit/invalidation, export + confined downloads, evaluation (bench, calibration, tab
"Probes" delivered 02/12: `artifacts/probes` reports in read-only, writing protected
against silent overwrite - refusal by default of an existing report, explicit replacement
by `--force`, atomic write and unchanged path contract), provenance (call log, payloads, run manifests), budget
(badges, pause/resume/stop), series (relations, inheritance), archiving/purge, accounts and
sessions, system health, full contextual help ("simple words" mode, guide,
consequence dialogs), English interface + on-demand language addition by the model.

**UI/UX redesign (W9, 22/10)**: the webui was redesigned end to end (design
system with tokens, side-rail shell, per-work tabs, work sheet = unified pipeline
view where each stage carries its job and commands), **without loss of functionality**
(exhaustive inventory, moves listed). Decisions, diagnosis and screen by screen:
`docs/rapport-ui.md`. The screen descriptions of `docs/plan-webui.md` section 4 are
superseded by this report; milestones W1-W8 remain the functional reference.

**Out of UI, accepted** *(superseded on 25/10)*: the modification of the LLM config was
out of UI (`.env`/`models.yaml` source of truth) - the **LiteLLM migration**
(`docs/plan-migration-litellm.md`, D-M1) switched the config (backends, models,
roles, settings) **to the database**, edited by the admin part of the webui ("Models"
screen); fine monitoring of the Temporal worker
(deployment matter; `/api/system/health` covers the database by `SELECT 1`, Temporal
by a bounded health RPC and each configured LLM backend by an HTTP probe - any
response, including 401, proves reachability; distinct `ok`/`down`/`not_configured`
states, see D-W5).

---

## 9. Contradictions settled by this merge

| # | Contradiction | Arbitration |
|---|---|---|
| 1 | Judge model: `translategemma-4b` (20/10) vs `lfm2.5-8b-a1b` (21/10) | **`lfm2.5-8b-a1b`** (current state); the `models.yaml` comments mentioning "gemma"/"4B" were to be fixed - not applicable since the file was deleted (25/10, D-M29) |
| 2 | Test counters: 179 / 237 / 430 / 628 / 710 / 750 / 766 / 791 / 921 | Dated snapshots; **a single counter making reference: 964 (22/10)** |
| 3 | Prompt version: `v2` (multilingual) vs `v3` (sota) | **`v5`** (current); history v1->v5 = as many invalidations |
| 4 | `address_forms` announced in `prompts/v2/extract.json` | False: field in `v3`/`v4`/`v5` only - corrected |
| 5 | Step 5 "QA tests" checked and unchecked (multilingual) | **Done** (`test_cjk_residual_*`, `test_ratio_calibrated_*`, `test_tu_vous_*`) |
| 6 | `A4` bounds 0,4-4,0 vs `RATIO_BOUNDS` 0,5-3,0 | Bounds **recalibrated per pair** (`A4`), fallback 0,5-3,0 (`RATIO_BOUNDS`) |
| 7 | Audit: "only typography and politeness driven by profile" | False since 16/10 (residuals, ratios, naming, titles...) - generalization enacted |
| 8 | Stratification "segment-to-segment" (audit) vs "contiguous window" (bench) | **Contiguous window accepted** to preserve continuity (invariant 3) |
| 9 | `entity_id` "unchanged" (multilingual) vs compact hashing (C1.1) | Compact hashing **introduced by C1.1** (18/10), hence unchanged *since* - no contradiction |
| 10 | "Nothing hardcoded outside `languages.py`" vs EPUB labels | **Exemption decided**: export catalog, not a language rule |
| 11 | Webui parity: "gaps" table vs section 8 "W6 executed" | The table described the **before**; flattened here (section 8) |
| 12 | `models.yaml` `version: 4` (20/10) vs `5` (21/10) | **`version: 6`** (current) |
| 13 | Test counts of the audit report "179" presented as covering M2 | Cover only M0-M1; M2 added the same day - confusion lifted |

---

## 10. Consolidated open points

### A. Code

1. C3.1 source-anchored refine - 2. C3.2 style examples - 3. C3.3 literary
metrics + expiry threshold - 4. C3.4 fine end-of-arc enrichment of the sheets -
5. Triage QE (quality/effort cascade) - **taken up by `docs/plan.md` section 5/J9** (written decision
"integrate or discard"; C3.4 merged with D-9, the expiry of C3.3 with G-2) -
6. ~~B5 residual~~ **closed** by N3 (full-coverage review, collisions resolved) -
7. Quantitative validation measurements (section 4 and section 7) - 8. Model-switch
metric - 9. ~~Harmonization of the CLI resume (fixed point) vs Temporal~~ **closed** on
02/12 (shared plan, patched Temporal fixed point) -
10. Series outside MVP: cross-work drift audit, "series context" in the
prompts (`v5`), group view, inherited glossary export - 11. Minor doc/code
fixes: `models.yaml` comments ("gemma", "4B") - **closed**: file
deleted on 25/10 (D-M29), configuration only in the webui.

### B. Operator steps (outside code - a single place)

1. **Judge calibration**: annotated set >= 30 segments (target 200), blind, on a
   little-diffused **witness** work -> `factory calibrate` / `POST /api/calibrate` ->
   adjust `CONFIDENCE_THRESHOLD`.
2. **20-chapter cost pilot** (`bench --witness`, real prices) -> extrapolation to
   scale; **announce the full invalidation/re-translation** before (change of `spec`).
3. **Non-Chinese E2E smoke**: EN->FR then FR->EN.
4. **Cost re-pilot per pair** (R8) + `RATIO_BOUNDS` calibration on ja->fr.
5. **R1 attestation**: coherence of the existing data after migration `0004` on PostgreSQL --
   **closed, not applicable** (operator decision of 02/12/2026): no real/production instance
   of the product was ever deployed, so no PostgreSQL base carries historical data
   at level `0004`; to reopen only if such an instance came to exist.
6. **Backup**: `backup_db.sh`/`restore_db.sh` scripts delivered (dry-run, dump validation,
   non-empty base guard) and documented procedure; **restore exercise executed on
   02/12/2026** on a disposable PostgreSQL 16 instance (`postgres:16-alpine`, deleted afterwards):
   custom dump of 96 KB with masked password, identical restore in an empty target
   with identical core accounts and `alembic_version` = `0029`, refusal without `--force`, success with
   `--force`; accepted gap: `docker exec` shim because the `ai` host has no system
   `postgresql-client`.
7. **Hardware gates**: VRAM, residence of both weights + KV caches, Nemotron template --
   **not applicable and closed** (no LLM hosting in this project); only the switch
   metric remains a future code element.

### C. Continuous monitoring (to check at each milestone)

Stylistic drift on reviewed samples - ratio bounds per pair - transliterations
(R4) - editorial typography per profile (R5) - provider rate limits (RPM/TPM,
backoff, fallback) - **application rate limiter of calls per second per backend** (strict minimal
interval, global 1 call/s with nullable per-backend override, shared by the
gateways of a process; application retries cross the gate) - model pinned
in the manifest, alert on change during
run - pre-pass quality (residual collisions = 0) - accepted points not to reopen
without reason: F5 (global top-50 core), F8 (prefix cache = backend
constraint), F14 (not applicable), O3/O4 (deliberately deferred).

---

## 11. Merged sources (history)

| Document | Date | Content provided | Fate |
|---|---|---|---|
| `rapport-audit-sota.md` | 18/10 | gaps A-F vs SOTA, plan C1-C3, "do not touch it" | section 2, section 3 |
| `rapport-multilingue.md` | 16/10 | source->target generalization, politeness/naming/typography decisions | section 5 |
| `rapport-parallelisation-llm.md` | 20/10 | inventory of the loops, `fan_out`, M4 stabilization | section 4 |
| `rapport-parite-webui.md` | 18/10 | CLI<->webui parity, W6-W7 phasing | section 8 |
| `rapport-regroupement-modeles.md` | 20/10 | options O1-O8, affinity gate, writer/judge configuration | section 6 |
| `rapport-schemas-et-contexte-llm.md` | 21/10 | defects F1-F15, recommendations R0-R15, N1-N4, measurements | section 7 |
| `CHECKLIST-sota.md` | 18/10 | C1-C3 tracking + minor fixes | `CHECKLIST.md` |
| `CHECKLIST-multilingue.md` | 16/10 | steps 1-7 + ja extension + risks R1-R8 | `CHECKLIST.md` |
| `CHECKLIST.md` (journal) | 15-22/10 | milestones M0-M7, W1-W8, series, incidents | `CHECKLIST.md` |
| `STATUS_M1/M2/M3.md` | 15/10 | resume notes per milestone | absorbed |
| `STATUS_AUDIT.md` | 18/10 | SOTA audit resume note | absorbed |
| `STATUS_multilingue.md` | 16/10 | multilingual resume note | absorbed |

Source reports and checklists **deleted** after the merge (22/10); the code and doc
references now point to this file. Remain unchanged (design documents, not merged):
`architecture.md`, `implementation-plan.md`, `plan-webui.md`,
`plan-ingestion-txt.md`, `deployment.md`.
