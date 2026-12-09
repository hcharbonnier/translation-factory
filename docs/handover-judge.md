# Handover - judge investigation (state as of 2026-12-06)

## 0. Purpose and reading rule

This document is a standalone entry point to resume the judge investigation
without redoing the closed experiments. It summarizes the state, the measurements,
decisions D-J19 to D-J37, what is excluded, the still-open hypotheses, the
artifacts and the pitfalls. It replaces neither `docs/plan.md` nor
`docs/CHECKLIST.md`: in case of divergence, those two files are authoritative.

Reading rule: experiments D-J19 to D-J32 are closed, D-J33 establishes the
advisory opinion as the durable target state, D-J34 to D-J36 document three code
changes, and D-J37 the judge's hygiene/status; all are merged but **not deployed**.
Do not rerun them to "verify" an already established result. No new judge
experiment may start without an explicit operator decision; if applicable, it must
be preregistered, on a new hypothesis, with a budget and a success criterion fixed
before any LLM call.

## 1. Context and current state

- Reference date: 2026-12-06.
- Reference branch: `litellm`, commit `8cea1ad` (merge of the 06/12 batches:
  pipeline sequence, balanced plan, multilingual QA, judge hygiene/status,
  bible/quality).
- Deployed image: `translation-factory:litellm-1f9265e` (earlier than HEAD; it
  contains the v2 plan and the advanced editor, not the 06/12 batches).
  **HEAD `8cea1ad` is not deployed**: the `tf-web` container runs the previous
  image. No migration, no production configuration change was applied for D-J34
  to D-J37.
- Container: `tf-web` on the remote machine `ai`
  (`ssh '<ai-user>@<ai-host>'`), port `0.0.0.0:8000`, HTTP 200.
- Data preserved during deployment: database
  `<remote-workspace>/translation-factory-data/db/factory.db` unchanged (5 341 184
  bytes before and after), artifact volume unchanged, `secret_key` mode 0600
  unchanged, identical counts (1 admin, 1 user, 1 work, 1 010 segments, 827
  translations, 871 `llm_calls`). No cleanup, no merge.
- Production judge: `deepseek/deepseek-v4.1-flash-1017`, DeepSeek family, thinking
  off, `max_token:32768`, `output:json_schema`, prompt v5.
- Production passes: 3 by default, 10 in reinforced mode
  (`src/factory/qa/judge.py`), capacity thresholds `kappa >= 0.30` and
  `ECE <= 0.10`.
- Target production state: judge in **advisory opinion only** (D-J27), applied to
  routing by D-J30 and confirmed as **durable target state** by D-J33
  (05/12/2026), not a temporary fallback. The judge signals and scores
  (`flagged`), it **never** triggers repair. Only blocking deterministic checks
  allow `repair`; a deterministic `warning` failure signals without repairing.
  `qa/routing.repair_targets` ignores the judge's outcomes
  (`src/factory/qa/routing.py`).
- Calibration and adjudication reference: `anthropic/claude-opus-5.5` since D-J24,
  for the judge only. The `anthropic/claude-sonnet-5.5` proxy remains the
  reference for other uses (D-P2, D-J4, annotated dataset labels, E.6).
- Status: **J9/R1 remain open**, **parked by D-J33**. No decision in this
  handover closes them. The judge backlog of `docs/CHECKLIST.md` (section 10) is
  OPEN but parked; no other judge experiment is on the roadmap without a new
  explicit operator decision.
- Second chance: distinct deferred mechanism, gate `second_chance_enabled`
  still closed by default. D-J30 did not modify it.

## 2. Log of decisions and measurements (D-J19 to D-J37)

### 2.1 Requalification panel (same protocol, 1 documented pass per batch; protocol audit caveat below)

The dataset is unchanged: 100 paired segments (wpilot 60 + wwitness 40, dev 39 /
test 61), fixed proxy labels `anthropic/claude-sonnet-5.5`, 20 windows
(wpilot ch. 1-6, 9-18, 20; wwitness ch. 1-3). Each row gives the test major
kappa, the test accuracy, the test E.6 kappa and the ECE.

| Decision | Judge | test major kappa | test accuracy | test E.6 kappa | ECE | Verdict |
|---|---|---:|---:|---:|---:|---|
| D-J19 (02/12/2026) | `deepseek/deepseek-v4.1-flash-1017` | 0.138 | 0.754 | 0.076 | 0.715 | NOT eligible |
| D-J20 (02/12/2026) | `google/gemini-3.1-pro-preview` | 0.041 | 0.787 | 0.087 | 0.847 | NOT eligible |
| D-J21 (02/12/2026) | `openai/gpt-6.1-sol` | -0.011 | 0.754 | 0.061 | 0.693 | NOT eligible |
| D-J23 (02/12/2026) | `z-ai/glm-5.3-flash` (judge = translator, diagnostic) | -0.059 | 0.787 | 0.076 | 0.746 | NOT eligible |

Useful details of the panel:

- D-J19: dev major kappa -0.066 (accuracy 0.872); 32 judge calls (31 ok, 1 split
  truncation), judge cost 0.0457 USD + analyst 0.1888 USD = 0.2345 USD, cap 5 USD.
- D-J20: dev major kappa -0.040 (accuracy 0.897); 42 calls (40 ok, 2 retried
  errors), cost 5.4827 USD + analyst 0.2539 USD = 5.7367 USD, cap 8 USD.
- D-J21: dev major kappa -0.040 (accuracy 0.897); E.6 dev 0.198 (accuracy 0.590);
  38 calls all ok, scene analyses replayed from gemini cache (0 analyst call),
  cost 1.3551 USD, cap 8 USD.
- D-J23: E.6 dev 0.091; on the test fold, human prevalence `repair` 11/61 = 0.180,
  machine `repair` 2/61, TP 0 / FN 11 / FP 2 / TN 48, sensitivity 0.0, specificity
  0.96, machine acceptance 59/61 = 0.967. The glm judge emits no major defect on
  the 14 `repair` segments of the full dataset. Cost 0.0914 USD, cap 8 USD. This
  is not a mapping defect: it is the effect of a rare class with a very lax judge.
- D-J22 does not appear in the register. `hy4-flash` was stopped by operator
  decision, without figures; `tencent/hy4` was deliberately not launched. Do not
  rerun hy4 or tencent/hy4.

### 2.2 Other units and decisions

- **Passes ablation (03/12/2026, non-production)**: arms 1 / 3 / 10, 60 segments,
  20 batches, 280 calls, cost 0.3815 USD (total capture 0.7860 USD, worst case
  1.9782 USD, cap 25 USD). Major kappa against proxy: -0.037 / 0.144 / 0.064;
  semantic E.6 kappa: -0.016 / 0.015 / 0.006. The primary delta 1 -> 10 is +0.023
  (CI [-0.013, 0.071]), not material. 3 passes is the elbow: best exact F1
  against Kimi (0.426 against 0.298 and 0.304) and best binary major kappa (0.144).
  At 10 passes, 72.8 % of occurrences are duplicates, the unique yield falls to
  5.3 %, and agreement with Kimi drops from 0.130 to 0.039 (delta -0.091, CI
  [-0.242, -0.002]). The number of passes does not explain the kappa; it shifts
  the operating point toward more severity and multiplies cost and latency.
