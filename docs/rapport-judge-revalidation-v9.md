# Report - judge revalidation v9 (single-model architecture, recent fixes)

- Unit: `judge-revalidation`
- Branch: `eval/judge-revalidation-v9`
- Execution date: 2026-12-08 (UTC)
- Operator authorization: 2026-12-08, revalidation of the judge in the
  "one model for all roles" architecture, spend within the existing OpenRouter credit.
  Hard caps: 300 judge calls and 10 USD total.
- Preregistration: `docs/preregistration-judge-revalidation-v9.md`, commit
  `366a2d3`; amendment (primary segmental agreement) commit `f27d2ec`, both
  prior to the first LLM call.
- No judge code, prompt, threshold, configuration or production was modified.
  v8 and v8.1 were not replayed.

## 1. Execution context

The `ai` machine (<ai-host>) was unreachable on 2026-12-08 (ssh
timeout, ping "destination host unreachable"). The execution therefore took place
locally, on a read-only copy of the last pilot snapshot
`pilot.db` (2026-12-02), with the repository code and the configuration read from the
copy:

- judge: `deepseek/deepseek-v4.1-flash-1017`, `thinking:off`,
  `max_token=32768`, `output:json_schema`, temperature 0, 3 passes;
- prompt: `prompts/v5/judge.md`;
- scene analyst: `xiaomi/mimo-v2.6-pro` (context calls);
- translators of the sample: glm/mimo/gemini, not deepseek.

This deviation is a major limitation: the production of 2026-12-08 was not
verified, and the sample is not self-translated by the single model. The
self-preference bias of the "single model" architecture is therefore not
fully exercised.

## 2. Frozen sample

Twelve windows, 564 published segments:

| Work | Chapters | Segments |
|---|---|---:|
| wpilot | 3, 4, 6, 11, 12, 13, 16, 18, 20 | 421 |
| wwitness | 1, 2, 3 | 143 |

The selection rule (hash `sha256("judge-revalidation-v9|wpilot|<index>")`,
first 9, plus all the wwitness chapters) was frozen before any call.
Exact identifiers: `wpilot.c0003`, `c0004`, `c0006`, `c0011`, `c0012`,
`c0013`, `c0016`, `c0018`, `c0020`; `wwitness.c0001`, `c0002`, `c0003`.

## 3. Exact commands

Working copy and analysis (no write in the source):

```
cp pilot.db /tmp/judge-revalidation/pilot-before.db
cp pilot.db /tmp/judge-revalidation/pilot-run.db
python3 scripts/eval/judge_revalidation.py provenance \
  --db pilot.db --out /tmp/judge-revalidation/provenance-before.json
```

Re-judging with the existing tool, on the copy, after deleting the only
`llm_calls` rows of the `judge` role of the copy to force real calls
(the pilot idempotency cache would otherwise have replayed the verdicts):

```
set -a; source <(sed 's/\r$//' .env); set +a
export FACTORY_DB_URL='sqlite+aiosqlite:////tmp/judge-revalidation/pilot-run.db'
export FACTORY_PROMPTS_DIR='<worktree>/prompts'
export FACTORY_ARTIFACTS_DIR='<main-repo>/artifacts'
export FACTORY_BUDGET_USD=10
translate-factory rejudge wpilot --chapters 3,4,6,11,12,13,16,18,20
translate-factory rejudge wwitness --chapters 1,2,3
python3 scripts/eval/judge_revalidation.py compare \
  --before /tmp/judge-revalidation/pilot-before.db \
  --after /tmp/judge-revalidation/pilot-run.db \
  --out /tmp/judge-revalidation/compare.json
```

No key, no secret, no raw story text is printed nor committed.
The detailed outputs (JSON) remain in `/tmp/judge-revalidation/`.

## 4. Calls and cost

| Role | Calls | Status | Cost USD |
|---|---:|---|---:|
| judge | 78 | 78 ok, 0 error | 0,053947 |
| analyst | 12 | 12 ok | 0,110621 |
| total | 90 | 90 ok | 0,164568 |

The 78 judge calls include 54 passes (18 batches x 3 passes) and 24
confirmation calls (defects outside the majority), inferred from the total. Caps: 78/300
judge calls and 0,164568/10 USD. No 402, no cap stop.

## 5. Metrics

### 5.1 Success per pass

| Population | Passes | Empty | Batches 3/3 | QA pairs 3/3 | Mean confidence |
|---|---:|---:|---:|---:|---:|
| Global provenance (before) | 531 | 0 | 149/149 | 48/48 | 0,849 |
| Sample before (qwen judge) | 84 | 0 | 28/28 | 12/12 | 0,800 |
| Sample after (deepseek judge) | 54 | 0 | 18/18 | 12/12 | 0,813 |

