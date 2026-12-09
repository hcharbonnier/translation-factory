# Audit of multilingual assumptions (zh/fr/CJK)

Status: documentary audit, no code change.
Date: 2026-12-05.
Scope: ingestion, extraction/naming, context/prompts, QA, export, UI.
Note: ASCII document (accents removed) to respect the verification constraint
`0 non-ASCII character` on the added lines. The code
identifiers and the short excerpts are kept; no narrative text is
reproduced.

## 1. Purpose

The pipeline is presented as "any source language to any target language",
with the Chinese -> French pair as the reference case. This audit looks for
the hard-coded assumptions that prevent or degrade the other pairs:
scripts (han, kana, hangul, Cyrillic, Arabic, Hebrew, Greek, Devanagari,
Thai), language codes, romanizations (pinyin, Hepburn), typography, length
ratios, tokenization, chapter detection and fallback encodings.

Each finding carries a `file:line` reference, the assumption, the affected
languages, a severity and a correction direction.

## 2. Method and definitions

Reading of the code of `src/factory/` (ingestion, prepass, context, translation,
QA, audit, export), of the prompts `prompts/v5/`, of the webui `webui/src/`, and
of the documents `docs/plan.md`, `docs/plan-ingestion-txt.md`,
`docs/architecture.md`, `AGENTS.md`. The references were verified
against the code at the commit of this audit.

Severities:

- `blocking`: the pair cannot be processed correctly by the normal path
  (automatic detection, UI, EPUB), or a blocking check
  produces structural false positives. An explicit workaround (forced
  language code, API/CLI) may exist, but it is not the default path.
- `degraded`: the pair works, but with reduced quality, coverage or
  accuracy (false positives/negatives, unnecessary repairs,
  approximate metadata).
- `cosmetic`: labels, docstrings, displayed names, rendering; no structural
  effect on the translation.

## 3. Generic assets (not to break)

- `LanguageProfile` registry for `zh-s`, `zh-t`, `ja`, `fr`, `en`, `de`,
  `es`, `it`, `pt`, `ru`, `ko`, plus `other`
  (`src/factory/languages.py:1050-1427`). The `other` fallback is visible via
  `fallback_language_codes` (`src/factory/languages.py:1502-1522`).
- Prompts with placeholders `__SOURCE_LANGUAGE__` / `__TARGET_LANGUAGE__`
  resolved from the profile (`src/factory/translation/pipeline.py:182-194`).
- Declarative target typography for 10 languages (`fr`, `en`, `es`, `de`,
  `it`, `ru`, `pt`, `ja`, `zh`, `ko`, plus `none`)
  (`src/factory/languages.py:729-836`), applied deterministically
  (`src/factory/export/typography.py:387-398`).
- Entity detection by Aho-Corasick with word boundaries driven by the
  source profile or by the script of the form
  (`src/factory/context/alias_index.py:51-65`).
- EPUB language set from the real target language
  (`src/factory/export/epub.py:331`, `src/factory/export/epub.py:389`).
- QA script families already declared for Hebrew, Greek, Devanagari, Thai
  and Korean (`src/factory/qa/generic.py:140-151`), even if the corresponding
  profiles are still missing.
- UI i18n with English source and one JSON bundle per language
  (`src/factory/locales/bundle.py:25`, `webui/src/i18n/index.tsx:1-6`).

## 4. Findings by area

### 4.1 Ingest

**I1 - The declared EPUB language is ignored outside `zh`/`ja`/`en`/`fr`**
(`blocking`).
Ref: `src/factory/ingestion/parser.py:484-492`.
Assumption: `_epub_language` accepts the declaration only for `zh`, `ja`,
`en`, `fr`; any other code falls back to `detect_source_language`.
Impact: an EPUB declaring `de`, `es`, `it`, `pt`, `ru` or `ko` is classified
`other`, or `en`/`fr` if Latin is present; wrong profile, wrong
chaptering, identity typography.
Fix: if the normalized code belongs to the registry, keep it;
use detection only if the code is absent or massively contradicted
by the script. Test each declared profile.