- **Translator / judge prompt consistency (03/12/2026, non-production)**: external
  Kimi audit on 2 replayed cases, verdict `partially_explains`. Four plausible
  asymmetries: typography before/after post-processing, full scene versus compact
  scene (the `Implicites` are missing from the judge), critical/major severities
  that overlap, NOYAU DE LA BIBLE absent from the judge. Major limitation: the
  replayed text differs from the historical text, so no causal claim on the
  historical kappa. Total cost 0.61202394 USD, cap 10 USD.
- **Protocol audit (03/12/2026, read-only, no LLM)**: production is indeed
  configured 3 / 10 passes. The panel is documented at 1 pass per batch, but the
  only surviving raw outputs are at 3 passes and reproduce exactly the published
  GPT values. On this file, 1 pass gives test kappa -0.106 and 3 passes -0.011,
  with 2 verdict changes: the number of passes changes the measurement, not the
  arithmetic. The arithmetic of the recomputation is valid, but the interpretation
  "the panel measures the production judge" is not. It is this audit that
  triggered the 1 / 3 / 10 ablation.
- **D-J24 (04/12/2026, Opus 5.5 reference)**: `anthropic/claude-opus-5.5` becomes
  the designated human reference for judge calibration and adjudication. At
  N = 60: judge major kappa 0.302 (CI [-0.050, 0.792]), ECE 0.281
  (CI [0.163, 0.399]), sensitivity 0.500, specificity 0.948, TP 1 / FN 1 / FP 3 /
  TN 55; arms 1 / 3 / 10 kappa 0.366 / 0.294 / 0.222 and ECE 0.251 / 0.229 /
  0.244; Kimi kappa 0.302, ECE 0.405. Test-only kappa 0.278, test ECE 0.343;
  arm 1 passes the test kappa (0.453) but fails the test ECE (0.302). Opus
  adjudication cost 0.706964 USD, cap 30 USD.
- **D-J24 amendment (N = 100)**: the Opus gold extended to 100 cases supersedes
  the 0.302 on 60 cases for the judge and the proxy. Judge kappa 0.115 (CI
  [-0.078, 0.424]), ECE 0.319 (CI [0.228, 0.419]), proxy kappa -0.080, 5 Opus
  repairs of which the judge catches 1 and the proxy 0. Test only: kappa 0.168 /
  ECE 0.375; eligible only N = 94: kappa 0.155 / ECE 0.310. Opus enrichment cost
  0.350456 USD, cap 20 USD.
- **D-J25 (04/12/2026, prompt alignment)**: aligning the judge request on the
  translator's (typography, full scene, critical/major disambiguation, NOYAU) is
  negative. aligned-1 kappa 0.414 against baseline 0.474 (delta -0.060, CI
  [-0.402, 0.237]); aligned-3 -0.023 against 0.366 (delta -0.389, CI [-0.771,
  0.000]); ECE 0.234 / 0.277, always > 0.10. The three-class kappa and the severity
  QWK drop. 80 calls, cost 0.4061 USD, cap 25 USD.
- **D-J26 (04/12/2026, production positives)**: blind control-case audit by Opus
  5.5 on a production snapshot. The snapshot contains 17 judge QA rows / 16
  distinct flagged segments, of which 7 severe (6 major + 1 critical) and 9 minor,
  not 15 severe. N = 32 (16 flagged + 16 controls), 8 calls, 0 error, cost
  0.413704 USD, cap 20 USD. The severe positives are 7/7 real at minor or worse,
  4/7 confirmed major/critical (PPV 57.1 %, Wilson 25.0-84.2 %), 3/7 real but
  degraded to minor, 0 fabricated. The minors are 6/9 real, 3/9 false alerts. The
  controls give 1/16 major/critical false negative (C024) and 6/16 minor or worse,
  10/16 clean. Binary kappa 0.518, three classes 0.367, severity 0.285; exact
  category 10/16. Repairing every judge major would over-repair 3/7 severe;
  accepting on its acceptance would miss 1 major + 5 minors out of 16 controls.
  The judge is a useful triage, not an autonomous gate.
- **D-J27 (04/12/2026, advisory opinion as target state)**: the judge remains
  advisory opinion only in target production. No autonomous gate, no automatic
  repair, no automatic acceptance based on its verdict. Human/Opus review and
  blocking deterministic checks remain authoritative. Thresholds (`kappa >= 0.30`,
  `ECE <= 0.10`), model (`deepseek/deepseek-v4.1-flash-1017`), prompt and passes
  (3 / 10) unchanged until a measured replacement is approved. Any future change
  must be an experimental rubric with a preregistered enriched dataset,
  test/challenge split, capacity guard and explicit operator approval.
- **D-J28 (04/12/2026, v7 rubric)**: 100 panel cases (39 dev / 61 test) + 32
  production cases as control cases (16 controls / 9 minor / 7 severe), in 1
  and 3 passes, 224 calls, 0.91677705 USD, cap 25 USD, 2 pass errors on one
  window. The kappa at the major bar improves markedly: panel v5 0.115 -> v7
  0.469; test 0.168 -> 0.570; challenge 0.518 -> v7-1 0.619. The challenge major
  precision goes from 0.571 to 1.000 (v7-1); C008/C011/C029 are degraded to minor;
  zero false positive on the challenge major bar (v7-1); 3/6 Opus repairs missed;
  lower QWK; exact localization not improved.
  The acceptance ECE remains 0.26-0.36 everywhere: panel 0.317 / 0.260; test 0.358 /
  0.292; held-out 0.351 / 0.304; challenge 0.345 / 0.362. The guard fails
  everywhere; 3 passes do not correct the ECE and degrade the challenge kappa
  (0.452 against 0.619); 1 pass is the best arm. Verdict: negative for
  eligibility (ECE), positive for the severity design; no promotion.
- **D-J29 (04/12/2026, confidence calibration v2)**: adjustment dataset enriched
  with 626 cases (39 dev + 587 Opus labels, 20 positives of which 18 enriched);
  test 61 and challenge 32 unchanged, disjoint, zero overlap. Combined FAIL
  verdict for v7-1 (test ECE 0.2565 / challenge 0.2546) and v7-3 (ECE 0.2331 /
  0.2605); kappa unchanged and good (0.570 / 0.619 for v7-1). The raw confidence
  AUC is 0.604 / 0.619; all populated bins remain overestimated. The only map that
  passes numerically is a constant without skill at the base rate (0.0798 /
  0.0998), explicitly non-eligible and reported only as a prevalence floor.
  `judge_calibration_v7.json` is a reproducibility record
  (`production_eligible = false`). Post-hoc calibration is closed negative.
