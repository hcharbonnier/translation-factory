# Plan - Robust and multilingual TXT ingestion (never "0 chapters")

**Date**: 19/10/2026 - **Status**: **validated after final review of 19/10/2026**
(no line of code written)
**Problem**: a TXT file ingestion ends in "0 chapters, 0 segments,
0 characters - chapters: 0" with no visible error.
**Scope reminder**: the pipeline translates from **any language to any language**
(`factory/languages.py` is the per-profile extension point) - no fix may
be biased toward the zh->fr case.

---

## 1. Finding

Current TXT chain:

1. `ingestion/pipeline.py:90` - `raw_bytes.decode("utf-8", errors="replace")`:
   a single encoding, invalid bytes are replaced **silently**.
2. `ingestion/parser.py:85` (`_split_lines_into_chapters`) - the lines are kept
   only **after** a recognized chapter title (`current_index is not
   None`); if no title matches -> **0 chapters, all the text is discarded**.
   Even with titles, the preamble (before the first title) is dropped silently.
3. `languages.py` - narrow title patterns:
   - zh: `第N章/节/回/卷`, Arabic or Chinese numerals (`_ZH_CHAPTER_RE:63`) -
     **not** the full-width digits `０-９`, nor the unnumbered titles
     (序章/楔子/番外/后记);
   - ja: `第N話/章/回`;
   - fr/en/other: `Chapter|Chapitre|Capítulo N` only (`_LATIN_CHAPTER_RES:151`)
     - the `other` profile thus inherits **Latin** patterns, unsuitable for
     Cyrillic, Arabic, Greek, Thai... sources (the project is "any language").
4. `ingestion/report.py:53` - `chapter_count == 0` is **not fatal**: the webui
   (`webui/src/pages/ImportPage.tsx:126-128`) and `IngestResultOut.chapters`
   (`web/routers/ingest.py:134`) calmly display zeros.

Mapped symptom: `report.summary()` ("0 chapters, 0 segments, 0 characters"),
ImportPage grid, and `chapters: 0` of `IngestResultOut`.

## 2. Root causes (ranked)

| # | Cause | Effect | Evidence |
|---|---|---|---|
| C1 | UTF-8 decoding forced to a single encoding | GB18030/Big5/Shift_JIS/EUC-KR/CP1251/UTF-16... -> mojibake (``) -> no title matches -> 0 ch. | `pipeline.py:90` |
| C2 | No fallback without a chapter marker | TXT without `第N章`/`Chapter N` -> 0 ch., entire text lost | `parser.py:103-110` |
| C3 | Title patterns too restrictive + `other` profile Latin-only | full-width digits, `Глава 1`, `الفصل 1`, unnumbered titles not recognized | `languages.py:63,151` |
| C4 | Silent loss of the preamble | text before the 1st title discarded (violated: M0 criterion "ingested without loss") | `parser.py:108` |
| C5 | Empty report not fatal | the failure looks like a success; no diagnosis (encoding, fallback) | `report.py:26-28` |

## 3. Decisions

- **D-T1**: decoding is a deterministic and traceable function
  (`decode_text(bytes) -> (text, encoding)`); the chosen encoding is stored in
  provenance (ingestion report). Same bytes -> same text, whatever the
  machine (invariant 6/9: reproducibility).
- **D-T2**: **never 0 chapters**. A text that survives decoding produces at
  least one chapter (index 1) and segments. A one-shot without a title is a
  valid work.
- **D-T3**: the title rules remain **driven by language profile**
  (design invariant: `languages.py` generalizes ingestion); the `other` profile
  receives a **script-agnostic** title detector, not a list
  of Latin words.
- **D-T4**: a real failure (undecipherable bytes, empty text after
  cleaning) is an **explicit error** (`IngestionError`), never a silent
  report of zeros.
- **D-T5**: no vector dependency and no LLM in ingestion (deterministic,
  without a call, as today).
- **D-T6**: an LLM may **propose** a splitting rule (title regex +
  examples), never segment itself. Segmentation remains a pure function
  of the regex applied to the text; the retained rule is validated by deterministic
  checks then stored in provenance. Justification: segment IDs
  produced by a non-deterministic model would change from one run to another ->
  total invalidation of the translation (invariants 1 and 6); moreover the
  no. 1 cause of "0 chapters" is decoding (C1), which no LLM repairs.

