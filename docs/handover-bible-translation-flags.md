# Handover - bible/glossary: translation and flags (state as of 2026-12-05)

## 0. Purpose and reading rule

This document is the standalone entry point to resume the subject, deliberately
parked, of the translation and the flags displayed in the bible/glossary. It
replaces neither `docs/plan.md` nor `docs/CHECKLIST.md`; in case of divergence,
those two files are authoritative. It follows the structure of
`docs/handover-judge.md`.

Reading rule: the subject is **open but parked**. It was set aside at the
operator's request ("do not investigate this subject here"). Do not re-investigate
it in the current session; do not touch the live database, do not call an LLM, do
not modify code. This handover compiles only evidence already established by
three read-only sessions. It must remain **independent** of the ongoing deployment
work (long transactions, retries, connection pool).

Writing constraint: ASCII only, no accent, no emdash, no unicode character. The
"number" sign of the original is rendered "no", the arrows "->", the quotation
marks are straight. The CJK source term is given as numeric references and code
points (see section 2).

## 1. Context and deployment

- Reference date: 2026-12-05.
- Reference branch: `litellm`, HEAD `4c909b5` at the time of the handover.
- Image deployed on `ai`: `translation-factory:litellm-4c909b5`.
- Machine: `ai` (`ssh '<ai-user>@<ai-host>'`), container `tf-web`.
- Database: SQLite, `<remote-workspace>/translation-factory-data/db/factory.db` on the host,
  mounted in the container under `/data/db` (hence `/data/db/factory.db` in `tf-web`).
- Nature of the problem: display / extraction on the Review side (or Bible), **not** the
  connection pool, **not** the retries, **not** the long transactions.
- No code modification, no database write, no LLM call in this handover.

## 2. Symptom and exact chain observed

On the `ai` deployment, the operator reported that in the bible/glossary the source
term (CJK, see below) appeared with a translation of the type:

```text
Centre de traitement special des dechets no 23 de la Flag reason 3 reason(s) Translation flagged Check failed: gender_agreement Check failed: names
```

Fidelity remarks:

- The original uses the "number" sign and French accents; they are rendered here
  in ASCII ("no", without accents) in accordance with the document's constraint.
- The exact CJK source term is not written in clear to remain ASCII. It is given
  below in Unicode code points and in gloss.

Source term, code points (14 characters):

```text
U+8054 U+90A6 U+7B2C U+4E8C U+5341 U+4E09 U+53F7 U+7279 U+79CD U+5783 U+573E U+5904 U+7406 U+573A
```

Gloss: "federal no. 23 special waste treatment facility".

The surprising point for the operator is that flag labels ("Flag reason",
"reason(s)", "Translation flagged", "Check failed: ...") seem stuck to the end of
the translation. The purpose of this handover is to show that these labels are
**not** stored text, and to identify what remains to be verified.

## 3. Earlier investigations and artifacts (sessions)

Three read-only sessions, on 2026-12-05:

- `ses_db8d859c0ffeqQ0NIiO9A9GuY5` (18:01) "Investigate polluted bible translation"
  (sub-agent `@explore`).
- `ses_db8d53b83ffeuxtSwR6WGzf4Q3` (18:05) "Inspect polluted glossary row on ai"
  (sub-agent `@general`).
- `ses_db8d39291ffeNz4LJAx0bmAgIt` (18:07) "Pinpoint translation+flags display
  artifact" (sub-agent `@explore`).

A fourth attempt at 18:18 was interrupted at the operator's request ("do not
investigate this subject here"). No `.kilo/reports/` report is cited here as a
source of truth; the findings below are those already established by these
sessions and confirmed by reading the repository files (file:line in section 8).

## 4. Established findings

### 4.1 The database on `ai` is clean

The glossary/term was confirmed clean in the database:

- `target_form` v2:
  `Centre de traitement special des dechets no 23 de la Federation de l'Eclat Stellaire`.
- `target_form` v1: `... de la Federation` (earlier, shorter version).

The stored text does **not** contain the flag labels. In other words, the string
"Flag reason ... Check failed: ..." is not persisted as a translation.

### 4.2 The fragments are i18n labels of the flag block

The fragments "Flag reason", "{count} reason(s)", "Translation flagged" and
"Check failed: {name}" are front-end labels of the flag-reasons block of the
Review screen, not translation text:

