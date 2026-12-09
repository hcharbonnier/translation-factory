# Progress checklist - consolidated state as of 08/12/2026

The project's **single** checklist. It absorbs `CHECKLIST-migration-litellm.md` (deleted on
27/10) and follows the **single plan** `docs/plan.md` (which replaces `plan-qualite-pipeline.md`,
`plan-validation-hypotheses.md` and `plan-nommage-entites.md`). Decision details are in
`docs/plan.md` and `docs/rapport.md` ; this page carries only the **state**.

Convention: `- [x]` done | `- [ ]` to do | `- [!]` alert. Proof = code + test present.
The identifiers (`B-6`, `J2`, `V-8a`, `H11`...) refer to `docs/plan.md`.

Reconciliation reference as of 08/12/2026: HEAD `dd59fa6` (= `main` = `litellm`, merge of
`feat/series-multiarc-final`) ; the old `master` branch was deleted (no unique commit) and
`main` was first created at `b701d59` from `litellm`. The deployed image is
`translation-factory:litellm-6476e82` (id
`sha256:4bee3c938f2b37bde8cfed1b30a1f85db13b48b92305f3322c34f1843a3d3cb1`), which replaces
`litellm-69ed523` ; `tf-web` healthy, HTTP 200 ; rollback point `tf-web-prev-69ed523` ;
pre-deployment backup `integrity_check=ok` ; `open-webui` and `cloudflared` intact ;
detail section 20 (deployment `69ed523`) and section 21 (post-deployment session). The test counters
below are the remote `ai` measurement at `72683ab` (before the fix), then the full suite
at `69ed523` (after the fix), then at `6476e82` (section 21) ; the verifications of the 08/12
batches are cited in section 19.
Default SQLite path, `ai` measurement at `6476e82`: **3483 passed, 2 skips, 0 failure** in
132.48 s ; at `69ed523`: **3470 passed, 2 skips, 5 warnings, 0 failure** in 163.09 s ; at
`72683ab` (before the fix): **3458 passed, 2 skips, 1 failure**
(`test_inline_tag_regex_inventory_is_not_divergent`, fixed test-only).
The 2 skips are the expected skips of the SQLite path
(`tests/unit/test_generic.py::test_target_language_id_with_real_lingua`, optional module
`lingua` not available ; `tests/unit/test_migrate.py::test_upgrade_schema_on_postgresql`,
`FACTORY_TEST_PG_URL` absent, this test only runs on the PostgreSQL path).
`mypy` (**209 source files**) and `ruff check src tests` clean at `69ed523`, and clean at
`6476e82` (section 21) ; webui `npm test` on `ai` (**201 tests**) and `npm run build` OK. Detail of
the regression and the deployment in section 20 ; post-deployment session in section 21.
Flaky fixed on 29/10:
`test_stop_active_refuses_unconfirmed_conflicts_over_api` (`held` event shared and never
re-cleaned between two waits - race on the `running` status under load). *(Methodological
trap proven three times: an "uncommitted" handover described an already committed state -
always re-check the git state and the counter on replay.)*

`ruff` is clean at `6476e82` (`uv run ruff check src tests`, section 21).

PostgreSQL path (`FACTORY_TEST_PG_URL` on PostgreSQL 16): **1815 tests green, 0 skip**
(PostgreSQL measurement of 02/12, separate line ; detail section 10).

## 0. Cross-cutting (permanent)

- [x] Non-regression: full suite, strict mypy, ruff at each batch
- [x] Backend logs on stdout (`configure_logging`, `FACTORY_LOG_LEVEL`) - 23/10
- [x] Invariants 1-9 upheld (idempotency keys on IDs/versions, append-only bible, complete
      `llm_calls`, judge/translator separation, invalidation by hash) - verified 22/10 ; invariant 5
      requalified as an admin responsibility (D-M9) ; invariant 6 strengthened by the prompt
      content fingerprint (27/10)
- [x] Multilingual rule: no linguistic rule hard-coded outside `factory/languages.py`
      (`fr` exemption of export labels lifted at E-4: `chapter_label`/`glossary_label`/
      `notes_label`/`description_template` per profile)
- [x] Invariant 8 **closed and J8 finished** (G-1 -> G-4, 06/11): audit -> targeted invalidation ->
      re-translation -> re-audit, bounded and persisted ; stylistic drift, T/V and names as of date
      and per segment ; only localized `blocking` findings reopen ; `AGENTS.md` updated
- [!] Planned backup: SQLite automation installed at user level on `ai`
      (`<remote-workspace>/translation-factory-data/backup_sqlite.sh`, cron `15 3 * * *`,
      online `Connection.backup()`, `integrity_check=ok`, 14-day retention, log
      `backups/backup.log`) ; the delivered systemd units remain **not installed** (no general
      sudo ; PostgreSQL-oriented units incompatible with the SQLite production) -
      documented blocker, not a code defect. Native drill done 02/12, see section 10.

## 1. Pipeline foundation - finished (M0-M5, 15-16/10)

- [x] **M0 Ingestion / IR**: TXT+EPUB parser, normalizer, cleaner, segmenter (stable IDs
      `w{work}.c{chapter}.p{index}`), arcs, anomaly report ; multilingual (deterministic encoding,
      "never 0 chapter" fallbacks, `--chapter-regex`, volumes, LLM chapter-rule assistant) - 15-21/10
- [x] **M1 Pre-pass / translation bible**: map-reduce, reduction + LLM validations, nomenclature, style
      guide, arc/work summaries, `reviewer` review + batched council, versioned `runs` freeze - 15/10,
      hardening 19-21/10
- [x] **M2 Translation / QA**: Aho-Corasick alias index, assembled context (stable prefix,
      `context_hash`), scene analysis, segmented translation, deterministic QA, MQM judge, routing,
      targeted repair (max 2), benchmark - 15/10
- [x] **M5 Export**: typography per profile, rebuilt EPUB, optional glossary, bilingual JSONL,
      idempotency tested - 16/10
- [x] **Multilingual**: `zh-s`/`zh-t`/`ja`/`fr`/`en` profiles + `other` fallback, migration `0004`,
      nomenclature per profile, ratios per pair (`RATIO_BOUNDS`) - 16-19/10
- [x] **C1-C2 (SOTA)**: aliases/merges, summaries, real costs + budget, inflected term check,
      call matrix ; multi-pass MQM judge + kappa calibration, adaptive routing,
      omission detection, stratified bench + contamination trap - 18/10

## 2. Entity naming - delivered 27/10 (`N1`...`N9`), extended D-N10/D-N11

- [x] **N1** no more persisted non-decision (`decide()` without identity fallback)
- [x] **N2** `namer` role (optional, `analyst` fallback), `prepass/naming.py`, `prompts/v5/namer.md`,
      `prompts_version = "v5"` switch (N9)
- [x] **N3** full-coverage review, risk-based routing `needs_council`, collisions resolved,
      `human`/`inherited` never reviewed
- [x] **N4** composed entities (`prepass/composition.py`, pattern (v), tally `composite_issue_count`)
- [x] **N5** `term_decisions.confidence` column (migration `0020`), pre-0020 resume fallback
- [x] **N6** web UI: strategy/confidence columns, filters, undecided indicator, bulk
      actions (ratification of proposals, naming of undecided), `namer` guide card
- [x] **N7** `rename-entities` (`rename` job, CLI, upper-bound preview, invalidation)
- [x] **N8/N9** docs (`architecture.md` section 6 in three levels, `rapport.md` D-N1...D-N11, `AGENTS.md`)
- [x] Residual B5 (review beyond `TOP_N`, collision resolution) closed by N3
- [x] **Annotated proper-noun dataset per pair** (zh->fr) **delivered on 02/12**:
      `tests/fixtures/naming/zh-fr.jsonl` (108 candidates: wpilot 80 capped at the most
      frequent entities, wwitness 28) ; deterministic extraction (alias/Aho-Corasick), a single
      proxy annotator `anthropic/claude-sonnet-5.5` (D-P2, **machine**: inter-model agreement,
      not human truth) ; schema `tests/unit/test_naming_fixture.py` (canonical ASCII/LF JSON,
      uniqueness, enums) ; generator `scripts/build_naming_set.py`
- [x] **Naming evaluation protocol**: ablations (a)->(d) **measured on 02/12/2026**
      on the annotated set (`scripts/eval_naming_ablations.py`, artifact
      `artifacts/naming-ablation/results.json`) -> `docs/plan.md` section 7, J1. 104 names scored
      (4 `ambiguous` excluded), machine labels from a single proxy annotator. Processing accuracy:
      (a) identity fallback 15.4% and 108 untraced fallbacks -> FAIL of the criterion ;
      (b) mechanical only 17.3%, 0 fallback -> PASS ; (c) namer 97.1%, 108/108 decided, 5 calls,
      0.0222 USD -> PASS ; (d) + council 97.1%, 108/108 decided, 8 calls, 0.0190 USD -> PASS.
      Total cost 0.04123 USD. Measurement models (substitution only, production config
      unchanged): namer `deepseek/deepseek-v4.1-flash-1017`, reviewer `z-ai/glm-5.3-flash`,
      council `xiaomi/mimo-v2.6-pro` ; `qwen/qwen3.8-flash` failed on rate limit. Separation
      of models: proxy gold labels `sonnet-5.5`, predictions (c)/(d) deepseek/glm/mimo,
      no overlap ; matrix (c)/(d): 88 translate->translate, 0 translate->keep,
      13 keep->keep, 3 keep->translate. (a) is a measurement counterfactual, never persisted by
      production (D-N1). **Caveat closed on 05/12/2026 (D-N11)**: the normal pre-pass no longer
      persists any mechanical decision and gives the namer the whole scope, with bounded
      candidates and the binding naming policy ; (c) and (d) now describe
      production behavior, (c) literal remaining the measured historical state (0 calls).

## 3. Pipeline quality - batches A and B (largely delivered)

### 3.1 Batch A - corrections of corrections: **delivered** (27/10)

- [x] **A-1** `context_hash` covers aliases, core and summary texts ; `CONTEXT_RENDER_VERSION = 3` ;
      `_prev_summary`/`_last_translated` factored out - `test_context_hash_coverage.py`,
      `test_continuity.py`
- [x] **A-2** `core_limit` wired - `test_assembler.py`
- [x] **A-3** alignment validated at the source (duplicates/invented IDs filtered, targeted recall of
      missing ones) - `test_translation_pipeline.py`
- [x] **A-4** last-batch seam + bounded cascade (`BookWorkflow`) - `test_book_workflow.py`
- [x] **A-5** aggregated `seam-*` budget, `BudgetExceeded` non-retryable
- [x] **A-6** second chance: published status, `second_chance_min_gain` margin, `reasoning_effort`
- [x] **A-6 remainder**: margin measured on 02/12/2026 (paired A/B, 23 windows wpilot+wwitness,
  judge substituted `deepseek/deepseek-v4.1-flash-1017` `thinking:off` because `qwen/qwen3.8-flash`
  unusable). Mean gross MQM gain +0.0097 (95% CI -0.0113..+0.0292), 15 increases / 8 decreases
  (two-sided sign p=0.21), 0 ties. At `min_gain`=0.05 the gate selects no
  window (0/23, realized gain 0) ; 4 windows exceed +0.05 on score alone but 3 fall back
  to verdict `repair` and 1 loses an accepted segment (order rank -> accepted -> score). The threshold
  is therefore not the lock on this data: 0.05 is kept as preregistered, without
  proof that it is too low or too high ; requalify the second-chance candidate before
  any default opening. Detail: `artifacts/sc-gate-results.json`.
  The `second_chance_enabled` default remains **false** ; no default activation is decided.
- [x] **A-7** hygiene (`extract.md`, docstring, `source` parameter, tie-break `(attempt, id)`)
- [x] **A-8** visible degradations in the tally (`variant_pairs_dropped`, `unfound_forms`,
      `profile_fallbacks`, `seam_skipped`) - `test_degradations.py`
- [x] **D-1** anti-spoiler as of date: aliases, entities, decisions filtered by
      `from_chapter`/`first_chapter`/`revealed_at_chapter`/`valid_from_chapter` ; `alias_of` link
      dated and consumed in the rendering and the index (J6) - `test_alias_anti_spoiler.py`
- [x] **F-3** segment type rendered `[id|type]`

### 3.2 Batch B - SOTA QA

- [x] **B-1** judge prompt v5 (six axes, scale, counter-examples, `quote`, anchored confidence) -
      `test_judge_prompt_v5.py`
- [x] **B-2** MQM score normalized by source volume, `SCORE_VERSION = "mqm1-window"`, migration
      `0021` - `test_routing.py`, `test_migrate.py`
- [x] **B-3** per-segment verdict, focused `sc_targets`, pinned status, `is_better` by number
      of accepted, `SEGMENT_SCORE_VERSION = "mqm1-segment"` - `test_routing.py`, `test_review.py`
- [x] **B-4** lossless aggregation (severity-free key, `critical` floor, widened marking,
      `fallback_severity`), confirmation pass `judge_confirm.md`, reordered seeds,
      `JUDGE_PASSES_MAX = 10` - `test_judge.py`, `test_judge_guard.py`
- [x] **B-5** generic checks `qa/generic.py` (7 checks), rapidfuzz `3.14.6`, lingua
      optional `2.2.0`, `LanguageProfile.script`, `generic_*` thresholds - `test_generic.py`
- [x] **B-6 (gradation)** `DeterministicCheck.severity` (`blocking`/`warning`), `route()` only repairs
      on `blocking`
- [x] **Gradation doctrine (plan section 2.2) applied on 29/10**: `copy_of_source` and
      `target_language_id` requalified as `warning` until `V-13` (false positives not measured by
      any probe) ; **30/10 (V-13)**: `copy_of_source` **promoted `blocking`** (verdict `ok`
      with data: 20 real zh<->en chapters, 0 FP/0 FN, healthy witness) ; `target_language_id`
      remains `warning` - `lingua` absent from the measurement, no promotion without data
- [x] **B-9 (partial)** `check_tu_vous` per segment, rules as of date - `test_tu_vous_cases.py`
- [x] Debt absorbed (01/12): `qa_results.checks` canonical encoding (`db/qa_payload.py`,
      native JSON write, unified readers)

## 4. Remaining roadmap (follows `docs/plan.md` section 5)

### J1 - Measurement prerequisites *(blocks the rest)*

- [x] **V-8a** `JudgePass.issue_keys` persists the issue keys per pass `(segment_id, category,
      severity)` (sorted, deduplicated, without description ; `None` = pre-V-8a row, `()` = no
      defect ; absent from `to_dict()` if `None`) - 27/10; proof: `tests/unit/test_judge_batching.py`
      (`test_pass_provenance_records_issue_keys_per_pass`, `test_pass_without_issue_keys_stays_readable`)
- [x] Baseline tags (annotated, 27/10): `baseline-0-pre-qualite` -> `bc03800` (the "0" state, before the quality plan) and `baseline-ab-v8a` -> `aeed2ca` (A + B-1...B-5 + V-8a, starting point of the pilot)
- [x] **Pilot decisions taken on 27/10** (plan Annex E.0): sending the text to OpenRouter accepted
      (account confidentiality to be checked by the operator) ; `example/` work alone (A zh->fr 20 ch.,
      B en->fr, C fr->en) without a contamination witness ; imposed models xiaomi/mimo-v2.6-pro.flash,
      deepseek/deepseek-v4.1-flash-1017, qwen/qwen3.8-flash, z-ai/glm-5.3-flash ; `budget_usd` = 10
      then **raised to 1000 on the evening of 29/10** (operator decision: the real OpenRouter cost does not
      matter)
- [x] Pilot environment ready (27/10): `pilot.db` (ignored by git), `scripts/pilot_setup.py`
      (backend, 5 models, 10 roles, settings ; `config_ready` true), work `wpilot` ingested
      (20 chapters, 990 segments, 52,285 characters)
- [x] **Pilot A (zh->fr)** run on 28-29/10: `prepass` -> `bench --sample-size 20 --probe-size 5`
      -> `export` -> `pilot_report.py` - results section 13 ; cost of the **separate judge** (79.2% of tokens)
- [x] **Non-Chinese E2E smoke B (en->fr) and C (fr->en)** (plan Annex E.2/E.4) - 28-29/10, results
      section 13 ; credits ingested as narrative observed on B (E-5b, section 13)
- [x] **Annotated dataset** >= 60 segments per pair (30 dev + 30 test), blind, common MQM grid,
      stratified, **including a little-diffused work** - available witness: `example/unseen text/`
      ("The Silent Scream", `zh` and `en` versions, 29/10) - **constituted on the evening of 29/10**:
      zh witness ingested as work `wwitness` (3 chapters via rule `^第(一|二|三)个展厅`,
      143 segments, bible v6 frozen - the extraction failure `register='surnaturel'` was the occasion
      of the D-P1 fixes) ; zh->fr bench of the witness finished ; zh->fr pair dataset = **39 dev + 61 test**
      (sheets `wpilot` 60 + `wwitness` 40, folds `sha256(chapter_id) mod 2`) filled by the proxy
      `anthropic/claude-sonnet-5.5` (D-P2 - **labels validated by the operator on 29/10**:
      11 accepted / 71 flagged / 18 repair), merge `annotate-merge` + `calibrate`:
      **kappa = 0.169 (dev, suggested threshold 0.75)** / **kappa = 0.357 (test, suggested threshold 0.85)** against
      0.60 operational, accuracy 0.69 / 0.74 - inter-model agreement (delegation D-P2
      validated), not judge/human
      - Root fix found on this occasion: the V-16 merge read the QA **per row**
        whereas `_persist_qa` anchors **one pair per window** on the first published row
        (resolution by `context_hash`, BF-10) - mutualized in
        `persist.qa_rows_for_translation` and restricted to the segment (B-3). Without it, the
        unanchored rows read `issues=[] / confidence=0.0` and kappa = 0 was artifactual.
- [x] `ratio_calibration` measurement zh->en on `example/` (via V-11, local, never versioned) - 27/10: **`alert`**, 20/20 chapters flagged by the default bounds (observed ratio 4.20-4.84), proposed cjk bounds 4.21-4.84 ; does not calibrate zh->fr (plan section 6.1 H5)
- [x] `ratio_calibration` measurement zh->fr, en->fr and fr->en (02/12, without LLM): first zh->fr
      measurement, on the published translations and the paired EPUBs. wpilot zh->fr 0/990 FP per
      segment and 0/20 FP per chapter ; wwitness zh->fr 1/143 FP (0.7%) and 0/3 FP ; wpilot-en
      en->fr 0/20 FP ; wpilot-fr fr->en 0/20 FP ; verdict `ok` everywhere (preregistered threshold
      FP <= 5% per measured pair). Bounds in force: `RATIO_BOUNDS` zh->fr for zh->fr
      (narration 1.58-6.53), script families (latin 0.4-3.0) for en<->fr ; the proposed quantiles
      remain a proposal (proposed FP 1.1% wpilot segments, 2.8% wwitness
      segments). Reports: `artifacts/probes/<work>/2026-12-02.json` and
      `artifacts-seg/probes/<work>/2026-12-02.json`. Limits: the FPs are measured on published
      machine outputs, not on a human reference ; at chapter level, zh->fr
      only exercises the narration bounds (the probe maps each record to NARRATION)
- [x] **V-16** annotated dataset construction tool - **delivered on 29/10**:
      `evaluation/annotation.py` + CLI `annotate-export` (blind sheet: deterministic stratified
      sample per segment type on the published rows, dev/test split
      `sha256(chapter_id) mod 2` fixed at export, no machine signal) and `annotate-merge`
      (merge of human decisions with issues/confidence/checks persisted in the format of
      `calibrate`, two dev/test files) - `tests/unit/test_annotation.py`
- [x] `scripts/pilot_report.py`: read-only tally (costs/tokens per run and role, statuses, V-8a provenance) - 27/10

### J2 - Closing batch B *(finished on 30/10)*

- [x] **B-6 remainder** - 29/10: exhaustive collection per check (complete `segment_ids`,
      `details` bounded to 5 fragments + remainder counted - `test_deterministic.py`) ; **strengthened
      re-judge** (10 passes) before `flagged`, triggered by **inter-pass disagreement** on the
      presence of a `major+` defect (`qa.judge.interpass_disagreement`, `JudgePass.issue_keys`)
      - never the self-declared confidence (H9) ; threshold **fixed before measurement**: `1/3`
      (`Settings.judge_disagreement_rejudge`, plan section 6.3) - `test_judge.py`,
      `test_translation_pipeline.py`. Extended in review to the **two other gates** that publish a
      verdict: deferred second chance (`_run_second_chance_phase`) and targeted re-translation
      (`retranslate_segments`) - same safeguards (a single switch, never `repair`)
- [x] **B-7** extended judge context - 30/10: `build_judge_messages` carries **arc**
      (`blocks[1]`), **continuity** (`blocks[3]`) and **compact scene**
      (`judge_scene_block`: register + speakers of the batch, restricted to the segments
      of the batch, mute if the analysis has nothing to say) at the head of each message,
      before window and candidate, in the order of the translator's variable blocks ;
      `slice_context` keeps arc/continuity per batch (unchanged) and the scene is
      filtered per batch ; `plan_judge_batches` counts the scene (register in
      `base_input`, speakers in each segment's weight, `JUDGE_STRUCTURED_REQUEST_TOKENS`
      unchanged) and its fingerprint + `JUDGE_MESSAGE_VERSION = 2` enter the
      keys (`judge_key`, plan key): any verdict of the old format is
      re-judged, never served from the cache (invariant 6) ; wired on the
      gates that have the scene at hand (chapter QA loop, second
      chance via `candidate.scene` ; single-segment revision and targeted
      re-translation remain without scene - `None` = mute scene) ; `judge.md` **not
      edited** (E.17.4 ter: operator decision - its "Input" line does not cite
      the new blocks, to refresh on the occasion of a re-calibration) ;
      `plan_judge_batches` without scene = unchanged plan ; Stage 1 reports
      re-derivable for free (`repair-eval-score` keys unchanged, served from
      the cache) - `test_judge.py` (6 B-7 tests), `test_judge_batching.py`
      (2 tests)
- [x] **B-8** calibration (dev/test, dated `ThresholdSet` stamped on `qa_results`, judge
      capacity guard, H15 confirmation precision) - **30/10**:
      `calibration.sweep_thresholds` replays the **four deciders** (MQM weights, failure threshold,
      confidence threshold, confirmation mode rebuilt from the V-8a votes: `actuel` /
      `plancher` / `majorité`) on **dev** (2,205 candidates, preregistered grids),
      `replay_agreement` evaluates on **test** ; the replay decision is a parameterized MQM rule
      (escalation `repair` = penalty >= failure threshold), documented against the
      operational `route` rule (base kappa 0.006 on dev at threshold 0.6 - the 0.6 confidence
      is not operational and not calibrated, A12). zh->fr result: best candidate
      weights **25/5/1/0**, failure threshold **5**, confidence **0.75**, mode `actuel` -
      kappa dev **0.169** (accuracy 0.69), kappa test **0.302** (accuracy 0.62) ;
      `confirmation_precision` (H15): mechanism almost unexercised (0 confirmed, 1 refuted out of
      100 segments - register H15 (partial)) ; `capacity_verdict`: **capacity guard refuses the
      `judge` role for zh->fr** (kappa 0.302 < `Settings.judge_kappa_min` 0.6 preregistered)
      - human control required, the judge is not eligible to carry routing alone ;
      dated `ThresholdSet` written (`ts-2026-10-30-...`, `threshold_set_from_values` =
      same fingerprint as the current set) -> `artifacts/annotations/zh-fr.thresholds.json` ;
      **manual** application of the values (doctrine section 2.1, operational rule unchanged) ;
      `generic_*` outside the sweep (frozen by V-13) - `test_calibration.py`, `test_thresholds.py`
