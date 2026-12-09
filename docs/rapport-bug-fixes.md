# Bug fixes report - Webui translation pipeline

- **Analysis date:** 26/10/2026
- **Fix date:** 26/10/2026
- **Scope:** Webui React front end, FastAPI API, `JobManager`, local translation
  pipeline, review, invalidation, export and Temporal workflows.
- **Method:** static review of the code and tests, then complete fix with
  non-regression tests (section 7).
- **Status:** 15 anomalies identified - **15 fixed**, each covered by a
  test that fails on the described behavior and passes after the fix. The fix plan
  below (priorities, criteria) is kept as a trace; the applied fixes are summarized in section 7.

---

## 1. Summary

| ID | Priority | Anomaly | Main impact |
|---|---|---|---|
| BF-01 | High | Temporal pause does not stop translation | LLM calls and billing after a displayed pause |
| BF-02 | High | Temporal ignores `only_chapters` and `force` | Translation of the whole work or force without effect |
| BF-03 | High | A partial pre-pass is taken for a complete pre-pass | Translation of the corpus with an incomplete bible |
| BF-04 | High | Forced re-translations are published `accepted` without QA | Bypass of the checks and of the editorial routing |
| BF-05 | High | Job locks are incomplete and non-atomic | Concurrent dependent stages, double executions |
| BF-06 | High | Review bypasses the orchestrator guards | Concurrent overwrites, mutations on an archived work |
| BF-07 | Medium | Several local stages do not honor the pause | Pause without effect then job marked `done` |
| BF-08 | Medium | "Relaunch" ignores the currently displayed options | Execution with old parameters |
| BF-09 | Medium | `stopping` is not considered active by archive and purge | Mutation or deletion during an external stop |
| BF-10 | Medium | QA is visible only on the first segment of a window | QA absent from review and extra LLM judgments |
| BF-11 | Medium | Invalidation checks only one hash per chapter | Stale segments not detected after targeted re-translation |
| BF-12 | Medium | Translation editing has no version check | Loss of modifications and overwrite of a recent version |
| BF-13 | Medium | The next recommendation suggests export after a partial run | Export presented as the next step of an incomplete work |
| BF-14 | Medium | An invalid chapter filter widens the run to the whole work | Unintentional cost and execution volume |
| BF-15 | Medium | The cost per work omits several production runs | Underestimated metrics and extrapolations |

### Directly threatened invariants

- **Invariant 2 - the bible decides before translation:** BF-03 and BF-05.
- **Invariant 5 - two-stage QA:** BF-04 and BF-10.
- **Invariant 6 - invalidation and idempotency:** BF-02, BF-05 and BF-11.
- **Invariant 9 - usable provenance and cost:** BF-12 and BF-15.

---

## 2. Anomalies with high impact

### BF-01 - Temporal pause does not stop translation

**Finding.** `JobManager.pause()` persists the `paused` status then sends the signal
Temporal. The signal, however, only sets `BookWorkflow._paused`. The Webui
launches the workflow with `gate=False` by default and the loop only consults this state
when `gate` is active or during a budget pause.

**Evidence:**

- `src/factory/orchestration/manager.py:241-267` - status change and signal;
- `src/factory/orchestration/temporal.py:104-115` - `gate` false by default;
- `src/factory/temporal/book_workflow.py:53-59` - `pause`/`resume` signals;
- `src/factory/temporal/book_workflow.py:115-133` - wait conditioned by `gate` or
  the budget.

**Impact.** The UI displays "paused" while the following arcs continue to be
translated and billed, until the job completes.

**Test gap.** `test_temporal_pause_resume_stop_signals` uses a
`FakeTemporal` and only checks the emission of the signals, not the effective stop of the
activities (`tests/orchestration/test_manager.py:626-640`).

**Fix criterion.** After a pause requested from the Webui, no new batch
of arcs must start before the resume. The persisted status, the signals and
the real progress must remain consistent.

