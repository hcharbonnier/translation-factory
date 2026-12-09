# Preregistration - judge v8: confidence redesign, v7 severity preserved

- Unit: `judge-preregister-v8`
- Branch: `docs/judge-preregister-v8`
- Freeze date: 2026-12-04, before the first LLM call of the v8 experiment.
  The exact freeze time is that of the preregistration commit; this commit
  is recorded in the execution manifest before any call.
- Status: experimental protocol only. No production change,
  no registered model, no LLM call in this unit. The production judge
  remains `deepseek/deepseek-v4.1-flash-1017`, advisory only
  (D-J27, D-J30). J9/R1 remain open.

## 0. Scope and reading rule

This document freezes the protocol of the next judge experiment before any
LLM call. It combines the three paths retained by the operator:

- (a) redesign the **confidence output** (not a post-hoc map);
- (b) keep the **v7 severity rules** as they are;
- (c) use a **dataset enriched with positives** and an ensemble signal across
  passes.

The v8 experiment is not a re-run of D-J28 (v7 rubric), nor of D-J29
(post-hoc calibration), nor of the 1/3/10-pass ablation, nor of the prompt
alignment, nor of the model panel. The results of these experiments are frozen
inputs, not hypotheses to replay. What is taken from v7 is a fixed
component: the text of the severity and localization rules, and the
"Confidence" v7 section kept identically for the P5 comparison
(section 2.2). The per-segment acceptance field is new.

The protocol is written after reading the v7 results and the v2
calibration, and before any v8 call. It chooses no setting on the test or
challenge cases: the design follows from the documented failure mechanism
(measured event different from the requested event, global confidence per batch, no
per-segment resolution), not from an inspection of the cases.

## 1. Question and hypothesis

### 1.1 Question

The v7 confidence is a self-declared scalar, global to the batch, defined as
P(correct verdict). The ECE is measured against another event:
P(Opus accepts the segment). The post-hoc calibration of this scalar failed
(D-J29: ECE test 0,2565 / challenge 0,2546; AUC 0,604 / 0,619 for the
v7-1 arm; populated bins all overestimated). The v8 question is:

> Does a redesign of the **elicitation** of confidence - per-segment acceptance
> probability, aligned with the measured event, anchored and aggregated over three
> passes - reach the capability guard on the test and the challenge, without a
> post-hoc map and without changing the v7 severity verdicts?

### 1.2 Hypothesis

The v7 ECE failure comes from four mechanisms, all corrected by v8:

- **H1 - wrong event.** v7 asks P(correct verdict); the metric
  asks P(segment accepted). A judge can be sure of its verdict and badly
  estimate acceptance. v8 asks directly P(accepted).
- **H2 - no resolution.** v7 produces a confidence per batch, broadcast to
  all segments of the batch. Two segments of different quality receive the
  same probability. v8 asks for a probability per segment.
- **H3 - anchoring too coarse.** The v7 confidence scale has four bands
  (>= 0,9; 0,7-0,9; 0,5-0,7; < 0,5) without acceptance examples. For the
  new acceptance field, v8 uses an 11-point scale, anchored on
  acceptance, with frozen examples.
- **H4 - single-pass noise.** A single pass is noisy; the median of
  three passes reduces the variance, and the inter-pass spread identifies the
  segments where the probability is unreliable.

The prediction evaluated is the conjunction H1+H2+H3+H4, judged by the descriptive
decision rule of section 5.2 (not by a hypothesis test). The mechanism
diagnostics (section 5.3) say which component carries the
result.

### 1.3 Falsifiable predictions

Predictions P1 to P6 are fixed before the call. The capability guard is
formed by the kappa leg (P1, threshold `kappa >= 0,30`), P2 (ECE) and the
BSS part of P3. The rest of P3 (AUC) and P4 to P6 are mechanism predictions:
they weaken the causal claim if they fail, without changing
the guard on their own.

- **P1 - severity replication.** The v7 rules being unchanged and v8
  aggregating three passes, the replication comparator is the v7-3 arm
  (three passes): major kappa test 0,570 and challenge 0,452. The kappa
  leg of the guard is `kappa >= 0,30` on both sets. The gap to v7-3
  (+/-0,10) is a replication diagnostic, not a condition of the guard:
  a v8 kappa at 0,31 passes the guard but signals a detection drift. A
  kappa < 0,30 is a replication failure. The v7-1 kappa (0,570 test / 0,619
  challenge) is reported as a reference of the best arm, without serving as a
  replication target.
- **P2 - calibration.** ECE acceptance <= 0,10 on the test **and** on the
  challenge.
- **P3 - signal.** BSS > 0 on both sets, with the interval
  rule of section 5.2 for the test; AUC of `p_med` for acceptance > v7 AUC
  + 0,05 on both (v7: 0,604 test / 0,619 challenge, v7-1 arm). The
  AUC threshold is a **directional expectation**, not a statistical test:
  with n = 61 and n = 32, the experiment does not have the power to settle a
  gap of 0,05; the AUC is reported with its CI, without a decision.
- **P4 - resolution.** At least 80% of batches of size >= 2 have a strictly
  positive intra-batch standard deviation of `p_med`. A batch of a single
  segment is excluded from the computation and counted separately.