- **Confidence calibration v1 (04/12/2026)**: monotone map fitted on dev only,
  without any new LLM call. v7-1: test ECE 0.1436 / challenge 0.1554; v7-3: test
  ECE 0.0959 / challenge 0.1491; kappa unchanged. The v7-3 arm passes the test at
  the point but fails the challenge; the test CI includes 0.10. Combined FAIL
  verdict. An exploratory leak (test/challenge values seen before the protocol
  freeze) is disclosed; the negative conclusion does not depend on this leak.
- **D-J30 (04/12/2026, advisory opinion applied to routing)**:
  `qa/routing.route` no longer returns `repair` on a critical/major judge defect;
  these defects produce `flagged` (score kept). Only blocking deterministic checks
  allow `repair`; a deterministic `warning` failure signals without repairing.
  `qa/routing.repair_targets` no longer accepts the judge's outcomes; without a
  deterministic target, the list is empty and the window is published `flagged`.
  The operational comparator of the judge audit follows the same rule. Thresholds,
  score, per-segment statuses, prompts, model, passes and second chance unchanged.
  Tests: `tests/unit/test_routing.py`,
  `tests/unit/test_repair_targets.py`,
  `tests/integration/test_translation_pipeline.py`,
  `tests/unit/test_audit_judge_metrics.py`.
- **D-J31 (05/12/2026, v8 experiment closed `run_invalide`)**: the preregistered
  v8 experiment (per-segment confidence redesign, v7 severity kept) was run on
  `deepseek/deepseek-v4.1-flash-1017` (backend `bk_f00815c91768`, `openrouter`),
  protocol `3ec03a0`, harness `scripts/audit/judge_v8.py` commit `c6c9667`.
  **Frozen verdict `run_invalide`**: the exclusion rule is triggered (test 12/61 =
  19,67 % of segments at 0/3, threshold 5 %) and the 3/3 test coverage is 34/61 =
  55,74 % (< 95 %). No `v8-B`, no second annotator, no promotion; the metrics are
  reported but not interpretable (invalid primary population). **Root cause**: the
  model only returned `segment_acceptance` for segments present in the source
  window and omitted segments present only in the candidate translation;
  `ParsedOutput.valid` being all-or-nothing, an omission invalidates the entire
  pass. 10/40 panel batches lost at least one pass, 5 batches all three; 25
  segments (12 test, 13 dev) are at 0/3. No transport/5xx/truncation failure; the
  23 errored payloads are invalid `segment_acceptance` after 2 attempts. This is a
  harness/frozen-payloads interaction, not a model/backend failure, not modified
  during the run. **Metrics (not interpretable)**: test n=34 3/3, major kappa
  undefined (0 Opus repair in the surviving population), ECE 0,401765 [0,253162,
  0,560588], BSS -0,580058 [-1,612730, -0,139131], AUC 0,656140; challenge n=32
  kappa 0,452055, ECE 0,310938, BSS -0,233684, AUC 0,710526; enriched ECE
  0,171738, BSS -0,067539; panel_dev ECE 0,214583. Predictions: P1 fails (test
  kappa undefined), P2 fails, P3 fails (BSS), P4/P6 pass, P5 fails
  test/dev/enriched. **Calls/cost**: 489/489 payloads, 519 HTTP attempts, 466 ok,
  23 error, 0 split, 0 not_run; 1,16308054 USD against cap 25, 80 % checkpoint
  not reached, `consecutive_failures` 0. **Execution environment note**: `tf-web`
  was recreated externally during the run with image
  `translation-factory:litellm-94cbaaf` on `2026-12-05T00:49:47Z`, at the
  operator's request, by another agent; the harness did not write to the
  production database. **Follow-up**: v8 is closed as an **invalid run, not as a
  scientific negative**; the protocol must not be replayed as is. Next step: a
  **v8.1** preregistration fixing the candidate-only segments / all-or-nothing
  validity interaction (payload construction and per-segment output completeness)
  and defining detection of this harness defect before any paid run; v8.1 is
  neither designed nor executed by this unit, pending operator approval. J9/R1
  remain open; thresholds, model and passes unchanged.
- **D-J32 (05/12/2026, v8.1 experiment closed `negatif_clair`)**: the
  preregistered v8.1 payload repair (17 candidate-only source lines on 11
  batches) was run on `deepseek/deepseek-v4.1-flash-1017` (backend
  `bk_f00815c91768`, `openrouter`), protocol `5f2bc5a`, harness `5eba140` (v8
  protocol `3ec03a0`, v8 harness `c6c9667` as provenance). **Deterministic
  repair** (`network_calls = 0`): 489 payloads in input, 33 modified, 456
  identical byte for byte, 11 batches, 17 source lines inserted (51 occurrences),
  hash `dcf52c42...` -> `e0e6d9ff...`; merge 33 discarded / 456 kept / 33 new /
  489, idempotent. **Coverage**: test 61/61 at 3/3, challenge 32/32 at 3/3,
  panel_dev 39/39, enriched 587/587; 0 excluded. **Frozen verdict
  `negatif_clair`**: test kappa 0,375427 (`>= 0,30`, passes), ECE 0,373934
  (`> 0,10`, fails), BSS -0,510058 (fails, CI [-1,158970, -0,166370]), AUC
  0,668132; challenge kappa 0,452055 (passes), ECE 0,310938 (fails), BSS
  -0,233684 (fails, CI [-1,192677, 0,217834]), AUC 0,710526. The ECE exceeds 0,20
  on both datasets. v7 reference on the same population and the same event: ECE
  0,358115 / 0,345313, AUC 0,604396 / 0,619433; v8.1 is more overestimated than
  v7 on test and has a negative BSS on both datasets. Predictions: P1 passes the
  kappa leg but the test 0,375 is 0,195 below v7-3 0,570 (outside +/-0,10),
  challenge replicates 0,452; P2 fails; P3 fails on the BSS despite the
  directional AUC (+0,064 / +0,092); P4/P6 pass; P5 fails test/dev/enriched,
  passes challenge. **No `v8-B`, no second annotator, no promotion**; J9/R1 remain
  open. **Calls/cost**: 33/33 payloads, 34 HTTP attempts, 33 ok, 0 error, 0 split,
  0,07148361 USD. The v8.1 protocol planned a cap of 5 USD / stop at 4 USD, but
  the harness used the v8 `CostGuard` (25 / 20 USD): harness discrepancy to fix
  before any future capped run, not a run failure. **Conclusion**: the v8/v8.1
  confidence elicitation path is closed negative and must not be replayed as is
  nor through cosmetic variants; next step = operator decision between (c)
  enriched dataset/gold with a second annotator and (e) advisory opinion as
  durable state, both leaving J9/R1 open. **Durable lesson**: the latent defect in
  the v7 panel payloads is repaired in the harness (candidate-only segments +
  union window) and affected the interpretation of v7 (no per-segment coverage
  rule); it is not a bug specific to v8. Artifacts on `ai` (path reference only,
  content not copied):
  `<remote-workspace>/wt-kilo-worktrees-chore-judge-v8-1-run-c40f-157b127b1b/artifacts/audit/2026-12-05-judge-v8.1-run`.
  Thresholds, model and passes unchanged; judge in advisory opinion only.
