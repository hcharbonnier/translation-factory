# Handover - prompt test campaign (variants x thinking)

> **Standalone** document for an agent with a fresh context: it covers only this
> campaign. Do not confuse it with `docs/plan.md` (general doctrine) - the only
> sections useful here are listed in section 2.

## 1. Objective

Compare **6 translation prompt configurations** on `xiaomi/mimo-v2.6-pro`
(role `translator`, the pipeline pivot):

| Config | Prompt variant | Thinking |
|---|---|---|
| A-on | A (iterative optimization by reasoning) | enabled |
| A-off | A | disabled |
| B-on | B (guided rubric + self-verification) | enabled |
| B-off | B | disabled |
| C-on | C (combination A+B) | enabled |
| C-off | C | disabled |

Winning criterion (pre-registered): **decrease in major defects** (proxy,
major bar) **without increasing inference cost** - the acceptable cost ceiling is
set by the operator ("X %" to be requested before launch if not yet given). Cost
is measured from the `llm_calls` log
(`input_tokens`, `output_tokens`, `reasoning_tokens`, `cost_usd`) - reasoning
tokens **are billed**: "without increasing cost" is proven, not assumed.

## 2. Minimal reading before starting

1. `AGENTS.md` - the 9 invariants (they take precedence over any implementation idea).
2. `docs/plan.md` **section 2.1** (values decided before measurement, ThresholdSet) and
   **section 2.2** (gradation of checks) - the measurement discipline.
3. `docs/plan.md` **section 4.5 (D-J7...D-J10, 30/10)** - the **major bar** (D-J8):
   the E.6 rule "any minor -> flagged" saturates at 90 %+ refusals and measures
   nothing; the quality axis is the **major** (`repair`).
4. This document.

## 3. Starting state

- Branch `litellm`, HEAD `e9a860e`; **working tree**: `docs/handover-prompt-tests.md`
  + cost display fixes (section 6) - **not committed, operator approval required
  before any commit** (rule set on 30/10: no commit without explicit approval).
- Count of record: **1403 green tests (1 skip)**, ruff green, mypy 153 files,
  i18n:check (917 strings) + webui build green.
- Pilot database: `pilot.db` (git-ignored) - `wpilot` (20 chapters, bible v88),
  `wwitness` (3 chapters, bible v6). Translator role = `xiaomi/mimo-v2.6-pro`.
- Commands in PowerShell 5.1: no `&&`, no heredoc; `$env:PYTHONIOENCODING="utf-8"`
  for display; **`$env:FACTORY_DB_URL = "sqlite+aiosqlite:///./pilot.db"` required
  on each command**.

## 4. The three prompt variants (operator texts)

The variants replace **the strategic section** of `prompts/v5/translate.md`
only. They must all keep the `__TRANSLATE_CONSTRAINTS__` token
(shared fragment `translate-constraints.md`, also used by `repair.md` -
lesson F2: the comparison must vary the strategy, never the constraints).
The output remains the structured `TranslationOutput` schema (segment IDs):
iterative reflection lives in the **reasoning** (hidden), never in the
output. Adapt the mentions "provide only the final translation" into
"provide only the final structured output".

### Variant A - TRANSLATION: ITERATIVE OPTIMIZATION BY DEEP REASONING

> Taking into account the entirety of the provided context, produce the best
> possible translation of the source text.
>
> Fully mobilize your comprehension, reasoning and generation abilities to seek
> an exceptional literary-quality translation.
>
> Evaluate your translation according to the following five criteria:
> 1. Fidelity to the source text.
> 2. Naturalness and fluency in the target language.
> 3. Respect for the author's literary style.
> 4. Semantic precision and preservation of nuances.
> 5. Balance between fidelity, naturalness and elegance.
>
> After producing a first translation, engage in an in-depth process
> of self-evaluation and iterative improvement.
>
> Examine reformulation possibilities, compare relevant linguistic
> alternatives, identify possible weaknesses and explore different
> ways to improve the result.
>
> **Repeat this process once** (a bounded revision pass - the cost must
> remain comparable between configs).
>
> Do not settle for correcting obvious errors: also seek out
> possibilities for stylistic, idiomatic and semantic improvement, even
> when the first translation is already satisfactory.
>
> Fidelity to the source text remains a fundamental requirement: no
> stylistic improvement must lead to an unjustified change of the original
> meaning, **nor any addition, nor removal of content**.
>
> Perform a final in-depth check before providing the result.
>
> **OUTPUT FORMAT:** provide only the final structured output, without
> exposing your reflections, your intermediate evaluations or your versions.

