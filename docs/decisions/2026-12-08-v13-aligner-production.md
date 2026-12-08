# V13: aligner production wiring

Date: 2026-12-08
Status: partial completion by design; translation-pipeline wiring blocked
Branch: feat/aligner-production-v13

## Gap

The V-12 monotone paragraph aligner (`factory.evaluation.alignment`) is adopted
for evaluation only. No production path consumed it: the translation pipeline is
keyed by stable segment IDs and the whole-chapter free-text route was evaluated
and rejected (D-CH1, prompt-test campaign of 01/11). Wiring the aligner into
translation would therefore require switching to that route or re-accepting
free-text output, which changes `translation_key`/`context_hash` inputs and is a
product decision (quality, cost, provenance) that this unit must not force.

## Safe step delivered

The aligner is wired into a production **read-only** measurement path:

- `factory.evaluation.alignment.validate_alignment` turns empty or infeasible
  input into an explicit `degraded=True` result with a stable reason instead of
  an exception.
- `factory.evaluation.alignment_probe` aligns two versions of the same work by
  chapter and reports source/target coverage, merge/split groups and degraded
  chapters. It is exposed as `translate-factory probe alignment-coverage`.
- The shared probe result contract lives in `factory.evaluation.probe_types`
  (standard library only), so the probe loads neither the translation, LLM,
  config nor database layer, directly or transitively. A fresh-interpreter test
  asserts that boundary.

## Hash impact

None. No prompt, model role, `context_hash`, `translation_key`, cache key,
database schema or stored translation is touched. The probe is read-only and
requires an explicit command; no default pipeline behavior changes.

## Limits

- The probe measures alignment, not translation quality. A length-based DP has
  no human ground truth; the V-12 decision report documents that limit.
- Paragraph units are V-12 units (non-empty lines, stripped). They are not a
  substitute for the source segment IDs used by production.
- Translation-pipeline wiring remains an explicit blocker pending a product
  decision; it is not silently implemented behind a flag.