- **D-J33 (05/12/2026, advisory opinion as durable target state)**: operator
  decision. The judge is **durably advisory opinion only**, an assumed target
  state and not a temporary fallback. Production unchanged:
  `deepseek/deepseek-v4.1-flash-1017`, 3 passes by default (10 in reinforced),
  thresholds `kappa >= 0.30` / `ECE <= 0.10`; the verdicts signal and score
  (`flagged`) and **never** trigger automatic repair; only blocking deterministic
  checks repair (D-J27/D-J30). **Justification**: v8 closed `run_invalide` (D-J31,
  latent payload defect inherited from v7, not a scientific negative); v8.1
  closed `negatif_clair` (D-J32) with ECE 0,373934 test / 0,310938 challenge
  (> 0,10 and > 0,20), BSS -0,510058 / -0,233684 (< 0) despite kappa 0,375427 /
  0,452055 and AUC 0,668132 / 0,710526; v7 severity usable, confidence not
  calibrated, no autonomous gate justified; human / Opus review remains
  authoritative. **Closed avenues**: confidence elicitation v8/v8.1, model panel
  (deepseek/gemini/gpt/glm), passes ablations 1/3/10, calibration v1/v2, re-runs
  of the v7 rubric. **Status**: J9/R1 remain **OPEN but parked** (this decision
  does not close them); any future work on the judge requires a **new explicit
  operator decision** and a **new preregistered hypothesis**; do not replay
  v8/v8.1 nor their cosmetic variants. Reference D-J31/D-J32.
- **D-J34 (05/12/2026, effective reasoning resolved before the `spec`)**: pure
  function `resolve_effective_reasoning` (`src/factory/llm/roles.py`), applied
  **before** the computation of `.spec` (provenance and idempotency keys) in the
  configuration resolution, the dev override reconstruction and the impact
  preview. When a role carries a reasoning profile without an explicit bound:
  - `budget_tokens` profile without budget -> default = **20 %** of
    `min(published max_output_tokens, role max_token)`, bounded by the published
    `[min, max]` then brought back **strictly below** the cap (headroom); without
    a known cap or if the published minimum leaves no headroom, no invented
    default;
  - `effort` profile without effort -> **lowest published tier by rank** (the
    published order is not guaranteed), a tier other than `none` preferred;
  - `toggle`/unknown profile -> no default (on/off only);
  - `thinking: false` -> no lever (kill-switch, defensive cleanup);
  - an **explicit** user value is never overridden.
  Aligned planners: the judge reserve is exactly the effective budget
  (`JudgeBatchPlan.reasoning_reserve`) and the translator windowing deduces the
  reserve when a budget is set (an `effort` profile keeps the historical behavior
  without reserve). **Live radius of action on the current configuration: 0 role
  changed.** Tests: `tests/unit/test_effective_reasoning.py`,
  `test_config_store.py`, `test_judge_batching.py`, `test_translate_windowing.py`.
  Merged into `litellm` (`9aedb16`), **not deployed**.
- **D-J35 (05/12/2026, reasoning guard of the Models admin)**: single source
  `ReasoningCompatibility` (`roles.reasoning_compatibility`), shared by the save
  validation (`config_store._check_reasoning_choice`), the catalog and the web API
  (`reasoning_compatibility` exposed per model). Rules: `budget_tokens` ->
  **compatible**, hard bound; `effort` -> **indicative**, soft bound (the role
  remains usable); `toggle` -> compatible **except** if the provider refuses
  disabling (`mandatory` read as truth, `can_disable: false`, `disable: false`) ->
  incompatible `reasoning_mandatory`; absent or unknown profile -> incompatible
  `unknown`. The save of a role is **blocked** with a profile-aware message as soon
  as a reasoning is requested on a non-boundable model; an **imposed** reasoning is
  always blocked. `thinking: None` (provider inheritance) remains **allowed** on
  unknown profile - deliberate compatibility choice not to break existing
  assignments that activate nothing; the UI nevertheless badges the model. UI:
  "compatible"/"indicative"/"non compatible" badges, explanation, `cannot_disable`
  warning, disabled Save button. Tests: `tests/unit/test_roles.py`,
  `test_catalog.py`, `test_config_store.py`, `tests/web/test_llm_config.py`,
  `webui/tests/models-reasoning-guardrail.test.tsx`. Merged into `litellm`
  (`9aedb16`), **not deployed**.
- **D-J36 (05/12/2026, resilience to judge truncation)**: on
  `LlmTruncatedError`, the judge **no longer splits the batch by length**. It does
  **exactly one** replay with `thinking=False` (same request, identical schema),
  on a dedicated idempotency key derived for the fallback, with provenance
  `without_thinking`; this replay is **memoized** (`_known_truncation`): a resume
  neither replays nor rebills the nominal call nor the fallback. If the fallback
  fails, `JudgeUnavailableError` bounded (`truncated`, `schema` or `response`,
  never raw text). The **schema division** of divisible batches is kept
  (`LlmSchemaError`); a **singleton** that reproduces it becomes unavailable. The
  pipeline continues with `judge_result=None`, persists the translation, writes
  `score=None` (never a fabricated `1.0`) and a bounded marker
  `{"unavailable": "<reason>"}`; the UI displays `judge_unavailable` as a
  `warning`. `routing.is_better` **never** lets an unscored candidate replace a
  scored reference (second chance); a successful re-judge **replaces** the marker
  (the QA pair is replaced, never duplicated). The confirmation pass follows the
  same bounded fallback; on failure, the defect is **kept** (never blocking).
  **Transport/5xx/auth** failures **propagate** (`LlmTransportError` is not
  absorbed); only the judge's response degradations are converted into
  unavailability. Tests: `tests/unit/test_judge_batching.py`, `test_judge.py`,
  `test_routing.py`, `test_flag_reasons.py`, `tests/web/test_review.py`,
  `tests/integration/test_translation_pipeline.py`,
  `webui/tests/review-flag-reasons.test.tsx`. Merged into `litellm`
  (`9aedb16`), **not deployed**.
- **D-J37 (06/12/2026, judge hygiene and status)**: `QaIssue.is_defect` becomes a
  structural field of the v5 schema (property required by the strict decoder,
  default `true`); a legacy payload without the field counts as `true` and a
  `false` entry is removed at analysis. An **empty** pass (`confidence <= 0.0` and
  no real issue) is `unavailable="empty"`: no vote, no score, excluded from
  aggregation and disagreement; an all-empty batch raises
  `JudgeUnavailableError("empty")` and the pipeline persists `score=None` with the
  bounded marker. `derive_flag_severity` returns `blocking` only for a blocking
  deterministic check in failure; a judge flag alone (even `critical`), a warning,
  a low confidence or an unavailability remain `warning` - the judge remains
  advisory (D-J30). `flag_severity` is exposed by `list_segments` and
  `segment_view`, and the UI displays `blocking flag` / `warning flag`;
  `translations.status` remains binary. A `superseded` attempt is never current
  and provides no flag reason; a `stale` text remains visible with its status but
  without a current flag. No migration. Tests: `tests/unit/test_judge.py`,
  `test_flag_reasons.py`, `tests/web/test_review.py`,
  `tests/integration/test_translation_pipeline.py`,
  `webui/tests/review-flag-reasons.test.tsx`. Merged into `litellm` (`8cea1ad`),
  **not deployed**.

