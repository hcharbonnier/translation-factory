# M6 evaluation: inter-annotator agreement and MQM statistics

**Deterministic** tooling, **without LLM or network**:

- `src/factory/evaluation/interannotator.py`: library;
- `scripts/eval/interannotator.py`: inter-annotator agreement CLI;
- `scripts/eval/mqm_stats.py`: MQM score statistics CLI;
- `tests/eval/test_interannotator.py`: tests (known values, CI, strata,
  input formats, CLI).

## 1. Inter-annotator agreement

### 1.1 JSONL input (long format)

One line per `(item, annotator)` pair:

```json
{"item_id": "w1.c0001.p00001", "annotator": "alice", "label": "accepted", "is_witness": false}
{"item_id": "w1.c0001.p00001", "annotator": "bob", "label": "flagged", "is_witness": false}
```

- `item_id`, `annotator`, `label`: non-empty strings, stable identifiers;
- `is_witness`: optional boolean (default `false`), **consistent per item**;
- unknown column refused; duplicate `(item_id, annotator)` refused;
- a missing rating is expressed by the absence of a line (no null `label`).

The usual MQM labels are `accepted`, `flagged`, `repair`, but any discrete grid
is accepted by the tool.

### 1.2 Hooking into the existing format

- `ratings_from_sheets({"alice": feuille_alice, "bob": feuille_bob})` converts
  several filled blind sheets (`evaluation/annotation.py`, `human` column);
  lines without a human decision are ignored.
- `ratings_from_annotations("alice", jeu_calibrate)` converts an
  `evaluation/calibration.py` set (one annotator per call).
- `is_witness=True` marks all items as witness;
  `witness_items={"w1.c0001"}` marks only the named IDs.

### 1.3 Methods

| Situation | Method |
|---|---|
| 2 annotators | Cohen's kappa (`cohen_kappa`) |
| > 2 annotators, complete items | Fleiss' kappa (`fleiss_kappa`) |
| > 2 annotators, missing data | Krippendorff's nominal alpha (`krippendorff_alpha_nominal`) |
| `auto` | Cohen if 2 annotators, otherwise Krippendorff |

Formulas (usual notations):

- Cohen: `kappa = (po - pe) / (1 - pe)`, `pe` = sum of the products of the
  marginals per category.
- Fleiss: `P_i = somme_c n_ic (n_ic - 1) / (m (m - 1))`, `P_bar` = mean of the
  `P_i`, `p_c` = share of category `c`, `P_e = somme_c p_c^2`,
  `kappa = (P_bar - P_e) / (1 - P_e)`.
- Krippendorff nominal: `alpha = 1 - D_o / D_e` with
  `D_o = (1/n) somme_u somme_c n_uc (m_u - n_uc) / (m_u - 1)` and
  `D_e = somme_c n_c (n - n_c) / (n (n - 1))`.
- Bootstrap CI: resampling of the items, percentiles `alpha / 2` and
  `1 - alpha / 2`.
- Cohen `d_z = moyenne(delta) / ecart-type(delta)`.
- Paired rank-biserial: `(W+ - W-) / (W+ + W-)`, midranks for ties, zeros
  excluded.
- Sign test: exact two-sided binomial on the non-zero deltas.
- Sign permutation: `p = (1 + #extremes) / (B + 1)` where an extreme is
  `|moyenne(signe * delta)| >= |moyenne(delta)|`.

`interannotator_agreement(..., method="auto")` reports:

- the global estimate;
- the `witness` and `non_witness` strata (a stratum with no item is omitted;
  an unmeasurable stratum is listed in `unmeasured_strata`);
- each Cohen pair (exploratory for > 2 annotators);
- the unmeasurable strata (fewer than two annotators, or method constraint).

Kappa / alpha **undefined** (a single observed class, `pe == 1` or
`D_e == 0`) is `None`, never 1. Undefined bootstrap replicates are counted in
`n_skipped`.

### 1.4 Confidence interval

Bootstrap by percentiles on the **items**: resampling with replacement,
`replicates` (default 2000), fixed seed derived per stratum / pair / metric.
The bounds are `alpha / 2` and `1 - alpha / 2` (default 95 %). Two runs on the
same files produce the same report.

### 1.5 CLI

```bash
uv run python scripts/eval/interannotator.py \
    --ratings artifacts/annotations/ratings.jsonl \
    --output artifacts/interannotator/report.json

uv run python scripts/eval/interannotator.py \
    --sheet alice=artifacts/annotations/w1.alice.jsonl \
    --sheet bob=artifacts/annotations/w1.bob.jsonl \
    --witness \
    --method auto --seed 20261208 --replicates 2000
```

## 2. MQM score statistics

### 2.1 JSONL input

One line per `(item, system)` pair:

```json
{"item_id": "w1.c0001.p00001", "system": "baseline", "score": 12.5, "is_witness": false}
{"item_id": "w1.c0001.p00001", "system": "candidate", "score": 9.0, "is_witness": false}
```

`system` may designate a translation system, an ablation arm or an annotator.
`score` must be finite; duplicate `(item_id, system)` refused; `is_witness`
follows the same rules as for the labels.

### 2.2 Measures

`mqm_score_report(rows, system_a=..., system_b=...)` pairs the items on
`item_id` and reports, globally and per `is_witness` stratum:

- mean, median, standard deviation and bootstrap CI per system;
- paired difference `system_b - system_a`: mean, median, standard deviation, CI;
- effect sizes: `cohens_dz` (paired difference) and paired rank-biserial
  correlation (midranks for ties, zeros excluded);
- exact two-sided sign test;
- sign-flip permutation test (fixed seed);
- missing counts: `missing_a` = items where `system_a` is missing (score of B
  alone), `missing_b` = items where `system_b` is missing (score of A alone);
  never replaced by zero;
- `ci_excludes_zero`: does the CI of the difference exclude zero?

`cohens_dz` is `None` if the standard deviation of the differences is zero (no
finite effect size is invented). The permutation tests use `permutations`
(default 2000). Non-finite values and differences that would overflow to `inf`
are explicitly refused.

### 2.3 CLI

```bash
uv run python scripts/eval/mqm_stats.py \
    --scores artifacts/annotations/scores.jsonl \
    --system-a baseline --system-b candidate \
    --output artifacts/mqm-stats/report.json
```

## 3. Determinism and limits

- No uncontrolled source of randomness: only fixed seeds and sorts of stable
  IDs.
- The JSON outputs are ASCII, sorted keys, LF.
- Cohen requires exactly two annotators; Fleiss requires complete items with
  the same number of annotators; Krippendorff accepts missing data.
- Percentile bootstrap CIs are approximate for small `n`; the reports expose
  `n_units`, `n_defined` and `n_skipped` for this reason.
- No LLM call, no pipeline change, no modified threshold.