- [x] **B-9 remainder** - 30/10, **three-level calibration policy (review 03/12)**:
      `check_ratio` applies (1) the measured bounds of the pair (`RATIO_BOUNDS`, zh->fr
      unchanged, bounds per segment type, state `pair`) ; (2) outside a calibrated pair, the
      generic defaults of the **source script family** (`LanguageProfile.ratio_bounds`,
      preregistered 30/10, han (0.5, 6.0) / latin (0.4, 3.0)), state `default` explicitly
      not calibrated, `warning` only - no pair requires its corpus to run, `ja->fr`
      remains `default` without blocking ; (3) from `RATIO_ONLINE_MIN_SAMPLES = 30` segments
      **measured** (source length floor applied), **online** bounds
      `median*0.4 .. median*3.0` widened to the family bounds (`min`/`max`, at least as
      permissive), state `online` with provenance (`samples`, `median`, `bounds`,
      `source_family`, never raw text) ; the source length floor
      (`ratio_min_source_chars`: 10 han / 30 latin) excludes short segments - neither measured nor
      counted in the threshold ; the bounds proposed by the probe (V-7) remain advisory
      (re-measured 30/10 on `example/` zh->en: **0/20 FP** vs 20/20 with the 0.5-3.0 fallback),
      `zh->fr` calibrated unchanged ;
      `check_numbers` at **boundaries** (`(?<!\d)...(?!\d)` - no more "12"/"123" substring),
      **grouping separators** per profile ("10,000" <-> "10,000"), **Chinese numerals**
      via `chinese_to_int` (unit 十/百/千/万里, bare grammatical digits excluded, lexical
      stoplist 十分/千万/万千/万岁...), optional **"number in words"** table per target
      (`number_words` fr/en + string composition: "three hundred" = 3x100,
      "four hundred twenty" = 420), **canonical roman numerals** on the target side ;
      `check_dialogue_punctuation` via the **`TypographyProfile` of the target**
      (`dialogue_quotes`: `fr` « " " », `none` historical coverage ; target without profile =
      inert - other languages with E-1) - `test_deterministic.py`, `test_probes.py`,
      `test_languages.py`
- [x] **V-8** `reliability_table` + `ece` (preregistered threshold <= 0.10) + probe
      `judge_agreement` + H14 comparison - 30/10: V-8a votes carried to the annotated set
      (`annotate-merge` writes `passes` restricted to the segment, B-3 scope ; re-merge of the
      sheets, kappa unchanged 0.169/0.357) ; **H9 confirmed**: ECE = 0.645 (dev, n = 39) /
      0.627 (test, n = 61) - confidence oversold (mean 0.71-0.74 for 9-11% real
      accepted), no row below 0.6 ; **H14 weakly confirmed**: balanced disagreement
      0.514/0.537 vs confidence 0.500/0.500 (precision 1.0, recall 0.03/0.07 - both
      discriminators are poor) ; `calibrate` displays both sections
      - `test_calibration.py` (7 tests), `test_probes.py` (3 tests)
- [x] **V-13** FP/FN bench `copy_of_source` / `target_script` / `target_language_id` (H11) -
      30/10: `evaluation/probes.probe_copy_of_source` (real negatives =
      `parallel_corpus.parallel_chapter_texts` on two paired EPUBs, fabricated positives
      target = source, pinned witness `铁锈湖。 <-> Lake Rusty.`, `MIN_COMPARE_CHARS` guard)
      ; **verdict `ok` with data** on the 20 real zh<->en chapters of `example/`
      (0 FP, 0 FN on `copy_of_source` and `target_script` ; `target_language_id` **not
      measured** - `lingua` absent from the measurement environment) -> **`copy_of_source` promoted
      `blocking`** (preregistered gate crossed, doctrine section 2.2) ; `target_language_id`
      remains `warning` (no data = no promotion) ; **02/12: latin->latin corpus closed**
      (fixture `v13-latin-copy-corpus.jsonl` 0/25/50/100%, detection 100% and 0% without
      alert, additive detail `copy_similarity`) ; decision to promote `target_script` /
      `target_language_id` pending measurement on this corpus - `test_probes.py`,
      `test_parallel_corpus.py`. **Activation of `lingua` (measurement to come)**: optional extra
      pinned `lingua-language-detector==2.2.0`, install with `uv sync --extra lingua` then
      set `generic_lingua_enabled=true` ; measured default threshold
      `generic_lingua_min_confidence=0.5` (never a hard dependency ; without the package the
      check remains inert and reports) - `test_generic.py`
- [x] **Witness contamination (02/12)**: `wwitness` is a little-diffused witness, created after the
      training cutoff of the models (operator declaration of 02/12/2026). Probes
      `evaluation/contamination.py` on 5 segments (stratified sample of the whole work):
      reconstruction of masked names 0%, confidence drop on substituted entities +0.10,
      no warning ; `wpilot` (non-witness, contrast): reconstruction 0%, drop +0.00.
      This result measures only these 5 probes: it does not establish the absence of contamination
      beyond. Reports: `artifacts/probes-ratio-contamination/contamination-wwitness.json`,
      `contamination-wpilot.json`. Limits: the configured judge `qwen/qwen3.8-flash` could not
      be used (>10 min/call, errors) ; the probes ran with
      `deepseek/deepseek-v4.1-flash-1017` and 1 pass, in the DB copy only ; the bench
      itself did not finish, the measurement comes from `run_contamination_probe` with the same
      sampling, not from the bench output ; 5 probes do not prove the absence of
      contamination
- [x] `ThresholdSet` (partial) - 29/10: migration `0022` `qa_results.threshold_set`,
      `qa/thresholds.py` (identifier `ts-YYYY-MM-DD-<fingerprint>`, SHA-256 fingerprint of the values),
      stamp placed on **all** QA writes ; **fixation date**
      `Settings.thresholds_fixed_at` (preregistered 27/10) ; each value read at its single
      source. 30/10: **dated sets written by B-8** - `threshold_set_from_values` (same
      fingerprint as the current set) + artifact `zh-fr.thresholds.json` carrying the candidate set.
      **Remaining**: routing constants (`routing.py`) -> `Settings` - `test_thresholds.py`
- [x] **Operator decisions of 30/10 (plan section 4.5 D-J1...D-J4)**: judge switched to
      `openai/gpt-6.1-sol` (`pilot_setup`, families respected != translator != annotator) ;
      "Input" line of `judge.md` refreshed (B-7 blocks, grid and thresholds unchanged) ;
      proxy `claude-sonnet-5.5` = reference review of the annotated set (D-P2 extended).
      **`max_token` incident (30/10, resolved)**: a re-run of `pilot_setup` set the
      script's `max_token` on roles historically without them -> role specs changed
      -> **the whole idempotency key space of the corpus diverged** (scenes/translations not
      replayable, `context_hash` not reproduced). Restoration of the historical specs
      (`max_token = NULL`, except `judge` role) + **anti-re-key guard** in `pilot_setup`
      (a registered model / a role assigned to the same model is kept as is ; only
      a model change reassigns). Associated gateway fix:
      `_request_temperature` (reasoning GPT-5+ family = `temperature=1` only -
      `UnsupportedParamsError` verified on the real provider ; `test_llm_client.py`).
      **Documented trap**: scene keys carry the **formatted** prompt
      (`_format_prompts`, language placeholders), never the raw file.
      **Capacity measurement of the new judge (30/10, full re-judge of both works,
      rebuilt set)**: kappa dev **0.168** / kappa test **0.127** - **the guard also refuses
      `gpt-6.1-sol`** (kappa < 0.6) ; the B-8 sweep retains the operational values
      (25/5/1/0, failure 10, confidence 0.6) - D-J2 moot. Operator arbitration open
      (human control / another model / human review of the set - inter-model kappa).
      **D-J5 (30/10)**: guard lowered to **0.35** (configurable/modifiable by admin,
      `SETTING_SCHEMAS`), `judge` role returned to `deepseek` ; **fresh re-measurement
      (current B-7 messages + judge.md)**: kappa dev 0.168 / test 0.127-0.149 -
      **deepseek also refused** as is ; the **judge alone** gives kappa ~ 0.00-0.02
      (it accepts almost everything, 86% refused by the human) - the checks carry the
      little agreement. The morning's 0.357 (pre-B-7/pre-B-9 state) is not reproducible.
      Open points: judge severity (B-7 context) ; calibration of the checks
      (`names` blocking without FP probe ; zh->fr ratio bounds now measured on 02/12:
      0 FP on 990 wpilot segments, 0.7% on 143 wwitness segments).
- [x] **D-J6 + translator A/B bench (evening of 30/10, "Diagnose" then operator choice
      `gemini-3.1-pro-preview` / `gpt-6.1-sol`)**: re-measurement of
      `gpt-6.1-sol` under recalibrated checks - **kappa test 0.039** (worse than
      `deepseek` 0.203): its "severity" was only the artifact of the checks
      (`names` blocking), its majors miss the mark - **neither of the two judges
      is eligible** (guard 0.35), the ceiling is structural (recall).
      **Translator A/B bench** delivered (`evaluation/translator_ab.py` +
      CLI `translator-ab` + `proxy_annotation.fill_candidates_proxy`): the
      candidate **is** the gateway's `translator` role (D-M17 - trap found and
      fixed: `translate_window` routes by role, a silent swap was translating
      with mimo under the candidate's keys), real route, proxy labeling E.6
      identical to the set (key by candidate text fingerprint), paired report
      (refusal rate, improvements/degradations). **wwitness result (40 paired
      pairs)**: published refusal 90% vs candidate `gemini-3.1-pro-preview`
      95% - **the E.6 threshold saturates** ("everything minor -> flagged" refuses almost everything,
      all translators combined) ; **on the major axis gemini is better**:
      `repair` 8/40 -> 5/40 (-37%, 6 repairs avoided). The kappa ceiling is
      the **labeling threshold**, not the judge nor the translator. wpilot complement
      (+60 pairs) pending       (~50-segment windows: gemini output truncated,
      idempotent replay - `--chapters` to target the dense ones 2/3/5/10/12).
      `test_proxy_annotation.py` (candidate variant), `test_llm_client.py`.
- [x] **D-J8 major bar of the set (evening of 30/10)**: `human_decision_major`
      (>= 1 major -> `repair`, informative minors) + `_machine_major` +
      `annotate-fill --rule major` + `calibrate --bar major` - re-derivation
      **free** (proxy issues cached, rule outside the key) ; major set
      `artifacts/annotations/major/` (82 accepted / 18 repair, no more
      saturation) ; kappa `gpt-6.1-sol` dev 0.049 / **test 0.323** (guard 0.35
      grazed at 0.03 ; major recall 4/12, precision 0.57). Open arbitration:
      harden `judge.md` (majors) or guard at 0.30 - `test_proxy_annotation.py`,
      `test_calibration.py` ; **A/B wpilot complement (2,3,5 - 17 pairs)**:
      labels strictly identical between mimo and gemini (1 major each
      side) - combined tally **9/57 -> 6/57 majors** (directional, not decisive,
      p ~ 0.5): the pivot switch is not yet established by the data
- [x] **D-J9/D-J10 (evening of 30/10)**: `judge.md` hardened on majors (active
      search required - idioms in the sense, omissions/additions, relations, temporality ;
      empty `issues` reserved for minor/cosmetic) - kappa dev 0.049 -> **0.212**,
      kappa test **unchanged 0.323** ; capacity guard lowered to **0.30** (D-J10,
      admin-configurable): **the `judge` role (`openai/gpt-6.1-sol`) is
      eligible to carry zh->fr routing** on the major bar. Translator A/B extension
      **finished (01/11, tally at 100 pairs)**: wwitness 40
      (8 -> 5 majors), wpilot 2/3/5 17 (1 -> 1 identical), wpilot 1/4/6/9-20 43
      (9 -> 5) - **combined 18 -> 11 (-39%)**, 11 improvements / 4 degradations
      (McNemar p ~ 0.12), 3 runs same direction, E.6 refusals saturated (89 -> 91).
- [x] **D-J11 translator pivot switch (01/11, plan section 4.5)**: operator -
      `translator` = **`google/gemini-3.1-pro-preview`** (`pilot_setup`
      ROLES + model registration, spec measured at the bench
      `thinking:on`, `max_token=None`). Corpus invalidation accepted:
      23 stale chapters (wpilot 20 + wwitness 3, spec in the
      `context_hash`) -> re-translation at the next pass.       `[id|type]` tolerance
      added to `normalize_segment_id` (bench ch. 12 quirk) ;
      `second_chance_translator` to requalify before opening the gate ;
      `budget_usd` realigned on D-B1 (1000, the base had fallen back to 10).
      Remaining: truncated outputs on dense windows (F-7/J3), real gemini cost
      to extrapolate. **First re-translation pass (evening of 01/11)**:
      wpilot ch. 1-3 re-translated (172 gemini segments published), resume
      **blocked by exhausted OpenRouter credits** (judge failure in QA:
      `would exceed your available credits`) - waiting for key reload,
      idempotent resume via `translate-factory translate wpilot` then
      `wwitness`. Associated root fix: SQLite replay of migration
      `0011` (`jobs.progress`) in `SQLITE_COLUMN_PATCHES` (dev base created
      before 0011 -> `translate` crashed with "no such column") -
      `test_db_engine.py`.
- [x] **D-J12 pivot re-switch: glm-5.3-flash (01/11, plan section 4.5)**: gemini
      over budget in use ($0.30/chapter of 90 segments) -> pivot
      **`z-ai/glm-5.3-flash`** (`bk_...:thinking:on` - `medium` effort refused at
      registration, glm publishes `low/high/max`) and second chance
      **`deepseek/deepseek-v4.1-flash-1017`** (other family than pivot/judge,
      D-M9 guard satisfied ; "strictly stronger than translator" not
      established, gate closed -> requalification required before opening). Arbitration
      **cost assumed without measurement** (glm never measured as translator) ;
      gemini remains registered without role (measurement model of the bench). The 172
      gemini segments (wpilot ch. 1-3) are re-invalidated - full corpus
      re-translation as soon as the OpenRouter key is reloaded (dry).
- [x] **D-J13 judge switched to gemini-3.8-flash (01/11, plan section 4.5)**: multi-pass QA
      dominated the spend (670 gpt calls = 16.79 USD for 2.5
      chapters vs ~0 USD for the glm translation) -> `judge` =
      `google/gemini-3.8-flash` (`thinking:on`, `max_token:16384`, D-M9 families
      preserved). **Kappa of the new judge not measured**: the `calibrate`
      of 01/11 (0.212/0.323 "eligible") replays the stored gpt `passes` votes
      (offline calibrator) - qualification expected from the re-translation
      cycle -> re-export of the sheets -> `annotate-fill --rule major`
      -> `calibrate --bar major` ; the D-J10 eligibility no longer applies to the
      deployed judge, B-8 thresholds to re-check. Resume of the re-translation
      after clean stop of job 26 (hot judge switch, BF-05 released).
- [x] **D-J14 judge switched to qwen3.8-omni-flash (01/11, plan section 4.5)**:
      gemini-3.8-flash (D-J13) consumes too many credits -> `judge` =
      `qwen/qwen3.8-omni-flash` (`thinking:on`, `max_token:16384`, reasoning profile
      `budget_tokens`) - constraints verified (qwen != z-ai
      pivot != deepseek second_chance != anthropic annotator ; family sharing
      with the `namer` without contrary rule). gemini-3.8-flash remains
      registered without role. Kappa requalification of the new judge = full cycle
      (D-J13) ; remaining cost lever: `thinking:off`.
- [x] **D-J15 reasoning budget bounded on the judge (01/11, plan section 4.5)**:
      qwen3.8-omni-flash `thinking:on` incident unbounded - reasoning
      12-14k tokens eating the `max_token:16384` cap (truncated JSON ->
      "no usable JSON", job 29) and `issues` stringified
      (`list_type`, job 30). -> `reasoning_budget = 4096` (admin API
      `upsert_model`, spec `budget:4096`, QA re-triggered): complete JSON under
      the cap, ~60% less reasoning. If the schema relaxation persists:
      `output_mode:json` or str->list coercion.
      **Revised the same evening**: budget = soft bound (observed reasoning
      7-11k despite `budget:4096`) -> **`thinking:off`** definitive
      (D-M21 kill-switch, 0 reasoning tokens) -
      `...|thinking:off|max_token:16384` ; quality without thought to be decided
      by the kappa cycle.
- [x] **D-J16 judge switched to mimo-v2.6-flash (night of 01/12, plan section 4.5)**:
      `qwen3.8-omni-flash` set aside (structured output unreliable at volume:
      `issues` stringified then truncated/malformed lists - 4 jobs killed) ->
      `judge` = `xiaomi/mimo-v2.6-flash` (extractor's "reliable structured output"
      contract, native `thinking:off`, D-M9 families OK) -
      spec `...|thinking:off|max_token:16384`. `issues` str->list coercion
      kept (`models/qa.py`, `test_judge.py`). Kappa requalification =
      full cycle (D-J13). **Complement**: batch division on schema error
      (like truncation, `judge.py`) + judge moved to
      **`output_mode: json_schema`** (the stringification came from tool-call
      arguments not constrained by grammar) -
      `...|thinking:off|max_token:16384|output:json_schema`.
- [x] **D-J17 kappa requalification of the judge (03/11, operator, plan section 4.5)**:
      full D-J13 cycle run on the set **paired to D-J8** (same 100
      segments - wpilot 60 + wwitness 40, folds 39 dev / 61 test - redone on
      glm corpus ; proxy labels served from cache, votes unified by
      `rejudge` on the 23 windows). `mimo-v2.6-flash|thinking:off`:
      kappa test **-0.084**, major recall **0/11** -> **NOT eligible** (guard
      0.30) ; cause = under-declaration of severity (no alignment nor
      aggregation), `thinking:off` carried by the model (shared with
      extractor/summarizer). B-8 re-swept: weights `25/5/1/0`, threshold 10,
      confidence 0.75->0.80 ; ECE 0.69 (H9) ; H14/H15 without signal. Switch
      **`judge` = `qwen/qwen3.8-flash`** (D-J16 candidate) - thought ~15-22k
      tokens -> **`max_token:32768` at the role** (D-J15 mode, 13/15 calls
      truncated at 16384 ; `pilot_setup` ROLES updated), `json_schema` transport
      kept: kappa test **-0.011**, recall **1/11**,
      precision 1/6. **Operator decision: qwen3.8-flash judge retained,
      explicitly "not up to par"** (history: replaced on 02/12/2026,
      see section 9 and D-J18) - guard not crossed, verdicts
      under human control, requalification to be resumed with a stronger
      model (only gpt-6.1-sol qualified to date, kappa 0.323 on old
      texts). Sets of 30/10 archived (`artifacts/annotations-archive-
      20261030/`, outside git).
- [x] **D-J18 / D-J19 substitute judge and requalification (02/12/2026,
      plan section 4.5)**: the configured judge `qwen/qwen3.8-flash` is
      **operationally unusable** (600-850 s per call, repeated errors) ; role
      switched in the main base on 02/12/2026 at 13:20
      (prior backup
      `archive/pilot-pre-judge-change-20261202.db`, qwen judge). Requalification
      done with `deepseek/deepseek-v4.1-flash-1017` (thinking off,
      `max_token:32768`, `output_mode:json_schema`, 1 pass per batch) in a
      **copy** of `pilot.db` aligned on this role. Unchanged set of 100 paired
      segments (wpilot 60 + wwitness 40 ;
      dev 39 / test 61), existing `anthropic/claude-sonnet-5.5` labels, without
      re-annotation. **Operator decision**: the sonnet-5.5 proxy labels
      are authoritative as the human reference ; single annotator, therefore **no inter-annotator
      kappa is computed nor reported**. 20 windows re-judged:
      32 judge calls (31 ok, 1 truncation divided), 20 QA pairs ; median judge
      latency 3.9 s, p95 10.4 s, max 64.4 s (truncation) ; judge cost 0.0457 USD
      + analyst 0.1888 USD = 0.2345 USD (< 5 USD). Major bar
      (`calibrate --bar major --pair zh-fr`): kappa dev **-0.066**
      (accuracy 0.872), kappa test **0.138** (accuracy 0.754) ; E.6 bar
      informative: kappa test **0.076** (accuracy 0.443), ECE **0.715**
      (threshold 0.10, not calibrated). **Capacity guard: NOT eligible**
      (kappa test 0.138 < 0.30) ; verdicts under human control. Artifacts
      regenerated in `artifacts/annotations/` and
      `artifacts/annotations/major/` ; no threshold is applied.
- [x] **D-J20 judge gemini requalification (02/12/2026, plan 4.5)**: the
      requalification is done with `google/gemini-3.1-pro-preview` (backend
      `bk_8257aa914bdc`, thinking on, `json_schema`, `max_token:32768`, effective
      spec `bk_8257aa914bdc:google/gemini-3.1-pro-preview|thinking:on|max_token:32768|output:json_schema`)
      after operator authorization (first attempt: HTTP 404, account ZDR
      policy excluding Google endpoints). Same protocol as D-J19: copy of
      `pilot.db`, unchanged set of 100 paired segments (dev 39 / test 61),
      fixed `anthropic/claude-sonnet-5.5` labels, without re-annotation, 1 pass
      per batch. 20 windows re-judged (wpilot ch. 1-6, 9-18, 20 ; wwitness
      ch. 1-3): 42 gemini judge calls (40 ok, 2 retried errors), 20 QA pairs
      ; median judge latency 87.6 s, p95 132.7 s, max 152.0 s ; judge cost
      5.4827 USD + analyst (scene) 0.2539 USD = 5.7367 USD (< 8 USD). Major bar:
      kappa dev **-0.040** (accuracy 0.897), kappa test **0.041** (accuracy
      0.787). E.6 bar: kappa dev 0.078 (accuracy 0.359), kappa test
      **0.087** (accuracy 0.443), ECE **0.847**. **Capacity guard: NOT
      eligible** (kappa test 0.041 < 0.30 and ECE 0.847 > 0.10). Gemini does
      not exceed deepseek (major bar 0.041 vs 0.138 ; ECE 0.847 vs 0.715).
      **Conclusion: no tested judge passes the guard ; human control
      remains mandatory.** Configured judge and thresholds unchanged ; no threshold
      is applied.
- [x] **D-J21 judge gpt-6.1-sol requalification (02/12/2026, plan 4.5)**: the
      requalification is done with `openai/gpt-6.1-sol` (backend
      `bk_8257aa914bdc`, thinking on, `json_schema`, `max_token:32768`, effective
      spec `bk_8257aa914bdc:openai/gpt-6.1-sol|thinking:on|max_token:32768|output:json_schema`) ;
      the low/medium/high/xhigh/max ladder is published but no explicit effort
      is sent. Same protocol as D-J19/D-J20: copy of `pilot.db`, unchanged
      set of 100 paired segments (dev 39 / test 61), fixed
      `anthropic/claude-sonnet-5.5` labels, without re-annotation, 1 pass per batch.
      20 windows re-judged (wpilot ch. 1-6, 9-18, 20 ; wwitness ch. 1-3): 38
      gpt judge calls, all ok, 20 QA pairs ; scene analyses replayed from
      gemini cache (0 analyst call) ; median judge latency 26.6 s, p95 54.7 s,
      max 68.8 s ; judge cost **1.3551 USD** (< 8 USD). Major bar: kappa dev
      **-0.040** (accuracy 0.897), kappa test **-0.011** (accuracy 0.754).
      E.6 bar: kappa dev 0.198 (accuracy 0.590), kappa test **0.061**
      (accuracy 0.475), ECE **0.693**. **Capacity guard: NOT eligible**
      (kappa test -0.011 < 0.30 and ECE 0.693 > 0.10). **Diagnostic signal**:
      the 20 windows are all `repair` at window level (gemini 20/20,
      deepseek 19/20) whereas the per-segment major bar gives -0.011 /
      0.041 / 0.138 ; **hypothesis**: the gap comes at least partly from the
      severity/localization mapping per segment, not only from the model's
      capacity, to be confirmed by the ongoing same-model diagnostic unit. **Panel closed**:
      none of the three registered judges passes ; deepseek remains the closest
      on the major bar (0.138), gpt has the best calibration (ECE 0.693)
      but the worst major test kappa. **Recommendation**: keep the configured judge
      `deepseek/deepseek-v4.1-flash-1017`, modify no threshold,
      advisory verdicts and mandatory human control. Configured judge and
      thresholds unchanged ; no threshold is applied.