### 2.3 Open questions after D-J34 to D-J37

- **Deployment**: the four changes are not on `ai`; the container still runs
  `translation-factory:litellm-1f9265e`. The zero radius of action (0 role changed)
  is measured on the current configuration; to be reconfirmed after deployment and
  after any role edition.
- **Soft bounds**: `budget_tokens` is a requested reasoning cap, not a guarantee
  that the provider will not exceed it; `effort` is **indicative** and has no token
  amount. The 20 % fraction was not measured for quality, only chosen to leave
  most of the window to the response.
- **`thinking: None` on unknown profile**: deliberate compatibility policy; it may
  let an unbounded reasoning through on a model without metadata. Monitor
  manual/local models; the UI badges it.
- **Truncation**: a large batch that truncates is no longer split; it becomes
  unavailable if the `thinking=False` fallback fails. Measure the unavailability
  rate (`unavailable`) in production before considering a batch size adjustment.
- **Singleton in schema degradation**: becomes unavailable rather than blocked;
  that is the price of the advisory opinion. To be compared with the actual rate.
- **J9/R1**: remain open and parked by D-J33; D-J34 to D-J37 change neither the
  thresholds, nor the model, nor the passes, nor the advisory status.

## 3. What is excluded, with evidence

### 3.1 Arithmetic bug

Excluded. The external audit `eval-judge-audit-recompute` (03/12/2026, read-only,
no LLM) recomputed the 9 panel GPT values with a clean implementation: the values
agree to rounding (for example test major kappa -0.01105, test E.6 kappa
0.060635), with 0 arithmetic discrepancy. The deterministic injection without LLM
(16 cases) gives sensitivity and specificity 1.000, which validates the
measurement apparatus, not the semantic quality of the judge. The problem is in
the data, the labels and the judge's behavior, not in the computation.

### 3.2 Number of passes

Excluded as a fix. The 1 / 3 / 10 ablation (03/12/2026) shows no material kappa
gain (primary delta 1 -> 10 +0.023, CI [-0.013, 0.071]); 3 passes is the elbow; at
10 passes, 72.8 % of occurrences are duplicates and agreement with Kimi drops from
0.130 to 0.039. The v7 rubric confirms: 3 passes do not correct the ECE (0.260
against 0.317 on the panel, about 0.266 excluding the failed-window artifact) and
degrade the challenge kappa (0.452 against 0.619). The number of passes shifts the
operating point toward more severity, it does not improve agreement with the
reference.

### 3.3 Judge = translator (same model)

Excluded. The D-J23 diagnostic (glm-5.3-flash as judge, deliberate violation of
D-M9 in a database copy) gives test major kappa -0.059, accuracy 0.787, E.6 kappa
0.076, ECE 0.746, sensitivity 0.0 (0/11), acceptance 96.7 %. This is not a mapping
defect: it is a rare class plus a very lax judge. The same model beats no judge
from another family and must not be used in production.

### 3.4 Judge / translator prompt alignment

Excluded. D-J25: aligned-1 kappa 0.414 against baseline 0.474 (delta -0.060),
aligned-3 -0.023 against 0.366 (delta -0.389), ECE 0.234 / 0.277. The four
alignments tested (typography, full scene, severities, NOYAU) do not improve
agreement with Opus; they degrade it. The prompt consistency audit (03/12/2026) had
identified these asymmetries as plausible, but the controlled test excludes them
as a sufficient fix.

### 3.5 Post-hoc confidence calibration

Excluded. v1 (monotone map on dev) and v2 (dataset enriched with 626 cases) both
fail the combined test + challenge guard. v2: ECE 0.2565 / 0.2546 for v7-1 and
0.2331 / 0.2605 for v7-3, kappa unchanged. The raw confidence AUC is 0.604 /
0.619, so the discriminating signal is weak. The only map that passes numerically
is a constant without skill at the base rate (0.0798 / 0.0998), non-eligible. The
raw confidence is overestimated in all populated bins; a monotone transformation
cannot create the missing signal.

### 3.6 Stronger model (Kimi / Opus) as a direct fix

Excluded as drop-in. Kimi K3.1 Pro is an independent second rater, not a
production judge: at N = 60, major kappa 0.302 but ECE 0.405, hence non-eligible.
Opus 5.5 is the designated reference (D-J24), not a judge candidate; its extended
gold shows that the production judge falls to kappa 0.115 / ECE 0.319 at N = 100.
The deepseek / gemini / gpt / glm panel is closed: no tested model passes the
guard. A stronger model or one from another family is not enough without a
redesign of the severity definition and the confidence output.

### 3.7 Saturation as a single explanation

Excluded as a single explanation. The second rater Kimi (03/12/2026) shows that the
judge and Kimi agree on 56/60 major decisions, whereas each agrees with the proxy
only on 45/60. The per-window counts are uniform (5 repair / 10 flagged / 5
accepted), but Kimi also under-calls the proxy positives: saturation is therefore
not enough to explain the gap. The retained reading is a single outlier proxy
label, plus a severity/localization mapping component; neither saturation nor raw
capacity is sufficient.

### 3.8 What remains

- The **severity and the definition** of the judge defect: v7 corrects the
  severity inflation (major kappa 0.115 -> 0.469 on the panel, 0.168 -> 0.570 on
  the test, 0.518 -> 0.619 (v7-1) on the challenge) but leaves the ECE at
  0.26-0.36.
- The **quality of the reference and labels**: the sonnet-5.5 proxy is an outlier
  (kappa -0.080 against the extended Opus gold); Opus is an LLM, not a human; the
  panel has only 5 Opus repairs, the enriched dataset 18, and the primary random
  sample has no repair (0/98, 95 % CI 0.000-0.03772).
- The **confidence output**: it has no sufficient discriminating signal (AUC
  0.604 / 0.619) and remains overestimated in all populated bins.

## 4. Instructed avenues and decision

Avenues (a) and (b) were instructed by v8/v8.1 and close negative the per-segment
confidence elicitation. D-J33 decided (e): the advisory opinion is the durable
target state. Avenues (c) and (d) are deferred; no new judge experiment is engaged
without a new explicit operator decision.

**State after v8.1 (05/12/2026).** Avenue (a)/(b) was attempted by the v8
experiment (per-segment confidence, v7 severity kept), closed `run_invalide` for a
harness defect (segments present only in the candidate omitted, all-or-nothing
validity of the pass), then by the v8.1 payload repair on the 33 affected
payloads. **v8.1 is a clear negative**: population repaired at 100 %, negative BSS
on test and challenge, ECE > 0,20 on both datasets; the per-segment probability is
more overestimated than the v7 scalar on the test. The per-segment confidence
elicitation path is therefore **closed negative** and must not be replayed as is
nor through cosmetic variants. **D-J33 (05/12/2026) decided the operator decision:
(e) is the decision.** The advisory opinion is the durable target state, production
does not wait for an autonomous gate, human / Opus review remains authoritative and
J9/R1 remain open but parked. Avenues (a) to (d) are closed or deferred; none is on
the roadmap without a new explicit operator decision.