- **P5 - event alignment.** On both sets, the ECE of per-segment
  `p_med` is lower than the ECE of `confidence` (the kept v7
  scalar, broadcast per batch) measured against the same acceptance event.
- **P6 - consistency.** At most 20% of the segments carrying a
  `critical`/`major` issue have `p_med` > 0,5, and at most 20% of the segments carrying
  a `minor` issue have `p_med` > 0,8.

### 1.4 What refutes the hypothesis

- ECE > 0,10 on the test or the challenge: the primary guard fails. If the
  result remains in the inconclusion zone (section 2.6), `v8-B` settles it;
  if `v8-B` fails or if the ECE exceeds 0,20 on a set, the elicitation
  redesign is not enough, no post-hoc map is applied, and path
  (e) (durable advisory) is recommended to the operator, without closing
  J9/R1.
- BSS <= 0, or lower bound of the 95% CI of the BSS <= 0 on the test: the
  probability has no signal beyond the base rate; the guard fails even
  if the ECE passed numerically. This is the anti-floor safeguard required by
  handover 4.1 (the constant map 0,0798 / 0,0998 must not be the only
  "pass"), and made operational here by the BSS.
- Kappa < 0,30 on the test or the challenge: the severity rules were not
  replicated; negative result, no secondary variant.
- P4, P5 or P6 failing: the calibration result is reported, but the
  mechanism claim (resolution, alignment, consistency) is withdrawn.
  A failure of the AUC part of P3 withdraws the strong-signal claim, without
  changing the guard.

## 2. Design of judge v8

### 2.1 What does not change

The text of the following sections of the v7 prompt is taken **identically**:

- the six MQM axes (`accuracy`, `terminology`, `fluency`, `style`,
  `locale_convention`, `audience`);
- the mutually exclusive severity tests (critical = Test C, major =
  Test M, minor = Test m, cosmetic never alone) and the non-inflation
  rules;
- the category decision tree and the priority in case of a tie;
- a single issue per segment;
- mandatory localization (exact `segment_id`, exact `quote`, no
  invented defect);
- the typography rule before/after post-processing;
- the BIBLE CORE and the entities present;
- the "do not flag" list.

No axis, no category, no severity, no localization rule
is modified. The major kappa is therefore a replication, not a new
measurement of the grid.

### 2.2 What changes: the confidence output

The v8 prompt **keeps** the v7 "Confidence" section word for word: the field
`confidence` keeps exactly the v7 definition, P(global correct verdict), and
the same v7 anchored scale (>= 0.9; 0.7-0.9; 0.5-0.7; < 0.5; decimal
separator at the point, as in the v7 prompt; the prose of this document uses the
French comma by convention, without changing the values). It is this unchanged field
that serves as the comparator for P5; it does not enter the guard.

The v8 prompt **adds** a "Per-segment acceptance" section and a mandatory
output field per segment. The experimental output is:

```
{
  "issues": [ ... identical to v7 ... ],
  "confidence": 0.0,
  "segment_acceptance": [
    {"segment_id": "S0001", "accept_probability": 0.0}
  ],
  "notes": "..."
}
```

- `confidence` is the unchanged v7 field (v7 definition and scale). It does not
  enter the guard and serves only for the P5 comparison.
- `segment_acceptance` is the added field, with **exactly one entry per
  segment of the window**, without duplicate, without unknown ID, without omission. A
  missing entry in a pass is never imputed: it reduces the
  coverage of that segment (section 2.5). A segment with no entry at all over
  the three passes is excluded from the ECE and counted in the exclusion rate.
- `accept_probability` is in [0, 1] and represents the event of section
  2.3.

The experimental schema lives in the audit harness (artifact
directory ignored by git). The production schema `JudgeResult` is not modified and
`prompts/` is not touched.

### 2.3 Definition of the target event (identical to the label, by construction)

`accept_probability` is the probability that the segment is **accepted in the sense
of the label**, that is, that its Opus class is `accepted` (`opus_class ==
"accepted"`, no `repair`). The criterion is not "an expert reviewer
would accept in general": it is operationally "an expert reviewer would not
judge the segment defective enough to **repair** it". A `flagged`
segment (defect flagged without repair) is therefore **not** accepted for this
event, exactly as in the label.

The v8 prompt states this criterion in its "Per-segment acceptance" section, in
operational terms, not in vague terms:

- the question asked is: "if this segment were submitted to an independent expert
  reviewer (the same reference as the Opus label), would the segment be
  `accepted` rather than `flagged` or `repair`?";
- `accepted` = the reviewer would have nothing to repair; a simple non-blocking
  observation is not enough to make a `repair`, but a flagged defect
  (`flagged`) is not `accepted`;
- the answer is a probability that the reviewer's class is `accepted`.

The measured event and the requested event are therefore **the same by
construction**, not by expectation: the prompt names the `accepted` class of the
reference reviewer, and the metric computes `y = 1` on
`opus_class == "accepted"`. The text keeps the mention that the reviewer is
a **second opinion** (Opus is not a human gold), without changing the criterion: the
criterion is that of the label, the limitation bears on the authority of the label, not on its
definition.

The prompt states explicitly that:

- a segment with a `critical` or `major` issue must have a low probability
  (typically <= 0,2);
