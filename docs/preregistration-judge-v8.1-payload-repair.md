# Preregistration - judge v8.1: payload repair (latent v7 defect)

- Unit: `judge-v8.1-repair`
- Branch: `feat/judge-v8.1-repair`
- Freeze date: 2026-12-05, before the first LLM call of v8.1. The exact
  freeze time is that of the commit of this document; this commit is inscribed in the
  repair manifest before any call.
- Status: experimental repair protocol only. No production change,
  no model registered, no LLM call in this unit. The production judge
  remains `deepseek/deepseek-v4.1-flash-1017`, in advisory opinion
  only (D-J27, D-J30). J9/R1 remain open.

## 0. Scope and relation to protocol v8

This document does not replace `docs/preregistration-judge-confidence-v8.md`
(hereinafter "protocol v8"), which remains frozen and unchanged. It adds a
**payload repair** made necessary by a latent defect of the v7 payloads,
discovered after the v8 run (D-J31).

- Protocol v8 remains the reference for the hypothesis, the severity grid,
  the acceptance section, the model, the guard, the bins, the seeds, the
  populations and the metric code.
- v8.1 changes **only** the content of the source block of the payloads of the affected
  batches. The prompt, the thresholds, the populations and the metrics are
  identical.
- In case of conflict between this document and protocol v8, protocol v8
  prevails, except for the payload repair explicitly described here.
- The v8 run is `run_invalide` (D-J31): it is not reinterpreted. v8.1 is a
  new run, with its own artifacts, which replays only the repaired payloads
  and reuses the unaffected v8 results.

## 1. Latent defect

The v7 prompt defines the window to evaluate as the **union** of the source
identifiers and the identifiers of the candidate translation. In the frozen v7
payloads, the block `== FENETRE SOURCE (a traduire) ==` rendered a source line
for only **83 of the 100 identifiers** of the panel. In **11 of the 40 batches** of the panel,
at least one identifier present in `== TRADUCTION CANDIDATE ==` was absent
from the source block ("candidate-only" segment).

The model then omitted these identifiers in `segment_acceptance`. Since
`ParsedOutput.valid` is all-or-nothing, a single omitted entry invalidates the entire
pass. The 17 candidate-only identifiers brought down 25 segments to 0/3
(12 test, 13 dev), which triggers the exclusion rule at 5 % (19.67 % on the
test) and makes the v8 run `run_invalide`.

The defect was latent in v7: v7 already flagged issues on the candidate-only
identifiers, but it had no per-segment coverage rule, so the omission did not
change the verdict of the pass.

The challenge and enriched batches have no candidate-only segment.

## 2. Frozen fix

For each affected batch, the source block is completed with the missing source
lines, read from a read-only copy of the pilot database
`<remote-workspace>/wt-main-ed3e86bd42/pilot.db` (table `segments`,
columns `id`, `source_text`, `source_hash`, `type`).

Insertion rule, frozen before any call:

1. identify the **candidate-only** identifiers of a batch: identifiers
   present in the block `== TRADUCTION CANDIDATE ==` and absent from the block
   `== FENETRE SOURCE (a traduire) ==`;
2. read for each of them `source_text`, `type` and `source_hash` in the read-only
   copy of the pilot database;
3. verify `sha256(source_text.encode("utf-8")) == segments.source_hash`;
   any inconsistency closes the run with an error (no payload written);
4. insert a line `[<id>|<type>] <source_text>` per missing identifier,
   in increasing order of the `Sxxxx` identifiers: each line is placed
   before the first existing source line whose numeric identifier is
   greater, otherwise after the last existing source line. The existing
   lines keep their relative order;
5. rewrite only the payloads of the affected batches.

Frozen consequences:

- exactly **33 payloads** change (11 batches x 3 passes);
- the **456 unaffected payloads** are **byte-for-byte identical**;
- **17 source lines** are inserted in total;
- the source block then covers all the candidate-only identifiers, therefore all
  the identifiers expected from `segment_acceptance`;
- no prompt text changes, no threshold changes, no population
  changes.

## 3. Exact inventory of the 17 segments and 11 lots

Distribution: **9 identifiers in test** (6 batches) and **8 in dev** (5 batches).
Three are Opus `repair`: **2 in test** and **1 in dev**.

Batch `6e79df4f9cefb3f4` (dev):
- `wpilot.c0018.p00044`; flagged; narration;
  sha256 `517556c1fca61bdfafe97ef6d64649e7011ff5896b911845d6659f9aace3e3eb`