**I2 - Automatic detection covers only five scripts** (`blocking`).
Ref: `src/factory/languages.py:1616-1664`.
Assumption: `script_counts` counts only Latin, cjk, kana, Cyrillic and
Arabic; `detect_source_language` then chooses only among these scripts, and
any non-French Latin becomes `en`.
Impact: non-Latin scripts (`ru`, `ko`, `ar`, `hi`, `th`, `he`, `el`):
class `other` or `en` if Latin appears (blocking). Latin (`de`, `es`,
`it`, `pt`, `nl`, `pl`, `tr`, `vi`): class `en` or `fr`, neighboring
but incorrect profile (degraded).
Fix: add hangul, Hebrew, Greek, Devanagari and Thai to
`script_counts`; use `lingua` (optional) or a function-word detector
for Latin; never reduce Latin to `fr`/`en`.

**I3 - French markers wrongly classify other Latin languages**
(`degraded`).
Ref: `src/factory/languages.py:1613`, `src/factory/languages.py:1663`.
Assumption: the markers include `le`, `la`, `des`, `une`, `est`, `et`;
the test is binary French/English.
Impact: a German text containing `des`, or Spanish/Italian containing
`la`/`le`, is classified `fr`; the source profile, the cleaning and the chapter
rules are those of French.
Fix: remove the ambiguous words, require several markers or discriminating
diacritics, and prefer a statistical detector.

**I4 - Greek, Hebrew, Turkish and Baltic codecs are missing from the fallback**
(`degraded`).
Ref: `src/factory/ingestion/encoding.py:64-65`,
`src/factory/ingestion/encoding.py:71-79`,
`src/factory/ingestion/encoding.py:96-119`.
Assumption: the fallback ladders do not contain `cp1253`, `cp1255`,
`cp1254` or `cp1257`; the whitelist covers `cp1257` and `iso8859-9` but
not `cp1253`/`cp1255`/`cp1254`.
Impact: a cp1253 (Greek), cp1255 (Hebrew), cp1254 (Turkish) or cp1257
(Baltic) TXT may fail or produce mojibake; the `charset-normalizer` candidates
are filtered by `_ALLOWED_CODECS`.
Fix: add `cp1253`, `cp1255`, `cp1254`, `cp1257`, `cp1258`,
`iso8859-7/8` to the whitelist and to the ladders, with a family bonus.

**I5 - The plausibility gate is calibrated Latin/CJK** (`degraded`).
Ref: `src/factory/ingestion/encoding.py:130-135`,
`src/factory/ingestion/encoding.py:306-341`.
Assumption: `_ALLOWED_PUNCT` and `_script_mix_ok` do not cover the
punctuation nor the Arabic, Hebrew, Devanagari or Thai scripts; these scripts
are treated as "exotic".
Impact: Arabic, Hebrew, Devanagari, Thai; the punctuation may make the
plausibility gate fail, and a wrong decoding is not detected by
`_script_mix_ok`.
Fix: use the Unicode punctuation categories (`P*`) rather than
a whitelist, and extend `_script_mix_ok` to the added scripts.

**I6 - Native digits are not recognized in titles**
(`degraded`).
Ref: `src/factory/ingestion/chapter_rules.py:99`,
`src/factory/languages.py:358-410`, `src/factory/languages.py:463-471`.
Assumption: `_HEADING_NUM_RE` only knows Arabic, full-width,
Eastern Arabic and Roman digits; `parse_chapter_number` only converts
Latin/Chinese.
Impact: titles numbered in native digits (Hindi, Thai, Bengali,
Tamil, etc.) are not recognized; fallback to a single chapter or
heuristic renumbering.
Fix: accept the Unicode category `Nd` and add a generic
per-script conversion, or at least a per-profile digit parser.

**I7 - Chapter and front matter keywords are limited**
(`degraded`).
Ref: `src/factory/languages.py:227-243`, `src/factory/languages.py:247-256`.
Assumption: the Latin chapter and volume keywords are limited to
a few languages; the front matter rules are `fr`, `en`, `de`, `es`,
`it`, `pt`, `ru`, `ko`.
Impact: for `nl`, `pl`, `tr`, `vi`, `id`, etc., chaptering depends on
the numeric heuristic; unnumbered prologues/epilogues and
volumes are not recognized.
Fix: extend the keyword sets per profile, or generalize a
numbered-title and front-matter detector with a per-language list.