- `locales/parts/50-review.en.json` (and the generated file `locales/en.json`):
  - `review.flag_reason.title` -> "Flag reason" (line 158-162);
  - `review.flag_reason.count` -> "{count} reason(s)" (line 163-167);
  - `review.flag_reason.status` -> "Translation flagged" (line 173-177);
  - `review.flag_reason.deterministic` -> "Check failed: {name}" (line 178-182).
- `webui/src/pages/ReviewPage.tsx`, component `FlagReasons` (line 145-202),
  called in the QA cell (line 633-644).

### 4.3 Display mechanics: translation cell and adjacent QA cell

In the segment row of the Review screen, there are five sibling `<td>` cells, in
this order:

1. index (`ReviewPage.tsx` line 531);
2. source (`max-w-md`, line 532-539);
3. translation (`max-w-md`, line 540-632);
4. QA/flags (`text-xs`, line 633-644);
5. actions (line 645 and following).

The table is `w-full border-collapse` (`webui/src/ui.tsx` line 466-472, table at
line 469). The `TD` cell only has a `border-b` and some `px-3`
(`webui/src/ui.tsx` line 493-503, td at line 499): **no vertical separator**
between the translation cell and the QA cell.

The translation cell and its paragraph have **no** CSS truncation: no `truncate`,
no `ellipsis`, no `line-clamp`, no `overflow-hidden` on the cell (line 540) nor on
the paragraph (line 608-610). The text wraps normally. There is also no
application "copy" action in `ReviewPage`. An extraction via `textContent`, via
selection or via accessibility therefore concatenates adjacent cells **without
separator**, which produces exactly the observed string.

### 4.4 `target_form` and flags are never in the same element

`target_form` and the flags share neither element nor row:

- `target_form` appears in the expandable context row of `ReviewPage.tsx`
  (line 705-844; target forms at lines 741-743 and 780);
- or on the Bible screen (`BiblePage.tsx` line 1013-1024), in full and with
  wrapping (`max-w-full flex-wrap whitespace-normal break-words`);
- `BibleFamilies.tsx` line 55 truncates the target form with `truncate`
  (`max-w-[10rem]`), but without any flag nearby.

### 4.5 The cut at "de la " is not a CSS artifact

The cut visible after "de la " is not due to CSS: the translation cell is not
truncated (section 4.3). Since the database stores the full v2 string
(section 4.1), the cut comes from the **extraction side** (selection,
`textContent`, OCR or accessibility taking only the first wrapped line), and not
from the end of the stored text.

## 5. Open questions (not investigated)

- Are the deterministic checks `gender_agreement` and `names` legitimate or false
  positives for this place name? Inspect their implementations (probably
  `src/factory/qa/*`) and the segment's `qa_results`.