- [x] **D-J23 judge = translator diagnostic (02/12/2026, plan 4.5, non-production)**:
      `judge` role set on `z-ai/glm-5.3-flash` (effective spec
      `bk_8257aa914bdc:z-ai/glm-5.3-flash|thinking:on|max_token:32768|output:json_schema`)
      in a **copy** of `pilot.db` only ; deliberate violation of D-M9,
      diagnostic and not a production proposal, main base untouched.
      Same protocol and same 20 windows/100 segments/fixed labels. 42 calls (40
      ok, 2 truncations retried), cost **0.0914 USD**, median latency 30.4 s / p95
      262.8 s. Major bar kappa dev **-0.040** (accuracy 0.897), kappa test
      **-0.059** (accuracy 0.787) ; E.6 kappa dev 0.091 / test 0.076, ECE 0.746 ;
      guard **NOT eligible**. Test matrix: prevalence `repair` 11/61 = 18.0%,
      TP 0 / FN 11 / FP 2 / TN 48, sensitivity **0.0**, specificity 0.96,
      acceptance **96.7%**. None of the 14 `repair` segments of the set receives a
      glm major defect (11 without issue, 3 minors) ; the 15 glm majors of the 20
      windows are all localized outside the annotated sample, and raw and
      merged issues agree. **Cause: rare class + lax judge (majority
      agreement), not a mapping defect** (pe ~ 0.80, po 0.787 -> kappa
      ~ -0.06 despite 79% accuracy). Only measured discrepancy: the blocking
      deterministic checks enter the machine major bar (3 segments
      `repair` by `numbers`, all `accepted` proxy), without explaining the null
      recall ; no code changed. Comparison: deepseek 0.138, gemini 0.041,
      gpt-6.1-sol -0.011 (D-J21 merged litellm), glm same model -0.059 ;
      hy4-flash stopped by operator decision, without figures.
- [x] **External audit of judge metrics (03/12/2026, `eval-judge-audit-recompute`,
      non-production, without LLM)**: independent read-only audit of the raw
      rows of the `openai/gpt-6.1-sol` panel (39 dev segments / 61 test, fixed
      sonnet-5.5 proxy labels) with a clean implementation (kappa/accuracy/confusion/ECE/
      reliability/prevalence/sensitivity/specificity/localization/saturation) and deterministic
      bootstrap CIs (2000 replicates, seed 20261203). **Reproducible arithmetic:
      yes**, 9/9 values reported to rounding (major test
      kappa -0.01105, E.6 test kappa 0.060635), 0 arithmetic discrepancy. **Not
      a code/mapping bug**: under-declaration/under-localization (8 segments with
      issues / 61 in test) and extreme prevalence (`repair` 11/61, `accepted` E.6
      5/61) ; major test TP 1 / FP 5 / FN 10 / TN 45, sensitivity 0.091,
      specificity 0.900 ; E.6 test sensitivity 0.000. **Data/labels: SUSPECT,
      no BUG** (prevalence, ECE 3 empty bins / 88.5% high, ECE dev 0.693333
      vs test 0.719098, deepseek/gemini archive absent, `poem` only in dev).
      **Deterministic injection without LLM**: 16 cases, TP 8 / FP 0 / FN 0 / TN 8,
      sensitivity and specificity 1.000 (deterministic apparatus only). No
      threshold, prompt, model, role, application code nor production data modified ;
      **J9/R1 not closed**, human adjudication still required.
- [x] **Blind second rater, Kimi K3.1 Pro (03/12/2026,
      `eval/judge-second-rater-kimi`, non-production)**: clean audit exception
      (`CLEAN AUDIT EXCEPTION`) on a disposable path, copied read-only base,
      no model registration in the production base, no call written to
      production `llm_calls`. Model `moonshotai/kimi-k3.1-pro` (MoonshotAI),
      family independent of the judge `deepseek/deepseek-v4.1-flash-1017` and of the proxy
      `anthropic/claude-sonnet-5.5` ; thinking on, `max_token` 32768,
      `output:json_schema`, seed 20261203. Protocol **preregistered and frozen
      before any call** (deterministic stratified sample, opaque IDs, identical
      MQM v5 grid): **N = 60** drawn from a reference population of 100
      segments (39 dev / 61 test ; 94 eligible after excluding 6 `system`),
      sample 25 dev / 35 test, **20 calls**, 20 ok / 0 error, cost
      **0.54948057 USD** (projected 5.8303229, cap 20, never exceeded). Major bar agreements: judge vs
      Kimi operational accuracy 0.933 [0.867, 0.983], kappa 0.565
      [-0.023, 0.880], sensitivity 0.750, specificity 0.946 ; semantic kappa
      0.302 [-0.053, 0.792] ; Kimi vs proxy accuracy 0.750, kappa 0.017
      [-0.143, 0.250], sensitivity 0.077 ; operational judge vs proxy kappa 0.017.
      E.6 bar: judge vs Kimi 3-class accuracy 0.533, repair accuracy
      0.900, kappa 0.032. Exact localization F1 0.154, fuzzy F1 0.308 (only
      measurable pair). **Discontinuities**: judge and Kimi agree on 56/60
      major decisions, each agrees with the proxy only on 45/60 ;
      saturation not explanatory (all windows 5 repair / 10 flagged / 5
      accepted) ; raw capacity insufficient (Kimi also under-calls the proxy
      positives). Reading: **single proxy label as outlier**, plus a component of
      severity/localization mapping ; no saturation, no pure capacity. Detail:
      `.kilo/reports/eval-judge-second-rater-kimi.md` (`.kilo` local, outside git).
      No threshold, prompt, model, role, application code nor production data
      modified ; **human adjudication mandatory and still open ; J9/R1
      not closed**.
- [x] **Opus 5.5 reference for judge calibration (04/12/2026,
      `eval-judge-opus-reference`, non-production, without LLM)**: operator
      decision **D-J24** - `anthropic/claude-opus-5.5` becomes the designated
      human reference for judge calibration/adjudication ; the other
      uses of the sonnet-5.5 proxy (D-P2, D-J4) remain unchanged. Recalculation from
      the frozen artifacts (60 blind Opus responses, judge arms 1/3/10,
      Kimi, proxy), **no new LLM call**. Configured judge vs Opus: major kappa
      **0.302** [-0.050, 0.792], accuracy 0.933, sensitivity 0.500,
      specificity 0.948 (TP 1 / FN 1 / FP 3 / TN 55). Arms 1/3/10: major kappa
      operational **0.366 / 0.294 / 0.222** (semantic 0.474 / 0.366 /
      0.266) ; Kimi **0.302**. Three classes: judge 0.107, arms 0.066 / 0.035 /
      0.015, Kimi 0.030. Exact localization F1: judge 0.286, arms 0.321 /
      0.286 / 0.327, Kimi 0.327 ; severity QWK: judge 0.308, arms 0.335 /
      0.262 / 0.195, Kimi 0.255. **Capacity guard: NOT eligible** for all
      (ECE acceptance judge 0.281 [0.163, 0.399], arms 0.251 / 0.229 / 0.244,
      Kimi 0.405 ; all > 0.10). The judge's global kappa is weakened by
      the sample: the only 2 Opus repairs are in test (35 cases), the dev fold
      (25 cases) has no Opus positive ; judge test kappa 0.278, ECE test 0.343.
      **J9/R1 remain open** ; no threshold, prompt, model, code, pipeline or
      base modified ; human control still mandatory. Detail:
      `.kilo/reports/eval-judge-opus-reference.md` (local, outside git) ; artifacts
      `artifacts/audit/2026-12-04-opus-reference/` ; script
      `scripts/audit/opus_reference_metrics.py` ; tests
      `tests/unit/test_opus_reference_metrics.py`.
- [x] **D-J24 amendment (extension to N = 100, 04/12/2026)**: the initial
      recalculation on 60 cases gave judge major kappa 0.302 / ECE 0.281 ; the Opus gold
      extended to 100 cases gives judge kappa **0.115** [CI -0.078, 0.424] / ECE
      **0.319** [CI 0.228, 0.419], proxy kappa **-0.080**, **5 Opus repairs**
      of which the judge catches **1** and the proxy **0**. The 0.302 on 60 cases was
      fragile (only 2 positives) and is **superseded by N = 100** for the
      judge and the proxy ; the 1/3/10 arms and Kimi remain on the 60-case
      overlap, for lack of labels held aside for them. Test alone: judge kappa
      0.168 / ECE 0.375 ; eligible N = 94 alone: kappa 0.155 / ECE 0.310.
      **Capacity guard: NOT eligible on both counts** at N = 100 (kappa and
      ECE). J9/R1 remain open ; no threshold, prompt, model, code, pipeline
      nor base modified.
- [x] **Judge prompt alignment (04/12/2026, D-J25, non-production)**:
      aligning the judge request with the translator's (typography
      before/after post-processing, complete scene, disambiguation of
      critical/major severities, BIBLE CORE) **does not improve** the agreement
      with Opus on the 60-case sample. aligned-1 kappa **0.414** against
      baseline **0.474** (delta -0.060, CI -0.402..0.237) ; aligned-3 **-0.023**
      against **0.366** (delta -0.389, CI -0.771..0.000) ; ECE **0.234 / 0.277**,
      still > 0.10 ; the three-class kappa and the severity QWK decrease ;
      the capacity guard fails for all. **No production prompt or threshold
      modified.** Consequence: prompt alignment is not the fix ; next
      measurements = positive-class enrichment and/or redesign of the judge
      grid, otherwise judge accepted as **advisory opinion only**. J9/R1 remain open.
