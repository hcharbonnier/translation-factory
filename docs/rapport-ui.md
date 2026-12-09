# Report - UI/UX redesign of the webui

Date: 22 October 2026 - Status: **delivered** - Scope: 100 % of `webui/src`, without
loss of functionality - References: `docs/plan-webui.md` (W1-W8), `AGENTS.md`
(invariants), `docs/CHECKLIST.md` (W9).

## 1. Request

The existing UI was judged "too messy". Symptomatic example: on the work
sheet, **pipeline status, commands and jobs are mixed together** - a
**unified UI is needed where pipeline progress is directly represented with the status
of the jobs**. Rethink 100 % of the UI, without losing a feature, and deliver a
report.

## 2. UX diagnosis of the previous UI

Survey made from the code (`webui/src` at the date of 21/10) and from the complete
inventory of features (each screen, control, API call, dialog).

### 2.1 Structural problems

| # | Problem | Consequence |
|---|---|---|
| D1 | **Two parallel visual systems**: each page declared its own `BTN` / `INPUT` / `statusClass` constants, its own shadows and its `dark:` pairs copied by hand | Inconsistent densities, radii, state colors from one page to another; growing style debt |
| D2 | **Unreadable work sheet**: an `<ol>` list where each row mixes stage name, job status badge, progress bar, error, result and 5 contextual buttons, plus a history table *outside* any stage, plus a global options grid | The user cannot answer "where is my pipeline?" at a glance; commands are not readable as consequences of the state |
| D3 | **Button navigation**: the 6 links of the work sheet (lexicon, review, audit, evaluation, export, provenance) were buttons stacked in the header; each sub-page returned by a "back" link | No position marker, double mental path, header that changes shape on each page |
| D4 | **Flat global header**: a single top bar (brand + 5 entries + user + language + 2 toggles + logout) without grouping | Flat hierarchy, wasted space, preference controls mixed with navigation |
| D5 | **Uneven density**: bare tables without cards, colored help inserts everywhere, handmade stat tiles, dates formatted in hardcoded `fr-FR` | Feeling of "draft": each screen adds its own visual vocabulary |
| D6 | **Missing disclosure**: advanced options and full history shown at the same level as the main action | Permanent visual noise, even for the user who does not need it |

### 2.2 What was good and was kept

- The contextual help model (pinnable tooltips, explained fields, consequence
  dialogs, "simple words" mode) - excellent and unique.
- The data layer: TanStack Query, SSE per work, conflict lock computed
  server-side, explicit invalidation.
- The semantic state color (green/blue/amber/red) - reused, but declined in
  tokens.

## 3. Design principles (decisions D-U1 -> D-U8)

- **D-U1 - A single visual vocabulary.** Everything goes through CSS tokens
  (`--color-*`, `--radius-*`, `--shadow-*` in `styles.css`) and a small set of
  components (`webui/src/ui.tsx`). No more `dark:` pair in the pages: the
  dark theme only redefines the variables.
- **D-U2 - The pipeline is the main object.** On the work sheet, a **pipeline
  stage and the job that executes it are a single visual entity** (card). The
  status, progress, error, result, commands and history of the
  stage live on the same card. The global job table becomes a secondary
  disclosure.
- **D-U3 - Persistent navigation.** Global side rail (Works / Import / Guide /
  System / Accounts) + **tab bar per work** (Pipeline - Vocabulary - Review -
  Audit - Evaluation - Export - Provenance) carried by a common `WorkLayout`.
  The "back" links disappear: navigation is always visible.
- **D-U4 - Progressive disclosure.** The essentials on opening (state, next
  action); advanced options, detailed history, LLM payloads, technical
  details in collapsibles. Nothing is deleted, everything is one click away.