**I8 - CJK normalization is applied to Japanese** (`degraded`).
Ref: `src/factory/ingestion/normalizer.py:43-47`,
`src/factory/languages.py:29-53`, `src/factory/languages.py:1059`.
Assumption: `normalize` applies the full-width conversion and the
CJK punctuation to any `is_cjk` profile, hence also to Japanese; the
Japanese quotation marks are transformed before segmentation. `ja` has no
`segment_rules`.
Impact: Japanese (source); the quotation forms are lost early; the
system/poem typing is absent. Dialogue is still detected by `"`, but the
metrics and the punctuation QA are impoverished.
Fix: carry per-profile normalization flags (full-width,
punctuation, quotation conversion) and add `segment_rules`
`ja`/`ko`.

**I9 - The source quotation marks do not match the typography**
(`degraded`).
Ref: `src/factory/languages.py:866`,
`src/factory/ingestion/segmenter.py:54-61`.
Assumption: `LanguageProfile.dialog_quotes` is `('"',)` by default; only
`ja` overrides it; `zh` uses the default, but its quotation marks are
converted to `"` by normalization.
Impact: a source dialogue in French quotation marks (fr), German
quotation marks (de), em dash (es/ru) or Korean quotation marks (ko) is not
typed `dialogue`; the punctuation checks, the T/V matrix and the style
metrics are less relevant.
Fix: derive `dialog_quotes` from the typography profile (which already contains
these conventions) or declare it per profile.

**I10 - The language defaults remain `zh-s` -> `fr`** (`cosmetic`).
Ref: `src/factory/models/ir.py:87-88`, `src/factory/db/orm.py:47-48`,
`src/factory/config.py:220`, `src/factory/ingestion/pipeline.py:56`.
Assumption: the default values remain `source_language="zh-s"` and
`target_language="fr"`; the provisional upload record also uses `zh-s`
(`src/factory/web/routers/ingest.py:220`).
Impact: all pairs, if the language is omitted: silent zh -> fr.
Fix: make the target mandatory in the API/UI, keep the defaults
only for compatibility, and explicitly mark the fallback.

**I11 - The documentation still presents the pipeline as zh -> fr**
(`cosmetic`).
Ref: `src/factory/__init__.py:1`, `src/factory/export/__init__.py:1`,
`docs/architecture.md:1`.
Assumption: the docstrings and the architecture introduction speak of
"Chinese to French".
Impact: all pairs (documentation); misleading reading for the
contributors, with no runtime effect.
Fix: update the docstrings and the introduction toward "any
language to any language".

### 4.2 Extraction and naming

**N1 - The naming generics are Chinese -> French** (`degraded`).
Ref: `src/factory/prepass/nomenclature.py:32-84`,
`src/factory/prepass/nomenclature.py:203-279`,
`src/factory/prepass/nomenclature.py:313-356`.
Assumption: `PLACE_GENERIC`, `FACTION_SUFFIX`, `TECHNIQUE_SUFFIX` and
`TITLE_SEMANTIC` translate Chinese into French; `decide` and
`mechanical_candidates` do not receive the target language.
Impact: for `zh -> en`, the mechanical candidates produce French forms
(`Secte`, `ville`, `Technique`); for `zh -> ja` or `zh -> ko`,
pinyin is proposed although the target is not Latin.
Fix: pass the target profile; move the generics per target
language; for a non-Latin target, do not propose pinyin/Hepburn as a
default candidate.

**N2 - Romanization depends on the source, never on the target**
(`degraded`).
Ref: `src/factory/languages.py:1008-1048`,
`src/factory/languages.py:1050-1077`,
`src/factory/prepass/nomenclature.py:240-249`.
Assumption: the romanization scheme is `pinyin` for `zh` and `hepburn`
for `ja`, without consideration of the target.
Impact: `zh -> ja` proposes pinyin, `ja -> zh` proposes Hepburn; the
namer can correct, but the candidates are misleading and the decision
cost increases.
Fix: choose the candidate strategy according to the source and the target
(target script, name policy), with `keep`/`translate` fallback.