### (a) Redesign the confidence output (not a post-hoc map)

This is the avenue most directly supported by the v1/v2 failures. The current
confidence is a self-declared scalar, overestimated and weakly discriminating. A
redesign must change **the way the judge produces** confidence, not transform an
existing scalar after the fact: for example request an acceptance probability with
an anchored scale and examples, separate confidence from severity, or use an
ensemble / disagreement signal between passes. Any variant must be preregistered
and tested on the same case families, with a fit on dev only and an evaluation on
test and challenge.

### (b) Keep the v7 severity design and redesign the confidence

v7 is a positive proof for severity: inflation corrected, challenge major
precision 1.000 (v7-1), C008/C011/C029 degraded to minor, zero false positive on
the challenge major bar (v7-1). Its only blocking defect is the ECE. The most
economical avenue is therefore to keep the v7 severity rules and replace only the
confidence elicitation / calibration. Do not replay v7 as is: the experiment is
closed.

### (c) Enrich the positives or build a balanced human / Opus gold

The lack of positives is real: 5 Opus repairs in the panel, 18 in the enrichment,
0/98 in the primary random sample. A follow-up must increase the number of
positives, balance the classes and, if possible, add a second annotator for an
inter-annotator kappa. A human gold (or an Opus protocol with human adjudication of
a subset) would reduce the dependence on a single proxy. Caution: more data alone
does not correct the 0.60 AUC; enrichment must be combined with (a) or (b).

### (d) Other models / families, only after (a) and (b)

The deepseek / gemini / gpt / glm panel is closed and no model passes. Kimi and
Opus are not drop-ins. A new model is justified only after correcting the
definition and the confidence, with the same preregistered protocol and the same
guard. Do not register a model in production for a test.

### (e) Accept the advisory opinion

**Decision D-J33 (05/12/2026): durable target state, not a temporary fallback.**
This is the current production state (D-J27, D-J30). The judge is a useful triage:
7/7 severe positives real, 4/7 confirmed major/critical, but 3/7 over-repaired and
1/16 major/critical false negative in the controls. Accepting the advisory opinion
does not close J9/R1; it means that production does not wait for an autonomous gate
and that human / Opus review remains authoritative.

### 4.1 What counts as success

A success must be **preregistered before any call** and evaluated on **test +
challenge**, without leak or tuning on the test:

- kappa >= 0.30 **and** ECE <= 0.10 on the test **and** on the challenge;
- CI and reliability tables reported;
- verification of the prevalence floor (the constant map 0.0798 / 0.0998 must not
  be the only "pass");
- no change of verdict, threshold or model during evaluation;
- calibration artifact marked `production_eligible = true` only if both legs pass
  on both datasets;
- explicit operator approval before any promotion.

### 4.2 Necessary operator decisions

- Approve the preregistered protocol and the budget of the new experiment.
- Authorize the additional LLM calls (and, if (d), the use of a non-registered
  model, without registration in the production database).
- Decide whether a result passing both legs is promoted, or whether the advisory
  opinion remains the target state.
- If no avenue passes, formally record the advisory opinion as the durable state,
  without closing J9/R1.

## 5. Artifacts and reproduction

### 5.1 Local reports (`.kilo/reports/`)

These reports are the durable local trace. `.kilo` is local and gitignored; they
may not exist in a fresh clone.

- `eval-judge-rubric-v7.md`
- `eval-judge-opus-adjudication.md`
- `eval-judge-opus-enrichment.md`
- `eval-judge-opus-reference.md`
- `eval-judge-positive-enrichment-v2.md`
- `eval-judge-confidence-calibration.md`
- `eval-judge-confidence-calibration-v2.md`
- `eval-judge-production-positives.md`
- `eval-judge-passes-ablation.md`
- `eval-judge-prompt-alignment.md`
- `eval-judge-protocol-audit.md`
- `eval-judge-translator-prompt-consistency.md`
- `eval-judge-audit-recompute.md`
- `eval-judge-second-rater-kimi.md`
- `eval-judge-human-packet.md`
- `judge-same-model-diagnostic.md`
- `judge-requalification-gpt.md`
- `judge-requalification-gemini.md`
- `eval-translation-latency-growth.md` (proof of the production passes 3 / 10)
- `docs-judge-advisory-decision.md`
- `docs-judge-d-j24-update.md`
- `docs-judge-d-j26.md`
- `docs-judge-d-j28.md`
- `docs-judge-d-j29.md`
- `judge-v8-run.md`
- `judge-v8-results-docs.md`
- `judge-v8.1-run.md`
- `judge-v8.1-results-docs.md`
- `docs-judge-backlog-entry.md`
- `fix-judge-advisory-routing.md`
- `deploy-litellm-a4707c0.md`

### 5.2 Audit artifacts (gitignored, in the worktrees)

The paths are relative to the repository root. These directories are in
`artifacts/audit/` (gitignored) and live in the respective worktrees; they may not
exist in a fresh clone.

- `artifacts/audit/2026-12-04-rubric-v7/`: `prompt_v5.md`, `prompt_v7.md`,
  `prompt_diff.md`, `protocol.md`, `build_v7.py`, `run_v7.py`, `score_v7.py`,
  `payloads_panel.jsonl`, `payloads_challenge.jsonl`, `raw_panel_1.jsonl`,
  `raw_panel_3.jsonl`, `raw_challenge_1.jsonl`, `raw_challenge_3.jsonl`,
  `calls.json`, `cases_panel.csv`, `cases_challenge.csv`, `metrics.json`,
  `metrics.md`, `build_manifest.json`.
- `artifacts/audit/2026-12-03-opus-adjudication/`: `packet.md`, `protocol.md`,
  `responses.jsonl`, `score.json`, `summary.md`, `disagreements_summary.md`.
- `artifacts/audit/2026-12-04-opus-enrichment/`: `expanded-summary.md`,
  `expanded-metrics.json`, `expanded-cases.csv`, `responses.jsonl`,
  `heldout-answer-key.json`, `protocol.md`, `run_summary.json`.
- `artifacts/audit/2026-12-04-positive-enrichment-v2/`: `protocol.md`,
  `sample.json`, `judge_raw.jsonl`, `judge_verdicts.jsonl`, `blind_packet.json`,
  `answer_key.json`, `labels.jsonl`, `score.json`, `summary.md`, `manifest.json`,
  `extension2/`.
- `artifacts/audit/2026-12-04-confidence-calibration/`: `protocol.md`,
  `judge_calibration_v7.json`, `metrics.json`, `metrics.md`,
  `predictions_panel.csv`, `predictions_challenge.csv`, `calibrate_v7.py`,
  `verification.md`.
- `artifacts/audit/2026-12-04-confidence-calibration-v2/`: `protocol.md`,
  `labels_manifest.json`, `maps.json`, `judge_calibration_v7.json`,
  `metrics.json`, `metrics.md`, `predictions_fit.csv`,
  `predictions_panel.csv`, `predictions_challenge.csv`,
  `calibrate_v7_enriched.py`, `verification.md`.