**Non-regression test.** Real Temporal test with several batches, `gate=False`, a
pause between two batches and an assertion on the absence of new activities before
`resume`.

---

### BF-02 - Temporal ignores `only_chapters` and `force`

**Finding.** The options are read only by the local `run_translate_stage()`. When
`params["temporal"]` is true, `JobManager` branches to `_run_temporal()` before this code.
The workflow receives the work, all its arcs, the concurrency and `gate`, but neither the list of
chapters nor the force indicator.

**Evidence:**

- `src/factory/orchestration/stages.py:228-253` - options of the local path;
- `src/factory/orchestration/manager.py:138-145` - Temporal branch;
- `src/factory/orchestration/temporal.py:104-115` - parameters passed to the workflow;
- `src/factory/orchestration/temporal.py:117-145` - construction of all the arcs;
- `webui/src/pages/WorkPage.tsx:347-355` - options actually proposed by the UI.

**Impact.**

- a request limited to chapter 2 can translate the whole work;
- a forced re-translation becomes a classic idempotent translation and may do nothing
  again;
- the real cost can far exceed the expected cost.

**Fix criterion.** Temporal mode must either implement exactly the same
semantics as local mode for these options, or explicitly refuse their
combination. No parameter accepted by the UI must be silently ignored.

**Non-regression tests.** Verify the activities actually launched with
`only_chapters=[2]`, then verify that a run `force=true` actually re-translates the
requested chapters.

---

### BF-03 - A partial pre-pass is taken for a complete pre-pass

**Finding.** `run_prepass_stage()` samples the work with `chapters`, then freezes the
bible as after a complete pre-pass. The manifest does not keep the chapter
coverage. The full pipeline decides to skip the pre-pass only from the
existence and date of a frozen manifest.

**Evidence:**

- `src/factory/orchestration/stages.py:186-207` - sampling before the pre-pass;
- `src/factory/prepass/pipeline.py:337-379` - freeze without coverage information;
- `src/factory/orchestration/manager.py:174-201` - criterion `_prepass_frozen_after`.

**Reproduction scenario.**

1. launch a pilot pre-pass on 20 chapters;
2. then launch the full pipeline;
3. the complete pre-pass is skipped;
4. the other chapters are translated with a bible built on the first 20.

**Impact.** Incomplete terminology, summaries and entity detection on the rest of
the work, in contradiction with invariant 2.

**Fix criterion.** The freeze and the "already done" criterion must distinguish a
complete pre-pass from a sampled pre-pass and verify that the existing coverage
suffices for the requested run.

**Non-regression test.** Pre-pass on a subset of a work of several
chapters, then full pipeline: the missing coverage must be extracted and the complete
bible frozen before translation.

---

### BF-04 - Forced re-translations are published `accepted` without QA

**Finding.** `retranslate_segments()` calls `repair_window()` then publishes each
result with `status="accepted"`. It runs neither the deterministic checks, nor the
judge, nor the `accepted/flagged` routing.

**Evidence:**

- `src/factory/translation/pipeline.py:1909-2072` - unconditional publication;
- `src/factory/orchestration/stages.py:242-253` - use by `force` mode;
- `src/factory/web/routers/review.py:897-950` - use by the segment/chapter
  review.

**Impact.** A text that would have been reported for omission, residual source script,
incorrect term or fluency problem is presented as accepted. The summary also forces
`total_flagged=0`.

**Test gap.** The segment re-translation test currently expects a single
LLM call and an `accepted` status (`tests/web/test_review.py:301-316`); it therefore ratifies
the QA bypass.

**Fix criterion.** Any new published machine translation must go through the
same QA and the same routing as the normal pass, whatever its entry point.

**Non-regression test.** A re-translation whose judge reports a blocking
or significant problem must produce the expected QA results and a `flagged` status, never an
automatic `accepted`.

---

### BF-05 - Job locks are incomplete and non-atomic

