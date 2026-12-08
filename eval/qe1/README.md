# QE-1 feasibility prototype (evaluation only)

This directory holds a standalone prototype for J10/QE-1: independent neural
quality estimation used for triage and regression detection. It is not wired
into the pipeline, the judge, routing, invalidation, or any production
threshold. It only reads a SQLite database and writes artifacts under
`artifacts/qe1/` (gitignored).

## Decision summary

- **Feasible.** MetricX-24-Hybrid-Large is available, Apache-2.0, and supports
  reference-free (QE) inference, which is required because the factory has no
  reference translations for production segments.
- **COMETKiwi is rejected.** The `unbabel-comet` code is Apache-2.0, but the
  `Unbabel/wmt22-cometkiwi-da` weights are CC-BY-NC-SA-4.0 and gated
  (non-commercial and share-alike). That is not a compatible license for an
  unrestricted production pipeline.
- **Reference-based COMET is not selected.** `Unbabel/wmt22-comet-da` is
  Apache-2.0, but it needs a reference translation, which the factory does not
  have for reference-free triage.
- **No routing.** The prototype reports scores and correlations only. The
  analysis gate below is evaluation-only; it never changes a production
  threshold or triggers a repair.

## Models

| Model | License | Reference-free | Weight size | Availability |
|---|---|---|---|---|
| `google/metricx-24-hybrid-large-v2p6-bfloat16` | Apache-2.0 | yes | 2.29 GB | public, not gated |
| `google/metricx-24-hybrid-xl-v2p6-bfloat16` | Apache-2.0 | yes | 6.97 GB | public, not gated |
| `google/metricx-24-hybrid-xxl-v2p6-bfloat16` | Apache-2.0 | yes | sharded, tens of GB | public, not gated |
| `Unbabel/wmt22-cometkiwi-da` | CC-BY-NC-SA-4.0 | yes | 2.16 GB | gated |
| `Unbabel/wmt22-comet-da` | Apache-2.0 | no | 2.16 GB | public |

The default is MetricX-24-Hybrid-Large bfloat16. It is the smallest
license-compatible reference-free model. The tokenizer is `google/mt5-large`.

### Cost

- No API cost: inference is local.
- Disk: about 2.29 GB of weights plus a Python environment (PyTorch,
  Transformers, SentencePiece).
- CPU: several minutes to tens of minutes for 60 short segments on a modern
  CPU; the exact figure depends on sequence length and threads.
- GPU: the bfloat16 weights fit in about 3-4 GB of VRAM at batch size 1 and
  `--max-input-length 512`; an FP16 cast is possible on older GPUs. On the
  project AMD host, run under `flock -w 7200 /tmp/radiance-gpu.lock`.
- The prototype never downloads a model unless the `metricx` backend is
  selected and the optional dependencies are installed.

## Integration point

The prototype reads:

- `segments.source_text` and `segments.type`;
- `translations.texte`, `model`, `attempt`, `created_at`;
- `qa_results.checks` for the existing deterministic checks and the LLM judge.

It matches a segment to the translation that was actually evaluated by the QA
row (same model, timestamp within 60 seconds) and never writes to the database.
A future integration would be a post-QA reporting step; it must not enter
`context_hash`, idempotency keys, or invalidation.

## Sample and labels

The sample is built from the pilot SQLite database, not from the human-annotated
J1 set. Labels are proxy labels:

- **judge_any / judge_issue_count**: issues emitted by the existing LLM judge;
- **det_nonname_any / det_nonname_count**: failed deterministic checks other
  than `names`;
- **det_names_any**: the window-level `names` check, reported separately;
- **det_all_count**: all failed deterministic checks.

The default strategy is `stratified`: it takes up to one third judge-positive
segments, one third deterministic non-name-positive segments, and fills the
rest with negatives. The three strata are disjoint; the selection is ordered by
a seeded SHA-256 key over segment ids, so the same seed reproduces the same
sample. The manifest records available and selected counts per stratum. This
over-represents positives and is not a prevalence estimate. No model is fitted
on the sample, so there is no train/test split and no train/test leakage; the
sample is used only for correlation.

## Pre-registered analysis (evaluation only)

- Primary target: `judge_any` (segment has at least one judge issue).
- Secondary targets: `det_nonname_any`, `det_nonname_count`, `judge_issue_count`,
  `det_names_any`.
- Metrics: Spearman rho (two-sided segment-level permutation p-value),
  bootstrap 95% CI (whole-window resampling when window ids are present, iid
  otherwise), AUC with the QE error score as the positive-class score, and best
  F1 over thresholds. Ties use average ranks.
- Gate: `n >= 30`, `|Spearman| >= 0.30`, `AUC >= 0.65`, `p <= 0.05` on the
  primary target. Passing the gate yields `triage_candidate`; failing it yields
  `report_only` and a machine-readable reason list. Neither value routes or
  repairs anything.

These constants are in `correlation.py` and are not production thresholds.

## Commands

Offline harness and heuristic baseline (no model download):

```sh
uv run python -m eval.qe1 \
  --db <local-repo>/pilot.db \
  --backend heuristic \
  --limit 60 --seed 20261208 \
  --output-dir artifacts/qe1
```

Neural MetricX run (downloads the bounded model):

```sh
uv pip install -r eval/qe1/requirements-metricx.txt
uv run python -m eval.qe1 \
  --db <local-repo>/pilot.db \
  --backend metricx \
  --model google/metricx-24-hybrid-large-v2p6-bfloat16 \
  --tokenizer google/mt5-large \
  --device auto --dtype auto \
  --limit 60 --seed 20261208 \
  --output-dir artifacts/qe1
```

On the `ai` host, sync the worktree first and run the same command under the
GPU lock:

```sh
bash .kilo/scripts/ai-sync.sh --worktree <worktree>
ssh <ai-user>@<ai-host> \
  'cd <remote-workspace>/workspaces/<name> && flock -w 7200 /tmp/radiance-gpu.lock bash -c "uv run python -m eval.qe1 ..."'
```

Outputs per run: `sample.jsonl`, `scores.jsonl`, `manifest.json`,
`metrics.json`, `report.md`. The manifest includes the database hash, the
per-stratum counts, missing-row counters and window-level deterministic
failures; the metrics include the bootstrap and permutation units, the QE error
summary and the gate reasons.

The CLI returns 2 for invalid arguments or unavailable dependencies, 1 for an
empty sample or a backend execution failure, and 0 on success.

## Tests

```sh
uv run pytest tests/eval/test_qe1_*.py -q
uv run ruff check eval tests/eval
uv run mypy --strict eval
```

The tests use a temporary SQLite database and the heuristic backend; they do
not download a model.

## Limitations and risks

- Proxy labels, not human MQM labels; the correlation is a feasibility signal.
- The `names` deterministic check is often window-level and is not a clean
  segment label.
- The sample is small and enriched for positives; confidence intervals are
  wide and the result is not a population estimate. The bootstrap resamples
  whole windows when window ids are available, but the permutation test is
  segment-level and may be anticonservative.
- MetricX is trained on WMT data and may not transfer perfectly to long-form
  Chinese web novels; this is exactly what the sample must measure.
- License review is required before any production use; the prototype only
  encodes the observed model-card licenses.
