# Preregistration - judge v9 revalidation (single-model architecture, recent fixes)

- Unit: `judge-revalidation`
- Branch: `eval/judge-revalidation-v9`
- Freeze date: 2026-12-08, before the first LLM call of this unit. The exact
  freeze time is that of the commit of this document; this commit is recorded
  in the report and in the analysis artifacts.
- Status: descriptive revalidation only. No change to judge code,
  prompt, configuration, threshold, model, routing or production.
  No promotion. J9/R1 remain open.
- Operator authorization: 2026-12-08, explicit revalidation of the judge in the
  new architecture (one model for all roles) and after the recent
  fixes, with LLM spend within the existing OpenRouter credit. Hard caps:
  **300 judge calls** and **10 USD total**.
- Prohibition: do not replay v8 or v8.1 (closed experiments, D-J31/D-J32), nor
  their cosmetic variants. Do not modify the judge, its prompt, its
  configuration or production.

## 0. Scope and reading rule

This unit does not test a new method, does not seek to promote a
judge and does not close J9/R1. It measures, on a bounded and frozen sample, whether the
current judge remains usable as an **advisory opinion** (D-J27/D-J30/D-J33) in
the "one model for all roles" architecture and after the recent fixes
(D-J34 to D-J37, and the QA/audit quality fixes that do not change the
judge). It replays no closed experiment: the v7/v8/v8.1 results are
context inputs, not hypotheses to replay.

## 1. Execution context and major limitation

The remote machine `ai` (<ai-host>) is **unreachable** from this
session on 2026-12-08 from 12:40 UTC: `ssh` times out and `ping` returns
"destination host unreachable". The production database and the usual execution
environment are on `ai`. To avoid blocking the unit and without touching
production, execution takes place on a **local read-only copy**
of the latest available pilot snapshot:

- source: `<local-repo>/pilot.db` (2026-12-02);
- working copy: temporary file outside the repository, never the source database;
- code: the repository code (judge, deterministic QA, pipeline), prompt v5, no
  modification;
- judge model: `deepseek/deepseek-v4.1-flash-1017`, OpenRouter backend,
  `thinking:off`, `max_token=32768`, `output:json_schema`, temperature 0,
  3 passes, repository phase concurrency;
- key: the one from the local `.env`, never displayed nor committed.

Consequences frozen and assumed:

- this execution is not on `ai` and does not read the production database; it is
  a documented environment deviation, imposed by the outage;
- the local snapshot dates from 2026-12-02; it does not prove that the production
  configuration of 2026-12-08 is identical. The judge configuration read in
  the copy (model, prompt v5, 3 passes) is the only one available and is not
  modified;
- the sample translations were produced by earlier translators
  (glm/gemini/mimo depending on the rows) and not by the single model
  claimed by the operator. The revalidation therefore measures the judge on a text
  **not self-translated**; the self-preference bias of the "single
  model" architecture is not fully exercised. This is a limitation, not a change of
  protocol.

If `ai` becomes reachable again before the first call, execution can be
moved to `ai` without changing the protocol; the report must then name the
database and exact timestamp.

## 2. Hypotheses

- **H1 - agreement with the deterministic checks.** On the frozen sample, the
  window verdict of the judge (repair / flagged / accepted) is not in
  systematic contradiction with the blocking deterministic checks: the window
  kappa "repair vs non-repair" is >= 0.30 and the raw agreement is >= 0.60.
  The deterministic checks are not a human truth; it is an operational
  reference.
- **H2 - inter-pass stability.** The three passes are stable: at least
  60 % of windows have the three passes unanimous on the presence of a
  `major+` defect, and the range of the number of issues per window remains
  bounded (at most 2 between the minimum and the maximum in at least 80 % of
  windows).
- **H3 - no material length bias.** The window score of the judge is not
  strongly associated with the target/source length ratio: |Spearman rho|
  <= 0.30 on the windows, and not stronger than the historical judge on the
  same windows (delta |rho| <= 0.15). A |rho| > 0.50 is a negative signal.
- **H4 - success per pass and recent fixes.** The success rate per pass
  is >= 95 %: no empty pass, no unavailability, no unrecovered
  schema/truncation failure, no fabricated score. The 3/3 coverage of the
  windows is >= 95 %.