**Finding 1 - missing dependencies.** Only jobs of the same stage and the full pipeline
conflict. A pre-pass can therefore run during a translation and an export
during a translation.

**Evidence:** `src/factory/orchestration/manager.py:83-90`.

**Finding 2 - non-atomic verification.** The check of active jobs then the insertion
of the new job are two separate operations. Two simultaneous requests can read
the absence of conflict before the first commit, then insert two incompatible jobs.
No SQL constraint protects this invariant.

**Evidence:** `src/factory/orchestration/manager.py:124-169`.

**Impact.**

- translation with a bible being modified;
- export of a partially translated state presented as the last successful export;
- double translations and overwrites of open rows, notably with two tabs,
  two clients or CLI + Webui.

**Test gap.** A test currently expects a pre-pass and a translation to
be able to work together (`tests/orchestration/test_manager.py:746-763`). This test
will have to be aligned on an explicitly safe conflict matrix.

**Fix criterion.** Define the dependencies between stages and make the acquisition
of the lock atomic between processes. Concurrent accesses must not rely on a
simple in-memory state or an unprotected read/insert sequence.

**Non-regression tests.**

- two simultaneous launches of the same stage: a single job accepted;
- pre-pass + translation and translation + export: conflict or demonstrated isolation;
- same scenarios from two managers/processes sharing the database.

---

### BF-06 - Review bypasses the orchestrator guards

**Finding.** The re-translation of a segment and that of a chapter with `force=true`
directly build an LLM gateway and call `retranslate_segments()`. These
paths do not go through the guards of `create_job()` and, for the forced path, not through
`manager.start()`.

**Evidence:**

- `src/factory/web/routers/review.py:882-951` - direct re-translation paths;
- `src/factory/web/routers/works.py:34-44` - direct export without archiving check.

**Missing guards.**

- presence of a translation or an active pipeline;
- `archived_at` state of the work;
- operator budget safeguard applied by `create_job()`.

**Impact.**

- overwrite of translations while a pipeline writes;
- LLM calls and mutations on an archived work;
- bypass of the manual budget pause from the review.

**Fix criterion.** Centralize the authorizations and execution guards so that
all entry points apply the same rules, without depending on the button used
in the UI.

**Non-regression tests.**

- re-translation during an active pipeline: refusal or explicit coordination;
- re-translation and new export on an archived work: refusal;
- re-translation during an operator budget pause: refusal without LLM call.

---

## 3. State, QA and parameter bugs

### BF-07 - Several local stages do not honor the pause

**Finding.** Only the pre-pass and the translation actually receive
`ctx.checkpoint`. The ingestion, audit, export and bench stages have none. After the
return of the runner, `_run_local()` systematically marks the job `done`.

**Evidence:**

- ingestion: `src/factory/orchestration/stages.py:137-165`;
- audit: `src/factory/orchestration/stages.py:367-414`;
- export: `src/factory/orchestration/stages.py:509-555`;
- bench: `src/factory/orchestration/stages.py:622-650`;
- transition to `done`: `src/factory/orchestration/manager.py:494-495`.

**Impact.** A pause requested during one of these stages does not suspend its execution
and may simply end with `done`. In a full pipeline, it can
possibly only act at the checkpoint of the next stage.

**Fix criterion.** Each long stage must offer cooperative pause/stop points and
finalization must recheck the requested state before writing `done`.

**Non-regression test.** For each stage, block a unit, request the pause,
then verify that the progress stops at the expected boundary and that the resume does not
duplicate any work.

---

### BF-08 - "Relaunch" ignores the currently displayed options

**Finding.** When the last job of a stage is `done`, the Webui proposes only
`relaunch(job)`. This action calls `/jobs/{id}/rerun`, which copies the old
`job.params`. The fields yet editable in `stageOptions` are not sent.

**Evidence:**

- `webui/src/pages/WorkPage.tsx:635-650` - only action proposed for a finished job;
- `src/factory/orchestration/manager.py:353-374` - copying of the old parameters.