- [x] **Production positives of the judge (04/12/2026, D-J26, non-production)**:
      blind Opus 5.5 witness-case audit of the judge positives on a production
      snapshot. The snapshot carried **17 judge QA rows / 16 distinct flagged
      segments**, of which **7 severe (6 major + 1 critical) and 9
      minor**, and not 15 severe. Audit **N = 32** (16 flagged + 16
      controls, 8 calls, 0 error, **0.413704 USD** < cap 20): severe positives
      **7/7 real as minor or worse**, **4/7 confirmed major/critical**
      (PPV **57.1%**, Wilson **25.0-84.2%**), **3/7 real but degraded to
      minor**, **0 fabricated** ; minor positives **6/9 real, 3/9 false
      alerts** ; controls **1/16 false negative major/critical** (C024, "de la
      Fédération" added ; same entity as flagged C008) and **6/16 minor or
      worse**, **10/16 clean**. Binary witness-case agreement kappa **0.518**,
      three classes **0.367**, severity **0.285** ; exact category **10/16**.
      No prevalence claim (1:1 sample). **Conclusion**: severe positives
      real but severity inflated ; repairing every judge major would
      over-repair **3/7** severe, accepting on the judge's acceptance
      would miss **1 major + 5 minors** out of 16 controls ; the judge is a
      **useful triage, not an autonomous gate**. **Decision**: judge **advisory
      opinion only**, no threshold/prompt/model/pass modified ;
      model/passes/prompt/same-model hypotheses **closed negative**. All
      future work = grid redesign with an enriched positive set, or
      acceptance of the advisory opinion, never a new exchange. J9/R1
      remain open. Script `scripts/audit/production_positives.py` ; tests
      `tests/unit/test_production_positives.py`.
- [x] **Judge as advisory opinion as the target production state (04/12/2026,
      D-J27, docs-only)**: operator decision: the judge remains **advisory
      opinion only** in the target production state. **No autonomous gate**:
      no blocking, no automatic repair and no
      automatic acceptance based on the judge's verdict ; human/Opus review
      and the blocking deterministic checks remain
      **authoritative**. **No change** of threshold (`kappa >= 0.30`,
      `ECE <= 0.10`), of model (the `judge` role remains
      `deepseek/deepseek-v4.1-flash-1017`), of prompt nor of number of passes
      (default 3 / strengthened 10) until a measured replacement is
      approved. **Rationale**: D-J24 (Opus 5.5 reference ; judge kappa 0.115 /
      ECE 0.319 at N = 100, NOT eligible), D-J25 (prompt alignment negative),
      D-J26 (the number of passes does not explain the kappa ; production
      positives real but severity inflated, 4/7 confirmed major/critical,
      3/7 over-repaired by automatic repair, 1/16 false negative
      major/critical in the controls and 5 minors missed by automatic
      acceptance). **Any future change of the judge** must be an
      **experimental rubric** with an enriched calibration set
      **preregistered**, a **test/challenge** split, the **capacity guard**
      and **explicit operator approval** before production ;
      the **v7 experiment is open** and is **not** a production decision.
      **Status**: J9/R1 remain open, no closure ; all
      previous decisions and notes remain intact. No threshold, prompt,
      model, code, pipeline nor base modified by this decision.
- [x] **v7 experimental rubric: negative for eligibility, positive for
      severity (04/12/2026, D-J28, docs-only)**: v7 rubric (strict mutually
      exclusive severity, category tree, one issue per
      segment, evidence + localization, typography rule, CORE, confidence
      rule) tested on **100 panel cases** (39 dev / 61 test) + **32 production
      witness cases** (16 controls / 9 minors / 7 severe), in
      **1 and 3 passes**, **224 calls**, **0.916777 USD** < cap 25, **2
      pass errors on one window**. Major bar kappa: v5 panel
      **0.115** -> v7 **0.469** ; test **0.168** -> **0.570** ; v5 challenge
      **0.518** -> v7-1 **0.619**. Severity inflation corrected: major
      challenge precision **0.571** -> **1.000**, **C008/C011/C029** degraded to
      minor by Opus, **no false positive** on the challenge major bar.
      Recall cost: **3/6 Opus repairs missed**, lower QWK,
      exact localization not improved. **Capacity guard failed
      everywhere**: ECE acceptance **0.26-0.36** (panel 0.317 / 0.260 ; test
      0.358 / 0.292 ; held-out 0.351 / 0.304 ; challenge 0.345 / 0.362),
      far from 0.10 ; 3 passes do not correct ECE and degrade the challenge
      kappa (**0.452** against **0.619**) ; **1 pass** is the best arm.
      **Verdict**: v7 **closed negative experimentally for eligibility**
      (ECE failure), **positive for severity design** ; **no promotion**
      to production, the judge remains `deepseek`, advisory opinion
      only, thresholds and passes unchanged (D-J27). Next options:
      confidence calibration correction (ECE) or definitive acceptance
      of the advisory opinion ; no production change without preregistered
      calibration passing both legs (kappa and ECE) and explicit
      operator approval. J9/R1 remain open ; D-J19 to D-J27 and the
      calibration notes remain intact. No threshold, prompt, model, code,
      pipeline, base, UI, migration nor deployment modified. Artifacts: commit
      `9ea7297` (`eval-judge-rubric-v7`, artifacts outside the repository).
- [x] **Confidence calibration v2: negative, judge in advisory opinion
      (04/12/2026, D-J29, docs-only)**: enriched adjustment set of **626 cases**
      (**39 panel dev** + **587 production labels Opus**, 20 positives in total,
      18 enriched) ; **test 61** and **challenge 32** unchanged, disjoint, without
      overlap. **Combined verdict FAIL**: ECE test/challenge **0.2565 /
      0.2546** for the primary arm **v7-1** and **0.2331 / 0.2605** for
      **v7-3** ; kappa unchanged and good (v7-1 **0.570 / 0.619**). The enrichment
      with positives does not remove the prevalence shift ; raw confidence
      carries little signal (AUC **0.604 / 0.619**) and all populated reliability
      bins remain overestimated. **Only numerically passing map**: a
      constant without skill at the base rate (test **0.0798** / challenge
      **0.0998**), which is not a calibration of P(accept | confidence),
      explicitly **not eligible**, reported only as a diagnostic of the prevalence
      floor. **No eligible production artifact** ;
      `judge_calibration_v7.json` is a reproducibility record
      (`production_eligible = false`). **Decision**: production judge in
      **advisory opinion only** ; no v7 prompt, no map, no
      threshold or pass change, no integration. The post-hoc path is
      **closed negative** ; any future work must redesign the confidence output
      or accept the advisory opinion, with new preregistered calibration
      and explicit operator approval. J9/R1 remain
      open ; D-J19 to D-J28, XLSum/Gutenberg and the calibration notes
      remain intact. No threshold, prompt, model, code, pipeline, base, UI,
      migration, artifact nor deployment modified. Artifacts: commits `e50a515` /
      `c470b09` (`eval/judge-confidence-calibration-v2`, outside the repository) ; report
      `.kilo/reports/eval-judge-confidence-calibration-v2.md`.
- [x] **Advisory judge applied to routing (04/12/2026, D-J30, code + tests)**:
      `qa/routing.route` no longer returns `repair` on a judge `critical`/`major`
      defect: these defects produce `flagged` (score kept). Only the blocking
      deterministic checks repair ; a `warning` failure reports
      without repairing. `qa/routing.repair_targets` ignores the judge issues: only
      the suspects of failing deterministic checks target segments ;
      without a deterministic target, empty list and `flagged` publication (invariant 5).
      The comparator `evaluation/judge_audit.operational_decision` follows the same
      rule. Unchanged: thresholds, score, per-segment statuses, prompts, model,
      passes, second chance (distinct deferred mechanism, not modified). D-J27
      remains in force ; J9/R1 remain open. Tests: `test_routing.py`,
      `test_repair_targets.py`, `test_translation_pipeline.py`,
      `test_audit_judge_metrics.py`.
- [x] **J2-bis diagnostic (30/10, "Diagnose judge + checks")**:

      `probes.propose_ratio_bounds` (new probe) - zh->fr bounds re-calibrated
      (55.4% FP on 1133 published translations -> 0.7% ; dialogue (0.9, 6.2),
      narration (1.58, 6.53), `poem`/`system` unchanged n<30) ;
      `probes.probe_names` (new probe) - FP **57%** wpilot / 13% wwitness,
      recall 99/89% -> **`names` regraded `warning`** (doctrine section 2.2) ;
      `probes.probe_judge_severity` (new probe) - precise judge (1.0) but
      **recall 0.15** on the 89 human refusals (bar = `judge.md`/model,
      E.17.4 ter) ; measured effect: **kappa test 0.127 -> 0.203** (accuracy 0.69),
      guard 0.35 still refused by the judge recall - `test_probes.py`

### J3 - Source and output robustness *(promoted)*

- [x] **E-5b** translator/editor paratext - **delivered on 04/11**: profile rule
      (`CleanerRules.credit` on `en`/`fr`, anchored at line start, line <= 160 chars, matching
      view insensitive to inline markup and NBSP - the `<b>Translator: </b>` variant of ch. 3
      covered ; never a language keyword in `other`) + script-agnostic structural fallback
      (`detect_repeated_headers`/`strip_repeated_headers`: same short line repeated at the
      head (first 3 non-empty lines) of >= 80% of the chapters **and** >= 2 chapters,
      `Settings.paratext_repeat_ratio=0.80` ; removal at the header only) ; nothing deleted without a trace
      (`RemovedLine(text, cause)` -> `chapter_author_notes`, migration `0023` **provisional** -
      number assigned at the merge, plan section 8) ; enriched ingestion report ("paratext removed:
      N line(s) (rule/repeated-header) - human review" + samples, `paratext` in
      `IngestionReportOut`) ; finding measured 20/20 chapters on `example/` ; minimal
      extracted tests versioned ("The translator nodded." kept ; 20/20 detected, 2/20 not ;
      `clean` idempotency ; `other` without keyword) + round-trip/purge persistence. **Pilot
      ops 04/11**: wpilot-en re-ingested (1052->1032 segments, trace `rule: 20`, translations
      invalidated as expected) ; wpilot re-exported (990 segments) -> wpilot-fr re-ingested (source =
      glm translation, no longer the old one ; translations invalidated) - backups
      `archive/pilot-j3-20261104.db` + `archive/wpilot-export-pre-j3-20261104.epub` ; annotated
      sets kappa **preserved** (wpilot/wwitness untouched). Remainder: credit entities
      ("Strivon, Ash", "Geoffrey_", "Lancent") in bible v6 of wpilot-en - inert (no
      more source occurrence), pruned at the next pre-pass (`prepass.reduce`) ; known limits
      documented in the probe (head litany >= 80% removed - human review ; short initial
      "Translated by ..." removed - no region restriction)
- [x] **V-14** credit detection probe (H12) - **done on 04/11** with E-5b: probe
      `probe_credits` (FP/FN bench on the real pipeline `clean` + `detect_repeated_headers` +
      `strip_repeated_headers`, pinned witness "The translator nodded.") ; verdict `ok`,
      **precision = recall = 1.0** (versioned minimal-extract bench + real corpus `example/`
      20/20) - section 6.1 rank 12
- [x] **E-5** author notes - **delivered on 04/11 (J3)**: persistence
      (`chapter_author_notes`, cause) comes from E-5b. Web UI: panel of the Review screen
      (display + text editing, immutable cause, deletion = confirmed and traced human
      decision - `GET/PATCH/DELETE /author-notes`, `AuthorNoteOut`). Export:
      "Notes section" option (`build_epub(notes=...)`, annex **not translated** - verbatim notes
      in the source language, chapter + cause, absent if no note ; web UI option + CLI
      `--notes` + `notes` in the export stage key). `author_note` rules widened per source
      profile (`_EN_AUTHOR_NOTE_RE`/`_FR_AUTHOR_NOTE_RE`: author/editor/translator markers
      anchored at line start, ending with colon or end of line - never "The author's note was
      harsh." ; block until the empty line ; trace of the marker alone, never an empty note ;
      `other` without keyword). Minimal extracted tests, export, web.
- [x] **F-7** adaptive translation windowing - **delivered on 04/11 (J3)**:
      a priori splitting (`translator.plan_translation_windows`, model
      `plan_judge_batches`: estimated output x1.5 + 64 tokens/segment envelope, budget =
      role cap AND model x 0.8, `TRANSLATE_WINDOWING_VERSION`, deterministic - an oversized
      single segment kept alone) ; **division fallback** on `LlmTruncatedError`
      (`_translate_divided`: window split in two, each half with its own key
      `translation_division_key` - ordered composition of the IDs ; indivisible unit =
      explicit re-raise) ; intra-chapter continuity overlap
      (`context.continuity.window_tail`: **uniform** rule shared with the replay - the
      translated segments preceding the window, otherwise the tail of the previous chapter) ;
      `context_hash` per sub-window (`_translate_chapter` orchestrates, `_translate_window_unit`
      = full pipeline per window: scene, QA, judge, repair, persistence) ; difficulty
      C2.2 = whole chapter (same spec for all sub-windows) ; invalidation by
      **replay of hash groups** (`audit.rebuild_window_context`: each `context_hash`
      group is replayed as a window, shape "group" or "whole chapter" for
      the targeted re-translation rows) ; `rejudge_windows` by hash group (QA anchoring
      per window, BF-10) ; `retranslate_segments` publishes under the hash of its window (never
      a mix that would make the chapter stale). A long chapter no longer fails
      entirely. Tests: planning, division, continuity, replay, integration (10 segments ->
      sub-windows, resume zero call).

### J4 - Batch E: typography per profile, titles, profiles, export

- [x] **E-1/E-2 (`fr`)** `TypographyProfile` (`fr` fixed, `none` declared identity),
      `apply_typography` via `get_profile`, normalization then insertion of the `: ; ! ? »`
      spaces - `test_typography_properties.py`, `test_typography.py`
- [x] **E-1/E-2 remainder**: `en`, `es`, `de`, `it`, `ru`, `ja`, `zh`/`ko` (+`pt`) profiles in the
      typography registry - quotation-mark pair + internal spacing per profile,
      `sentence` title case, `dialogue_style` `dash` (es/ru: dialogue dash converted
      by the post-processing, `dash_spacing` spaced/glued), `1,234` kept outside `fr`,
      `fr` ordinals only. Straight quotes glued to CJK: role by depth.
      `test_typography.py` + properties derived from the registry (`test_typography_properties.py`)
- [x] **E-4** translated titles: `title` segment (index `p00000`, invariant 1 - the existing
      segments keep their IDs), created at re-ingestion (`attach_title_segment`) or by
      `factory titles <work_id>` ; translated, judged, hashed like the others (`TRANSLATED_TYPES`
      extended) ; rendered as `h1` (never as a paragraph). Labels per target profile
      (`chapter_label` template `{n}`, generic fallback `#N` ; glossary/notes/DC description).
      "Metadata" stage (work title/author, role `translator`, prompt in code
      `METADATA_PROMPT_VERSION`, append-only `work_metadata` table) - wired on the `translate`
      stage and the `work_metadata_activity` of the durable workflow ; export outside
      LLM (source fallback). Migration 0024
- [x] **E-6** `ko`, `ru`, `de`, `es`, `it`, `pt` declarative profiles: chaptering (shared
      Latin `_LATIN_CHAPTER_RES`, `Глава`, `제N장`), T-V (`PolitenessRules.forms` for the
      prompts), inflections (`TermRules.inflections`), `dialog_quotes`, `script`, provisional
      ratios per family (to calibrate V-7), `number_separators` per family ; minimal test
      set per profile (`test_languages.py`) ; `other` = visible fallback (`fallback_language_codes`
      now reports only languages outside the registry)
- [x] **E-7** hierarchical TOC arc -> chapter (named sections, `#N` fallback, single unnamed
      case flat) ; complete JSONL: `context_hash`, `model`, `status`, `author`
      (`human`/`machine`, author of the decision) - `test_m5.py`
- [x] "produced by an earlier version of the prompt" indicator (plan section 2.3):
      `translations.prompt_fingerprint` (migration 0024, nullable without backfill),
      `prompt_outdated` computed against the current effective fingerprints
      (`production_prompt_fingerprints`: translation + repair, language placeholders
      replaced) ; `warn` chip on the review screen (API + web UI)

### J5 - Pre-pass v2 (single extraction schema) - **delivered on 04/11**

- [x] **C-1/C-2** gender, honorific, self-designation: extraction (`gender` + evidence,
      `disambiguator`, `alias_of`, `honorific`, `self_refs`, `statut`/`camp`), versioned
      persistence (append-only `person_markers` table, `entities.gender` + `gender_from_chapter`),
      evidence-weighted vote (`reduce_gender`: evidence x 2, explicit transition prevails
      as of date) ; v5 prompts parameterized by profile flags (`gendered_source`,
      `has_grammatical_gender`) - `test_person_markers.py`, `test_extract_prompt.py`
- [x] **D-2** source-aware alias index: word boundaries per script (`AliasIndex(
      source_language=...)` = source profile rule, fallback by script of the form) - "Han" !=
      "Hannah", "Ma Ry" != "Mary" ; latin `_compact` keeps spaces/apostrophes
      (`languages.compact_form_key`) - `test_alias_index.py`, `test_reduce.py`
- [x] **D-3** merges with context (`segment_id` extracts + relations/facts in `_alias_messages`
      and `_validate_type`), without silent cap: `AliasBatchResolution` batches with total
      coverage, **remainder** counted (`ResolvedEntities.reliquat`, A-8 tally) ; length threshold per
      script (`TermRules.variant_min_len`) ; adapted `variant_cap` probe (structural remainder = 0)
      - `test_degradations.py`, `test_probes.py`, `test_reduce.py`
- [x] **D-4** homonyms (`disambiguator` + `EntitySplit` LLM validation), **dated
      `alias_of`/`alias_of_from_chapter` link** (identity reveal, two distinct entities - no
      merge ; H3 extended) - `test_reduce.py`, `test_alias_anti_spoiler.py`
- [x] **D-5** bounded dated cards (`FACT_CARD_LIMIT = 8`), periodic fold (`fold_facts`:
      dated condensed form of the largest folded chapter, contradictions -> surviving kept),
      `supersedes_ids`, `statut`/`camp` facets - `test_fact_fold.py`, `test_assembler.py`
- [x] **D-6** style guide on stratified source excerpts (`source_excerpts`, `segment_id`),
      `idioms_fixed_expressions` + `address_and_names`, neutral rendering, tolerant reading of
      `chengyu` - `test_style_guide.py`, `test_assembler.py`
- [x] Migration `0025` (nullable, without backfill) + SQLite fixes (`SQLITE_COLUMN_PATCHES`,
      including the missing replay of `0024.translations.prompt_fingerprint`) ; `CONTEXT_RENDER_VERSION`
      -> 4 (campaign 1)

### J6 - Context assembly and rendering (campaign 1, `CONTEXT_RENDER_VERSION` -> 5) - **delivered on 05/11**

- [x] **C-3** gender rendering (`genre :` + expected pronouns, regime as of date - `gv`/`ao` in
      `entity_refs`) + directed call matrix with level (P9, migration `0026`) ; **C-4**
      agreement check (`check_gender_agreement`, `warning`, contrastive bench **V-15** green ;
      `blocking` promotion to arbitrate after measurement) ; **C-5** web UI gender (`edit_gender`
      append-only + "N entities of unknown gender" indicator) ; **C-6** prompt
- [x] **D-1 remainder** (`alias_of` consumption: identity line at reveal, `present`
      extended to the target) ; **D-7** summaries by the head + derived arc-end state (ref `arc_state`)
      + proportional cap + measured `bound_summary` fallback ; **D-8** composite core (protagonist
      role, `entities.role`) and prefix budget with visible degradation
- [x] **D-9** entity delta between arc batches (subsumes C3.4) - **delivered**: scene speaker
      channels (`ChapterResult.delta_speakers`, expected surface of F-2) + delta extraction
      sweep (`delta-extract.md` <-> `DeltaExtraction`, one `extractor` call per chapter, idempotent),
      phase at each batch boundary (`BookWorkflow`, "between two batches and at end of run") and at
      local end of run (`prepass.delta.run_delta_phase`), append-only `auteur="delta"` in `version`
      1 (undecided until the `namer`, surviving re-derivation - `persist_entities`),
      dated by sweeping the source text (exact anti-spoiler), targeted invalidation (`invalidate_stale`
      marks only the windows containing the form) - without migration

### J7 - Batch F: prompts, scene, repair (campaign 2)

- [x] **F-1** translation prompt by profile blocks - **delivered on 05/11**: 12 rule blocks
      per subject in the shared fragment `translate-constraints.md` (R7/F2, translation +
      repair), filled by the target profile (`translate_rule_blocks`) - dialogues derived
      from the `TypographyProfile`, gender derived from `has_grammatical_gender`, written subjects carried by
      `TranslateRules` (generic defaults + fr override) ; covered by `prompt_fingerprint`
      (without migration or `CONTEXT_RENDER_VERSION` bump) - `tests/unit/test_translate_rules.py`
- [x] **F-2** scene reading - **delivered on the evening of 05/11**: binding instruction in the
      shared fragment (`intent` preserve/adapt/gloss + politeness per speaker, call matrix
      prevailing) ; `Speaker.politeness` enumerated on the matrix vocabulary
      (`tu`/`vous`, `familier`/`neutre`/`respectueux`/`honorifique`, `unknown`) ;
      unattached `speakers[].entity` = surface form -> delta candidates (D-9) ; covered
      by `prompt_fingerprint` - `tests/unit/test_scene_reading.py`
- [x] **F-4** voice/tense to the analyst - **delivered on the evening of 05/11**: "VOICE AND TENSE OF
      THE NARRATIVE" extract (guide `voice`/`tense` facets) at the head of the scene prefix, full guide
      reserved for the translator/judge (R12/F10 preserved) ; "No style guide" mention
      removed from `scene.md` ; scene key = content fingerprint of the rendered block (`vt`) ;
      `CONTEXT_RENDER_VERSION` 5 -> 6 (F-8 will rise cumulatively in the same version)
- [x] **F-5** guided attempt with full context - **delivered on 06/11**: scene analysis within the
      repair frame (block of the translation pass), neighborhood +/-2 with current translation,
      `goal="reformulate"` for `retranslate_segments` ("another formulation, same
      fidelity) ; `ATTEMPT_MESSAGE_VERSION` 3 + `goal` and fingerprint of the rendered scene block in
      the keys ; **decision 02/12 (invariant 6)**: the rendered neighboring translations enter
      the attempt key (`_neighbor_fingerprint`, IDs + hashes only, never the raw
      text ; re-key accepted for existing attempts) - `tests/unit/test_repair_frame.py`
- [x] **F-6** local repair - **delivered on 06/11**: `qa/routing.repair_targets` - a defect
      without segment no longer widens the target: deterministic attribution to the probable loci
      (at-risk segments of the scene) or degradation to `warning` (no repair,
      `flagged` publication) ; `_sc_targets`/B-3 unchanged (noted tension) -
      `tests/unit/test_repair_targets.py`
- [x] **F-8** full continuity - **delivered on 06/11**: clause 2 - at the first pass (nothing
      translated before the window), the verbatim section is omitted entirely (no bare source) ;
      the mix remains labeled `(source non traduite)` (clause 1, J6) ; D-7 arc seed (J6) ;
      `CONTEXT_RENDER_VERSION` remains at 6 (cumulative rises) - `tests/unit/test_assembler.py`
- [x] **F-9** proportional escalation + temperature per role (adapted `hard_window_rate`
      probe) - **delivered on 06/11**:
      - [x] part 1 - **proportional** escalation: `hard_window_steps` (share of
            `poem`/`system` >= `HARD_WINDOW_SHARE` = 0.2 ; >= 0.5 -> two notches,
            top of the scale), risk note = one notch ; `hard_window_rate` probe
            aligned with the production rule (`below_share` counts the removed isolated
            signal) - `test_assembler.py`, `test_roles.py`, `test_probes.py`
      - [x] part 2 - `scene.risk_segments` escalates the **initial pass** by a
            second targeted call (key namespace `scene_risk`, `goal="reformulate"`,
            effort escalated one notch) ; provenance of the published texts carried by
            `repaired_rows` (real model + row key) - `test_repair_frame.py`,
            `test_translation_pipeline.py`
      - [x] part 3 - `SegmentRules`: the profile now carries **all** the poetry typing
            heuristic (`poem_hint` pattern + `poem_max_chars` length, 20 by default) ; no
            more hard-coded length threshold in `segmenter.classify_segment` - `test_segmenter.py`
      - [x] part 4 - temperature **per role**: `RoleConfig.temperature` +
            `llm_roles.temperature` (migration 0027, NULL = role default),
            `translator`/`second_chance_translator` defaults = 0.2, spec (invariant 6),
            web UI (field + impact preview), reasoning-model guard preserved
            - `test_config_store.py`, `test_llm_client.py`, `test_llm_config.py`
- [x] **F-10** politeness per target profile - **delivered on 06/11**: the block
      `__POLITENESS_RULES__` (translation + repair) renders "CALL MATRIX"
      from the roles/forms of the **target** profile (canonical label recalled
      only if the displayed form differs) ; no more hard-coded pair of forms
      in `pipeline.py` ; profile without T-V distinction -> token removed ;
      `CONTEXT_RENDER_VERSION` remains at 6 (rendering in the prompt, covered by
      `prompt_fingerprint`) - `test_prompt_formatting.py`, `test_repair_messages.py`
### J8 - Batch G: audit - **finished** (G-1 -> G-4 delivered on 06/11)

- [x] **G-1** bounded, persisted audit -> correction -> re-audit loop (`audit_findings`) ; closes the gap
      on invariant 8 - **delivered on 06/11**: `factory/audit/closed_loop.py` (`audit_max_rounds` = 2,
      stop if the `blocking` findings no longer decrease), invalidation **per segment**
      (`mark_segments_stale`, called by `retranslate_segments(invalidate=True)` before publication,
      the `F-7` group keeps its hash), `blocking`/`warning` severity (G-4: only the `blocking`
      reopen, `new_entity` remains reported), persisted rounds (migration `0028`: round, kind,
      severity, entity, segment, details, status `open|reported|repaired|remaining`), run
      `audit-{work_id}` aggregated to the budget with `translate-`/`seam-` (A-5) and to the web UI cost ;
      the audit no longer being read-only, `STAGE_CONFLICTS["audit"]` locks it like
      `translate` - `test_m4.py`, `test_arc_audit.py`, `test_rename.py`
- [x] **G-2** stylistic drift - **delivered on 06/11**: `factory/audit/style.py` (deterministic
      chapter/arc metrics - sentence length, dialogue share, target/source ratio,
      lexical richness, punctuation - bounded z-score `style_drift_z` = 2.5, `style_drift_min_arcs`
      = 3 ; warning `AuditFinding(kind="style_drift")` without `segment_id`) + sampled LLM stage
      (arc boundaries, role `analyst`, `prompts/v5/style_audit.md`, bounded by
      `style_audit_max_pairs`/`_segments`/`_min_chars`, key on IDs/hashes + prompt fingerprint) ;
      the LLM stage lives in `run_audit_correction` (not in `audit_work`, which remains a read) and
      is cut by `style_audit_enabled=False`. Tests: `test_style_audit.py` (unit + integration),
      `test_m4.py` (LLM verdict = persisted warning, no re-translation)
- [x] **G-3** T/V and names **as of date** and **per segment** - **delivered on 06/11**: `audit_work`
      builds per chapter the same filters as the assembly (`_present_entities_at_date`,
      `_decision_by_entity`) and passes them to the checks ; `check_term_variants` ignores future
      decisions and unrevealed aliases ; `check_new_entities` reports only from the reveal and
      carries the `segment_id` (warning) ; `check_tu_vous` applies the call matrix in force at the
      chapter (`_address_rules_a_date`) and the QA predicate (`_tu_vous_violates`) **per
      segment** - each discrepancy becomes a `blocking` with `segment_id`, reopenable by G-1.
      Tests: `test_arc_audit.py` (date, reveal, localization), `test_m4.py` (closed loop:
      a targeted `tu/vous` is re-translated, the round goes `repaired`)
- [x] **G-4** only `blocking` findings reopen a translation - **delivered on 06/11**: severity
      centralized in `audit/findings.py` (`FINDING_SEVERITY`), `new_entity`/`style_drift` =
      `warning`, **unknown type = warning** (never a default rewrite) ; `blocking_targets`
      keeps only the `blocking` with `segment_id`, an aggregate remains reported
      (`stop_reason="reported"`). Adding a future `blocking` type requires an entry in the map and
      a selection test. Tests: `test_arc_audit.py` (unknown type), `test_m4.py` (audit
      warning-only: `new_entity` `reported`, no re-translation, `rounds=0`)
- [x] **Web UI synchronization post-J8** - **delivered on 06/11**: the Audit screen exposes the severity
      (`blocking`/`warning`, G-4), the persisted rounds (`GET /works/{id}/audit/history`,
      statuses `open|reported|repaired|remaining`, G-1) and the launch of the audit job ; the
      introduction text and the help no longer describe the audit as "read only". The recent settings
      are exposed in `SETTING_SCHEMAS` (`audit_max_rounds`, `style_*`,
      `second_chance_min_gain`, `naming_confidence_threshold`, `review_max_decisions`) ; the role
      filter of Provenance comes from `/llm/roles` ; the admin audit journal (`/audit-log`) is
      displayed. Tests: `test_review.py::test_audit_findings_expose_severity_and_persisted_rounds`,
      `test_config_store.py`, `test_llm_config.py`.

### J9 - Advanced SOTA (written decisions, plan section 5/J9)

- [x] Source-anchored refine, style exemplars, literary metrics, independent neural QE,
      multi-candidates - **decided on 02/12/2026** (plan section 5/J9): QE -> J10/QE-1 ; style
      exemplars -> J11/ST-1 (under ablation) ; refine, multi-candidates and literary metrics **rejected**
      with rationale and consequence
- [x] Out-of-MVP series: cross-work drift audit, series context in `extract`, grouped view,
      glossary export marking inheritance - **decided on 02/12/2026**: all integrated into **J12**
      (order S12.1 -> S12.2/S12.3 -> S12.4, plan section 5/J12)

### Ablations (plan section 7)

- [ ] Paired ablation per milestone (states: `bc03800` | pilot HEAD | J2 | J3 | J4 | J5+J6 | J7 per
      sub-step | J8), minimal detectable effect announced before each campaign
- [x] Ablation states identified by SHA (02/12/2026): (0) `bc03800`, (1) pilot/J2 `5e47c5c`,
      J3 `691e6f7`, J4 `e874792`, J5 `e296ef6`, J6 `9460705`, J7 `ff03189`, J8 `7378347`, HEAD
      `a8c8875` ; date, proof and reproducibility in the "Compared states" table of
      `docs/plan.md` section 7.
- [x] **Non-judge deterministic ablation (02/12/2026)**: read-only extraction of the archived
      bases (`scripts/eval_ablation_campaign.py`, module `factory/evaluation/ablation.py`,
      artifact `artifacts/ablations/2026-12-02-deterministic-ablation.md` + `.json`). States
      measured: pilot/J1 archive (J2 proxy), J3, HEAD (`pilot.db`) -- all `PARTIAL`, no
      run manifest carries the documented SHA. `NOT AVAILABLE` states: baseline-0 `bc03800`,
      J4-J8 (no base nor artifact in `archive/`, at the root or in the inspected
      remote workspaces). Metrics: volumes, final statuses, ratios per source language, 17
      deterministic checks, calls/cost/latency `llm_calls` with judge cost separated.
      Paired comparisons: pilot->J3 (1735 common segments), J3->HEAD (1133).
- [ ] **Remaining judge/spend of the ablation**: human MQM score and human/judge kappa per state,
      FP/FN per check, neural QE and quality verdict, cost of a non-archived state
      (would require new LLM calls). Blocked as long as the judge and a dedicated budget are not
      available.
- [ ] Preregistered thresholds (plan section 6.3) respected ; any revision goes through dev/test (section 2.1)

## 5. Hypothesis validation (`docs/plan.md` section 6)

Classes: **P** property (CI) | **M** measurement without LLM | **J** judgment (outside CI).

- [x] V-1 `hypothesis` (dev, pinned) + `ci`/`explore` profiles
- [x] V-2 typography properties per profile (H1) - inventory derived from the registry
- [x] V-3 exhaustiveness of `context_hash` by mutation + pydantic inventory (H4)
- [x] V-4 anti-spoiler of aliases, property (H3) - *tests the filter ; the reveal semantics is
      to be extended with D-4*
- [x] V-5 `evaluation/probes.py`: `ProbeResult`, `variant_cap` (H2), `hard_window_rate` (H7),
      `typography_delta` (H10) ; `_git_commit` moved to `factory/provenance.py`
- [x] V-6 built bench for `tu_vous` precision **and** recall (H6)
- [x] V-7 `ratio_calibration` probe (H5), ready to consume a JSONL
- [x] V-11 `evaluation/parallel_corpus.py` (reuses `parse_epub`, configurable credits,
      matching per chapter) - `test_parallel_corpus.py`
- [x] V-12 monotone paragraph aligner: **adopted** 02/12 on the V-11 data
      (`scripts/eval_v12_aligner.py`, `tests/unit/test_v12_aligner_eval.py`,
      `docs/decisions/2026-12-02-v12-aligner-decision.md`): 990/990 source segments,
      1033/1033 targets, 25.9% non 1-1 groups, median length gap 9.0% vs 13.1%,
      median cost 9.9 ms/chapter ; production wiring out of scope
- [x] V-8a `JudgePass.issue_keys` - 27/10
- [x] **V-8** - 30/10: `reliability_table`/`ece` + `judge_agreement` probe + H14 comparison
      (verdicts on annotated zh->fr set, cf. J2) | **V-13** - 30/10: FP/FN bench, verdict `ok`
      with data (cf. J2) ; 02/12: latin->latin corpus closed, promotion pending
      measurement ; **V-14** - 04/11: `credits` probe (H12), verdict `ok`,
      precision = recall = 1.0 (versioned minimal-extract bench + real corpus `example/`
      20/20, witness "The translator nodded." kept ; cf. J3) | [x] V-15 (J6, delivered 05/11:
      C-4 contrastive bench)
- [x] V-9 `judge_length_bias` probe (canonical name) + biased/neutral stub transport ;
      `probe judge-length-bias` subcommand (`--stub`, `--threshold`, `--max-items`) -
      instrument delivered 02/12 ; **real LLM measurement (02/12, H8, n = 60 pairs)**:
      probe `alert` (p = 0.0048, adjusted r = -0.256, direction of the longer ones noted lower),
      paired test of protocol P(longer > original) = 13/60 = 0.217 (23/60 in the opposite
      direction, 24 ties, exact sign p = 0.132 ; exact paired t p = 0.052, permutation
      p = 0.052) -> plausible effect but not robust at the 0.05 threshold, **bias not confirmed,
      remains open** ; judge substituted `deepseek/deepseek-v4.1-flash-1017` (`thinking:off`)
      because `qwen/qwen3.8-flash` unusable (600-850 s/call, repeated errors), prompt v5,
      1 pass (production: 3) -> caveat ; effective sample 39 wpilot / 21 wwitness
      (instead of 30/30) ; p of the probe anti-conservative in paired design
      (120 items from 60 pairs, treated as independent)
- [x] V-10a reports `artifacts/probes/<work>/<date>.json` + `probe` CLI (ten probes ; eleven
      with `judge-length-bias`, V-9 02/12) - 01/12 ; **no-overwrite guard (02/12)**:
      the writer refuses by default an existing report with an explicit error naming the
      path, `--force` replaces it, the write is atomic (temporary file + `os.replace`)
      and the path contract remains unchanged
- [x] V-10b "Probes" tab of the Evaluation screen (`GET /api/works/{work_id}/probes`, tests) - 02/12
- [!] **Not automatable in CI** (boxed, not decided): H8, H9, H14 (human correlation), H15 ;
      human annotated set to be constituted by the operator - *30/10: H9 and H14 received their
      machine verdict on the annotated set (proxy labels D-P2) ; the human correlation awaits the human
      review of the set (always desirable)*

## 6. Orchestration, resume, parallelism - finished (16-22/10)

- [x] **M3 Durable**: `BookWorkflow`/`ArcWorkflow`/`ChapterWorkflow`, `continue-as-new`, idempotent
      activities, retries, resume after crash, budget on signals - 16/10
- [x] **M4**: `arc_concurrency`, arc continuity, seam, audit (`arc_audit`), invalidation - 16/10
- [x] `JobManager` (web UI + CLI): pause, hard stop, lossless resume, retry, crash recovery, lock
- [x] LLM call parallelism: `fan_out`, `FACTORY_LLM_PHASE_CONCURRENCY`, M4 stabilization - 20/10
- [x] Full pipeline from the work sheet (ingest -> prepass -> translate -> audit -> export, stopping at
      the first error, never a restart from scratch) - 22/10
- [x] "Stop and launch" on an active job (`stop_active`, conflicts computed by the server) - 22/10
- [x] Resume harmonization: shared plan `resume_stabilization_order` (CLI and Temporal),
      patched Temporal fixpoint (`resume-harmonization-fixpoint`), translation skip that
      replays the window hashes - 02/12

## 7. Web UI W1-W9 - finished (18-22/10)

- [x] **W1** foundation (FastAPI, sessions, CSRF, roles) | **W2** piloting (jobs, SSE) | **W3** editable
      bible + synonyms | **W4** bilingual review, audit/invalidation, export | **W5**
      hardening | **W6** action parity | **W7** contextual help | **W8** English
      interface (other languages generated on demand) | **W9** UI/UX redesign (`rapport-ui.md`)
- [x] Review: flagged chapters resynchronized, usage context, two-step review
      (draft submitted to the judge)
- [x] Series in web UI (import with relation, badges, inheritance)

## 8. Literary series - MVP finished (21/10)

- [x] P0 foundation (`0013_work_relations`) | P1 declaration | P2 lexicon inheritance (`auteur="inherited"`,
      never re-decided) | P3 context (summary read through) | P4 web UI | P5 tests
- [x] Out of MVP: decided on 02/12/2026, integrated into J12 (plan section 5/J12)

## 9. Models, costs, output schemas, LLM layer

- [x] **LiteLLM migration (M1-M6, 25/10)**: configuration in the database (backends, models, roles,
      typed `app_settings` settings), admin "Models" web UI, pinned `litellm==1.106.3` SDK,
      `models.yaml` deleted (D-M29), backend presets (D-M30), removals (model fallback,
      family conflicts, homegrown thinking, price card, batch client, original application retries,
      reintroduced on 05/12 in a single application layer, D-M25 revised),
      enriched catalog (`models.dev`, 24 h TTL), post-switch fixes 25-26/10 ; decisions
      D-M1...D-M30 in `plan-migration-litellm.md`
- [x] **Application LLM rate limiter (05/12/2026)**: strict minimal interval per backend
      (`RateGate`/`RateLimitRegistry`, `src/factory/llm/rate_limit.py`), global setting
      `llm_rate_limit_per_second` (default 1 call/s, 0 = unlimited) and nullable override
      `llm_backends.rate_limit_per_second` (migration 0034, web UI field "Rate limit"). Registry
      shared by all gateways of a process (Temporal worker, job manager ;
      **process-local** scope, no distributed limiter). Retries are **application**
      (D-M25 revised): the SDK is issued with `num_retries=0` and each attempt crosses the
      gate. Proofs: `test_rate_limit.py`, `test_factory.py`,
      `test_config_store.py`, `test_migrate.py`, `test_llm_config.py`, `test_manager.py`.
- [x] **Application retries (05/12/2026, D-M25 revised)**: `num_retries=0` on the SDK side ;
      single layer in the gateway (`_send_request`), injected transport and fallbacks
      included. Only transient failures are replayed (408/409/425/429/5xx,
      connection, timeout) ; 400/401/403/404/422, auth, `ReasoningMandatory`,
      `JsonSchemaUnsupported`, `BudgetExceeded`, unusable outputs and cancellation are not
      replayed. Bounded exponential backoff + jitter, capped `Retry-After` (seconds or HTTP
      date). After exhaustion: `LlmTransportError` (never
      `LlmResponseError`), suffix `(attempts: N)`. Admin settings `llm_max_attempts`
      (1..15, default 3), `llm_retry_base_delay_s` (default 1 s), `llm_retry_max_delay_s`
      (default 30 s). Proofs: `test_client.py`, `test_llm_client.py`, `test_rate_limit.py`,
      `test_inflight.py`, `test_config_store.py`, `test_factory.py`.
- [x] Pricing via the SDK card ; budget 90/100% ; `cost` CLI ; batch discount
- [x] Output schemas (F1-F15), `output_mode`, `max_token` per role, truncated outputs refused
      and repaired, `v5` prompts (`v1`-`v4` frozen), `MAP_INPUT_VERSION=2`, `STYLE_INPUT_VERSION=3`
- [x] Dynamic judge windowing (contiguous batches bounded by model context, `max_token`,
      reasoning reserve) - 26/10
- [x] **Judge on the 02/12/2026 snapshot (D-J18)**: `qwen/qwen3.8-flash` unusable
      (600-850 s/call, repeated errors during the 02/12 campaigns) -> `judge` role =
      **`deepseek/deepseek-v4.1-flash-1017`**, thinking off, backend `bk_8257aa914bdc`,
      `max_token:32768`, `output:json_schema` (effective spec in the base
      `bk_8257aa914bdc:deepseek/deepseek-v4.1-flash-1017|thinking:off|max_token:32768|output:json_schema`).
      Smoke via the gateway: parseable JSON in ~10.9 s, 1.29e-05 USD. D-M9 satisfied:
      deepseek is a different family from the translator `z-ai/glm-5.3-flash` (safeguard carried
      by the admin, not by the code). H8/V-9, the kappa requalification and the second-chance
      A/B are measured with this judge ; previous measurements must name their judge.
- [x] **Root `.venv` repaired (02/12/2026)**: the `litellm` package of the root `.venv` was
      a truncated installation (`litellm.__file__` was `None`). Repaired by `uv sync` then
      `uv sync --reinstall-package litellm` ; real `litellm.__file__` and version 1.106.3 via
      `importlib.metadata`, `uv run translate-factory --help` exits 0, `pyproject.toml` and
      `uv.lock` unchanged, 52 configuration tests pass. The worktree venvs were
      healthy. Note: other packages may have been silently damaged, suggest
      `uv sync --reinstall` in case of an anomaly elsewhere.
- [x] Second chance on flagged segments: `second_chance_translator` role, gate
      `second_chance_enabled` **off by default**, single guided attempt, full re-QA, deferred and
      grouped phase, anti-overwrite guard - 22-23/10
- [!] Judge switch to dynamic windowing: historical keys are not reused ; a
      resume after deployment re-judges its windows - **to announce before the pilot**
- [!] Changing the writer's model re-translates the whole corpus (invariant 6) - **to announce before the
      pilot**
- [x] **Thinking options cross-checked with a real provider** (28/10, OpenRouter, probes): the
      `thinking` field (object) is **ignored** there - cutoff (`{type: disabled}`) and budget
      (`{budget_tokens}`) with no measured effect (budget 500 -> 7,903 reasoning tokens). Only
      `reasoning_effort` (top-level OpenAI parameter) acts: `none` = 0 token, `low` = bounded.
      Set: `judge=none`, `glm=low`. `tool_choice` (object) refused in thinking mode on the Alibaba side -> `output_mode=json_schema` for `namer`. Investigated on 02/12/2026 (see section 16): `/responses` surface
      of the SDK (pinned mcp) and cost rendering (fixed).
- [x] VRAM / weight residency + KV caches / Nemotron template gates: **not applicable** and
      closed as such (doctrine: no LLM hosting in this project, models are called
      by API).
- [x] Switch metric (number of model changes during a run): delivered on
      02/12/2026 (`ModelDriftGuard.model_switches`, `jobs.result.model_switches`, warning
      only, see section 15) ; not required for the current validation.
- [ ] Quality/cost A/B of dynamic windowing against the fixed window 25
- [ ] **Second chance - before default activation**: A/B with the gate open (rate of flagged
      resolved without human, cost per accepted segment, blind MQM) + judge recalibration.
      First A/B on 02/12/2026 (23 windows, substituted judge): gate at 0.05 unreachable
      (0/23 selected, mean gross gain +0.0097 not significant) ; activation not justified.
- [x] Docs: `architecture.md` section 8.2/8.3 (already up to date), `deployment.md` (inventory of
      variables), `implementation-plan.md` (`models.yaml`, `httpx`) - aligned 01/12
- [x] **Effective reasoning resolved before the `spec` (D-J34, 05/12/2026)**:
      `resolve_effective_reasoning` (`src/factory/llm/roles.py`) sets a safe bound
      when a role carries a reasoning profile without an explicit bound: profile
      `budget_tokens` without budget -> **20%** of `min(max_output_tokens, max_token)`,
      bounded by the published `[min, max]` and strictly under the cap ; `effort` profile
      without effort -> lowest published tier (by rank, `none` preferred last) ;
      `toggle`/unknown -> no default ; `thinking: false` -> no lever ; an explicit
      value is never overwritten. Applied **before** `.spec` (provenance and idempotency
      keys), including dev override and impact preview ; planners
      aligned (judge reserve = effective budget, translator windowing deducts the
      reserve when a budget is set). Live radius of action on the current configuration:
      **0 roles changed**. Proofs: `tests/unit/test_effective_reasoning.py`,
      `test_config_store.py`, `test_judge_batching.py`, `test_translate_windowing.py`.
- [x] **Models admin reasoning guard (D-J35, 05/12/2026)**:
      single profile-aware classification (`roles.reasoning_compatibility`, shared
      save validation / catalog / web API): `budget_tokens` compatible /
      hard bound, `effort` indicative / soft bound, `toggle` compatible except
      refused disabling (`mandatory`, `can_disable: false`, `disable: false`),
      unknown profile incompatible. "Not compatible" badge (and "indicative") on the
      list and the dialog ; save of a role **blocked** with a profile-aware message
      as soon as reasoning is requested on a non-boundable model ;
      forced reasoning always blocked. `thinking: None` (inheritance) remains allowed
      on unknown profile - accepted compatibility choice, the UI badges it anyway.
      Proofs: `tests/unit/test_roles.py`, `test_catalog.py`, `test_config_store.py`,
      `tests/web/test_llm_config.py`, `webui/tests/models-reasoning-guardrail.test.tsx`.
- [x] **Resilience to judge truncation (D-J36, 05/12/2026)**: on
      `LlmTruncatedError`, no more batch division by length: **a single** replay
      `thinking=False` (derived idempotency key `sans-pensée`, provenance
      `without_thinking`, memoized - a resume recharges nothing), then
      bounded `JudgeUnavailableError` (`truncated`/`schema`/`response`). The schema
      division of divisible batches is kept ; a singleton in schema degradation
      becomes unavailable. The pipeline continues with `judge_result=None`, persists the
      translation, `score=None` (never a fabricated `1.0`), bounded mark
      `{"unavailable": "<reason>"}` and a `judge_unavailable` warning in UI ;
      `is_better` never lets an unrated candidate replace a rated reference ;
      a successful re-judge replaces the mark. The confirmation pass follows the same
      bounded fallback (default kept on failure). Transport/5xx/auth failures propagate.
      Proofs: `tests/unit/test_judge_batching.py`, `test_judge.py`,
      `test_routing.py`, `test_flag_reasons.py`, `tests/web/test_review.py`,
      `tests/integration/test_translation_pipeline.py`,
      `webui/tests/review-flag-reasons.test.tsx`.
- [x] **Model plan guided by capability slots (06/12/2026)**: **manual** choice, without
      preset nor derivation from the current roles - a new plan is **empty**. 4 slots +
      optional second chance: `translator` -> `translator` ; `judge` -> `judge`,
      `reviewer`, `council` ; `naming` -> `namer` ; `utility` -> `extractor`, `summarizer`,
      `analyst`, `chapter_rule_generator` ; `second_chance` -> `second_chance_translator`
      (fallback on the `translator` slot if empty). Persistence: **one JSON value** in
      `app_settings` (key `model_plan`, additive version 2: tri-state `thinking` per slot,
      v1 tolerance on load without rewriting), **no migration**. API:
      `GET/PUT /api/llm/model-plan` (the PUT is **inert**: no role written,
      `config_version` unchanged), `POST /api/llm/model-plan/preview` (**non-persistent
      preview**, same body as the PUT) and `POST /api/llm/model-plan/apply` (**atomic**:
      `role_impact`/D-J35 guard and effort scale validated **before any write**, overridden
      roles ignored, other role parameters kept, a single bump of
      `config_version` if a `spec` changes, empty plan = no-op) ; audit entries
      `llm.model_plan.saved` / `llm.model_plan.applied`. **Non-blocking** warnings
      (judge/translator family, naming/judge, identical or same-family second chance +
      static council, `reasoning_toggle_unbounded`) except blocking errors
      `reasoning_incompatible` (**projected** role settings: published profile incompatible,
      e.g. `toggle` + `reasoning_effort`, and refused effort scale - same validation as
      `role_impact`/`save_role`) and `selection_unavailable` ; family derived from the provider
      prefix, never guessed (unknown family = no family warning). Web UI:
      "Model plan" tab of the admin Models screen (selectors fed by the
      catalog of enabled backends, current roles vs plan, warnings, Save vs
      Apply with invalidation confirmation, advanced settings = per-role overrides +
      link to the per-role editor, unavailable selections disabled, i18n). Proofs:
      `tests/unit/test_model_plan.py`, `tests/web/test_model_plan.py` (40 targeted tests),
      `webui/tests/model-plan.test.tsx` ; full suite **2728 backend tests** and
      **116 web UI tests** green, build/i18n OK. Do not confuse with the existing per-role editor:
      the plan does not replace the fine settings, it propagates the backend/model pair and the
      tri-state `thinking` of the slot (inherited/on/off) to the roles of the
      slot.
- [x] **Model plan: live preview + single bound vocabulary (06/12/2026)**:
      `POST /api/llm/model-plan/preview` (same body as the PUT, **non-persistent**: no
      `app_settings`, no role, `config_version` unchanged, no audit) returns the same view
      and the same warnings, projected conflicts included. The UI calls it **debounced**
      (~400 ms) at each selection/override, immediately displays the locally derived badge and
      `toggle` warning, and ignores stale responses (sequence). Aligned vocabulary:
      `bound_kind` (`hard` budget / `indicative` effort / `on_off` toggle / `none`),
      `can_disable`, `can_bound_reasoning` (graduated bound only) ; badges "hard bound",
      "indicative bound", "on/off only", "incompatible" - a toggle is **never**
      called "bounded" ; text `reasoning_toggle_unbounded` = "on/off only: thinking ON is
      unbounded...". Proofs: `tests/unit/test_roles.py`, `tests/web/test_llm_config.py`,
      `tests/web/test_model_plan.py` (non-persistent preview, projected conflicts),
      `webui/tests/model-plan.test.tsx` (live before Save, badges, debounce/race).
- [x] **Deployed (06/12/2026, finding corrected)**: the model plan (initial structure,
      persisted v2) is merged into `litellm` and the `tf-web` container runs the live image
      `translation-factory:litellm-1f9265e`, which includes it. The balanced v3 structure
      below is **not** in this image. No migration: the plan remains an
      `app_settings` value (`model_plan`), so no production configuration change.
- [x] **Model plan: tri-state thinking per slot and advanced per-role editor (06/12/2026)**:
      each slot carries a **tri-state** `thinking` (`null`/`Inherit` by default = keep the role's
      stored thinking, `true` = force thought, `false` = cut it). The tri-state
      travels as is in the save body and in the **live preview** ; changing it
      **alone** triggers the preview (~400 ms). `Off` is a **hard bound**: the application clears
      `reasoning_effort`/`reasoning_budget` from the role in the same write (the effort scale
      remains stored but inert) ; on an on/off profile, `On` is **unbounded** (warning
      `reasoning_toggle_unbounded`), and the warning is **masked** in `Off`. Changing
      model keeps the explicit tri-state. An empty `second_chance` slot inherits the model
      **and** the `thinking` of the `translator` slot ; an inherited `Inherit` lets each role keep
      its stored thinking. `model_plan` persistence **v2** (additive `thinking` field), **tolerant
      v1** reading (missing field = Inherit, no rewrite before the next Save),
      no migration. Atomic application unchanged: `Apply` uses the **persisted plan**
      (Save required, button **disabled while the local plan is modified**). Web UI: the
      main "Roles" tab is **removed** ; the per-role editor opens as a **dedicated view** from
      the plan's "Advanced settings" action ("Open the per-role editor"), with a
      "Back to the model plan" return ; all its settings remain available (model, thinking,
      effort, budget, max_token, temperature, effort scale, output_mode, test, impact), and
      the plan's per-role overrides are kept. Proofs: `tests/unit/test_model_plan.py`
      (default tri-state, Inherit/On/Off projection), `tests/web/test_model_plan.py` (apply
      Off/On/Inherit, second chance, tolerated v1 plan, single bump, projected conflicts),
      `webui/tests/model-plan.test.tsx` (persisted tri-state, preview, Off bound) and
      `webui/tests/models-roles-advanced.test.tsx` (tab removed, dedicated view, per-role editing).
- [x] **Model plan: balanced 2-slot structure + second chance (06/12/2026)**:
      the plan goes from 5 slots to the **balanced** structure chosen by the operator -
      `main` -> `translator`, `extractor`, `summarizer`, `analyst`, `chapter_rule_generator`,
      `namer`, `reviewer`, `council` (one model for translation + utilities + naming/
      review/council) ; `judge` -> `judge` (different family from `main`, **non-blocking**
      warning) ; `second_chance` (optional) -> `second_chance_translator`, fallback on
      the `main` model if empty (non-blocking warning if identical/same
      family). **Manual** selection kept (no preset), tri-state thinking per slot,
      live preview, per-role overrides and advanced editor unchanged. Family warnings
      now compare judge/`main` and second chance/`main` ; the trade-off of the
      balanced mode (`main` also serves `namer`/`reviewer`/`council`, reduced independence with
      respect to D-J35) is an **accepted operator choice, documented without warning**.
      `model_plan` persistence **v3**: **tolerant** reading of old plans
      (v1/v2) without migration -
      `main` read from the old `translator` slot, `judge`/`second_chance` unchanged,
      `naming`/`utility` **ignored** (roles keep their current model until
      application) ; rewrite in v3 at the next *Save*. Proofs:
      `tests/unit/test_model_plan.py`, `tests/web/test_model_plan.py` (mapping, apply,
      overrides, warnings, fallback, tri-state, preview, old-plan tolerance, empty plan),
      `webui/tests/model-plan.test.tsx`. **Not deployed** (branch `feat/model-plan-balanced-slots`).
- [!] **Not deployed (06/12/2026, HEAD `8cea1ad`)**: the balanced plan structure, the
      server pipeline sequence, the multilingual deterministic QA, the judge hygiene/status
      and the bible additions (occurrences, review, multi-models, quality) are merged
      into `litellm` but **are not deployed** ; the `tf-web` container runs
      `translation-factory:litellm-1f9265e`, an earlier image (it includes plan v2 and
      the advanced editor, not these batches). No migration.
- [!] **Not deployed (finding of 05/12/2026, historical)**: the three changes above are
      merged into `litellm` at HEAD `9aedb16` but **are not deployed** ; the `tf-web` container
      then ran the previous image `translation-factory:litellm-f602ea3` (which
      contains the four earlier fixes). No migration, no production configuration
      change. *(Live image since replaced - see the 06/12 finding.)*

## 10. Operator / out-of-code steps (one single place)

- [ ] Judge calibration on the annotated set (see J1/J2) - V-16 path: `translate-factory
      annotate-export` (blind sheet) -> `human` fill - **by proxy
      `anthropic/claude-sonnet-5.5`** (`annotate-fill`, operator delegation of 29/10, D-P2 ;
      human review remains desirable) -> `annotate-merge` ->
      `translate-factory calibrate` / `POST /api/calibrate` ; **current judge as of 02/12/2026:
      `deepseek/deepseek-v4.1-flash-1017`** (D-J18), any earlier measurement must name its
      judge ; D-J19 requalification done on this judge (kappa test 0.138, NOT eligible vs
      guard 0.30), the human review of the set remains the open step ; D-J20 gemini
      `google/gemini-3.1-pro-preview` measured (kappa test 0.041 major bar, 0.087 E.6,
      ECE 0.847, NOT eligible) ; D-J21 gpt-6.1-sol
      measured (kappa test -0.011 major bar, 0.061 E.6, ECE 0.693, NOT eligible):
      panel closed, deepseek remains the closest on the major bar, gpt has the best
      calibration, configured judge and thresholds unchanged, human control mandatory ;
      D-J23 judge = translator glm-5.3-flash measured (kappa test -0.059 major bar,
      sensitivity 0/11, acceptance 96.7%, NOT eligible): the low kappa comes from the
      rare class and the judge's laxity, not from the mapping

**Judge backlog (after all judge-independent work)**

- [ ] **Status: OPEN, parked by D-J33 (05/12/2026, durable advisory opinion).** No tested judge is
      eligible vs kappa test 0.30 / ECE 0.10 ; human control remains mandatory
      and the judge has been in **advisory opinion only** since D-J26 (04/12/2026),
      target production state fixed by D-J27 (04/12/2026): no autonomous gate,
      no threshold/model/prompt/pass change without an experimental rubric
      preregistered and operator approval. D-J28 (04/12/2026) tested the
      v7 rubric and closed it negative for eligibility (ECE 0.26-0.36 everywhere),
      positive for severity design, without promotion. D-J29 (04/12/2026)
      closed the post-hoc confidence calibration as negative (ECE test/challenge
      0.2565 / 0.2546 for v7-1), without integration ; D-J30 (04/12/2026) applied
      the advisory opinion to routing (the judge no longer repairs, only the blocking
      deterministic checks repair) ; D-J31 (05/12/2026) ran
      the v8 experiment (per-segment confidence) and closed it **run_invalide** due to
      a harness defect (candidate-only segments omitted, all-or-nothing validity),
      not as a scientific negative ; D-J32 (05/12/2026) ran the
      v8.1 preregistration (payload repair) and closed it
      **negatif_clair** (BSS < 0 on test and challenge, ECE > 0.20), which
      closes the per-segment confidence elicitation path. D-J33 (05/12/2026)
      decided the operator decision: the judge is in **durable advisory opinion**
      (target state, not a temporary fallback), without autonomous gate nor automatic
      repair ; production unchanged (`deepseek/deepseek-v4.1-flash-1017`,
      3/10 passes, thresholds `kappa >= 0.30` / `ECE <= 0.10`). The backlog is
      **OPEN but parked**: v8/v8.1 closed, no other judge experiment on the
      roadmap without a new explicit operator decision and a
      new preregistered hypothesis ; do not replay v8/v8.1 nor their
      cosmetic variants.
      Origin: D-J19 (`deepseek/deepseek-v4.1-flash-1017`, kappa test 0.138 / ECE 0.715),
      D-J20 (`google/gemini-3.1-pro-preview`, 0.041 / 0.847), D-J21
      (`openai/gpt-6.1-sol`, -0.011 / 0.693), D-J23 (judge = translator
      `z-ai/glm-5.3-flash`, -0.059 / 0.746). hy4-flash was stopped by operator
      decision, without figures ; `tencent/hy4` was deliberately not launched.
      Recent proofs: D-J24 amended (N = 100: judge kappa 0.115 / ECE 0.319,
      proxy kappa -0.080, 5 Opus repairs of which the judge catches 1), D-J25
      (prompt alignment negative: aligned-1 kappa 0.414 against 0.474) and D-J26
      (production positives: 7 severe of which 4/7 confirmed major/critical,
      PPV 57.1%, 1/16 false negative major/critical in the controls).
      This backlog does not reopen the gains: for the calibration/adjudication of the
      judge, the designated reference is Opus 5.5 since D-J24 ; the sonnet-5.5 proxy
      remains the reference for the other uses (D-P2, D-J19) and the measured calibration
      remains acquired ; it is about enrichment and the second annotator
      (plus bar alignment), not about the human status of the labels.
- [ ] **D-J24 update (04/12/2026, Opus 5.5 reference)**: recalculation without
      new LLM call from the frozen artifacts. Configured judge vs Opus:
      major kappa **0.302** [-0.050, 0.792], ECE acceptance **0.281**
      [0.163, 0.399] ; arms 1/3/10 kappa **0.366 / 0.294 / 0.222**, ECE
      **0.251 / 0.229 / 0.244** ; Kimi kappa **0.302**, ECE **0.405**.
      **Verdict: NOT eligible** (ECE > 0.10 everywhere). The judge's global kappa
      is inflated by 25 dev cases without Opus positive ; kappa test **0.278**
      (< 0.30), ECE test **0.343** ; the only 2 Opus repairs are in test.
      J9/R1 remain open. Detail: `.kilo/reports/eval-judge-opus-reference.md`
      and `artifacts/audit/2026-12-04-opus-reference/`.
- [ ] **D-J25 update (04/12/2026, prompt alignment negative)**:
      aligning the judge request with the translator's (typography
      before/after post-processing, complete scene, disambiguation of
      critical/major severities, BIBLE CORE) does not improve the agreement with
      Opus on the 60 cases: aligned-1 kappa 0.414 against baseline 0.474 (delta
      -0.060, CI -0.402..0.237), aligned-3 -0.023 against 0.366 (delta -0.389,
      CI -0.771..0.000), ECE 0.234/0.277 > 0.10. The three-class kappa and the
      severity QWK decrease ; capacity guard failed for all. No
      production prompt nor threshold modified. Consequence: next measurements =
      positive-class enrichment and/or grid redesign, otherwise judge
      advisory only. J9/R1 remain open.