- **H5 - no massive false positives.** The judge does not flag `repair` on
  all non-repair deterministic windows, and does not miss all deterministic
  repair windows. False positives and false negatives are
  reported with the confusion matrix, without treating them as a truth.

## 3. Corpus and frozen sample

- Source: read-only copy of `pilot.db` (2026-12-02), which contains
  4 works, 23 published windows (groups of `context_hash`), 1 133 published
  segments (`accepted`/`flagged`) and 96 `qa_results` rows (48 deterministic +
  judge pairs).
- Selection rule, frozen before any call: sort the 20 chapters of
  `wpilot` by increasing `sha256("judge-revalidation-v9|wpilot|<index>")`,
  take the first 9, then add **all** the chapters of `wwitness`
  (1, 2, 3). No selection on verdict, score, length or
  language.
- Retained windows (12) and published segments:

| Work | Chapter | Segments |
|---|---:|---:|
| wpilot | 3 | 47 |
| wpilot | 4 | 46 |
| wpilot | 6 | 31 |
| wpilot | 11 | 61 |
| wpilot | 12 | 50 |
| wpilot | 13 | 52 |
| wpilot | 16 | 40 |
| wpilot | 18 | 51 |
| wpilot | 20 | 43 |
| wwitness | 1 | 92 |
| wwitness | 2 | 15 |
| wwitness | 3 | 36 |

- Total: 12 windows, 564 segments. Call estimate: 28 batches of 25
  segments (at most) x 3 passes = **84 judge calls**; the repository's dynamic
  plan may vary, the hard bound remains 300 calls.
- No raw story text is committed. The outputs and payloads remain
  in an artifact directory ignored by git; only identifiers, counters,
  metrics and hashes appear in the documents.

## 4. Metrics

All metrics are descriptive and computed separately on the
frozen sample. None is used to tune a threshold, a prompt or a
model.

1. **Success per pass** (deterministic, no LLM, on the existing provenance):
   `llm_calls` of the `judge` role by model and by status (`ok`, `error`,
   `canceled`), and in `qa_results.checks.passes` the number of passes
   present, the number of issues, the confidence and the issue keys.
2. **Coverage**: windows with 3/3 passes, 2/3, 1/3, 0/3; exclusion rate.
3. **Agreement with the blocking deterministic checks**:
   - **primary metric: segment level**. The universe is the set of
     segments of the 12 windows (564 segments). Reference = union of the
     `segment_ids` of the **blocking deterministic checks in failure**; prediction
     = union of the `segment_id` of the judge `major+` issues (and, secondarily,
     all severities). 2x2 matrix, precision, recall, F1, false positives,
     false negatives. This level is primary because the window level is
     degenerate on this sample (the 12 chapters have at least one historical
     `repair` deterministic check, therefore no negative window); the window
     level is reported descriptively, with kappa only if
     at least two negative windows exist.
   - window level (descriptive): aggregated deterministic verdict of the chapter
     (`repair` = blocking, otherwise not) against aggregated judge verdict;
     2x2 matrix, sensitivity, specificity, PPV, NPV, Cohen's kappa, raw agreement.
4. **False positives / false negatives**: relative to the blocking deterministic
   check, at segment level, with the bounded list of identifiers (no
   text).
5. **Inter-pass stability**: unanimity of the three passes on the presence of a
   `major+` defect; range of the number of issues per window; pairwise
   agreement of the passes; variance of the confidence.
6. **Length bias**: Spearman correlation between the window score of the
   judge and the `target length / source length` ratio (characters), and
   comparison with the historical judge of the same window. Segmental
   point-biserial analysis (presence of a judge issue against length ratio) if the
   data allows.
7. **Judge-historical stability**: comparison of the new verdicts with the
   judge verdicts already persisted on the same windows (agreement, changes of
   verdict, score).
8. **Cost and calls**: number of judge calls, tokens, cumulative USD cost,
   number of 402s/errors, duration.

## 5. Decision rule (descriptive, frozen before call)

The verdict of the unit is one of: **valid**, **not valid**, **inconclusive**.