**Scenario.** After a finished translation, check "force" and choose chapter 2,
then click "Relaunch", replays the old parameters. If the old job did not have
`force`, the new execution may re-translate nothing.

**Fix criterion.** Clearly distinguish "replay with the original parameters"
and "launch with the displayed parameters", then propose the path corresponding to
the user.

**Non-regression test.** Modify `force` and `only_chapters` after a finished job and
verify the parameters actually received by the new job.

---

### BF-09 - `stopping` is not active for archive and purge

**Finding.** The manager deliberately includes `stopping` in `ACTIVE_STATUSES`, because an
external process may still write. The routers, however, only consider
`pending/running/paused` as active.

**Evidence:**

- `src/factory/orchestration/manager.py:44` - active statuses of the manager;
- `src/factory/web/routers/works.py:107-109` - `active_jobs` exposed to the UI;
- `src/factory/web/routers/works.py:417-421` - archiving;
- `src/factory/web/routers/works.py:506-511` - purge.

**Impact.** A work can be archived then purged while an external stop is
still in progress, despite the lock kept by the manager.

**Fix criterion.** Use a single server-side definition of active statuses for
the locks, the display, the archiving and the purge.

**Non-regression test.** A CLI or external job in `stopping` must block the archiving
and the purge until its terminal state.

---

### BF-10 - QA is visible only on the first segment of a window

**Finding.** The translation computes the QA for the whole window but attaches the two
results only to `final_row_id`, corresponding to the first segment. The review
then reloads the QA with the current translation ID of each segment.

**Evidence:**

- `src/factory/translation/pipeline.py:872-898` - attachment to the first segment;
- `src/factory/web/routers/review.py:104-110` - loading by `translation_id`;
- `src/factory/web/routers/review.py:135-174` - exposure in the segment list.

**Impact.**

- all segments except the first appear without check nor verdict;
- a human proposal on these segments can needlessly trigger a new
  LLM evaluation of the reference translation, since the existing QA is not
  found.

**Fix criterion.** Window storage can remain anchored, but the review API
must resolve the shared QA and associate it with all the concerned segments.

**Non-regression tests.**

- a window of two segments exposes its QA on both review rows;
- a proposal on the second segment reuses the reference QA when it is
  applicable, without a new baseline judgment call.

---

### BF-11 - Invalidation checks only one hash per chapter

**Finding.** `find_stale_chapters()` selects a single `context_hash`, that of the
translation with the largest `attempt`, then compares it to the current hash of the chapter.
A targeted re-translation can, however, produce a new hash on a segment while
leaving the other segments at the old hash.

**Evidence:**

- `src/factory/audit/invalidation.py:169-192` - selection of a single hash;
- `src/factory/translation/pipeline.py:2001-2060` - new context and targeted
  publication.

**Scenario.**

1. the context of the chapter changes;
2. a single segment is re-translated and receives the new hash with a higher `attempt`;
3. the other segments keep the old hash;
4. invalidation compares only the new hash and concludes that the chapter is up to date.

**Impact.** Stale segments are not marked `stale`, in contradiction with
invariant 6.

**Fix criterion.** Compare all the current hashes of the chapter or explicitly restore
the homogeneous-hash invariant by invalidating the sibling segments during
a targeted re-translation with a context change.

**Non-regression test.** Build a chapter with two segments at different
hashes and verify that the stale segments are detected even if the most recent
segment is up to date.

---

### BF-12 - Translation editing has no version check

**Finding.** `SegmentEditRequest` contains neither `expected_translation_id` nor version
number. The server reloads the current translation at the time of the request then
supersedes the open rows, without verifying that it is the one displayed by the user.

On the React side, `texte` is initialized once and is not resynchronized after a
re-translation.

**Evidence:**

- `src/factory/web/schemas.py:391-395` - request without version precondition;
- `src/factory/web/routers/review.py:659-747` - editing and supersession of the current
  row;