- [ ] **D-J26 update (04/12/2026, production positives)**: blind
      Opus 5.5 witness-case audit. Snapshot: 17 judge QA rows / 16 distinct
      flagged segments, 7 severe (6 major + 1 critical) and 9 minor, not 15
      severe. N = 32 (16 flagged + 16 controls, 8 calls, 0 error,
      0.413704 USD): 7/7 severe real as minor or worse, 4/7 confirmed
      major/critical (PPV 57.1%, Wilson 25.0-84.2%), 3/7 degraded to minor,
      0 fabricated ; 6/9 minor real, 3/9 false alerts ; controls 1/16
      false negative major/critical (C024) and 6/16 minor or worse, 10/16 clean.
      witness-case kappa binary 0.518, three classes 0.367, severity 0.285 ;
      exact category 10/16. No prevalence claim (1:1). **Verdict**:
      useful triage, not an autonomous gate ; repairing every major
      would over-repair 3/7 severe, accepting would miss 1 major + 5 minors out of
      16 controls. Judge **advisory opinion only** ; hypotheses
      model/passes/prompt/same-model closed negative. Future = grid
      redesign with enriched positive set, or acceptance of the advisory opinion.
      J9/R1 remain open.
- [ ] **D-J27 update (04/12/2026, advisory opinion as target state)**:
      the judge remains **advisory opinion only** in target production, without
      autonomous gate, automatic repair nor automatic acceptance ; the
      human/Opus review and the blocking deterministic checks remain
      authoritative. Thresholds (`kappa >= 0.30`, `ECE <= 0.10`), model
      (`deepseek/deepseek-v4.1-flash-1017`), prompt and passes (default 3 /
      strengthened 10) unchanged until an approved measured replacement. Any
      future change = experimental rubric with enriched preregistered set,
      test/challenge split, capacity guard and explicit operator
      approval ; the v7 experiment is open and is not a production
      decision. J9/R1 remain open, no closure.