- **Valid (advisory opinion maintained)** if all of the following conditions
  are true:
  - success per pass >= 0.95 and 3/3 coverage >= 0.95;
  - segmental agreement `major+` against blocking deterministic: precision >=
    0.30, recall >= 0.30 and F1 >= 0.30; if the window level has at least two
    negatives, window kappa >= 0.30 and raw agreement >= 0.60;
  - `major+` unanimity >= 0.60;
  - |length rho| <= 0.30 and delta |rho| against the historical <= 0.15;
  - no 402, no cap stop, no unrecovered schema/truncation
    failure.
- **Not valid** if one of the following conditions is true:
  - success per pass < 0.90 or 3/3 coverage < 0.90;
  - segmental agreement `major+`: F1 < 0.10 or recall < 0.10 or precision <
    0.10; if the window level has at least two negatives, window kappa < 0.10
    or raw agreement < 0.40;
  - `major+` unanimity < 0.40;
  - |length rho| > 0.50;
  - 402 or insufficient credit, or cap stop before the end;
  - systematic contradiction: the judge repairs all non-repair windows
    and no repair window.
- **Inconclusive** in all other cases, and in particular if the usable
  sample is < 8 windows, if `ai` remains unreachable and the
  production configuration could not be verified, or if the metrics
  are in the gray zone.

Passing this rule does not amount to promotion: the judge remains in advisory
opinion, J9/R1 remain open, and no production modification is made by this
unit.

## 6. Caps, counting and stop rules

- Hard cap: **300 judge calls** and **10 USD total**. The cost is read
  in `llm_calls.cost_usd` after each call and in the total of the copy.
- Checkpoint at **80 %** (240 calls or 8 USD): stop before the next
  call, report with the cost and the remaining calls.
- Immediate stop and **BLOCKED** report on a 402, insufficient credit, or
  an unrecoverable authentication error. No new call after a
  402.
- Stop if 10 consecutive schema/truncation/transport failures: harness
  problem, not a scientific result.
- Stop if 3/3 coverage falls below 0.90 on the sample: inconclusive
  coverage result, no selective re-run.
- No selective resume, no tuning, no change of prompt, model,
  pass or threshold during the run. An interrupted run is reported
  as is.
- No write to the production database; the local source database is
  never modified; only the temporary copy receives the new
  `qa_results` and `llm_calls` rows.

## 7. Execution plan

1. Copy `pilot.db` to a temporary file outside the repository (read-only
   copy for the source).
2. Export, without LLM, the historical `qa_results` of the 12 windows and the
   provenance statistics (`llm_calls`, passes, statuses).
3. Launch the re-judging with the existing tool (`translate-factory rejudge`)
   on the copy, for the frozen chapters of `wpilot` and `wwitness`, with the
   judge configuration read in the copy. Count each call and each
   cost; stop at the caps.
4. Export the new `qa_results` and the new `llm_calls` of the copy.
5. Compute the metrics of section 4 with a read-only analysis script
   (`scripts/eval/`), tested by pytest.
6. Report: verdict, metrics, confusion matrix, stability, length
   bias, calls/cost, limitations, recommended next steps. Correct nothing,
   tune nothing.

## 8. Integrity and non-actions

- This document is committed **before** the first LLM call. Its hash and its
  commit are recorded in the report.
- Not modified: `src/factory/qa/judge.py`, the prompts, the
  LLM configuration, the thresholds, the routing, the migrations, production.
- Not replayed: v8, v8.1, the v7 rubric, the panel, the ablation of
  passes, the v1/v2 calibration.
- No model is registered in the production database; no secret, no
  key, no `Bearer`, no raw story text is committed.
- No merge, no branch switch, no write contact with
  `litellm`, `main` or `master`.

## 9. Limitations declared before result

- `ai` outage: local execution on a 2026-12-02 snapshot, not on
  production of 2026-12-08.
- Small sample (12 windows) and not self-translated by the single model;
  the CIs will be wide and the result descriptive.
- The deterministic checks are not a human truth; the agreement measures
  operational coherence, not absolute editorial quality.
- The judge remains advisory; no result of this unit justifies an
  autonomous gate, an automatic repair or a promotion.