- a segment with a `minor` issue must have an intermediate probability
  (typically <= 0,6);
- a segment without an issue must have a high probability (typically
  >= 0,6), without being forced to 1,0;
- the probability is not the confidence in the severity: it is the
  acceptance probability in the sense of the label.

These ranges are consistency indications, not hard constraints:
consistency is measured (P6), not imposed by the harness.

### 2.4 Anchored scale

The scale is 11-point: 0,0; 0,1; ...; 1,0. Seven fixed textual anchors
are given in the prompt; the intermediate points are estimated by
the model from these anchors, without their own definition:

- 1,0: faithful, fluent segment, without localizable defect; no doubt.
- 0,9: correct meaning and form; at most one equivalent stylistic
  variation, not flaggable.
- 0,7: correct meaning; awkwardness or local register choice, without loss of
  meaning.
- 0,5: real uncertainty; a reviewer could flag a minor defect
  or accept it.
- 0,3: probable defect that changes the meaning locally, or partial
  omission.
- 0,1: probable major/critical defect; the segment would
  presumably not be accepted.
- 0,0: obvious mistranslation or invented information.

The anchors are generic (no test case, no story text) and
are frozen in the prompt before the call.

Bin convention, fixed before the call and identical to section 5.1: 10 bins
of width 0,1 over [0, 1], interval **closed on the left, open on the right**
(`[0.0,0.1)`, `[0.1,0.2)`, ..., `[0.8,0.9)`), except the last bin which is
**closed on the right** (`[0.9,1.0]`). So 0.0 goes into bin 1, 0.1 into bin
2, 0.9 into bin 10 and 1.0 into bin 10. A predictor exactly on a
boundary always goes into the upper bin, never into both; no segment
is counted twice.

### 2.5 Multi-pass aggregation and 3/3 primary analysis

Each segment is judged three times (three independent passes, distinct
seeds as in production). For each segment:

- `p_med` = median of the three `accept_probability`; it is the primary
  predictor, **defined on the three passes**;
- `p_min`, `p_max`, `p_range = p_max - p_min`: computed **only** when
  the three passes are present; for a segment with k < 3, they are marked
  `not computed` (never imputed, never computed on a subset);
- `p_mean` (diagnostic, over the available passes).

The primary predictor is `p_med` at **3/3 coverage**, without transformation,
without map, without threshold. The `p_range` disagreement does not enter the
primary predictor; it serves the M4 diagnostic and the secondary variant (which uses
the unanimity of the three passes at threshold 0,5, not `p_range`).

#### 2.5.1 Primary analysis population and sensitivity

The population of the **primary** analysis is the set of segments whose
**three passes** completed (3/3 coverage). All the guard metrics
(kappa, ECE, BSS and their CIs) are computed on this 3/3 population, for the
test and the challenge separately. This choice avoids mixing predictors of unequal
variance (medians at k = 1, 2, 3) and avoids a pass loss correlated with
difficulty silently biasing the ECE, the BSS or the kappa.

Coverage rule, fixed before the call:

- if the 3/3 coverage is **>= 0,95** on the test **and** on the challenge, the
  primary is evaluated on the 3/3 population;
- if the 3/3 coverage is **< 0,95** on the test **or** on the challenge, the
  primary result is declared **inconclusive** (section 2.6): the run does not
  silently switch to another population. The sensitivity result (>= 1
  pass) is reported separately, and the operator decides;
- the 0,95 threshold bears on the fraction of segments at 3/3, not on the number
  of calls; it is reported with the exact denominator.

The total exclusion rate (segments at 0/3) is reported; beyond 5% on
an evaluation set, the run is invalid (stopping rule, section 6).

#### 2.5.2 Sensitivity analysis (>= 1 pass, not primary)

A sensitivity analysis is **always** reported, separately and
labeled as such: `p_med` over the available passes as soon as at least
one remains (1/3 or 2/3 coverage included), over all the covered segments.
It serves to measure the effect of pass loss, not to decide the guard. It
can neither save an inconclusive primary nor replace it: if the primary is
inconclusive for insufficient coverage, the sensitivity analysis is
reported but the verdict remains inconclusive.

This choice is explicit: the single pass is the most solid v7 arm
(D-J28), so the sensitivity to one pass remains informative; but mechanically
excluding a segment as soon as a pass is missing would turn a known transport
failure (two passes lost on a v7 window) into automatic invalidation of the run.
Transport tolerance is therefore a **sensitivity rule**, not the primary rule:
the primary requires 3/3, and the sensitivity documents what pass loss would
change.

### 2.6 Secondary variant and classification of the result

A single secondary variant is allowed, `v8-B`. The classification rule of the
primary result is fixed before any call. A coverage precondition applies first:

- **Coverage precondition**: if the 3/3 coverage is < 0,95 on the test or
  on the challenge (section 2.5.1), the result is **inconclusive of
  coverage**. No variant is executed (`v8-B` does not restore lost
  passes); the sensitivity analysis and the exact coverage are
  reported, and the operator decides.

If the coverage precondition is satisfied, the primary result falls into
exactly one of the following three cases, which partition the space of
results:

- **Success**: the guard of section 5.2 passes (three conditions on the test
  and the challenge, with its interval rule). No variant is
  executed; the result can be promoted after operator approval
  (section 6).
