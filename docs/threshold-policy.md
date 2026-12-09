# Preregistered threshold policy

This document sets the discipline rule for pipeline thresholds and the procedure
for recording a change. It complements the `docs/plan.md` doctrine, section
2.1 (preregistration, dev/test calibration, versioning), without replacing it.

## 1. Rule

A threshold that decides QA routing, the score, the deterministic checks, the
judge, the audit or ingestion cannot change silently.

Any modification of a recorded constant requires **two** elements:

1. an update of the versioned registry `config/thresholds.json`;
2. an existing preregistration artifact, referenced by the registry.

The `scripts/check_thresholds.py` check is deterministic, offline, and does not
import the `factory` package: it reads the constants by AST analysis. It fails
if a value in the code no longer matches the registry, if the registry value
changes without a recorded change, or if the preregistration artifact is
missing.

The check modifies no value and changes no production behavior. It reports and
blocks in continuous integration.

## 2. Registry file

`config/thresholds.json` contains:

- `schema_version`: format version, currently `1`;
- `baseline_digest`: canonical SHA-256 fingerprint of all the
  `baseline_value`, to detect an edit of a reference value;
- `thresholds`: list of the monitored thresholds;
- `changes`: list of the accepted changes.

All the paths of the registry (`source`, `provenance.artifact`,
`changes[].preregistration`) are relative to the repository root. An absolute
path or one that escapes the repository is refused by the check.

Each `thresholds` entry carries:

| Field | Role |
|---|---|
| `id` | stable and unique identifier of the threshold |
| `group` | logical group; several locations may share a group (for example a constant and the corresponding `Settings` default) |
| `kind` | nature: `blocking`, `warning`, `score`, `routing`, `judge`, `calibration`, `selection`, `structural` |
| `source` | source file, relative to the repository root |
| `symbol` | name of the constant or of the `Settings` field |
| `value` | current recorded value |
| `baseline_value` | preregistered reference value; **never modify it** |
| `provenance.decision` | decision or batch identifier (for example `B-8`, `G-2`, `D-J10`) |
| `provenance.artifact` | document that carries the provenance (for example `docs/plan.md`) |

Each `changes` entry carries:

| Field | Role |
|---|---|
| `group` | logical group of the modified threshold |
| `previous_value` | value before the change |
| `value` | new value |
| `decision` | decision or batch that authorizes the change |
| `preregistration` | path of the preregistration artifact, relative to the root |

The entries of the same group must have the same `value` and the same
`baseline_value`. The sequence of changes of a group must start from
`baseline_value`, chain each `previous_value` on the previous `value`, and end
on the current `value` of the registry.

## 3. Recording a change

The procedure applies before any measurement that would justify the new
threshold.

1. **Preregister the protocol.** Write a document in `docs/` (for example
   `docs/preregistration-<sujet>.md`) before any call or any measurement. The
   document fixes the hypothesis, the development set, the disjoint test set,
   the metric, the stopping rule and the budget. It must not be chosen after
   looking at the test set.
2. **Modify the constant** in the source code, without changing the other
   thresholds.
3. **Update the registry**: keep `baseline_value`, write the new `value` on all
   the entries of the group, then add an entry in `changes` with
   `previous_value`, `value`, `decision` and `preregistration`. Do not modify
   `baseline_digest` for an existing threshold: this fingerprint covers the
   reference values and must change only when a new threshold is added (see
   section 5).
4. **Verify**:

   ```sh
   python scripts/check_thresholds.py
   ```

   The check must print `OK` and exit with code `0`.

5. **Run the usual tests and checks** on the remote machine `ai` in accordance
   with `.kilo/rules/remote-build-and-test.md`.

Example of a change for the `confidence_threshold` group:

```json
{
  "group": "confidence_threshold",
  "previous_value": 0.6,
  "value": 0.75,
  "decision": "B-8 / D-J10",
  "preregistration": "docs/preregistration-confidence.md"
}
```

The `baseline_value` remains `0.6` in the group entries: it identifies the
preregistered starting value, not the current value.

## 4. Returning to an earlier value

A rollback is a change like any other: it requires a new preregistration
artifact and a new entry in `changes` whose `previous_value` is the current
value and `value` the restored value. Never delete a previous change from the
registry.

## 5. Adding a new threshold

A new threshold that influences a production decision must be added to the
registry with:

- its `id` and its `group`;
- its `kind`;
- its `source` and its `symbol`;
- its initial `value` and `baseline_value` (identical);
- its provenance (decision or document).

The check does not guess unregistered constants: the exhaustiveness of the
registry is a review responsibility. An unregistered threshold is not protected
by this policy.

Adding a new threshold modifies the list of identifiers: `baseline_digest` must
then be recomputed with the canonical formula (JSON object
`{id: baseline_value}`, sorted keys, SHA-256). However, `baseline_digest` must
never be recomputed for an existing threshold whose `baseline_value` has been
modified: that would be an attempt to bypass immutability.

## 6. Scope and limits

The registry covers the thresholds of the versioned code: constants of
`src/factory/` and typed defaults of `Settings` in `src/factory/config.py`.

Are not covered by this check:

- the values modified at runtime by the webui admin (database);
- the thresholds specific to a prompt or to a non-versioned artifact;
- the structural bounds that do not decide a QA verdict.

A threshold modification in the database remains subject to the `docs/plan.md`
doctrine, section 2.1, and to `ThresholdSet` traceability; it is not visible to
this code check.

## 7. Continuous integration

The check is designed for a deterministic run, offline:

```sh
python scripts/check_thresholds.py
```

Exit code:

- `0`: compliant registry;
- `1`: missing registry, invalid registry, unregistered value, change without
  artifact or inconsistent chain of changes.

The associated tests cover the unchanged registry, the unrecorded change, the
recorded change with artifact and the missing artifact.