- `webui/src/pages/ReviewPage.tsx:177-180` - local state initialized once;
- `webui/src/pages/ReviewPage.tsx:246-257` - invalidation after re-translation without
  resynchronization of `texte`.

**Impact.** After a re-translation or a concurrent modification, the editor can
show the old text and save an attempt that silently overwrites the current
version.

**Fix criterion.** Add an optimistic lock on the identity/version of the
edited translation and explicitly resynchronize the local state when the translation changes.

**Non-regression tests.**

- submitting an edit with an outdated translation identifier must produce a conflict
  without supersession;
- after a re-translation, the editor must display the new text;
- two concurrent editors must not lose each other's modifications.

---

## 4. Webui and observability bugs

### BF-13 - The next recommendation suggests export after a partial run

**Finding.** `nextStepFor()` recommends translation only if `translated === 0`. With
some chapters `translated` and others still `ingested`, it falls back to export.

**Evidence:** `webui/src/pages/nextStep.ts:65-80`.

**Impact.** After a partial, interrupted or failed translation, the dashboard
presents export as the next step while chapters remain to be translated.

**Fix criterion.** As long as chapters are `ingested`, the next production step
must remain translation, keeping the priorities already defined for
active jobs, `stale` states and flags.

**Non-regression test.** A work containing both `translated` and
`ingested` chapters, without an active job nor priority state, must recommend translation and not
export.

---

### BF-14 - An invalid chapter filter widens the run to the whole work

**Finding.** `parseChapters()` removes non-numeric entries. If all entries
are invalid, it returns `undefined`, which removes `only_chapters` instead of
reporting the error.

**Evidence:**

- `webui/src/pages/WorkPage.tsx:39-47` - parsing and fallback to `undefined`;
- `webui/src/pages/WorkPage.tsx:347-356` - construction of the translation parameters.

**Examples.**

- `abc` becomes `undefined`: no filter, therefore the whole work;
- `1,abc` becomes `[1]`: the invalid entry is silently ignored.

**Impact.** A typo can trigger a full run and its LLM cost instead of the
intended subset.

**Fix criterion.** Parsing must be strict: any invalid entry blocks the
launch with a message, without transformation into an absence of filter.

**Non-regression tests.** Verify `abc`, `1,abc`, the empty entries (`,,`, `1,,2`,
`1,`) and an entirely blank input: no malformed entry must create a job
nor silently modify the requested scope.

---

### BF-15 - The cost per work omits several production runs

**Finding.** `_work_state()` totals only the calls whose `run_id` is
`prepass-{work_id}` or `translate-{work_id}`. The costs of the `seam-{work_id}`,
`retranslate-{work_id}` and `review-{work_id}` runs are absent.

**Evidence:**

- `src/factory/web/routers/works.py:83-90` - aggregation limited to two runs;
- `src/factory/temporal/activities/audit.py:48-53` - `seam-*` run;
- `src/factory/web/routers/review.py:778-783` - `review-*` run;
- `src/factory/web/routers/review.py:897-950` - `retranslate-*` runs.

**Impact.** The cost displayed in the dashboard and the work sheets is
underestimated. The same operation can be counted or ignored depending on whether it comes from the
main pipeline or from the review.

**Fix criterion.** Define a single scope of production runs per work and
use it for all displays and extrapolations, without deduplication of shared
calls.

**Non-regression tests.**

- a re-translation from the review increases the cost of the work by the logged amount;
- the `prepass-*`, `translate-*`, `seam-*`, `retranslate-*` and `review-*` runs are included;
- `bench-*` and the other works are excluded, without double counting of the `translate-*` calls.

---

## 5. Priority non-regression campaign

The following order prioritizes the bugs that can bill unrequested calls,
publish without QA or corrupt the current state:

1. **Real Temporal, without fake** - BF-01 and BF-02: pause with `gate=False`, resume,
   chapter filter and force, with assertions on the activities executed.