*(Two deviations assumed from the original text: revision bounded to one
pass - "up to the maximum" makes the cost unbounded and non-comparable; and
the explicit prohibition of addition, which responds to the observed defect
profile: the proxy documented content additions induced by embellishment.)*

### Variant B - Rubric-Guided Generation with Self-Verification

> Produce the translation while respecting the following independent criteria, then
> verify each of them in your reasoning before delivering the result:
> 1. **Semantic fidelity**: preserve exactly the meaning of the original text.
> 2. **Completeness**: lose no information, nuance or negation.
> 3. **Terminological precision**: use the terms of the bible and the
>    proper names in accordance with the provided decisions.
> 4. **Fluency**: produce natural text in the target language.
> 5. **Consistency**: maintain the same vocabulary, register and
>    temporality choices from one segment to another.
>
> For each criterion, perform a concrete check on your translation,
> correct the detected defects, then produce the final structured output.

*(The original "per-criterion" JSON is discarded from the output: it would inflate
the output tokens and break the `TranslationOutput` schema. The decomposition
acts in the reasoning - that is where the verification budget must be
spent.)*

### Variant C - combination A + B

> Taking into account the entirety of the provided context, produce the best
> possible translation of the source text, seeking an exceptional
> literary quality.
>
> In your reasoning: (1) produce a first translation; (2) verify it
> criterion by criterion - semantic fidelity, completeness (no information,
> nuance or negation lost), terminological precision (bible decisions),
> fluency, consistency (vocabulary, register, temporality); (3) compare the
> relevant reformulations and correct the detected weaknesses; (4) a final
> bounded revision pass.
>
> Fidelity to the source text is absolute: no improvement adds or
> removes content, nor changes the original meaning.
>
> **OUTPUT FORMAT:** provide only the final structured output.

*(Proposed drafting - the operator may adjust it before launch; in that
case, re-hash the variant files and the report carries their fingerprints.)*

## 5. Protocol (pre-registered before any launch)

1. **Materials**: the variant files are materialized outside
   `prompts/v5/` (never touch production prompts during a campaign - any
   edit re-keys the calls, invariant 6). Suggested location:
   `prompts/lab/variant-a.md`, `variant-b.md`, `variant-c.md` (each file
   carries `__TRANSLATE_CONSTRAINTS__`).
2. **Step 1 - smoke**: 1-2 chapters with poor results for a preliminary signal.
   Proposal (verify in `artifacts/annotations/major/`):
   `wwitness --chapters 1` (25 segments of the annotated set, 8 published majors) and
   `wpilot --chapters 2` (7 segments of the set). 6 configs x 2 windows ~ fast.
   **Bias assumed**: selecting weak chapters is a bias - usable
   for the smoke, never for the decision.
3. **Step 2 - paired protocol** (if the smoke shows a signal): same
   segments as the annotated set (`artifacts/annotations/zh-fr.*.jsonl`), **major**
   bar. Discipline: tune on `dev`, verify on `test` **only once**; a variant that
   wins on dev and loses on test is discarded - never re-tried in other forms
   (overfitting: the set is only 100 segments).
4. **Expected output**: a 6-row table -
   `config | majors (repair) | E.6 refusals | tokens in/out/reasoning | USD cost (>= 6 decimals)`;
   paired comparison by segment (improvements/degradations) as
   `translator-ab` already does.
5. **Cost**: storage is in **full precision** (`Float` = IEEE754 double;
   `sdk_cost` and logging do not round - no migration
   required). **Displays** are at 6 decimals (fix of this handover:
   `pilot_report.py` `ROUND(..., 6)`/`:.6f`, webui `toFixed(6)` on all
   cost fields). The campaign report must display **>= 5 decimals** -
   6 retained everywhere.

## 6. Instrumentation to build (small)