- [ ] **D-J28 update (04/12/2026, v7 rubric closed)**: v7 rubric
      tested on 100 panel cases (39 dev / 61 test) + 32 production cases
      (16 controls / 9 minors / 7 severe), 1 and 3 passes, 224 calls,
      0.916777 USD < cap 25, 2 pass errors on one window. Kappa
      major bar: panel 0.115 -> 0.469 ; test 0.168 -> 0.570 ; challenge
      0.518 -> 0.619. Major challenge precision 0.571 -> 1.000 ;
      C008/C011/C029 degraded to minor ; 0 false positive on the major bar
      of the challenge ; 3/6 Opus repairs missed, lower QWK, exact
      localization not improved. ECE acceptance 0.26-0.36 everywhere (panel
      0.317 / 0.260 ; test 0.358 / 0.292 ; held-out 0.351 / 0.304 ; challenge
      0.345 / 0.362): capacity guard failed everywhere ; 3 passes do not
      correct ECE and degrade the challenge kappa (0.452 against
      0.619) ; 1 pass is the best arm. **Verdict**: experimental negative
      for eligibility (ECE failure), positive for severity design ;
      no promotion, `deepseek` judge advisory opinion only,
      thresholds and passes unchanged (D-J27). Next options: correction of the
      confidence calibration (ECE) or definitive acceptance of the advisory
      opinion ; no production change without preregistered calibration
      passing both legs and explicit operator approval. J9/R1 remain open,
      no closure ; D-J19 to D-J27 intact.
- [ ] **D-J29 update (04/12/2026, confidence calibration closed
      negative)**: enriched adjustment set of 626 cases (39 dev + 587 Opus
      labels, 20 positives of which 18 enriched) ; test 61 and challenge 32 unchanged,
      disjoint, zero overlap. Combined verdict FAIL: ECE test/challenge
      0.2565 / 0.2546 (v7-1) and 0.2331 / 0.2605 (v7-3) ; kappa unchanged and good
      (0.570 / 0.619 for v7-1) ; raw AUC 0.604 / 0.619 ; all populated bins
      overestimated. The only numerically passing map is a constant
      without skill at the base rate (0.0798 / 0.0998), not eligible and
      reported only as a prevalence floor ; no eligible production
      artifact (`judge_calibration_v7.json`: `production_eligible =
      false`). **Decision**: production judge in advisory opinion only ;
      no v7 prompt, no map, no threshold nor pass change, no
      integration. Post-hoc path closed negative ; future = redesign of the
      confidence output or acceptance of the advisory opinion, with preregistered
      calibration and explicit operator approval. J9/R1 remain
      open ; D-J19 to D-J28, XLSum/Gutenberg and the calibration notes
      remain intact.
- [ ] **D-J30 update (04/12/2026, advisory judge applied to routing)**:
      `qa/routing.route` no longer returns `repair` on a judge
      `critical`/`major` defect (now `flagged`, score kept) ; only
      the blocking deterministic checks repair, a `warning` failure reports
      without repairing. `qa/routing.repair_targets` ignores the judge issues: only
      the deterministic suspects target segments, otherwise empty list and
      `flagged` publication. The operational comparator of the judge audit follows the
      same rule. Thresholds, score, per-segment statuses, prompts, model, passes and
      second chance unchanged ; D-J27 remains in force, J9/R1 remain open.
- [ ] **D-J31 update (05/12/2026, v8 experiment closed `run_invalide`)**:
      preregistered v8 experiment (per-segment confidence, v7 severity) run
      on `deepseek/deepseek-v4.1-flash-1017` (backend `bk_f00815c91768`,
      `openrouter`), protocol `3ec03a0`, harness `c6c9667`. Frozen verdict
      **`run_invalide`**: exclusion rule triggered (test 12/61 = 19.67%
      at 0/3 > 5%) and 3/3 coverage test 34/61 = 55.74% < 95% ; therefore no
      `v8-B`, no second annotator, no promotion, metrics not
      interpretable. Root cause: segments present only in the
      candidate translation omitted from `segment_acceptance`, all-or-nothing
      `ParsedOutput.valid`, 10/40 panel batches with at least one lost pass and 5 batches
      with all three, 25 segments at 0/3 (12 test, 13 dev) ; no transport/5xx/truncation
      failure, 23 invalid payloads after 2 attempts.
      Metrics (not interpretable): test n=34 3/3, kappa undefined (0 Opus
      repair), ECE 0.401765, BSS -0.580058, AUC 0.656140 ; challenge n=32 kappa
      0.452055, ECE 0.310938, BSS -0.233684, AUC 0.710526 ; enriched ECE
      0.171738, BSS -0.067539 ; panel_dev ECE 0.214583. P1 failed (kappa test
      undefined), P2 failed, P3 failed (BSS), P4/P6 pass, P5 failed
      test/dev/enriched. Calls/cost: 489/489 payloads, 519 HTTP attempts,
      466 ok, 23 error, 0 split, 0 not_run ; 1.16308054 USD on cap 25,
      80% point not reached, `consecutive_failures` 0. Environment note:
      `tf-web` recreated externally on `2026-12-05T00:49:47Z` with the image
      `translation-factory:litellm-94cbaaf` (operator request, another agent) ;
      the harness did not write the production base. Follow-up: v8 closed as
      **invalid run, not scientific negative**, protocol not replayable as
      is ; next preregistration **v8.1** (candidate-only interaction /
      all-or-nothing validity, payload construction and completeness per
      segment, defect detection before a paid run), not designed nor run here,
      on operator approval. J9/R1 remain open ; thresholds, model and
      passes unchanged.
- [ ] **D-J32 update (05/12/2026, v8.1 experiment closed `negatif_clair`)**:
      preregistered payload repair v8.1 (17 candidate-only source lines
      on 11 batches) run on `deepseek/deepseek-v4.1-flash-1017` (backend
      `bk_f00815c91768`, `openrouter`), protocol `5f2bc5a`, harness `5eba140`
      (protocol v8 `3ec03a0`, harness v8 `c6c9667` in provenance). Deterministic
      repair (`network_calls` 0): 489 payloads in input, 33 modified,
      456 identical, 11 batches, 17 source lines (51 occurrences), hash
      `dcf52c42...` -> `e0e6d9ff...` ; merge 33 discarded / 456 kept / 33
      new / 489, idempotent. Test coverage 61/61 3/3, challenge 32/32
      3/3, panel_dev 39/39, enriched 587/587 ; 0 excluded. Frozen verdict
      **`negatif_clair`**: test kappa 0.375427 (pass), ECE 0.373934 (fail),
      BSS -0.510058 (fail, CI [-1.158970, -0.166370]), AUC 0.668132 ;
      challenge kappa 0.452055 (pass), ECE 0.310938 (fail), BSS -0.233684
      (fail, CI [-1.192677, 0.217834]), AUC 0.710526 ; ECE > 0.20 on both
      sets. v7 reference same population/event: ECE 0.358115 /
      0.345313, AUC 0.604396 / 0.619433 ; v8.1 is more overestimated than v7 on the
      test and has a negative BSS on both sets. P1 passes the kappa leg but
      the test 0.375 is 0.195 below v7-3 0.570 (outside +/-0.10), challenge replicates
      0.452 ; P2 fails ; P3 fails on the BSS despite the directional AUC
      (+0.064 / +0.092) ; P4/P6 pass ; P5 fails test/dev/enriched, passes
      challenge. No `v8-B`, no second annotator, no promotion ;
      J9/R1 remain open. Calls/cost: 33/33 payloads, 34 HTTP attempts,
      33 ok, 0 error, 0 split, 0.07148361 USD. The v8.1 protocol planned a
      5 USD cap / 4 USD stop, but the harness used the v8 `CostGuard`
      (25 / 20 USD): harness discrepancy to fix before any capped future
      run, not a run failure. The v8/v8.1 confidence elicitation path is
      closed negative and must not be replayed as is ; next step =
      operator decision between (c) enriched/gold set with second annotator and (e)
      advisory opinion as durable state. The latent payload defect of the
      v7 panel is fixed in the harness (candidate-only segments + union window)
      and affected the interpretation of v7 (no per-segment coverage rule): durable
      harness lesson, not a bug specific to v8. Thresholds,
      model and passes unchanged ; judge in advisory opinion only.
- [ ] **D-J33 update (05/12/2026, advisory opinion as durable target state)**:
      operator decision. The judge is **advisory opinion only
      durably**, accepted target state and not a temporary fallback. Production
      unchanged: `deepseek/deepseek-v4.1-flash-1017`, 3 passes by default
      (10 when strengthened), thresholds `kappa >= 0.30` / `ECE <= 0.10` ; the verdicts
      signal and score (`flagged`) and never trigger automatic
      repair ; only the blocking deterministic checks repair
      (D-J27/D-J30). Justification: v8 closed `run_invalide` (D-J31, latent
      payload defect, not a scientific negative) ; v8.1 closed `negatif_clair`
      (D-J32) with ECE 0.373934 test / 0.310938 challenge (> 0.20), BSS
      -0.510058 / -0.233684 despite kappa 0.375427 / 0.452055 and AUC 0.668132 /
      0.710526 ; v7 severity usable, confidence not calibrated, no autonomous gate
      justified ; human / Opus review authoritative. Avenues closed:
      v8/v8.1 confidence elicitation, model panel, pass ablations,
      calibration v1/v2, re-runs of the v7 rubric. J9/R1 remain **OPEN but
      parked** (not closed) ; any future work requires a new explicit operator
      decision and a new preregistered hypothesis ; do not
      replay v8/v8.1 nor their cosmetic variants.
- [ ] **D-J34 to D-J36 update (05/12/2026, effective reasoning, admin guard,
      truncation resilience)**: three changes merged into `litellm` at
      HEAD `9aedb16`, **not deployed** (`tf-web` container still on
      `translation-factory:litellm-f602ea3`). D-J34: default reasoning bounds
      resolved before the `spec` (0 role changed on the current configuration).
      D-J35: profile-aware guard of the Models admin (badge, blocked save).
      D-J36: judge truncation -> a `thinking=False` fallback, then bounded
      unavailability (`score=None`, mark `unavailable`), without batch division by length.
      These decisions change neither the advisory status (D-J33), nor the thresholds, nor
      the model, nor the passes ; J9/R1 remain open and parked. Detail and tests:
      section 9.
- [ ] **Diagnostic (D-J23, non-production).** Persistent low kappa explained by the rare
      class (test prevalence 0.180) and the judge's laxity (acceptance 96.7%,
      sensitivity 0.0 (sensitivity 0.0), confusion TP 0 / FN 11 / FP 2 / TN 48) ; the label
      noise of the single sonnet-5.5 proxy is a plausible contributor ; no code/mapping
      defect found. Only real asymmetry: the machine major bar consumes
      the blocking deterministic checks that the proxy labels never see
      (3 false positives), without explaining the null recall. Detail: D-J23 and
      `.kilo/reports/judge-same-model-diagnostic.md` (`.kilo` is local, outside git).
- [ ] **Scope to handle later, in this order**:
      (a) enrich the annotated set with positives (annotate the judge's raw `major` segments
      plus known positives ; target 200 of which at least 30 positives) and stratify
      the sample on the judge output to give power to the kappa ;
      (b) add a second annotator for an inter-annotator kappa ;
      (c) align the blocking deterministic checks in both bars, or
      exclude them from the machine major bar for the calibration ;
      (d) keep `deepseek/deepseek-v4.1-flash-1017` as the configured judge, keep
      D-M9, do not use the translator as judge ;
      (e) change neither threshold nor prompt. **Do not relaunch hy4 nor tencent/hy4**
      (do not relaunch hy4 or tencent/hy4).
- [ ] **Gate**: only handle after the judge-independent work is finished (J9/R1 open and
      parked by D-J33). All units listed as blocking are now merged
      into `litellm`: `feat/model-switch-metric` (`35d9d77`, `c639903`),
      `eval/prepass-collisions` (`45d143c`), `eval/style-drift-interval` (`b031c16`),
      `eval/v12-aligner-decision` (`95cb86c`), `chore/backup-drill-native` (`f8447b8`),
      `docs/roadmap-decisions` (`cb8a591`). No code unit blocks the rest ;
      only the judge work remains open and parked.
- [x] 20-chapter cost pilot (J1) - 29/10, results section 13
- [x] Non-Chinese E2E smoke (J1) - 29/10 (B en->fr, C fr->en), results section 13
- [ ] **Optional**: per-pair cost re-pilot + `RATIO_BOUNDS` calibration on ja->fr **if measurement
      available** - `ja->fr` already runs in generic defaults (`default`, warning) and is **not**
      a functional blocker ; the absence of a pair corpus never gates the pipeline
- [x] R1 attestation: data consistency after migration `0004` on PostgreSQL -- **closed,
      not applicable** (operator decision of 02/12/2026): no real/production instance of the
      product has ever been deployed, so no PostgreSQL base carries historical data
      at the `0004` level. To reopen only if such an instance were to exist.
- [!] **`R1` label reconciliation note (08/12/2026)**: the `R1` form is
      overloaded in the documents. (a) The **R1 attestation** (data consistency after
      migration `0004` on PostgreSQL) is **closed, not applicable** (operator decision of
      02/12/2026, above and `docs/rapport.md` section 5). (b) The `J9/R1` form used in
      the judge dossier (`docs/plan.md` section 5/J9, `docs/handover-judge.md`) is a combined
      label whose `R1` referent is not defined separately in the documents ; the judge
      dossier carries it as open and parked by D-J33. This note decides neither nor closes
      either of the two points.
- [x] Backup/restore scripts delivered: `scripts/backup_db.sh` (`--dry-run` without
      write) and `scripts/restore_db.sh` (non-empty dump, archive validated by `pg_restore
      --list`, non-empty base guard, explicit `--force`) ; procedure and restore exercise
      documented in `docs/deployment.md`
- [x] Restore exercise run against a real PostgreSQL (02/12/2026, disposable PostgreSQL 16
      `postgres:16-alpine`, container removed afterwards): `backup_db.sh` produced a custom
      dump of 96 KB with masked password ; `--dry-run` created no file and leaked
      no secret ; `restore_db.sh` restored into an empty target with identical core
      accounts and `alembic_version` = `0029` ; a second restore without `--force` was
      refused, then with `--force` it succeeded. Accepted gap at the time: the `ai` host then
      had no system `postgresql-client`, the scripts were exercised via thin
      `docker exec` wrappers in the same disposable container (same
      `pg_dump`/`pg_restore`/`psql` binaries)
- [x] *Native* backup drill on `ai` (02/12/2026, system client + disposable PostgreSQL 16):
      `postgresql-client-16` 16.16 installed via APT (local PGDG deb, without adding a repository) in addition
      to `postgresql-client-18` ; the drill uses `/usr/lib/postgresql/16/bin` (same major as the
      server, because pg_dump 18 emits `SET transaction_timeout` that PG16 refuses at restore).
      Container `tf-backup-drill-pg16` (`postgres:16-alpine`, without GPU, 1 CPU / 256 MB, disposable
      tmpfs, port `127.0.0.1:55432`, `--rm`) started then removed ; **34 checks passed**:
      `bash -n`, dry-run without write nor leak, custom dump of 6072 bytes (2 works / 2 arcs /
      2 chapters / 3 segments / 2 entities), archive validated by `pg_restore --list` (34 entries,
      core tables present), restore into an empty target with identical accounts and
      `alembic_version` = `0029`, second restore without `--force` refused (non-empty base
      guard), then with `--force` succeeded, dump failure to an unreachable target without residual `.dump` nor
      `.partial`. `open-webui` and `cloudflared` intact ; no secret logged.
- [x] Backup systemd units (02/12): `deploy/factory-backup.service` +
      `deploy/factory-backup.timer` (daily at 03:17 UTC, `EnvironmentFile`
      `/etc/factory/backup.env`, `User=factory`, destination `0700`), installation documented
      in `deploy/README.md` ; **not installed on a host**.
- [x] User-level automated SQLite backup (08/12/2026, without sudo):
      `<remote-workspace>/translation-factory-data/backup_sqlite.sh`, cron `15 3 * * *`,
      online `Connection.backup()`, `integrity_check=ok`, 14-day retention, log
      `backups/backup.log` ; the pre-deployment backups were verified
      `integrity_check=ok`. The delivered systemd units remain not installed (no general
      sudo ; PostgreSQL-oriented, incompatible with the SQLite production): documented
      blocker, not a code defect.
- [x] Full suite on PostgreSQL (02/12/2026): with `FACTORY_TEST_PG_URL` on a fresh
      PostgreSQL 16 base, **1815 tests passed, 0 skip** ; `test_upgrade_schema_on_postgresql`
      runs and passes. `translate-factory migrate` goes from `0001` to `0029` (`alembic_version` =
      `0029`) ; `audit_findings`, `ix_audit_findings_work_round`, `llm_roles.temperature`,
      `work_metadata`, `person_markers`, `chapter_author_notes`, `translations.prompt_fingerprint`
      present.
- [x] Node.js user-space available on `ai`: `<remote-workspace>/nodejs` (node v26.14.0,
      npm 11.21.3, `export PATH="<remote-workspace>/nodejs/bin:$PATH"`). The web UI checks
      (`i18n:bundle`, `i18n:check`, `tsc`, `test:pure`) run remotely ; all four
      pass on `ai`.
- [ ] M6 evaluation project: inter-annotator agreement + statistical tests (kappa tooling ready),
      witness work + recorded notoriety (`is_witness`)

## 11. Risks to monitor (to check at each milestone)

- [x] Pilot cost within forecasts (separate judge included) - measured section 13: judge ~ 64-79% of
      tokens depending on the chain
- [x] Stylistic drift measured on samples at regular intervals
      - 02/12/2026 (`eval/style-drift-interval`): wpilot and wwitness are single-arc
        (1 arc each), so the production interval (arc boundaries, z-score
        |z| > 2.5 with `style_drift_min_arcs` = 3) is inert: 0 boundary, 0 LLM
        call, no z-score. Auxiliary per-chapter measurement, same bounds 8/3/200:
        wpilot n = 20, max |z| = 2.455488 (dialogue, ch. 6), 0 drift ; wwitness
        n = 3, max |z| = 1.410601, 0 drift. Sampled LLM audit (role
        `analyst`, `prompts/v5/style_audit.md`, `xiaomi/mimo-v2.6-pro`, thinking on):
        10 calls, 0.0113135598 USD, 2 `minor` verdicts (wpilot ch. 14->15,
        confidence 0.55 ; wwitness ch. 1->2, confidence 0.72) as `warning`, without
        re-translation. Limit: the arc interval is not exercised on these single-arc
        corpora, and the chapter measurement reuses the arc-boundary prompt ; the
        box concerns this auxiliary measurement, not a validation of the production
        interval. Artifacts: `artifacts/style-drift/2026-12-02.json` (outside git).
- [x] Pre-pass quality (residual collisions = 0) -- alias measurement 02/12/2026:
      0 table / 0 span collisions on wpilot (339 entities, 372 current aliases, 990 segments)
      and wwitness (28, 29, 143); deterministic Aho-Corasick,
      `scripts/measure_alias_collisions.py`, artifact
      `artifacts/prepass/2026-12-02-alias-collisions.md`. **PostgreSQL re-exercised
      02/12/2026**: the same pilot rows loaded into a disposable PostgreSQL 16.16
      (`postgres:16-alpine`, container removed after use) give the same
      0/0/0 counters on both works, read-only measurement
      (`artifacts/prepass/2026-12-02-alias-collisions-pg.md`). Target-form nomenclature
      collisions (A-8) are a separate metric, closed by N3.
- [ ] Judge bias calibrated (minimum `MIN_ANNOTATED = 30`, calibration 30 dev + 30 test, target 200)
- [x] Provider rate limits (RPM/TPM, backoff) - experienced 28/10: rejection windows ~90 s ;
      SDK retries raised to 15 (6 attempts ~ 15 s of patience were not enough - `MAX_RETRY_DELAY`
      caps the backoff at 8 s)
- [x] Model pinned in the manifest, alert on change during a run: `ModelDriftGuard`
      (warning only, `jobs.result.model_drift`, deduplication, fail-open) 01/12
- [ ] False positives of the recent `blocking` checks (probes V-13) - `copy_of_source` promoted
      `blocking` on 30/10 after verdict `ok` zh<->en ; latin->latin corpus closed on 02/12 ;
      decision to promote `target_script` / `target_language_id` pending measurement
      (plan section 2.2)

## 12. History

Merge of 22/10: M0-M7/W1-W8 journals, `CHECKLIST-sota.md`, `CHECKLIST-multilingue.md`, reports and
`STATUS_*.md` notes absorbed into `docs/rapport.md`. Merge of 27/10: `plan-qualite-pipeline.md`,
`plan-validation-hypotheses.md`, `plan-nommage-entites.md` and `CHECKLIST-migration-litellm.md`
absorbed into `docs/plan.md` and this file. Key dates: foundation 15/10 | multilingual 16/10 | durable
16/10 | SOTA 18/10 | web UI 18-22/10 | series 21/10 | parallelism 20/10 | full pipeline 22/10 |
LiteLLM 25-26/10 | naming 27/10 | batches A, B-1...B-5, V-1...V-7, V-11 27/10 | pilot J1 28-29/10 |
J2 opening (B-6 collection + re-judge, requalification, `ThresholdSet`) + V-16 29/10 |
post-J8 hardening (qa checks, `Settings` routing, model drift, probe CLI, typography goldens,
config) 01/12.

## 13. J1 pilot results (E.5 readings, 28-29/10)

Chains run on `pilot.db` (retention copy: `archive/pilot-j1-20261029.db`):
**A** zh->fr `wpilot` (20 ch., sample 20, probes 5) | **B** en->fr `wpilot-en` (20 ch.,
sample 5) | **C** fr->en `wpilot-fr` (21 ch. re-ingested from the French export of A,
sample 3). Imposed models, budget 10 USD/run never reached, concurrency 2 for A then 4.

| Measurement | A zh->fr | B en->fr | C fr->en |
|---|---|---|---|
| Segments (sample) | 990 (20/20) | 325 (5/20) | 420 (3/21) |
| Final statuses | 928 acc. - 62 fl. (**6.3%**) | 304 - 21 (**6.5%**) | 380 - 40 (**9.5%**) |
| Judge share (tokens) | **79.2%** | 63.8% | 70.8% |
| LLM calls (bench) | 1,284 | 397 | 406 |
| Bench duration | ~10 h (conc. 2) | 1.7 h (conc. 4) | 1.1 h (conc. 4) |
| Extrapolation 20 ch. | ~1,284 calls / ~10 h | 1,588 calls / 6.8 h | 2,842 calls / 7.8 h |
| V-8a (passes with `issue_keys`) | 360/360 | 120/120 | 130/130 |
| Frozen bible | v88 - 339 ent. - 636 dec. | v108 - 352 - 419 | v120 - 564 - 509 |

- **Real cost**: **11.2 USD** on the OpenRouter key (1.59 -> 12.77 out of 50) - including a share of
  waste (reasoning loops at 131,072 tokens, debugging replays). The application counter
  remained at 0 USD (D-M22, models outside the card): **gap closed on 02/12** - optional token
  cap `budget_token_cap` (`int | null`, disabled by default, order 11) and
  single warning per run when `budget_usd` is armed but a role uses a model
  without catalog cost (`BudgetExceeded` non-retryable names the cap) ; the warning
  deduplication is bounded (1024 recent runs, FIFO), behavior unchanged ; `test_budget.py`,
  `test_config_store.py`.
- **Pre-pass**: 0 undecided entity, 0 persisted "identity" fallback, 0 silent `keep`
  (A-7) ; residual collisions 3-5 and composed inconsistencies 11-43 traced at the freeze (A-8/A-9) ;
  19 chapter summaries out of 20 for A (one chapter without segments of its own in the split).
  Alias measurement of the source on 02/12/2026: **0 table collision and 0 span collision** on
  `wpilot` and `wwitness` (`artifacts/prepass/2026-12-02-alias-collisions.md`) ; the 3-5
  above are **target-form** collisions (distinct metric, closed by N3).
  PostgreSQL re-measurement of 02/12/2026 (same pilot rows, disposable PostgreSQL 16.16):
  **0/0/0** on both works (`artifacts/prepass/2026-12-02-alias-collisions-pg.md`).