2. **Pilot pre-pass then full pipeline** - BF-03: proof of complete coverage
   before translation.
3. **Re-translation with negative judge** - BF-04: persisted QA and `flagged` status, no
   automatic `accepted` publication.
4. **Multi-client and multi-process concurrency** - BF-05 and BF-06: same stage in
   duplicate, pre-pass + translation, translation + export, review during a pipeline.
5. **Job lifecycle** - BF-07 and BF-09: effective pause of each stage and
   protection of archive/purge during `stopping`.
6. **Review and invalidation** - BF-10 to BF-12: QA visible on all segments,
   mixed hashes detected and edit conflict without data loss.
7. **Webui parameters and indicators** - BF-08 and BF-13 to BF-15: new parameters
   actually applied, correct recommendation, strict validation and complete cost.

## 6. Closure criteria of the bug fix batch

- The 15 entries have a test that fails on the described behavior then passes
  after the fix.
- The Temporal tests verify the real effects of the workflow, not only the signals
  sent or the SQL statuses.
- The guards are validated from all entry points: Webui, direct API, CLI and
  Temporal process.
- Invariants 2, 5, 6 and 9 remain explicitly covered.
- The existing tests that ratify a faulty behavior are fixed at the same time
  as the code, without weakening the other assertions.
- The Python suite, the Webui tests, the typing and the build are run before moving
  an entry from "to fix" to "fixed".

---

## 7. Applied fixes (26/10/2026)