- Does the `names` check compare the translated name to the glossary `target_form`
  exactly? Is the v1/v2 difference ("Federation" vs "Federation de l'Eclat
  Stellaire") the cause of the flag?
- Does the `gender_agreement` check flag "de la Federation" or the surrounding
  grammar? Cite the exact logic and its parameters.
- Which screen did the operator really look at / copy: Review, Bible, or a
  glossary/term panel?
- Is the stored segment translation complete and correct?

## 6. Next steps (read-only)

All the steps below are read-only. Write nothing to the database, do not launch an
LLM call. Work on a copy or with `PRAGMA query_only=ON` / `-readonly` if possible.

### 6.1 Query the live database on `ai`

Database in the container: `/data/db/factory.db`. Example of read-only access:

```sh
ssh '<ai-user>@<ai-host>' 'docker exec tf-web sqlite3 -readonly /data/db/factory.db ".tables"'
```

1. Term / entity / alias decisions for the source term (replace the placeholder
   with the CJK term reconstructed from the code points):

```sql
SELECT e.id, e.canonical_form, d.version, d.target_form, d.auteur,
       d.strategie, d.confidence, d.valid_from, d.valid_to
FROM entities e
JOIN term_decisions d ON d.entity_id = e.id
WHERE e.canonical_form = '<terme source CJK>'
ORDER BY d.version;
```

```sql
SELECT * FROM aliases WHERE form = '<terme source CJK>';
```

2. Translations of the segments whose source contains the term:

```sql
SELECT t.id, t.segment_id, t.attempt, t.status, t.texte
FROM translations t
JOIN segments s ON s.id = t.segment_id
WHERE s.source_text LIKE '%<terme source CJK>%'
ORDER BY t.segment_id, t.attempt;
```

3. QA results (JSON `checks`) of the relevant segments:

```sql
SELECT q.segment_id, q.translation_id, q.checks
FROM qa_results q
JOIN segments s ON s.id = q.segment_id
WHERE s.source_text LIKE '%<terme source CJK>%';
```

4. Proof of absence of stored pollution: search the labels in all text columns.
   Sketch the list of text columns, then do `LIKE`s:

```sql
SELECT name FROM sqlite_master WHERE type = 'table';
```

Then, for each candidate text column (for example `translations.texte`,
`term_decisions.target_form`, `segments.source_text`), verify:

```sql
SELECT ... WHERE col LIKE '%Flag reason%'
   OR col LIKE '%reason(s)%'
   OR col LIKE '%Translation flagged%'
   OR col LIKE '%Check failed%';
```

Expected: zero rows. This confirms that the pollution is not persisted.

### 6.2 Read and reproduce the deterministic checks

Read `src/factory/qa/*` for `gender_agreement` and `names`:

```sh
rg -n "gender_agreement|names" src/factory/qa
```

Reproduce the checks on the exact source and translation of the segment,
read-only, then report:

- the exact reason string produced for each check;
- whether `names` compares to `target_form` v1 or v2, and whether the version
  difference explains the flag;
- whether `gender_agreement` concerns "de la Federation" or the surrounding
  grammar;
- whether these are false positives for this place name.

### 6.3 Decide the smallest fix, only after confirmation

If the evidence justifies it, choose the smallest fix:

- a visual separator or a label between the translation cell and the QA cell (or
  stack the flags under the translation) to avoid the concatenation;
- and/or an adjustment of the concerned QA check.

No code modification until the evidence is confirmed. Do not mix this subject with
the deployment fixes (long transactions, retries, pool).

### 6.4 Independence

Keep this subject separate from the ongoing deployment work. The reported problem
concerns the Review/Bible display, not the connection database nor the retries.

## 7. Pitfalls

- Do not treat the i18n flag labels as stored translation text.
- An extraction via `textContent` or via selection concatenates adjacent `<td>`; a
  native Ctrl+C may insert tabs or line breaks.
- The translation cell is not truncated by CSS; the text wraps. The absence of a
  vertical border makes the adjacent QA box appear.
- The term is long (84 characters); translation and QA are aligned at the top
  (`align-top`), so the first line of the translation and the top of the flag box
  share the same visual band.
- The v1/v2 difference of `target_form` can mislead a names check; verify which
  version the segment translation used.
- Do not investigate this subject in the current session; the operator will do so
  later.
- Do not confuse this subject with the connection pool, the retries or the long
  transactions.

## 8. References

Files and lines (confirmed by reading):

- `locales/parts/50-review.en.json`: lines 158-182 (flag labels); generated file
  `locales/en.json` for the bundled version.
- `webui/src/pages/ReviewPage.tsx`:
  - `FlagReasons` line 145-202;
  - segment row: index 531, source 532-539, translation 540-632, QA/flags 633-644,
    actions 645+;
  - translation paragraph line 608-610;
  - expandable context row 705-844; target forms 741-743 and 780.
- `webui/src/ui.tsx`: `Table` line 466-472 (table `w-full border-collapse` line
  469); `TD` line 493-503 (td line 499, `border-b` + `px-3`, `align-top`).
- `webui/src/pages/BiblePage.tsx`: `target_form` line 1013-1024.
- `webui/src/pages/BibleFamilies.tsx`: `truncate` truncation line 50 and 55.

Sessions (read-only, 2026-12-05):

- `ses_db8d859c0ffeqQ0NIiO9A9GuY5` (18:01) "Investigate polluted bible translation".
- `ses_db8d53b83ffeuxtSwR6WGzf4Q3` (18:05) "Inspect polluted glossary row on ai".
- `ses_db8d39291ffeNz4LJAx0bmAgIt` (18:07) "Pinpoint translation+flags display
  artifact".
- Fourth attempt at 18:18 interrupted by the operator.

Deployment:

- Branch `litellm`, HEAD `4c909b5`, image `translation-factory:litellm-4c909b5`.
- SQLite database `<remote-workspace>/translation-factory-data/db/factory.db` (host),
  `/data/db/factory.db` (container `tf-web`, mount `/data/db`).

## 9. Final status of this handover

> Updated on 2026-12-08: see section 10 (resumption); it settles the cause
> and the status of the fix at HEAD. The findings of section 4 remain valid.

- Subject: **open, parked**. Not investigated in the current session.
- `ai` database: confirmed clean (no flag label stored).
- Immediate cause of the observed string: extraction-side concatenation of the
  adjacent translation cell and QA cell (i18n labels of the flag block), without
  vertical separator; no CSS truncation.
- Remaining to verify: legitimacy of the `gender_agreement` and `names` checks
  (false positives?), role of the v1/v2 difference of `target_form`, screen
  actually used by the operator, completeness of the stored translation.
- No fix decided; no code modified; no commit; no database write; no LLM call.
- Do not mix with the deployment work (long transactions, retries, pool).

## 10. Update - resumption of 2026-12-08

- Resumption branch: `fix/bible-flag-cell-display`, base HEAD `b701d59`.
- Reproduction: impossible at HEAD. The deployed image `litellm-4c909b5`
  (2026-12-05 19:09) is earlier than the fixes; the concatenation indeed came from
  two adjacent `<td>` cells without a textual or visual boundary.

### 10.1 Cause confirmed and already fixed at HEAD

- The flag block is rendered only by `FlagReasons` in the Review screen
  (`webui/src/pages/ReviewPage.tsx`), never in `BiblePage`/`BibleFamilies`. The
  "bible/glossary" screen of the report is therefore the Review row (or its
  expression context), not the Bible page.
- Fixes already present in the history of HEAD:
  - `b881a20` (2026-12-05 19:37): QA cell isolated by `border-l border-line`, with
    a scope label ("Window-level QA" / "Segment QA") before the flags;
  - `4de948b` (2026-12-05 19:42): explicit textual separator " | " in the QA cell
    and on the column header.
- Non-regression test: `webui/tests/review-flag-reasons.test.tsx`. It covers the
  reported form (long translation + three reasons: status, `gender_agreement`,
  `names`), both scopes (window and segment), the case without flag nor QA (no
  parasitic separator), and CJK and RTL translations. It verifies that the
  translation cell contains no QA label, that " | " precedes the QA label in the
  row, and that this " | " is decorative (`aria-hidden`) while the scope label
  remains accessible.
- Conclusion: no code modification necessary at HEAD; the defect was an
  extraction/selection artifact of two cells without separator.

### 10.2 v1/v2 difference of target_form

- The `target_form` (v1/v2) is not rendered in the Review row next to the flags:
  it appears in the expandable context (`expr.target_form`, `usageTarget`) and on
  the Bible page. The v1/v2 difference is therefore not the cause of the
  translation+flags concatenation.
- It remains relevant for the `names` check (comparison to the current decision),
  handled in 10.3.

### 10.3 Checks still to verify (non-blocking for this fix)

- `gender_agreement` and `names` are `warning` (`src/factory/qa/deterministic.py`,
  `check_names` line 1135 and following, `check_gender_agreement` line 1768 and
  following): they signal, they do not trigger automatic repair.
- Legitimacy for this place name not settled: verify on the segment's `qa_results`
  whether the failure concerns "de la Federation" or the surrounding grammar, and
  whether `names` compares the v1 or v2 form. Not investigated here (no access to
  the live database from the resumption; no database write).
- Completeness of the stored translation (cut at "de la " in the extract) not
  settled: data question, outside the display fix.
- Copy of the translation cell alone: the metadata bullets (version, model,
  status) remain stuck to the text in `textContent`
  ("... Stellaireversion 1 ..."). This is not the QA block and remains outside the
  reported fix; to be handled separately if copying the text alone is required.

### 10.4 Verification executed

- `npx vitest run`: 24 files, 197 tests, all pass.
- `npm run build`: `tsc --noEmit` + `vite build` OK.
- `npm run i18n:check`: bundles up to date.
- Note: the `ai` machine was unreachable (host unreachable) during the
  resumption; tests and build were therefore run locally, with `jsdom@26`
  installed locally without modification of `package.json` nor the lock.