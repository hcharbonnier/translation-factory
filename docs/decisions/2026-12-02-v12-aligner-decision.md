# V-12 decision: monotone paragraph aligner versus positional pairing

Date: 2026-12-02
Status: ADOPT for paragraph-level evaluation pairing (production wiring out of scope)
Inputs: V-11 corpus reconstructed from the documented local location `example/`
(never committed, upstream licence).

## Question

V-11 pairs two EPUBs by chapter index and records chapter-level character and
paragraph counts. V-12 asks whether a monotone paragraph aligner changes
paragraph-level alignment and coverage compared with the current index-based
pairing, and whether that change justifies adopting the aligner.

The existing implementation under test is
`factory.evaluation.alignment.align_paragraphs` (monotone DP, Gale-Church style
length cost, transitions 1-1, 1-2, 2-1, 2-2 and larger, bounded by `max_merge`,
groups merged back to 1-1 pairs). The bench is `scripts/eval_v12_aligner.py`.

## Inputs and provenance

V-11's JSONL output is not in the repository: the corpus is a copyrighted work
under `example/`, which is gitignored, and V-11 is documented as a local
measurement. The run was therefore reconstructed from the documented location,
not from a committed artifact:

| Input | Bytes | SHA-256 |
|---|---|---|
| `example/<zh source EPUB, chapters 1-20>` (source) | 95111 | `0873acd8d7e7418fbce784ccf3f3d264f98eeda5ce5e9029bcdc64978a40431e` |
| `example/Forty Millenniums of Cultivation CH 1-20.epub` (target) | 136176 | `3549350f39ec6db310f179b93249556f52e24326044b8b082ddd1371e60b86d1` |

Reconstructed V-11 chapter JSONL: 20 rows, source `zh-s`, target `en`, 990 source
paragraphs, 1033 target paragraphs, 20/20 chapters matched by index. The V-11
chapter-level counts were reproduced with the unchanged `parallel_corpus`
loader; no new corpus was added.

Paragraph unit definition matches V-11 `_stats`: a non-empty line after paratext
stripping. Source and target are the same chapters V-11 pairs.

## Metric definitions (pre-registered before the run)

- `alignment_rate`: source paragraphs with a target partner / total source
  paragraphs.
- `target_coverage`: target paragraphs with a source partner / total target
  paragraphs.
- `monotonicity_violations`: adjacent pairs where the next first target index is
  not strictly greater than the previous one. Zero expected for both methods;
  this is a correctness check, not a discriminator.
- `non_1_1_rate`: monotone groups whose kind is not `1-1` / all groups. A
  positional method has no concept of such groups; this measures segmentation
  structure the index method silently ignores.
- `pairing_disagreement_rate`: source paragraphs whose positional partner
  (target index equal to the source index) is not inside the target span the
  aligner assigns to that source.
- `length_deviation`: per pair, `|target_chars - ratio * source_chars| /
  (ratio * source_chars)`, with one fixed global ratio (target/source characters
  over all matched chapters) so both methods are scored on the same scale. This
  is a plausibility proxy, not ground truth.
- `numeric_anchor`: on 1-1 groups whose source paragraph contains ASCII digit
  tokens, the share where the positional target versus the aligner target
  contains at least one of those tokens. Independent of the aligner's length
  objective, but partial (numbers can be spelled out).
- `cost_ms_per_chapter`: wall time of the method itself, per matched chapter.

## Decision rule (pre-registered)

Adopt if and only if all of the following hold:

1. matched chapter coverage is 100%;
2. at least 20% of matched chapters have a paragraph-count mismatch, so exact
   positional pairing is impossible;
3. the aligner covers 100% of source and 100% of target paragraphs;
4. the aligner has zero monotonicity violations;
5. median relative length deviation is no worse than positional pairing;
6. median cost is below 100 ms per chapter.

Otherwise defer, naming the failing condition.

## Results

| Metric | Positional (current) | Monotone aligner |
|---|---|---|
| Chapters (source/target/matched) | 20/20/20 (100%) | 20/20/20 (100%) |
| Chapters with count mismatch | 20/20 | 20/20 |
| Source paragraphs aligned | 990/990 (100%) | 990/990 (100%) |
| Target paragraphs aligned | 990/1033 (95.84%) | 1033/1033 (100%) |
| Monotonicity violations | 0 | 0 |
| Non-1-1 groups | not representable | 215/830 (25.90%) |
| Pairing disagreement | reference | 182/990 (18.38%) |
| Length deviation, median | 13.10% | 9.02% |
| Length deviation, mean | 34.39% | 12.55% |
| Length deviation, p90 | 61.66% | 25.70% |
| Numeric anchor hit rate (n=41) | 68.29% | 78.05% |
| Cost per chapter (wall clock) | median 0.003 ms | median 9.90 ms, mean 12.55 ms, p90 18.72 ms |

Count mismatch is systematic and directional: every matched chapter has 1 to 4
more target paragraphs than source paragraphs (target total 1033 versus 990).
Positional pairing therefore cannot pair 43 target paragraphs at all, and it
ignores the 25.9% of groups that are genuine merges or splits. The two methods
assign a different target to 18.4% of source paragraphs.

All six pre-registered conditions pass: 100% chapter match, 100% of chapters
with mismatch, 100% source and target coverage by the aligner, zero
monotonicity violations, median length deviation lower than positional
(9.02% versus 13.10%), and a median cost of 9.90 ms/chapter, an order of
magnitude below the 100 ms/chapter ceiling.

## Decision

**ADOPT** `factory.evaluation.alignment.align_paragraphs` as the paragraph-level
pairing method for V-11-derived evaluation and for any future paragraph-level
ratio calibration. The aligner changes alignment materially (18.4% of source
paragraphs) and improves coverage (4.16 points of target coverage plus the
25.9% of groups the index method cannot express) at negligible deterministic
cost.

Scope of the decision:

- Adopted: the aligner is the reference paragraph aligner for evaluation
  harnesses; `scripts/eval_v12_aligner.py` is the reproducible bench.
- Not adopted here: wiring the aligner into ingestion or the production
  translation pipeline. That remains out of scope for this unit and for V-12.
- V-12 as an open question is closed; implementation in production, if ever
  needed, becomes a separate scoped unit.

## Limits and risks

- No human ground truth: the corpus has no paragraph-level reference alignment.
  Length deviation and numeric anchors are proxies. The length metric favours
  the aligner by construction (the DP optimises a length cost); the global
  ratio mitigates but does not remove that bias.
- Numeric anchors are sparse (41 1-1 groups) and numbers are sometimes spelled
  out in English, so the 9.8-point gain is directional, not a precise estimate.
- Single 20-chapter zh to en fan-translation pair. The result does not by itself
  establish behaviour on other language pairs or on human translations.
- Cost is measured on a light local run; wall-clock varies with machine load and
  is reported as median, mean and p90.

## Verification

- Focused unit tests (`test_v12_aligner_eval.py`, `test_alignment.py`,
  `test_parallel_corpus.py`): 30 passed.
- Full suite on `ai`: 1911 passed, 2 skipped.
- `ruff check .` on `ai`: clean. `mypy src/factory`: 170 source files, no issues.
- Determinism: two consecutive `measure` runs are identical on every field
  except wall-clock cost.

## Reproduction

```
uv run python scripts/eval_v12_aligner.py \
  --corpus-dir example \
  --v11-jsonl artifacts/v12-aligner-decision/v11-parallel.jsonl \
  --output artifacts/v12-aligner-decision/v12-summary.json
```

No LLM, no database, no network. The corpus stays untracked.