**N3 - The variant threshold is the same for all scripts**
(`degraded`).
Ref: `src/factory/languages.py:682`, `src/factory/prepass/reduce.py:271-306`.
Assumption: `variant_min_len` is 2 by default and for all the existing
profiles; the comment nevertheless indicates that two Latin letters are
noise.
Impact: Latin targets; short variants (`Ma`, `Li`) become
merge candidates; the LLM filters, but the noise increases and so does the risk of
false merge.
Fix: script-dependent threshold: 2 for han/kana, 3 or 4 for Latin;
test real short names.

**N4 - The register taxonomy is oriented toward Chinese web-novel**
(`degraded`).
Ref: `src/factory/models/prepass.py:18`, `prompts/v5/extract.md:50`.
Assumption: `RegisterKind` is a closed list: `formal`, `familiar`,
`martial`, `supernatural`, `humorous`, `mixed`.
Impact: all pairs outside the web-novel genre; a romance,
legal, historical or contemporary novel has no suitable value; the model
forces an approximate category.
Fix: add a free register or a generic taxonomy
(formal/neutral/familiar + domain), with a mapping to the historical
values.

**N5 - Address is compressed into a European T/V axis**
(`degraded`).
Ref: `src/factory/models/prepass.py:78-96`.
Assumption: the address forms are `Literal["tu", "vous"]`, with
levels `familier`, `neutre`, `respectueux`, `honorifique`.
Impact: systems with more than two levels (Japanese keigo, Korean, Thai,
Javanese) are compressed; the T/V matrix loses information.
Fix: keep `tu`/`vous` as the canonical label for the matrix,
but add a generic scale and per-target profile forms.

### 4.3 Context and prompts

**C1 - The prompts and labels are in French whatever the pair**
(`degraded`).
Ref: `src/factory/context/assembler.py:625-636`,
`src/factory/context/assembler.py:662`,
`src/factory/translation/repair.py:473-513`,
`src/factory/qa/judge.py:326-338`, `prompts/v5/namer.md:1`,
`src/factory/prepass/review.py:101-139`.
Assumption: the block labels and most of the prompts are in
French; only the output language is passed by placeholder.
Impact: for an `en -> ja` or `ar -> de` pair, the model receives a
French frame; the multilingual models support it, but the weak
or non-French-speaking models may drift, and the localization is blocked.
Fix: localize the skeleton by interface/meta language, or
standardize an English meta-language with explicit target output.

**C2 - The style audit is zh-centered and returns its observations in French**
(`degraded`).
Ref: `prompts/v5/style_audit.md:15`, `prompts/v5/style_audit.md:32`,
`src/factory/audit/style.py:252-260`.
Assumption: the prompt cites the `chengyu` and asks for observations "in
French".
Impact: the drift audit is zh-centered and returns its observations in
French even for a German or Japanese target.
Fix: remove `chengyu` from the generic prompt and ask for the
observations in the target language (or in the interface language).

**C3 - The UI translation imposes formal address (vouvoiement)** (`degraded`).
Ref: `prompts/v5/ui_locales.md:30`.
Assumption: the prompt imposes formal address and short sentences without a final
period.
Impact: French rule applied to all interface languages;
unsuitable politeness in Japanese/Korean/Chinese/Arabic, and sometimes wrong
punctuation.
Fix: carry the politeness instruction in the interface language
profile; keep a neutral instruction by default.

**C4 - Token estimation is blind to the script** (`degraded`).
Ref: `src/factory/translation/translator.py:60`,
`src/factory/translation/translator.py:215-221`,
`src/factory/llm/tokens.py:12-20`, `src/factory/qa/judge.py:676-682`.
Assumption: the output estimation assumes a factor `1.5` (han -> Latin)
and `2` UTF-8 bytes per token.
Impact: for Latin -> Latin, the factor overestimates; for
Arabic/Hebrew/Thai, the byte/token ratio is wrong; the judge windows and batches
are badly dimensioned (over-splitting or truncation).
Fix: estimation per script family or model tokenizer;
calibrate on samples per script.

### 4.4 QA