The existing bench covers 90 % of the need: `evaluation/translator_ab.py` +
CLI `translator-ab` translates the segments of the set with a candidate (the candidate
**is** the `translator` role of the gateway - D-M17, routing is by role),
has them labeled by the proxy (`fill_candidates_proxy`, key = fingerprint of the
candidate text, free replay) and compares by segment. Required extensions:

1. `--prompt <file>`: load the variant (with expansion of the
   `__TRANSLATE_CONSTRAINTS__` token, cf. `translator.expand_constraints`) instead of
   `prompts/{version}/translate.md`.
2. `--thinking / --no-thinking`: toggles the `thinking` of the candidate
   `RoleConfig` (the spec changes -> the idempotency keys are distinct per config, confirmed).
3. `--label <tag>`: `run_id = ab-<tag>` to **attribute cost per config**
   (otherwise calls mix together); the report aggregates
   `input_tokens/output_tokens/reasoning_tokens/cost_usd` from `llm_calls`
   by `run_id`.
4. Report cost fields: full-precision floats, display >= 6 decimals.

Labeling: `fill_candidates_proxy` (E.6 grid) is enough - the **majors** are
read in the `repair` class (the major bar = `repair` vs `accepted`);
no need for `--rule major` for this campaign.

## 7. Known pitfalls (experienced on 30/10)

- **Re-key**: both the version AND the content fingerprint of the prompt enter the
  keys; a toggled `thinking` too. The calls of the 6 configs are therefore
  naturally isolated - but **no edition of `prompts/v5/`** during the
  campaign.
- **Routing by role** (D-M17): `translate_window` calls
  `gateway.complete(role="translator")` - the candidate must be the gateway
  role, never a silent swap (already wired in `translator-ab`).
- **Structured output**: never request free text as output; the
  models sometimes return the IDs in brackets (`[id]`) - tolerated by
  `normalize_segment_id` (commit `e9a860e`, also in `repair_window`).
  Observed variant `[id|type]` (not tolerated): absorbed by the alignment
  retry, to be watched.
- **SQLite**: an uncommitted writer blocks the others ("database is
  locked") - `translator_ab` commits between translation and labeling;
  do not launch two concurrent writes on `pilot.db`.
- **Long runs**: in the background, never a short timeout (gemini ~3 min/
  window, mimo ~10-660 s); `llm_timeout_s=1800` per call; interrupted calls
  log `canceled` and are replayed.
- **Proxy**: the labels are **machine** (`anthropic/claude-sonnet-5.5`,
  mechanical E.6 decision in `human_decision`); already-made calls
  replay from cache (key = segment + published line + model + fingerprint) -
  relabeling the same text is free.
- **Do not judge on the raw E.6 refusal**: it saturates (90 %+); the axis is the
  major (`repair`). The comparative table must separate the two.

## 8. Commands

```powershell
uv sync
uv run ruff check src/factory tests scripts; uv run mypy src/factory   # 153 fichiers
uv run pytest tests -q                                                  # 1403 attendus (1 skip)
$env:FACTORY_DB_URL = "sqlite+aiosqlite:///./pilot.db"; $env:PYTHONIOENCODING="utf-8"

# Exemple d'invocation par config (après ajout de --prompt/--thinking/--label) :
uv run translate-factory translator-ab wwitness xiaomi/mimo-v2.6-pro `
  artifacts/annotations/zh-fr.dev.jsonl artifacts/annotations/zh-fr.test.jsonl `
  --chapters 1 --prompt prompts/lab/variant-a.md --thinking --label A-on

# Étiquetage/comparaison : le rapport écrit artifacts/eval/translator-ab-wwitness.json
# (copier/renommer par label pour ne pas l'écraser entre configs).
# Coût par config : SELECT role, COUNT(*), SUM(input_tokens), SUM(output_tokens),
#   SUM(reasoning_tokens), ROUND(SUM(cost_usd), 6) FROM llm_calls
#   WHERE run_id = 'ab-A-on' GROUP BY role;
```

## 9. In one sentence

Campaign of 6 prompt configs (A/B/C x thinking on/off) on
`xiaomi/mimo-v2.6-pro`, measured on the major bar by the existing paired bench
(extensions `--prompt/--thinking/--label` + cost per `run_id` at 6 decimals),
smoke on 2 weak chapters then dev/test protocol - victory = fewer
majors without increased cost, everything is replayable from cache, no commit without
operator approval.