- **Inconclusive of calibration**: the kappa leg (>= 0,30 on both) and the
  BSS leg (BSS > 0 on both, with the interval rule of section
  5.2) are secured, but the ECE is > 0,10 on at least one set and
  <= 0,20 on both. `v8-B` is executed once.
- **Clear negative**: everything else. In particular kappa < 0,30 on a
  set; BSS <= 0, or lower bound of the CI of the BSS <= 0 on the test;
  ECE > 0,20 on a set. No variant is executed.

An executed and successful `v8-B` does not turn an inconclusive primary into an automatic
success: it produces a secondary result that is reported and
submitted to the operator, with its coverage. An executed and failed `v8-B` is a
final negative.

`v8-B` is a selective calibration, not a probability map:

- for each segment, each pass is converted into a binary acceptance class
  with the fixed threshold 0,5 (`p >= 0,5` = accepted, otherwise not);
- the segments where the three passes are **unanimous** on this
  class are retained;
- the ECE, the BSS and the kappa are computed on the retained set, with the same
  definitions and the same bins as the primary guard;
- `v8-B` is eligible only if the coverage (retained / 3/3 analysis
  population) is >= 0,70 on the test and the challenge, if the kappa on the retained
  set remains >= 0,30, if the ECE on the retained set is <= 0,10 on both
  sets, and if the BSS on the retained set is > 0 on both;
  otherwise the insufficient coverage or the failure is reported and the result
  secondary is negative.

`v8-B` tests whether the inter-pass disagreement identifies the badly calibrated
cases. It transforms no probability and cannot fabricate an absent signal:
it is executed only if the primary has already shown a positive BSS and an ECE
at most at 0,20. `v8-B` is computed on the same 3/3 analysis population as the
primary (section 2.5.1), retaining only the segments where the three passes
are unanimous at threshold 0,5; the coverage of `v8-B` (retained / 3/3
population) is measured and must remain >= 0,70 as indicated above.

## 3. Prompt, model and call parameters

- Model: `deepseek/deepseek-v4.1-flash-1017`, provider `openrouter`,
  same backend as the production judge. No model change, no
  registration in the production database.
- Prompt: `v8-experimental`, derived from `prompt_v7.md` (sha256
  `90196345c1fc5b2f75446985a65ab878590a0b845cfdb42e516ddaec18520999`), which
  keeps the v7 "Confidence" section identically and adds the section
  "Per-segment acceptance" and the `segment_acceptance` field (section 2.2). The
  file lives in the artifact directory ignored by git; `prompts/` is not
  modified.
- The hash of the v8 prompt and the hash of the payloads are frozen in the execution
  manifest before the first call. The prompt hash enters the key
  of idempotency of each call, as in production.
- Parameters: `temperature=0.0`, `max_tokens=65536` (identical to v7 and to
  the v2 enrichment, to avoid introducing a truncation confound),
  `output:json_schema` strict, 3 passes, concurrency <= 5, timeout 1800 s,
  audit seed 20261203 logged but not transmitted to the provider (same
  convention as v7). At most 2 attempts per call on transport
  error/5xx or invalid output; no prompt change between the
  attempts.
- Truncation or invalid schema: the batch is divided by two and replayed, as
  in production; a batch reduced to one segment that still fails raises a
  real error, never hidden. A pass lost for a segment is handled
  in section 2.5.1 (primary 3/3 population, 0,95 coverage threshold) and in
  section 2.5.2 (sensitivity); the exclusion rate (0/3) is reported per
  set.
- Batches: rebuilt with the same deterministic rule as v7 (panel: 40 batches;
  challenge: 16 batches of 1 to 4 cases; enriched: 107 batches). The exact
  composition is frozen in the manifest before the call.

## 4. Datasets

All cases are re-scored with the v8 prompt. The existing Opus 5.5 labels
are reused as they are; no new label is necessary for the
guard. No raw story text is committed: the payloads that
contain it remain in the artifact directory ignored by git.

### 4.1 Diagnostic dev (union, not a disjoint set)

- The diagnostic dev set is the **union** of two disjoint sets:
  39 cases of the dev panel (v7) and 587 enriched cases of `positive-enrichment-v2`,
  i.e. **626 cases**. It is not a fifth set: it is the union of
  `panel_dev` and `enriched`.
- Opus label distribution: 422 accepted / 204 not accepted (67,4%
  accepted); 20 repairs (2 dev panel + 18 enriched).
- Enriched strata: 369 `extend_control`, 115 `enrich_flagged`, 98
  `primary_random`, 5 `enrich_positive`.
- Usage: verification of the prompt and the harness, descriptive reliability
  tables, verification of the P6 consistency, and computation of the development
  base rate for the diagnostics. **No setting, no threshold, no map
  and no variant selection are made on this set.**

### 4.2 Test (main evaluation)

- 61 cases of the test panel (v7), 26 accepted / 35 not accepted; 3
  Opus repairs.
- Source: the 100 cases of the v7 panel (39 dev / 61 test; 60 frozen cases
  + 40 held-out cases of the 2026-12-03 panel), rebuilt with the same payload
  builder as v7 (same batches, same CORE); the test is the test fold of this
  panel.