**Q1 - Numbers in words are read only for `fr`/`en`** (`degraded`).
Ref: `src/factory/qa/deterministic.py:457-501`,
`src/factory/languages.py:887`, `src/factory/languages.py:1101`,
`src/factory/languages.py:1146`.
Assumption: `number_words` is only filled for `fr` and `en`; the
Chinese numerals are read for han/Japanese sources and CJK targets.
Impact: a `de`, `es`, `it`, `pt`, `ru` or `ko` target that writes the
numbers in words is flagged "missing number"; the check is blocking and
triggers unnecessary repairs. Korean in hangul is not covered
by `_chinese_ints`.
Fix: add the number tables per target profile, or switch the
check to `warning` as long as a pair is not calibrated; add the
hangul numerals.

**Q2 - The length ratio is calibrated only for zh -> fr**
(`degraded`).
Ref: `src/factory/qa/deterministic.py:59-70`.
Assumption: `RATIO_BOUNDS` contains only `zh-s -> fr` and `zh-t -> fr`;
the other pairs use the family bounds.
Impact: the uncalibrated pairs have a coarse ratio check (false
positives/negatives), but remain in `warning` and do not block.
Fix: calibrate per pair with `probes.propose_ratio_bounds`;
keep the family bounds as a visible fallback.

**Q3 - The alphabetic -> CJK floor ignores Korean** (`degraded`).
Ref: `src/factory/qa/deterministic.py:269-273`.
Assumption: the ratio floor considers only `han` and `japanese`.
Impact: `en -> ko` is not recognized as a "compact" target; the ratio
bounds remain too high and report false omissions.
Fix: include `korean` (or any non-`space_aware` target) in the
floor computation.

**Q4 - A Chinese output passes the Japanese script check**
(`degraded`).
Ref: `src/factory/qa/generic.py:140-151`,
`src/factory/qa/generic.py:293-310`, `src/factory/config.py:191`.
Assumption: `SCRIPT_FAMILIES["japanese"]` accepts `han` or `kana`;
`target_language_id` (via `generic_lingua_enabled`) is disabled by default.
Impact: a Chinese output (han only) passes `target_script` for a
Japanese target; without `lingua`, no second net.
Fix: require a minimum share of kana for `ja`, or enable
`target_language_id` on the risky pairs.

**Q5 - Parasitic meta-text is detected only in English/French**
(`degraded`).
Ref: `src/factory/qa/generic.py:72-80`.
Assumption: `META_TEXT_RE` only knows English/French words
(`translator`, `traducteur`, `editor`, `editeur`, etc.).
Impact: the parasitic paratext in German, Spanish, Italian, Russian,
Korean, Japanese or Chinese is not detected.
Fix: add keywords per profile or multilingual generic patterns
(`note`, `translation`, role prefix).

**Q6 - The quotation pairs are incomplete** (`degraded`).
Ref: `src/factory/qa/generic.py:98-111`.
Assumption: the pairs cover the French, English and CJK forms,
plus the straight quote; not the German, Arabic or Hebrew forms.
Impact: the unbalanced delimiters are not detected for
German, Arabic or Hebrew.
Fix: complete `QUOTE_PAIRS` or derive it from the typography
profiles.

**Q7 - Diacritic folding distorts non-Latin scripts**
(`degraded`).
Ref: `src/factory/qa/term_check.py:90-96`.
Assumption: `fold` removes all the NFD combining marks.
Impact: in Devanagari, the vowel signs are combining marks:
folding distorts the terms. In Arabic/Hebrew, the harakat/niqqud are
removed; the `preferred` matching becomes wrong.
Fix: limit the diacritic folding to the Latin scripts;
normalize per script (no global NFD).

**Q8 - The omission threshold is an absolute number of characters**
(`degraded`).
Ref: `src/factory/qa/omission.py:35-38`, `src/factory/qa/omission.py:114`.
Assumption: `MIN_SHORTFALL_CHARS` is 15 for all the targets.
Impact: for a CJK target, 15 characters represent much more
content than for a Latin target; real omissions fall below the
threshold.
Fix: make the threshold depend on the target script or on the token
estimation.

**Q9 - QA consequence of I9: the dialogue check is inert**
(`degraded`).
Ref: `src/factory/qa/deterministic.py:614-650`.
Assumption: the dialogue punctuation handles `zh` separately, then uses
`dialog_quotes` of the source profile; the targets without recorded typography
make the check inert.
Impact: the source dialogues `es`/`ru` in em dash and `fr` in French
quotation marks are not recognized (I9 link); the check reports nothing.
Fix: use the `dialog_quotes`/`dialogue_style` source of truth
of the source profile, aligned with the typography.