- **E-5b observed** (B): credits "Translator: Strivon, Ash / Editor: Geoffrey_, Lancent" ingested
  as narrative **and** as entities ("Ash Strivon" / `namer : transliterate`, "Geoffrey_" and
  "Lancent" / traced `keep`). Documented defect, not fixed.
- **Translation anomalies**: IDs outside the window (1 x A), missing segments (3 x B) - taken up by
  the alignment validation + bounded request on the missing ones ; repair rounds
  (B: 10, C: 6 ; A not aggregated, e.g. ch. 2: 19 repaired segments).
- **Debugging accidents** (11 failed jobs, each diagnosed ; the fixes each have
  their non-regression): SQLite progression lock (job 1) -> best-effort `_Gate.progress` +
  WAL + deferrals after commit ; truncations on the homegrown 16,384 cap (jobs 2, 6) -> **removal of
  all `max_token`** ; 429 windows ~90 s (jobs 3-5) -> SDK retries 15 with backoff ; reasoning
  loops 131,072 (jobs 6, 10, 17) -> `reasoning_effort` + "tightened-message repair"
  fallbacks ; `tool_choice` refused in thinking mode (job 13) -> `output_mode=json_schema` for
  `namer` ; SQLite lock of the probe parallelism (job 10) -> commit per call.
- **Remaining open**: annotated set of 60 segments (30 dev + 30 test) and little-diffused witness work
  (V-16 to build before any annotation) ; confidentiality of the OpenRouter account (operator
  side) ; budget counter drift (above).

## 14. Stage 1 - evaluation "targeted repair" vs "re-translation" (evening of 29/10)

Operator specification (evening of 29/10) - protocol `docs/plan.md` Annex E.9, decisions
E.17.4 bis/ter/quater (`docs/plan.md` section 4.5). Evaluation project, **not a pipeline patch**:
no constant of `qa/routing.py` touched, `judge.md` not edited.

- [x] Tool delivered: `evaluation/repair_eval.py` + CLI `repair-eval` - deterministic selection
      (culture pools [pre-pass risk notes] / hard [judge defects or confidence < 0.7],
      trivial excluded, round trip, guard >= 3 per dev/test half) ; real routes of the
      pipeline (`repair_window` vs `analyze_scene` + `translate_window`, same assembled context,
      C2.2 difficulty on the whole chapter) ; score `anthropic/claude-sonnet-5.5` (role
      `annotator`, `judge.md` grid with context) ; mechanical H1-H4 verdicts (failure as soon as
      `minor`) ; quantified arbitration (rejection rate, paired wins, severity score) ;
      report `artifacts/eval/repair-eval-<work>.md` + `.json` + `llm_calls` trace
      (`run_id=repair-eval-<work>`) - `tests/unit/test_repair_eval.py` (6 tests)
- [x] **Run on `wpilot`** (50 zh->fr segments) - **done on the evening of 29/10** (300 calls
      logged, `run_id=repair-eval-wpilot`: 50 analyst + 100 translator + 150 annotator) ;
      report `artifacts/eval/repair-eval-wpilot.md` + `.json`. Sample: 50 segments
      (culture pools [risk notes] / hard [judge defects or confidence < 0.7]), folds
      dev/test by the frozen rule. Results - H1-H4 rejections, **`major` bar** (E.17.4 bis
      revised on 29/10 ; strict column = comparative measurement `minor+`):

      | route | rejections (major) | strict (minor) | H1x | H2x | H3x | H4x | mean severity |
      |---|---|---|---|---|---|---|---|
      | published (base) | 5/50 (0.10) | 40/50 | 4 | 2 | 0 | 0 | 1.72 |
      | targeted repair | **4/50 (0.08)** | 39/50 | **3** | **1** | 0 | 0 | **1.70** |
      | re-translation | 8/50 (0.16) | 37/50 | 6 | 2 | 0 | 0 | 1.82 |

      Paired: 17 repair wins, 13 re-translation, 20 ties.
      **Final arbitration: targeted repair** - better on all operational axes
      (rejections, H1 meaning, H2 terminology, severity) and winner of the pairing ; it also
      exceeds the published base (4 vs 5 rejections). In the strict comparative bar, re-translation
      remains the "cleanest" in the broad sense (37 vs 39/40 segments without any minor+ defect):
      the repair fixes the meaning but leaves local awkwardness. All `major+`
      defeats are meaning/terminology (H1/H2) - fluency and punctuation never exceed
      `minor` on this sample.
- [x] **Acceptance thresholds decided on 29/10 (E.17.4 ter)**: breaking bar of the H tests
      fixed at `major` (operator decision, second round) - aligned with the E.6 semantics of
      `judge.md` (only `major`/`critical` makes an output unacceptable). Under the old `minor+`
      bar, both routes rejected > 50% of a deliberately hard sample and
      the arbitration gave re-translation: the bar is an acceptance setting, not an
      absolute quality measurement. `judge.md` **has not moved** (definitions unchanged) -
      no extract to deliver.
- [ ] Conditional deliverable: updated `judge.md` extract **if and only if** thresholds
      have moved

## 15. Post-J8 hardening (01/12/2026)

- [x] Canonical `qa_results.checks`: shared decoder `db/qa_payload.py`, native JSON write,
      unified readers (no more double encoding)
- [x] QA routing constants in `Settings` (weights 25/5/1/0, failure 10.0, confidence 0.6,
      minor 3), read by `qa/routing.py` and `qa/thresholds.py`
- [x] Model drift guard at stage boundaries (`ModelDriftGuard`, `warning` only,
      `jobs.result.model_drift`, deduplication, fail-open)
- [x] Translator/judge switch counter at stage boundaries
      (`ModelDriftGuard.model_switches`, `jobs.result.model_switches`, warning only) 02/12
- [x] `probe` CLI (ten probes) and uniform JSON reports `artifacts/probes/<work>/<date>.json`
      (V-10a)
- [x] Typography goldens per profile (`fr`, `en`, `other`): exact output + idempotency,
      CRLF guard
- [x] Configuration path inventory aligned (`deployment.md`, `implementation-plan.md`,
      `plan-ingestion-txt.md`)

## 16. Provider surface validation (02/12/2026)

Validation model: `deepseek/deepseek-v4-flash` (OpenRouter, live). Choice:
standard text model, present both in the OpenRouter catalog and in the SDK
`model_cost` card, and the cheapest text model with
`reasoning_effort` at the combined input+output rate ($0.12 + $0.17 per million
tokens observed at OpenRouter, against $0.10 + $0.20 for the closest contributor ;
`:free`, `:batch`, contributor, extraction and models outside the SDK
card excluded). Budget: 4 billed paid calls (6 attempts), output <= 64
tokens per call, observed cost < 0.001 USD.

| Surface | Verdict | Model | Calls | Cost |
|---|---|---|---|---|
| chat via `LlmGateway.complete_text` -> `litellm.acompletion` | works ; `llm_calls` carries the usage (11 in / 2 out) ; provider cost logged (see cost rendering) | `deepseek/deepseek-v4-flash` | 1 | ~0.0000014 USD (provider) |
| `/responses` via `litellm.aresponses` | works with `mcp==2.2.0` pinned in `pyproject.toml`/`uv.lock` ; without this package, BLOCKED (litellm 1.106.3 imports `litellm.responses.mcp.*` before reading `_skip_mcp_handler`) | `deepseek/deepseek-v4-flash` | 1 | ~0.0000014 USD |
| cost rendering (`client.sdk_cost`) | fixed: precedence `usage.cost` -> `usage.cost_details` -> hidden SDK parameters -> `litellm.completion_cost` with the original provider id -> `None` if unknown ; unknown cost: `llm_calls.cost_usd` remains 0.0 and a single warning per run/model is logged | n/a | 0 | n/a |
| `reasoning_effort` | works ; `reasoning_effort=low` accepted (23 output tokens, reasoning included) | `deepseek/deepseek-v4-flash` | 1 | ~0.0000052 USD (live rate) |
| OpenRouter privacy | not verifiable by API ; `/api/v1/auth/key` exposes no privacy/training field | n/a | 0 | 0 |
| SDK card cache | no TTL ; card loaded at import, mutation visible in the process, fresh process reloads | n/a | 0 | 0 |

Findings:

- Cost: fixed. `client.sdk_cost` first reads the explicit provider cost
  (`usage.cost`, then `usage.cost_details`, then the hidden
  `llm_provider-x-litellm-response-cost` parameters of the chat and Responses), then
  falls back to `litellm.completion_cost` queried with the **original provider
  id** (no longer the `openai/<model>` forced on the wire), and returns `None`
  when the cost remains unknown. An unknown cost never writes a silent 0
  as if it were measured: `llm_calls.cost_usd` remains 0.0 and a warning
  unique per run and per model is logged. The USD budget therefore becomes
  effective again for OpenRouter calls.
- Catalog vs invoice: for `deepseek/deepseek-v4-flash`, `model_cost` carries
  0.30 / 1.20 USD per million tokens ; OpenRouter bills 0.12 / 0.17 on
  this route. When the provider reports its cost, it is authoritative ;
  the SDK card is only a fallback.
- Tiers: `completion_cost` applies the tiers correctly when it is
  reached (verified offline: `gpt-4o-mini` cache hit, context tier
  of `dashscope/qwen-flash` at 300k tokens) ; this path now only serves as a
  fallback. `sdk_model_card` exposes only the base rates ; the tier/cache
  fields remain invisible in the Models screen (information only,
  no billing).
- Cache: `litellm.model_cost` is loaded once at import
  (`litellm/__init__.py`, URL `model_prices_and_context_window.json`, remote source
  observed, revision `dd0bfcf...`). No TTL, no project call to
  `refetch_model_cost_map` / `adopt_model_cost_map` ; a restart of the
  process reloads the card. `catalog._models_dev_cache` has a distinct 24 h TTL.
- `responses`: the SDK contract exists (`OpenRouterResponsesAPIConfig`) and
  the real call returns `OK` with input/output usage. The project's
  `openai_responses` protocol is usable because `mcp==2.2.0` is
  pinned in `pyproject.toml` and `uv.lock` (litellm 1.106.3 imports
  `litellm.responses.mcp.*` before reading `_skip_mcp_handler`). The package
  adds its locked transitive dependencies ; `uv lock --check` passes
  on **128 packages**. `scripts/validate_llm_provider.py` only reports
  `blocked_by_sdk_dependency` if `mcp` is missing.
- `llm_data_collection` + `llm_zdr`: per-request policy, decided by
  the operator on 02/12/2026 (OpenRouter account already configured in total ZDR and
  without reuse/training, but the wrapper now imposes it itself).
  Defaults: `llm_data_collection="deny"` and `llm_zdr=true`. The value goes to
  `provider.data_collection` and `provider.zdr: true` **only** for the exact host
  `openrouter.ai` or a `*.openrouter.ai` subdomain ; a deceptive host
  like `openrouter.ai.evil.example` never receives the block. Both
  settings disabled (`null` + `false`) send no `provider` block ;
  no non-OpenRouter backend receives it, whatever the setting.

OpenRouter privacy operator checklist (not verifiable by API):

1. Open https://openrouter.ai/settings/privacy.
2. Check the two training settings (paid models and free models):
   refuse providers that can train on the prompts.
3. Check the retention / data policy filter and, if required, only allow
   ZDR or safety-retention providers.
4. The code imposes the per-request policy: `llm_data_collection` (`deny` by
   default) and `llm_zdr` (`true` by default) go to
   `provider.data_collection` / `provider.zdr` only for the exact host
   OpenRouter. Disabling both (`null` + `false`) sends no `provider`
   block.
5. Record: date/time, key label (never the key), states of the
   settings, and the `/api/v1/auth/key` response (`allowed_data_regions`,
   `effective_budget`, `is_free_tier`) as proof of the key used.

Reproducible script:
`uv run python scripts/validate_llm_provider.py --model deepseek/deepseek-v4-flash --max-calls 3`
(reads `.env`, no secret printed, explicit model required - no silent
fallback to a paid model -, `CallBudget` guard before each of the three network
calls, stop on auth/quota, cap 8 calls).

## 17. Batches merged at `669d7dc` (03/12/2026)

Reference state: HEAD `669d7dc` (merge of `eval/judge-second-rater-kimi` into
`litellm`), deployed image `translation-factory:litellm-669d7dc`.

- [x] **Corpus docs**: XLSum and `laion/Project-Gutenberg` recorded as open candidate
      corpora (plan section 7 and annex A), without adoption, without measurement and without
      closing J9/R1.
- [x] **Three-level ratio** (`check_ratio`, 03/12): (1) pair bounds
      `RATIO_BOUNDS` **unchanged**, state `pair` ; (2) uncalibrated pair: generic
      defaults per source script family, state `default` explicitly not
      calibrated, `warning` only ; (3) from `RATIO_ONLINE_MIN_SAMPLES = 30`
      segments **measured**, online bounds `median*0.4..median*3.0` widened to the family
      bounds, state `online` with provenance (`state`, `samples`,
      `median`, `bounds`, `source_family`, never raw text). `ja->fr` remains in
      `default`, without special case and **without blocking** ; short segments excluded ;
      `RatioCalibrationChip` bullet in English.
- [x] **LLM debug payloads** (opt-in): `llm_debug_payloads` setting
      **disabled by default**, migration **0031** (`llm_calls.request_payload`,
      `response_payload`, `request_bytes`, `response_bytes`, `thinking`), capture at the
      common transport point, sanitization of headers and keys, 1 MiB cap with
      `truncated`, SDK failure path covered.
- [x] **Live HUD + request viewer**: LLM/call and active job counters
      (`/api/live`, process-local registry, lists capped at 50, totals not
      truncated), accessible dialog, and read-only detail
      `GET /api/live/llm/{call_id}` (registry, bounded cache of finished calls, then
      re-sanitized base), 4 cost decimals.
- [x] **Operations Analytics**: Analytics page under Operations and
      `GET /api/analytics` read-only (volumes **all time**, quality/cost/
      jobs/runs filtered by `days` window, optional validated `work_id`, SQL aggregates,
      no LLM call, no migration, no new table).
- [x] **Job ETA**: remaining duration estimate from monotone progression
      samples (sliding window, bounded `[0, 24 h]`, zero if total reached, displayed
      only for `running`, no reading of `started_at`).
- [x] **Step progress detail**: `overall`/`task` gauges (global and task),
      `qa` label, monotone audit progression over the correction rounds ;
      historical `phase`/`current`/`total` fields kept.
- [x] **Per-work name translation policy (D-N10)**: categories
      `characters`/`organizations`/`places`, values `auto` (default), `translate`,
      `keep`, `meaningful` ; enters the context and the key of the `namer` ; in a series,
      copied from the parent if the child is `NULL`/`auto`, `translation_policy_origin`
      filled, local choice never overwritten ; migration **0032**.
- [x] **Naming SOTA (D-N11, 05/12)**: mechanical transliteration (pinyin/Hepburn)
      is a bounded **candidate** (default form at the head), never a decision in
      normal pre-pass ; the `namer` decides **all** entities still not
      decided ; `transliterate` must reuse a candidate (off-list brought back to
      default, visible counter/log) ; binding naming policy (`keep` forced,
      `translate` routed to the council) ; only the degraded fallback (missing `namer.md` prompt)
      still persists a mechanical decision, visibly. The persisted decisions are never
      re-decided (`rename-entities` or new work for a backfill). `confidence` filled for zh/ja after a fresh
      pre-pass, semantics unchanged. J1 caveat "empty namer scope" closed.
- [x] **Truthful system health (D-W5, 05/12)**: DB via `SELECT 1` ; Temporal via a
      bounded health RPC (ephemeral client) ; each configured LLM backend probed **once**
      over HTTP, in parallel (any response, including 401, proves
      reachability ; DNS/TCP/TLS/timeout/transport = `down` ; no per-model probe) ;
      distinct `ok`/`down`/`not_configured` states ; UI per backend ; global
      `degraded` if a service is not `ok`. The single-container without Temporal displays
      `down`, no more false `ok`. Durable mode = Temporal + worker + shared base
      (`docker-compose.yml`).
- [x] **Last admin guard**: PATCH refuses the demotion/deactivation of the
      last active admin (409) and DELETE refuses its deletion (409), `FOR UPDATE` lock
      of the active admins, UI disables the relevant controls.
- [x] **Stage prerequisite warning**: advisory only, never blocking,
      before the launch confirmations ; `btn.rerun_current` to rerun a
      finished stage ; partial data treated as unknown.
- [x] **UI vocabulary/relations**: ENTITY/TYPE/DECISION columns wrapping to the
      line instead of forced widths, DECISION visible, relation type always
      displayed on its line with localized label.
- [x] **F1/F2/F4 concurrency**: strict sequencing of seams (seam chapters
      outside the parallel fan-out, translated by the ordered M4 pass), no more
      shared mutation of `window_limits`, monotone global progression up to the
      total (seams counted once), compatibility of legacy events.
- [x] **SQLite dev patches 0031/0032**: `llm_calls` debug columns and `works` policy
      columns replayed idempotently by `SQLITE_COLUMN_PATCHES`
      (same types/nullability as a migrated base ; no data altered).
- [x] **Judge call provenance (0033)**: nullable `llm_calls` columns
      (`job_id`, `chapter_id`, `window_id`, `pass_index`, `judge_passes`,
      `batch_index`, `hard_window_reason`) filled by an immutable context
      carried by the gateway and the log ; idempotent SQLite patches ; no
      backfill, no UI, cost/retry/verdict behavior unchanged. The
      **per-pass success rate measurement** remains open.
      Verification on `ai`: full suite **2073 passed, 2 skips** ;
      `ruff` and `mypy` clean (**183 files**).
- [x] **Verification** (03/12): full suite **2055 passed, 2 skips** ;
      `ruff` and `mypy` clean (**181 files**) ; web UI `npm test`
      **12 files / 54 tests** and `npm run build` OK.
- [x] **Verification docs naming/health** (05/12, on `ai`): full suite
      **2231 passed, 2 skips** ; `ruff` clean ; `mypy` clean (**185 files**) ;
      web UI `npm run i18n:bundle` then `npm run i18n:check` green (1286 strings,
      74 labels, 126 help topics, bundle up to date).
- [x] **`ai` deployment**: `tf-web` container on the image
      `translation-factory:litellm-669d7dc` (id `63bc2ba89de1`), base, secret and
      artifacts kept, idempotent migrations (columns 0032 and 0031 present),
      HTTP `GET /` 200, `/api/live` and `/api/analytics` 401 without session
      (expected) ; `open-webui` and `cloudflared` intact.
- [ ] **Remain open**: judge panel / J9 / human review (mandatory
      adjudication), second annotator and inter-annotator kappa, optional and non-blocking
      `ja->fr` corpus, multi-arc translations `w001` (dedicated budget),
      installation of the systemd units, authorization to clean the orphaned `.kilo/worktrees`
      directories, non-MVP gates J10/J11/J12, R1 **NOT APPLICABLE**.

## 18. Batches merged on 08/12/2026 (reconciliation `b701d59`)

Reference state: reconciliation `b701d59`, live image documented at that date
`translation-factory:litellm-1f9265e` (earlier). The batches below are merged
into `litellm` and **not deployed at the date of this reconciliation** ; since then, the live
image is `translation-factory:litellm-69ed523` (see section 20). The deliveries after
`b701d59` are in section 19. Migrations `0033` (judge call provenance), `0034` (per-backend rate
limit) and `0035` (confirmation of the name translation policy) are
merged, see `docs/plan.md` section 8 (and section 9 for `0034`).

- [x] **Server-side pipeline sequence (06/12/2026)**: the full run is no longer an
      in-process chain but a **server coordinator** - the `jobs` row `stage=pipeline`
      carries `__sequence__` in `params` and its progression in `progress.sequence`. It creates
      **one ordinary child job at a time** (`ingest`/`prepass`/`translate`/`audit`/`export`),
      waits for its final state, advances on `done` and fails fast (`failed`/`canceled`) on
      failure/cancellation of a child. It reuses `pipeline_plan` and
      `pipeline_stage_skip_reason` (plan/skip recalculated at each stage) ; at most one
      active sequence per work (existing `works.job_lock_seq` lock) ; stop/pause/resume
      are proxied to the child (atomic stop of the coordinator first) ; the resume
      fails the coordinator and its children and cancels the orphaned Temporal workflows on a
      **best-effort** basis ; `translate.temporal` is accepted as an ordinary child. The stage
      cards display each child like a manual job, without change to `GET /jobs`,
      the work detail nor the SSE. No migration. Proofs:
      `tests/orchestration/test_pipeline_chain.py`, `tests/web/test_pipeline_api.py`,
      `tests/orchestration/test_manager.py` (115 targeted tests, suite 2782 green at the batch).

- [x] **Balanced model plan (06/12/2026)**: see the detail section 9 - structure
      `main`/`judge`/`second_chance`, manual selection, empty plan, tri-state thinking,
      live preview, per-role overrides and advanced editor, Save vs Apply, **v3** persistence
      with v1/v2 tolerance, family warnings (balanced-mode trade-off accepted
      without warning). **Not deployed** (the live image contains
      plan v2, not the balanced structure).

- [x] **Multilingual deterministic QA (06/12/2026)**: the QA rules live in the language
      profiles (`QaProfile`, `LanguageProfile.gender_rules`) and the generic code no longer
      has a `fr`/`en`/`zh` branch. `names` carries stopwords, distinctive length, synonyms and
      dated matching (decision/alias/entity visible at the chapter) ; `numbers` carries word
      tables, units, ignorable markers and ideographic grammar, with **warning by
      default** (opt-in blocking per profile) ; `ratio` carries the bounds per pair and disables
      uncalibrated types (`poem`, `author_note`) for any pair ; `gender_agreement`
      only runs if the target profile declares markers/pronouns/nominal phrases and
      exclusions. Unknown language (`other`): inert/conservative behavior (generic
      names, inert numbers/gender, ratio warning). `config/thresholds.json` only moves
      the source/symbol of the bounds (calibrated values and digest unchanged). Proofs:
      `tests/qa/test_multilingual_qa_contract.py` (24 tests), suite 2818 green at the batch.

- [x] **Judge hygiene and status (06/12/2026)**: `QaIssue.is_defect` is a
      structural field of the v5 schema (strict: required property, true default) ; a legacy
      payload without the field is worth `true` and a `false` entry is discarded at analysis. An
      **empty** pass (confidence <= 0.0 and no real issue) becomes `unavailable="empty"`: no
      vote, no score, excluded from aggregation and disagreement, and an all-empty batch raises
      `JudgeUnavailableError("empty")`. `derive_flag_severity` returns `blocking` only for
      a failing blocking deterministic check ; a **judge-only** flag (even `critical`),
      a warning, a low confidence or an unavailability remain `warning` - the judge
      remains advisory (D-J30). `flag_severity` is exposed by both readings
      (`list_segments`, `segment_view`) and the UI displays `blocking flag`/`warning flag` ;
      `translations.status` remains binary. A `superseded` attempt is **never**
      current and never provides a flag reason ; a `stale` text remains visible with
      its status but without a current flag. No migration. Proofs:
      `tests/unit/test_judge.py`, `test_flag_reasons.py`, `tests/web/test_review.py`,
      `tests/integration/test_translation_pipeline.py`,
      `webui/tests/review-flag-reasons.test.tsx` (189 targeted tests, suite 2807 green at the batch).