## 4. Work

### E1 - Robust TXT decoding (C1, D-T1)

New module `src/factory/ingestion/encoding.py`:

1. **BOM**: UTF-8-sig, UTF-16 LE/BE, UTF-32 LE/BE.
2. **Strict UTF-8** (without `errors="replace"`).
3. **Charset detection**: `charset-normalizer` (new dependency, pinned
   version) on the first N KB; confidence threshold, otherwise continue.
4. **Deterministic fallback ladder** (fixed order, independent of the locale):
   `gb18030, big5, shift_jis, euc-jp, euc-kr, cp1251, koi8-r, windows-1256,
   tis-620, cp1252`. Two regimes: the multi-byte codecs (gb18030...euc-kr)
   are validated by **strict decoding** (they really fail on the wrong
   encoding); the single-byte codecs (cp125x, koi8-r, tis-620) decode
   **always** - they are separated by a **plausibility score** of the obtained
   text (`languages.script_counts`, `` rate, alternating CJK<->Latin pairs,
   control characters) and are kept only in the absence of a plausible
   multi-byte candidate. Never a "total" candidate (latin-1) in the
   race: it would always win and mask the real encoding.
5. **Terminal plausibility gate**: if no candidate is plausible, last
   resort UTF-8 `errors="replace"` + warning to the report; if the final
   text remains inconsistent (less than ~20 % letters, more than ~5 % ``,
   excess control characters) -> explicit `IngestionError` ("undecipherable
   encoding") rather than a chapter of garbage (consistent with D-T4).

`pipeline.ingest_file` (line 90) calls `decode_text`; the encoding is propagated
into `IngestionReport` (`encoding: str` field) and displayed in `summary()` +
ImportPage. The EPUB is unchanged (UTF-8 XHTML). `source_sha256` remains computed on
the raw bytes - the idempotency key does not change.

"Any language" generality: the ladder covers the encodings of the probable
source languages (CJK, Korean, Cyrillic, Arabic, Thai, Latin); charset-normalizer
covers the rest.

### E2 - Splitting fallbacks: never 0 chapters (C2, D-T2)

In `parser.parse_text` / `_split_lines_into_chapters`, fallback ladder:

1. **Profile patterns** (existing, enriched by E3).
2. **Heuristic titles** (if 0 match): isolated short line (<= ~40 chars,
   surrounded by empty lines), not punctuated at the end of a sentence, followed by a block of
   prose; numbering detected in the line (Arabic, Roman, full-width,
   script-specific digits - see E3.3) and **monotonicity** of the numbers over
   the whole file required to validate the splitting. In the absence of
   numbering, the isolated line acts as a chapter title and the index is sequential.
3. **Single fallback chapter**: always 1 chapter (index 1, title = file
   title) containing all the text segmented into paragraphs. A text without any
   marker is a nominal case, not an error.

The synthesized indexes (fallbacks 2/3) are **consecutive from 1**: the
gap detection of `report.build_report` (fatal) remains consistent. The declared
numbers remain visible in the title; a `renumbered: bool` field in the report
signals the renumbering.

### E3 - Broadened and multilingual title patterns (C3, D-T3)

1. **All numeric profiles**: accept the full-width digits
   `０-９` (class of the zh/ja patterns + `chinese_to_int`/`_arabic_to_int`
   normalize via `convert_fullwidth`), Roman numerals (dedicated `parse_number`),
   non-breaking/full-width spaces around the number.
2. **Latinized profiles** (fr/en): common variants in Latin script -
   `Chapter/Chapitre/Capítulo/Kapitel/Capitolo N`, decorations (`#`, `*`),
   separators (`:`, em dash, `.`, `-`), Roman numerals. No non-Latin keywords
   here: a Cyrillic/Arabic/... source is classified `other` by the
   script detection and falls under E3.3.
3. **`other` profile - script-agnostic detector**: no more Latin
   keywords; a title is a short line whose structure is
   `[number | numbering token] + heading`, validated by the monotonicity of the
   numbers over the file (same heuristic as E2.2, used as the primary
   rule). Covers without a word list "Глава 1 Судьба" (ru),
   "الفصل 12" (ar), "Κεφάλαιο 3" (el), "บทที่ 5" (th)... because the number,
   whatever the script, is enough to isolate the line.
4. **Known unnumbered titles per profile** (optional, as an extension of the
   `chapter_rules`: `front_rules` e.g. 序章/楔子/番外/后记, Prologue/Épilogue,
   終章): recognized as chapters with a sequential index (via E2.2), never as
   fatal gaps.
5. **Explicit escape hatch** (any profile): `--chapter-regex` option
   (CLI + webui import form) - user-provided regex,
   `(number, title)` groups, compiled once, **recorded in provenance**.
   Exotic cases with no possible heuristic. (User regex: bounded length,
   compilation validated upstream - no source text in the key, invariant 1.)
   Since E8 v1.1, the same **allowed grammar** applies to user rules and to
   suggested rules (the compiler is unique,
   `chapter_rules.compile_chapter_regex`): lookarounds, backreferences and flags
   are refused (`PATTERN_OUT_OF_GRAMMAR`), which is documented in the CLI
   help. May be auto-filled by the LLM assistant of E8, always validated
   then applied deterministically.
6. **Title layers and generic guards** (2026-10, after diagnosing a
   multi-volume novel): classification by decreasing stakes - numbered chapter
   -> volume -> body; an ambiguous line descends a layer, never the reverse.
   - **`volume_rules` layer** (zh `第N卷`, ja `第N巻`, fr/en
     `Partie|Livre|Tome|Part|Book|Volume N`): a volume header is an
     **arc boundary** (`volume_starts` -> `split_arcs`, names the arc), never a
     numbered chapter - otherwise `第N卷` collides with `第1章…第N章`
     (fatal duplicates). Fallback (`fallback="volume-headings"`, before the heuristic)
     if the work is numbered by volumes only. A marker opens a chapter
     only if it **precedes it without text** (an announcement "第四卷预告 : " or an end
     note "第一卷终 " remains body), must have title-line content
     (`is_heading_line`: no end-of-sentence punctuation - "Part 2 of him
     wanted to leave." is a sentence) and names the arc only if its title is a
     plausible heading (`is_volume_name` - otherwise unnamed arc).
   - **Lexical guard**: `回(?!合)` - "第N回合" (round) is not a chapter.
   - **Title guard** (`chapter_rules.title_start_ok`, shared by parser and
     E8 validation): the captured title does not start with a sentence
     continuation punctuation ("第三章，"异梦"。 " is a sentence that quotes a
     title). A run of **separators** is consumed before the probe
     ("第三章：归来 ", "Chapitre 3 : le rêve ") : rules without a separator class
     (`--chapter-regex`, E8) do not lose these chapters. The ASCII period remains
     tolerated: TOC lines with dot leaders must remain matched to
     be detected by `TOC_LINE_RE`. Known limit: a sentence opening on
     a quotation ("第三章 "梦"。 ") passes the guard - the fatal net
     (duplicates) catches it.
   These guards are linguistically motivated and corpus-validated, never
   tuned to one book; unknown causes remain covered by the
   fatal report (duplicates/gaps) and the validated `--chapter-regex` escape hatch.

### E4 - End of silent preamble loss (C4)

`parser._split_lines_into_chapters`: the lines **before** the first title are no
longer dropped - they are prefixed to the text of the first chapter (title
kept). If no title: E2.3 already contains them. Non-loss verification:
`total_chars` after cleaning ~ usable source characters (test E6).

### E5 - Report: visible failure and diagnosis (C5, D-T4)

- `report.build_report` **marks** the empty work (`chapter_count == 0` OR
  `total_chars == 0`) as fatal; `raise_on_fatal` - already called by
  `ingest_file` (`pipeline.py:109`) - raises `IngestionError` with an
  actionable message ("no text extracted - check the encoding or provide
  --chapter-regex"), surfaced as HTTP 422 by `web/routers/ingest.py:112`
  (already wired). The GET `/works/{id}/ingestion-report` endpoint remains **non-
  blocking**: it returns `fatal: true` without raising, old works with
  0 chapters remain viewable.
- `IngestionReport` enriched: `encoding: str | None` (EPUB: `"utf-8 (epub)"`
  or None), `fallback: str | None` (`"single-chapter" | "heuristic-headings"`),
  `renumbered: bool` (consistent with E2), displayed in `summary()` and
  `ImportPage.tsx`.
- Webui: the counters at 0 are no longer displayed as a normal success (explanatory
  banner of the fallback used).

### E6 - Tests (accompany each step)

AGENTS.md priority: determinism, invalidation, typography, QA checks - here
order: **determinism + non-loss + multilingual**.

| Test | Content |
|---|---|
| `tests/unit/test_encoding.py` | GB18030/Big5/Shift_JIS/EUC-KR/CP1251/UTF-16(BOM)/UTF-8(BOM)/UTF-8 bytes -> correct text; determinism (2 identical calls); last resort -> warning; undecipherable bytes (random) -> `IngestionError` |
| `tests/unit/test_parser.py` (updated) | `test_parse_text_no_chapters` **changes contract**: 1 fallback chapter, text kept; full-width digits `第１章`; preamble kept; `Глава 1` (ru); Arabic title; Roman `Chapter XII`; "isolated line" heuristic; sequential renumbering without gaps |
| `tests/unit/test_report.py` | empty work -> `IngestionError`; `encoding`/`fallback` fields filled |
| `tests/web/test_ingest.py` | GB18030 upload -> `chapters > 0`; upload without marker -> `chapters == 1`; random-bytes file -> explicit 422 |
| Non-loss | sum of `char_count` ~ cleaned source text (M0 invariant) |
| Multilingual | the same structured TXT in ru/ar/ja/en/zh ingested with `chapters >= 1` for each profile |

### E7 - Docs

- `docs/CHECKLIST.md` section M0: entry "multilingual TXT ingestion (encodings,
  fallbacks, never 0)" + validation note (no. tests, mypy/ruff).
- This plan stays in `docs/plan-ingestion-txt.md` as a decision trace.

### E8 v1.1 - LLM "rule-proposing" assistant (scope frozen on 19/10)

**Philosophy (unchanged, D-T6)**: the LLM **proposes** a splitting rule
(regex), never a segmentation; the parser applies, the mechanical checks
and the human preview decide. Ingestion remains without an LLM call (D-T5).

**Two distinct guarantees, never to be confused:**
1. **Execution safety** - the rule is bounded (length), parsed by an
   allowed grammar with a home-made parser (never `re._parser`, never eval),
   compiled from the canonical AST, executed line by line.
2. **Rule correctness** - the mechanical checks (E8.3) and the human preview
   (including false negatives) validate that the splitting is the right one.

#### Steps

| Step | Nature | Content |
|---|---|---|
| E8.1 Candidates | deterministic | structured payload: form clusters (count, positions, examples), candidate lines numbered with 1-2 lines of context (sample **spread** over the whole file), explicit negatives (separators, TOC, one-line dialogues, page numbers). The novel text is **untrusted**: delimited as such in the prompt, only the output conforming to the schema has effect (anti-injection). |
| E8.2 Generation | LLM (role `chapter_rule_generator`, model assigned in the webui, "Models" screen - config in the database, D-M29) | versioned structured JSON output (`schema_version`, `pattern`, `examples`); a single call per proposal. |
| E8.3 Mechanical checks | deterministic | see list below; typed rejection codes. |
| Human preview | deterministic | chapters/cuts, **uncovered candidates** (potential false negatives), numbering gaps, abnormally long chapters, anomalies. |

**No LLM review or loop in v1.1**: the human preview is the reviewer;
a reviewer that can only regress the result is redundant. The loop
(generator + **deterministic** counter-examples: uncovered candidates, gaps,
mechanical false positives) is deferred to v2, without a review role.

#### Allowed grammar (execution safety)

Home-made parser/tokenizer -> AST -> canonical rendering -> `re.compile` of the rendered pattern.
Admitted constructs: literals, character classes (ranges, negation,
`\d\s\w` escapes), anchors `^` (branch start) and `$` (branch end),
groups `(...)` / `(?:...)`, alternation, quantifiers `? * +` and `{n,m}`
with `m <= 20`. Refused: backreferences, lookarounds, `(?...)` outside `(?:`,
flags, `\p{...}`, `*`/`+`/`{n,}` quantifier on a group, any quantifier
on a group containing a leading alternation or a nested
quantifier. **Whitelist** (closed grammar), not a blacklist. The non-Latin
numerals go through explicit classes: Roman `[IVXLCDMivxlcdm]+`,
Chinese/kanji `[〇零一二三四五六七八九十百千万]+`, full-width digits
`[０-９]+`, Eastern Arabic `[٠-٩]+` - dedicated tests per script. Second
guard: matching remains line by line (bounded input). The same grammar
serves user rules (`--chapter-regex`, E3.5): a single compiler,
a single attack surface.

#### Mechanical checks (E8.3) - typed codes

Rejections: `PATTERN_INVALID`, `PATTERN_OUT_OF_GRAMMAR`, `TOO_FEW_MATCHES` (< 2),
`UNREADABLE_NUMBER` (group 1 unreadable - covers the numerals outside the grammar of
`parse_chapter_number`), `NON_CONTIGUOUS_NUMBERS` (gaps = fatal at ingestion),
`BODY_LINE_MATCH` (line too long), `CLUSTERED_MATCHES` (last title before
25 % of the text), `TOC_SUSPECTED` (TOC-like lines with dot leaders, or sequence
of numbers repeated over a **block of juxtaposed titles**). Warnings
(do not exclude acceptance):
`LENGTH_OUTLIER` (chapter > 5x the median - the relevant numbers are
exposed), `E2_DIVERGENCE` (the E2 heuristic
splits very differently - alert, never a silent replacement).
All thresholds: documented constants in `chapter_rules.py` (no config
as long as no operational need exists).

**TOC decision**: a rule that matches a table of contents would produce
non-adjacent duplicates, fatal at ingestion - it is therefore **rejected**
(`TOC_SUSPECTED`), not deduplicated. Deduplication "keep the occurrence
followed by content" belongs to the ruleset application (v2), which can
modify the splitting; v1.1 validation guarantees: accepted rule => ingestible.
The repeated number sequence is a TOC signal only if the first block is
a **list** (juxtaposed titles, with no chapter body between them): a
per-volume renumbering (1, 2, ... then 1, 2, ...) separates its titles by the body
of the chapters and remains the domain of `NON_CONTIGUOUS_NUMBERS` - the typed code
remains exact for the per-language rejection metric.

#### Provenance and reproducibility

The retained ruleset is stored with: `schema_version`, canonical pattern,
`prompt_version`, model identifier, `preprocess_version`, digest of the
source, version of the E8.1 candidates (`--output ruleset.json`). Re-ingestion
depends **only** on the stored ruleset (equivalent of `--chapter-regex`), never on a
new call (invariant 6); preprocessing is a provenance attribute
recorded, not an entry of the re-ingestion path. Each call is logged in
`llm_calls` (role, model, tokens, cost, latency) and the **typed** rejection reasons
are exposed (web + CLI) for the per-language metric. The cache/idempotency
key digests the context **and the prompt content**: an
in-place edit of the prompt under the same version label never replays a
stale response.

#### Interface and CLI

`factory suggest-chapter-rules FICHIER [--dry-run] [--output ruleset.json]`:
`--dry-run` = E8.1 payload + preview of the E2 fallback (chapters and titles obtained
without a rule), without an LLM call. CLI and webui expose the **same preview**
(cuts with chapter lengths, uncovered candidates, gaps, long chapters,
codes); the button pre-fills `--chapter-regex`. The web route keeps its historical
name `suggest-chapter-regex` (webui/tests compatibility) while the CLI is
`suggest-chapter-rules`. **Batch rule**: an automated import
never applies a fresh suggested rule - only an already
accepted and stored ruleset, an explicit `--chapter-regex`, or E2.

#### Measurement and v2 triggers (fixed before measurement)

Golden multilingual stratified corpus (dialogue/action/lore), including
cases already won by E2 (otherwise the delta is overestimated) and
**adversarial negatives**: TOC with dot leaders, poems in short lines, one-line
dialogues, scene separators, repeated page headers, isolated
page numbers. Metrics: acceptance rate after validation (per language) and
**E8 gain over E2 alone**.

**v2 trigger thresholds (fixed on 19/10, before any measurement)**:
- E8 gain over E2 **< 15 points** on the golden corpus, **or**;
- mechanical rejection rate **> 40 %**;
-> addition of the generation round-trip (deterministic counter-examples, a
single turn, without a reviewer). The thresholds are not revisable after measurement.

#### Known limitations

- **Two-line titles** (`Chapitre 3` then `Le retour`): the line-by-line
  parser captures the number and the title remains at the head of the chapter body -
  **no content loss**, but the `Chapter.title` metadata is incomplete.
  Documented debt, referral to the IR architecture decision (multi-line),
  out of E8 scope.
- **Hierarchy (part/chapter)**: out of E8 - data model decision
  (indexing, semantics of gaps), not an assistant schema option.

#### "Why not more" (kept)

Having the text split directly by the LLM ("title + text" per chapter)
would produce hallucinated offsets on long text, a non-reproducible splitting,
and would turn the IR source of truth into a model output - contrary to
invariants 1 and 6. The written rule (regex) is reviewable by a human,
reusable over the whole work, and mechanically verifiable. Add to this:
the LLM review produces only verdicts and rule corrections, never
offsets or text - and in v1.1, this review is human, on the preview.

## 5. Files touched

| File | Change |
|---|---|
| `src/factory/ingestion/encoding.py` | **new**: `decode_text` |
| `src/factory/ingestion/parser.py` | E2 fallbacks, E4 preamble, consumption of `decode_text` |
| `src/factory/ingestion/pipeline.py` | `decode_text` + `encoding` propagation |
| `src/factory/ingestion/report.py` | empty fatal, `encoding`/`fallback` fields |
| `src/factory/languages.py` | full-width digits/Roman, broadened Latinized patterns, script-agnostic `other`, `front_rules` |
| `src/factory/web/routers/ingest.py` + `web/schemas.py` | `encoding`/`fallback` exposure, `chapter_regex` option |
| `webui/src/pages/ImportPage.tsx` (+ `api.ts`) | diagnostic display, E8 button |
| `src/factory/cli.py` | E8 helper (`suggest-chapter-rules`) |
| `pyproject.toml` | `charset-normalizer` (pinned) |
| `tests/...` | see E6 |

## 6. Execution order and acceptance criteria

1. E1 (encoding) + encoding test -> 2. E5 (visible fatal) -> 3. E2+E4 (fallbacks,
   preamble) -> 4. E3 (multilingual patterns) -> 5. full E6 -> 6. E7 docs ->
   7. E8 (optional, independent: improves the entry of `--chapter-regex` without
   touching the ingestion path).

**Acceptance**: for any provided TXT file, either an ingestion with
`chapter_count >= 1`, `segment_count >= 1`, `total_chars > 0` and the diagnosis
(encoding + possible fallback) displayed; or an explicit error indicating the
cause - no more success at zeros. Rerun on the same file = same IR
(idempotency, `source_sha256` unchanged). `mypy --strict`, `ruff`, full suite
green.

## 7. Risks and guardrails

- **False positives of heuristic titles** (an isolated short line that is
  not a title): mitigated by the monotonicity of the numbers and the ultimate
  "single chapter" fallback - a doubtful splitting is preferable to 0, and the report
  signals `fallback` for human review.
- **Renumbering vs fatal gap detection**: on the profile pattern path
  (**declared** numbers), gaps and duplicates remain fatal
  (current behavior preserved); the heuristic paths (E2.2/2.3) index
  sequentially and never create gaps - the `renumbered` field signals
  the renumbering for human review.
- **ID stability**: `wNNN.cINDEX.pNNN` depends on the chapter index; a
  splitting change modifies the IDs -> re-ingestion of an existing work
  remains the planned idempotent replacement (`persist.save_work`), but do not
  silently renumber an already translated work: re-ingest via webui
  already warns ("chapters/segments recreated").
- **Language bias**: no French/English keyword must enter the
  default path of the `other` profile (dedicated code review on this point);
  invariant: `languages.py` remains the only source of per-profile rules.
- **Charset-normalizer**: external dependency - version pinned in
  `uv.lock`, deterministic fallback order if confidence is low.
- **E8 (LLM assistant)**: output never trusted - regex compiled/validated,
  applied by the parser; the assistant is optional and outside `ingest_file`,
  so its unavailability or its cost never blocks an ingestion.