- `artifacts/audit/2026-12-04-production-positives/`: `protocol.md`,
  `blind_packet.json`, `answer_key.json`, `score.json`, `summary.md`,
  `provenance.md`, `responses.jsonl`.
- `artifacts/audit/2026-12-03-judge-passes/`: `protocol.md`, `sample.jsonl`,
  `payloads_arms.jsonl`, `raw_arm1.jsonl`, `raw_arm3.jsonl`,
  `raw_arm10.jsonl`, `calls.json`, `summary.json`, `summary.md`,
  `input-kimi/`.
- `artifacts/audit/2026-12-03-prompt-consistency/`: `protocol.md`,
  `case-*-translation.json`, `case-*-judge.json`, `kimi-*.json`,
  `kimi_summary.json`, `replay_summary.json`, `report.md`.
- `artifacts/audit/2026-12-03-judge-protocol/`: `evidence.md`.
- `artifacts/audit/2026-12-04-prompt-alignment/`: `protocol.md`,
  `prompt_v5.md`, `prompt_v6_experimental.md`, `prompt_diff.md`,
  `payloads_aligned.jsonl`, `raw_aligned_1.jsonl`, `raw_aligned_3.jsonl`,
  `metrics.json`, `summary.md`.
- `artifacts/audit/2026-12-04-opus-reference/`: `metrics.json`, `summary.md`,
  `cases.csv`, `inputs.json`.
- `artifacts/audit/2026-12-04-judge-v8/`: `manifest.json`, `metrics.json`,
  `metrics.md`, `raw.jsonl`, `payloads.jsonl`, `prompt_v8.md`, `dry_run.json`,
  `backend.json`, `run.log`. Lives in the worktree
  `wt-kilo-worktrees-chore-judge-v8-run-606759-61ffc09808` on `ai`
  (`<remote-workspace>/wt-kilo-worktrees-chore-judge-v8-run-606759-61ffc09808/artifacts/audit/2026-12-04-judge-v8`);
  contains story text, never commit. Environment note: the `tf-web` container was
  recreated externally during this run with image
  `translation-factory:litellm-94cbaaf` on `2026-12-05T00:49:47Z` (operator
  request, another agent); the harness did not write the production database.
- `artifacts/audit/2026-12-05-judge-v8.1-run/`: `repair/` (manifest, report,
  `payloads_repair.jsonl`), `repair/run/` (33 payloads, log, `run.log`),
  `raw_merged.jsonl`, `metrics.json`, `metrics.md`, `manifest.json` of the score.
  Lives in the worktree `wt-kilo-worktrees-chore-judge-v8-1-run-c40f-157b127b1b`
  on `ai`
  (`<remote-workspace>/wt-kilo-worktrees-chore-judge-v8-1-run-c40f-157b127b1b/artifacts/audit/2026-12-05-judge-v8.1-run`);
  contains story text, never commit. The v8 and v7 entries are read as reference,
  not modified.

### 5.3 Key scripts

In the repository (`scripts/audit/`):

- `judge_passes_ablation.py`
- `judge_second_rater.py`
- `opus_adjudication.py`
- `opus_enrichment.py`
- `opus_reference_metrics.py`
- `positive_enrichment_v2.py`
- `production_positives.py`
- `judge_v8.py`
- `latency_growth.py`

The v7 rubric scripts (`build_v7.py`, `run_v7.py`, `score_v7.py`,
`prepare_key_v7.py`, `run_remote_v7.sh`) and the calibration scripts
(`calibrate_v7.py`, `calibrate_v7_enriched.py`) live only in their gitignored
artifact directories, not in `scripts/audit/`.

### 5.4 Clean audit exception

The campaigns did not follow the production path:

- Kimi K3.1 Pro was never registered in the database; it was called on a throwaway
  path.
- Opus 5.5 was called via OpenRouter (Google provider for the successful calls),
  never registered as a production role.
- The production databases were copied read-only (throwaway SQLite copy,
  `mode=ro`, `PRAGMA query_only=ON`); the live path is refused by the scripts.
- No row was written in the production tables, and no audit call appears in the
  production `llm_calls`.
- No secret and no raw story text was committed; the temporary keys were in mode
  0600 and deleted after use.

### 5.5 Budgets (audit only)

| Campaign | Spent USD | Cap USD |
|---|---:|---:|
| Kimi second rater | 0.54948057 | 20 |
| Opus adjudication N = 60 | 0.706964 | 30 |
| Opus enrichment N = 100 | 0.350456 | 20 |
| Production positives | 0.413704 | 20 |
| Passes ablation | 0.3815 (total capture 0.7860; worst case 1.9782) | 25 |
| v7 rubric | 0.91677705 | 25 |
| Positive enrichment v2 | 8.0960749 (judge 0.7918389 + Opus 2.909248 + extension2 4.394988) | 30 (judge sub-cap 20) |
| v8 experiment | 1.16308054 | 25 |
| v8.1 experiment (repair) | 0.07148361 | 25 (v8 guard; protocol cap 5 not applied) |

Other audit expenses, for the record: D-J19 0.2345 USD (cap 5), D-J20 5.7367 USD
(cap 8), D-J21 1.3551 USD (cap 8), D-J23 0.0914 USD (cap 8), prompt consistency
0.61202394 USD (cap 10), prompt alignment 0.4061 USD (cap 25). The v1/v2
calibrations made no LLM call.

None of these campaigns engaged production spending beyond these audit caps. The
caps are audit caps, not production budgets.

### 5.6 Reproduction

- The experiment branches exist in the repository (`eval/judge-*`, `docs/judge-*`);
  the artifact commits are often empty markers with the trailer `Assisted-by:
  Kilo`, the artifacts themselves being gitignored.
- The audit scripts run on `ai`, in a workspace synchronized by
  `.kilo/scripts/ai-sync.sh`; do not run them locally.
- The v5/v7 prompts and the payloads are frozen in the artifacts; do not replay a
  closed experiment to "reproduce" a figure without new authorization.
- The `.kilo/reports/` reports give the hashes, the call counts, the caps and the
  exact paths; they are the reproduction reference.

## 6. Constraints and pitfalls for the next agent

- **Do not rerun the closed experiments**: D-J19 to D-J33, deepseek/gemini/gpt
  panel, glm diagnostic, 1/3/10 ablation, prompt alignment, calibration v1/v2, v7
  rubric, v8 experiment, v8.1 experiment. D-J34 to D-J37 are code changes, not
  experiments to replay. New work must be a new hypothesis, preregistered, and is
  engaged only after a new explicit operator decision (D-J33).
- **Do not change production**: no prompt, threshold, pass, model, role, routing,
  UI, migration or production configuration. The judge remains
  `deepseek/deepseek-v4.1-flash-1017`, 3 / 10 passes, advisory opinion.
- **Do not write in the production tables**: `llm_calls`, `qa_results`,
  `translations`, `works`, `jobs`, `runs`, `settings` and judge tables. Use
  read-only copies.
