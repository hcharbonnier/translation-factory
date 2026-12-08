# Decision: usable minimum for the series prior-work summary

Date: 2026-12-08
Status: ADOPT
Scope: `src/factory/context/assembler.py`, `src/factory/languages.py`
(`truncate_head`).

## Defect

For a series work (`sequel` / `same_universe`), the prior-work summary is a
first-class part of the stable prefix. When the prefix is saturated, the shared
degradation loop shrank that summary down to `max(200, ...)` characters, and
`truncate_head` then recalibrated the cut on the next sentence boundary. On
realistic summaries of 729 to 3047 characters this left only 104 to 183 visible
characters. The prior-work anchor was effectively lost while the style guide
and the work summary kept their budget. This is a recorded weakness, not the
intended degradation order.

## Root cause

- `src/factory/context/assembler.py`, `_build_prefix_parts`: the shared summary
  shrink loop (pre-fix lines 889-909) applied the same `max(200, ...)` floor to
  both the work summary and the prior-work summary.
- `src/factory/languages.py`, `truncate_head` (pre-fix lines 2513-2524): after
  cutting the last `limit` characters, it realigned the head to the first
  sentence end. That realignment can drop far below `limit`, so even a 200
  character window produced 104 to 183 visible characters.

## Chosen values and fix

- New `PRIOR_MIN_CHARS = 1000` (module constant in `assembler.py`). It is a
  usable minimum for an existing prior-work summary, not a target: a summary
  shorter than 1000 characters is kept whole.
- New `WORK_MIN_CHARS = 200` names the historical work-summary floor. The work
  summary still degrades first, to that loop floor, and its own cut may still
  realign below it exactly as before (no `min_chars` is imposed on the work
  summary), so non-series output is unchanged.
- `truncate_head` gains a keyword-only `min_chars` (default `0`, unchanged
  behavior for every existing caller). After sentence realignment, if the kept
  text is shorter than `min_chars`, it falls back to a hard tail of exactly
  `min_chars` characters. The floor is clamped to `limit` and only applies when
  a truncation actually happens.
- The shared loop now uses a per-component floor: `WORK_MIN_CHARS` for the work
  summary (unchanged), `PRIOR_MIN_CHARS` for the prior-work summary. The
  initial prior clip also passes `min_chars=PRIOR_MIN_CHARS`, so the minimum
  holds even before budget pressure.
- Degradation order is exactly: style (never) -> peripheral core -> work
  summary -> prior-work summary. The style guide is never degraded (existing
  D-8 invariant). The reservation is bounded: the prior summary is still capped
  at `PRIOR_SUMMARY_CHARS` (2000), so the total prefix cannot grow without
  bound.

## Trade-off and worst case

Under a saturated prefix, up to 1000 characters (roughly 500 estimated tokens)
are reserved for the series anchor, and the work summary plus the peripheral
core absorb the reduction first. The loop strictly shrinks each summary and
stops at its floor, so it cannot oscillate or loop forever.

If the style guide alone plus the floors still exceeds the budget, the prefix
stays above `PREFIX_BUDGET_TOKENS`. The worst case is:

```
tokens(prefix) <= tokens(style block)
                + tokens(prior block at PRIOR_MIN_CHARS)
                + tokens(work block at WORK_MIN_CHARS)
                + headers, notes, measurement and time blocks
```

Only the style block is data-driven; every other term is a fixed bound (the
floor blocks are rendered at fixed character lengths). The overage above
`PREFIX_BUDGET_TOKENS` is therefore bounded, and relative to the pre-fix code
the reservation adds at most `PRIOR_MIN_CHARS` characters. A usable series
anchor is worth more than a peripheral core line or a work-summary tail.

## Invalidation scope

`context_hash` and `scene_hash` digest the retained prior-summary text. Works
**without** a prior summary are byte-identical: no prior block, no prior key,
same hashes. Prequels have no prior summary and are unaffected. Series works
whose retained prior-summary text changes (a short summary that was previously
collapsed, or a long summary under saturation) get a new `context_hash` and
`scene_hash`, so their windows are re-translated on the next run. Series works
whose retained prior text is unchanged keep their hashes. This is the intended,
documented re-invalidation scope: series only.

## Rollback

Revert the floor and the reservation: remove `PRIOR_MIN_CHARS` (and
`WORK_MIN_CHARS` if the constant is not kept), pass no `min_chars` in
`_build_prefix_parts`, and restore the shared `max(200, ...)` floor for both
summaries. `truncate_head`'s `min_chars` parameter is backward compatible and
can stay inert (default `0`). No migration, no stored data change.

## Verification

- `tests/unit/test_prefix_budget.py`: realistic 729, 1500 and 3047 character
  prior summaries under a saturated prefix keep at least the minimum (or their
  full text when shorter); the work summary cedes first and reaches
  `WORK_MIN_CHARS`; the degradation notes are ordered core < work < prior; the
  total prefix stays within `PREFIX_BUDGET_TOKENS` when feasible; the
  over-saturated case proves the documented bounded overage; the old 104 to 183
  collapse is reproduced by emulating the pre-fix loop (limit reaches 200,
  output is 165 characters) and shown not to occur; `truncate_head` default is
  byte-identical to `min_chars=0`, falls back to a hard tail, never exceeds
  `limit`, never drops below the floor, and clamps the floor to `limit`.
- `tests/unit/test_series_inheritance.py`: non-series hashes are pinned and
  unchanged; the hashes are proven independent of `PRIOR_MIN_CHARS` by
  monkeypatching the constant to 0 and 10000; a prequel without a prior summary
  keeps the same hashes.