- **D-U5 - One action = one place.** The per-stage options are on the stage
  card (no more global options grid); the full chaining ("run
  everything") has a dedicated banner that consumes these same options; the lifecycle
  (archive / purge) is grouped at the bottom of the page.
- **D-U6 - State before command.** Each card carries a textual state pill
  (never color alone), a job identifier and its timestamps; the
  commands are contextual and only appear in the states where they are
  valid (identical to the previous behavior, but readable).
- **D-U7 - Constant typographic hierarchy and rhythm.** Short scale
  (11 -> 20 px), page max 1180 px, cards with 12 px radius, controls at 8 px, no
  heavy shadows. Technical identifiers are in mono, metadata in
  `ink-mute`.
- **D-U8 - Accessibility and i18n as design constraints.** Textual labels
  on each pill, `aria-*` kept (dialogs, tabs, progress
  bars), visible focus in accent, dates formatted in the **language of
  the interface** (the hardcoded `fr-FR` of the old UI is fixed).

## 4. Information architecture

```
┌──────────┬──────────────────────────────────────────────────────┐
│ tf  logo │ bandeau : budget · langue · mode guidé · thème        │
│          ├──────────────────────────────────────────────────────┤
│ BIBLIOTHÈQUE                                                   │
│   Œuvres      ┌ fiche œuvre ──────────────────────────────┐    │
│   Import      │ Titre + badges · méta · onglets            │    │
│ RÉFÉRENCE     │  Pipeline | Lexique | Relecture | Audit |  │    │
│   Guide       │  Évaluation | Export | Provenance          │    │
│ EXPLOITATION  │  ── contenu de l'onglet ──                 │    │
│   Système     └────────────────────────────────────────────┘    │
│   Comptes                                                      │
│ ────────                                                       │
│ user · rôle · logout                                           │
└──────────┴──────────────────────────────────────────────────────┘
```

- **Shell** (`components/AppShell.tsx`): grouped navigation rail (i18n section
  labels), user account at the foot of the rail, preferences (language, guided
  mode, theme) in the banner - therefore available **everywhere**, including from
  the work pages. The "default password" banner remains.
- **WorkLayout** (`components/WorkLayout.tsx`): common work header (title,
  archived badge, "N running jobs" badge, meta: id, languages, chapters,
  bible version, cost) + the tab bar. It also carries the SSE subscription
  (`events.ts`): **all** work pages are now refreshed live
  (previously: pipeline, evaluation, export only).
- **Dashboard**: works become **cards** (title, series badges,
  meta, chapter distribution bar with legend, active jobs, "Next" insert).
  The 7-column table is replaced by a two-zone reading
  (work / next action).

## 5. The unified pipeline view (answer to the request)

Old "stage" row (mixed):

```
| Ingestion   [terminé]  [barre…] [erreur…] [résultat…]    [Lancer][Redo][Pause]… |
```

New stage card:

```
┌──────────────────────────────────────────────────────────────────┐
│ ①  Import the text   ✓ terminé   #12 · 14:02 · admin    [Redo]  │
│    (explication courte en mode guidé)                            │
│    ▓▓▓▓▓▓▓░░░  phases — 214/214                                  │
│    [chapters: 214] [segments: 12 845]                            │
│    ▸ Options et exécutions précédentes                           │
└──────────────────────────────────────────────────────────────────┘
```

Concretely:

1. **Numbered stage rail**, in pipeline order (ingest -> prepass ->
   translate -> audit -> bench -> export); rail progress pill (to do /
   running / done / failed) + textual job state pill.
2. **One card = one stage = its current job**: status, `#id`, start, trigger,
   progress bar (phase, `current/total`, message), error, result chips,
   and the **contextual commands exactly conforming to the previous behavior**
   (Launch / Redo... / Pause / Stop / Resume / Force stop, "Open" for
   the bench that navigates to evaluation, disabling if archived).
3. **Per-stage collapsible**: its advanced options (concurrency/chapters for
   prepass, durable/force/chapters mode for translate, glossary/directory for
   export) + **its previous runs** (mini-table with status, trigger,
   timestamps, result).
4. **"Full chaining" banner** above the rail: explanation
   (`work.pipeline_help`), progress of the running `pipeline` job (phase = current
   stage), Pause/Resume/Stop/Force stop, main "Run everything" button.
   The confirmations (5 consequences + durable mode warning) are unchanged.
5. **Chapter synthesis** (ingested/translated/flagged/stale distribution) in
   StatGrid: the global state of the work, visible without leaving the sheet.
6. **Global history** (all stages) in a `Collapsible` at the bottom: the same
   table as before (#, stage, status, by whom, start, end, result), but
   secondary.
7. **Lifecycle** (archive / purge + consequences) in a dedicated panel,
   moved out of the work area.

## 6. Design system

**Tokens** (`webui/src/styles.css`): surfaces `canvas / surface / surface-2 /
surface-3`, lines `line / line-strong`, texts `ink / ink-soft / ink-mute`,
accent `accent / accent-soft / on-accent`, states `ok / run / warn / danger / idle`
(+ `-soft` variants), radii `card / control / pill`, shadows `card / pop`. The
`.dark` block redefines the variables -> dark theme without class duplication.

**Components** (`webui/src/ui.tsx`): `Button` (primary/secondary/ghost/danger/
quiet, `busy`), `buttonClass` for links dressed as buttons, `Panel`, `PageHeader`,
`StatusPill` (dot + label), `Chip`, `Progress`, `Field`/`TextInput`/`TextArea`/
`Select`/`Checkbox`, `Table`/`TH`/`TD`/`TR`/`TEmpty`, `Tabs`, `Stat`/`StatGrid`,
`EmptyState`, `Collapsible`, `Disclosure`, `Toolbar`, `KeyValue`.

**Help layer** (`help/index.tsx`): API unchanged (`HelpTip`, `Term`,
`HelpField`, `HelpNote`, `ErrorNote`, `useConfirm`, `usePrompt`), dressing
moved to the tokens (popovers, dialogs, inserts).

**Preferences**: theme (localStorage + account, `theme-boot.js` script kept),
guided mode, language - identical behavior, unified presentation.

## 7. Screen by screen

| Screen | Change |
|---|---|
| Login | Centered card with brand, typed fields, error in tokenized insert |
| Dashboard | Work cards + chapter distribution bar + "Next" insert kept; "first steps" seeding unchanged (redressed) |
| Import | Form structured in 4 numbered sections (file - languages/identity - chapter rule + assistant - series), progress in the action line, report in panel with tiles + link to the work |
| **Work sheet** | **Unified pipeline view (section 5)** |
| Vocabulary (bible) | Internal tabs (entities / matrix / relations / style) in underlined `Tabs`; entity table + editor in two columns; 5 families kept, restyled |
| Review | Chapter selector in the panel header; segment rows with version/model/status chips; inline editing and 4 commands kept |
| Audit | Campaign (launch, loop summary) + live reports (severity G-4) + persisted rounds (G-1) + costs / LLM config with per-role test; "fix in the lexicon" as a button link |
| Evaluation | Bench controls (sample, probes, witness) in the body, launch in the header; 8 result tiles, extrapolation, contamination sub-card, calibration + report |
| Export | Options + start + result zone (EPUB/JSONL downloads, counters, error) |
| Provenance | Runs + call log with filters, pagination and payload unfolding (functionally unchanged) |
| System | Health, budget (gauge + pause/resume/stop), interface languages (LLM translation, addition, deletion), sessions |
| Accounts | Creation, role, active, revocation, password reset, deletion - all consequence dialogs kept; admin audit log in read-only |
| Guide | Restyled topic cards, search and `#topic-...` anchors kept |

## 8. Functional parity

No feature deleted. Exhaustive inventory (interface pages, ~250 interaction
points) verified file by file. Only **moves** and a few
**accepted fixes**:

| Element | Before | After |
|---|---|---|
| Advanced stage options | Global grid collapsed at the top of the sheet | Collapsible of **each** stage |
| Job history | Table at the bottom, always visible | "History" collapsible (the content is identical) |
| Per-stage history | Did not exist | Added in the stage collapsible (no loss, a gain) |
| Full pipeline commands | 1st row of the stage list | Dedicated banner with progress |
| Archive / purge | Buttons in the "stages" banner | "Lifecycle" panel at the bottom of the page |
| Links to the work pages | 6 buttons + "back" | Persistent tab bar |
| Budget | Badge on 2 pages | Global banner (visible everywhere) |
| Real-time SSE | 3 pages | All work pages (`WorkLayout`) |
| Dates (`toLocaleString("fr-FR")`) | Forced language | Interface language |
| Confirmations (launch, resume, external stop, force stop, archive, purge, invalidation, budget stop, sessions, accounts, language deletion) | 11 dialogs | Unchanged (content + consequences) |
| Server-side conflict locking (`/jobs/conflicts`, `stop_job_ids`) | - | Unchanged |

## 9. i18n

- New keys in `locales/parts/70-redesign.en.json`: 8 strings
  (`nav.section.*`, `work.tab.nav_aria`, `work.summary.active_jobs`,
  `work.details.*`, `work.lifecycle.*`, `dashboard.idle_jobs`) + 1 label
  (`work.tab.pipeline`: "Steps" / "Pipeline" depending on guided mode).
- All the other existing keys are reused; `npm run i18n:bundle`
  regenerates `locales/en.json` (652 strings, 60 labels, 111 topics,
  help links verified by `i18n:check`). The other languages are generated
  on demand.
- Automatic audit: each literal key `t()` / `label()` / `topic=` of the front
  exists in the source bundle (0 missing).

## 10. Validation

- `npm run build` (i18n:bundle + `tsc --noEmit` + `vite build`): **green**.
- `pytest tests/web`: **128 green tests** (API and static contracts unchanged).
- i18n key audit: 0 missing.
- Post-J8 synchronization (06/11): G-1/G-4 audit (severity, persisted rounds, launch), `audit_*`/`style_*` settings and admin audit log; `npm run build` and backend tests replayed.
- System health (05/12, D-W5): the System page displays real states - DB by `SELECT 1`, Temporal by bounded health RPC, each LLM backend by an HTTP probe (any response = reachable, transport failure = `down`, `not_configured` distinct). The single-container without Temporal displays `down` instead of a fake `ok`; `sys.health` help and guide card of the `namer` role updated in the English bundle.
- Functional non-regression: the application logic (mutations, payloads,
  confirmations, invalidations, import polling, SSE) was not modified - only
  the JSX and classes moved, apart from the moves listed in section 8.

## 11. Limits and possible follow-ups

- **Contrast/AA**: the tokens are chosen for readable contrast, but a formal
  audit (axe DevTools, screen readers) remains to be done on both themes.
- **Responsive**: the rail switches to horizontal navigation below `lg`; the wide
  tables (provenance, log) remain in horizontal scroll - a compact "list"
  mode would be a next step.
- **Command palette / global work search**: not done (outside the scope
  "without losing functionality"), but the rail + cards prepare the ground for it.
- **Automated UI tests**: nonexistent today (the build + `tsc` make reference);
  a Playwright smoke on the 3 key journeys (import -> pipeline -> export) is to
  be considered.
- **Bundle loading**: only the English bundle is embedded in the main chunk
  (> 500 kB); the other languages are generated on demand and
  loaded from the API.

## 12. Files

- New: `webui/src/ui.tsx`, `webui/src/styles.css` (tokens),
  `webui/src/components/WorkLayout.tsx`, `webui/src/components/BudgetBadge.tsx`,
  `webui/src/events.ts`, `locales/parts/70-redesign.en.json`.
- Rewritten: `components/AppShell.tsx`, `components/{Theme,SimpleMode}Toggle.tsx`,
  `help/index.tsx` (dressing), `pages/*` (page components), `App.tsx` (light).
- Unchanged: `api.ts`, `auth.tsx`, `theme.ts`, `i18n/*`, `help/content.ts`,
  the whole backend.