Batch `de8856eb93ca4561` (dev):
- `wwitness.c0003.p00012`; accepted; narration;
  sha256 `ae66e1457db613c6ae81523ee9e572b79c7635bd421960f0e688ef712dd05860`
- `wwitness.c0003.p00014`; flagged; narration;
  sha256 `dde6d5b8ab51d5588dd35dd699be1538890188d6840c6e90cfc74dba2856827b`
- `wwitness.c0003.p00017`; flagged; dialogue;
  sha256 `48e53d37676c3c25b173c4c047e4ef9b9560c09b25a3a0780b1e0d3d2293f22c`

Batch `77cf7070002ab577` (test):
- `wwitness.c0001.p00026`; accepted; dialogue;
  sha256 `827fd88d62ec004c511439baf4d0ea78c13ef5fa71eba3e67c26322285fdda2a`
- `wwitness.c0001.p00031`; flagged; dialogue;
  sha256 `641144a7393ae47dedb42aee94233f79653443d8e6a7cb6ac985b25a08def281`

Batch `8c819328ebeb5eff` (test):
- `wwitness.c0001.p00057`; flagged; dialogue;
  sha256 `6f491c2c6805c53ee348becde30e5a65703cd97733db8146e3b180c6db5421f7`
- `wwitness.c0001.p00059`; flagged; dialogue;
  sha256 `350ec9c76627f290398c0c4d7b440514246907bb33d99560f5d896b6c9bbfce0`

Batch `6d495707d5c48879` (dev):
- `wwitness.c0003.p00031`; accepted; narration;
  sha256 `a2d000f527b34cc570f51e8abc4d3edc5c21899add381ab86d330ea31234bde4`
- `wwitness.c0003.p00033`; accepted; narration;
  sha256 `ab22d6093ade00209e66fda18cfb2295207a6b017b3c3f8752078a5fc9b86368`

Batch `14cf5e3457e91708` (test):
- `wwitness.c0002.p00015`; **repair** (major); dialogue;
  sha256 `811c79b719bd59e30d748365634719aaa2771f00e99fb86a96bc112048520f17`

Batch `5fe9ce66112eeb3a` (test):
- `wwitness.c0001.p00087`; accepted; narration;
  sha256 `ea6ffedaea0c7f1f0526b2b78145596c09cbcc7770d474b3c326104f82d56459`
- `wwitness.c0001.p00091`; accepted; narration;
  sha256 `a48d63bd6245173843cbab4df70c594324b86637c3f41f1890edb9cfa0faf1d0`

Batch `e3cd209b27a8b33c` (test):
- `wwitness.c0001.p00027`; accepted; dialogue;
  sha256 `3ce0ac79475c1f61c30a4c1dfd0859984e3cff5eff14d2c958b9e0d435e8aae1`

Batch `2be9d1e2ff2fc0ed` (test):
- `wwitness.c0002.p00004`; **repair** (major); narration;
  sha256 `eeee521976be35222ebc8c9eb9a361045a507346c18a7a7ab38126eeca36cfb4`

Batch `e70246d2d9d714fb` (dev):
- `wwitness.c0003.p00016`; flagged; dialogue;
  sha256 `14f51393cfe90b4225bc5d6de5ee8a55550fa476e69fcc722cee4295ad6ae73c`

Batch `656d3e85728b2767` (dev):
- `wpilot.c0015.p00043`; **repair** (major); dialogue;
  sha256 `826a1c448a51d053e86a20e4edb8e271f539c5a40811a24a540e743dc14e2fc8`

Frozen input artifact hashes:

- v8 prepared payloads (input of the repair):
  `dcf52c427ccd051a90b86a0a68f48d612c8157074cc177637ca737fad275751a`
- v8 prompt:
  `ee36508fd98ccf82216894676ecd48f9c0b5cba3f65772d1a099ea90e5e1417e`
- v7 prompt:
  `90196345c1fc5b2f75446985a65ab878590a0b845cfdb42e516ddaec18520999`

## 4. Unchanged populations

Identical to protocol v8:

| Set | n | Opus repairs | affected identifiers | affected repairs |
|---|---:|---:|---:|---:|
| test | 61 | 3 | 9 | 2 |
| challenge | 32 | 6 | 0 | 0 |
| panel_dev | 39 | 2 | 8 | 1 |
| enriched | 587 | 18 | 0 | 0 |