- **Do not register a model**: no audit model (Kimi, Opus, other) must be
  registered in the production database.
- **No secrets and no raw story text in the commits**: no key, no `Bearer`, no
  novel quotation. The artifacts that contain text remain gitignored.
- **All LLM calls on `ai`**: never locally. The costly tests, lint, mypy, builds
  and containers go through `ai`.
- **Local LF script + `scp` + a single SSH call**: for any non-trivial remote
  command, write a local script in LF (`set -euo pipefail`), copy it, then run it
  in a single simple SSH command. Do not nest complex quotes in SSH.
- **Remote tests**: via `ai-sync.sh` then the usual remote test command
  (`remote-tf-tests`). Do not run heavy pytest/ruff/mypy locally.
- **CRLF**: `git diff --check` may report CRLF noise. Do not normalize the whole
  file to silence the tool; fix only the real added lines.
- **SQLite dev**: the SQLite path uses `create_all` + `SQLITE_COLUMN_PATCHES`
  (`src/factory/db/engine.py`), without an `alembic_version` table. Do not add an
  Alembic stamp nor assume an Alembic migration on this instance.
- **Second chance**: mechanism distinct from the judge, gate
  `second_chance_enabled` closed by default. Do not confuse it with the judge
  repair; D-J30 did not modify it.
- **Advisory judge by code**: `src/factory/qa/routing.py` no longer returns
  `repair` on a judge defect; only blocking deterministic checks repair. Do not
  "fix" this behavior without an operator decision.
- **Effective reasoning (D-J34)**: the resolver only fills the **absent** bounds;
  never override an explicit value, do not bypass it to "force" a budget. It is
  applied before the `spec`: changing this point would change the idempotency keys.
- **Soft bounds (D-J34/D-J35)**: `effort` is **indicative**, not a token bound;
  `budget_tokens` is a requested amount, not an execution guarantee. Do not present
  one as the other.
- **`thinking: None` on unknown profile (D-J35)**: inheritance allowed by
  compatibility choice; the UI badges it. Do not turn it into a block without an
  operator decision.
- **Judge truncation (D-J36)**: do not restore batch division by length; the single
  bounded fallback `thinking=False` + unavailability is the policy. Do not absorb
  transport/5xx/auth failures: they must propagate.
- **Judge hygiene/status (D-J37)**: `is_defect` is structural and a `false` entry
  is removed; an empty pass (0.0, zero issue) is `unavailable="empty"` (no vote nor
  score); `blocking` remains reserved for blocking deterministic checks in failure;
  `superseded` is never current and a visible `stale` carries no current flag. Do
  not re-fabricate a score on an empty pass.
- **Do not touch the existing notes**: D-J19 to D-J37, the XLSum/Gutenberg notes
  and the calibration notes of `docs/plan.md` and `docs/CHECKLIST.md` remain
  intact. This handover summarizes them, it does not replace them.
- **Do not close J9/R1**: no experiment in this handover closes them; D-J33 leaves
  them open but parked.
- **No merge, no branch change, no write contact with `litellm`, `master` or
  another worktree** during an audit unit.

## 7. Startup for the next agent

1. Read `AGENTS.md` (invariants, roles, stack, conventions).
2. Read `docs/plan.md`, section 4.5 (decisions D-J19 to D-J33; pointer B-4 for the
   D-J36 truncation), then this handover for D-J34 to D-J37.
3. Read `docs/CHECKLIST.md`, section 10, judge backlog (status OPEN but parked by
   D-J33).
4. Read this handover in full, then the reports of the relevant units in
   `.kilo/reports/`.
5. Do not start a new judge experiment: (e) is the decision (durable advisory
   opinion) and avenues (a) to (d) are closed or deferred. A new experiment first
   requires a new explicit operator decision.
6. If and only if such a decision is taken, preregister the protocol before any
   call: hypothesis, model/prompt, adjustment dataset, test, challenge, metrics,
   guard, stopping rules, budget.
7. Verify that the protocol does not reuse the test to choose a method, a bin, a
   threshold or a prompt.
8. Have the budget and, if necessary, the use of a non-registered model validated
   by the operator.
9. Run on `ai` via `ai-sync.sh` and an LF script + `scp` + a single SSH.
10. Report the results with CI, reliability tables, prevalence floor and an
    explicit verdict on both legs.
11. Do not promote, do not change production, do not close J9/R1 without an
    explicit operator decision.

Do not restart from the panel. The panel is closed. v8.1 was run and closed
`negatif_clair`; do not replay per-segment confidence elicitation. D-J33 decided
(e): the advisory opinion is the durable target state, production does not wait for
an autonomous gate, and J9/R1 remain open but parked. No new judge experiment is
engaged without a new explicit operator decision, and no production change is
authorized without explicit approval.

## 8. Final status of this handover

- J9/R1: open, parked by D-J33.
- Decision D-J33: the advisory opinion is the **durable target state** (not a
  temporary fallback); production unchanged; no automatic repair on the judge's
  verdict; only blocking deterministic checks repair.
- D-J34: effective reasoning resolved before the `spec` (default budget/effort,
  explicit values preserved, 0 role changed on the current configuration); judge
  and translator planners aligned.
- D-J35: profile-aware guard of the Models admin (badge, save blocked on
  non-boundable model, imposed reasoning always blocked, `thinking: None` allowed
  on unknown profile by compatibility choice).
- D-J36: judge truncation -> a single memoized `thinking=False` fallback, then
  bounded unavailability (`score=None`, `unavailable` marker, UI warning); no more
  batch division by length, schema division kept; an unscored candidate never
  replaces a scored reference; a successful re-judge replaces the marker; transport
  failures propagate.
- D-J37: judge hygiene/status (`is_defect` structural, `false` removed, empty pass
  = unavailable `empty` without vote nor score, `blocking` reserved for blocking
  deterministic checks in failure, `superseded` never current, `stale` visible
  without current flag, `flag_severity` on both readings); no migration.
- **Deployment**: D-J34 to D-J37 are merged into `litellm` at HEAD `8cea1ad` but
  **not deployed**; `tf-web` still runs `translation-factory:litellm-1f9265e`. No
  migration nor production configuration modified.
- v8 experiment: closed `run_invalide` (harness defect, not a scientific negative);
  protocol not replayable as is.
- v8.1 experiment: closed `negatif_clair` (BSS < 0 on test and challenge, ECE >
  0,20); the per-segment confidence elicitation path is closed negative and must
  not be replayed. Closed avenues: confidence elicitation v8/v8.1, model panel,
  passes ablations, calibration v1/v2, re-runs of the v7 rubric.
- No new judge experiment on the roadmap without a new explicit operator decision
  and a new preregistered hypothesis.
- Production judge: unchanged, advisory opinion only.
- Thresholds: unchanged (`kappa >= 0.30`, `ECE <= 0.10`).
- Passes: unchanged (3 by default, 10 in reinforced).
- Model: unchanged (`deepseek/deepseek-v4.1-flash-1017`).
- No merge, no branch change, no write contact with `litellm`, `master` or another
  worktree.