Global provenance before: 8 353 `ok` judge calls, 261 `error`, i.e. 96,97 %
success per call. The v9 run is at 78/78 `ok` judge calls (100 %, 95 % CI
Wilson [0,953; 1,000]) and 54/54 passes present (95 % CI [0,934; 1,000]).
The 48/48 of the global provenance are QA pairs (48 judge rows), not
48 distinct chapters; the label is explicit to avoid confusion.

### 5.2 Agreement with the deterministic checks

The window level is **tautological** in the database: `qa_results.verdict` is
the routing decision shared by the deterministic row and the judge row, not
the independent verdict of the judge. It is reported for memory, not as proof.
The segment level is the frozen primary metric.

| Segment level, `major+` | Before (qwen) | After (deepseek) |
|---|---:|---:|
| Blocking deterministic segments | 33 | 13 |
| Judge `major+` segments | 29 | 51 |
| TP / FP / FN / TN | 4 / 25 / 29 / 506 | 5 / 46 / 8 / 505 |
| Precision | 0,138 | 0,098 (95 % CI [0,043; 0,210]) |
| Recall | 0,121 | 0,385 (95 % CI [0,177; 0,645]) |
| F1 | 0,129 | 0,156 |

All severities combined, after: precision 0,050, recall 0,462, F1 0,091
(TP 6, FP 113, FN 7, TN 438). The judge therefore reports far more segments
than the deterministic checks, and still misses 8 of the 13 deterministic blocking
segments. These 8 false negatives are: `wpilot.c0011.p00017`,
`wpilot.c0011.p00038`, `wpilot.c0012.p00011`, `wpilot.c0012.p00012`,
`wwitness.c0001.p00001`, `wwitness.c0001.p00005`, `wwitness.c0001.p00045`,
`wwitness.c0003.p00036`. The 5 true positives are:
`wpilot.c0004.p00017`, `wpilot.c0011.p00015`, `wwitness.c0001.p00006`,
`wwitness.c0001.p00012`, `wwitness.c0001.p00065`. The 46 `major+` false
positives are listed in `docs/judge-revalidation-v9-fp-fn.json`
(identifiers only, without text).

This reading must remain cautious: the deterministic checks are not
a human truth and mostly cover mechanical defects (numbers, names,
alignment, residual script) that the semantic judge does not necessarily classify
as `major+`. A low precision against this reference measures
an overlap, not the absolute editorial quality.

### 5.3 Inter-pass stability

| Indicator | Before | After |
|---|---:|---:|
| Batches with passes | 28 | 18 |
| `major+` unanimity | 17/28 = 0,607 | 16/18 = 0,889 (95 % CI [0,672; 0,969]) |
| Range of issue count <= 2 | 0,357 | 0,556 |
| Mean range of issue count | 3,179 | 3,944 |
| Mean Jaccard of issues | 0,267 | 0,351 |

The passes agree better on the **presence** of a `major+` defect (0,889)
than on the **exact number** of issues (mean range 3,944, only 55,6 % of
batches at a range <= 2). Hypothesis H2 is partially supported: presence
is stable, counting is not.

### 5.4 Length bias

| Indicator | Before | After |
|---|---:|---:|
| Spearman window score / length ratio | 0,231 | -0,217 |
| Delta |rho| against history | - | 0,014 |
| Segmental point-biserial `major+` / ratio (n=564) | -0,032 | -0,019 |

With 12 windows, no correlation is significant (|rho| < 0,30,
p > 0,4 approx.). The sign change is not material; no exploitable length
bias is detected. The point-biserial is computed on the 564 unique
segments (no duplication per chapter pair).

### 5.5 Comparison with the historical judge

Six windows out of twelve change verdict between the old pair and the
new one. In the six cases, the deterministic verdict also changes: the historical
pair was attached to a translation that became `superseded`, while the
new pair is attached to the current published translation. These changes
therefore do not measure the stability of the judge alone; they measure a change
of QA anchor and of published text. They are reported, not interpreted as a
drift of the judge.

## 6. Verdict

**Global verdict: INCONCLUSIVE.**

- The judge is **operationally sound**: 78/78 `ok` calls, 54/54 passes
  present, 18/18 batches 3/3, 12/12 windows 3/3, no empty pass, no
  unrecovered truncation, no 402, cost 0,165 USD.
- The presence stability `major+` is good (0,889); the length bias
  is not material.
- The frozen rule, however, triggers its **not valid** clause on the segmental
  precision `major+`: 0,098 < 0,10. The margin is 0,002 and the 95 % CI
  [0,043; 0,210] crosses the grey zone. Recall (0,385) and F1 (0,156)
  remain above the non-validity thresholds, but below the
  validation thresholds (0,30 for precision and F1).
- The deterministic reference not being a human truth, the agreement measures
  operational complementarity, not editorial quality. The result does not
  allow concluding a regression of the judge, nor validating it as an
  autonomous indicator.