**Q10 - The style metrics assume Latin/CJK or spaces**
(`degraded`).
Ref: `src/factory/audit/style.py:72-94`.
Assumption: the punctuation, the sentence splitting and the tokenization
assume Latin/CJK or spaces.
Impact: Thai (no spaces between words) is tokenized as a single
unit; the Arabic/Hebrew/Devanagari punctuation is not counted; the
drift metrics are noisy.
Fix: punctuation and splitting per profile; adapted tokenizer (or
external segmentation) for the scripts without spaces.

**Q11 - Mojibake detection targets mostly French**
(`degraded`).
Ref: `src/factory/qa/generic.py:82-90`.
Assumption: `MOJIBAKE_RE` targets mostly UTF-8 read as latin-1 (French
case).
Impact: the Cyrillic, Greek, Hebrew, Thai or Devanagari mojibake is not
detected.
Fix: add signatures per encoding family or rely on
`charset-normalizer`/`ftfy` for verification.

**Q12 - The evaluation annotations are in French** (`cosmetic`).
Ref: `src/factory/evaluation/proxy_annotation.py:69-70`,
`src/factory/evaluation/translator_ab.py:325`,
`src/factory/evaluation/repair_eval.py:8`.
Assumption: the prompts ask for French outputs.
Impact: the evaluation artifacts are French for all the pairs;
comparison and review less readable for the non-French-speaking
operators.
Fix: parameterize the annotation language by the target language or the
interface language.

### 4.5 Export

**E1 - The typographic letter class is limited to Latin-1**
(`degraded`).
Ref: `src/factory/export/typography.py:57`,
`src/factory/export/typography.py:387-398`.
Assumption: `_LETTER` only covers `A-Za-z` and Latin-1; the apostrophe
and dash regexes rely on it.
Impact: for Polish, Turkish or Vietnamese, the letters outside
Latin-1 do not trigger the typographic spacing; the rendering is
incomplete.
Fix: use a Unicode letter class (`[^\W\d_]`) rather
than a Latin-1 range.

**E2 - The appendix labels fall back to French** (`degraded`).
Ref: `src/factory/export/epub.py:83-96`, `src/factory/export/epub.py:239`,
`src/factory/export/epub.py:257`, `src/factory/export/epub.py:291`,
`src/factory/languages.py:903`.
Assumption: the appendix labels, the note causes and the default
description fall back to French; `_NOTES_CAUSE_LABELS` only has
`fr`/`en`.
Impact: for a `de`, `es`, `it`, `pt`, `ru`, `ko` or `other` target, the
glossary, the notes or the EPUB metadata may display French.
Fix: provide labels per profile or neutral (English) fallbacks,
and extend `_NOTES_CAUSE_LABELS`.

**E3 - The EPUB CSS has no per-script font fallback** (`cosmetic`).
Ref: `src/factory/export/epub.py:64-70`.
Assumption: the CSS imposes `Georgia, serif` without a per-script fallback
stack.
Impact: potentially poor rendering for CJK, Arabic, Hebrew or
Devanagari depending on the reader.
Fix: add a `font-family` stack with per-script fallbacks.

**E4 - A new language without typography breaks the export**
(`degraded`).
Ref: `src/factory/export/typography.py:387-398`.
Assumption: a language profile without a registered `TypographyProfile`
raises `KeyError` (assumed configuration error).
Impact: any new target without typography breaks the export; it is not
silent, but it is an operator prerequisite.
Fix: validate the registry at startup; document the `identity`
profile for the new targets.

**E5 - Ordinals and separators do not follow the target**
(`degraded`).
Ref: `src/factory/export/typography.py:257-272`.
Assumption: `format_numbers` and `format_ordinals` are only active for
`fr`.
Impact: the residual English ordinals (`1st`) remain as is in a
`de`, `es` or `it` target; the thousands separators do not follow the
target.
Fix: add the ordinal/separator rules per profile, or
let the model produce them and check them in QA.

**E6 - Title case is French** (`cosmetic`).
Ref: `src/factory/export/typography.py:75-80`,
`src/factory/export/typography.py:275-339`.
Assumption: the title case and the function words are French; only `fr`
and `en` declare `title_case`.
Impact: a target that would want a proper title case has no rule;
today the risk is limited because the other profiles are in `sentence`.
Fix: add `title_case` per profile with local function words.