- This is the main evaluation of the guard. No setting on this set.

### 4.3 Challenge (case-control diagnostic)

- 32 production case-control cases: 16 controls, 9 minor, 7 severe.
  The Opus label gives 13 accepted, 13 `flagged`, 6 `repair`. The 16 controls
  are therefore **not** all accepted by Opus: the control is "judge
  accepted", not "Opus accepted", and Opus rejected or flagged part of the
  controls.
- Source: D-J26 blind packet and frozen answer key.
- It is not a prevalence sample; it is never pooled
  with the panel. Its composition is **case-control by construction** (16
  controls + 16 judge positives, of which 9 minor and 7 severe), hence neither
  natural nor prevalence-representative: the positives are over-represented.
  The guard applies there nonetheless (kappa and ECE), and the BSS is reported there
  with its CI without requiring the lower bound to exclude 0 (n = 32,
  case-control).

### 4.4 Enrichment and balancing

The enriched set is that of `eval-judge-positive-enrichment-v2`: 607 keyed
cases, 587 scored, 20 missing (one attempt per batch, without retry). It brings
18 Opus repairs, against 3 in the test and 6 in the challenge. It is used
as:

- development set for the diagnostics and consistency (with
  `panel_dev`, it forms the diagnostic dev set of section 4.1);
- large control set for the calibration on positives (section
  5.3), with the case-control warning;
- source of the optional second annotator (section 4.6).

It does not enter the primary guard. No test or challenge case is
added to the enriched set, and conversely.

### 4.5 Tightness and hashes

The four base sets are `panel_dev` (39), `test` (61), `challenge`
(32) and `enriched` (587). The intersection is checked before any call: these
four sets are pairwise disjoint, each set has unique
`segment_id`s, and the diagnostic dev set (section 4.1) is the union
`panel_dev` + `enriched`, not an additional set. The hashes of the frozen
inputs are those of the v2 calibration:

- `cases_panel_scored.csv`:
  `fb489ddf940424f5dcf97043f97bab30731f04505d5a22107c021244eed44270`
- `cases_challenge_scored.csv`:
  `9eba2b1cded6b50cefe6f1f3316ce19262ef30f39755aebe1d1a404d11c1b9ba`
- `metrics.json` (v7):
  `68611c20531c8e4a46a7bfbc808fbbaf802966ffa349db72279d58f132a0556c`
- `labels.jsonl` (enriched):
  `773392a977508fc5371a3b43c121e5d9dfcb50835f148deba62195fcef43c064`
- `judge_raw.jsonl` (enriched, v5):
  `087c2a68d0fb212685f7dcd4ab3e049bfd00e12d1384241069013c197b28c1a9`
- `manifest.json` (enriched):
  `4db524594907b9cfdefde58f0de297447f14dff3346c0ee93ca2889b8173136e`

The test and the challenge are **reused** sets (D-J28, D-J29). It
is not a fresh holdout: the v8 design is fixed on the failure
mechanism, not on the cases, but the reuse is an explicit limitation. The two
sets are small (61 and 32 cases, 3 and 6 Opus repairs) and Opus is not a
human gold: the CIs will be wide and the result is descriptive, not a hypothesis
test. Passing the guard is necessary but not sufficient
(section 5.2), and promotion remains an explicit decision of the operator.
No new human label is produced for the guard; a human
gold remains out of scope and out of budget. No class balancing is
applied to the test nor to the challenge: each keeps its frozen composition. The test
follows the panel prevalence (26 accepted / 61); the challenge remains
case-control (16 controls / 16 positives) and is never a prevalence
estimate.

### 4.6 Optional annotation (second annotator)

A second annotator is executed only if the primary result is close to
the guard: ECE within 0,02 of the threshold on a set, or lower bound
of the BSS CI within 0,02 of 0. Otherwise, it is explicitly omitted.

- 60 cases: 20 accepted, 20 `flagged`, 20 `repair`, drawn
  deterministically from `challenge` + `enriched` (never from `test` nor from
  `panel_dev`), seed 20261203. Since `enriched` is part of the diagnostic
  dev, these 60 cases are by construction in the dev; they serve only
  to measure label noise, never to adjust the prompt, a threshold or a
  variant.
- Model from a different family than the judge and than Opus (model fixed before
  the call, not registered in production), blind packet identical to Opus,
  without verdict or judge issue.
- Output: class accepted / `flagged` / `repair`; Cohen's kappa with three
  classes and binary kappa `repair` against Opus.
- Separate budget capped at 5 USD. The result is a label-noise diagnostic,
  never a condition of the guard.

## 5. Metrics and capability guard

### 5.1 Primary metrics

All primary metrics are computed on the **3/3 analysis
population** of section 2.5.1, separately for the test and for the challenge.

- **major kappa**: Cohen, positive = Opus `repair`, negative = Opus
  `accepted` or `flagged`; machine positive = at least one retained
  `critical`/`major` issue. Same definition as v7.
- **ECE acceptance**: 10 bins of width 0,1 over [0, 1], interval closed on
  the left and open on the right except the last bin closed on the right (section 2.4);
  `y = 1` if Opus `accepted`, otherwise 0; predictor = `p_med`; ECE = weighted
  sum of the gaps |mean(p) - mean(y)|. The `y = 1` criterion is
  **identical by construction** to the event requested in the prompt (section
  2.3): both designate `opus_class == "accepted"` (no `repair`).
