# Consolidated plan - SOTA translation pipeline, any language pair

**Date**: 27/10/2026 - **Status**: **single plan in force** for all remaining work
on quality, naming, validation and evaluation. Status tracking: `docs/CHECKLIST.md`
(the project's only checklist).

**This document replaces** `plan-qualite-pipeline.md`, `plan-validation-hypotheses.md` and
`plan-nommage-entites.md` (deleted on 27/10 after merge; naming is delivered,
only its decisions and its evaluation protocol survive here), as well as the list
"advanced SOTA C3" from `rapport.md`. It integrates the resolutions of the consistency audit of
27/10 (section 2). The invariants of `AGENTS.md` take precedence over everything that follows: in case of conflict,
the invariant prevails and the conflict is reported.

**Scope reminder**: the pipeline translates from **any language to any language**
(`factory/languages.py` = per-profile extension point). No correction codes a rule
per language pair; zh->fr remains the reference case and the non-regression test.

---

## 0. Where we stand (27/10/2026)

| Block | Status | Detail |
|---|---|---|
| Foundation (ingestion, pre-pass, translation, QA, export, orchestration, web UI, series, LiteLLM layer) | **Delivered** | `CHECKLIST.md` sections 1-8 |
| Entity naming (`N1`-`N11`) | **Delivered** | decisions section 4.2; annotated zh->fr set delivered 02/12; ablations (a)-(d) measured on 02/12/2026 (section 7); D-N11 (05/12) closes the namer scope caveat |
| Batch A (corrections of corrections) | **Delivered** | `A-1`...`A-8`; second chance margin measured on 02/12/2026 (A/B 23 windows: 0,05 unreachable, gross gain not significant) |
| Batch B (SOTA QA) | **Delivered** | `B-1`...`B-9` (B-6/B-7/B-8/B-9 closed 30/10); routing constants migrated into `Settings` (01/12); remaining: writing the dated sets by `B-8` |
| Batches C, D (D-9 included), E, F, G | **Delivered** | section 5: J5 04/11, J6 05/11, D-9 05/11, J7 05/11, J8 06/11 |
| Hypothesis validation | `V-1`...`V-8`, `V-8a`, `V-11`, `V-14`, `V-15` delivered; `V-13`: Latin corpus closed 02/12, combined measurement 08/12 (`2cb05c8`, `7638ed4`) and conditional promotion of `target_language_id` | `V-10a` (CLI `probe`) delivered 01/12; `V-10b` ("Probes" tab) delivered 02/12; `V-9`: instrument delivered 02/12, real LLM measurement in a separate campaign; `V-12` decided 02/12 (paragraph aligner adopted for evaluation, see `docs/decisions/2026-12-02-v12-aligner-decision.md`) |
| **Measurement on real data** | **Pilot + annotated set done** | pilot 20 chapters (3 chains), annotated zh->fr set (39 dev / 61 test), Stage 1: done; remaining: human review of the set; contamination
           witness available and probed on 02/12 (`wwitness`, 5 probes, reconstruction 0 %, drop +0,10) |

**Guiding finding**: the delivered code has outpaced measurement. The quality plan stated "batch B
makes quality measurable, to be delivered before adjusting prompts"; yet calibration (`B-8`)
depends on an annotated set that does not exist, and the "0" state of the ablations is recoverable only through
git. The roadmap (section 5) therefore puts **measurement before the rest**.

### 0.1 Hardening delivered (01/12/2026)

- `qa_results.checks`: single canonical encoding (shared decoder `db/qa_payload.py`, native
  JSON writing) - no more double encoding.
- QA routing constants in `Settings`: MQM weights 25/5/1/0, failure 10,0, confidence 0,6,
  minor 3.
- Model drift guard at stage boundaries (`ModelDriftGuard`): `warning` only,
  `jobs.result.model_drift`, deduplication, fail-open.
- `probe` CLI (ten probes) and uniform JSON reports `artifacts/probes/<work>/<date>.json`
  (V-10a).
- Typography goldens per profile (`fr`, `en`, `other`).
- Aligned configuration path inventory (`deployment.md`, `implementation-plan.md`,
  `plan-ingestion-txt.md`).

### 0.2 Batches merged at `537771a` (02/12/2026)

- **V-9 (instrument)**: `judge_length_bias` probe (canonical name with underscore), deterministic stub
  transport `biased` / `neutral`, subcommand `probe judge-length-bias` (`--stub`,
  `--threshold`, `--max-items`). The real-LLM measurement remains a separate campaign (H8).
- **V-13 (Latin corpus)**: fixture `tests/fixtures/v13-latin-copy-corpus.jsonl` (copy
  0/25/50/100 %), test that source copy detects 100 % and passes 0 %, bench fix
  (`target_script` false negative counted only if the source script is outside the families of the target
  script) and additive detail `copy_similarity`. Promotion decision pending measurement.
- **Budget guard**: opt-in setting `budget_token_cap` (`int | null`, disabled by default,
  order 11), non-retryable `BudgetExceeded` naming the cap, single warning per run
  when `budget_usd` is armed but a role uses a model without a catalog cost.
- **Repair neighborhood**: the attempt keys for repair / second chance / `scene_risk`
  include a stable fingerprint of the rendered neighboring translations (hashes only, never the
  raw text); `scene_risk` uses a snapshot before mutation. Assumed re-key of existing
  attempts, documented below (invariant 6).
- **PostgreSQL**: verification already recorded by the previous docs batch (PG suite 1815/0,
  migrations 0001->0029, restore); not duplicated here.

### 0.3 Batches merged at `16f5b11` (02/12/2026)

- **systemd backup**: `deploy/factory-backup.service` + `deploy/factory-backup.timer`,
  daily run at 03:17 UTC, `EnvironmentFile=/etc/factory/backup.env`,
  `User=factory`, destination `0700`, installation documented in `deploy/README.md`.
  Units delivered, not installed on a host.
- **Budget guard (bound)**: deduplication of the warning for models without a catalog cost
  bounded to 1024 recent runs (FIFO); functional behavior unchanged.

### 0.4 Batches merged at `669d7dc` (03/12/2026)

Reference state: HEAD `669d7dc` (merge of `eval/judge-second-rater-kimi` into
`litellm`), deployed image `translation-factory:litellm-669d7dc` (id `63bc2ba89de1`).
Verification: full suite **2055 passed, 2 skipped**; clean `ruff` and `mypy`
(**181 files**); web UI `npm test` **12 files / 54 tests** and `npm run build` OK.
None of these batches modifies `RATIO_BOUNDS` (the pair bounds remain
unchanged), the judge grid, the prompts or the invariants; J9/R1 remain open.

- **Candidate corpora**: XLSum and `laion/Project-Gutenberg` recorded as possible
  starting points (section 7, appendix A), without adoption or measurement.
- **Three-level ratio** (`check_ratio`): `RATIO_BOUNDS` **unchanged**; pairs not
  calibrated get generic script-family defaults (`default`, `warning`), never
  blocking; online bounds `median*0.4..median*3.0` from
  `RATIO_ONLINE_MIN_SAMPLES = 30` measured segments, widened to the family bounds;
  `ja->fr` with no special case and non-blocking; provenance `state`/`samples`/`median`/
  `bounds`/`source_family` (no raw text).
- **LLM debug payloads**: `llm_debug_payloads` disabled by default, migration
  **0031** (five `llm_calls` columns), capture at the common transport, sanitization,
  1 MiB cap.
- **Live HUD and request viewer**: `/api/live` (LLM and job counters, lists capped
  at 50), read-only detail `GET /api/live/llm/{call_id}`.
- **Operations Analytics**: page and read-only `GET /api/analytics` (all-time
  volumes, `days` window, optional `work_id`, SQL aggregates, no LLM or migration).
- **Job ETA** and **stage progress detail** (`overall`/`task`, monotonic audit,
  `qa`).
- **Per-work name translation policy (D-N10)**: migration **0032**,
  categories and values `auto`/`translate`/`keep`/`meaningful`, series inheritance copied
  only if the child is `NULL`/`auto`.
- **Last admin guard**, **stage prerequisite warning** (council only,
  `btn.rerun_current`), **vocabulary/relations UI** (line break in ENTITY/TYPE/
  DECISION, relation type always visible), **F1/F2/F4 concurrency** (sequenced
  seams, `window_limits` not mutated, monotonic progress) and **idempotent SQLite dev
  patches 0031/0032**.
- **Still open** (none is closed by these batches): judge panel / J9 / human
  review (mandatory adjudication), second annotator and inter-annotator kappa,
  optional non-blocking `ja->fr` corpus, installation of the systemd units,
  J10/J11/J12 non-MVP gates, R1 **NOT APPLICABLE**
  (post-migration consistency attestation `0004`, see section 5; see the
  `J9/R1` label reconciliation note in `docs/CHECKLIST.md` section 10). The cleanup
  of orphan `.kilo/worktrees` directories was done on 08/12, and the series corpus is
  complete (20 chapters) on the same date (`docs/CHECKLIST.md` section 21).

---

## 1. Principles

1. **A hypothesis is settled only by data** (section 6); "to be measured" is never
   replaced by intuition. A probe without data returns `skipped`, never `ok`.
2. **Thresholds follow the doctrine in section 2.1** (pre-registered, calibrated on a dev set, evaluated on
   a test set, versioned).
3. **A check only causes text to be rewritten if it is objective or calibrated** (section 2.2).
4. **Any silent degradation becomes visible** in the job summary (D-Q9, invariant 9).
5. **Re-translation is an operator decision**: a change of rendering or hash marks
   `stale` with an exact `impact_preview`, never re-translates automatically (section 2.3).
6. **No batch optimized blindly**: each batch is followed by an ablation (section 7) or, failing that,
   declared "not measured" in the CHECKLIST.

---

## 2. Cross-cutting doctrines (resolutions of the 27/10 audit)

### 2.1 Thresholds: pre-registration, dev/test, versioning  *(R-2, R-7)*

The old statement "thresholds not revisable after measurement" contradicted calibration `B-8`. Single
rule:

- **Pre-registered starting values** (table section 6.3): fixed *before* any measurement, dated.
  They apply as long as no calibration has been validated.
- **Calibration** on an annotated **dev** set. **Evaluation** of the retained value on a **disjoint test**
  set. Never any adjustment on the test set. A threshold can be "revised after
  measurement" only through this path, never by looking at the results of an ablation.
- **Sizes**: diagnostic floor = `MIN_ANNOTATED = 30` per pair (kappa, qualitative
  reading); **calibration = 30 dev + 30 test minimum per pair** (target 200). With less,
  we do not adjust: we report.
- **Versioning**: a `ThresholdSet` (identifier, fixing date, fingerprint) groups MQM
  weights, `MQM_FAIL_THRESHOLD`, confidence threshold, `generic_*` thresholds, `second_chance_min_gain`,
  probe thresholds. Its identifier is **timestamped on each `qa_results`** (nullable column, next
  to `score_version`); **changing a threshold changes the comparison key** - never a delta
  between two sets. **Established in J2 (29/10/2026)**: `qa/thresholds.py` builds the set from its
  single sources (constants `qa/routing.py` + `Settings`, fixing date
  `Settings.thresholds_fixed_at`, pre-registered on 27/10/2026); the identifier
  `ts-AAAA-MM-JJ-<fingerprint>` stamps `qa_results.threshold_set` (migration `0022`).
- **A single home**: today three regimes coexist (constants of `qa/routing.py`
  carried over by hand, `Settings` settings in the database editable by the admin, requirement "`Settings` with
  date"). Target: the values live in `Settings` (typed schema, labels), the `ThresholdSet`
  is its published snapshot; `routing.py` reads this set. J2 state: the snapshot already reads each
  value from its single source (the fingerprint cannot diverge from the executed values); the
  routing constants are migrated into `Settings` (01/12); remaining is writing the dated sets by
  `B-8` (calibration).

### 2.2 Graduation of deterministic checks  *(R-3)*

A check triggers a **repair** (`blocking`) only if it is:
- **objective** - its verdict depends on no adjustable threshold or model (alignment,
  markup, source-script residue, encoding/mojibake, output script mostly wrong); or
- **calibrated** - its probe (section 6) produced a verdict with data and within the threshold.

Any **heuristic check with an uncalibrated threshold** starts as `warning` (comparison data,
invariant 5): `ratio`, `omission`, `loops`, `tu_vous`, `meta_text`, `balanced_delimiters`,
`ngram_repetition`, and - **reclassified as `warning` on 29/10/2026 until `V-13`** -
`copy_of_source` (90 % similarity) and `target_language_id` (lingua): their false-positive
rate was measured by no probe. Since then, `copy_of_source` was promoted to `blocking` on
30/10 after a `V-13` `ok` verdict on 20 zh<->en chapters (0 FP / 0 FN); `target_script`
remains `blocking` and `target_language_id` was promoted to `blocking` **conditionally** on
08/12 (`7638ed4`): it blocks only when active (`generic_lingua_enabled=true`,
`lingua` installed, supported language), otherwise remains an inert `warning`, and is disabled by
default. Combined measurement: `target_script` 0 FP on 1010 negatives and 0 FN on 934
fabricated positives; `target_language_id` 1 FP on 1010 negatives and 0 FN on 935 fabricated positives
(`2cb05c8`, `docs/decisions/2026-12-08-target-language-id-blocking.md`). The
historical zh->fr checks (`numbers`, `names`, `cjk_residual`, `dialogue_punctuation`)
remain `blocking` by non-regression. Promotion of a `warning` to `blocking` check:
probe `ok` verdict on real data, recorded in the CHECKLIST. Since 02/12, the
V-13 Latin->Latin corpus is closed (copy 0/25/50/100 %, detection 100 % and 0 % without
alert).

### 2.3 Rendering versions and invalidation  *(R-1, R-6)*

- `CONTEXT_RENDER_VERSION` is at **7** (campaigns 1 and 2 cumulative, then the hourly convention of
  06/12: format block always injected to the translator, without `scene_prefix` or judge). The
  value 4 corresponded to
  campaign 1: alias/core/summaries hash, anti-spoiler, segment type,
  typos; **J5**: bounded fact card + `statut`/`camp` facets, style guide with neutral
  labels; value 6 added the voice/tense scene prefix (F-4). The "single rise" text
  is abandoned: batches C (gender, directed
  matrix),
  D (neutral rendering, prefix budget, arc-end state) and F ("untranslated source" label)
  **change the rendering** and raised the version. Doctrine: **rises are cumulative and
  announced; re-translation is grouped by the operator** at the end of a batch campaign
  (campaign 1 = J5+J6, campaign 2 = J7). As long as no corpus is translated at scale, a
  rise costs nothing.
- **Editing a prompt in `prompts/v5/`**: the content fingerprint (`prompt_fingerprint`) enters
  the call **and** line keys of each file-prompt stage; a re-run replays
  exactly the affected stage (invariant 6). Already-published translations are **not**
  marked `stale` (the `context_hash` remains the freshness anchor: source, bible, window,
  model); re-translation falls under the "voluntary invalidation" procedure. The review
  screen must flag "produced by an earlier version of the prompt" (to be addressed in J4).
  `rapport.md` (settled 6) is aligned with this semantics.
- A **new version label** (`v6`...) remains the path for a deliberately broad
  invalidation. Code prompts (review, style, summaries) remain versioned by `prompt_version`.
- Any rise is preceded by an exact `impact_preview` (same mechanism as `bible/edit.py`).

### 2.4 Ordering dependencies

- **Extraction schema changes** (C-1, D-2, D-4, D-6) force a replay of the pre-pass
  (high cost): they are **grouped into a single milestone** (J5, "pre-pass v2").
- **Class P tests precede** the batches they guide; **probes are versioned with
  the code they measure** (the `variant_cap` probe changes with D-3, `hard_window_rate` with
  F-9).
- No judge data is produced at scale before `V-8a` (per-pass votes are not
  persisted today: unrecoverable afterwards).

### 2.5 Known assumed gaps

- **Localized stylistic drift and T/V**: the audit -> re-translation loop is closed
  (G-1, 06/11) for `blocking` gaps carried by a segment; stylistic drift
  (G-2, 06/11), date-based and per-segment T/V (G-3, 06/11) and strict selection
  `blocking`/`warning` (G-4, 06/11: single severity point, unknown type = `warning`) are
  delivered. J8 is complete.
- **Self-preference**: judge, confirmation and second chance remain from a different family than the
  translator; guardrail carried by the admin (D-M9), never verified by the code.
- The **`B-4` confirmation is done by the same model** that flagged the defect, with
  "sincere doubt -> confirms": its precision is a hypothesis to be measured (H15, `B-8`).

---

## 3. Audit findings registry (status)

Audit of the whole pipeline excluding naming (four parts, key findings re-checked in
code). Legend: [x] delivered - [~] partial - [ ] to do.

### 3.1 Major defects

| # | Defect | Batch | Status |
|---|---|---|---|
| Q1 | No grammatical gender / pronoun / honorific in extraction, bible, rendering, hash | C | [x] (C-1..C-6, J5/J6: gender, pronouns, honorifics, rendering and hash) |
| Q2 | Read-only consistency audit: nothing re-translates (invariant 8 not closed) | G-1 | [x] (06/11: bounded loop, targeted invalidation, persisted rounds) |
| Q3 | Judge prompt almost non-existent, ad hoc score | B-1, B-2 | [x] (calibration B-8 [ ]) |
| Q4 | Verdict carried by the whole chapter | B-3 | [x] |
| Q5 | Critical defect seen by a minority of passes removed | B-4 | [x] |
| Q6 | No detection of copied source / output language | B-5 | [x] (V-13: zh<->en and Latin corpora closed; promotion of `target_language_id` pending measurement) |
| Q7 | Truncated output without fallback; alignment not validated | A-3, F-7 | [x] (A-3 [x]; F-7 [x] 04/11) |
| Q8 | Typography: only `fr`, dependent on the model output | E-1, E-2 | [x] (E-1/E-2: deterministic typography per profile; fr/en/other goldens 01/12) |
| Q9 | `context_hash` does not cover aliases | A-1 | [x] |
| Q10 | Incomplete anti-spoiler | D-1, D-4 | [x] (D-4 + D-1: dated `alias_of` link consumed in rendering and index, J6) |

Operation: `core_limit` wired (A-2 [x]) - last batch seam (A-4 [x]) - chapter/work titles
never translated (E-4 [x]).

### 3.2 Translation

| # | Finding | Batch | Status |
|---|---|---|---|
| T1 | Thin `translate*.md` prompts (dialogues, onomatopoeia, idioms, poetry, titles...) | F-1 | [x] (05/11: rule blocks per profile) |
| T2 | No instruction on the "scene analysis" block | F-2 | [x] (05/11 evening: `intent` + per-speaker politeness instructions) |
| T3 | Segment type absent from the window | F-3 | [x] |
| T4 | The analyst does not receive the style guide | F-4 | [x] (05/11 evening: voice/tense excerpt in the scene prefix) |
| T5 | Impoverished repair (no style, scene, continuity, neighborhood) | F-5 | [x] (06/11: scene + neighborhood +/-2 + reformulate goal) |
| T6 | Defect without `segment_ids` -> repair of the whole window | F-6 | [x] (06/11: likely loci or warning) |
| T7 | Continuity at arc start: verbatim = unlabeled source text | F-8 | [x] (06/11: omission on first pass) |
| T8 | Second chance: published status, margin, `reasoning_effort` | A-6 | OK (margin measured 02/12: 0,05 not reached on 23 windows; gross gain +0,0097, 95% CI -0,0113..+0,0292) |
| T9 | `is_hard_window`: one segment escalates the whole chapter; POEM/SYSTEM heuristics specific to zh | F-9 | [x] (06/11: proportional escalation `hard_window_steps`, `HARD_WINDOW_SHARE` = 0,2; poetry typing carried by `SegmentRules`, see CHECKLIST F-9 parts 1 and 3) |
| T10 | zh->fr hardcoded in the generic path (T/V, politeness, `chengyu`) | F-10 | [x] (06/11; typos A-7 [x]) |
| T11 | Temperature 0,2 hardcoded | F-9 | [x] (06/11: `RoleConfig.temperature` + `llm_roles.temperature`, migration `0027`, `translator`/`second_chance_translator` defaults = 0,2, see CHECKLIST F-9 part 4) |

### 3.3 QA

| # | Finding | Batch | Status |
|---|---|---|---|
| A1 | Judge prompt without definitions/examples/scale | B-1 | [x] |
| A2 | Non-MQM score, without normalization | B-2 | [x] |
| A3 | Verdict per window | B-3 | [x] |
| A4 | Aggregation with severity in the key, no critical floor | B-4 | [x] |
| A5 | Source copy / output language; "residue" priming on the 12th pass | B-5, B-4 | [x] |
| A6 | Checks stop at the first defect | B-6 | [x] (29/10: exhaustive collection per check) |
| A7 | `check_ratio` bounded by the pair (`RATIO_BOUNDS`) only | B-9 | [x] (30/10: bounds per script family + robust median bound; **03/12 three-level policy**: (1) calibrated pair (`RATIO_BOUNDS` present): bounds per type, state `pair`; (2) uncalibrated pair: generic defaults of the **source script family** (`LanguageProfile.ratio_bounds`), state `default` explicitly uncalibrated, `warning` only, no pair corpus required; (3) beyond `RATIO_ONLINE_MIN_SAMPLES` = 30 **measured** segments (source length floor), **online** bounds `median*0.4..median*3.0` widened to the family bounds, state `online` with provenance (`samples`, `median`, `bounds`, `source_family`). `ja->fr` is an uncalibrated pair, never a functional block. Historical measurements kept: zh->fr 0/990 and 1/143 (0,7 %), re-measured 0/20 FP zh->en) |
| A8 | `check_numbers`: ASCII `\d+`, substring | B-9 | [x] (30/10: boundaries `(?<!\d)…(?!\d)`, grouping separators per profile, structured Chinese numerals via `chinese_to_int` (unit 十/百/千/万, lexicalized stoplist), "in letters" table + composition ("trois cents" = 3x100) fr/en, canonical roman numerals in target) |
| A9 | `check_dialogue_punctuation`: only `"` / `«` | B-9 (depends on E-1) | [x] (30/10: `TypographyProfile.dialogue_quotes` of the **target** - `fr` « " ” », `none` historical coverage; target without profile = inert; other languages with E-1) |
| A10 | `check_tu_vous`: whole window, `ton`, undated rules | B-9 | [x] |
| A11 | The judge receives neither arc, nor continuity, nor scene | B-7 | [x] (29/10: arc, continuity, compact scene at the head of messages, per batch; `JUDGE_MESSAGE_VERSION = 2` in `judge_key`; `prompts/v5/judge.md` already contains its "Input" line: guide, summaries, arc, entities) |
| A12 | Ungraduated routing; confidence 0,6 not calibrated | B-6, B-8 | [x] (graduation + re-judge B-6 [x]; calibration B-8 delivered 30/10: sweep of the 4 deciders dev/test, confidence threshold 0,75 dev / kappa test 0,302, **capacity guard rejects the current judge for zh->fr** (kappa < 0,6); manual application of the values pending - operational rule unchanged) |
| A13 | Missing checks (delimiters, meta-text, mojibake, n-grams) | B-5 | [x] |

### 3.4 Pre-pass, bible, context

| # | Finding | Batch | Status |
|---|---|---|---|
| P1 | No gender/pronoun/honorific/self-designation | C | [x] *(04/11 data C-1/C-2, 05/11 rendering C-3/C-4/C-5/C-6)* |
| P2 | Alias index = raw substring; `_compact` removes spaces and apostrophes | D-2 | [x] *(04/11: word boundaries per script, conservative Latin `_compact`)* |
| P3 | No continuous enrichment (invariant 2) | D-9 | [x] (05/11: entity delta between arc batches) |
| P4 | Anti-spoiler: aliases/decisions/entities | D-1, D-4 | [x] *(04/11 D-4, 05/11: `alias_of` link consumed at its date)* |
| P5 | Silent cap of 100 merges | D-3 (summary A-8 [x]) | [x] *(04/11: full-coverage batches, remainder counted)* |
| P6 | Merges/types validated without context | D-3 | [x] *(04/11: `segment_id` excerpts + relations/facts in messages)* |
| P7 | Homonyms and evolving titles merge | D-4 | [x] *(04/11: `disambiguator` + `split` validation)* |
| P8 | Date-based cards without cap or contradiction | D-5 | [x] *(04/11: cap + fold + `supersedes`)* |
| P9 | Symmetric address matrix; only T/V | C-3 | [x] *(05/11: directed `A -> B`, level `familier/neutre/respectueux/honorifique`)* |
| P10 | zh-oriented style guide, without source excerpts | D-6 | [x] *(04/11: neutral rendering, stratified excerpts, `address_and_names`)* |
| P11 | Summaries: caps, truncation by the end, no arc-end state | D-7 | [x] *(05/11: truncation by the head, derived arc-end state, proportional cap, measured fallback)* |
| P12 | `core_limit` inoperative; poorly ordered core; no prefix budget | A-2 [x], D-8 | [x] *(05/11: composite criterion + protagonist role, prefix budget with visible degradation)* |
| P13 | Extraction hygiene (`extract.md` "v3", docstring, `zh`) | A-7 | [x] |

### 3.5 Downstream

| # | Finding | Batch | Status |
|---|---|---|---|
| V1 | Read-only audit | G-1 | [x] (06/11: closed audit, bounded targeted re-translation) |
| V2 | No style/tone/continuity/drift audit | G-2 | [x] (06/11: deterministic stylometry + sampled LLM audit at arc boundaries) |
| V3 | Titles never translated; export labels in French | E-4 | [x] (`title` segments translated; export labels per profile) |
| V4 | Temporal seam skipped for the last batch | A-4 | [x] |
| V5 | `context_hash`: aliases, summary texts; duplicated `_prev_summary` | A-1 | [x] |
| V6 | Typography: hardcoded dispatch, no normalization before `: ; ! ?` | E-1/E-2 | [x] (E-1/E-2: `export/typography.py` per profile, normalization before `: ; ! ?`, fr/en/other goldens, see CHECKLIST V-2 and section 15) |
| V7 | Second chance: see T8 | A-6 | [x] |
| V8 | Budget: seams not counted; `BudgetExceeded` retried | A-5 | [x] |
| V9 | Author notes not persisted | E-5 | [x] (04/11: table + web UI + "Notes section" export) |
| V10 | Missing profiles (`ko`, `ru`, `de`, `es`, `it`, `pt` to `other`) | E-6 | [x] (04/11: declarative profiles) |
| V11 | EPUB: flat TOC, poor JSONL; tie-break `(attempt, id)` | E-7 (tie-break A-7 [x]) | [x] (08/12: hierarchical TOC, stable anchors, JSONL `export-jsonl/v1`, byte-stable EPUB - `2f7b614`, `docs/export-format.md`) |
| V12 | **Translator/editor credits ingested as narrative** (measured 20/20 chapters on `example/`) | E-5b | [x] **04/11** (`en`/`fr` rule + structural fallback, `chapter_author_notes` trace, V-14) |
| V13 | No inter-version aligner | V-11 [x]; V-12 decided 02/12 (aligner adopted for evaluation) | [~] (08/12: read-only `alignment-coverage` probe delivered - `ee0e409`; pipeline wiring blocked by product decision, `docs/decisions/2026-12-08-v13-aligner-production.md`) |

---

## 4. Settled decisions (authoritative)

### 4.1 Quality (D-Q1...D-Q10)

- **D-Q1** Grammatical gender and person markers (pronoun, honorific, self-designation) =
  **structured, versioned and hashed** data of the bible, extracted by the pre-pass,
  injected into the entity line, checked by QA when the target has gender; driven by
  profile flags (target `has_grammatical_gender`, source `gendered_source`), never per pair.
- **D-Q2** Close the audit loop: audit -> segments in gap -> targeted re-translation -> re-audit,
  **bounded** (`audit_max_rounds`, stop if gaps no longer decrease). Since G-1 (06/11), the audit
  is no longer read-only: the audit service (`audit/closed_loop.py`) carries the targeted
  correction, triggered by the local stage and by the end-of-run Temporal activity; the rounds are
  persisted (`audit_findings`).
- **D-Q3** The judge follows an **explicit MQM protocol** (versioned prompt, `quote`, confidence
  scale), a **score normalized by source volume**, a **per-segment verdict**, a
  **lossless aggregation** for `critical`/`major`.
- **D-Q4** Deterministic QA **graduates** (section 2.2), **collects all** faulty segments and gains
  checks independent of the pair (source copy, output script/language, meta-text).
- **D-Q5** Typography = **declarative `TypographyProfile`** (`fr` completed, other profiles in E),
  idempotency tested **per profile**. **Explicit split** (E-2): a rule is carried either
  by the deterministic post-processing (pure function of the text), or by the profile/bible
  (work convention), or by the LLM (requires meaning) - the latter **never alone**: a deterministic
  check makes it visible. A specified and tested behavior is never reclassified as a bug
  without an explicit decision.
- **D-Q6** **Date-faithful** context: aliases, decisions, entities rendered from their
  chapter; `context_hash` covers **everything the prompt renders**.
- **D-Q7** The **title** (chapter, work) is a `title`-type segment: translated, judged, hashed,
  exported; no export label hardcoded in French.
- **D-Q8** Translation/repair/scene prompts enriched with blocks **parameterized per profile**;
  repair receives the **same context** as translation.
- **D-Q9** Any silent degradation becomes visible in the job summary.
- **D-Q10** No correction bypasses an invariant.

### 4.2 Entity naming (D-N1...D-N11) - delivered

- **D-N1** A decision is written only if it has been settled: the "identity" fallback is
  never persisted; without a deterministic rule the entity is **undecided** (`(non decide)`).
- **D-N2** Three levels: *mechanical* (transliteration by source profile, indicative form,
  never a decision), *editorial* (`namer` role, in batches, contextual), *control* (cross
  review + council, risk-based routing).
- **D-N3** The `namer` proposes and justifies; it never detects entities at runtime
  (Aho-Corasick) and sees only stable IDs and excerpts referenced by segment ID.
- **D-N4** No per-pair table in the code: the principles live in `prompts/v5/namer.md`
  parameterized by languages; the profiles carry only mechanical transliteration.
- **D-N5** `keep` = **traced choice** (strategy, justification, confidence, author); the
  fallback justification is never presented to the reviewer (anti-acquiescence).
- **D-N6** **Full-coverage** review and `needs_council` risk routing: disagreement with
  proposed form, `keep` not confirmed on common type {faction, technique, item, titre, lieu},
  confidence < `naming_confidence_threshold`, collision, composite entity inconsistency (pattern v).
- **D-N7** Composites detected mechanically (`prepass/composition.py`, alias table,
  source profile boundaries), flagged, never rewritten automatically.
- **D-N8** Full provenance; `human` and `inherited` **never re-settled**; migration
  `rename-entities` append-only with impact preview and targeted invalidation.
- **D-N9** **Optional** `namer` role, `analyst` fallback. `prompts_version` = `v5`.
- **D-N10** Name translation policy, per work and **before the pre-pass**: three
  independent categories (`characters`, `organizations`, `places`) valued `auto`
  (default, historical behavior), `translate`, `keep` (explicit and traced
  retention, D-N5) or `meaningful` (translate only if the name carries meaning). It
  enters the name's context (explicit block + per-entity value) and its
  idempotency key, as well as the pre-pass manifest: a change replays
  the **still-undecided** entities, never the persisted decisions (invariant 2;
  explicit renaming remains the only revision path). In a series, the parent's
  policy is copied if the child has no local choice (`NULL`/`auto`), with
  `translation_policy_origin`; a local choice is never overwritten. Invalidation:
  no immediate re-translation is triggered by writing the policy -
  the next pre-pass decides, the bible and the translation context change only
  after new decisions.
- **D-N11 (05/12/2026) - mechanical transliteration is a candidate, never a
  decision**: the 02/12/2026 ablation (17,3 % processing accuracy for
  the mechanics alone versus 97,1 % with the `namer`, section 7 J1) shows that the editorial
  decision carries the gain. The normal pre-pass therefore no longer persists any
  mechanical decision: pinyin/Hepburn produce a **bounded list of candidates**
  (default form first, order and spacing variants), never an
  authoritative form. The `namer` settles **all** still-undecided entities
  (an entity it omits remains explicitly undecided), including those that have
  a candidate; a transliteration must **reuse a
  candidate** (outside the list, it is brought back to the default candidate, counter
  `transliteration_normalized` and visible log). The **per-work naming policy
  is binding**: `keep` is forced deterministically (traced choice, D-N5),
  `translate` is routed to the council by the review, `meaningful` is carried by the
  `namer` prompt and `auto` constrains nothing. The only path that still persists
  a mechanical decision is the **visible degraded fallback** when `prompts/{version}/namer.md`
  is absent (explicit job summary). Already-persisted decisions (human,
  inherited, previous batches) are **never re-settled**: a backfill of
  old bibles requires `rename-entities` or a new work, no automatic
  replay. `confidence` is now populated for zh/ja works after
  a fresh pre-pass (the namer sees the whole scope), with the **same
  semantics** as before: value declared by the namer, used for risk
  routing, not calibrated. Production thus implements behavior (c)+(d)
  of the ablation, with the candidate and policy constraints in addition: the
  caveat "empty production namer scope for zh-s" is **closed**.

### 4.3 Semantics of batch B deliveries (authoritative)

- **B-2 (score)**: MQM weights critical 25 / major 5 / minor 1 / cosmetic 0; density normalized by
  source volume (words in alphabetic scripts, characters in CJK via `LanguageProfile.is_cjk`);
  `score = 1 - min(1, density / MQM_FAIL_THRESHOLD)`; the judge's `confidence` is a **separate
  signal**. `SCORE_VERSION = "mqm1-window"`; migration `0021` (`qa_results.score_version`,
  nullable, `NULL` = historical). **Never a delta between two `score_version`**; the review
  masks any score from another protocol.
- **B-3 (per-segment verdict)**: `routing.segment_statuses`, three rules - strict (no issue
  `major+`, no deterministic suspect, `minor` under threshold), unnamed suspect, **unlocatable
  doubt** (unfavorable window verdict without locatable signal -> whole window
  flagged); a localized signal, even `minor`, affects only its segment. `translations.status` is
  per segment; `sync_chapter_status` unchanged; the second chance targets doubtful segments
  (window fallback without signal); `is_better`: verdict rank -> accepted count -> score;
  `SEGMENT_SCORE_VERSION = "mqm1-segment"`; **pinned status** per segment
  (`published_statuses`): a human marking makes the segment ineligible for the second chance.
  The per-segment count attestations (2/1, 1/1, 2/2) are the intended semantics.
- **B-4 (lossless aggregation)**: vote key `(segment_id, category)` **without severity**;
  retained severity = max of the flagging passes; floor: a `critical` seen by >= 1 pass
  (>= 2 beyond 3 passes) survives the minority, marked `needs_confirmation`; `major`/`minor`/
  `cosmetic` in minority fall. **Widened marking**: a retained severity `critical`/`major` whose
  level votes remain under the majority is also marked, even on a majority key.
  **`fallback_severity` fallback** (highest severity supported by a cumulative majority of passes):
  on disconfirmation the defect falls back to this level; it is discarded only if it survived only through the
  floor. **Confirmation pass** (`prompts/v5/judge_confirm.md`, role `judge`,
  `ConfirmationResult`, doubt -> confirms) that settles **before repair** in `judge_window`
  (all flows). Key `judge_confirm_key` = key + `prompt_fingerprint` of the **effective** prompt.
  Reordered primings (first 3: accuracy+completeness, terminology+names, residue+fluency),
  **10 primings**, `JUDGE_PASSES_MAX = 10` (defaults 3 / 10 reinforced). `QaIssue.needs_confirmation`
  and `fallback_severity` are `SkipJsonSchema`: never in the schema sent to the judge.
  **Truncation (D-J36, 05/12/2026)**: no more batch division by length; a single fallback
  `thinking=False` (derived key, provenance `without_thinking`), then `JudgeUnavailableError`
  -> `judge_result=None`, `score=None`, mark `{"unavailable": ...}`; the schema division
  of divisible batches remains. Detail: `docs/handover-judge.md` (D-J36).
- **B-5 (generic checks, `qa/generic.py`, pure)**: `copy_of_source` (rapidfuzz `3.14.6`,
  NFKC letters/digits, threshold 90, < 10 characters not judged, excluding `keep` and `author_note` forms),
  `target_script` (`LanguageProfile.script`, strict majority), `target_language_id` (lingua
  optional, extra `lingua-language-detector==2.2.0` installed by `uv sync --extra lingua`;
  never a hard dependency: without the package the check remains inert and flagged. Flag
  `generic_lingua_enabled` + threshold `generic_lingua_min_confidence` (measured default 0,5),
  detector built once), `encoding`, `meta_text`, `balanced_delimiters` (**compared to the
  source**: only breaks introduced by the translation), `ngram_repetition` (threshold stepped by pattern
  size + source guard). Graduation to revisit: section 2.2.
- **Section 6.1 (prompt fingerprint)**: `prompt_fingerprint` in the keys of each file-prompt
  stage; `QaCategory` = 6 values (parity pinned with `prompts/v5/judge.md`).
- **Second chance (A-6)**: compares the published status (`REPAIR` brought back to `FLAGGED`), margin
  `second_chance_min_gain` = 0,05, transmits `reasoning_effort`.
  **Measurement of 02/12/2026** (paired A/B, 23 windows wpilot+wwitness, substitute judge
  `deepseek/deepseek-v4.1-flash-1017` `thinking:off`, `qwen/qwen3.8-flash` unusable):
  average gross MQM gain **+0,0097** (95% CI -0,0113..+0,0292), 15 rises / 8 drops / 0 ties,
  two-sided sign p=0,21; at 0,05 the gate selects **0/23** windows (realized gain 0).
  Four windows exceed +0,05 on score alone, but three fall back to verdict `repair`
  (rank lower than `flagged`) and one loses an accepted segment: on this sample the order
  rank -> accepted -> score decides before the margin. 0,05 is kept (pre-registered, no
  evidence of over- or under-calibration); the block is the second chance candidate, not the threshold.
  The `second_chance_enabled` default remains **false**: no activation by default.

### 4.5 Decisions of the evening of 29/10 (operator)

- **D-B1 (budget guard)**: `budget_usd` raised to 1000 on the pilot environment - the real
  cost of the OpenRouter account does not matter for evaluation runs (operator
  decision, 29/10 evening).
- **D-P1 (`extract.md`)**: `prompts/v5/extract.md` fixed **in place** - the `register` line
  listed the values **in French** (`formel, familier, martial, surnaturel, humoristique`)
  whereas the schema requires the English literals: the model copied "surnaturel" and
  extraction failed at validation. Edit authorized by the operator (under the guard of
  the content fingerprint, section 2.3). Associated code fix: the `complete_resilient` fallbacks
  carry the **detail of the actual rejection** (faulty field, refused value) - a generic correction
  ("malformed JSON") does not describe a schema rejection and the model reproduces its answer.
- **D-P2 (human proxy for the J1 annotated set)**: the `human` column of the V-16 sheet is
  filled by **`anthropic/claude-sonnet-5.5`** (low reasoning) - operator delegation;
  a different family from the pilot translator (xiaomi), D-M9 guard preserved. **Assumed
  methodological gap**: the labels are machine-made, `calibrate` measures an
  inter-model agreement; a human review of the set remains desirable before any published result.
  Path: `annotate-export` -> `annotate-fill` -> `annotate-merge` -> `calibrate`.
  **Validated by the operator on 29/10**: the proxy annotations are authoritative for the
  zh->fr set (39 dev + 61 test); measured kappa = 0,169 (dev) / 0,357 (test).
- **E.17.4 bis (minimal hypothesis tests)**: any evaluation score is calibrated against
  four minimal hypotheses - H1 `accuracy` (meaning preserved, no omission or addition),
  H2 `terminology` (bible compliance), H3 `fluency` (no repetition or broken syntax),
  H4 `locale_convention` (dialogue punctuation); a test fails as soon as a defect of its
  category is flagged at severity **`major` or worse** - **bar revised by the operator on
  29/10 (second round)**: aligned with the E.6 semantics of `judge.md` (only `major`/`critical`
  makes an output unacceptable; `minor` is flagged but not rejecting - the initial `minor+` bar
  remains a **comparative measurement** "strict bar" in the reports);
  `cosmetic` = negligible in the sense of `judge.md`; **any output that fails a single test
  is rejected**. The routing constants (`qa/routing.py`) do not move without an operator
  decision.
- **E.17.4 ter (thresholds)**: the acceptance thresholds live in `prompts/v5/judge.md`;
  any evolution is an **operator decision** (never in the code) and requires
  re-calibration.
- **E.17.4 quater (reference judge)**: `anthropic/claude-sonnet-5.5` is the **only
  public reference** for the evaluation score (programmatic role `annotator`,
  `output_mode="auto"` - Claude refuses forced `tool_choice`).

#### Operator decisions of 30/10 (judge, calibration, review)

- **D-J1 (new judge)**: the `judge` role moves to `openai/gpt-6.1-sol` (replaces
  `deepseek/deepseek-v4.1-flash-1017`). Families respected: != `xiaomi` (translator),
  != `anthropic` (set annotator - agreement remains inter-model, never self-referential).
  The **capacity guard** (kappa >= `Settings.judge_kappa_min`) is the gate: the measurement
  on the annotated set decides the new judge's eligibility, as it rejected the previous one.
  **Measurement 30/10 (re-judge of both works, rebuilt set)**: kappa dev **0,168** /
  kappa test **0,127** - **the guard also rejects `gpt-6.1-sol`** (kappa < 0,6); the B-8
  sweep also retains the operational values (weights 25/5/1/0, failure 10,
  confidence 0,6) - nothing to apply. Open operator arbitration: human check,
  another model, or re-calibration after human review of the set (the kappa is an
  **inter-model** agreement, it also measures the gaps of the proxy annotator).
- **D-J5 (capacity guard, 30/10)**: `Settings.judge_kappa_min` **lowered to 0,35**
  (was 0,6, pre-registered) - traced protocol change, the value is
  **configurable and modifiable** by the admin (`SETTING_SCHEMAS`, D-M26). The retained
  option qualifies `deepseek` (kappa test 0,357) but not `gpt-6.1-sol` (0,127): the
  `judge` role **returns to `deepseek/deepseek-v4.1-flash-1017`** (the only measured eligible one);
  `gpt-6.1-sol` remains registered, its measurement traced. **Re-measurement of 30/10 (full
  re-judge, current B-7 messages + `judge.md`)**: kappa dev **0,168** / test **0,127-0,149**
  - **`deepseek` is rejected too** under the current pipeline state. Breakdown:
  the **judge alone** (checks neutralized) gives kappa ~ **0,00-0,02** - it accepts
  almost everything (1 majority defect per 100 segments when the human rejects 86);
  the checks (`ratio` warning 59/100, `names` blocking 32/100) carry the little
  agreement (full kappa 0,15). The 0,357 of the morning dated from the prior state
  (pre-B-7 messages, pre-B-9 checks) - not reproducible as is. The
  open question is that of the **judge's severity** (does the B-7 context dilute its
  attention?) and of the **calibration of the checks** (zh->fr `ratio` bounds
  under-calibrated: 4,4-6,2 observed vs 4,0; `names` blocking without an FP probe).
  **J2-bis diagnostic (30/10, operator: "Diagnose judge + checks")**:
  probe `probe.propose_ratio_bounds` - the zh->fr bounds flagged **55,4 %** of
  1133 published translations (real dilation up to ~6,8x); re-calibrated by
  q01/q99 quantiles widened 10 % (dialogue (0.9, 6.2) n=568, narration (1.58, 6.53)
  n=558; `poem`/`system` n insufficient, unchanged). Probe `probe_names` - FP
  **57 %** on published wpilot (13 % wwitness), recall 99/89 % -> `names` **regraduated
  `warning`** (doctrine section 2.2: never rewrite without measurement). Probe
  `probe_judge_severity` - the judge is **precise (1,0) but far behind
  (recall 0,15)** on the 89 segments rejected by the human: the bar is in
  `judge.md`/the model (E.17.4 ter, operator territory). Measured effect after
  recalibration of the checks: **kappa test 0,127 -> 0,203** (accuracy 0,39 -> 0,69);
  the 0,35 guard still crossed by the judge's recall deficit.
- **D-J6 (re-measurement of `gpt-6.1-sol`, 30/10)**: operator choice to re-measure it
  under the recalibrated checks (its initial kappa 0,127 was masked by `names`
  blocking + `ratio` at 55 % FP). Verdict: **kappa test 0,039** (accuracy 0,34) -
  **worse than `deepseek` (0,203)** under the same state; its previous "severity"
  was only the artifact of the checks: its major defects fall beside
  (3 of the 6 human `repair` missed, 18 human refusals accepted). The `judge` role
  remains on `openai/gpt-6.1-sol` (operator decision) but **neither of the two
  measured judges is eligible** (guard 0,35): the recall ceiling is structural,
  not a model choice between the two. Remaining: harden `judge.md` (E.17.4 ter),
  test `gemini-3-pro` as judge, or accept a human check.
- **D-J7 (translator A/B bench, 30/10 evening)**: `google/gemini-3.1-pro-preview` vs
  `xiaomi/mimo-v2.6-pro` on the 40 paired segments of wwitness (real route,
  identical E.6 proxy labeling). **Result: the E.6 threshold saturates** - published
  refusal 90 % vs candidate 95 % ("all minor -> flagged" refuses almost everything,
  whatever the translator). **But on the major axis, gemini is better**:
  `repair` (major+) 8/40 -> 5/40 (-37 %, 6 repairs avoided), accepted 4 -> 2.
  Conclusions: (a) the kappa ceiling is the **labeling threshold**, not the judge or
  the translator - a set whose bar rejects 90 %+ of everything can never
  qualify a role; (b) the major quality of the pivot translator is measured at
  `repair` (Stage 1 H1-H4 criteria), not at E.6 refusal. Next: wpilot bench
  (+60 pairs) for power, then operator arbitration on the set bar
  (re-align labeling at the major level?) and the pivot switch.
- **D-J8 (major bar of the annotated set, 30/10 evening)**: operator - "re-align at
  the major level". The `human_decision_major` rule (>= 1 `critical`/`major` ->
  `repair`, minor informative) replaces E.6 for the capacity measurement; the
  same proxy issues serve both bars (rule out of key: re-derivation
  **free**, calls replayed from cache). Major set:
  `artifacts/annotations/major/` (82 accepted / 18 repair - 18 % major,
  no more saturation). Machine major bar = `_machine_major` (blocking or
  defect `major+` -> `repair`). **Measurement (`gpt-6.1-sol`)**: kappa dev 0,049 /
  **kappa test 0,323** (accuracy 0,82) - the 0,35 guard is grazed at 0,03; major
  recall of the judge 4/12 (precision 0,57). Two levers: harden the `judge.md`
  bar on majors (E.17.4 ter) or adjust the guard (0,30
  would qualify) - operator arbitration.
- **D-J9 (hardening `judge.md` on majors, 30/10 evening)**: operator
  mandate - the `major` instruction requires the **active search** for major
  defects (idioms in meaning, omissions/additions, relations, temporality) and any
  defect of this level is always flagged; the Verdict section clarifies that
  empty `issues` is frequent only for minor/cosmetic. **Measured effect**:
  kappa dev 0,049 -> **0,212**; kappa test **unchanged at 0,323** (identical matrix -
  the hardening moved dev verdicts, not test). The 0,35 guard remains
  grazed at 0,027: the threshold arbitration is up to the operator.
- **D-J10 (capacity guard at 0,30, 30/10 evening)**: operator - `judge_kappa_min`
  lowered to **0,30** (D-J5 had raised it to 0,35): the major bar (D-J8)
  measures kappa test at **0,323** - the threshold qualifies the `judge` role on the
  honest measurement. Still configurable/modifiable (admin, `SETTING_SCHEMAS`);
  traced protocol change.
- **D-J11 (pivot translator switch, 01/11)**: operator - `translator`
  moves from `xiaomi/mimo-v2.6-pro` to **`google/gemini-3.1-pro-preview`**
  (`pilot_setup` ROLES; only a model change reassigns a role).
  **Data (paired A/B bench, 100 pairs, identical E.6 proxy, real route)**:
  wwitness (ch. 1-3, 40 pairs) 8 -> 5 major; wpilot ch. 2/3/5 (17) 1 -> 1
  identical; wpilot ch. 1/4/6/9-20 (43) 9 -> 5 - **combined 18 -> 11 (-39 %)** ,
  11 improvements / 4 degradations (McNemar on discordants, **p ~ 0,12** -
  suggestive, under the usual threshold), 3 runs in the same direction (2 gains, 1 null);
  E.6 refusal saturated on both sides (89 -> 91) - the minor axis discriminates
  nothing. **Assumed arbitration**: direction of the data vs cost/invalidation,
  not a statistical certainty - the pilot corpus is the cheapest moment
  to switch, invalidation growing with corpus size.
  **Deployed spec = measured spec**: `thinking:on` (inherited from the database at the bench),
  `max_token = None` (max_token incident history) ->
  `bk_...:google/gemini-3.1-pro-preview|thinking:on`. Assumed divergence:
  the escalation ladder `('low', 'high')` (published effort profile) replaces
  the empty ladder of the bench (mimo toggle) - difficult windows now
  escalate. **Consequences**: (a) corpus invalidation - spec in the
  `context_hash` (invariant 6), 23 stale chapters (wpilot 20 + wwitness 3),
  re-translation on the next pipeline pass; (b) alignment tolerance
  `[id|type]` added to `normalize_segment_id` (quirk observed in chapter 12 of the
  bench: gemini annotates the key with a `|type` suffix); (c)
  `second_chance_translator` (z-ai/glm-5.3-flash) is no longer "strictly
  stronger" than the pivot - to requalify before any gate opening;
  (d) `budget_usd` realigned on D-B1 (1000) in `pilot_setup` - the database had
  fallen back to 10 after the max_token incident re-run. D-M9 families
  respected (judge openai != translator google; annotator anthropic). Remaining
  on the side: truncated outputs on dense windows (F-7, J3), real gemini cost
  to extrapolate at the pilot.
- **D-J12 (pivot re-switch: glm-5.3-flash, 01/11)**: operator - gemini
  (D-J11) is **over budget in use**: 0,30 $ for the translation of chapter 1 of
  `wwitness` alone (90 segments), i.e. ~0,003 $/segment excluding QA.
  `translator` = **`z-ai/glm-5.3-flash`** (flash pivot, contained cost) and
  `second_chance_translator` = **`deepseek/deepseek-v4.1-flash-1017`** (the
  pivot and the second chance cannot share a family - D-M9 guard of
  `pilot_setup`; deepseek != z-ai != openai). **Assumed cost arbitration, without
  measurement**: glm-5.3-flash has never been measured as a translator (the A/B
  100 pairs = gemini vs mimo) - D-J11 is reversed on budget, not on
  data. Traced doctrine gap: "strictly stronger than translator"
  (role table, `AGENTS.md`) is not established for deepseek flash vs glm
  flash - `second_chance_enabled` gate closed, zero cost, **requalification
  required before any opening** (strength AND thought disabled of the model).
  **Effective specs**: pivot `bk_...:z-ai/glm-5.3-flash|thinking:on` (the
  `medium` effort planned was refused at registration - glm publishes
  `low/high/max`), second chance `...:deepseek-v4.1-flash-1017|thinking:off|
  max_token:32768`. gemini remains registered **without a role** (measurement model
  of the A/B bench, reproducible). **Consequences**: corpus re-invalidation -
  the 172   published gemini segments (wpilot ch. 1-3, D-J11) are taken up in glm
  on the next pass; complete re-translation of the measured corpus as soon as
  the OpenRouter key is reloaded (credits exhausted 01/11).
- **D-J13 (judge switched to gemini-3.8-flash, 01/11)**: operator - multi-pass QA
  is the **first cost item** of the pipeline (670 `gpt-6.1-sol` calls = 16,79 $ for 2,5 chapters
  of re-translation, versus ~0 $ for glm flash
  translation) -> `judge` = **`google/gemini-3.8-flash`**
  (`pilot_setup`, spec `bk_...:google/gemini-3.8-flash|thinking:on|
  max_token:16384`). D-M9 families preserved (google != z-ai translator !=
  deepseek second_chance; annotator anthropic). **Measurement point not to
  confuse**: the `calibrate --bar major` output of 01/11
  (kappa dev 0,212 / kappa test 0,323, "eligible") **replays the `passes` votes
  stored in the sheets** (offline calibrator, no LLM call) - these
  are the **gpt** votes (D-J6/D-J8); the kappa of gemini-3.8-flash is
  **not yet measured**. Qualification will happen on the full cycle:
  re-translation (QA with the new judge -> votes in database) -> re-export of the
  sheets (the current sets bind the mimo/gemini texts - "re-export
  the sheet" as soon as the published translation changes) -> `annotate-fill
  --rule major` (proxy re-annotation) -> `calibrate --bar major`. Until then,
  the D-J10 eligibility (kappa 0,323 >= 0,30) **no longer concerns the
  deployed judge**. The B-8 thresholds (`zh-fr.thresholds.json`, confidence 0,60...)
  calibrated on the gpt distributions must be re-checked on the votes of the
  new judge.
- **D-J14 (judge switched to qwen3.8-omni-flash, 01/11)**: operator -
  gemini-3.8-flash (D-J13) still consumes too many credits -> `judge` =
  **`qwen/qwen3.8-omni-flash`** (low-cost flash, spec
  `bk_...:qwen/qwen3.8-omni-flash|thinking:on|max_token:16384` - reasoning
  profile `budget_tokens`, structured output verified at
  registration). **Verified constraints**: qwen family != z-ai
  (translator, invariant 5) != deepseek (second_chance, D-M9) != anthropic
  (annotator - judge<->proxy agreement remains inter-family); sharing a
  family with the `namer` without a contrary rule (only namer/reviewer/
  council must be distinct from each other). gemini-3.8-flash remains
  registered without a role. The kappa requalification (full cycle, D-J13)
  applies to the new judge; remaining cost lever if needed:
  `thinking:off` on the role (spec change, QA re-pulled).
- **D-J15 (bounded reasoning budget on the judge, 01/11)**: incident -
  `qwen3.8-omni-flash` in **unbounded** `thinking:on` fails in QA through two
  modes correlated with reasoning length: (a) **truncation** - the
  reasoning (12-14k tokens) eats the `max_token:16384` cap, the final
  JSON is lost ("no usable JSON", job 29); (b) **schema slackening** -
  `issues` returned serialized as a string instead of a list
  (`list_type`, job 30), on the most verbose outputs. Decision:
  `reasoning_budget = 4096` on the model (admin API `upsert_model` - the
  budget enters the spec `budget:4096`, QA re-pulled, nothing qualified at
  this stage). Expected effects: complete JSON under the cap, ~60 % less
  reasoning per call (reasoning carried ~85 % of the
  tokens). If the schema slackening persists: transport
  `output_mode:json`, or `issues` coercion (str -> list) in the judge
  parsing - to be traced then.
  **Addendum (01/11, same evening)**: `reasoning_budget:4096` turned
  out to be a **soft bound** (reasoning observed at 7-11k, max 14 227 -
  still at the edge of the output cap) and did not eliminate the two failure
  modes. Revised decision: **`thinking:off`** on the model (reasoning
  kill-switch, probe D-M21: 0 token) - spec
  `bk_...:qwen3.8-omni-flash|thinking:off|max_token:16384`. Short and
  complete JSON, zero reasoning cost; judge quality without thought = not
  measured (as the version with thought was) - settled by the kappa cycle.
- **D-J16 (judge switched to mimo-v2.6-flash, 01/12 night)**: `qwen3.8-omni-flash`
  (D-J14) **set aside** - structured output is not reliable at volume,
  whatever the thought setting: `issues` serialized as a string (thought
  on or off), then **truncated/malformed stringified lists** (invalid
  JSON at char 975/1714, unrecoverable by coercion) - 4 jobs killed
  (29, 30, 33-36 beyond recovery). Only `issues` carried the defect, the
  verdict otherwise correct. Decision: `judge` =
  **`xiaomi/mimo-v2.6-flash`** - the carrier of the "structured output
  reliable before anything" contract (extractor, most-called role of the stack, scene
  images nested at volume), native `thinking:off` (zero reasoning
  tokens - floor cost), xiaomi family != z-ai (pivot) != deepseek
  (second chance), family shared with analyst/council without a contrary
  rule. Spec: `bk_...:xiaomi/mimo-v2.6-flash|thinking:off|
  max_token:16384`. The `issues` str->list coercion (`models/qa.py`, D-J15)
  is **kept**: structural tolerance useful for any model.
  Documented alternatives: `qwen/qwen3.8-flash` (same family, proven `namer`)
  if a qwen judge is preferred. Kappa requalification (D-J13, full
  cycle) unchanged.
  **Addendum (01/12 night)**: batch division on schema error
  was added alongside the truncation one (`judge.py` - a batch
  whose JSON degrades is split like a truncated batch, recalcitrant
  singleton = raised). The cause of the stringification was identified in the
  **transport**: the arguments of a tool call are not constrained by
  grammar (default `tool_call`) - `issues` can be emitted there as a
  string. The judge role moved to **`output_mode: json_schema`**
  (strict `response_format`, constrained decoding: the list form is
  imposed by the grammar) - spec
  `...|thinking:off|max_token:16384|output:json_schema`. Reminder: the
  truncations observed also came from verdicts of 25 segments
  saturating `max_token:16384` - automatic division absorbs them.
- **D-J17 (judge kappa requalification - 03/11, operator)**: the full
  cycle (D-J13) is executed on 03/11 on the **set paired with D-J8**
  (same 100 segments - wpilot 60 + wwitness 40, folds 39 dev / 61 test -
  redone on the glm corpus: fresh sheets, proxy labels served from the
  idempotency cache, rule out of key); judge votes **uniformized** by
  `rejudge` on the 23 windows (the QA pair is one per window, BF-10).
  `xiaomi/mimo-v2.6-flash|thinking:off|...|json_schema`: kappa test **-0,084**
  (dev -0,040), major recall **0/11**, precision 0/3 -> **NOT eligible**
  for the `judge_kappa_min` guard (0,30). Diagnostic: under-declaration
  of **severity** (14 majors emitted on 1133 segments; 32 major votes in
  passes versus 653 minor; neither alignment - 0 quirky `segment_id` - nor
  aggregation - 2 keys lost out of 32 - at fault). The `thinking:off` is
  carried by the **model** (shared with extractor/summarizer): it cannot
  be re-enabled for the judge alone. B-8 re-swept on the
  new distributions (e6 rule, cached fills): MQM weights
  25/5/1/0 re-affirmed, failure threshold 10, confidence 0,75 -> 0,80;
  ECE 0,64-0,69 (H9 holds); H14/H15 without signal (0 confirmation
  exercised). **Judge switch = `qwen/qwen3.8-flash`** (candidate
  documented D-J16, proven namer - operator decision): the model's thought
  (~15-22k tokens per verdict) ate the whole `max_token:16384`
  (D-J15 failure mode, 13/15 calls truncated in smoke) -> **role cap
  raised to 32768** (never on the model - the `namer` shares
  qwen3.8-flash; provisioned in `pilot_setup` ROLES), transport
  `json_schema` kept. Result: kappa test **-0,011** (dev -0,040),
  major recall **1/11**, precision 1/6 - the qwen emits majors
  (3 major + 1 critical on the sample, versus 1 for mimo) but
  remains under the bar. **Operator decision (03/11): the judge remains
  `qwen/qwen3.8-flash`, explicitly noted "not up to standard"** - the
  0,30 guard is not crossed, the judge's verdicts remain under
  human control (the flag remains comparison data, never a
  guarantee); requalification to resume as soon as a stronger model is
  available (only `gpt-6.1-sol` was qualified: kappa 0,323, on old
  texts - QA cost ~16,79 $ / 2,5 chapters, what D-J13 was chasing).
  Annotated sets of 30/10 archived in `artifacts/annotations-archive-
  20261030/` (artifacts outside git) - the sets bound to published texts
  are stale on each re-translation ("re-export the sheet").
  **Status (02/12/2026)**: historical judge, replaced by D-J18; qwen
  is no longer the current judge.
- **D-J18 (judge on deepseek, 02/12/2026)**: operator -
  `qwen/qwen3.8-flash` is **operationally unusable** (600-850 s of
  latency per call, repeated errors during the 02/12 campaigns). The
  `judge` role is fixed to **`deepseek/deepseek-v4.1-flash-1017`**, thinking off,
  on the `bk_8257aa914bdc` backend. **Applied to the main database on
  02/12/2026 at 13:20** (prior backup
  `archive/pilot-pre-judge-change-20261202.db`, qwen judge); the role line
  carries `max_token:32768` and `output_mode:json_schema`. Effective spec:
  `bk_8257aa914bdc:deepseek/deepseek-v4.1-flash-1017|thinking:off|max_token:32768|output:json_schema`.
  Verification: a smoke call via the project gateway returns a parseable
  JSON in ~10,9 s for 1,29e-05 USD. **D-M9**: the translator is
  `z-ai/glm-5.3-flash`; deepseek belongs to an **other family**, the
  inter-family guardrail is therefore satisfied (it remains carried by the admin, not
  by the code). **Consequence**: H8/V-9, the kappa requalification and the
  second chance A/B campaigns are measured with this judge; any earlier
  measurement taken with `qwen/qwen3.8-flash` or another judge must **name its
  judge**. The v5 prompt and the `json_schema` transport are unchanged.
- **D-J19 (kappa requalification on substitute judge, 02/12/2026)**:
  the requalification is done with the D-J18 judge (same role as the main
  database since 02/12 13:20), 1 pass per batch, in a **copy** of
  `pilot.db` (copy made before the switch then aligned on the deepseek role).
  Unchanged set of 100 paired segments (wpilot 60 + wwitness 40;
  dev 39 / test 61), existing `anthropic/claude-sonnet-5.5` labels, without
  re-annotation. **Operator decision**: the labels of the sonnet-5.5 proxy are
  authoritative as human reference; single annotator, therefore **no
  inter-annotator kappa is computed or reported** (the kappa measures the judge
  vs proxy reference agreement). 20 windows re-judged (wpilot ch. 1-6, 9-18, 20;
  wwitness ch. 1-3): 32 judge calls (31 ok, 1 split truncation), 20 QA
  pairs; median judge latency 3,9 s, p95 10,4 s, max 64,4 s (truncation); judge
  cost **0,0457 $** + analyst (scene) 0,1888 $ = **0,2345 $**, under the
  5 $ cap. Major bar measurement (`calibrate --bar major --pair zh-fr`):
  kappa dev **-0,066** (accuracy 0,872), kappa test **0,138** (accuracy
  0,754). Informative E.6 bar: kappa test **0,076** (accuracy 0,443), ECE
  **0,715** (pre-registered threshold 0,10, not calibrated). **Capacity guard:
  NOT eligible** (kappa test 0,138 < `judge_kappa_min` 0,30); the verdicts
  remain under human control. Artifacts regenerated by `annotate-merge` in
  `artifacts/annotations/` and `artifacts/annotations/major/`; dated E.6 set
  in `zh-fr.thresholds.json`. No threshold is applied.
- **D-J20 (kappa requalification with a stronger judge, 02/12/2026)**: the
  requalification is done with `google/gemini-3.1-pro-preview` (already
  registered, `bk_8257aa914bdc` backend, thinking on, `json_schema` output,
  `max_token:32768`, effective spec
  `bk_8257aa914bdc:google/gemini-3.1-pro-preview|thinking:on|max_token:32768|output:json_schema`)
  after operator authorization of the endpoint (first attempt: HTTP 404,
  account ZDR policy excluding Google endpoints). Same protocol as
  D-J19: copy
  of `pilot.db`, unchanged set of 100 paired segments (dev 39 / test 61),
  fixed `anthropic/claude-sonnet-5.5` labels, without re-annotation, 1 pass per
  batch. 20 windows re-judged (wpilot ch. 1-6, 9-18, 20; wwitness ch. 1-3):
  42 gemini judge calls (40 ok, 2 retried errors), 20 QA pairs; median
  judge latency 87,6 s, p95 132,7 s, max 152,0 s; judge cost 5,4827 $ + analyst
  (scene) 0,2539 $ = 5,7367 $, under the 8 $ cap. Major bar
  measurement (`calibrate --bar major --pair zh-fr`): kappa dev **-0,040** (accuracy
  0,897), kappa test **0,041** (accuracy 0,787). E.6 bar: kappa dev
  0,078 (accuracy 0,359), kappa test **0,087** (accuracy 0,443), ECE
  **0,847**. **Capacity guard: NOT eligible** (kappa test 0,041 <
  `judge_kappa_min` 0,30 and ECE 0,847 > 0,10). Gemini does not exceed deepseek
  on the major bar (0,041 vs 0,138) and does worse in ECE (0,847 vs 0,715).
  **Conclusion: no tested judge passes the guard; human control remains
  mandatory.** The `judge` role and the thresholds are unchanged; no threshold
  is applied.
- **D-J21 (kappa requalification with the last registered judge, 02/12/2026)**:
  the requalification is done with `openai/gpt-6.1-sol` (backend
  `bk_8257aa914bdc`, thinking on, `json_schema` output, `max_token:32768`, spec
  effective
  `bk_8257aa914bdc:openai/gpt-6.1-sol|thinking:on|max_token:32768|output:json_schema`).
  The model exposes an effort ladder low/medium/high/xhigh/max but no explicit
  effort is sent (the model line does not set `reasoning_effort`,
  same protocol as D-J20). Same cycle as D-J19/D-J20: copy of `pilot.db`
  aligned on the role, unchanged set of 100 paired segments (dev 39 / test 61),
  fixed `anthropic/claude-sonnet-5.5` labels, without re-annotation, 1 pass per
  batch; 20 windows re-judged (wpilot ch. 1-6, 9-18, 20; wwitness ch. 1-3).
  The scene analyses are replayed from the gemini campaign cache (same
  context, 0 analyst calls): 38 gpt judge calls, all ok, 20 QA pairs;
  median judge latency 26,6 s, p95 54,7 s, max 68,8 s; judge cost **1,3551 $**,
  under the 8 $ cap. Major bar measurement (`calibrate --bar major --pair
  zh-fr`): kappa dev **-0,040** (accuracy 0,897), kappa test **-0,011**
  (accuracy 0,754). E.6 bar: kappa dev 0,198 (accuracy 0,590), kappa test
  **0,061** (accuracy 0,475), ECE **0,693**. **Capacity guard: NOT
  eligible** (kappa test -0,011 < `judge_kappa_min` 0,30 and ECE 0,693 > 0,10).
  **Diagnostic signal**: the 20 windows are all `repair` verdict at the
  window level (gemini also 20/20, deepseek 19/20), whereas the
  per-segment major bar gives very different kappas (-0,011 / 0,041 / 0,138).
  **Hypothesis supported by this measurement**: the gap comes at least partly from the
  per-segment severity/localization mapping, not only the raw capacity
  of the model; to be confirmed by the in-progress same-model diagnostic unit.
  **Panel conclusion**: on the three registered families, no judge
  passes the guard. Deepseek remains the closest on the decisive measurement (major
  bar test 0,138); gpt has the best calibration (ECE 0,693) but the worst
  major kappa test (-0,011); gemini is intermediate (0,041 / ECE 0,847).
  **Recommendation**: keep the configured judge
  `deepseek/deepseek-v4.1-flash-1017` and modify no threshold; the verdicts
  remain consultative and human control remains mandatory. The `judge` role
  and the thresholds are unchanged; no threshold is applied.
- **D-J23 (judge = translator diagnostic, 02/12/2026, non-production)**: to
  separate a code/measurement defect from a model defect, the `judge` role was
  placed on the **translator model** (`z-ai/glm-5.3-flash`, backend
  `bk_8257aa914bdc`, thinking on, `max_token:32768`, `output:json_schema`, effective
  spec
  `bk_8257aa914bdc:z-ai/glm-5.3-flash|thinking:on|max_token:32768|output:json_schema`)
  in a **copy** of `pilot.db` only. This deliberate violation of
  D-M9 is a **diagnostic**, not a production proposal: the main
  database and the configured role are not touched. Same protocol as
  D-J19/D-J20: 20 windows (wpilot ch. 1-6, 9-18, 20; wwitness ch. 1-3), 100
  paired segments (dev 39 / test 61), fixed sonnet-5.5 labels, 1 pass per batch.
  42 judge calls (40 ok, 2 truncations at 32768 retried), cost **0,0914 $**
  (under the 8 $ cap), median latency 30,4 s / p95 262,8 s / max 298,1 s.
  Measurement: major bar kappa dev **-0,040** (accuracy 0,897), kappa test
  **-0,059** (accuracy 0,787); E.6 bar kappa dev 0,091, kappa test 0,076,
  ECE 0,746; **capacity guard NOT eligible** (0,30 / 0,10). Diagnostic of the
  accuracy/kappa tension (test fold): human prevalence `repair` **11/61 =
  18,0 %**, machine `repair` 2/61, matrix TP 0 / FN 11 / FP 2 / TN 48, i.e.
  sensitivity **0,0** and specificity **0,96**, machine acceptance rate
  **96,7 %** (dev: 3/39 positives, TP 0 / FN 3 / FP 1 / TN 35, sensitivity 0,
  specificity 0,97). On the 14 `repair` segments of the full set, the glm judge
  emits **no** major defect (11 without any issue, 3 with a minor). The
  20 windows carry 15 glm major defects, all localized and all outside the
  100 annotated segments; the raw issues and the merged lines agree
  (8 annotated segments with issues, 0 lost). **Conclusion: the low kappa is
  not a mapping defect**; it is the expected effect of a rare class with a
  very lax judge (majority agreement `accepted`, near-zero recall): with
  pe ~ 0,80 and po 0,787, kappa ~ -0,06 despite 79 % accuracy. The only
  measurement gap found is the inclusion of blocking deterministic checks in
  the machine major bar (3 `repair` segments by the `numbers` check, all
  `accepted` on the proxy side); it does not explain the zero sensitivity and
  justifies no code change. Comparison: deepseek 0,138, gemini
  0,041, gpt-6.1-sol -0,011 (D-J21, merged into litellm), glm same model
  -0,059; hy4-flash stopped by operator decision, without figures; the E.6
  remain 0,05-0,09 and the ECEs 0,69-0,85. The data
  support the judge's quality/severity and the label noise rather than a
  code bug. **Recommendation**: do not use the same-model judge, keep
  D-M9, invest in more numerous/dense-positive labels and in
  severity alignment; no threshold or prompt modified.
- **External audit of judge metrics (03/12/2026, `eval-judge-audit-recompute`,
  non-production, without LLM)**: independent read-only audit of the raw
  lines of the `openai/gpt-6.1-sol` panel (39 dev / 61 test segments, proxy
  sonnet-5.5 labels fixed) with its own implementation of kappa/accuracy/confusion/
  ECE/reliability/prevalence/sensitivity/specificity/localization/saturation and
  deterministic bootstrap CIs (2000 replicates, seed 20261203). **Reproducible
  arithmetic: yes**; the 9 reported values agree to rounding
  (e.g. major test kappa -0,01105, E.6 test kappa 0,060635), **0 arithmetic
  discrepancy**. **Cause of ineligibility: not a code/mapping bug**;
  under-declaration/under-localization by the judge (8 segments with issues / 61 in test)
  and extreme prevalence (`repair` 11/61 = 18,0 %, `accepted` E.6 5/61 = 8,2 %):
  major test TP 1 / FP 5 / FN 10 / TN 45, sensitivity 0,091, specificity 0,900;
  E.6 test sensitivity 0,000. **Data/labels: SUSPECT, no BUG**; suspicious
  points: prevalence, ECE (3 empty bins, 88,5 % in the high bin),
  ECE split (dev 0,693333 vs test 0,719098), raw deepseek/gemini archive
  absent, stratification (`poem` only in dev). **Deterministic injection
  without LLM**: 16 cases, TP 8 / FP 0 / FN 0 / TN 8, sensitivity and specificity
  1,000 (validates the deterministic apparatus, not the semantic quality of the judge).
  **Recommendation**: archive a raw copy per panel, separate
  segment/window metrics and dev/test ECE, do not use ECE against E.6 proxy
  labels as a single guard, accompany kappa with CIs and sensitivity/specificity.
  No threshold, prompt, model, role, application code or production data
  modified; **J9/R1 not closed**, human adjudication always required.
- **Blind second rater Kimi K3.1 Pro (03/12/2026, `eval/judge-second-rater-kimi`,
  non-production, dedicated audit exception)**: external audit on a throwaway path and
  a copy of the database read-only, no registration of the model in the production database,
  no call written into production `llm_calls`. Model
  `moonshotai/kimi-k3.1-pro` (MoonshotAI), a family independent of the judge
  `deepseek/deepseek-v4.1-flash-1017` and of the `anthropic/claude-sonnet-5.5` proxy.
  Protocol **pre-registered and frozen before any call** (deterministic stratified
  sample, opaque IDs, identical v5 MQM grid, thinking on, `max_token`
  32768, `output:json_schema`, seed 20261203): **N = 60** drawn from a
  reference population of 100 segments (39 dev / 61 test; 94 eligible after excluding
  6 `system`; sample 25 dev / 35 test), **20 calls** (20 ok, 0 error),
  cost **0,54948057 USD** (projected 5,8303229, cap 20 never exceeded). Agreements
  major bar: operational judge vs Kimi accuracy 0,933 [0,867, 0,983], kappa
  0,565 [-0,023, 0,880], sensitivity 0,750, specificity 0,946; semantic kappa
  0,302 [-0,053, 0,792]; Kimi vs proxy accuracy 0,750, kappa 0,017 [-0,143,
  0,250], sensitivity 0,077; operational judge vs proxy kappa 0,017.
  E.6 bar: judge vs Kimi 3-class accuracy 0,533, repair accuracy
  0,900, kappa 0,032. Exact localization F1 0,154, fuzzy F1 0,308 (only measurable
  pair, proxy issue inventory absent). **Discontinuities**: judge and Kimi
  agree on 56/60 major decisions, each agrees with the proxy
  only on 45/60; saturation not explanatory (all windows 5 repair / 10 flagged /
  5 accepted); raw capacity insufficient (Kimi also under-calls the proxy
  positives). Retained reading: **single proxy label as outlier**, plus a
  severity-localization mapping component; neither saturation nor pure capacity. No threshold,
  prompt, model, role, application code or production data modified;
  **human adjudication mandatory and still open; J9/R1 not closed**.
- **D-J24 (designated human reference: Opus 5.5, 04/12/2026)**: operator
  decision - `anthropic/claude-opus-5.5` is the **designated human reference**
  for judge calibration and adjudication from 04/12/2026.
  **Scope**: judge calibration/adjudication only; the other uses
  of the sonnet-5.5 proxy (D-P2, D-J4, annotated set labels, E.6) remain unchanged.
  **Rationale**: (a) the sonnet-5.5 proxy is an outlier - Opus vs proxy major
  kappa **-0,061**, no shared major repair, Opus repairs none of the 13 proxy
  repairs; (b) Opus produced a frozen blind adjudication on the same 60
  cases (blind packet, 25 calls, 0 error, 0,706964 USD); (c) operator
  decision of 04/12/2026. **Recalibration measurement without a new LLM call**: configured
  judge vs Opus major kappa **0,302** [-0,050, 0,792], accuracy 0,933,
  sensitivity 0,500, specificity 0,948 (TP 1 / FN 1 / FP 3 / TN 55); arms 1/3/10
  kappa **0,366 / 0,294 / 0,222** (operational) and **0,474 / 0,366 / 0,266**
  (semantic); Kimi **0,302**. Three classes: judge **0,107**, arms 1/3/10
  **0,066 / 0,035 / 0,015**, Kimi **0,030**. Exact localization F1: judge
  **0,286**, arms **0,321 / 0,286 / 0,327**, Kimi **0,327**; severity QWK:
  judge **0,308**, arms **0,335 / 0,262 / 0,195**, Kimi **0,255**. **Capacity
  guard: NOT eligible** for all: ECE acceptance judge **0,281**
  [0,163, 0,399], arms **0,251 / 0,229 / 0,244**, Kimi **0,405** - all > 0,10.
  The judge's global kappa 0,302 is moreover weakened by the sample
  structure: the only 2 Opus repairs are in test (35 cases), the dev fold
  (25 cases) has no Opus positive and inflates the global kappa; the test kappa of the
  judge is **0,278** (< 0,30), test ECE **0,343**. Arm 1 passes the test kappa
  (**0,453**) but fails the test ECE (**0,302**). **Limits**: Opus is an LLM,
  not a human; it shares the Anthropic family with the sonnet-5.5 proxy;
  n=60, 2 Opus repairs, very wide CIs; the reference is an operator
  designation, not a human validation. **What D-J24 replaces**: D-J4
  (proxy = reference review) for the **judge calibration/adjudication
  only**; D-J4 and D-P2 remain in force for the other uses.
  **Status**: J9/R1 remain open; no threshold, prompt, model, code,
  pipeline or database is modified; human control remains mandatory.
  Artifacts: `artifacts/audit/2026-12-04-opus-reference/` (`metrics.json`,
  `summary.md`, `cases.csv`, `inputs.json`); script
  `scripts/audit/opus_reference_metrics.py`; tests
  `tests/unit/test_opus_reference_metrics.py`.

- **D-J24 amendment (extension to N = 100, 04/12/2026)**: the initial recalculation
  on 60 cases gave judge major kappa **0,302** / ECE **0,281**; the Opus gold
  extended to **100 cases** gives judge kappa **0,115** [CI -0,078, 0,424] / ECE
  **0,319** [CI 0,228, 0,419], proxy kappa **-0,080**, **5 Opus repairs** of which
  the judge catches **1** and the proxy **0**. The 0,302 on 60 cases was fragile
  (only 2 positives) and is **superseded by N = 100** for the judge and the
  proxy; arms 1/3/10 and Kimi remain on the 60-case overlap, for lack of
  labels held aside for them. Test alone: judge kappa **0,168** / ECE
  **0,375**; eligible only N = 94: kappa **0,155** / ECE **0,310**. **Capacity
  guard: NOT eligible on both counts** at N = 100 (kappa and ECE); J9/R1
  remain open. No threshold, prompt, model, code, pipeline or database modified;
  human control remains mandatory.
- **D-J25 (prompt alignment experiment, 04/12/2026)**: aligning the judge's
  request on the translator's (typography before/after post-processing,
  complete scene, disambiguation of critical/major severities, CORE OF THE
  BIBLE) **does not improve** the agreement with Opus on the 60-case sample.
  aligned-1 kappa **0,414** versus baseline **0,474** (delta **-0,060**, CI
  -0,402..0,237); aligned-3 **-0,023** versus **0,366** (delta **-0,389**, CI
  -0,771..0,000); ECE **0,234 / 0,277**, still > 0,10; the three-class
  kappa and the severity QWK drop; the capacity guard fails for
  all. **No production prompt or threshold modified.** Consequence:
  prompt alignment is not the fix; the following measurements are
  positive-class enrichment and/or a redesign of the judge grid,
  otherwise the judge is accepted as **consultative opinion only**. J9/R1
  remain open.
- **D-J26 (judge production positives, 04/12/2026, non-production)**: blind
  case-control audit of the judge's positives on a production snapshot. The
  snapshot carried **17 judge QA lines / 16 distinct flagged segments**, of which
  **7 severe (6 major + 1 critical) and 9 minor**, and not 15 severe. Blind
  Opus 5.5 case-control **N = 32** (16 flagged + 16 controls, 8
  calls, 0 error, **0,413704 USD** < cap 20): the severe positives are
  **7/7 real at minor or worse**, of which **4/7 confirmed major/critical** (PPV
  **57,1 %**, Wilson **25,0-84,2 %**), **3/7 real but degraded to minor**,
  **0 fabricated**; the minor positives are **6/9 real, 3/9 false alerts**;
  the controls give **1/16 major/critical false negative** (C024, "de la
  Federation" added; same entity as flagged C008) and **6/16 minor or worse**,
  **10/16 clean**. Binary case-control agreement kappa **0,518**, three classes
  **0,367**, severity **0,285**; exact category **10/16**. No claim of
  prevalence (1:1 sample). **Conclusion**: the severe positives are
  real but the severity is inflated; automatically repairing each major of the
  judge would over-repair **3/7** severe, and accepting automatically on
  the judge's acceptance would miss **1 major + 5 minors** on 16 controls. The
  judge is a **useful triage, not an autonomous gate**. **Decision**: the judge
  remains **consultative opinion only**, no threshold, prompt, model or pass
  modified; the investigation of the model/passes/prompt/same-model hypotheses is
  **closed negative**. Any future work must be a grid redesign with an
  enriched positive set, or the acceptance of the consultative opinion, never a new
  exchange of model or passes. J9/R1 remain open. No code, test,
  config, prompt, threshold, judge, UI, migration, artifact or deployment modified
  by this decision. Script `scripts/audit/production_positives.py`; tests
  `tests/unit/test_production_positives.py`.
- **D-J27 (judge as consultative opinion as target production state, 04/12/2026)**:
  operator decision: the judge remains **consultative opinion only** in the target
  production state. **No autonomous gate**: no block, no
  automatic repair and no automatic acceptance on the basis of the judge's
  verdict. Human/Opus review and the blocking deterministic checks
  remain **authoritative**. **No change** of threshold (`kappa >= 0,30`,
  `ECE <= 0,10`), model (the `judge` role remains
  `deepseek/deepseek-v4.1-flash-1017`), prompt or number of passes
  (default 3 / reinforced 10) as long as a measured replacement is not approved.
  **Rationale**: D-J24 (Opus 5.5 reference; judge kappa 0,115 / ECE 0,319 at
  N = 100, NOT eligible), D-J25 (negative prompt alignment), D-J26 (the number of
  passes does not explain the kappa; production positives real but
  severity inflated, 4/7 confirmed major/critical, 3/7 over-repaired by an
  automatic repair, 1/16 major/critical false negative in the controls
  and 5 minors missed by an automatic acceptance). **Any future change
  of the judge** must be an **experimental rubric** with a calibration set
  enriched and **pre-registered**, a **test/challenge** split, the **capacity
  guard** and an **explicit operator approval** before production;
  the **v7 experiment is open** and is **not** a production decision.
  **Status**: J9/R1 remain open, no closure; all decisions and
  prior notes remain intact. No threshold, prompt, model, code,
  pipeline or database modified by this decision.
- **D-J28 (v7 experimental rubric: negative for eligibility, positive
  for severity, 04/12/2026)**: the v7 experimental rubric (strict
  mutually exclusive severity, category tree, one issue per segment,
  evidence + localization, typography rule, CORE, confidence rule) was
  tested on **100 panel cases** (39 dev / 61 test) and **32 production cases in
  case-control** (16 controls / 9 minor / 7 severe), in **1 and 3 passes**,
  **224 calls**, **0,916777 USD** < cap 25, **2 pass errors on one
  window**. **The major-bar kappa improves markedly**: v5 panel
  **0,115** -> v7 **0,469**; test **0,168** -> **0,570**; v5 challenge
  **0,518** -> v7-1 **0,619**. **The severity inflation is corrected**:
  challenge major precision **0,571** -> **1,000**, the three severe production
  positives inflated **C008/C011/C029** are degraded to minor by Opus, and
  v7 has **no false positive** on the challenge major bar. **Recall cost**:
  **3/6 Opus repairs missed** on the challenge; lower QWK;
  exact localization not improved. **The capacity guard fails everywhere**:
  ECE acceptance remains **0,26-0,36** on each set (panel **0,317 / 0,260**;
  test **0,358 / 0,292**; held-out **0,351 / 0,304**; challenge
  **0,345 / 0,362**), far above 0,10; **3 passes do not correct
  the ECE** and degrade the challenge kappa (**0,452** versus **0,619**);
  **1 pass** is the best arm on this evidence. **Decision**: v7 is
  **closed as an experimental negative for eligibility** (ECE failure), but
  **positive evidence for the severity design**. v7 is **not promoted to
  production**; the production judge remains
  `deepseek/deepseek-v4.1-flash-1017`, as **consultative opinion only**,
  thresholds and passes unchanged (D-J27). Next options: correction of the
  confidence calibration (ECE) or definitive acceptance of the consultative
  opinion; **no production change** without a new
  pre-registered calibration passing **both legs** (kappa and ECE) and an
  **explicit operator approval**. **Status**: J9/R1 remain open;
  D-J19 to D-J27 and the calibration notes remain intact; no threshold,
  prompt, model, code, pipeline, database, UI, migration or deployment modified.
  Artifacts: commit `9ea7297` (`eval-judge-rubric-v7`, artifacts outside repository).
- **D-J29 (confidence calibration v2: negative, judge as consultative opinion,
  04/12/2026)**: the post-hoc calibration of the v7 judge's confidence was
  tested on an enriched adjustment set of **626 cases**: **39 dev panel cases**
  + **587 production cases with Opus labels** (20 positives in total, 18 in
  the enriched set); the **test (61 cases)** and the **production challenge (32 cases)**
  are unchanged, disjoint and without overlap. **Combined verdict: FAIL**
  for the primary arm **v7-1** (test ECE **0,2565** / challenge **0,2546**)
  and for **v7-3** (test **0,2331** / challenge **0,2605**); the kappa remains
  unchanged and good (v7-1: **0,570 / 0,619**). The enrichment in positives does not
  remove the prevalence shift, the raw confidence carries little
  signal (AUC **0,604** test / **0,619** challenge) and all populated
  reliability bins remain overestimated. **The only map that passes numerically**
  is a constant without skill at the base rate of the adjustment (test
  **0,0798** / challenge **0,0998**): this is not a calibration of
  P(accept | confidence), it is explicitly **non eligible** and is
  reported only as a diagnostic of the prevalence floor. **No production
  calibration artifact is eligible**; `judge_calibration_v7.json` is
  a reproducibility record (`production_eligible = false`).
  **Decision**: the production judge remains **consultative opinion only**;
  **no v7 prompt, no calibration map, no change of threshold or
  pass, no integration**. The post-hoc calibration path is **closed
  negative**; any future work on the judge must either **redesign the confidence
  output**, or **accept the consultative opinion**, with a **new
  pre-registered calibration** and an **explicit operator approval**.
  **Status**: J9/R1 remain open; D-J19 to D-J28, XLSum/Gutenberg and the
  calibration notes remain intact; no threshold, prompt, model, code,
  pipeline, database, UI, migration, artifact or deployment modified. Artifacts:
  commits `e50a515` / `c470b09` (`eval/judge-confidence-calibration-v2`,
  artifacts outside repository); report `.kilo/reports/eval-judge-confidence-calibration-v2.md`.
- **D-J30 (consultative judge applied to routing, 04/12/2026)**: operator
  decision: the judge is **consultative only** in production
  routing. `qa/routing.route` no longer returns `repair` on a judge
  `critical`/`major` defect: these defects produce `flagged` (score
  kept), like low confidence and the minor threshold. Only the
  **blocking deterministic checks** allow `repair`; a deterministic
  `warning` failure flags without repairing. `qa/routing.repair_targets`
  no longer accepts the judge's issues as repairable defects: only the
  suspects of failing deterministic checks target segments; without
  a deterministic target, the list is empty and the window publishes `flagged`
  (invariant 5, never systematic rewriting). The operational
  comparator of the judge audit (`evaluation/judge_audit.operational_decision`)
  follows the same rule. **Unchanged**: thresholds, score computation, per-
  segment statuses (never `repair`), prompts, model and passes of the judge, second chance
  (distinct deferred mechanism, not modified), deterministic
  re-translation logic. D-J27 remains in force; J9/R1 remain open. Tests:
  `tests/unit/test_routing.py`, `tests/unit/test_repair_targets.py`,
  `tests/integration/test_translation_pipeline.py`,
  `tests/unit/test_audit_judge_metrics.py`.
- **D-J31 (v8 judge experiment: invalid run, harness defect, 05/12/2026)**:
  the pre-registered v8 experiment (per-segment confidence redesign,
  v7 severity kept) was executed on `deepseek/deepseek-v4.1-flash-1017`
  (`bk_f00815c91768` backend, `openrouter`), protocol
  `docs/preregistration-judge-confidence-v8.md` at commit `3ec03a0`, harness
  `scripts/audit/judge_v8.py` at commit `c6c9667`. **Frozen verdict:
  `run_invalide`.** The protocol exclusion rule is triggered: on the
  test, **12/61 segments at 0/3 = 19,67 %** exceed the 5 % threshold, and the
  coverage prerequisite fails (**34/61 = 55,74 %** at 3/3, under 95 %). As
  a consequence, **no `v8-B`, no second annotator, no promotion**; the
  metrics are reported but **not interpretable** because the primary
  population is invalid. **Root cause** (diagnosed on the raw log and
  the frozen payloads, without reproducing story text): 10 of the 40 panel batches
  lost at least one pass and 5 batches lost all three; the model
  returned `segment_acceptance` only for the segments present in the source
  window and omitted the segments present only in the candidate
  translation; `ParsedOutput.valid` being all-or-nothing, an omission invalidates the
  whole pass, and 25 segments (12 test, 13 dev) fall to 0/3. **No
  transport failure, 5xx or truncation**; the 23 error payloads are
  invalid `segment_acceptance` (omitted entries) after the 2 attempts. This is
  a harness/frozen-payloads interaction (commit `c6c9667`, frozen v7 payloads),
  not a model/backend failure, and it was not modified during the
  run. **Metrics (not interpretable, invalid primary)**: test n=34 at 3/3,
  major kappa **undefined** (0 Opus `repair` in the surviving test
  population), ECE **0,401765** [0,253162, 0,560588], BSS **-0,580058**
  [-1,612730, -0,139131], AUC **0,656140**; challenge n=32, kappa **0,452055**,
  ECE **0,310938**, BSS **-0,233684**, AUC **0,710526**; enriched (diagnostic)
  ECE **0,171738**, BSS **-0,067539**; panel_dev (diagnostic) ECE **0,214583**.
  Predictions: **P1** fails on the test kappa leg (undefined), **P2** fails,
  **P3** fails on the BSS leg, **P4/P6** pass, **P5** fails on
  test/dev/enriched. **Calls and cost**: 489/489 payloads executed, 519
  HTTP attempts, 466 ok, 23 error, 0 split, 0 not_run; cost
  **1,16308054 USD** on a 25 USD cap, 80 % checkpoint not
  reached, `consecutive_failures = 0`. **Artifacts** on `ai`, gitignored and
  containing story text (path reference only, content not
  copied into the docs):
  <remote-workspace>/wt-kilo-worktrees-chore-judge-v8-run-606759-61ffc09808/artifacts/audit/2026-12-04-judge-v8
  (`manifest.json`, `metrics.json`, `metrics.md`, `raw.jsonl`, `payloads.jsonl`,
  `prompt_v8.md`). **Execution environment note**: `tf-web` was recreated
  externally during the run with the image `translation-factory:litellm-94cbaaf`
  on `2026-12-05T00:49:47Z`, at the operator's request, by another agent;
  the harness did not write into the production database. **Next**: v8 is
  **closed as `run_invalide`, not as a scientific negative**; the protocol
  **must not be replayed as is**. Next step: a **v8.1
  pre-registration** that fixes the interaction of segments present only in the
  candidate / all-or-nothing validity of the pass (payload construction and
  per-segment output completeness) and defines the detection of such a harness
  defect before any paying run; v8.1 is **neither designed nor executed** by
  this unit, it remains subject to operator approval. **Status**:
  J9/R1 remain open; **no promotion, no production change**;
  thresholds, model and passes unchanged.
- **D-J32 (v8.1 judge experiment: clear negative, 05/12/2026)**: the pre-registered
  v8.1 payload repair (17 candidate-only source lines on 11 batches)
  was executed and then scored on `deepseek/deepseek-v4.1-flash-1017` (backend
  `bk_f00815c91768`, `openrouter`), protocol
  `docs/preregistration-judge-v8.1-payload-repair.md` at commit `5f2bc5a`,
  harness `scripts/audit/judge_v8.py` at commit `5eba140`; the v8 protocol
  (`3ec03a0`) and its harness (`c6c9667`) remain the provenance reference.
  **Deterministic repair** (`network_calls = 0`): input **489** payloads,
  **33** modified, **456** identical byte for byte, 11 affected batches,
  17 source lines inserted (51 occurrences), input hash `dcf52c42...` ->
  repaired hash `e0e6d9ff...`; merge **33 discarded / 456 kept / 33 new
  / 489**, idempotent. **Coverage**: test **61/61** at 3/3, challenge
  **32/32** at 3/3, panel_dev **39/39**, enriched **587/587**, **0 excluded**; the
  two prerequisites (coverage and exclusion) are satisfied. **Frozen verdict:
  `negatif_clair`.** Test: major kappa **0,375427** (`>= 0,30`, passes), ECE
  acceptance **0,373934** (`> 0,10`, fails), BSS **-0,510058** (fails, CI
  [-1,158970, -0,166370]); challenge: kappa **0,452055** (passes), ECE
  **0,310938** (fails), BSS **-0,233684** (fails, CI [-1,192677, 0,217834]).
  The ECE exceeds **0,20** on both sets, hence `negatif_clair`; AUC test
  **0,668132**, challenge **0,710526**. **v7 reference on the same population
  and the same event**: test ECE **0,358115**, challenge **0,345313**, AUC
  **0,604396 / 0,619433**; the per-segment probability v8.1 is **more
  overestimated than the v7 scalar on the test** and its BSS is negative on
  both sets. **Predictions**: **P1** passes the kappa leg but the test
  (**0,375**) is **0,195 below v7-3 (0,570)**, outside the diagnostic band
  +/-0,10, the challenge replicates (0,452); **P2** fails; **P3** fails on the
  BSS despite the directional improvement of the AUC (+0,064 test, +0,092
  challenge); **P4/P6** pass; **P5** fails on test/dev/enriched and passes
  on challenge. **No `v8-B`** (reserved for `inconclusif_calibration`),
  **no second annotator** triggered, **no promotion**; J9/R1 remain
  open. **Calls and cost**: 33/33 repaired payloads, 34 HTTP attempts,
  33 ok, 0 error, 0 split, cost **0,07148361 USD**. The v8.1 protocol set
  a 5 USD cap and a stop at 4 USD, but the harness used the
  v8 `CostGuard` (25 USD / 20 USD); the actual spend is far below
  both and no cap parameter was changed. This is a **harness
  gap to fix before any future capped run**, not a run failure.
  **Scientific conclusion**: the elicitation of a per-segment acceptance
  probability on an anchored scale is a **clear negative** on the repaired
  population (BSS < 0 on both sets, ECE > 0,20); this **closes the v8/v8.1
  confidence elicitation path**, which must **not** be replayed as
  is nor through cosmetic variants. The next step is an **operator
  decision** between (c) an enriched/gold set correctly powered with a
  second annotator and (e) formalizing the consultative opinion as a durable state;
  both leave J9/R1 open. **Durable harness lesson**: the latent
  defect of the v7 panel payloads is repaired in the harness (candidate-only
  segments + union window), and it affected the interpretation of v7
  (v7 had no per-segment coverage rule); it is not a bug
  specific to v8. **Artifacts** on `ai`, gitignored and containing story
  text (path reference only, content not copied into the docs):
  <remote-workspace>/wt-kilo-worktrees-chore-judge-v8-1-run-c40f-157b127b1b/artifacts/audit/2026-12-05-judge-v8.1-run.
  **Status**: J9/R1 remain open; no promotion, no production
  change; thresholds, model and passes unchanged.
- **D-J33 (judge consultative opinion as durable target state, 05/12/2026)**:
  operator decision: the judge is **consultative opinion only, durably**,
  an assumed target state and not a temporary fallback. Production remains
  unchanged: `deepseek/deepseek-v4.1-flash-1017`, 3 passes by default (10 in
  reinforced), thresholds `kappa >= 0.30` / `ECE <= 0.10`; its verdicts only
  **flag and score** (`flagged`) and **never** trigger automatic
  repair; only the **blocking deterministic checks** allow
  `repair` (D-J27/D-J30, invariant 5). **Justification**: v8 is closed
  `run_invalide` (D-J31, latent payload defect inherited from v7, not a scientific
  negative) and v8.1, after deterministic repair at full coverage
  (61/61 test, 32/32 challenge), is a **clear negative** (D-J32): ECE
  **0,373934** test / **0,310938** challenge (> 0,10 and > 0,20, clear negative),
  BSS **-0,510058** / **-0,233684** (< 0) despite kappa **0,375427** / **0,452055**
  and AUC **0,668132** / **0,710526**. The v7 severity is usable; the
  confidence is not calibrated; no autonomous gate is justified.
  Human review / Opus remains authoritative. **Closed avenues**: v8/v8.1
  confidence elicitation, model panel (deepseek/gemini/gpt/glm),
   1/3/10 pass ablations, v1/v2 calibration, v7 rubric re-runs. **Status**:
  J9/R1 remain **OPEN but parked** (this decision does not close them);
  any future work on the judge requires a **new explicit operator
  decision** and a **new pre-registered hypothesis**; do not replay
  v8/v8.1 or their cosmetic variants. Reference D-J31/D-J32.
- **D-J2 (application of the B-8 set)**: the manual application of the calibrated values
  (`ts-2026-10-30`) is **deferred** until the D-J1 capacity verdict (the
  calibration was measured with the old judge).
- **D-J3 (`judge.md`)**: green light to refresh the "Input" line of the judge
  prompt (B-7 blocks: arc, continuity, compact scene) - **grid and thresholds unchanged**
  (E.17.4 ter respected for what decides the verdicts); zero cost, the D-J1 re-judge
  re-keys everything anyway (`prompt_fingerprint` + model).
- **D-J4 (annotated set review)**: the `anthropic/claude-sonnet-5.5` proxy **replaces
  the human** for the annotated set review (D-P2 extended, 30/10) - the inter-model kappas
  are the reference measurement; human review remains a desirable improvement,
  no longer a requirement.

---

## 5. Roadmap

Order: **J1 -> J2 -> J3 -> J4 -> J5 -> J6 -> J7 -> J8**, then J9 (advanced SOTA decisions,
settled on 02/12/2026). J9 opens **J10** (independent quality instrument), **J11** (style
measured) and **J12** (complete series). J10 and J11 are independent; J12 can start in
parallel, with S12.1 before S12.2/S12.3 and S12.4 last. Each milestone
closes with: `mypy --strict`, `ruff`, green full suite, zh->fr non-regression, update of
the CHECKLIST, and - from J2 onward - an ablation (section 7).

### J1 - Measurement prerequisites *(new, blocks everything else)*

- **V-8a** *(delivered 27/10: `JudgePass.issue_keys`)*: `JudgePass` persists, per pass, the issue keys `(segment_id, category, severity)`
  (not the descriptions: bounded volume); optional field, old lines readable (regime of
  `batching_version`), included in `to_dict()` (provenance). Prerequisite of the inter-pass agreement and
  natural trace of the `needs_confirmation` decision of B-4. **To be done before any real
  execution.**
- **Baseline**: place a tag on `bc03800` (last commit before the first slice of the quality
  plan) and a tag on the current HEAD; these two states are the "0" and "A+B" points of the
  ablations.
- **20-chapter pilot** (`bench --witness`, real rates) on one work; non-Chinese E2E
  smoke (en->fr then fr->en); **recomputed** cost model: separate judge cost (10 passes,
  confirmation, repair rounds), to compare with the model of `architecture.md` section 13 (judge ~ 2,5x the
  source, obsolete).
- **Annotated set** (identical human/machine MQM grid, blind): >= 60 segments per pair
  stratified dialogue/action/poetry/dense lore, **including a little-diffused work** (contamination) -
  **witness provided** (29/10): `example/unseen text/` ("The Silent Scream", `zh` and `en` versions,
  ~27 / ~37 KB, outside git like all `example/`); dev/test split fixed at constitution
  (section 2.1). **V-16 delivered 29/10**:
  `evaluation/annotation.py` + CLI `annotate-export` (blind sheet, deterministic stratified
  sample, `sha256(chapter_id) mod 2` split fixed at export) and `annotate-merge` (merge
  of human decisions with the machine output persisted in the `calibrate` format, dev/test folds
  those of the export). Pilot execution protocol: Appendix E; quantified report: `scripts/pilot_report.py`.
- **`example/` corpus** (zh->en, 20 chapters, fan translation, git-ignored, protected work):
  local measurement only, never versioned or sent to a third party by a probe. It calibrates neither
  zh->fr, nor en->fr, nor any editorial quality.

### J2 - Closure of batch B

- **B-6 (remaining) - delivered 29/10**: (1) each check **collects all** its faulty segments
  (full `segment_ids`, `details` truncated to 5 fragments + remainder counted); (2) **reinforced
  re-judge** (10-pass mode) before `flagged`, triggered by the **inter-pass disagreement**
  (fraction of passes in disagreement on the presence of a `major+` defect, computed on
  `JudgePass.issue_keys` **per batch** - `qa.judge.interpass_disagreement`) - **not** by the
  self-declared confidence as long as H9 is not settled; threshold fixed before measurement on 29/10:
  `1/3` (`Settings.judge_disagreement_rejudge`, section 6.3). Note: the reinforced mode is already
  triggered a priori on high-stakes windows (`is_hard_window` or scene risks); the a
  posteriori re-judge concerns only the `flagged` verdict (not `repair`, which re-judges at each round).
- **B-7**: `build_judge_messages` adds the **arc** blocks (`blocks[1]`), **continuity**
  (`blocks[3]`) and a **compact** version of the scene analysis (speakers, per-segment register);
  `slice_context` keeps them at the head of each batch; `plan_judge_batches` counts them
  (`JUDGE_STRUCTURED_REQUEST_TOKENS`).
- **B-8**: annotated set (J1); `calibration.py` replays MQM weights, `MQM_FAIL_THRESHOLD`, threshold of
  confidence, confirmation mode, **on dev**, evaluates on **test**; kappa report; **judge
  capacity guard** (minimum kappa per pair: below it, the role is not eligible to carry the
  routing); **confirmation precision** (H15); result frozen in a dated `ThresholdSet`
  (section 2.1) that stamps `qa_results`. The `generic_*` thresholds are frozen by their probes (V-13), not
  by B-8.
- **B-9 (remaining)**: `check_ratio` applies a **three-level calibration policy**: (1) calibrated pair (`RATIO_BOUNDS` present): bounds measured by segment type, state `pair`, historical behavior; (2) uncalibrated pair: generic defaults by **source script family** (`LanguageProfile.ratio_bounds`), state `default` explicitly marked uncalibrated, `warning` only (no pair requires its own corpus to run); (3) beyond `RATIO_ONLINE_MIN_SAMPLES` = 30 **measured** segments in the window (`ratio_min_source_chars` floor applied), **online** bounds `median*0.4..median*3.0`, widened to the family bounds to remain at least as permissive, state `online` with provenance (`samples`, `median`, `bounds`, `source_family`). `ja->fr` remains `default` until the threshold, without blocking; the bounds proposed by the probe (V-7) remain consultative;
  `check_numbers` with **boundaries** (`(?<!\d)…(?!\d)`), separators per profile, Chinese numerals via
  `chinese_to_int`, optional "number in letters" table per target; `check_dialogue_punctuation`
  via `TypographyProfile` of the **target** (unlocked for `fr`/`none`; other profiles with E-1).
- **V-8**: `calibration.py` gains `reliability_table` + `ece` (threshold <= 0,10); probe
  `judge_agreement` (depends on V-8a); comparison "inter-pass disagreement vs confidence" (H14).
- **V-13**: false positive/false negative bench of `copy_of_source`, `target_script`,
  `target_language_id` (real negatives = English translations of `example/`; fabricated positives
  = target = source; pinned witness case (see `test_probes.py`); **02/12: Latin->Latin corpus
  closed** - fixture `v13-latin-copy-corpus.jsonl` 0/25/50/100 %, detection 100 % and 0 % without
  alert, `copy_similarity`). Promotion decision of `target_script` /
  `target_language_id` pending measurement on this corpus. `ok` verdict required to keep one of
  these checks in `blocking` (section 2.2).
- **A-6 (remaining)**: margin `second_chance_min_gain` measured in real context on 02/12/2026
  (paired A/B, 23 windows wpilot+wwitness, substitute judge deepseek-v4.1-flash thinking:off).
  Average gross gain +0,0097 (95% CI -0,0113..+0,0292), 15/8, sign p=0,21; 0,05 selects 0/23
  windows (4 exceed +0,05 on score alone, but rank/accepted block them). Conclusion:
  0,05 kept without change, inert gate on this sample; requalification of the second chance
  candidate required before default opening.
- **K3 - judge kappa requalification (03/11, D-J17 - measurement done, debt
  recorded)**: full D-J13 cycle executed on the D-J8 paired set (39 dev /
  61 test, glm corpus, votes uniformized by `rejudge`, proxy fills
  cached). Mimo-flash not eligible (kappa test -0,084, recall 0/11) -> judge
  switched to `qwen/qwen3.8-flash|thinking:on|max_token:32768|json_schema`
  : kappa test **-0,011** (recall 1/11) - **still under the 0,30 guard**,
  judge retained but explicitly "not up to standard" (operator decision).
  **Historical**: qwen is no longer the current judge since 02/12/2026 (D-J18).
  Operational consequence: the judge's verdicts under human control
  (flag = comparison data, never a guarantee). The requalification
  resumed on 02/12/2026 with the deepseek substitute judge (D-J19):
  kappa test 0,138, 0,30 capacity guard not crossed, NOT eligible; no
  requalification is pending, a new measurement is justified only if a
  stronger model is available. B-8 re-swept: weights `25/5/1/0`,
  failure threshold 10, confidence 0,80 (manual application remains the
  rule, D-J2).

### J3 - Source and output robustness *(promoted: class A defects)*

- **E-5b - translator/editor paratext (V12)**: the mechanism exists
  (`CleanerRules.author_note`, `ingestion/cleaner.py`); fix = **profile rule** (`en`,
  `fr`, ...: `Translator:`, `Editor:`, `Translated by`..., anchored at line start, short line,
  never a language keyword in the default path of `other`) **plus a structural fallback
  script-agnostic**: the same short line repeated at the head of >= 80 % of chapters is
  paratext (threshold fixed before measurement; human review via the ingestion report). **Nothing is
  removed without trace**: the removed paratext goes into `chapter_author_notes` with its cause
  (`rule` | `repeated-header`). Effect: no more credits in the IR, neither translated nor extracted into
  entities ("Strivon", "Ash", "Geoffrey_"). Tests on versioned minimal excerpts ("The
  translator nodded." kept; repetition 20/20 detected, 2/20 not; idempotency of `clean`).
  Probe **V-14** (precision/recall of the detection).
- **E-5 - author notes** *(delivered 04/11)*: persist `Chapter.author_notes` (table, migration), web UI, not
  translated by default, "Notes section" export option; `author_note` rules per source profile.
- **F-7 - adaptive translation windowing** *(delivered 04/11)*: a priori splitting beyond an estimated threshold of
  output tokens (model `plan_judge_batches`), **division fallback** on `LlmTruncatedError`,
  intra-chapter continuity overlap, `context_hash` per sub-window, `complete_resilient`
  as for the scene. A long chapter must no longer fail entirely.

### J4 - Batch E: typography per profile, titles, profiles, export

> **Delivered 04/11/2026** (E-1/E-2 outside `fr`, E-4, E-6, E-7, prompt indicator):
> migration `0024` (`work_metadata` + `translations.prompt_fingerprint`); the
> "metadata" step is a sub-time of the `translate` stage (local/jobs) **and** a
> `work_metadata_activity` of the durable workflow; the `ratio_bounds` of the E-6 profiles are
> provisional (V-7 calibration).

- **E-1** `TypographyProfile`: profiles `en`, `es`, `de`, `it`, `ru`, `ja`, `zh`/`ko`; `other` =
  **declared** identity; title case `sentence | title`, `dialogue_style quotes | dash`.
- **E-2** Split (D-Q5) applied to `fr` (delivered) then to the other profiles. Settled points:
  spaces before `: ; ! ?` and `»` = deterministic **by normalization then insertion** (guards:
  `://`, `\d:\d`, numbers, markup, code); quotes/apostrophes/suspensions/dashes = deterministic;
  **title case** = convention carried by the profile (`fr` keeps `title` by default, behavior
  specified and tested); **`1,234` kept** (documented decimal ambiguity) - the meaning falls to the LLM
  + `check_numbers`; **ordinals**: English residue only, `1re` only if the gender is
  known (batch C), otherwise untouched + `warning`; **dialogue dash** = profile decision, the
  post-processing converts; proper names/terms/register = LLM + bible (`check_names`).
- **E-3** Per-profile idempotency (already parameterized on the registry) + golden files per profile.
- **E-4** Translated titles: `title` segment (without renumbering existing segments - invariant 1),
  translated with the bible, judged, hashed; work/author title via a "metadata" step;
  chapter label from the target profile (`chapter_label`), generic fallback `#N`; DC description
  and glossary per profile. Migration: `title` segments created on re-ingestion or by command.
- **E-6** Declarative profiles `ko`, `ru`, `de`, `es`, `it`, `pt` (chaptering, `politeness` T-V,
  `term_rules` with inflections, `dialog_quotes`, `script`, `typography`, ratios per family); `other`
  = fallback with visible warning; a profile enters the registry with a minimal test set.
- **E-7** EPUB: hierarchical TOC (arc -> chapter), JSONL with `context_hash`, model, status,
  decision author.
- **Review screen**: "produced by an earlier version of the prompt" indicator (section 2.3).

### J5 - Pre-pass v2 *(a single extraction schema change)* - **delivered 04/11**

Groups C-1/C-2, D-2, D-3, D-4, D-5, D-6; **a single replay** of the pre-pass for works already
processed. Nullable migrations, without backfill.

*Delivery note (J5, 04/11):* the whole scope below is in place. **C-1**: extraction
schema extended (`gender` + `gender_evidence`, `disambiguator`, `alias_of`, `honorific`,
`self_refs`, `statut`/`camp` of facts) in `models/prepass.py`, `prompts/v5/extract.md/.json` and
`format_extract_prompt` (placeholders `__GENDERED_SOURCE__` / `__HAS_GRAMMATICAL_GENDER__`, flags
`LanguageProfile.gendered_source` / `.has_grammatical_gender`, `other` fallback = do not guess).
**C-2**: table `person_markers` (append-only: gender votes, self-designations, honorifics),
`entities.gender` + `gender_from_chapter` reduced by `reduce_gender` (majority vote weighted by
the evidence - source evidence x 2; an explicit transition prevails at date). **D-2**:
`languages.compact_form_key` (Latin keeps spaces/apostrophes: "Ma Ry" != "Mary"; han/kana
erase: "林 黛 玉" == "林黛玉"), `AliasIndex` with word boundaries (`source_language` = rule
of the source profile, fallback by script of the form) - "Han" != "Hannah" in the index and no longer
even a merge candidate (containment bounded by the word). **D-3**: `_alias_messages` and `_validate_type`
carry 2-3 `segment_id` excerpts + the already-extracted relations/facts; validation by **batches**
(`AliasBatchResolution`, `_VARIANT_BATCH_SIZE = 10`) at full coverage - the cap 100 has
fallen, the **remainder** (pairs without verdict) is counted (`ResolvedEntities.reliquat`, summary A-8);
length threshold per script (`TermRules.variant_min_len`); `variant_cap` probe adapted (structural
remainder, threshold 0). **D-4**: `EntitySplit` (LLM validation of homonym split on
divergent disambiguators), **dated** link `entities.alias_of` + `alias_of_from_chapter` (the date
is the revelation chapter, never the first occurrence - both entities remain distinct,
no merge; H3 test extended). **D-5**: `CharacterFact.statut`/`camp`/`supersedes_ids`, fold
periodic `fold_facts` (beyond `models.bible.FACT_CARD_LIMIT = 8`: dated digest of the
largest chapter folded, contradictions -> the survivor is kept, `FactFold`), card bounded at
read (`_facts_a_date`). **D-6**: style guide on stratified source excerpts
(`source_excerpts`, `segment_id`), `StyleGuideContent.idioms_fixed_expressions` +
`address_and_names`, neutral prompt (no more hardcoded zh/ja rule), tolerant reading of the old
`chengyu` key. `CONTEXT_RENDER_VERSION` -> 4 (campaign 1). Migration: `0025` (`entities.gender`,
`gender_from_chapter`, `disambiguator`, `alias_of`, `alias_of_from_chapter`,
`character_facts.supersedes_ids`/`statut`/`camp`, table `person_markers`) + SQLite replay of
`0024` (`translations.prompt_fingerprint`, column delivered without fix) in
`SQLITE_COLUMN_PATCHES`. Remaining for J6: gender rendering (`entity_refs.gv`, C-3), agreement QA (C-4),
consumption of the `alias_of` link in rendering and index (D-1).

- **C-1 extraction schema**: `ExtractedEntity.gender in {masculine, feminine, neuter, plural,
  unknown}` + `gender_evidence` (source fragment); `ExtractedAddress.honorific`; `ExtractedSelfRef`
  (self-designation 俺/僕/私, "je"/"moi" with register); `prompts/v5/extract.md/.json`
  parameterized by `gendered_source` (source) and `has_grammatical_gender` (target); "do not guess:
  `unknown` rather than invent".
- **C-2 persistence**: `entities.gender` + `gender_from_chapter` (transitions); person
  markers append-only; reduction by **majority vote weighted by the evidence** (an explicit
  transition prevails at date); `auteur in prepass | human | inherited`.
- **D-2 source-aware alias index**: word boundaries of the **source** profile after the automaton
  (scripts with spaces); substring kept for scripts without spaces; extraction of **all
  inflected surfaces**; `_compact` no longer removes apostrophes or internal spaces in Latin;
  tests: "Han" != "Hannah", "Ma Ry" != "Mary".
- **D-3 merges with context, without a silent cap**: 2-3 excerpts (`segment_id` + short text)
  and already-extracted relations/facts in `_alias_messages` and `_validate_type`; cap 100
  replaced by **batch** processing with a **remainder summary** (A-8); length threshold per
  script. The `variant_cap` probe is adapted (remainder measurement).
- **D-4 homonyms, evolving titles, **identity revelation** (Q10)**: `disambiguator` field;
  same-name conflict / divergent contexts -> LLM split validation (`split`); **dated
  `alias_of(from_chapter)` link**: the date of an alias merge ("the old beggar" = "the Emperor")
  is the **revelation** chapter, not the first occurrence of the surface. Fixes the current
  defect: `Alias.from_chapter = min(chapters)` and `Entity.revealed_at_chapter = chapters[0]` are
  first appearances, so D-1 does not close this case. The H3 test is extended to this semantics.
- **D-5 bounded date-based cards**: cap of `K` facts per entity, periodic fold, `supersedes`
  for contradictory facts from the pre-pass; `statut`/`camp` fields.
- **D-6 style guide on excerpts**: 3-6 stratified source excerpts (`segment_id`) in addition to the
  summaries; `chengyu` -> `idioms_fixed_expressions`; `address_and_names` field; neutral rendering;
  tolerant reading of old guides.

### J6 - Context assembly and rendering *(campaign 1: raises `CONTEXT_RENDER_VERSION` to 5)* - **delivered 05/11 (excluding D-9)**

- **C-3 rendering and hash**: entity line `genre : féminin` / expected pronouns; `entity_refs` gains
  `gv` (gender version); **directed** address matrix (`A -> B : vous`) with range and level
  (`familier/neutre/respectueux/honorifique`) beyond T/V (P9).
- **C-4 agreement QA**: optional deterministic check when the target has gender (markers per
  target profile: pronouns, determiners, participles); starts `warning`, promoted to `blocking` by probe
  (section 2.2). **C-5** web UI: editable gender (`auteur="human"`, invalidation), "N entities
  of unknown gender" indicator. **C-6** `translate-constraints.md`: respect provided gender/pronouns.
- **D-1 (remaining)**: consume `alias_of(from_chapter)` (D-4) in rendering and index; `present`
  filtered on revelation, not only first occurrence.
- **D-7 summaries**: truncation **by the head** (never the end of the arc); **arc-end state**
  structured (address matrix + retained facts + active entities) injected at the start of the next arc
  (invariant 8: starting point of parallel arcs); proportional work-summary cap;
  visible mechanical `bound_summary` fallback (A-8).
- **D-8 core and prefix budget**: composite criterion (distinct chapters x type weight,
  priority `role == protagonist`); lines with aliases and strategy; **prefix budget** in tokens
  (guide + work summary + series summary + core) with **deterministic degradation** (peripheral
  core first, then summaries) - never silent truncation.
- **D-9 new-entity discovery** ("delta" phase at arc end; subsumes the old C3.4).
  **Invariant conflict arbitrated**: invariant 2 (bible "continuously enriched") vs invariant 8
  ("frozen bible v0") contradict each other only if the delta modifies the bible *while* an arc
  batch reads it. Arbitration: the delta runs **between** two arc batches and at end of run; the
  arcs of a batch start from the **same** version; discovered entities are append-only
  (`auteur="delta"`), modify no existing decision; `invalidate_stale` marks only the
  chapters whose window **contains** the new form (the `context_hash` carries only the
  `present` entities); a `delta` entity remains **undecided** until the `namer`.

*Delivery note (J6, 05/11):* the scope is in place **excluding D-9** (the delta discovery
mechanism remains to be designed - see CHECKLIST). **C-3**: entity line `genre :` + `pronoms
attendus` (**date-based** regime via `models.bible.gender_at_date`: markers <= N, human decision
without vote, fallback to the regime column; strict anti-spoiler), `entity_refs` gains `gv`
(digest of the rendered line - key **only if** rendered) and `ao` (dated alias link), plus `t` (rendered
type); **directed** address matrix (`A -> B : form used by A toward B`) with level
(`ExtractedAddress.niveau` extracted, `address_matrix.niveau` - P9, migration `0026`). **C-4**:
`check_gender_agreement` (markers per target profile `GenderRules` - fr: subject pronouns +
participles with the verb etre; other targets inert pending calibration, never an approximate
marker), `warning` by default (`blocking` promotion subject to measurement), contrastive
bench **V-15** (`test_gender_agreement_cases.py`, precision = recall = 100 % on the envelope,
half-error "il est venue" = documented FN). **C-5**: `edit_gender` (marker
`auteur="human"` append-only - never re-settled, guard in `persist_entities`), route
`PATCH .../entities/{id}/gender`, web UI selector + "N entities of unknown gender" indicator.
**C-6**: `translate-constraints.md` (respect provided gender/pronouns). **D-1 (remaining)**:
`alias_of(from_chapter)` **consumed** - line `identité : alias de X (révélé au chapitre N)` from the
revelation, `present` extended to the target at revelation (not before); H3 test extended. **D-7**:
shared truncation **by the head** (`languages.truncate_head` - `_clip_summary` and
`bound_summary`, never the end of the arc), **arc-end state** derived from the bible at the end date
(active entities bounded by the composite criterion, retained cards, matrix) injected into the
arc block of the next arc (invariant 8), **proportional** work-summary cap
(`WORK_SUMMARY_CHARS_PER_ARC`), **measured** `bound_summary` fallback (`FoldOutcome.dropped_chars` ->
`PrepassResult.summary_chars_dropped`). **D-8**: composite core (`ENTITY_TYPE_WEIGHTS`, priority
`role == protagonist` - `entities.role` reduced at pre-pass, migration `0026`), lines with aliases
and strategy (the `core` refs digest the rendered line), prefix budget `PREFIX_BUDGET_TOKENS`
with deterministic degradation (peripheral core first, then summaries) and **visible notes**.
**F-8 first clause (drawn from J7)**: the fallback to the source of continuity is labeled
`(source non traduite)` (`window_tail`/`last_translated` carry `(id, texte, traduit)`).
`CONTEXT_RENDER_VERSION` -> 5. *Doctrine*: the arc-end state has **no** migration - derived
from the bible (single source, invariant 3), its `arc_state` ref digests the rendered text (invariant 6
exact, without over-invalidation; same for `gv`/`ao`) - the "J6 migration" slot of the table in section 8 is
consumed by `niveau`/`role` (`0026`). The second clause of F-8 (omit the verbatim on the first
pass) remains for J7; D-9 is delivered separately (note below).

*Delivery note (D-9, 05/11):* **entity delta discovery** is in place. Two channels:
(1) **scene speakers** - the non-trivial `speakers[].entity` are collected during
translation and the seam (`ChapterResult.delta_speakers`; the surface rendering of unattached
speakers will come with F-2); (2) **delta extraction sweep** - a light `extractor` call per
batch chapter (`prompts/{version}/delta-extract.md`, mirror schema `delta-extract.json` <->
`DeltaExtraction`, idempotent by idempotency key, temperature 0), diffs against the known
forms (`prepass.delta.candidate_entities`, compact keys). **Semantics**: append-only
(`auteur="delta"` in `version` 1 - never a jump of the aggregated `bible_version`, hence no phantom
stale), dated by **source text sweep** (`form_usage` - same matching as presence
detection: the anti-spoiler is exact), no decision written (undecided until the `namer`),
no variant merge (like the pre-pass remainder). **Protection**: `delta` entities and
aliases survive any re-derivation (`persist_entities`: pruning and `protected_forms`, same
regime as `inherited`). **Orchestration**: `run_delta_phase` at each batch boundary of
`BookWorkflow` ("between two batches and at end of run" - the sweep of each batch runs at its
boundary, last included; the arcs of a batch start from the same version) and at end of local
run (a single batch) - then `invalidate_stale` marks only the windows whose text contains the
new form. **Without migration** (the provenance fits in the existing `auteur` column);
`CONTEXT_RENDER_VERSION` unchanged (no label or rendering constant touched). Visible summary:
`DeltaPhaseResult` (sweep failures announced, never blocking - A-8), `BookSummary.delta_entities`,
`TranslationResult.delta_new_entities`. **Assumed gaps**: (a) no variant merge - an
unresolved form becomes its own entity (later arbitration by the `namer`/the merge
tools; doctrine "never automatic merge"); (b) the scene channel is worth only the forms
actually emitted by the analyst - their rendering for unattached speakers is F-2 (J7);
(c) the scenes of skipped windows (idempotent replay) are not reviewed - the sweep covers the
chapters, not the scenes.

### J7 - Batch F: prompts, scene, repair *(campaign 2)*

To be measured by ablation **one sub-step at a time** so the gains can be attributed.

- **F-1** `translate.md` + `translate-constraints.md`: blocks parameterized per profile (fidelity/
  naturalness arbitration, voice and tense, dialogues via `TypographyProfile`, onomatopoeia, idioms
  "adapt vs gloss according to `intent`", humor, poetry, system messages, thoughts, titles and short
  segments, intended repetitions, gender/pronouns); `__DIALOGUE_RULES__`, `__IDIOM_RULES__`,
  `__NARRATIVE_TENSE__` filled by the profile. - **delivered 05/11** (note below).
- **F-2** explicit instruction on `intent` preserve/adapt/gloss and per-speaker politeness;
  enumerated `Speaker.politeness`, aligned on the address matrix; unknown `speakers[].entity` ->
  delta candidates (D-9). - **delivered 05/11 evening** (note below).
- **F-4** `scene_prefix` includes at least `voice`/`tense`; remove "No style guide".
  - **delivered 05/11 evening** (note below).
- **F-5** `build_repair_messages`: stable prefix, scene, continuity, **neighborhood** (+/-2 segments
  with their current translation); `retranslate_segments`: "another formulation, same fidelity"
  rather than `issues=[]`. - **delivered 06/11** (note below).
- **F-6** a defect without `segment_ids` no longer causes repair of the whole window:
  deterministic attribution to the most likely segment or `warning`. - **delivered 06/11**
  (note below).
- **F-8** the continuity block **labels** "source non traduite" when N-1 is absent (or omits
  the verbatim on the first pass); the arc-end state (D-7) primes the arc.
  - **delivered 06/11** (note below).
- **F-9** `is_hard_window`: **proportional** escalation (share of `poem`/`system` segments);
  `scene.risk_segments` can escalate the initial pass through a second targeted call; `POEM`/`SYSTEM`
  heuristics moved to profile rules (`SegmentRules`); temperature **per role**
  (`RoleConfig`, checked with the thinking mode). The `hard_window_rate` probe is adapted.
  - **delivered 06/11** (note below).
- **F-10** `PolitenessRules` extended to morphological T-V profiles (es, de, it, ru, pt); rendering
  "MATRICE D'APPEL" and markers read from the **target** profile; no more hardcoded T/V in
  `pipeline.py`. - **delivered 06/11** (note below).

*Delivery note (F-1, 05/11):* the **shared constraints fragment**
(`prompts/{version}/translate-constraints.md`, included by `translate.md` **and** `repair.md` -
R7/F2: repair follows the same rules) now carries twelve **rule blocks per subject**,
filled by the **target** profile at formatting (`pipeline._format_prompt_text` ->
`languages.translate_rule_blocks`): `__FIDELITY_RULES__` (fidelity/naturalness arbitration),
`__NARRATIVE_TENSE__` (voice and tense), `__DIALOGUE_RULES__`, `__ONOMATOPOEIA_RULES__`,
`__IDIOM_RULES__` ("adapt vs gloss according to `intent`" - the block speaks `preserve`/`adapt`/
`gloss`, the vocabulary of `SceneReference.intent`), `__HUMOR_RULES__`, `__POETRY_RULES__`,
`__SYSTEM_RULES__`, `__THOUGHTS_RULES__`, `__TITLE_RULES__`, `__REPETITION_RULES__`,
`__GENDER_RULES__`. **Profile-derived** (never duplicated in text): dialogues read
`TypographyProfile.dialogue_style` (quotation marks `« … »` / `“ … ”` / `「…」` depending on the target, or
em dash for the dashed targets es/ru; quoted targets output in neutral
straight quotes, typography being applied in post-processing, and an identity target has
no post-processing) and gender reads `has_grammatical_gender`
(the pronoun/determiner/participle agreement rule exists only for a target with grammatical
gender). **Written per subject**: `TranslateRules` (fields with generic defaults valid
for any target, empty field = block removed); the reference profile `fr` overrides
`narrative_tense` (narration in past tenses - Chinese does not mark tense: the target
fixes the narrative tense, the style guide prevails if it sets voice and tense). The blocks
depend only on the **target** (never on the source). **Invalidation**: without migration or rise of
`CONTEXT_RENDER_VERSION` - the blocks live in the **prompt**, covered by `prompt_fingerprint`
(invariant 6: any edit of `TranslateRules` or the fragment re-keys translation/repair;
`production_prompt_fingerprints` sees the same formatted texts). Assumed gap: the subjects not
yet tooled on the scene/segment side (thoughts, system messages) are not distinguished by
`SegmentType` - the block remains generic as long as the typing does not expose them (F-9). Tests:
`tests/unit/test_translate_rules.py` (token <-> block mirror, typography/gender derivation,
fr override, no bare token to the LLM for any profile, v1-v4 frozen).

*Delivery note (F-2, 05/11 evening):* the **scene reading** is binding (T2).
Three parts. (1) **Instructions**: the shared fragment `translate-constraints.md` (R7/F2:
translation **and** repair) carries the reading instruction of the SCENE ANALYSIS block -
the `intent` of each reference is binding (`preserve` keep the source
form, `adapt` transpose into the target culture, `gloss` render with a brief gloss;
exact vocabulary of `SceneReference.intent`) and the register of each reply follows the
**per-speaker politeness** (the provided address matrix prevails); `scene.md` describes the same
vocabulary on the analyst side. (2) **enumerated `Speaker.politeness`**: `Literal` aligned on the
vocabulary of the address matrix - canonical T-V forms `tu`/`vous` and levels
`familier`/`neutre`/`respectueux`/`honorifique`, `unknown` fallback (never a decision) - the
strict schema sent to the model carries the enumeration (guided decoder), and the structured output
rejects free text outside the vocabulary. (3) **Unattached speakers -> delta candidates**:
`Speaker.entity` carries the **surface form** read in the source when the speaker attaches
to no alias (`unknown` only if no form is readable); these surfaces
are captured by the scene channel of D-9 (`speaker_observations` -> `candidate_entities`),
closing gap (b) of the D-9 note. *Invalidation*: without migration or rise of
`CONTEXT_RENDER_VERSION` - `scene.md` and the fragment live in the prompts, covered by
`prompt_fingerprint` (`scene_key` includes the content fingerprint of `scene.md`: any
in-place edit replays the analysis; `production_prompt_fingerprints` sees the same formatted
texts). Tests: `tests/unit/test_scene_reading.py` - politeness vocabulary
accepted/refused, enumeration in the strict schema, instructions present in `scene.md` and the
shared fragment (rendered in `translate.md` **and** `repair.md`), unattached surface ->
delta candidate.

*Delivery note (F-4, 05/11 evening):* the analyst receives **narrative voice and tense** (T4). The
scene prefix now carries a "NARRATIVE VOICE AND TENSE" excerpt (`voice`/`tense` facets
of the style guide - "at least voice/tense"), at the head of the prefix instead of the full guide:
the guide remains reserved for the translator and the judge (R12/F10 preserved for the rest - the ~1 370 tok
measured useless on the analysis side remain so), and the "No style guide" mention is removed from
`scene.md`. *Key framing*: the `scene_payload` carries the **content fingerprint** of the rendered
block (`vt`, same regime as hashed quotes) - an edit of `voice`/`tense` re-pays
the analysis (the scene message changes), an edit of the other facets of the guide does not (message
identical, R12/F10: the "no re-payment for an identical message" optimization is
preserved). `CONTEXT_RENDER_VERSION` **5 -> 6** (F-4): the rendering changes of campaign 2
rise **cumulatively** in this version - F-8 will not rise to 7 (re-translation is
grouped at the end of campaign 2, no intermediate change needs a distinct key).
Tests: `tests/unit/test_context_render.py` (voice/tense excerpt rendered or omitted, `vt` coverage,
facets outside the message stable), `tests/unit/test_scene.py` (scene message, scene key on
voice/tense edit).

*Delivery note (F-5, 06/11):* the **guided attempt** carries the full frame of the translation
pass (T5). (1) **Message**: `build_repair_messages` injects the **scene analysis** (the same
`scene_to_text` block as translation, after continuity) and extends the **neighborhood to +/-2
segments** with their current translation ("do not modify") - stable prefix, arc, entities and
continuity were already in place (v2). (2) **Goal**: `goal="reformulate"` for
`retranslate_segments` (W4) - "another formulation, same fidelity" instead of "Fix
ONLY the listed segments"; `goal="repair"` (default) keeps correction for the QA
rounds and the second chance. (3) **Keys (invariant 6)**: `ATTEMPT_MESSAGE_VERSION` **2 -> 3**; the
material of `_attempt_key` now carries `goal:{...}` and the **content fingerprint of the rendered
scene block** (`_scene_block_fingerprint`, same regime as `judge_key`/B-7) - correcting and reformulating
are two requests, two scene analyses are two messages: never a replay. (4) **Wiring**:
the QA loop and the second chance pass their scene (already in hand); `retranslate_segments`
calls `analyze_scene` (replayed from the `scene_key` cache - zero LLM call when the window has already
produced it) and wires the scene to its publication QA (deterministic + judge, including the
re-judge) - `judge_key` covers the scene block, no invariant 6 hole. *Counters*: the W4 flow
counts one more `analyst` call in the tests (`test_review.py`, updated and documented) -
in production it is replayed from cache for an already-translated window. *Decision (02/12, invariant 6)*:
the neighboring translations rendered in the message enter the attempt key - stable
fingerprint of the neighboring IDs actually injected and of the hash of their rendered text
(`_neighbor_fingerprint`, neighborhood +/-2, faulty segment excluded), never the raw text. An edit
of a neighbor replays the attempt; a segment outside the neighborhood (or from another chapter) does not replay
it. Assumed re-key: existing attempts produced without this fingerprint are no longer served. Tests: `tests/unit/test_repair_frame.py` (scene block
ordered/omitted, +/-2 neighborhood and its bounds, faulty segment never a neighbor, goals `repair` /
`reformulate`, key material `goal` + scene); updates: `test_translation_pipeline.py`
(extended key material), `test_review.py` (call counters).

*Delivery note (F-6, 06/11):* repair is **local** (T6). `qa/routing.repair_targets`
replaces the "global defect -> repair the window" fallback of the QA loop: **localized**
defects name their segments (unchanged); a defect **without a segment** (judge issue without
a valid ID, global check without a named suspect) no longer widens the target to the window - without any
localized signal, it is attributed to the deterministic **likely loci**, the risk segments of
the scene analysis present in the window (declared before translation; the attribution never relaunches
an LLM call); without a locus, the defect degrades to `warning`: no repair, the window
publishes `flagged` with its score (never systematic rewriting - invariant 5).
*Settled decisions*: (a) "the most likely segment" = the risk segments of the scene
(the only deterministic probability already available, declared at date by the analyst); (b) a
localized signal suffices and **never** widens to the loci; (c) a `minor` alone never targets
(B-6 graduation); (d) `_sc_targets` (second chance) and the `segment_statuses` flagging (B-3:
unlocatable verdict -> whole window flagged) remain **unchanged** - B-3 concerns
publication statuses, not repair targeting, and its whole-window fallback is
almost unreachable; the F-6/B-3 tension on the second chance remains to be settled if campaign 2
reveals it. Tests: `tests/unit/test_repair_targets.py` (localized targets, attribution to the loci and
window order, warning without locus, `minor` alone) and `test_translation_pipeline.py` (persistent
unlocalized defect -> two rounds targeting the only locus, neighbors read-only, never the
window; without locus -> `repair_attempts == 0`, `flagged` publication).

*Delivery note (F-8, 06/11):* **continuity** is complete (T7). Clause 1 ("source non traduite"
label) and the arc priming by the D-7 arc-end state were delivered with J6;
**clause 2** arrives here: on the **first pass** - no segment of the neighborhood is yet
translated (N-1 in progress, parallel arcs) - the "Last translated lines (verbatim)" section
is **omitted entirely**: bare source does not help style continuity and has no place
in a "translated" block. The **mixed** case (partially translated neighborhood) remains shown, a
fallback labeled `(source non traduite)`: the two clauses coexist, never a fallback presented as
a translation (invariant 3). *Settled decision*: "first pass" = the state where nothing is
yet translated before the window - the only split where the two clauses of the plan stay alive
(the clause 1 label cannot disappear). *Version doctrine*: change of
rendering, but `CONTEXT_RENDER_VERSION` stays at **6** (cumulative rises of campaign 2, note F-4:
re-translation is grouped at the end of the campaign - no corpus at scale is translated yet,
the F-4 rise already invalidates everything). Tests: `tests/unit/test_assembler.py` (omission on the first
pass; labeling of the mixture unchanged); the D-7 priming remains pinned by
`tests/unit/test_arc_end_state.py`.

*Delivery note (F-9, 06/11):* four parts, one commit per part for the ablation. (1) **Proportional
escalation**: `hard_segment_share` replaces the "one segment suffices" signal; a window is
difficult from `HARD_WINDOW_SHARE` = 0,2 of `poem`/`system` segments (pre-registered threshold,
section 6.3), and escalates by **two steps** (top of the role ladder) from 0,5; a localized
risk note is always worth one step. `escalate_effort` gains `steps`; the
`hard_window_rate` probe follows the production rule and counts the removed isolated signal (`below_share`).
(2) **Scene risks**: the analysis arrives after context assembly, so the escalated spec cannot
enter the `context_hash` of the initial pass - the risk segments are re-translated
by a **second targeted call** (`goal="reformulate"`, key namespace `scene_risk`) before QA, with
the actual provenance of the published text (`repaired_rows`: escalated spec and line key). (3) **Typing
per profile**: `SegmentRules.poem_max_chars` carries the last heuristic still hardcoded (length
of a poetry line); the profile decides the typing, the generic code knows no script
pattern. (4) **Temperature per role**: `RoleConfig.temperature` (nullable) and
`llm_roles.temperature` (migration 0027); `DEFAULT_ROLE_TEMPERATURES` sets the translator and the
second chance to 0,2 (historical behavior), the other roles remain at 0,0; a configured value
enters the `spec` (invariant 6), and `llm.client._request_temperature` keeps the guard of
reasoning models (temperature forced to 1 while thought is active). Web UI editing (field
"Temperature", impact preview, removal = role default). *Invalidation*: the `spec` of the translation
roles gain `temp:0.2` and escalation changes steps on some windows - corpus to
re-process, grouped at the end of campaign 2 like the rendering changes; `CONTEXT_RENDER_VERSION`
stays at **6** (no `_block_*` modified). Tests: `test_assembler.py`, `test_roles.py`,
`test_probes.py`, `test_repair_frame.py`, `test_translation_pipeline.py`, `test_segmenter.py`,
`test_config_store.py`, `test_llm_client.py`, `test_llm_config.py`.

*Delivery note (F-10, 06/11):* the morphological T-V profiles already carried their markers
(E-6, `_DE/ES/IT/PT/RU_TU_RE` and `_VOUS_RE`, `ko` included); the rest was the **rendering**. The
`__POLITENESS_RULES__` block (included by `translate.md` and `repair.md`) becomes `# - MATRICE D'APPEL
(<langue cible>)`: the roles are iterated on `PolitenessRules.markers`, the displayed forms read
in `PolitenessRules.forms` (default: the canonical label), and the canonical label is
recalled in parentheses only if the displayed form differs (`de`: "du" (tu) / "Sie"
(vous)). A profile without T-V distinction (`en`, `zh`, `ja`, `other`) removes the token; `pipeline.py`
no longer contains any hardcoded pair of forms. The QA/audit markers already read the
target profile (F-2/E-6), the extraction prompt too (`__T_V_LABELS__`). *Invalidation*: the prompt
text changes -> new `prompt_fingerprint`, re-translation grouped at the end of campaign 2 with
F-8/F-9; `CONTEXT_RENDER_VERSION` stays **6** (no `_block_*` modified). Tests:
`test_prompt_formatting.py` (rendering de/es/it/pt/ru/ko, removal outside T-V), `test_repair_messages.py`.

### J8 - Batch G: audit, drift, closed loop *(completed 06/11: G-1 -> G-4 delivered)*

- **G-1** audit -> `AuditFinding.segment_id` -> targeted `invalidate_stale` -> `retranslate_segments` ->
  re-audit; `audit_max_rounds` = 2, stop if gaps no longer decrease; budget aggregated with the
  seams (A-5); **persisted** results (`audit_findings` table: round, type, segment, status).
  **Closes the known gap on invariant 8.**
- **G-2** **stylistic drift** audit: deterministic stylometric statistics per arc and
  chapter (sentence length, dialogue rate, source/target ratio, lexical richness,
  punctuation) compared arc to arc (bounded z-score) + sampled LLM audit (end of arc N-1,
  start of arc N + style guide -> tone/register verdict); thresholds fixed before measurement;
  `AuditFinding(type="style_drift")`. Subsumes the old "staleness threshold" of C3.3.
- **G-3** T/V and names audit aligned on the **date-based** and **per-segment** rules (same function
  as the prompt and the QA).
- **G-4** only `blocking` gaps reopen a translation; `warning` are reported.

*Delivery note (G-1, 06/11):* `factory/audit/closed_loop.py` runs the loop
`audit_work` -> `blocking` targets carried by a `segment_id` -> `retranslate_segments` ->
re-audit. `AuditFinding.severity` (G-4) is derived from the type: `term_variant`/`tu_vous`
are `blocking`, `new_entity` remains `warning` (a re-translation does not decide a term);
a `blocking` without a segment (aggregated T/V) is reported as long as G-3 does not localize it.
Invalidation is **per segment** (`audit/invalidation.mark_segments_stale`, called by
`retranslate_segments(invalidate=True)` just before publication): the `F-7` group
keeps its hash, only the targeted lines become `stale`, the chapter is never
invalidated as a block. `Settings.audit_max_rounds` (2, pre-registered section 6.3; 0 = correction
disabled, the G-2 stylistic audit remaining active) bounds the rounds; the loop stops as soon as
the number of `blocking` gaps no longer decreases (`stop_reason`
`clean|reported|max_rounds|no_progress|disabled` - `reported` signals an unlocalized `blocking`,
e.g. aggregated T/V pending G-3). Each round is persisted in `audit_findings`
(migration `0028`: `round`, `kind`, `severity`, `entity_id`, `segment_id`, `details`, `status`
in `open|reported|repaired|remaining`). The correction calls carry the run
`audit-{work_id}`, aggregated in the budget with `translate-`/`seam-` (A-5) and in the per-work cost of the
web UI. The audit no longer being read-only, `STAGE_CONFLICTS["audit"]` locks it like
`translate`. Tests: `test_arc_audit.py` (severity/targets), `test_m4.py` (effective correction and
stop without progress), `test_rename.py` (lock matrix), Temporal path unchanged
(`arc_audit_activity` calls the same loop).

*Delivery note (G-2, 06/11):* the audit is completed by two tiers in
`factory/audit/style.py`. (1) **Deterministic**: per chapter then per arc, average sentence
length, dialogue share, target/source ratio, lexical richness (Herdan) and punctuation
density, with tokenization per target profile (`space_aware`: words; CJK: characters).
The arcs are compared by **bounded** z-score (|z| <= 3, `style_drift_z` = 2,5,
`style_drift_min_arcs` = 3); an `AuditFinding(kind="style_drift")` `warning` is emitted per drifting
arc, without `segment_id` - a drift is investigated (style guide, editorial decision), it
is not re-translated automatically (G-4). A single outlier reaches 2,5 only from 8 measured
arcs (z = sqrt(n-1)); below, the LLM tier remains the only signal. (2) **Sampled LLM**:
at arc boundaries (end N-1 / start N), the `analyst` role compares the translated excerpts to the
style guide and returns a structured verdict (`drift`, `severity`, `observations`, `confidence`);
the sampling is deterministic and bounded (`style_audit_max_pairs` = 8, `_segments` = 3,
`_min_chars` = 200). The idempotency key carries the prompt fingerprint
(`prompts/v5/style_audit.md`), the guide version, the model and the IDs/hashes of the excerpts
(invariant 6); the run remains `audit-{work_id}` (A-5 budget). `audit_work` remains a **read**
(the audit view of the web UI triggers no LLM call); the LLM tier lives in
`run_audit_correction` and is cut by `style_audit_enabled=False` (the orchestration scenarios
that count calls disable it). LLM verdicts are `warning` persisted in round 0
(`audit_findings`) and reopen no translation. Tests: `test_style_audit.py` (metrics,
z-score, sampling, keys, determinism), `test_m4.py` (LLM verdict = persisted warning,
no re-translation). Adding the audit prompt touches no translation prompt:
`CONTEXT_RENDER_VERSION` remains 6 and no invalidation is required.

*Measurement (02/12/2026, `eval/style-drift-interval`):* wpilot and wwitness are
single-arc (1 arc each); the production interval (arc boundaries) is therefore
inert (`style_drift_min_arcs` = 3): 0 sample, 0 LLM call, no z-score.
Auxiliary measurement per chapter, same bounds (8/3/200): wpilot n = 20,
max |z| = 2,455488 (dialogue, ch. 6), 0 drift; wwitness n = 3,
max |z| = 1,410601, 0 drift. Sampled LLM audit (role `analyst`,
`prompts/v5/style_audit.md`, `xiaomi/mimo-v2.6-pro`, thinking on): 10 calls,
0,0113135598 USD, 2 `minor` verdicts (wpilot ch. 14->15, confidence 0,55;
wwitness ch. 1->2, confidence 0,72) as `warning`, without re-translation. Limit:
the arc interval is not exercised on these single-arc corpora; the chapter measurement
reuses the arc-boundary prompt and does not amount to validation of the production
interval. Artifacts: `artifacts/style-drift/2026-12-02.json` (outside git).

*Delivery note (G-3, 06/11):* the audit is now **dated** and **localized per segment**.
`audit_work` builds, per chapter, the same context as assembly
(`_present_entities_at_date` -> revealed entities, visible aliases, dated `alias_of`) and the same
decision map (`_decision_by_entity` -> `valid_from_chapter`/`valid_to_chapter`, highest
version); these filters are passed to the checks. `check_term_variants` no longer judges an
entity with a future decision or an unrevealed alias (no more false gaps on date-based
names); `check_new_entities` flags an entity only from its revelation and carries the
`segment_id` of first appearance (warning, never reopening). `check_tu_vous` applies
the address matrix **in force in the chapter** (`_address_rules_a_date`, the function of the prompt and
of the QA) and the QA violation predicate (`_tu_vous_violates`); each faulty segment
becomes a `blocking` finding with `segment_id` (reopenable by G-1), instead of an aggregate
without a target. The audit does not have the scene analysis: a rule is applied only to segments where
both entities of the pair are detected (never to the whole chapter), which bounds false
positives without fine attribution. Tests: `test_arc_audit.py` (date-based decision, unrevealed alias,
dated rule, per-segment localization), `test_m4.py` (closed loop: a targeted `tu/vous` gap
is re-translated then disappears, `repaired` round persisted).

*Delivery note (G-4, 06/11):* the selection is centralized in
`factory/audit/findings.py` (`FINDING_SEVERITY`): `term_variant`/`tu_vous` = `blocking`,
`new_entity`/`style_drift` = `warning`, **unknown type = `warning`**. `AuditResult.blocking_targets`
keeps only the `blocking` carrying a `segment_id`; a `blocking` without a segment (aggregate)
remains reported (`stop_reason="reported"`). The loop therefore never re-translates a `new_entity` nor
a stylistic drift. Adding a future `blocking` type requires an entry in the map **and** a
selection test (coverage is an explicit test, not an implicit convention). Tests:
`test_arc_audit.py` (unknown type = warning, never targeted), `test_m4.py` (warning-only audit:
`new_entity` persisted `reported`, no re-translation, `rounds=0`).

### J9 - Advanced SOTA: decisions settled on data (ex-C3)

*State as of 27/10/2026 kept as history. **Decision of 02/12/2026**: the tracks are
settled below (two tables, one per family) and, for the retained tracks, opened in
milestones J10 to J12. No track remains open without an owner or an entry criterion. This
decision reopens neither R1 (post-migration attestation `0004`, closed NOT APPLICABLE; see the
`J9/R1` label note in `docs/CHECKLIST.md` section 10) nor the judge panel (D-J19 to D-J29, no eligible
judge; D-J24 changes the calibration reference without closing J9, D-J25 shows that
prompt alignment is not the fix, D-J26 confirms the judge as consultative
opinion, D-J27 sets this consultative opinion as the target production state, D-J28
closes the v7 rubric as negative for eligibility (ECE failure) but positive for the
severity design, without production promotion, and D-J29 closes the post-hoc
confidence calibration as negative without integration); the judge /
human review dependencies are named when they condition an
entry. The question table that follows is a historical state, not a decision; the decisions
are the two tables that follow it.*

**State 08/12/2026**: the v9 revalidation (`3d75408`, `docs/rapport-judge-revalidation-v9.md`)
is **INCONCLUSIVE** according to the frozen rule (`major+` precision 0,098 < 0,10 by 0,002,
95% CI 0,043-0,210; recall 0,385; F1 0,156; 78/78 judge calls, 90 calls / 0,164568 USD);
no code, prompt, threshold or production has changed; the judge remains consultative (D-J27/D-J30)
and **J9/R1 remain open**.

These tracks have **no owner or entry criterion** today. They are frozen until
J1-J2 give a `flagged` rate, a cost and a kappa. Each is either **integrated into a
milestone**, or **set aside by a written decision**:

| Track | Question to settle | Entry condition |
|---|---|---|
| **Source-anchored refine** (ex-C3.1, `translation/refine.py`) | Compatible with invariant 4 ("no systematic stylist pass")? Yes **only** for high-stakes windows, anchored on the source, versioned structured output | baseline MQM and share of `flagged` segments that justify the cost |
| **Style exemplars** (ex-C3.2) | 2-4 source->target pairs chosen per register, **outside `context_hash`**? | gain measured by F-1 ablation |
| **Literary metrics** (ex-C3.3) | literality/diversity, QA-based metric, BWS/ESA protocol | measured human correlation |
| **Independent neural QE** (promised by `architecture.md` section 8.2) | LLM-independent signal (COMET/MetricX family with compatible license) for triage and to detect regressions between annotation campaigns | dev annotated set to validate before any routing |
| **Multi-candidates** (best-of-N, QE/MBR selection) on difficult windows | does it replace the single second chance? cost? | rate of windows resistant to repair |
| **Arc-end card enrichment** (ex-C3.4) | **merged** with D-9/D-5/D-7 | - |
| **Series outside MVP**: inter-work drift audit, series context in `extract`, grouped view, glossary export marking inherited entries | extension of G-2 / D-6 | after G |

#### R&D decisions of 02/12/2026 (quality family)

| Track | Decision | Milestone / order | Prerequisites | Reason and consequence |
|---|---|---|---|---|
| **Independent neural QE** | **Integrate** as a triage and regression-detection instrument, never as routing before validation | **J10 / QE-1** | J1 annotated set (100 zh->fr segments, dev 39 / test 61); COMET/MetricX model with compatible license, independent of the LLM; human review of the set desirable (D-J4 keeps the proxy as reference) | Pre-registered correlation measurement with the labels. Without correlation above the threshold, the instrument remains a report and routes nothing. No impact on `context_hash`, idempotency keys or invalidation. |
| **Style exemplars** | **Integrate** subject to ablation | **J11 / ST-1** | F-1 delivered (05/11); 30 to 60 paired segments; minimum detectable effect announced before the campaign | 2 to 4 pairs per register, deterministic choice by register and `segment_id`. If rendered, they enter `context_hash` and the stable prefix (invariant 6), without exception. Without gain above the minimum effect, the track is stopped and the prompt remains unchanged. |
| **Source-anchored refine** | **Reject** | None (rejected) | None (rejected) | F-5 (J7) is already a targeted repair anchored on the source context and the current translation (scene, continuity, neighborhood) and the second chance remains the sole candidate generator; the A/B measurement of 02/12/2026 gives 0/23 windows at the threshold and a gross gain +0,0097 (95% CI -0,0113..+0,0292). Consequence: `translation/refine.py` is not created; any future request requires a new measurement and a new decision. Invariant 4 preserved. |
| **Multi-candidates** | **Reject** | None (rejected) | None (rejected) | Best-of-N multiplies the cost by N and requires a reliable selector; the single second chance showed no measurable gain and the QE selector is not validated. Consequence: a single second chance, disabled by default; reconsideration only if J10 validates a selector and the second chance candidate is requalified strictly stronger. |
| **Literary metrics** | **Reject** as a QA/routing metric | None (rejected) | None (rejected) | G-2 covers stylistic drift as `warning` (deterministic stylometry + sampled LLM verdict), without re-translation; a BWS/ESA human correlation does not exist and is not planned. Consequence: no routing threshold or metric; non-product research remains possible without code. |

#### Series decisions of 02/12/2026 (series family)

| Track | Decision | Milestone / order | Prerequisites | Reason and consequence |
|---|---|---|---|---|
| **Series context in `extract`** | **Integrate** | **J12 / S12.1** (order 1) | series MVP (P0-P5); new prompt version (number assigned at delivery) + `prompt_fingerprint`; pre-pass replay of the affected works | The series summary is already read through (P3). The addition changes the extraction input: invalidation of dependent artifacts with impact preview, never automatic re-translation (invariant 6). |
| **Inherited glossary export** | **Integrate** | **J12 / S12.2** (order 2, parallelizable with S12.3) | `inherited` provenance (`auteur`, `origin_work_id`/`origin_ref_id`) already in the database; export schema per profile | Export only: marks each inherited entry and its origin work; no impact on hashes or translation. |
| **Grouped view** | **Integrate** | **J12 / S12.3** (order 3, parallelizable with S12.2) | series relations + series web UI (MVP) | Read-only aggregated view (works, inherited bible, progress); no pipeline or hash change. |
| **Inter-work drift audit** | **Integrate** | **J12 / S12.4** (order 4, after S12.1-S12.3) | G-2 stable per work; metrics aligned across works; human review or qualified judge (D-J21: no eligible judge) | `warning` verdict only, never automatic reopening. Without a qualified judge, only the deterministic metrics are reported; the judge/human review dependency is explicit. |

### J10 - Independent quality instrument *(opened by J9, data-gated)*

- **Entry**: J1 annotated set (100 zh->fr segments, dev 39 / test 61); QE model with
  compatible license and independent of the LLM; human review of the set desirable (D-J4 keeps the proxy
  as reference). No entry depends on a new LLM judge: the D-J19 to D-J21 panel is closed
  without an eligible judge.
- **QE-1 (independent neural QE)**: integrate COMET/MetricX as a triage and
  regression-detection instrument between campaigns, never as routing before validation. Measurement
  pre-registered: correlation with the labels of the annotated set and minimum detectable effect; without
  correlation above the threshold, the instrument remains a report. No impact on `context_hash`,
  idempotency keys or invalidation.
  **State 08/12/2026**: feasibility harness delivered (`5287002`, `eval/qe1/README.md`);
  MetricX-24-Hybrid-Large Apache-2.0 recommended (reference-free), COMETKiwi rejected
  (CC-BY-NC-SA-4.0). The neural run **was executed** on `ai` (MetricX-24-Hybrid-Large
  v2p6 bfloat16, GPU gfx1100 W7900, torch 2.9.1+rocm6.4; 60 segments / 26 windows,
  10 s, VRAM peak 2,54 GB): `judge_any` Spearman 0,307 (95% CI 0,110-0,501, p=0,020),
  AUC 0,693; `det_nonname_any` rho 0,084 (p=0,548), AUC 0,555; gate **reached** ->
  `triage_candidate`. Database unchanged, no routing, threshold, judge or prompt modified.
  Evidence: `.kilo/reports/qe1-metricx-run.md` (gitignore), `docs/CHECKLIST.md` section 21.
- **Out of scope**: multi-candidates and source-anchored refine (rejected, J9 table above).
- **Output**: dated report, pre-registered threshold, verdict `integre` or `rapport seul`.

### J11 - Measured style *(opened by J9, conditioned on the ablation)*

- **Entry**: F-1 delivered (05/11); paired sample of 30 to 60 segments per pair; minimum
  detectable effect announced before the campaign (plan section 7).
- **ST-1 (style exemplars)**: 2 to 4 source->target pairs per register (dialogue, action,
  poetry, dense lore), chosen deterministically by register and `segment_id`, never by
  vector similarity. If an exemplar is rendered to the prompt, it enters `context_hash` and
  the stable prefix: no exception to invariant 6. The gain is measured by paired
  ablation; without gain above the minimum detectable effect, the track is stopped and the prompt
  remains unchanged.
- **Out of scope**: literary metrics (rejected, J9 table); G-2 remains the only measure of
  style drift.
- **Output**: integration or stop decision, prompt version and fingerprint, cost of
  the ablation.

### J12 - Complete series *(opened by J9; series MVP of 21/10 as prerequisite)*

Order: S12.1, then S12.2 and S12.3 in parallel, then S12.4. The milestone does not reopen the MVP
(P0-P5) and adds no automatic re-translation.

**State 08/12/2026**: S12.1 (`f913b3f`), S12.2 (`6c5ccd9`) and S12.3 (`3bfc4ef`) are
delivered; S12.4 remains open. A multi-arc translation run of the series corpus (`0c7d5d3`)
is bounded by the budget: 9/20 chapters, 476/1010 segments, 300 calls / 0,266955 USD
recorded; it estimates 600-700 calls for the 20 chapters under the reinforced judge
protocol. The prior summary there is truncated to 104-183 characters (weak context);
prompts unchanged. This defect is fixed at `6476e82` (`PRIOR_MIN_CHARS = 1000`,
`truncate_head(..., min_chars=...)`, decision
`docs/decisions/2026-12-08-prior-summary-minimum.md`): non-series and prequel hashes
unchanged, documented series re-invalidation. A re-run with the corrected context (branch
`feat/series-multiarc-final`, merged into `dd59fa6`) cleanly reaches the cap of
500 calls (no 402): 11/17 chapters, 499 new segments, 500 calls / 0,309364 USD
recorded; prior summary at 1000 characters (w007 729/729), 5/6 `context_hash`
matching (w007 stale from the cap), 6/6 without leak. The continuation (isolated copy,
`--only-chapters 14,15,17,18,19,20`, `--max-calls 600 --max-usd 30`) finalizes the 6
remaining chapters (w005 14-15, w006 17-18, w007 19-20; no w007 ch21), bringing the
corpus to 20 chapters: 383/383 segments accepted or flagged, 460 calls / 0,278638 USD
recorded (0,542889 estimated), base cumulative 1388 calls / 0,988994 USD; prior blocks
w005 1000/2465, w006 1000/3047, w007 729/729, hash match 3/3 as evidence and 8/8 per
chapter, 0 leak; bounded audits (w005 `no_progress` 2, w006 `max_rounds` 1, w007
`no_progress` 5 blocking remaining), consultative judge only. w001, translated before the
fix, has no prior block. Evidence: `caff891`, `dd4c348`, `6476e82`,
`289bc32`, `dd59fa6`, `.kilo/reports/series-multiarc-complete.md`, `docs/CHECKLIST.md`
section 21.

- **S12.1 - series context in `extract`**: the series summary (read through, P3) enters
  the extraction input, in a new prompt version (number assigned at delivery) and
  under `prompt_fingerprint`.
  Pre-pass replay of the affected works with impact preview; invalidation remains targeted and
  never causes automatic re-translation (invariant 6).
- **S12.2 - inherited glossary export**: each inherited entry is marked with its origin
  work (`origin_work_id`/`origin_ref_id`) and its `inherited` author; export schema per
  target profile. Export only, no impact on hashes.
- **S12.3 - grouped view**: read-only aggregated view (works, inherited bible, progress) in
  the web UI; no pipeline or hash change.
- **S12.4 - inter-work drift audit**: extends G-2 to a set of works, in `warning`
  only, without segment reopening. Prerequisites: G-2 stable per work and aligned
  metrics; the LLM verdict depends on a qualified judge or a human review (D-J21: no eligible
  judge). Without this dependency, only the deterministic metrics are reported.

---

## 6. Hypothesis validation [open]

A hypothesis is not always testable in the same way; the plan **classifies** it and states what cannot
be automated.

| Class | What it proves | Mechanism | Where | Concludes |
|---|---|---|---|---|
| **P** code property | property of a pure function | property test (Hypothesis, derandomized `ci` profile, `explore` outside CI) + golden cases | `tests/unit/`, CI | a counterexample **proves** a defect; its absence **lifts the doubt on the explored space** |
| **M** corpus measurement | a rate or an effect | **LLM-free** deterministic probe (`evaluation/probes.py`) | logic in CI on synthetic corpus; real data via `translate-factory probe ...` | a number compared to a threshold fixed beforehand |
| **J** judgment | human or model opinion | annotated set + agreement (kappa), `calibration.py` | dedicated command, **outside CI** | an agreement; never a proof alone |

### 6.1 Hypotheses and status

| # | Hypothesis | Class | Status |
|---|---|---|---|
| H1 | NBSP/U+202F idempotency before `»`, per profile | P | [ok] `V-2` (inventory derived from the registry) |
| H2 | Effect of the 100-merge cap | M | [ok] `variant_cap` probe (`V-5`), adapted to the remainder (J5); **remainder = 0 to confirm on real data** |
| H3 | Date-based alias leak | P then M | [partial] `V-4` tests the **filter**; the **revelation** semantics requires D-4 (test to extend) |
| H4 | `context_hash` covers everything the prompt renders | P | [ok] `V-3` (exhaustiveness by mutation + pydantic inventory) |
| H5 | False positives of `check_ratio` | M | [refuted] **`alert` verdict with data (27/10, `example/`, 20 zh->en chapters)**: default bounds 0,5-3,0 flag **20/20** chapters (observed ratio 4,20-4,84); proposed bounds (cjk family) 4,21-4,84 (FP 10 % on the proposed: artifact of the 1/99 % quantiles on n = 20). Confirms that `check_ratio` must remain `warning`; outside a calibrated pair, the generic family defaults are explicitly uncalibrated (`default`), never a per-pair block; **does not calibrate zh->fr on this date**. **Fixed (B-9, 30/10)**: bounds of the source script family + robust bound by window median + length floor - re-measured on the same corpus: **0/20 FP**, `ok` verdict (probe on real control). **Measurement 02/12**: zh->fr **0/990 FP** wpilot segments and **1/143 (0,7 %)** wwitness, en->fr **0/20**, fr->en **0/20**, `ok` verdict everywhere (FP threshold <= 5 % per measured pair; the proposed bounds remain a proposal). **Policy 03/12**: per-pair calibration is **optional and adaptive**; unmeasured pairs run in `default` (script family, warning) and online estimation refines only from 30 measured segments; `ja->fr` is an uncalibrated pair, not a block. Limits: measurement on published machine outputs, not human reference; at the chapter level, zh->fr exercises only the narration bounds |
| H6 | False positives of `check_tu_vous` | M | [ok] constructed bench (`V-6`); real rate = corpus |
| H7 | Share of `risks` that escalates | M | [ok] `hard_window_rate` probe; **to adapt to F-9** |
| H8 | Judge length bias in selection | J | [partial] **measurement 02/12 (`V-9`, n = 60 zh->fr pairs, wpilot + wwitness)**: `judge_length_bias` probe = `alert` (p = 0,0048, adjusted r = -0,256, longer rates lower); paired protocol test: P(lengthened > original) = 13/60 = 0,217, 23/60 in the opposite direction, 24 ties, exact sign p = 0,132 (exact paired t p = 0,052, permutation p = 0,052) -> **bias not confirmed, remains open**; **substitute judge** `deepseek/deepseek-v4.1-flash-1017` (`thinking:off`) because `qwen/qwen3.8-flash` unusable (600-850 s/call, repeated errors); prompt v5, 1 pass (production: 3) -> caveat; effective sample 39 wpilot / 21 wwitness (instead of 30/30); probe p anti-conservative under paired design (120 items from 60 pairs treated as independent) |
| H9 | Self-declared confidence poorly calibrated | J | [refuted] **confirmed with data (V-8, 30/10, annotated zh->fr set)**: ECE = 0,645 (dev, n = 39) / 0,627 (test, n = 61) vs pre-registered threshold <= 0,10 - confidence oversells: mean 0,71-0,74 in the [0,6, 0,8] bin for 9-11 % of segments actually accepted by the human; no line under 0,6 (the judge never doubts, `confidence` useless in itself) |
| H10 | Frequency of emitted "Quoi?" | M | [ok] `typography_delta` probe; not applicable to the correction (E-2 makes typography model-independent) |
| **H11** | FP/FN of `copy_of_source` / `target_script` / `target_language_id` | M | [ok] **V-13: Latin->Latin corpus closed (02/12, copy 0/25/50/100 %, detection 100 % / 0 %); combined measurement 08/12: `target_script` 0 FP/1010 negatives and 0 FN/934 fabricated positives remains `blocking`, `target_language_id` 1 FP/1010 and 0 FN/935 promoted `blocking` conditionally - `2cb05c8`, `7638ed4`** |
| **H12** | Translator credit detection (E-5b): precision/recall | M | [ok] **V-14 (04/11): `ok` verdict, precision = recall = 1,0** - versioned minimal excerpt bench + real `example/` corpus (20/20, witness "The translator nodded." kept); 80 % repetition threshold confirmed (20/20 detected, 2/20 not) |
| **H13** | Gender agreement (C-4): constructed contrastive bench (null subject pronouns, participles) | M | [ok] **V-15** *(delivered 05/11: constructed bench, precision = recall = 100 % on the envelope; control promotion to `blocking` to arbitrate after real measurement)* |
| **H14** | Inter-pass disagreement discriminates better than self-declared confidence | M/J | [ok] **weakly confirmed, with data (V-8, 30/10, annotated zh->fr set)**: balanced accuracy disagreement 0,514 (dev) / 0,537 (test) vs confidence 0,500 / 0,500 (no confidence < 0,6 -> the confidence discriminator signals nothing); disagreement precision = 1,0 but low recall (0,03/0,07) - both discriminators are weak, disagreement is simply the least bad. Material: V-8a votes (`issue_keys` per pass, segment scope) |
| **H15** | Confirmation pass precision (confirmed vs human judgment) | J | [partial] **measured 30/10 (B-8): mechanism almost unexercised by this set** - 0 defect confirmed, 1 disconfirmed (dev, alignment 0,0) on 100 annotated segments; the `critical` floor outside majority and the minority escalations almost never trigger (rare inter-pass disagreement) - no conclusion on precision, measurement to resume on a set that exercises confirmation (reinforced re-judge, second chances) |

**Not automatable in CI** (framed, not settled): H8, H9, H14 (correlation to the human), H15, the
annotated set itself. Framing them (reproducible measurement, threshold fixed beforehand, explicit `skipped`) does not
settle them.

### 6.2 Probes: structure and execution

- `ProbeResult`: `name`, `value`, `threshold`, `verdict in ok | alert | skipped`, `n`, faulty cases,
  probe and threshold version. **Never `ok` without data** (anti-false-green rule).
- **Level 1 - CI (each commit)**: class P (`ci` profile), logic of the M probes on synthetic
  corpora, stub transport guard (H8); seconds, 0 LLM, **blocking**.
- **Level 2 - on-demand command**: `probe variant-cap | hard-window-rate | typography-delta |
  ratio-calibration | tu-vous-rate | copy-of-source | credits`; 0 LLM; produces a JSON report
  `artifacts/probes/<work>/<date>.json` (probe version, threshold version, commit via
  `factory/provenance.py`); non-blocking.
- **Level 3 - outside CI, real LLM**: `judge-length-bias` (perturbation "lengthened without change of
  meaning", `P(score_lengthened > original)`, two-sided binomial test, `p > 0,05` to not conclude a
  bias, budget capped via `Budget`), calibration on annotated set, `judge-agreement` correlated to
  the human; operator decision; CI guard by **biased/neutral stub transport**.
- **Stop criterion** of an [open] item: removed from the plan ([open] -> [ok] or [refuted]) **only** when its mechanism has
  produced a verdict **with data**.
- **V-10a** (delivered 01/12): `probe` CLI (0 LLM outside real `judge-length-bias`) + uniform JSON
  reports `artifacts/probes/<work>/<date>.json`; eleven subcommands as of 02/12 (V-9 adds
  `judge-length-bias`). **No-overwrite guard (02/12)**: the writer refuses by default an
  existing report (explicit error naming the path), `--force` replaces it, the write is
  atomic (temporary file + `os.replace`, never a partial file) and the path
  contract `artifacts/probes/<work>/<date>.json` remains unchanged. **V-10b** (delivered 02/12): "Probes" tab of the
  Evaluation screen, read-only endpoint `GET /api/works/{work_id}/probes` (dated reports, most
  recent first, unknown schema ignored) and associated tests.
- **Reference `example/` corpus**: use per hypothesis - H5 (zh->en quantiles at the
  **chapter** level, robust to alignment; index matching is **wrong**: 990 zh paragraphs for 1033 en paragraphs (V-12 measurement of 02/12)),
  A5/H11 (real negatives), `Lake Rusty.` case. Useless for H1/H3/H4/H6/H7. A paragraph aligner
  (`V-12`) is **adopted** since 02/12 for paragraph evaluation: on the 20
  V-11 chapters, it aligns 990/990 source segments and 1033/1033 targets (index: 95,8 % of targets), detects
  25,9 % non-1-1 groups and reduces the median length gap from 13,1 % to 9,0 % for a median
  cost of 9,9 ms/chapter (`docs/decisions/2026-12-02-v12-aligner-decision.md`). The wiring into
  the production pipeline remains out of scope.

### 6.3 Thresholds: pre-registered starting values (27/10/2026, completed 06/11/2026)

| Threshold | Starting value | Where | Regime |
|---|---|---|---|
| MQM weights | 25 / 5 / 1 / 0 | `Settings` (fallback `routing.py`) -> `ThresholdSet` | calibratable (dev/test, section 2.1) |
| `MQM_FAIL_THRESHOLD` | 10,0 | `Settings` (fallback `routing.py`) | calibratable |
| `CONFIDENCE_THRESHOLD` | 0,6 | `Settings` (fallback `routing.py`) | calibratable; **not calibrated** |
| `minor_issue_threshold` | 3 | `Settings` | pre-registered; delivered 01/12 |
| `second_chance_min_gain` | 0,05 | `Settings` | measured 02/12/2026: 0/23 windows reach 0,05; kept |
| `generic_copy_of_source_ratio` | 90 (rapidfuzz scale) | `Settings` | fixed by V-13 |
| `generic_ngram_min_repeats` | 3 | `Settings` | fixed by probe |
| `generic_lingua_enabled` / `_min_confidence` | false / 0,5 | `Settings` | fixed by V-13 |
| `naming_confidence_threshold` | 0,6 | `Settings` | fixed before measurement; acceptance criterion section 7 |
| `audit_max_rounds` | 2 | `Settings` (G-1) | pre-registered; delivered 06/11 |
| `style_drift_z` (G-2) | 2,5 (z bounded to +/-3) | `audit/style.py`, `Settings` | **pre-registered on 06/11/2026**; a single outlier reaches 2,5 only from 8 measured arcs (z = sqrt(n-1)) |
| `style_drift_min_arcs` (G-2) | 3 | `Settings` | pre-registered 06/11 (dispersion guard) |
| `style_audit_max_pairs` / `_segments` / `_min_chars` (G-2) | 8 / 3 / 200 | `Settings` | pre-registered 06/11 (cost bound, unnoised excerpts) |
| `judge_passes` / `judge_passes_reinforced` / max | 3 / 10 / 10 | `Settings` | - |
| Inter-pass disagreement (B-6 re-judge) | 1/3 dissent on a `major+` key | `Settings.judge_disagreement_rejudge` | **fixed before measurement on 29/10/2026** (J2) - with 3 passes, any non-unanimous `major+` key reaches it |
| `variant_cap` | remainder = 0 | probe | pre-registered |
| `hard_window_rate` | <= 0,5 | probe | pre-registered |
| `hard_window_share` (F-9) | 0,2 (>= 0,5: two escalation steps) | `context/assembler.py` | **pre-registered on 06/11/2026** |
| `ratio_calibration` | FP <= 5 % **per measured pair** | probe | a zh->en `ok` establishes nothing about zh->fr; **measured 02/12**: zh->fr 0/990 and 1/143 (0,7 %), en->fr 0/20, fr->en 0/20, `ok` |
| `tu_vous` (constructed bench) | precision = recall = 100 % | test | cases with known verdict |
| `gender_agreement` (contrastive bench V-15, delivered 05/11) | precision = recall = 100 % on the envelope | test | constructed cases (null subject pronouns, participles); half-error "il est venue" = documented FN |
| Judge calibration | ECE <= 0,10; kappa >= `calibration.py` threshold | `calibration.py` | - |
| `judge-length-bias` | `p > 0,05` | probe | **measurement 02/12 (n = 60 pairs)**: probe p = 0,0048 (`alert`, anti-conservative p under pairing), paired sign test p = 0,132 (exact t p = 0,052, permutation p = 0,052) -> bias not confirmed; substitute judge `deepseek/deepseek-v4.1-flash-1017` (`thinking:off`), 1 pass (production: 3), sample 39/21 instead of 30/30, H8 caveat |
| `llm_data_collection` / `llm_zdr` | `deny` / `true` (defaults; `allow`, `null` and `false` possible) | `Settings` / `llm/config_store.py` | operator decision of 02/12/2026; sent as `provider.data_collection` and `provider.zdr: true` only for the exact host `openrouter.ai` or `*.openrouter.ai`; `null` + `false` send no `provider` block |
| Repeated paratext (E-5b) | >= 80 % of chapters | `Settings` | fixed by V-14 |

---

## 7. Evaluation protocol

- **Annotated set** per pair (J1): >= 60 segments (30 dev + 30 test), target 200; stratified
  dialogue/action/poetry/dense lore; **blind** review, MQM grid **identical** for human and
  machine; inter-annotator agreement measured when two annotators exist.
- **Contamination trap**: at least one **little-diffused** work as witness; famous
  works measure memorization. Notoriety recorded per work (`is_witness`).
- **Future corpus (candidate, open point)**: if a corpus becomes necessary, XLSum
  (https://huggingface.co/datasets/csebuetnlp/xlsum) is a possible starting point, not a
  validated translation reference nor a parallel gold set. It is a
  multilingual **summarization** corpus, known to LLMs: risk of contamination/memorization,
  so any quality claim requires the pre-registered blind protocol and the human
  arbitration above. It is **not** a ja->fr / zh->fr translation gold set: summaries are
  not translation references, and it does not allow claiming a judge/QA
  calibration without checking that the task and labels match. Before any use:
  check license/terms and language coverage, not commit the raw text, keep
  it outside git, locally and read-only, and never send it to a third party without an operator
  stop point. Status: **candidate to evaluate**, neither adopted nor measured; closes neither
  nor invalidates J9, R1 or any other point.

  **Second candidate (same status)**: `laion/Project-Gutenberg`
  (https://huggingface.co/datasets/laion/Project-Gutenberg), multilingual novels / public-domain
  books (long-form), is also a possible starting point for future corpus
  needs (source text, language profiles, segmentation, style, long windows), not a
  validated translation reference nor a parallel gold set. It is **not** a
  parallel ja->fr / zh->fr translation gold set: do not use it to claim a judge/QA/ratio
  calibration without checking that the task and labels match. Known to LLMs:
  risk of contamination/memorization, so any quality claim requires the pre-registered blind
  protocol and the human arbitration above. Before any use: check
  license/terms and public-domain jurisdiction, not commit the raw text, keep it
  outside git, locally and read-only, and never send it to a third party without an operator stop
  point. Status: **candidate to evaluate (open point)**, neither adopted nor measured; closes neither
  nor invalidates J9, R1 or another point.
- **Paired ablation plan**: same segments between states; comparisons by sign test or
  paired bootstrap; **minimum detectable effect announced before the campaign** (with 30 to 60 segments,
  only large effects are detectable - otherwise a "non-conclusive" verdict, never "no effect").
  Automatic proxies (deterministic check counts, `flagged` rate, QE if J9) to sort
  between two human campaigns.
- **Compared states**: the campaign compares code states addressed by SHA (no new tag
  is created). Each SHA below is a commit present in the repository and an ancestor of the documented
  HEAD; the "evidence" column gives the message or tag that identifies it. A state not listed
  below is not a campaign state.

  | State | SHA | Date | Evidence | Reproducible from the repository alone |
  |---|---|---|---|---|
  | (0) Pre-quality baseline | `bc03800727d1c38afd45b95da97aaa8e83ce996f` | 2026-10-26 | annotated tag `baseline-0-pre-qualite` -> commit `bc03800`; subject "bug fixes: 15 pipeline anomalies fixed (BF-01 to BF-15)" | Code: yes (no measurement) |
  | (1) Pilot / J2 (batch B closed) | `5e47c5c1d3b1c03dfcd99e160f47037b3ab5c2c1` | 2026-10-30 | commit "J2 B-8 ... J2 cloture"; documented start of the pilot = tag `baseline-ab-v8a` -> `aeed2ca7ffb3e2fcad1b883db1889bc9d1e5af9c` (2026-10-27, A + B-1..B-5 + V-8a) | Code: yes; measurements: no (`example/` and `archive/pilot-j1-20261029.db`, 29/10/2026) |
  | (2) HEAD after J8 | `a8c887506b66f133dd2a702e617d7c2f2299324a` | 2026-12-02 | HEAD of `litellm` before this document; docs-only merge ("Merge branch 'docs/post-provider-fixes' into litellm"); last commit changing code = `08e8beafd4b809e6c1bad9f1b534c2be15652ff3` (2026-12-02); identical code tree (`git diff` empty outside `docs/` and `.kilo/`) | Code: yes (identical to `08e8bea`) |
  | J3 | `691e6f77a9861dfc290a787af488c6a9c3b9ddbe` | 2026-11-04 | commit "E-5 + F-7 ... (J3)"; `512c29cdb30646863909fda48e36f8af4381323f` (E-5b + V-14, J3) is its ancestor | Code: yes; measurements: no (`example/` and `archive/pilot-j3-20261104.db`, 04/11/2026) |
  | J4 | `e874792267ba6768d2ddcdab4e2724942b1bac70` | 2026-11-04 | commit "J4 (Batch E): typographic and linguistic profiles, translated titles, hierarchical export, prompt indicator"; post-J4 fixes `72cad65c6cc75cda9b1ef491c562c22fdee9d33e` not included | Code: yes; measurements: no (data outside repository) |
  | J5 | `e296ef60cdded6e7f647245e6c958f8b105a84a4` | 2026-11-05 | commit "J5 - Pre-passe v2 ..."; post-J5 fixes `d32125a12fb8e3a71fc743922ea021ac35a362eb` not included | Code: yes; measurements: no (data outside repository) |
  | J6 | `9460705af3c8456a935b3d58071ca256751a54bc` | 2026-11-05 | commit "J6 - Context assembly and rendering (campaign 1) ..."; later D-9 (`54a56a6`, `0ebf601`) not included | Code: yes; measurements: no (data outside repository) |
  | J7 | `ff0318973d4685ca6479581fd4967a9ae71b7d71` | 2026-11-06 | commit "F-10 ... (J7)", last J7 commit before J8; sub-steps: F-2 `8ee3ac1`, F-4 `6f1e2c6`, F-5 `e7e5cd1`, F-6 `1f5405f`, F-8 `89c43b1`, F-9 `b1a9e82` to `61e2585`, F-10 `ff03189` | Code: yes; measurements: no (data outside repository) |
  | J8 | `7378347397763a6758963fa91e600b241652b4c0` | 2026-11-06 | commit "G-4 ... (J8)", last J8 commit before post-J8 hardening; sub-steps: G-1 `089eb60`, G-2 `2dd85a8`, G-3 `e55ab1b`, G-4 `7378347` | Code: yes; measurements: no (data outside repository) |

  Notes: the SHAs are verified by `git cat-file -t <sha>` -> `commit`. J1 (annotated set, 29-30/10)
  closes at `6365b16`; J2 (B-8, calibration, "J2 cloture") is the retained state (1). The files
  `archive/*.db` and `example/` are outside git (`archive/` and `example/` ignored): reproducibility
  "repository alone" holds for the code, not for the already-published measurements. No J2-J8 state is
  "non-identifiable by SHA"; the documented fallback, if a state were missing, would be the dated
  archived database (`archive/pilot-j1-20261029.db`, `archive/pilot-j3-20261104.db`).
- **Metrics**: human MQM score, judge/human kappa, FP/FN per check, `flagged` rate, cost
  and latency, **judge cost separately**.
- **Naming**: annotated proper-name set per pair **delivered 02/12** for zh->fr
  (`tests/fixtures/naming/zh-fr.jsonl`, 108 candidates: wpilot 80 capped to the most frequent
  entities, wwitness 28; generator `scripts/build_naming_set.py`); deterministic extraction
  (alias/Aho-Corasick), a single proxy annotator `anthropic/claude-sonnet-5.5` (D-P2):
  **machine labels**, hence inter-model agreement and not human truth; schema verified by
  `tests/unit/test_naming_fixture.py` (canonical ASCII/LF JSON, uniqueness, enums). MQM scoring
  terminology.

  **Ablations measured on 02/12/2026** (`scripts/eval_naming_ablations.py`, artifact
  `artifacts/naming-ablation/results.json`):

  | Config | Realization | Decided | Accuracy (104) | Untraced identity fallback | Calls | Cost USD |
  |---|---|---|---|---|---|---|
  | (a) identity fallback | source form, without rule or LLM | 0 traced (108 identities) | 15.4 % (16/104) | 108 -> FAILURE | 0 | 0 |
  | (b) mechanics alone | `nomenclature.decide`, without LLM | 108/108 | 17.3 % (18/104) | 0 | 0 | 0 |
  | (b') = (c) literal | persisted mechanics, empty namer scope for zh-s | 108/108 | 17.3 % (18/104) | 0 | 0 | 0 |
  | (c) mechanics + namer | mechanical decision not persisted (D-N2: indicative form), namer on the 108 | 108/108 | 97.1 % (101/104) | 0 | 5 | 0.0222 |
  | (d) + council | production `review_decisions` (reviewer -> council by risk) on (c), 13 corrections | 108/108 | 97.1 % (101/104) | 0 | 8 | 0.0190 |

  Accuracy = predicted processing (`translate` / `keep`) identical to the verdict; for `correct`,
  the reference processing is that of the accepted published form, not a string equality.
  The 4 `ambiguous` are an explicit non-decision, excluded from the denominator and reported separately.
  **Model separation**: the gold labels come from the `sonnet-5.5` proxy; the forms
  (c)/(d) come from `deepseek` / `glm` / `mimo`, without overlap with the annotator. Confusion
  matrix (c)/(d) on 104 names: 88 `translate -> translate`, 0 `translate -> keep`,
  13 `keep -> keep`, 3 `keep -> translate` (the 3 disagreements are the lines detailed below).
  (a) is a **measurement counterfactual**: production never persists this fallback (D-N1), it
  is not an attainable mode. The acceptance criterion concerns the untraced fallback and
  coverage, not accuracy. Acceptance criterion: (a) **FAILS** (108 identity fallbacks
  untraced); (b), (c), (d) **PASS** (0 untraced fallback, 100 % of names processed). The
  accuracy gain comes from the namer (b -> c); the council corrects 13 forms without changing the processing
  rate (c = d). Three residual disagreements in (c)/(d) are editorial divergences on
  proper names that the annotator wants to keep (`Fei Long`, `Ju Lingshen`) or in `should_keep`
  (lac Yangcheng) that the namer translates (`Gros Dragon`, `le Colosse divin`, `le lac Yangcheng`).
  Total cost 0.04123 USD (namer 5 calls / 0.022195; reviewer 5 / 0.008649; council 3 /
  0.010385). Measurement models: namer `deepseek/deepseek-v4.1-flash-1017`, reviewer
  `z-ai/glm-5.3-flash`, council `xiaomi/mimo-v2.6-pro`; `qwen/qwen3.8-flash` (configured namer)
  failed on rate limit after 14 retries, measurement substitution only, production
  configuration unchanged. Limits: 108 names, a single machine annotator, coarse processing
  classifier. **Caveat closed on 05/12/2026 (D-N11)**: production is no longer the
  literal configuration (b'); the normal pre-pass no longer persists any mechanical
  decision and gives the namer **the whole scope** (all undecided entities), with the
  bounded candidates and the binding naming policy. (c) and (d) therefore now describe
  the production behavior, not only a measurement counterfactual; (c) literal remains
  the measured historical state (0 calls). The measurements and their historical caveats (machine
  labels, single proxy annotator, processing accuracy and not form quality) are
  unchanged. The harness refuses the repository's `pilot.db`, writes
  only under `artifacts/` and replays calls by idempotency key (fixed set order).
- **Residual alias collisions (02/12/2026)**: deterministic Aho-Corasick measurement
  (`scripts/measure_alias_collisions.py`, artifact
  `artifacts/prepass/2026-12-02-alias-collisions.md`) on the current alias table
  (latest version per `(entity_id, alias_form)`) and the corpus of both works:
  **0 table collision and 0 span collision** -- wpilot 339 entities / 372 current
  aliases / 990 segments, wwitness 28 / 29 / 143. Definition frozen before counting: the same
  current form carried by >= 2 entity IDs, and the same span `[start, end)`
  claimed by >= 2 IDs. The CHECKLIST claim "residual collisions = 0" holds
  for source aliases; the **target form** collisions (A-8, 3-5 at freeze) are a
  distinct metric, already closed by N3. **PostgreSQL (02/12/2026)**: the same
  pilot lines loaded into a throwaway PostgreSQL 16.16 give the same counters (wpilot
  0/0/0, wwitness 0/0/0); the measurement reads the database in a `READ ONLY` transaction
  (`--db postgresql+psycopg://... --load-from pilot.db`), artifact
  `artifacts/prepass/2026-12-02-alias-collisions-pg.md`. The coverage gap
  "PostgreSQL not exercised" is therefore closed.
- **Non-judge deterministic ablation measured on 02/12/2026** (`scripts/eval_ablation_campaign.py`,
  module `factory/evaluation/ablation.py`, artifact
  `artifacts/ablations/2026-12-02-deterministic-ablation.md` + `.json`): read-only of the
  archived databases, no LLM call, no judge, no re-translation. No run manifest
  carries the documented SHAs: the three measurable states are therefore `PARTIAL` (real
  measurements, SHA attribution not proven). `baseline-0` `bc03800` and J4-J8 remain
  `NOT AVAILABLE` (no database or artifact in `archive/`, at the root or in the inspected
  remote workspaces; plan section 7 documents "measurements: no").

  | State | Database | Translations (final segments) | Statuses accepted/flag/superseded | Median ratio zh->fr | Det. QA (repair/flag) | Non-judge calls / judge | Non-judge cost / judge USD |
  |---|---|---:|---|---:|---|---:|---:|
  | (1) pilot/J2 | `pilot-j1-20261029.db` | 1735 (1735) | 1612/123/0 | 4.1534 (n=934) | 28 (0/28) | 975 / 1955 | 0 / 0 |
  | J3 | `pilot-j3-20261104.db` | 3183 (1878) | 1194/684/1305 | 4.0888 (n=1076) | 56 (42/14) | 2787 / 8614 | 0 / 31.130110 |
  | HEAD | `pilot.db` | 2438 (1133) | 510/623/1305 | 4.0888 (n=1076) | 48 (42/6) | 2787 / 8614 | 0 / 31.130110 |

  Paired comparisons on common segments: pilot->J3 (1735 common, 0 segments
  only in the pilot, 143 only in J3; median ratio 3.6444 -> 3.5806 over 1515
  measurements); J3->HEAD (1133 common, 745 only in J3, 0 only in HEAD; median
  ratio 4.0888 -> 4.0888, no status transition on the 1133 segments). The statuses
  reflect the history of persisted runs, not a translation quality; the cost and
  latency are accumulated in `llm_calls` and not attributable to a SHA without a run manifest.
  The per-segment selection is the last written line (attempt max, then id max), not the
  pinned `published_row_id`: the `superseded` statuses remain visible. Models not
  priced by the SDK map remain at 0 $ (assumed). **Remains blocked by the
  judge and the spend**: human MQM score, human/judge kappa, FP/FN per check, neural
  QE, quality verdict, and cost of a non-archived state (new LLM calls required).
- **Global acceptance criterion**: judge/human kappa >= threshold on each tested pair; 0 segment
  "source copy" undetected on the adversarial set; 0 gender gap unreported on
  characters of known gender; rerun on the same work = same keys; no published translation
  becomes stale without a matching `context_hash`; no invariant bypass.
- **Assumed limits**: no probe measures translation quality; a property test that
  passes does not prove the absence of a defect outside its generator; synthetic probes prove
  that the **tool** is correct, not that real data behaves the same.

---

## 8. Migrations and compatibility

Last merged migration: **`0035`** (confirmation of the per-work name translation
policy). The chain **`0023`-`0035`** is merged: `0023` author notes, `0024` work metadata +
`prompt_fingerprint`, `0025` pre-pass v2, `0026` `address_matrix.niveau`/`entities.role`, `0027`
`llm_roles.temperature`, `0028` `audit_findings`, `0029` audit index, `0030` reasoning
settings per role, `0031` debug payloads `llm_calls`, `0032`
`works.translation_policy`/`translation_policy_origin`, `0033` provenance of judge calls
(`job_id`, `chapter_id`, `window_id`, `pass_index`, `judge_passes`, `batch_index`,
`hard_window_reason`), `0034` `llm_backends.rate_limit_per_second`, `0035`
`works.translation_policy_confirmed_at`. The `0033`, `0034` and `0035` migrations are
additive, nullable, without backfill, idempotent SQLite patches. `0033` makes latency and
quality attributable per pass and per unit of work; **the measurement of the per-pass
success rate remains open**.
The SQLite replay hygiene
is delivered: `llm_roles.temperature` (0027) and the composite index (0029) replayed by
`SQLITE_COLUMN_PATCHES`/`SQLITE_INDEX_PATCHES` (01/12), then the `llm_calls` columns of
0031 and the policy columns of 0032 replayed idempotently (03/12, same
types/nullability as a migrated database, no backfill). Each migration is
**nullable, without backfill**, `down_revision` =
last actually merged, any added column in `SQLITE_COLUMN_PATCHES`; the numbers
are assigned at merge (never reserved in advance). Planned, per milestone:

| Milestone | Content |
|---|---|
| J2 | `qa_results.threshold_set` (stamp of the `ThresholdSet`, section 2.1) |
| J3 | `chapter_author_notes` (E-5/E-5b, cause): `0023` *(delivered)*; `title` flag/segment if E-4 is advanced there |
| J4 | `work_metadata` (E-4, "metadata" step) + `translations.prompt_fingerprint` (section 2.3) - `0024` |
| J5 | `entities.gender` + `gender_from_chapter`, person markers, `disambiguator`, dated `alias_of`, `supersedes`/`statut`/`camp` of facts (D-5) - `0025` *(delivered 04/11)* |
| J6 | `address_matrix.niveau` (P9), `entities.role` (D-8) - `0026` *(delivered 05/11)*; the structured arc-end state (D-7) is **derived** from the bible at its date (single source, invariant 3) - no column, its `arc_state` ref digests the rendered text |
| LLM | `llm_roles.temperature`: `0027` *(delivered)* |
| J8 | `audit_findings` (G-1): `0028` *(delivered 06/11, rounds and statuses persisted)*; composite index: `0029` *(delivered, SQLite hygiene 01/12)* |
| LLM | reasoning settings per role: `0030` *(delivered)*; opt-in debug payloads `llm_calls`: `0031` *(delivered 02/12, default disabled, SQLite hygiene 03/12)* |
| Naming | per-work name translation policy (D-N10): `0032` *(delivered 03/12, SQLite hygiene 03/12)* |
| Provenance | provenance of judge calls: `0033` *(delivered, additive nullable, SQLite hygiene; per-pass success rate measurement still open)* |
| LLM rate | per-backend rate limit: `0034` *(delivered, nullable column `llm_backends.rate_limit_per_second`)* |
| Naming (confirmation) | confirmation of the name translation policy: `0035` *(delivered, nullable column `works.translation_policy_confirmed_at`)* |

V-8a has no migration (optional JSON field in the judge provenance).

- **Voluntary invalidation**: see section 2.3; exact `impact_preview` before any write; completed
  works keep their published texts.
- **Titles**: `title` segments added without renumbering existing segments (invariant 1).
- **Scores**: never a comparison between two `score_version` or two `ThresholdSet`.
- **Roles**: no new role; `G-2` uses `analyst`; the confirmation (`B-4`) uses `judge`
  (guide cards to document).
- **Dependencies**: `rapidfuzz` pinned, optional `lingua` pinned; safe degradation if absent
  (check disabled and flagged).
- **Prompts**: `prompts_version = "v5"`, `v3`/`v4` frozen; `v5/` is edited in place under the guard of
  the content fingerprint.

---

## 9. Tests (priorities of `AGENTS.md`)

**Unit (without LLM)** - context (alias/core/summary text hash, determinism, anti-spoiler
chapter 1 vs 300, translation/invalidation parity); alias (boundaries per source profile,
`_compact`); alignment (duplicates, extras, missing, limited recall); judge (key without severity,
floor, fallback, confirmation, primings, score invariant to window size, per-segment verdict);
checks (generic, exhaustiveness, graduation, boundary numbers, per-segment and date-based T/V);
typography (golden per profile, properties, model independence, non-regression of
`1,234` and title case, `fr-CA`/`fr_FR`); gender (extraction -> reduction -> rendering -> hash,
`unknown` never invented); orchestration (last batch seam, fixed point, aggregated budget,
non-retryable `BudgetExceeded`); second chance; paratext (versioned minimal excerpts, **never**
the chapters of `example/`).

**Integration (simulated LLM)** - pipeline zh->fr, en->fr, ja->fr, ru->fr (fallback profile flagged, source
copy detected in en->fr); audit loop (injected gap -> targeted re-translation -> re-audit ->
stop without ping-pong); crash resume under Temporal with the new hash.

**Evaluation**: section 7.

---

## 10. Risks and guardrails

- **Cost**: judge (10 passes, confirmation, re-judge, extended context, repair rounds), delta,
  drift audit, adaptive windowing. Mitigations: confirmation limited to minority `critical`/`major`,
  sampled drift audit, 20-chapter pilot **before** scale (J1),
  recomputed cost model.
- **Massive invalidation**: `impact_preview`, never automatic re-translation.
- **zh->fr regression**: each batch has a dedicated non-regression test; uncalibrated checks
  start as `warning` (section 2.2).
- **False positives of generic checks**: exclusions (`keep`, `author_note`), V-13 probes,
  cautious graduation.
- **Self-preference, judge and confirmation bias**: different family (admin),
  calibration on annotated set, measured confirmation precision (H15), **judge capacity guard**.
- **Contamination**: little-diffused work in the annotated set.
- **Threshold drift**: versioned, stamped `ThresholdSet` (section 2.1).
- **Poorly extracted gender**: `unknown` rather than invention, weighted vote, human editing priority,
  targeted invalidation per entity.
- **Language bias**: no per-pair rule in the code; `languages.py` the sole source of per-profile
  linguistic rules; dedicated code review at each batch.
- **Pre-pass quality**: a bad decision propagates everywhere; the pre-pass deserves the
  largest QA investment (full review, risk routing, D-4).
- **LLM layer**: valid points on a real provider (02/12/2026, CHECKLIST section 16) -- the
  `/responses` surface is usable with `mcp==2.2.0` pinned (litellm 1.106.3 imports
  `litellm.responses.mcp.*` unconditionally on this path); the cost follows the provider
  (`usage.cost` -> `usage.cost_details` -> SDK cached parameters -> `completion_cost` with the original
  id -> `None`, single warning per run/model); the OpenRouter policy is imposed
  per request via `llm_data_collection` (`deny` by default) and `llm_zdr` (`true` by default),
  limited to the exact OpenRouter host (operator decision of 02/12/2026). Remaining: published
  thinking options
  (`supported_parameters`), catalog cache TTL (manual refresh).

---

## 11. Reference documents (closed, not merged)

These documents describe **completed** pieces of work; they remain the reference for their scope and
no longer carry open work (remaining items appear here and in the CHECKLIST).

| Document | Scope |
|---|---|
| `docs/architecture.md` | architecture and decisions D1-D14 (sections 8.2/8.3 updated 27/10: MQM score, per-segment verdict, confirmation, generics) |
| `docs/implementation-plan.md` | repository structure (partially obsolete: `models.yaml`, `httpx` gateway) |
| `docs/plan-migration-litellm.md` | LLM layer: decisions D-M1...D-M30, appendix 2 (guide cards) - **authoritative** for the LLM layer |
| `docs/plan-ingestion-txt.md` | multilingual TXT ingestion |
| `docs/plan-webui.md`, `docs/rapport-ui.md` | control web UI; `rapport-ui` is authoritative for the screen structure |
| `docs/rapport.md` | technical state, settled decisions and arbitrated contradictions (settled 6 and section 10 aligned on this plan) |
| `docs/rapport-bug-fixes.md` | BF-01...BF-15 log |
| `docs/deployment.md` | deployment |


---

# Appendices - reference specifications and decisions kept from the merged plans

*Added on 27/10 after noting that the first merge (2300 -> 761 lines) had removed, besides the
redundant prose, execution specifications, assumed gaps and constraint rules that
are reference decisions. Source: `git show HEAD~0:docs/plan-*.md` before deletion
(git history).*

## Appendix A - Specifications of the property tests and benches (V-2 to V-11)

**A.1 H1 - typography idempotency.** Property `apply_typography(apply_typography(x)) ==
apply_typography(x)` **per registry profile** (a profile without declared typography fails the
inventory test). Alphabet targeted at the interactions: spaces of all kinds (U+0020, NBSP, U+202F),
high punctuation `: ; ! ?`, quotation marks of all conventions (`"`, `«»`, `“”`, `「」`), apostrophes,
dashes, ellipses, markup (`<i>`, `</i>`, `<br/>`). `ci` profile: `max_examples=200`,
`derandomize=True`, `database=None` (a failure must fail on each run); `explore` profile:
`max_examples=5000`, outside CI; any counterexample found is copied into `@example`. Formulation
retained: "idempotent on 5000 generated inputs including all known cases", **never** "proven".
Additional properties: (1) **markup preservation** - `INLINE_TAG_RE.findall` identical before/
after; the regex was duplicated in three places (`qa/deterministic.py`, `export/epub.py`,
`ingestion/segmenter.py`): an inventory test verifies their equality; (2) **preservation of the
alphabetic content** (sequence of `isalnum()` characters unchanged); (3) **model independence**:
`""`, `" "`, NBSP, U+202F before `? ! ; :` give the same result; (4) **guards**: `://`, `\d:\d`,
numbers never receive an inserted space.

**A.2 H4 - `context_hash` coverage.** Exhaustiveness test by **input mutation**: assemble a
base context; for each field (alias, arc/work/previous summary text, decision, fact, address
rule, relation, risk, style guide, `last_translated`, prompt version, model) produce a
variant that changes only this field; cross assertion `rendu(base) != rendu(variante) => hash(base) !=
hash(variante)`. Fields enumerated **by pydantic introspection** (`model_fields` of `Bible`/`Continuity`):
a field added without "rendered / not rendered" classification fails the inventory. **Counter-property
(over-invalidation)**: `rendu(base) == rendu(variante) => equal hash` - measures the cost of unnecessary
re-translation. **Assumed limit**: a string hardcoded in a `_block_*` is covered only by
`CONTEXT_RENDER_VERSION` (code review at each `_block_*` change).

**A.3 H3 - anti-spoiler.** Property: for any chapter `c` and any entity `e`, the **rendered text** of the
context contains no alias of `from_chapter > c` nor fact of `revealed_at_chapter > c`; synthetic
bible with random `from_chapter`, assertion on the rendering (not on the object). *It tests the filter
on the `from_chapter` data; the identity revelation semantics requires D-4.*

**A.4 H2 - `variant_cap`.** `variant_candidates` is pure and deterministic, the cap a simple
`candidates[:_MAX_VARIANT_VALIDATIONS]`: the effect is exactly computable without LLM. Law verified on
synthetic corpus with compound names ("Zhang San" / "Zhang" / "Zhang Laoda"): `dropped == max(0,
len(candidates) - 100)` and `dropped` is always the lowest-frequency subset. On
`example/` (20 chapters, ~45 400 CJK characters) the cap will probably not be reached: `ok`
without demonstrative value, the proof remains the synthetic test. After D-3 the probe measures the remainder.

**A.5 H5 - `ratio_calibration`.** Input: JSONL `(source, traduction_humaine, paire)`; output:
1 %/99 % quantiles per **script family** and false positive rate of `check_ratio` at the effective
bounds (`pair` state via `RATIO_BOUNDS`, otherwise `default` per script family, or `online` beyond
`RATIO_ONLINE_MIN_SAMPLES` = 30 measured segments) and proposed - a human translation is not faulty
by definition, so any flag is a false positive. `alert` verdict if FP > 5 %; the probe
**proposes** bounds for `LanguageProfile`, **never mutates** the code; no pair is blocked by
the absence of a corpus (generic defaults remain `warning`). CI test: pairs whose ratio
is drawn from a known log-normal (fixed seed), the probe recovers the quantiles within tolerance.
**Reference limit**: the English translation of `example/` is a fan translation (credits
`Translator: Strivon, Ash  Editor: Geoffrey_, Lancent`): good for **lengths**, useless for quality
or terminology.

**A.6 H6 - `tu_vous` bench (precision and recall).**

| Case | Text | Rules | Expected |
|---|---|---|---|
| common noun | "Un ton froid." | A<->B `vous` | no violation (`_FR_TU_RE` no longer matches `ton`) |
| two pairs | A<->B `vous` + A<->C `tu` in the window | - | no violation |
| future rule | `vous` rule from ch. 50, window ch. 3 | - | no violation |
| real violation | "Tu es là, monsieur ?" | A<->B `vous` | violation on the **right segment** |

**Recall** is the guard against over-correction (a mute check would have 0 false positive and 0 recall).
Real rate on a work: `tu_vous_rate` probe, indication only (no ground truth without a human).

**A.7 Class J.** *H8*: perturbation "lengthened without change of meaning" (neutral adverb, template),
`P(score_lengthened > original)`, two-sided binomial, `n x 2 x passes` calls under `Budget`; CI guard by
stub transport **biased by construction** (score increasing with length) vs **neutral** - the probe must
detect the first and not accuse the second. *H9*: `reliability_table` (bins `[0,0.2)...[0.8,1]`,
share actually `accepted` according to the human) and `ece`; if ~90 % of segments fall in the last
bin, `CONFIDENCE_THRESHOLD = 0,6` is inoperative. `JudgePass` persisted per pass only `confidence`
and `issue_count`: the number of `major+` issues per segment and per pass is **unrecoverable** without V-8a;
without it, `judge_agreement` returns `skipped`. `example/` is **not** an annotated set (no human decision
nor MQM): it can provide only segments to annotate.

**A.8 `example/` corpus - measured facts and rules.** *Forty Millenniums of Cultivation* (修真四万年),
chapters 1-20, two EPUBs: zh `OEBPS/ch001.xhtml...`, 990 `<p>`; en `OEBPS/Text/0001_Chapter_1.xhtml...`,
1038 `<p>` (+48, +4,8 %); zh titles `第1章 法宝坟墓` versus `Chapter 1` alone. After removing the credits
(+1 per chapter), residual gap +1 to +4 per chapter, merges/splits from the ~8th paragraph of
chapter 7: **any index matching is wrong**. Rules: (1) no CI test depends on `example/`
(git-ignored, `.gitignore`) - synthetic corpora and **versioned minimal excerpts** (a few
paragraphs, short quote, never a whole chapter, protected work); (2) probes on real
data read `example/` if it exists, otherwise `skipped` - never `ok`; (3) the corpus path is a
**parameter** (`--corpus-dir`, default `example/`); (4) copyrighted work: local measurement, neither
versioned, nor published, nor sent to a third party by a probe (M probes are LLM-free; a J probe that
sends text to a model requires an explicit operator decision).

| Hypothesis | Use of `example/` | Value |
|---|---|---|
| H5 `ratio` | zh->en quantiles at the **chapter** level (then paragraph via aligner) | strong for measuring `_DEFAULT_RATIO` on an uncalibrated pair; does not calibrate zh->fr |
| source copy (H11) | fabricated "target = source" segments + real English translations (negatives) | strong in zh->en; **does not validate the hard Latin->Latin case** |
| `Lake Rusty.` case | real segment `铁锈湖。` <-> `Lake Rusty.` (ch. 1, 1st paragraph) | very strong, a single example is not a rate |
| H2 | merge candidates on 20 chapters | weak (probably `ok` without value) |
| H6, H7 | none (target `fr` / pre-passed bible required) | null |
| H1, H3, H4 | none | not applicable |

`V-11` (delivered): loader reusing `parse_epub`, credits removed by configurable patterns, matching
by chapter index, JSONL `{chapter, source_chars, target_chars, ...}`. `V-12` (monotone aligner of the
Gale-Church type): **settled on 02/12**, aligner adopted for the paragraph matching of the evaluation
(990/990 source and 1033/1033 targets, 25,9 % non-1-1 groups, median length gap 9,0 % vs 13,1 %,
median cost 9,9 ms/chapter); production wiring remains out of scope. Decision and measurements in
`docs/decisions/2026-12-02-v12-aligner-decision.md`.

- **Future corpora (open candidates, outside `example/`)**: XLSum
  (https://huggingface.co/datasets/csebuetnlp/xlsum) and `laion/Project-Gutenberg`
  (https://huggingface.co/datasets/laion/Project-Gutenberg) are possible starting points,
  not validated translation references nor parallel gold sets; known LLM
  contamination, pre-registered blind protocol and human arbitration required; check
  license/terms and public-domain jurisdiction, not commit the raw text, keep
  outside git, locally and read-only, no sending to a third party without an operator stop point.
  Status: candidate to evaluate, J9/R1 intact (see section 7).

## Appendix B - Naming: root causes and assumed gaps (delivered)

**Original root causes**: (1) a non-decision persisted as a decision (`target_form` non-null);
(2) mechanical ("which romanization?") and editorial ("should it be translated?") conflated; (3) review
limited to the top 200; (4) review by vote alone, without criteria or risk routing; (5) acquiescence: the
fallback justification presented to the reviewer; (6) no consistency between composite entities.

**Constants and keys**: batches `NAMING_CHUNK = 30`, `JUDGE_CHUNK`, `COUNCIL_CHUNK`; `NAMING_INPUT_VERSION`,
`COMPOSITE_INPUT_VERSION`; `review_max_decisions` (cost bound, unlimited by default);
`naming_confidence_threshold = 0,6`; namer key `idempotency_key("naming", work.id, f"b{lot}.{digest_ids}",
prompt_version, model)` on IDs, never text; decisions of a batch feed the next through a
bounded summary (no strict sequential dependency). A point routed to the council without its decision
stays as is (never an empty form).

**Assumed gaps relative to the specifications**:
- **N3**: confidence travels as `NomenclatureDecision` data; `mechanical_form` is filled
  only for a mechanical decision; "council arbitration" messages; a `human` decision is never
  reviewed.
- **N4**: routing of the **sole enclosing entity** (the component keeps its own verdicts);
  comparison limited to the reviewed scope (a `human`/`inherited` component is not re-settled); the
  alias table not being in the decision fingerprint, `_composite_digest` enters the batch key
  (a pre-N4 work replays its review once).
- **N5**: confidence in a **column** (`0020`) rather than in the justification; `_confidence_from_justification`
  **remains** as a resume fallback (lines persisted between N3 and the migration) - do not remove it; the
  removal of the "Confiance : ..." marker changes the `_decisions_digest` fingerprint (the review replays once).
- **N6**: (a) ratification covers **all** current namer proposals (no selection by
  mouse; unit ratification by the entity editor); (b) i18n keys `models.guide.<role>.*` (LiteLLM
  convention) and not `models.role.namer.*`; (c) the undecided indicator lives under the page header;
  (d) the "keep" filter matches the current strategy containing `keep` (the council corrections
  now declare their strategy and confidence, aligned on the namer); (e) the `undecided` preview simulates **placeholder** decisions (`id="sim:..."`, never
  persisted): exact on the rendering, upper bound for stale fingerprints; (f) the ratification preview
  does not pre-bump the version beyond the max of v+1. **Post-review hardening**: optimistic lock
  **anchored on the preview** (`expected_versions` returned by the client; a proposal changed since is
  `skipped`, an empty card `{}` discards everything); apply refused (409) as long as a job writing namer
  decisions is active (pre-pass, renaming, pipeline) - the race window of the council corrector is closed
  by job serialization, not by a row lock.
- **N7**: (a) the preview is an **upper bound** (target forms unknown before the namer; actual
  invalidation exact); (b) reconstructed `frequency` = most frequent alias (proxy, orders batches only);
  (c) collisions/composites evaluated in the reviewed scope; (d) a crash between namer and review skips the entity
  already re-settled on replay; without `namer.md` nothing is written (visible degradation).

**Reference tests**: `test_nomenclature`, `test_naming`, `test_review`, `test_composition`,
`test_rename`, `test_bible_families_persist`, `test_series_inheritance`, `tests/web/test_bible.py`,
`tests/integration/test_prepass_pipeline.py` (`test_prepass_never_retranches_human_or_inherited`,
`test_prepass_naming_for_identity_profiles`), `tests/orchestration/test_cli_jobs.py`.

## Appendix C - Solid points to keep (verified by the audit)

`qa/term_check.py` (word boundaries, inflections per target profile, modes per entity type, parasitic
insertions on known aliases) - `qa/omission.py` (baseline self-calibrated per stratum, independent of the
pair) - judge idempotency keys - dynamic windowing and division fallback - `evaluation/calibration.py`
(Cohen kappa, threshold sweep, `MIN_ANNOTATED = 30`) - `evaluation/bench.py` (`sample_stratified`,
`segment_stratum` - the only stratified sampling mechanism, to be reused by the probes).

## Appendix D - File mapping per milestone

| File | Milestones | Change |
|---|---|---|
| `context/assembler.py` | J5, J6, J7 | gender, directed matrix, revealed anti-spoiler, arc-end state, prefix budget, "source non traduite" label, segment type |
| `context/alias_index.py` | J5 | word boundaries per source profile, chapter filter |
| `translation/translator.py`, `scene.py`, `repair.py` | J3, J7 | adaptive windowing (F-7), style guide to the analyst, full-context repair |
| `translation/pipeline.py` | J2, J7 | re-judge on disagreement, local repair, `ThresholdSet` |
| `qa/routing.py`, `qa/judge.py` | J2 | thresholds read from the `ThresholdSet`, re-judge, extended judge context |
| `qa/deterministic.py`, `qa/generic.py` | J2, J6 | exhaustive collection, ratio/numbers/dialogues, agreement check, graduation requalification |
| `models/prepass.py`, `models/qa.py` | J5 | gender, honorific, self-designation, `disambiguator` |
| `prepass/{map,reduce,style_guide,summaries}.py` | J5, J6 | enriched extraction, merges with context, dated `alias_of`, guide on excerpts, summaries by the head |
| `export/typography.py`, `languages.py`, `export/epub.py` | J4 | profiles, translated titles, labels, hierarchical TOC, complete JSONL |
| `ingestion/cleaner.py`, `languages.py` (`CleanerRules`) | J3 | translator paratext (E-5b), author notes |
| `audit/{arc_audit,invalidation,closed_loop,style,findings}.py`, `temporal/{book_workflow,activities/*}.py` | J8 | closed loop, drift, date-based rules, aggregated budget |
| `db/orm.py`, `db/persist.py` + migrations | J2-J8 | section 8 |
| `evaluation/{probes,calibration,parallel_corpus}.py`, `cli.py` (`probe`), `config.py` | J1-J3 | probes V-8...V-15, `reliability_table`/`ece`, `ThresholdSet`, thresholds |
| `web/routers/...evaluation...`, `webui/...`, `locales/parts/*.en.json` | J6, V-10 | editable gender, "Probes" tab, audit results |
| `prompts/v5/*` | J5, J7 | `extract.md/json`, `translate*.md`, `scene.md`, `repair.md` |
## Appendix E - J1 pilot protocol (ready to execute)

*Written on 27/10. The measurements are descriptive: the only stop criteria = 0 failed job, 0
unresolved truncation, complete V-8a. The first pass alone is authoritative for the cost (a replay
serves from cache and is not re-billed).*

**E.0 Decisions taken on 27/10 (delegated by the operator)**
1. **Sending text to LLM providers: accepted** for the pilot, via the `.env` backend
   (OpenRouter, key with a hard limit of 50 USD, 48,41 USD remaining on 27/10). Conditions: only
   `example/` is sent; local measurement, nothing versioned or published; **the
   OpenRouter account privacy setting** (refusal of training on prompts / zero retention)
   **remains to be verified by the operator** - not verifiable from the repository.
2. **Work: `example/` alone** (20 chapters of the same work in Chinese and English). Three chains:
   - **A - zh->fr**: Chinese EPUB, 20 chapters, work `wpilot` - main technical pilot (cost,
     duration, flag rate, V-8a provenance);
   - **B - en->fr**: English EPUB (fan translation), work `wpilot-en` - non-Chinese smoke **and**
     live demonstration of the V12/E-5b finding: the credits `Translator: ... Editor: ...` must appear
     as narrative and as entities in the bible (expected defect, to observe, not to fix here);
   - **C - fr->en**: French EPUB exported from A (`export wpilot`), work `wpilot-fr`, 3 chapters -
     fr->en smoke.
   **No contamination witness is available**: the pilot is **technical** and supports no
   quality conclusion; the contamination probes run without `--witness` (read as "non-witness
   work", the work being very diffused). The little-diffused witness remains **open** (exit criterion
   **Note 02/12/2026**: `wwitness` is declared witness (created after the training cutoff of the
   models, operator declaration) and was probed: 5 probes, reconstruction 0 %, drop +0,10,
   no warning; this result holds only for these 5 probes. The configured qwen judge could
   not be used (>10 min/call); the probe ran with deepseek and 1 pass in the database
   copy. The bench did not finish: the measurement comes from the production function with the same
   sampling.
3. **Models** (imposed by the operator on 27/10 among the OpenRouter catalog; all publish structured
   output and reasoning, context >= 1 M, from 0,14 to 0,44 USD/M input) - distinct families where
   the guardrail requires it:

   | Role | Model | Family | Setting (carried by the model line) |
   |---|---|---|---|
   | `translator`, `analyst`, `council` | `xiaomi/mimo-v2.6-pro` | xiaomi | thinking on (`toggle` profile) |
   | `extractor`, `summarizer`, `chapter_rule_generator` | `xiaomi/mimo-v2.6-flash` | xiaomi | thinking off |
   | `judge` | `deepseek/deepseek-v4.1-flash-1017` | deepseek | thinking off; confirmed on 02/12/2026 (D-J18), `max_token:32768`, `output:json_schema` |
   | `namer` | `qwen/qwen3.8-flash` | qwen | thinking on (`budget_tokens` profile, no budget) |
   | `reviewer`, `second_chance_translator` | `z-ai/glm-5.3-flash` | z-ai | thinking on (`medium` effort refused by the published `low/high/max` profile -> thinking only) |

   Constraints verified by `scripts/pilot_setup.py`: `judge` != family of `translator`;
   `namer` != `reviewer` != `council` (qwen / z-ai / xiaomi); `second_chance_translator` != `translator`
   and != `judge`. **`second_chance_translator` is a required role** by `config_ready` (all roles
   except `namer`): it is assigned, and the **`second_chance_enabled` gate remains closed**. `.env` contains
   `FACTORY_SECOND_CHANCE=1`: the database prevails, the setting is set closed. No model has an
   usable effort profile for `translator`: **no effort escalation** on difficult windows
   (`toggle` profile, D-M20) - known limit of this pilot. **The judge choice is a hypothesis** (small
   cheap model): its capacity is measured in B-8 (capacity guard).

   **Current state as of 02/12/2026**: the `judge` role is `deepseek/deepseek-v4.1-flash-1017`
   (deepseek family), thinking off, `max_token:32768`, `output:json_schema`; `qwen/qwen3.8-flash`
   is abandoned as judge (600-850 s/call, repeated errors; D-J18). The current translator is
   `z-ai/glm-5.3-flash` (D-J12); the other rows of the table remain the state of the 27/10 pilot.
   The requalification with `google/gemini-3.1-pro-preview` (D-J20) is done:
   kappa test 0,041 (major bar) and 0,087 (E.6), ECE 0,847, **NOT eligible**;
   no tested judge passes the guard, human control remains mandatory.
   The last registered family `openai/gpt-6.1-sol` (D-J21) is measured:
   kappa test -0,011 (major bar) and 0,061 (E.6), ECE 0,693, **NOT eligible**.
   Panel closed: deepseek remains the closest on the decisive measurement (0,138),
   gpt has the best calibration (ECE 0,693) but no judge approaches
   0,30/0,10; configured judge and thresholds unchanged. The
   judge = translator diagnostic (D-J23, glm-5.3-flash) gives kappa test -0,059
   (major bar), sensitivity 0/11, acceptance 96,7 %: the low kappa is an
   effect of a rare class and of judge laxity, not a mapping defect; the
   diagnostic is not a production configuration (deliberate violation
   of D-M9 in a database copy).
   **Update of 04/12/2026 (D-J24, amended by D-J25)**: the judge
   calibration/adjudication reference is now `anthropic/claude-opus-5.5`;
   the initial recalculation on 60 cases gave judge major kappa 0,302, kappa test
   0,278, ECE 0,281 (arms 1/3/10 kappa 0,366/0,294/0,222, ECE
   0,251/0,229/0,244; Kimi kappa 0,302, ECE 0,405). The Opus gold extended to 100 cases
   supersedes this 0,302 for the judge and the proxy: judge kappa 0,115 (CI -0,078,
   0,424), ECE 0,319 (CI 0,228, 0,419), proxy kappa -0,080, 5 Opus repairs of which
   the judge catches 1 and the proxy 0; test alone kappa 0,168 / ECE 0,375,
   eligible only N=94 kappa 0,155 / ECE 0,310. **NOT eligible on both counts**
   at N=100. The prompt alignment (D-J25, 04/12/2026) is **negative**:
   aligned-1 kappa 0,414 versus baseline 0,474 (delta -0,060), aligned-3 -0,023
   versus 0,366 (delta -0,389), ECE 0,234/0,277 > 0,10. The number of passes
   does not explain the kappa (elbow at 3 passes but no eligibility). The
   audit of production positives (D-J26, 04/12/2026) confirms the diagnostic: on
   17 QA lines / 16 flagged segments (7 severe: 6 major + 1 critical; 9
   minor), the severe positives are 7/7 real but only 4/7 confirmed
   major/critical (PPV 57,1 %, Wilson 25,0-84,2 %), 3/7 degraded to minor, 0
   fabricated; the controls carry 1/16 major/critical false negative (C024) and
   6/16 minor or worse. An automatic repair on each major
   would over-repair 3/7 severe; an automatic acceptance would miss 1 major +
   5 minor on 16 controls. The judge is a useful triage, not an
   autonomous gate: it remains **consultative opinion only**, without change of threshold,
   prompt, model or pass; the model/passes/prompt/same-model hypotheses
   are closed negative. Next measurements: grid redesign with an
   enriched positive set, or acceptance of the consultative opinion. J9/R1 remain open;
   thresholds unchanged.
4. **Budget**: `budget_usd` = **10** (per run, pause at 90 %). Worst case of the three chains: 30 USD,
   below the remaining credit of the key. Expected estimate of a few dollars (on the order of 0,4 to
   1 M tokens depending on the model of `architecture.md` section 13) - **to be replaced by the measured cost**.
   `llm_max_concurrency` and `llm_phase_concurrency` left at 8 (`.env` values).

**E.1 Environment** (do not reuse `factory.db`: schema prior to LiteLLM, without `llm_*` tables;
the old local configuration `models.yaml.local` is no longer read by anything). **Done on 27/10**:
```
$env:FACTORY_DB_URL = "sqlite+aiosqlite:///./pilot.db"     # base de pilote (ignorée par git)
uv run python scripts/pilot_setup.py       # backend OpenRouter (clé du .env chiffrée), modèles, rôles, réglages
```
`pilot_setup.py` (idempotent, without generation call) refuses any database whose URL does not contain
`pilot`, registers the models with their published metadata, assigns the 10 roles, sets the settings
(`budget_usd` = 10, `second_chance_enabled` = false, lingua false, `llm_timeout_s` = 1800, concurrency 8) and
verifies `config_ready`. The web UI (`web-user`, `npm run build`, `translate-factory web`) is necessary only
to follow and drive the jobs. Current judge state: no tested judge is eligible (D-J19 to D-J29);
since D-J24 (04/12/2026), `anthropic/claude-opus-5.5` is the designated reference for
the judge calibration/adjudication, the sonnet-5.5 proxy remaining an outlier (kappa -0,080 on the extended
Opus gold). The extension to 100 cases supersedes the kappa 0,302 of the 60 cases: judge kappa 0,115, ECE 0,319,
5 Opus repairs of which the judge catches 1; the capacity guard fails on both counts (kappa and ECE),
the number of passes does not explain the kappa (elbow at 3 passes, no eligibility), and the prompt
alignment (D-J25) is negative. The audit of production positives (D-J26, 04/12/2026) confirms the
diagnostic: 7 severe positives (6 major + 1 critical) and 9 minor, 4/7 severe confirmed
major/critical (PPV 57,1 %, Wilson 25,0-84,2 %), 3/7 degraded to minor, 0 fabricated, and 1/16 false
negative major/critical in the controls (C024): the judge is a useful triage, not an
autonomous gate. Required remaining: human/Opus adjudication and grid redesign with an enriched positive set (or
acceptance of the consultative opinion), otherwise consultative judge only; J9/R1 remain open, thresholds
unchanged. D-J27 (04/12/2026) sets the judge as **consultative opinion as target production state**:
no autonomous gate, thresholds (`kappa >= 0,30`, `ECE <= 0,10`), model (`deepseek`), prompt and passes
(default 3 / reinforced 10) unchanged until an approved measured replacement; any evolution must be
a pre-registered experimental rubric (enriched set, test/challenge split, capacity guard,
explicit operator approval) and the v7 experiment remains open, outside a production decision.
**Update of 04/12/2026 (D-J28)**: the v7 experiment is now **closed**; it is
**negative for eligibility** (ECE acceptance 0,26-0,36 on each set, capacity guard failing
everywhere; 3 passes do not correct the ECE and degrade the challenge kappa, 0,452 versus
0,619) but **positive for the severity design** (panel kappa 0,115 -> 0,469, test 0,168 ->
0,570, challenge 0,518 -> 0,619; challenge major precision 0,571 -> 1,000; C008/C011/C029
degraded to minor; 3/6 Opus repairs missed). No production promotion: the judge remains
`deepseek`, consultative opinion only, thresholds and passes unchanged. Next options:
correction of the confidence calibration (ECE) or definitive acceptance of the consultative opinion,
without production change outside a pre-registered calibration passing both legs and
explicit operator approval.
**Update of 04/12/2026 (D-J29)**: the post-hoc confidence calibration is
**closed negative**. On 626 adjustment cases (39 dev + 587 Opus labels, 20 positives
of which 18 enriched), the test (61) and the challenge (32) unchanged and disjoint, the
combined verdict is **FAIL**: test/challenge ECE **0,2565 / 0,2546** (v7-1) and
**0,2331 / 0,2605** (v7-3), kappa unchanged and good (0,570 / 0,619 for v7-1),
raw AUC **0,604 / 0,619**, all populated bins overestimated. The only map that
passes numerically is a constant without skill at the base rate (0,0798 /
0,0998), explicitly non eligible, reported only as a prevalence
floor; no production artifact is eligible. The judge remains
**consultative opinion only**: no v7 prompt, no map, no threshold or pass
changed, no integration. Any future work must redesign the confidence
output or accept the consultative opinion, with pre-registered calibration and
explicit operator approval; J9/R1 remain open.
**Update of 04/12/2026 (D-J30)**: routing applies the consultative opinion:
the judge no longer produces `repair`, only `flagged`; only the blocking deterministic
checks repair, and `repair_targets` ignores the judge's
issues. Thresholds, score, prompts, model, passes and second chance unchanged;
D-J27 remains in force, J9/R1 remain open.
Tracking is carried by the judge backlog of `docs/CHECKLIST.md` section 10, OPEN and blocked by
design until the end of the judge's independent units.

**E.2 Ingestion and inspection**
```
uv run translate-factory ingest "example/修真四万年_第1-20章.epub" --work-id wpilot --target-lang fr
uv run translate-factory ingest "example/Forty Millenniums of Cultivation CH 1-20.epub" --work-id wpilot-en --target-lang fr
uv run translate-factory status
```
Record for each work the anomaly report (chapters, holes, fallbacks) and the detected
source language (`zh-s`, `en`). On `wpilot-en`, note the credits ingested as narrative (E-5b).

**E.3 Pre-pass (whole work: see the E.4 warning)**
```
uv run translate-factory prepass wpilot --concurrency 4
```
Record: entities, decisions, residual collisions, composite inconsistencies, bounded summaries,
**undecided** entities (web UI, Bible screen). A `prepass-wpilot` run appears in `llm_calls`.

**E.4 Translation: `bench` (== full translation for 20 chapters)**
```
uv run translate-factory bench wpilot --sample-size 20 --probe-size 5
uv run translate-factory export wpilot
```
With 20 chapters, the sample is the whole work. Without `--witness` (see E.0.2). Record the summary:
segments, accepted/flagged/repairs, cost, duration, extrapolation, contamination warnings.
**Trap**: for a sample smaller than the work, `bench` keeps the contiguous window that covers
the strata best - not necessarily the first chapters - whereas `prepass --chapters N` bounds the
bible to the first N. **For B and C, always pre-pass the whole work** before a partial `bench`:
```
uv run translate-factory prepass wpilot-en --concurrency 4
uv run translate-factory bench wpilot-en --sample-size 5 --probe-size 0
uv run translate-factory ingest "artifacts/export/<epub français de wpilot>" --work-id wpilot-fr --source-lang fr --target-lang en
uv run translate-factory prepass wpilot-fr --concurrency 4
uv run translate-factory bench wpilot-fr --sample-size 3 --probe-size 0
```
Run B and C **after** A: C depends on the export of A, and a first failure of A saves B and C.

**E.5 Quantified report** (read-only)
```
uv run python scripts/pilot_report.py wpilot
```
Prints: calls/tokens/USD per run and role (**judge share**, to compare with the model of `architecture.md`
section 13; models outside the SDK map cost 0 $ - the **tokens** are authoritative), translation statuses per
segment, and the **V-8a verification** (all judge passes carry `issue_keys`; return code 1
otherwise). To record in the CHECKLIST: real cost, duration, judge share, `flagged` rate.

**E.6 Annotated set - interim procedure (V-16 absent)**
1. Fix before looking at any judge output: each **chapter** goes to `dev` or `test` by
   `sha256(chapter_id) mod 2` (no context leak between sets); >= 30 segments per half,
   stratified by `evaluation.bench.segment_stratum` (dialogue, action, poetry, system, lore).
2. Annotate **blind** (no status, issues or judge confidence visible) on the bilingual JSONL of
   the export, with the MQM grid of `judge.md`: per segment `human in accepted | flagged | repair` and
   the issues `(category, severity, excerpt)`.
3. Merge into the `calibrate` format (judge issues, `confidence`, `checks` read from `qa_results`):
   **to be done by V-16** - do not annotate at scale before the export and the merge exist.

**E.7 zh->en ratio measurement (already done on 27/10, without LLM)**: local `scripts`, output
`artifacts/probes/example-zh-en/ratio_chapters.jsonl` (git-ignored); verdict and figures: section 6.1 H5.

**E.8 J1 exit (go J2)**: V-8a verified; cost/duration/extrapolation and judge share recorded;
0 failed job, 0 unresolved `LlmTruncatedError`; en->fr and fr->en E2E smoke passed; V-16 delivered then
annotated set >= 60 segments (30 dev + 30 test) constituted, including the witness work.

**E.9 Stage 1 - "targeted repair" vs "re-translation" evaluation (operator, 29/10)**
Evaluation project, not a pipeline patch (E.17.4 bis: no routing constant moves).
1. **Sample**: 50 segments published in French translation - culture-dense passages
   (risk notes of the pre-pass: chengyu, politeness formulas, character address) and
   passages judged the most difficult by the judge; trivial passages excluded. Dev/test split
   by the frozen rule `sha256(chapter_id) mod 2`, each half >= 3.
2. **Routes**: for each segment, the "targeted repair" route (repair.md + judge issues
   + failing checks, `repair_window`, `translator` role) and the "re-translation from the
   start" (scene analysis + `translate_window`, same model and same assembled context);
   the published output serves as baseline. All the runs are logged
   (`run_id=repair-eval-<work>`, ID/fingerprint keys).
3. **Score**: `anthropic/claude-sonnet-5.5` alone, reference judge (E.17.4 quater), MQM
   grid of `judge.md` with context (style guide, summaries, entities, window); H1-H4 verdicts
   derived mechanically (E.17.4 bis); rejection on a single failing test.
4. **Acceptance**: thresholds of `judge.md` (E.17.4 ter); if the thresholds are not reached,
   iterate on `judge.md` on operator decision and re-calibrate - never in the code.
5. **Deliverables**: report (`artifacts/eval/repair-eval-<work>.md` + `.json`) with the 50
   segments, the LLM runs, the scores, the rejected hypotheses and the final quantified arbitration
   (rejection rate, paired wins, severity score); extract of `judge.md` if thresholds
   moved; complete `llm_calls` trace (roles, models, prompt versions, keys).