| ID | Fix | Non-regression tests |
|---|---|---|
| BF-01 | `BookWorkflow`: pause honored at batch boundaries (`gate=False` included), before **each seam** and before the final activities; the pause state is carried by `continue-as-new`. | `tests/integration/test_book_workflow.py::test_pause_between_batches_stops_new_arcs`, `test_pause_between_seams_blocks_the_next_activity` (real Temporal, pause during the first seam). |
| BF-02 | `build_arcs` filters the arcs by `only_chapters`/`chapters` (same options as local mode) and refuses an empty scope; `force` is carried through to `translate_chapter_activity` which re-translates via `retranslate_segments` (QA and routing included). The arcs arriving as `dict` (deserialization without types) are renormalized. | `tests/unit/test_temporal_scope.py` (4 tests), `test_only_chapters_scope_limits_activities`, `test_force_retranslates_finalized_chapters`. |
| BF-03 | The pre-pass freeze records its **coverage** (`runs.coverage`, migration 0019); `_prepass_frozen_after` requires a coverage that covers the scope translated by the requested run - a manifest without coverage (old) or partial is never "already done". `chapters` accepts an integer **or** a list of indices. | `test_pipeline_rejects_partial_prepass_coverage`, `test_pipeline_accepts_coverage_matching_restricted_run`. |
| BF-04 | `retranslate_segments` makes every machine publication go through the deterministic checks + the judge (passes of the normal pass) and the routing: `accepted` only if `RoutingDecision.ACCEPTED`, otherwise `flagged`; QA persisted on the published row; the `accepted`/`flagged` counters replace `total_flagged: 0`. | `test_retranslate_segment_targeted` (fixed: 4 traced calls, QA visible), `test_retranslate_with_judge_issue_is_flagged` (blocking judge -> `flagged`). |
| BF-05 | Explicit dependency matrix (`STAGE_CONFLICTS`): dangerous pairs refused (pre-pass<->translation, translation<->export, double executions...), safe pairs declared around `audit`; **atomic** acquisition of the lock (increment of `works.job_lock_seq` in the creation transaction, migration 0019) between processes. | `test_conflict_matrix_refuses_unsafe_stage_pairs`, `test_conflict_matrix_refuses_translate_during_export`, `test_two_managers_same_db_accept_a_single_job`, `test_pipeline_refused_while_a_stage_is_running` (API), `test_job_conflicts_endpoint_reports_the_full_lock` (aligned). |
| BF-06 | Segment/chapter re-translations executed as real `translate` jobs (bounded `segment_ids`): lock held for the whole operation, archiving/budget/conflicts applied atomically by `start()`; edits and invalidation serialized by the work lock. | `test_retranslate_holds_job_lock_until_completion` (LLM blocked -> second job refused), `test_retranslate_refused_while_a_job_is_active`, `test_retranslate_refused_on_archived_work` (including proposal), `test_retranslate_refused_while_budget_paused`. |
| BF-07 | Checkpoints on ingestion/audit/export/bench; conditional `paused`/`running` transitions and atomic finalization `UPDATE ... WHERE status='running'` (`_finish_done`): a concurrent pause or stop can no longer be overwritten by `done`; idempotent resume. | `test_stage_checkpoints.py`, `test_finalization_honors_pending_pause`, `test_done_cannot_overwrite_concurrent_pause` (pause injected after the recheck). |
| BF-08 | "Launch" uses the displayed options; "Redo (same parameters)" replays the original. Construction of the two requests extracted into `jobRequests.ts` to test the contract without a React runner. | `webui/scripts/test-pure.mjs` (new options vs rerun without substitution) and `tests/web/test_pipeline_api.py::test_job_stop_rerun_and_state_errors` (server-side recovery of the original parameters). |
| BF-09 | Single server-side definition of active statuses (`ACTIVE_STATUSES`, includes `stopping`) for the locks, the display, the archiving and the purge. | `test_stopping_job_blocks_archive_and_purge`. |
| BF-10 | QA resolved on the **most recent publication** of the window (`attempt`, then `id`), not on the first anchor: after targeted re-translation, all the segments and sibling proposals use the current verdict; human drafts/edits keep their own QA. | `test_window_qa_shared_with_every_segment`, `test_targeted_retranslation_replaces_window_qa_for_every_segment`, `test_proposal_on_sibling_reuses_window_qa`. |
| BF-11 | `find_stale_chapters` compares **all** the current hashes of the chapter to the recomputed hash (no longer only that of the most recent row). | `test_stale_detects_mixed_hashes_in_chapter`. |
| BF-12 | Work lock acquired before reading the current row and kept until commit, in addition to `expected_translation_id`: two concurrent edits can no longer both pass the check; the React editor resynchronizes. | `test_edit_with_stale_expected_translation_conflicts`, `test_concurrent_edits_with_same_expected_id_only_one_wins` (one 200, one 409, a single open row). |
| BF-13 | `nextStepFor` recommends translation as soon as chapters are `ingested`, even after a partial run (stale/flag priorities kept). | `webui/scripts/test-pure.mjs` (`npm run test:pure`). |
| BF-14 | `parseChapters` strict on non-integer values **and empty entries**: `,,`, `1,,2`, `1,`, etc. are refused; only an entirely blank input means the absence of filter. | `webui/scripts/test-pure.mjs` (invalid values, empty entries and valid lists). |
| BF-15 | Single scope of production runs: `prepass-`/`translate-`/`seam-`/`retranslate-`/`review-`, without counting `bench` nor the other works. The new review jobs use `translate-*`, the old `retranslate-*` remain counted. | `tests/web/test_review.py::test_llm_costs_endpoint` (real re-translation + the five run families, exclusions and exact total). |

### Closure verifications

- Complete Python suite (`pytest tests`): **1064 successes, 1 skipped test** - including
  the real Temporal tests (`tests/integration`), the guards validated from the API
  and the manager.
- Webui: `npm run test:pure`, `npm run i18n:check`, `npm run build` (typecheck
  `tsc --noEmit` + build) - green.
- `mypy src --strict`: no problem in 137 files; `ruff check .`: clean;
  `git diff --check` (CRLF taken into account): clean.
- Existing tests that ratified faulty behaviors fixed at the same
  time: `test_retranslate_segment_targeted` (QA bypassed), the lock tests
  aligned on the new matrix, `seed_frozen_prepass` (coverage).
