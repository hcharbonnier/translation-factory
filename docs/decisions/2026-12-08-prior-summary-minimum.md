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
- `truncate_head` gains a keyword-only `min_chars` (default `0`, unchanged
  behavior for every existing caller). After sentence realignment, if the kept
  text is shorter than `min_chars`, it falls back to a hard tail of exactly
  `min_chars` characters. The floor is clamped to `limit` and only applies when
  a truncation actually happens.
- The shared loop now uses a per-component floor: 200 characters for the work
  summary (unchanged), `PRIOR_MIN_CHARS` for the prior-work summary. The
  initial prior clip also passes `min_chars=PRIOR_MIN_CHARS`, so the minimum
  holds even before budget pressure.
- Degradation order stays explicit and unchanged for the other components:
  peripheral core first, then the work summary, then the prior-work summary.
  The style guide is never degraded (existing D-8 invariant). The reservation
  is bounded: the prior summary is still capped at `PRIOR_SUMMARY_CHARS`
  (2000), so the total prefix cannot grow without bound.

## Trade-off

Under a saturated prefix, up to 1000 characters (roughly 500 estimated tokens)
are reserved for the series anchor, and the work summary plus the peripheral
core absorb the reduction first. If the style guide alone already exceeds the
budget, the prefix can remain above `PREFIX_BUDGET_TOKENS` by at most the
reservation. This is accepted: a usable series anchor is worth more than a
peripheral core line or a work-summary tail, and the overrun stays bounded.

## Invalidation scope

`context_hash` and `scene_hash` digest the retained prior-summary text. Works
**without** a prior summary are byte-identical: no prior block, no prior key,
same hashes. Prequels have no prior summary and are unaffected. Series works
whose prior summary is longer than the new minimum and whose prefix is
saturated get a new `context_hash` and `scene_hash`, so their windows are
re-translated on the next run. This is the intended, documented re-invalidation
scope: series only.

## Rollback

Revert the floor and the reservation: remove `PRIOR_MIN_CHARS`, pass no
`min_chars` in `_build_prefix_parts`, and restore `max(200, ...)` for both
summaries. `truncate_head`'s `min_chars` parameter is backward compatible and
can stay inert (default `0`). No migration, no stored data change.

## Verification

- `tests/unit/test_prefix_budget.py`: realistic 729, 1500 and 3047 character
  prior summaries under a saturated prefix keep at least the minimum (or their
  full text when shorter); the work summary cedes first; both degradation notes
  are present in order; the total prefix stays within `PREFIX_BUDGET_TOKENS`;
  the old 104 to 183 collapse is reproduced and shown not to occur;
  `truncate_head` falls back to a hard tail and clamps the floor to `limit`.
- `tests/unit/test_series_inheritance.py`: non-series hashes are pinned and
  unchanged; a prequel without a prior summary keeps the same hashes.