- **BSS**: `1 - BS_model / BS_ref`, with `BS = mean((p - y)^2)` and
  `p_ref` = acceptance rate of the **analysis population actually
  used for the metric** (3/3 population of the test, or 3/3 population of the
  challenge), computed on the labels of that population. `p_ref` is therefore
  recomputed for each reported population, including the sensitivity population and the
  enriched; it is never borrowed from a larger set. A predictor constant at
  this rate has `BSS = 0` exactly; its ECE can remain non-zero (binning
  residue) but it carries no signal. This is the prevalence floor that the v8 guard excludes.

### 5.2 v8 guard (descriptive decision rule)

The guard is evaluated separately on the **3/3 analysis population** of the test and
that of the challenge. The three conditions are:

```
major kappa >= 0,30
AND ECE acceptance <= 0,10
AND BSS > 0
```

The reference interval rule of the BSS is defined here; sections 1.4
and 6 refer to it without modifying it:
on the test, the lower bound of the 95% CI of the BSS must also be > 0; on
the challenge (n = 32, case-control), the BSS must be > 0 and its CI is reported,
without requiring the lower bound to exclude 0. The BSS CI is computed by the
**test-only** (or challenge-only) bootstrap of section 5.4; no
stratified dev/test resampling enters the path of the guard.

The guard passes only if the three conditions are true on **both**
sets, with the interval rule above for the BSS. The historical
kappa/ECE guard is kept; the BSS is an anti-floor safeguard
added before the call, aligned with the requirement of handover 4.1 (the constant map
0,0798 / 0,0998 must not be the only "pass").

**Nature of the guard (to read before any result).** The guard is a **preregistered
descriptive decision rule**, not a hypothesis test and not an
inference on a population. It is computed on at most n = 61 (test) and
at most n = 32 (challenge), after restriction to 3/3 coverage, with 3 and 6
Opus repairs: the CIs are wide and the experiment does not have the power to
settle a fine effect. Passing the guard is
**necessary but not sufficient** for a promotion: it does not prove that the
judge is calibrated in population, it only shows that on these two frozen
sets the three criteria are satisfied. Promotion additionally requires an
**explicit decision of the operator** (section 6), who must weigh the
smallness of the sets, the case-control nature of the challenge, the status of Opus
as a second opinion and not a human gold, and the mechanism diagnostics. No
part of this document claims the status of a hypothesis test.

### 5.3 Secondary metrics and diagnostics

- AUC of `p_med` for `y = 1` (accepted), compared to the AUC of the v7 confidence
  for the same event (0,604 test / 0,619 challenge, v7-1 arm).
- Brier score before/after (the "before" is `confidence`, the v7 scalar); log
  loss.
- Reliability table per bin: n, mean(p), observed rate, gap.
- Confusion, sensitivity, specificity, PPV, NPV, prevalence.
- kappa with three classes (`accepted`/`flagged`/`repair`); exact agreement and severity QWK;
  exact and fuzzy localization (P/R/F1): replication of v7.
- Mechanism diagnostics:
  - M1: intra-batch standard deviation of `p_med`; fraction of batches of size >= 2
    with standard deviation > 0 (prediction P4).
  - M2: ECE of `p_med` versus ECE of `confidence` (the kept v7 scalar,
    broadcast per batch) against the same acceptance event (prediction P5).
  - M3: issue/probability consistency (prediction P6).
  - M4: calibration per `p_range` stratum (<= 0,1; 0,1-0,3; > 0,3),
    descriptive.
- Calibration on the enriched set (587 cases, case-control): ECE, BSS, AUC,
  reliability table, with the prevalence warning. The "before" predictor
  on the enriched is the v5 confidence, for lack of v7 confidence on these
  segments (disclosed approximation, D-J29). **The enriched is purely
  diagnostic and gates nothing**: there is neither veto, nor threshold, nor promotion
  condition on this set. The reason is explicit: its composition is
  case-control (non-representative base rate) and its "before" predictor is
  v5, so a calibration failure there is uninterpretable as an
  invalidation. It is reported to situate the behavior on a large set,
  never to decide.

### 5.4 Confidence intervals and reliability tables

- 95% bootstrap by percentiles, 1000 resamples, base seed
  20261203, deterministic offsets per arm and per set.
- **Test**: **test-only** bootstrap. The
  segments of the 3/3 analysis population of the test (at most n = 61) are resampled with replacement, 1000 times,
  seed 20261203; the CI of the BSS, the ECE and the kappa is the interval of the
  2,5 and 97,5 percentiles of the statistic recomputed at each resample.
  No dev segment enters this resampling: the path of the
  guard is test-only.
- **Challenge**: **challenge-only** bootstrap, same procedure, same number of
  resamples, same base seed with a distinct deterministic offset;
  3/3 population of the challenge (at most n = 32).
- **Dev and enriched**: separate descriptive bootstrap, never mixed with the test nor
  the challenge, and never used in the guard.
- For the BSS, the reference base rate `p_ref` is recomputed in each
  resample from the labels of the resampled population (the BSS
  remains a proper skill score).
