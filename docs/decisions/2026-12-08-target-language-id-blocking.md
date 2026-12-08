# Decision: promote target_language_id to blocking when active

Date: 2026-12-08
Status: ADOPT (conditional promotion; off-by-default preserved)
Authorization: operator, 2026-12-08 (all remaining promotion subjects).
Control: `target_language_id` in `factory.qa.generic.check_target_language_id`.
Evidence: `artifacts/probes/target-controls/combined.{json,md}` measured by
`src/factory/evaluation/target_controls.py` / `scripts/eval/measure_target_controls.py`.

## Question

The deterministic output control `target_language_id` (optional `lingua` language
identification behind `generic_lingua_enabled`) was graded `warning` because it
had never been measured with data. The merged V-13 target-controls measurement
now answers the pre-registered promotion rule. Should the control become
`blocking` while active, so a wrong-language segment can trigger the existing
deterministic targeted repair path?

## Evidence

Measurement of 2026-12-08, read-only, no LLM, no database mutation. Combined
corpus: 1010 published negatives (wpilot zh->fr segments plus 20 example zh->en
paired chapters) and fabricated positives (the target is set to the source copy).

| control | severity (measured) | active | negatives | FP | FP rate [95% Wilson] | positives | FN | FN rate [95% Wilson] |
|---|---|---|---|---|---|---|---|---|
| target_script | blocking | yes | 1010 | 0 | 0.0000 [0.0000, 0.0038] | 934 | 0 | 0.0000 [0.0000, 0.0041] |
| target_language_id | warning | yes | 1010 | 1 | 0.0010 [0.0002, 0.0056] | 935 | 0 | 0.0000 [0.0000, 0.0041] |

- Witness (`铁锈湖。` -> `Le lac Tiexiu.` / `Lake Rusty.`): clean on both controls.
- The single `target_language_id` FP is `wpilot.c0012.p00001`, a French
  interjection (`« Aïe, aïe, aïe, aïe, aïe ! »`) misdetected as Catalan.
- A chapter-cluster bootstrap sensitivity of the FP rate gives upper bounds
  [0 %, 0.33 %] FP and [0 %, 0 %] FN, so the low rate survives the clustering.
- `target_script` already met the rule and is already `blocking`; it is not
  changed or demoted by this decision.

## Rule (pre-registered in target_controls.py before the run)

Promote when, with the control active: at least 20 negatives and 20 positives,
witness clean, FP point estimate <= 5 %, FP Wilson 95 % upper bound <= 10 %,
FN point estimate = 0, FN Wilson 95 % upper bound <= 5 %. The measured values
pass every condition for both controls.

## Decision

`target_language_id` is `blocking` **when active**, that is when
`generic_lingua_enabled=true` and `lingua` is installed and the target language
is supported. Its severity is computed from the actual active state inside
`check_target_language_id`:

| state | passed | severity | routing effect |
|---|---|---|---|
| inactive: flag off (`generic_lingua_enabled=false`, default) | yes | warning | unchanged, inert, signals nothing |
| inactive: `lingua` missing (flag on or off) | yes | warning | unchanged, inert |
| inactive: unsupported target language | yes | warning | unchanged, inert |
| active, clean | yes | blocking | accepted |
| active, wrong language | no | blocking | `repair` via the existing route/`repair_targets` path, localized to the named segment ids |

A `target_language_id` failure now joins the same deterministic repair path as
the other blocking controls: it names its suspect `segment_ids`, so
`factory.qa.routing.route` returns `repair` and `repair_targets` re-translates
only those segments. The repair loop is bounded by `repair.MAX_REPAIR_ATTEMPTS`
(2 rounds) in the pipeline; a failure that names no segment degrades to a
warning and targets nothing, so the control can never repair the whole window or
loop indefinitely. `target_script` stays `blocking` and is unchanged.

## Known false positive (documented, not hidden)

`wpilot.c0012.p00001` is a genuine French interjection misdetected as Catalan
and is flagged by the active control. It is a real FP of the detector, kept
visible in the measurement sample (`fp_sample`). At 1 FP / 1010 (0.099 %,
Wilson upper 0.56 %) it is far under the 5 % point and 10 % upper bounds and
does not block the promotion. When active, such an interjection segment is a
localized blocking hit and can enter targeted repair; that cost is accepted and
bounded by the rate above.

## Rollback

Set `generic_lingua_enabled=false` (admin setting, default). The control returns
to its inert `warning` state immediately and triggers no repair. No code change,
no migration. The flag is recorded in the `ThresholdSet` fingerprint, so any
comparison across the flip is already versioned.

## Limits

- The measurement positives are fabricated untranslated copies, not independent
  human translations; the FP side uses real published translations.
- One detector (`lingua`) and its fixed confidence floor (0.5); short segments
  and interjections are the residual FP source.
- The decision is conditional on activation; it says nothing about the
  control's behavior while inactive.

## Verification

- `tests/unit/test_generic.py`: default-off unchanged (warning), flag alone is the
  gate, active promotion blocks, active pass accepts, missing-`lingua` unchanged,
  unsupported target language inert, documented wpilot interjection FP visible,
  no effect on `target_script` or any other generic check, severity visible in
  the serialized check (`model_dump`), and an active failure routes only its
  named segment ids.
- `tests/unit/test_routing.py`: an unnamed blocking failure targets nothing and
  only named/risk segments are ever repaired (bounded loop).
- `tests/unit/test_flag_reasons.py`: the persisted severity drives the review
  flag level (`blocking` for an active failure, `warning` otherwise).
- `tests/eval/test_target_controls.py`: active measurement reports severity
  `blocking` for `target_language_id`; `target_script` unaffected.
- Targeted pytest (398 passed, 1 skipped: real `lingua` absent) and `ruff` /
  `mypy` on the changed modules: see the unit report.

## Reproduction

```
# zh->fr published segments (JSONL: source, target)
uv run python scripts/eval/measure_target_controls.py \
  --jsonl <wpilot-zh-fr.jsonl> \
  --source-language zh --target-language fr \
  --json-out artifacts/probes/target-controls/wpilot-zh-fr.json

# zh->en paired chapters
uv run python scripts/eval/measure_target_controls.py \
  --parallel-source <zh.epub> --parallel-target <en.epub> \
  --source-language zh --target-language en \
  --json-out artifacts/probes/target-controls/example-zh-en.json

# pool into one bound
uv run python scripts/eval/measure_target_controls.py \
  --combine artifacts/probes/target-controls/wpilot-zh-fr.json \
            artifacts/probes/target-controls/example-zh-en.json \
  --json-out artifacts/probes/target-controls/combined.json \
  --markdown-out artifacts/probes/target-controls/combined.md
```

No LLM, no database, no network. The archived `combined.json` records the
severity observed at measurement time (`warning`); the promotion is the code
change in this unit, not a rewrite of the historical artifact.