### 4.6 UI

**U1 - The UI offers only seven languages** (`blocking`).
Ref: `webui/src/pages/ImportPage.tsx:33-41`,
`webui/src/pages/ImportPage.tsx:144`,
`webui/src/pages/ImportPage.tsx:287-321`.
Assumption: the `LANGS` list only offers `auto`, `zh-s`, `zh-t`, `ja`,
`ko`, `en`, `fr`; the default target is `fr`.
Impact: the `de`, `es`, `it`, `pt`, `ru` profiles exist on the backend
but are not selectable; the UI does not allow the "any
language" pairs that it claims to cover.
Fix: expose the language registry via an API route and populate the
two selects; do not maintain a hard-coded list.

**U2 - The UI displays the raw codes** (`cosmetic`).
Ref: `webui/src/components/WorkLayout.tsx:79`,
`webui/src/pages/DashboardPage.tsx:202`.
Assumption: the UI displays `zh-s -> fr`.
Impact: all pairs; unclear reading for the non-technical
operators; the localized labels already exist in the profiles.
Fix: display the profile name and the code, with translation in the
interface language.

**U3 - Three target defaults coexist** (`cosmetic`).
Ref: `webui/src/pages/ImportPage.tsx:144`,
`src/factory/ingestion/pipeline.py:56`, `src/factory/config.py:220`.
Assumption: `fr` in UI, `DEFAULT_TARGET_LANG = "fr"` and
`default_target_language = "fr"` are three distinct sources.
Impact: all pairs; an evolution of the default target may
diverge between UI, CLI and job; the behavior is not driven by a
single source.
Fix: expose the backend default to the UI and remove the UI constant.

## 5. Prioritized roadmap

Priorities: `P0` = to be processed before announcing a new pair; `P1` =
strong degradation but workaroundable; `P2` = finishing/debt. The mention
"No operator input" indicates whether the item can be implemented without a
product decision or prior linguistic validation. The dependencies are
explicit. No item changes the advisory nature of the judge: the
verdicts remain advisory-only.

### 5.1 Ingest

- P0 - I1: respect the declared EPUB language if it is in the registry.
  No operator input: yes (unit test per profile).
  Depends on: language registry (existing).
- P0 - I2: extend `script_counts` and the detection.
  No operator input: partial (counters yes; adding `lingua` =
  dependency decision).
  Depends on: I4/I5 for the consistency of scripts and codecs.
- P0 - I9: `dialog_quotes` derived from typography.
  No operator input: yes.
  Depends on: none; unblocks Q9.
- P1 - I3: remove the ambiguous French markers.
  No operator input: yes.
  Depends on: I2 for the Latin detector.
- P1 - I4/I5: Greek/Hebrew/Turkish/Baltic codecs + Unicode punctuation.
  No operator input: yes.
  Depends on: I2 for the script detection.
- P1 - I6: native digits in titles.
  No operator input: yes (`Nd` category); conversion per script =
  partial.
  Depends on: none.
- P1 - I7: extend the chapter/front matter keywords.
  No operator input: yes (factual data).
  Depends on: none.
- P1 - I8: normalization and `segment_rules` per profile.
  No operator input: partial (ja/ko require validation on corpus).
  Depends on: I9 for the typing of dialogues.
- P2 - I10/I11: defaults and docstrings.
  No operator input: no for the defaults (product decision); yes for
  the docstrings.
  Depends on: U3 for the single source of the default.

### 5.2 Extraction and naming

- P0 - N1: target language in `decide`/`mechanical_candidates`.
  No operator input: partial (plumbing yes; tables per target =
  linguistic validation).
  Depends on: N2 for the candidate strategy.
- P1 - N2: candidate strategy according to source and target.
  No operator input: yes.
  Depends on: none.
- P1 - N3: variant threshold per script.
  No operator input: yes.
  Depends on: none.
- P2 - N4/N5: register and address taxonomy.
  No operator input: no (linguistic decision).
  Depends on: operator validation.

### 5.3 Context and prompts