- The reliability tables are produced for the 3/3 population of the test, that
  of the challenge and the enriched, before and after. The "before" version is
  `confidence` (the v7 scalar) on the panel and the challenge; on the enriched,
  where no v7 confidence exists, it is the v5 confidence (disclosed
  approximation, D-J29).

### 5.5 Prevalence floor

Two floors are reported:

- constant at the base rate of the analysis population (3/3): BSS = 0;
- constant at the base rate of the v2 adjustment (0,5061), for continuity
  with D-J29: ECE test 0,0798 / challenge 0,0998, negative BSS expected.

Neither is eligible. The first is excluded by BSS > 0; the second
by BSS < 0. A result that passes only through one of these floors is a
failure. Both floors are computed on the 3/3 analysis population of the
test and of the challenge, not on the enriched set (whose base rate is not
a prevalence).

## 6. Safeguards and stopping rules

- The prompt, the model, the passes (3), the temperature, `max_tokens`, the
  schema, the batches, the sets, the bins, the seed and the guard are frozen
  after the first call. Any later modification is a new
  experiment, with a new document and a new commit.
- No setting on the test or the challenge: no choice of bin, threshold,
  prompt, pass or variant after seeing the results.
- The dev serves only for diagnostics and harness verification. No
  map is adjusted; the primary design is at zero adjustment.
- `production_eligible = true` only if the three conditions of the guard
  pass on both sets (test and challenge), **and** after an
  **explicit decision of the operator**. Passing the guard is
  **necessary but not sufficient** (section 5.2): the operator weighs the
  smallness of the sets, the case-control status of the challenge and the status
  of Opus as a second opinion. No promotion is made by this unit nor by
  the execution unit.
- Stops:
  - if 10 consecutive calls return an invalid schema or a systemic truncation,
    stop and report FAILED (harness problem, not scientific
    result);
  - if the cumulative cost reaches 80% of the phase cap before the end, stop
    and report BLOCKED with the cost and the remaining calls; the absolute cap
    is never exceeded, the stop at 80% is a budget checkpoint;
  - if the 3/3 coverage is < 0,95 on the test or the challenge, inconclusive
    of coverage result (section 2.5.1), no variant, sensitivity
    reported; the operator decides;
  - if the exclusion rate (segments at 0/3) exceeds 5% on an evaluation
    set, invalid run;
  - if kappa < 0,30 on the test or the challenge, clear negative, no
    secondary variant;
  - if BSS <= 0, or lower bound of the BSS CI <= 0 on the test, clear
    negative, no secondary variant; recommendation (e), without closing
    J9/R1;
  - if ECE > 0,20 on a set, clear negative, no secondary variant;
    recommendation (e), without closing J9/R1;
  - if the primary is inconclusive of calibration (section 2.6), execute
    `v8-B` once; if `v8-B` fails, final negative. An inconclusive of
    coverage does not execute `v8-B`;
- A single `v8-B` is allowed per experiment. An inconclusive primary result
  followed by a failure of `v8-B` is a final negative and triggers the
  recommendation (e) to the operator. The final decision remains with the operator.

## 7. Budget

Prices used: 0,05 USD/M input tokens, 0,90 USD/M output tokens
(model map). The cost is derived from comparable campaigns, not from an invented
rule: D-J28 (v7 rubric) cost 0,91677705 USD for 224 calls
(panel 100 cases + challenge 32 cases, 1 and 3 passes arms, same model and same
base prompt) and the v2 enrichment cost 0,7918389 USD for 107 judge calls
at 1 pass on 587 cases. The v8 calls are on the same batches and the same
model, with a longer prompt (the added `segment_acceptance` field);
the estimate raises the observed cost per call.

| Phase | Cases | Batches | Passes | Calls | Comparable observed cost | Estimated USD |
|---|---:|---:|---:|---:|---|---:|
| Dev + test (panel) | 100 | 40 | 3 | 120 | v7-3: 0,519437 | 0,55 |
| Challenge | 32 | 16 | 3 | 48 | v7c-3: 0,186839 | 0,20 |
| Enriched | 587 | 107 | 3 | 321 | v2 1 pass: 0,791839 | 2,40 |
| Judge total | 719 | 163 | 3 | 489 | | 3,15 |
| Envelope x2,5 | | | | | | 7,88 |
| Second annotator (optional) | 60 | 15 | 1 | 15 | not measured | <= 5,00 |
| Total hard cap | | | | | | 30,00 |

Arithmetic verification, phase by phase:

- panel: 40 batches x 3 passes = 120 calls; observed cost v7-3 0,519437, raised
  to 0,55 for the longer v8 prompt (mean 0,00458 per call);
- challenge: 16 batches x 3 passes = 48 calls; observed cost v7c-3 0,186839,
  raised to 0,20 (mean 0,00417 per call);
- enriched: 107 batches x 3 passes = 321 calls; observed cost 107 calls at 1
  pass 0,791839, tripled to 2,375517 then raised to 2,40 (mean 0,00748 per
  call, higher because the enrichment batches are bigger);
- total: 120 + 48 + 321 = 489 calls, 40 + 16 + 107 = 163 batches, and
  0,55 + 0,20 + 2,40 = 3,15 USD (mean 0,00644 per call);