The Opus labels, the dev/test folds, the batch composition and the union
rule of the diagnostic dev (`panel_dev` + `enriched`) do not change. No
case is added, removed or re-labeled.

## 5. Frozen execution plan

1. Rebuild the **489** v8 payloads with the source block repair.
   Verify: 33 payloads changed, 456 byte-for-byte identical, 17 lines
   inserted, `network_calls=0`.
2. Discard **all** the v8 results of the 11 affected batches, including the passes
   that had succeeded. Keep the **456** unaffected v8 results.
3. Replay **only the 33 repaired payloads** (11 batches x 3 passes), with the
   v8 prompt, the model, the backend, the temperature, `max_tokens`, the schema,
   the seeds and the 3 frozen passes.
4. Merge the 456 kept results and the 33 new ones, then score with
   the **same metric code** as v8, without modification.
5. **Exactly 33 paid calls** are expected. No other call.

The merge must exclude the old results of the 11 affected batches, including
the successful passes, and keep only the new results of these batches. An
affected batch therefore cannot mix old and new passes.

## 6. Budget

- Observed v8 cost: `1.16308054 USD` for 489 calls, i.e. about
  `0.0024 USD/call`.
- Expected v8.1 cost: 33 x 0.0024 = **about 0.08 USD**.
- Hard cap: **5 USD**. Stop at **80 % = 4 USD**; beyond, stop and report
  BLOCKED with the cost and the remaining calls.
- No second annotator. `v8-B` runs only if the primary verdict is
  `inconclusif_calibration`, as frozen in v8.
- No model registration, no tariff change.

## 7. Guardrails and stop rules

- This document is committed **before** the first v8.1 call; the hash of the commit
  is inscribed in the repair manifest.
- The hash of the repaired payloads and the source hash of each of the 17 segments are
  recorded in the repair manifest.
- The run is executed **only once**, without tuning, without selective resume
  and without replaying the unaffected batches.
- If a repaired batch still omits entries, or if the 3/3 coverage is
  `< 0.95` on the test or the challenge, the result is `run_invalide` or
  negative and the run stops; no adjustment is made.
- No selection driven by the test or challenge cases: the fix
  is determined by the payload defect, not by the labels.
- Protocol v8 is not edited; any modification is a new
  experiment.
- No merge, no production change, no write to the production
  database, no LLM call in the repair unit.

## 8. Success criteria

Identical to protocol v8:

- guard: `major kappa >= 0.30` AND `ECE acceptance <= 0.10` AND `BSS > 0` on
  the test **and** the challenge; on the test, lower bound of the 95 % CI of the
  BSS `> 0`; on the challenge, BSS `> 0` and CI reported;
- unchanged populations (test 61, challenge 32, panel_dev 39, enriched 587;
  repairs 3/6/2/18);
- report with CI, reliability tables, prevalence floors, coverage,
  exclusions, P1 to P6 and cost;
- no automatic promotion: passing the guard remains necessary but
  not sufficient and requires an explicit operator decision.

## 9. Integrity: elements frozen after this commit

Can no longer change after the commit of this document:

- protocol v8 and its hash;
- the text and hash of the v8 prompt;
- the model `deepseek/deepseek-v4.1-flash-1017`, the provider `openrouter`
  and the backend `bk_f00815c91768`;
- `temperature=0.0`, `max_tokens=65536`, the strict schema, the 3 passes, the
  concurrency and the seeds (`20261203`, offsets `+1000`, `+2000`, `+3000`);
- the bins, the definitions of kappa, ECE, BSS, `p_med` 3/3 and the coverage
  rule;
- the populations, the Opus labels and the hashes of the frozen inputs;
- the guard and its interval rule, the `v8-B` rule, the budget caps;
- the 17 identifiers, the 11 batches, the 17 source texts and their hashes, the
  insertion rule of section 2;
- the 456 unaffected payloads and the metric code.

Any modification after this commit is a **new experiment**, with a
new document, a new commit and a new manifest.

## 10. Out of scope and non-actions

- No modification of `src/`, `prompts/`, `webui/`, the migrations, the
  production configuration or `.env`.
- No LLM call in the repair unit.
- No write to the production database; the pilot database is read
  only.
- No new human label, no second annotator.
- No merge, no deployment, no closing of J9/R1.