Exact application of the frozen rule: the estimated point (0,098) triggers the
**not valid** clause (precision < 0,10). The Wilson 95 % CI [0,043; 0,210]
crosses the grey zone (0,10 to 0,30) and the reference is not a human
truth; the **inconclusive** clause ("metrics in the grey zone") is therefore
applied to the uncertainty of the metric, not to the estimated point alone. No
hypothesis, no threshold and no rule were modified after the run. The
verdict does not outrank the result: it does not validate the judge and does not conclude
a regression.

Practical conclusion: keep the judge as an **advisory opinion** (D-J27/D-J30),
do not use it as an automatic repair gate, and do not tune anything on
the basis of this run. J9/R1 remain open.

## 7. Limits

1. `ai` unreachable: execution on a local snapshot of 2026-12-02, not on
   the production of 2026-12-08; production configuration not verified.
2. Sample of 12 windows, 564 segments; wide CIs, low power.
3. Sample not self-translated by the single model; the
   self-preference bias is not exercised.
4. The historical pair is partially attached to `superseded`
   translations; the before/after comparison is confounded by the change
   of anchor and by the change of judge model (qwen to deepseek).
5. The deterministic checks are not a human truth; precision and
   recall against this reference do not measure the editorial quality.
6. The persisted window verdict is the routing decision, not the
   independent verdict of the judge; the window level cannot serve as proof
   of agreement.
7. The pilot idempotency cache was emptied only in the temporary
   copy to force real calls; the source was not modified.
   The 78 judge calls are therefore real network calls, not replays.

## 8. Recommended next steps (without execution in this unit)

1. Rerun the same protocol on `ai`, with the exact production configuration
   of 2026-12-08 and a sample self-translated by the single model,
   to measure the self-preference bias.
2. Build a small human-annotated dataset (per segment, MQM) to replace
   the deterministic checks as a reference for precision and recall.
3. If the operator wants a quality gate, preregister a new
   experiment with thresholds adapted to the judge/deterministic
   complementarity, not a raw precision against the mechanical checks
   alone.
4. Investigate, without fixing it here, the persistence of `qa_results.verdict`
   identical for both rows: it prevents measuring the judge/deterministic
   agreement at the window level.

## 9. Files and integration

- Preregistration: `docs/preregistration-judge-revalidation-v9.md`
  (commits `366a2d3`, `f27d2ec`).
- Read-only analysis script: `scripts/eval/judge_revalidation.py`
  (commit `8e1a177`), tests `tests/unit/test_judge_revalidation.py`.
- This report: `docs/rapport-judge-revalidation-v9.md`.
- Bounded list of the true positives, false positives and false negatives `major+`:
  `docs/judge-revalidation-v9-fp-fn.json` (identifiers only, without text).
- No merge, no branch change, no write in `main`,
  `master` or `litellm`, no production modification.

## 10. Review attempt 2: findings and fixes

- **Commit order**: preregistration `366a2d3` at 13:47:37+01:00
  (12:47 UTC), amendment `f27d2ec` at 13:53:19+01:00 (12:53 UTC), analysis
  script `8e1a177` at 13:56:04+01:00 (12:56 UTC). The first judge call is
  dated 13:05:13 UTC in `llm_calls`, i.e. after the three commits. No
  hypothesis nor decision rule was edited after the first call.
- **Sample freeze**: the hash rule appears in the preregistration
  and `select_sample` reproduces it; the list of the 12 windows was frozen before
  the calls.
- **Cache**: the source `pilot.db` keeps 8 614 `llm_calls` rows of role
  `judge` (unchanged). Only the copy `/tmp/judge-revalidation/pilot-run.db` was
  emptied of its judge rows, then received 78 real calls.
- **Metric defect fixed**: `length_bias` repeated the universe of the 564
  segments for each chapter pair (6768 observations). It now iterates
  the segments of the concerned window; the corrected point-biserial
  is -0,032 (before) and -0,019 (after).
- **Clarification**: the fields of `per_pass_stats` are renamed
  `qa_rows_*` (48 global QA pairs, not 48 chapters); the grouping of the
  passes includes `batching_key`; `window_pairs` and `chapter_pairs` exclude the
  `superseded` translations.
- **Reproducible CIs**: `wilson_interval` is in the script and the CIs of
  precision, recall, coverage and unanimity are in the JSON output.
- **Tests added**: Wilson interval, empty pass, single pass, batch
  unanimously `major+` against shared batch, absence of deterministic positives,
  missing rows, QA on `superseded` translation, absence of duplication of the
  length bias. Total: 12 tests.
- **Verdict unchanged**: INCONCLUSIVE, with explicit application of the
  not-valid clause to the estimated point and of the grey-zone clause to the 95 % CI. No tuning
  of the judge, no threshold change, no v8/v8.1 replay.
- **Verification**: `/tmp/tf-venv/bin/python -m pytest -q
  tests/unit/test_judge_revalidation.py` (12 passed),
  `/tmp/tf-venv/bin/ruff check scripts/eval/judge_revalidation.py
  tests/unit/test_judge_revalidation.py` (clean),
  `/tmp/tf-venv/bin/mypy scripts/eval/judge_revalidation.py` (clean).