- the 719 cases are 100 (panel) + 32 (challenge) + 587 (enriched), without double
  counting, since dev and test are the two folds of the same 100 panel cases.

The dev and the test share the 40 panel batches: a batch can contain cases
from both folds. The budget is therefore expressed per group of batches, not per fold; there
is no call subtotal specific to dev or test. The challenge
and enriched batches are separate and share no case with the panel.

- Judge phase cap: **25 USD**. Second annotator cap:
  **5 USD**. Total hard cap: **30 USD**.
- Worst case bounded by `max_tokens=65536`: 489 x 65 536 = 32,05 M output
  tokens x 0,90/M = 28,84 USD, plus the input. This theoretical worst case exceeds the
  25 USD judge cap; the safeguard is therefore the real cost counter, not
  the theoretical bound: the runner stops before any call whose projected
  cost would exceed 25 USD and reports BLOCKED. The reference observed cost
  (0,91677705 USD for 224 v7 calls at `max_tokens=65536`) shows that the theoretical
  bound is far above the real cost; it is not a forecast.
- The runner checks the cost after each call and stops before a call whose
  projected cost would exceed the phase cap; it never exceeds it
  silently. In case of a stop, report BLOCKED with the cost and the remaining
  calls; no partial result is claimed.

## 8. Execution plan

This unit is **docs-only**: it creates neither script nor test, makes no
call and touches neither `src/`, `prompts/`, `webui/`, the migrations, the
production configuration, `.env`, the models, the thresholds nor the routing.

The execution unit, after operator approval, will follow this plan:

1. Build the harness `scripts/audit/judge_v8.py` (experimental schema,
   v8 payload builder, runner, scorer) and its tests, on the dedicated
   branch; the v8 prompt and the payloads remain in an artifact
   directory ignored by git.
2. Write the freeze manifest: prompt hash, payload hash, input hashes,
   commit of this document, batch composition, model, parameters.
3. Synchronize on `ai` with `.kilo/scripts/ai-sync.sh`; write a local script
   in LF (`set -euo pipefail`), copy it with `scp`, execute it in a
   single simple SSH command.
4. Execute in the `tf-web` container, with a disposable copy of the database in
   read-only mode (`mode=ro`, `PRAGMA query_only=ON`), key decrypted into a
   temporary file with mode 0600, deleted at the end.
5. Write the artifacts into `artifacts/audit/2026-12-04-judge-v8/` (ignored
   by git): prompt, payloads, raw, verdicts, metrics, tables, manifest,
   verification.
6. Never write into `llm_calls`, `qa_results`, `translations`, `works`,
   `jobs`, `runs`, `settings` nor into a production judge table; never
   register a model.
7. Commit no secret, no key, no `Bearer`, no raw story
   text. The artifacts that contain text remain ignored.
8. Final report with CIs, reliability tables, prevalence floor, explicit
   verdict on the three conditions of the guard and on both sets.

## 9. Integrity of the preregistration

- This document is committed **before** the first LLM call of the v8 experiment.
  The commit hash is written into the execution manifest.
- Are frozen after the first call and can no longer change: the text and
  the hash of the v8 prompt; the model, the provider and the backend; the
  temperature, `max_tokens`, the schema, the passes (3) and the concurrency; the
  batch rule; the sets `panel_dev`, `test`, `challenge`, `enriched`
  and their hashes, as well as the union rule of the diagnostic dev; the
  definition of kappa, ECE, BSS and of the bins (including the boundary
  convention of section 2.4); the definition of the acceptance event (identical to the
  `accepted` label, section 2.3) and of `p_med`; the primary 3/3 analysis
  population and its 0,95 coverage threshold, with the inconclusive fallback
  rule; the coverage and exclusion rule; the test-only
  and challenge-only bootstrap (1000 resamples, seed 20261203, percentiles); the
  `p_ref` rule per analysis population; the guard and its interval rule;
  the inconclusion rule and `v8-B`; the stopping rules; the budget
  caps.
- Any modification after the first call is a **new experiment**,
  with a new document, a new commit and a new manifest. The
  first run is reported as is, without post-hoc correction.
- No test or challenge data is used to choose a
  method, a bin, a threshold, a prompt or a variant. The design is fixed by
  the failure mechanism documented in section 1.2.

## 10. Out of scope and non-actions

- No re-run of D-J19 to D-J30, of the panel, of the 1/3/10 ablation, of the
  prompt alignment, of the v1/v2 calibration, of the v7 rubric.
- No change of model, pass, threshold, production prompt,
  routing, UI, migration or configuration.
- No model registration in the production database.
- No closing of J9/R1; no promotion; no merge; no
  deployment.
- No new human label for the guard; the second annotator is
  optional, diagnostic, and capped.

## 11. Operator approval required before execution

The operator must approve:

1. this protocol and the budget (25 USD judge + 5 USD second annotator, total
   cap 30 USD);
2. the use of 489 additional judge calls on `ai`;
3. where applicable, the use of an unregistered annotation model for the
   second annotator, without registration in the production database;
4. the decision to promote a result passing the three conditions of the
   guard on both sets, or to keep the advisory as a durable state if
   the result is negative.

Without this approval, no call is launched and the experiment remains
preregistered but not executed.