- [x] **Bible - occurrences, review, multi-models, filters and quality (06/12/2026)**:
      the `meaningful` policy routes `keep`/`transliterate`/`hybrid` on the mapped types
      (characters, organizations, places) to the council ; `translate` remains direct and the
      unmapped types remain `auto`. `POST .../bible/entities/{eid}/review` is a
      **review preview without decision write** (`reviewer` role otherwise `judge`,
      council, digest of the collision table in the key, mechanical candidate rendered for
      an unmodified `nomenclature` decision). `GET .../occurrences` returns dated source
      occurrences (aliases visible at the chapter), anchored
      (`excerpt[match_start:match_end] == form`) and bounded (`truncated`). UI side:
      synonyms **grouped multi-models** by backend/model (Usage = prefilling only,
      Save remains the only write), occurrences panel with incremental loading,
      "Re-evaluate this term" editor button (advisory, without write), filters
      "Undecided only" / "Undefined gender only" persisted in the URL. `GET
      /api/works/{id}/bible/quality` adds a bounded **read-only** audit (unused alias,
      occurrence outside range, decision after first use, target script foreign to the profile,
      nested alias, empty target form), without auto-fix ; a `keep`/identity target is not
      reported as a foreign script. It does not replace the language: an English Latin target
      in a French work is not reported. Proofs:
      `tests/unit/test_review.py`, `test_occurrences.py`, `test_bible_quality.py`,
      `tests/web/test_bible_review_occurrences.py`,
      `webui/tests/bible-multi-occurrences-review.test.tsx`,
      `bible-detail-filters.test.tsx`.

- [x] **Time convention per work (06/12/2026)**: `times` setting of the translation
      policy (`auto` / `12h` / `24h`), resolved from the target language profile for
      `auto` (English in 12 h, other registered targets in 24 h, 24 h fallback). Universal
      prompt rule: a time is always written in digits, never in words ; the block is injected into the translator and the
      repair path, never into naming nor the judge. The setting is local to the work (not inherited from a series) ;
      the introduction of the block deliberately changes the `context_hash` of any work
      (`CONTEXT_RENDER_VERSION` 6 -> 7, re-translation accepted). Proofs:
      `tests/unit/test_translation_policy.py`,
      `tests/unit/test_measurement_policy.py`, `tests/web/test_translation_policy.py`,
      `webui/tests/work-page-translation-settings.test.tsx`. Verification on `ai`
      (base `litellm` `2963ad5`): targeted backend tests **80 passes** ; full suite
      **2914 passed, 2 skips, 2 preexisting failures** in `test_inflight_completed.py`
      (`llm_call_id` absent from `EXPECTED_KEYS`), unrelated to this unit ; this
      fix has since been merged via `fix/inflight-completed-keys` (`df9c982` ;
      `7914247` includes `llm_call_id` in the snapshot keys) ; `ruff` and `mypy` clean
      on the touched modules ; web UI **22 files / 164 tests**, `i18n:check` and
      `tsc --noEmit` green.

- [x] **Batches merged from 06 to 08/12/2026 (HEAD `b701d59`)**: 130 commits and 32 merges
      above `8cea1ad`. Main batches, with their merge commit:
      `fix/repair-no-additions` `b701d59` and `fix/term-repair-enforcement` `c9baf07`
      (constrained repair, without addition nor omission) ; QA/audit precision
      `fix/qa-audit-precision` `98426e2`, `fix/detqa-more-precision` `a4e4e20`,
      `fix/number-nbsp-grouping` `4f67bb8`, `fix/qa-stale-superseded-rows` `5f4eea5`
      (`superseded` verdicts purged) ; `fix/export-quote-conversion` `4262ef3`
      (quotes after elision apostrophe) ; summary normalization
      `fix/summary-quote-normalization` `0617fb9`,
      `fix/summary-anchor-regeneration` `99e22cd` and
      `fix/summaries-truncation` `83dff7b` ; pre-pass
      `fix/prepass-entities` `e46e5df` and `fix/delta-source-entity-guard` `1ade0ec` ;
      metadata `fix/metadata-title-repair` `c28f0a1` and `fix/metadata-title` `82e1b7d` ;
      flag evidence `feat/flag-evidence-highlight` `104fcbe` and
      `fix/flag-evidence-backend` `44b8bd6` ; time convention `feat/work-time-format`
      `99882fc` ; model plan `fix/model-plan-remove-independence-warning` `9d34bcd`.
      Other merges: `fix/delta-dedup-collisions` `452bd66`, `fix/audit-closed-loop`
      `f8a7eb4`, `fix/deterministic-qa` `00c36b3`, `fix/council-decisions` `001bf47`,
      `fix/audit-term-short-forms` `0edd899`, `fix/translate-retranslate-after-delta`
      `3fb2051`, `fix/export-download-safeguards` `4120cbc`, `fix/inflight-completed-keys`
      `df9c982`, `fix/names-short-alias-fp` `2963ad5`, `feat/live-llm-request-viewer`
      `f06ef1a`, `feat/review-flagged-filter` `7e8a876`, `fix/bible-synonym-use-feedback`
      `38fa889`, `docs/qa-bible-modelplan-sequence` `f83a7c8`, `fix/pipeline-goal-typing`
      `e042410`. Proofs: the suites cited by each batch ; no full suite
      replayed at `b701d59` in this documentary reconciliation.

- [x] **Verification of 06/12/2026**: backend suite **2886 passed, 2 skips, 5 warnings** ;
      `ruff` clean on the modified files and `mypy` **198 files** ; web UI **21
      files / 145 tests**, `npm run build` and `npm run i18n:check` green (1530 strings,
      76 labels, 128 help topics). The known SQLite flake
      `test_sequence_failure_stops_active_child` appeared once under load then
      passed in isolation and on the full rerun.

## 19. Deliveries of the 08/12/2026 session (HEAD `0c7d5d3`)

Historical state of the session: `litellm` at `0c7d5d3` ; `main` created at `b701d59`
(reference branch, `master` deleted without a unique commit). All the batches below
have since been deployed with `69ed523` (see section 20) ; at the date of this section, the documented
live image remained `translation-factory:litellm-1f9265e`.

- [x] **Repository: `main` at `b701d59`, `master` deleted**: `main` points to `b701d59`
      (head of `litellm` at creation, batch `fix/repair-no-additions`) ; `master`
      no longer exists and carried no unique commit. Proofs: `git rev-parse main` =
      `b701d59`, `git branch --list master` empty.
- [x] **Documentary reconciliation** (`da7f40c`): `docs/CHECKLIST.md` and `docs/plan.md`
      brought up to date on `b701d59` (sections 18 and 19 of this checklist) ; this unit
      completes the state at `0c7d5d3`. Proofs: `da7f40c`, `docs/CHECKLIST.md` section 18.
- [x] **Bible / flags - investigation** (`a7799cf`): the QA cell display defect was
      already fixed at HEAD by `b881a20` (separate cell, scope label) and
      `4de948b` (textual separator) ; the unit adds the regression test and the handover
      `docs/handover-bible-translation-flags.md` (open but parked subject: gender/names,
      segment completeness, copy-safe bullets out of scope). Proofs: `a7799cf`, `79186ce`,
      `2a76103`, `b881a20`, `4de948b`, `docs/handover-bible-translation-flags.md`.
- [x] **S12.2 - inherited glossary export** (`6c5ccd9`): `translate-factory
      export-glossary` (JSON/CSV) and API route **read-only** ; the inherited entries
      carry `auteur="inherited"` and `origin_work_id`/`origin_ref_id` ; deterministic export
      without impact on the hashes. Proofs: `6c5ccd9`, `README.md` (`export-glossary`),
      `tests/unit/test_glossary_export.py`, `tests/web/test_review.py`.
- [x] **S12.3 - grouped series bible view** (`3bfc4ef`): aggregated read-only view
      (works, inherited bible, progress) with limit/offset, inverse relations
      "Followed by"/"Preceded by", writes refused (405) ; no pipeline nor hash change.
      Proofs: `3bfc4ef`, `webui/src/pages/BibleSeries.tsx`,
      `tests/web/test_bible_series.py`, `webui/tests/bible-series.test.tsx`.
- [x] **V11 - EPUB TOC/JSONL** (`2f7b614`): hierarchical TOC (arcs -> chapters), stable
      anchors, **byte-for-byte** deterministic EPUB (fixed mtime, ordered ZIP) and versioned
      JSONL (`translation-factory/export-jsonl/v1`) ; title-only chapters excluded.
      Proofs: `2f7b614`, `docs/export-format.md` section "Versioned schema",
      `tests/integration/test_m5.py`, `tests/unit/test_export_jsonl.py`.
- [x] **V13 - alignment probe in production** (`ee0e409`): `probe
      alignment-coverage` **read-only** (source/target coverage, merge/split groups,
      degraded chapters), without impact on `context_hash`/`translation_key`.
      The wiring in the translation pipeline remains a **documented product blocker**
      (decision D-CH1: free-text route rejected). Proofs: `ee0e409`,
      `docs/decisions/2026-12-08-v13-aligner-production.md`.
- [x] **Model change metric** (`7498970`): `effective_model_switches` per
      role stream (translator + second chance shared), `model_switch_by_phase` and
      events persisted in `jobs.result` ; distinct from `ModelDriftGuard`. Proofs:
      `7498970`, `src/factory/llm/model_switches.py`, `tests/unit/test_model_switches.py`.
- [x] **S12.1 - series context in `extract`** (`f913b3f`): dedicated **v6** extraction
      prompt (the other roles remain in v5), summary of the previous work **read through**
      (never copied), `series_context`/`extract_prompt_fingerprint` provenance in the manifest,
      visible degradation (`absent`/`empty`) ; non-series keys unchanged. Proofs:
      `f913b3f`, `prompts/v6/extract.md`, `tests/unit/test_extract_series_context.py`,
      `tests/integration/test_prepass_pipeline.py`.
- [x] **Series corpus - ingestion and pre-pass** (`5b88ee4`): 7 works, 20 chapters,
      1010 segments, `sequel` chain w002<-w001 ... w007<-w006 ; materialized inheritance
      (entities/decisions/aliases/facts/relations/address rules) without re-decision, summaries
      read through ; 128 calls / 0.134037 USD (cap 150 / 8 USD not reached) ;
      pre-pass schema fix (`register_by_scene`). Proofs: `5b88ee4`,
      `scripts/series_corpus_ingest.py`, `.kilo/reports/series-corpus-ingest.md`.
- [x] **QE-1 - feasibility harness** (`5287002`): evaluation-only prototype, without
      routing ; **MetricX-24-Hybrid-Large Apache-2.0** recommended (reference-free),
      COMETKiwi rejected (CC-BY-NC-SA-4.0) ; correlation and report only. The neural
      run is **not executed**: blocked by the checkpoint download
      (2.29 GiB) and the absence of a GPU (checkpoint section 10). Proofs: `5287002`,
      `eval/qe1/README.md`, `.kilo/reports/eval-qe1-feasibility.md` ; neural run executed
      since, see section 21.
- [x] **M6 - inter-annotator / statistics tooling** (`02713d8`): Cohen/Fleiss/
      Krippendorff, bootstrap CI, sign test, permutation, d_z, rank-biserial, agreement
      and MQM score CLI ; deterministic, without LLM nor network. Proofs: `02713d8`,
      `docs/eval-interannotator.md`, `tests/eval/test_interannotator.py`.
- [x] **Output control measurement** (`2cb05c8`): `target_script` remains `blocking`
      (0 FP on 1010 negatives, 0 FN on 934 fabricated positives) ; `target_language_id`
      measured at 1 FP on 1010 negatives and 0 FN on 935 fabricated positives, and **recommended**
      for promotion, without behavior change in this batch. Proofs: `2cb05c8`,
      `src/factory/evaluation/target_controls.py`,
      `.kilo/reports/eval-target-script-promotion.md`.
- [x] **`target_language_id` promotion** (`7638ed4`): `blocking` **only when
      active** (`generic_lingua_enabled=true`, `lingua` installed, supported language), otherwise
      inert `warning` ; disabled by default ; an active failure routes the targeted repair
      to its `segment_ids` (bounded to 2 rounds). Proofs: `7638ed4`,
      `docs/decisions/2026-12-08-target-language-id-blocking.md`,
      `tests/unit/test_generic.py`, `tests/unit/test_routing.py`.
- [x] **Judge v9 revalidation** (`3d75408`): preregistration
      `docs/preregistration-judge-revalidation-v9.md` ; **INCONCLUSIVE** according to the frozen
      rule (precision `major+` 0.098 < 0.10 by 0.002, 95% CI 0.043-0.210 ; recall
      0.385 ; F1 0.156) ; 78/78 judge calls, 54/54 passes, 18/18 batches 3/3, 12/12 QA rows
      3/3 ; 90 calls / 0.164568 USD ; no code, prompt nor threshold changed ; judge
      **advisory** (D-J27/D-J30), J9/R1 open. Proofs: `3d75408`,
      `docs/rapport-judge-revalidation-v9.md` section 6, `.kilo/reports/judge-revalidation.md`.
- [x] **CostGuard v8.1** (`3c87885`): caps **5 USD / stop 4 USD** applied, price of the
      **served model**, durable budget in `repair_manifest.json` (the cap cannot be
      relaxed) ; null/negative usage rejected, cached tokens not billed twice. Proofs:
      `3c87885`, `.kilo/reports/costguard-v81.md`, `tests/unit/test_judge_v8.py`.
- [x] **Series EPUB splitting** (`d1c1d4c`): deterministic volumes of 3 chapters
      (3/3/3/3/3/3/2) from the 20-chapter sample ; chapters copied byte for
      byte, hashes verified, reproducible UUIDv5, deterministic ZIP. Proofs:
      `d1c1d4c`, `scripts/split_epub_series.py`, `scripts/README_epub_split.md`,
      `tests/unit/test_epub_split.py`.
- [x] **Multi-arc translation of the series corpus** (`0c7d5d3`, `c642222`, `ddb8f49`): run
      on an **isolated copy** of the base, stopped cleanly at the cap of **300 calls**
      (`BudgetExceeded`, no 402) ; 9/20 chapters and 476/1010 segments translated, all
      the 7 works have chapter 1 and w001 has complete chapters 1-3 ; 300 new
      calls / 0.266955 USD recorded, base total 428 calls / 0.400992 USD with the
      pre-pass. Judge **advisory** (247 calls), no repair triggered by the judge and
      no judge change. Deterministic blocking: `cjk_residual` w001, `numbers`
      w002/w007 ; `names` warnings (all works), `tu_vous` w004/w005 ; targeted repairs
      7/1/13. Audit **w001 only** (round 0: 10 blocking `term_variant`,
      round 1 interrupted by the cap ; w002-w007 not audited). Runner and tests delivered:
      `scripts/series_translation_run.py`, `tests/unit/test_series_translation_runner.py`.
      Proofs: `0c7d5d3`, `c642222`, `ddb8f49`,
      `.kilo/reports/series-multiarc-translation.md`.
- [x] **Series context observed (multi-arc run)**: prior context present 6/6,
      `context_hash` matching 7/7, absence of leak 7/7 ; real limit: the previous
      summary is truncated by the prefix budget at 104-183 characters for 729-3047
      complete, so the context is **weak** ; budget fix proposed, prompts
      unchanged. Estimate: 600-700 calls for the 20 chapters under the strengthened judge
      protocol. Proof: `.kilo/reports/series-multiarc-translation.md` ; fixed and
      re-measured in section 21.

### 19.1 Session blockers

- [!] **QE-1 neural run not executed**: the harness and the report are delivered, but the
      run is blocked by the MetricX checkpoint download (2.29 GiB) and the absence of a
      GPU ; `ai` is reachable at the end of the session (full suite at `72683ab`, section 20).
- [!] **Orphaned `.kilo/worktrees` directories**: the cleanup remains awaiting
      authorization ; no directory was deleted.
- [!] **Multi-arc translations limited by the budget**: the run stops cleanly at the
      cap of 300 calls (`BudgetExceeded`, no 402) after 9/20 chapters and 476/1010
      segments ; w002-w007 are not audited and the series context remains weak (prior
      summary truncated at 104-183 characters). Proofs: `0c7d5d3`, `c642222`, `ddb8f49`,
      `.kilo/reports/series-multiarc-translation.md`.

Status as of 08/12/2026 (post-deployment session, section 21): QE-1 run on `ai`, orphaned
directories cleaned, series translation finished (20 chapters) with the fixed context.

## 20. Final deployment and regression fix (08/12/2026, HEAD `69ed523`)

State: `main` = `litellm` = `69ed523` (merge of `fix/epub-inline-tag-inventory`). Image
deployed `translation-factory:litellm-69ed523` (id
`sha256:3e850f1420898fb7b4da71099dca1f9614dff59e101904f1c2391f6366808b85`), which replaces
the `litellm-72683ab` image ; `tf-web` healthy, HTTP 200 ; data intact (8 works,
41 chapters, 2564 segments, 5349 translations, 3805 LLM calls) ; `open-webui` and
`cloudflared` intact. Rollback points: `tf-web-prev-72683ab` and `tf-web-prev-b701d59`.
The pre-deployment SQLite backups were verified `integrity_check=ok`.

- [x] **Full remote suite at `72683ab`**: **3458 passed, 2 skips, 1 failure** ; `ruff`
      and `mypy` clean ; web UI **201 tests** + build OK. The local failure (flake/env) did not
      reproduce on `ai` ; the single remote failure is the real regression below.
      Proof: output of the full suite on `ai` at `72683ab`.
- [x] **Real regression identified and fixed**:
      `test_inline_tag_regex_inventory_is_not_divergent` tested
      `factory.export.epub._INLINE_TAG_RE`, removed by V11 (`3bbbffc`) ; `epub.py` uses
      now `_ALLOWED_TAGS` (verified: no more occurrence of `_INLINE_TAG_RE` in
      `epub.py`). **Test-only** fix on `fix/epub-inline-tag-inventory` (`57962e1`,
      `d98282e`), merged into `69ed523`: targeted suite **106 tests passed** on `ai` before
      the full rerun ; behavioral tests added for nesting, adjacency,
      `br`, `&`/`<` escaping and unknown tags. Proofs: `57962e1`, `d98282e`,
      `69ed523`, `.kilo/reports/epub-inline-tag-inventory.md`.
- [x] **Full remote suite at `69ed523` (after the fix)**: `uv run pytest -q` ->
      **3470 passed, 2 skips, 5 warnings, 0 failure/error** in 163.09 s ;
      `uv run ruff check src tests` -> all checks passed ; `uv run mypy` -> success, no
      issues in **209 source files**. The previously failing test
      `test_inline_tag_regex_inventory_is_not_divergent` **passes**. Proof: output of the
      full suite on `ai` at `69ed523`.

## 21. Post-deployment session (08/12/2026, HEAD `dd59fa6`)

State: `main` = `litellm` = `dd59fa6` (merge of `feat/series-multiarc-final`). Image
deployed `translation-factory:litellm-6476e82` (id
`sha256:4bee3c938f2b37bde8cfed1b30a1f85db13b48b92305f3322c34f1843a3d3cb1`), which replaces
`litellm-69ed523` ; `tf-web` healthy, HTTP 200 ; rollback point `tf-web-prev-69ed523` ;
pre-deployment backup `integrity_check=ok` ; `open-webui` and `cloudflared` intact.
This section creates neither plan nor decision: it records the state and the proofs.

- [x] **QE-1 - neural run executed on `ai`**: MetricX-24-Hybrid-Large v2p6 in bfloat16
      (Apache-2.0), GPU gfx1100 (W7900), torch 2.9.1+rocm6.4 ; 60 segments / 26 windows,
      10 s, peak VRAM 2.54 GB. Correlations: `judge_any` Spearman **0.307** (95% CI
      0.110-0.501, p=0.020), AUC **0.693** ; `det_nonname_any` rho **0.084** (p=0.548),
      AUC **0.555**. Gate **reached** -> `triage_candidate` ; base unchanged, no
      production, judge nor prompt change. Proof:
      `.kilo/reports/qe1-metricx-run.md` (gitignored).
- [x] **Prior summary defect fixed** (`6476e82`): `PRIOR_MIN_CHARS = 1000` and
      `truncate_head(..., min_chars=...)` ; unchanged degradation order
      style -> core -> work -> prior ; bounded overflow documented. Non-series
      and prequel hashes unchanged ; documented series re-invalidation (the retained prior text
      changes -> new `context_hash`/`scene_hash`). Decision:
      `docs/decisions/2026-12-08-prior-summary-minimum.md`. Proofs: `caff891`,
      `dd4c348`, `6476e82`, `tests/unit/test_prefix_budget.py`,
      `tests/unit/test_series_inheritance.py`.
- [x] **Image `litellm-6476e82` deployed**: id
      `sha256:4bee3c938f2b37bde8cfed1b30a1f85db13b48b92305f3322c34f1843a3d3cb1` ; `tf-web`
      healthy, HTTP 200 ; rollback `tf-web-prev-69ed523` ; base backup
      `integrity_check=ok` ; `open-webui` and `cloudflared` intact.
- [x] **Full suite on `ai` at `6476e82`**: **3483 passed, 2 skips, 0 failure** in
      132.48 s ; `ruff` and `mypy` clean. At `69ed523`: 3470 passed, 2 skips, 0 failure
      (section 20). Proof: output of the full suite on `ai`.
- [x] **Series translation re-run with the fixed context** (branch
      `feat/series-multiarc-final`, merged into `dd59fa6`): cap of **500 calls**
      reached cleanly (no 402) ; w002-w004 fully re-translated, w005/w006
      chapter 1, w007 not finalized at this stage ; **11/17 chapters, 499 new segments** ;
      **500 calls / 0.309364 USD** recorded (0.655777 USD estimated) ; prior summary
      now at 1000 characters (w007 729/729), **5/6 matching `context_hash`**
      (w007 stale due to the cap), **6/6 without leak** ; audits w002/w003 `no_progress`,
      w004 interrupted, w005-w007 not audited. Runner cache-artifact fix
      (`289bc32`) and tests (`dd59fa6`). Proofs: `289bc32`, `dd59fa6`,
      `.kilo/reports/series-multiarc-translation.md`.
- [x] **Continuation finished - series corpus fully translated**: the 6 remaining
      chapters are finalized (w005 14-15, w006 17-18, w007 19-20), bringing w005 to
      13-15, w006 to 16-18 and w007 to 19-20 ; the base has no w007 ch21. Run on an isolated
      copy (`--only-chapters 14,15,17,18,19,20`, `--max-calls 600 --max-usd 30`,
      `audit_max_rounds=2`, second chance disabled): **383/383 segments accepted or
      flagged**, **460 calls / 0.278638 USD** recorded (0.542889 USD estimated), caps
      not reached (`stopped=None`) ; base total **1388 calls / 0.988994 USD** recorded.
      Prior blocks: w005 1000/2465, w006 1000/3047, w007 729/729 ; hash match
      **3/3** in proof and **8/8** in per-chapter membership, **0 leak**. Audits
      2 rounds: w005 `no_progress` 2 blocking remaining, w006 `max_rounds` 1 remaining,
      w007 `no_progress` 5 remaining ; deterministic: w005 warnings, w006 none, w007
      `numbers` blocking 1 + `gender` warning ; judge advisory only. The stale
      rows of w007 ch19 are marked `superseded` then re-finalized at new
      hashes (`e8ce...`/`f004...`, 38 rows) ; ch20 is new (`b11f...`/`9a51...`).
      No code change nor commit in the continuation. Proof:
      `.kilo/reports/series-multiarc-complete.md`.
- [x] **Complete series corpus with the fixed context**: 20 chapters translated ; w001 was
      translated before the fix but has no prior block (prequel), so its
      context remains unchanged.
- [!] **Dual-hash observation (6 chapters)**: six chapters carry a second hash
      stored on segments not repaired by the audit (delta phase vs audit phase after
      naming decisions). The recalculation matches the current audit-phase hash ;
      same pattern as in the partial w002-w004 run: expected pipeline order, not the
      summary fix ; a future idempotent run would re-translate these non-repaired
      segments.
- [x] **Cleanup of the orphaned `.kilo/worktrees` directories**: 8 unregistered
      directories deleted (~3.1 GB), plus 2 after the end of the active sessions ; only the
      active continuation worktree remains. No `git worktree prune`, no deletion
      of branch in this task. Proof: output of the cleanup command.
- [!] **Blockers maintained**: backup systemd units excluded by the operator (no
      sudo + PostgreSQL-oriented units incompatible with SQLite ; user SQLite backup
      already installed, cron `15 3 * * *`, 14-day retention, `integrity_check=ok`,
      section 0/section 10) ; series audits bounded by `audit_max_rounds=2` with blocking findings
      reported (w005 2, w006 1, w007 5) ; judge flags raised (w005 12 major / 14
      minor) ; QE-1 finished ; orphaned directories cleaned.