- P1 - C2: remove `chengyu`, observations in the target language.
  No operator input: yes.
  Depends on: none.
- P1 - C3: UI politeness per profile.
  No operator input: yes (neutral instruction by default).
  Depends on: existing politeness profiles.
- P2 - C1: localized prompt skeleton (includes the naming prompts).
  No operator input: partial (choice of meta-language = product decision).
  Depends on: C2/C3 for the first blocks.
- P2 - C4: token estimation per script.
  No operator input: partial (heuristic yes; calibration = data).
  Depends on: measurements per script.

### 5.4 QA

- P0 - Q1: numbers in words per target or non-blocking check.
  No operator input: partial (tables = validation).
  Depends on: target profiles and number tables.
- P0 - Q9: `dialog_quotes`/dash source.
  No operator input: yes (with I9).
  Depends on: I9.
- P1 - Q4: require kana for `ja`.
  No operator input: yes.
  Depends on: none.
- P1 - Q5/Q6: multilingual meta-text and quotation marks.
  No operator input: yes.
  Depends on: none.
- P1 - Q7: diacritic folding limited to Latin.
  No operator input: yes.
  Depends on: none.
- P1 - Q10: style metrics per profile.
  No operator input: partial (Thai tokenizer = technical choice).
  Depends on: I2 for the scripts.
- P1 - Q11: multi-script mojibake.
  No operator input: yes.
  Depends on: I4/I5.
- P1 - Q3: include `korean` in the ratio floor.
  No operator input: yes.
  Depends on: none.
- P2 - Q2/Q8: ratio and omission calibration.
  No operator input: no (operator calibration).
  Depends on: corpus per pair.
- P2 - Q12: language of the evaluation annotations.
  No operator input: yes.
  Depends on: none.

### 5.5 Export

- P1 - E1: Unicode letter class.
  No operator input: yes.
  Depends on: none.
- P1 - E2: non-French labels/metadata.
  No operator input: yes (neutral fallback).
  Depends on: target profiles.
- P1 - E4: typography registry validation.
  No operator input: yes.
  Depends on: none.
- P2 - E5/E6: ordinals and title case per profile.
  No operator input: partial (linguistic rules).
  Depends on: operator validation.
- P2 - E3: per-script font stack.
  No operator input: yes.
  Depends on: none.

### 5.6 UI

- P0 - U1: selects fed by the backend registry.
  No operator input: yes.
  Depends on: registry API route; I2 for the display of profiles.
- P1 - U3: single source of the target default.
  No operator input: yes.
  Depends on: U1.
- P2 - U2: localized language names.
  No operator input: yes.
  Depends on: U1.

### 5.7 P0 summary

Before announcing a new pair, process:

1. I1 and I2: the declared language and the automatic detection must cover
   all the profiles of the registry, otherwise the pair is silently
   wrong.
2. U1: the UI must offer all the profiles, otherwise the pair is not
   accessible on the normal path.
3. N1: the naming candidates must not inject French into
   a non-French target.
4. Q1: numbers in words must not trigger blocking repairs
   on the non-`fr`/`en` targets.
5. I9/Q9: the non-ASCII source dialogues (French, German quotation marks,
   em dash, Korean quotation marks) must be typed and checked, otherwise
   the dialogue QA is inert on part of the pairs.

## 6. Required operator decisions

- Add complete profiles for `ar`, `hi`, `th`, `he`, `el`, `vi`,
  `tr`, `nl`, `pl`, etc. (chaptering, typography, politeness, numbers,
  ratio).
- Calibrate `RATIO_BOUNDS` and the omission thresholds per pair (published
  translation data, never an invented value).
- Validate the number-in-words tables, the ordinals and the case rules
  per target language.
- Choose the register taxonomy and the address scale (N4/N5).
- Choose the meta-language of the prompts (historical French or English).
- Decide on the official support of `lingua` (optional dependency) for the
  detection and `target_language_id`.
- Translate the additional interface bundles and validate the UI politeness
  per language.

## 7. Verification

- `git diff --check`: to run after writing.
- ASCII scan of the added lines: expected `0` non-ASCII character.
- Line width: maximum 80 columns.
- Scope check: only `docs/audit-multilingual-assumptions.md` is
  modified; no other file.
- No code, test or LLM call is modified by this audit.