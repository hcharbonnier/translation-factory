"""Arc splitting: 50-100 chapters, natural boundaries first.

A natural boundary is a **volume opening**: the marker of the profile's
``volume_rules`` layer (e.g. ``Part N``...), seen by the parser and carried by
``volume_starts`` (chapter index -> volume title). This chapter OPENS the
next arc, named after the volume. A boundary is ignored (merged) if the
preceding arc would be too short (< ``MERGE_THRESHOLD``). Failing a boundary,
fixed-size splitting (``default_size``, within the 50-100 range).
"""

from __future__ import annotations

from factory.models.ir import Arc, Chapter

MIN_ARC_SIZE = 50
MAX_ARC_SIZE = 100
MERGE_THRESHOLD = 25


def _chunk_span(start: int, end: int, size: int) -> list[tuple[int, int]]:
    """Split an overly long span into balanced chunks close to `size`.

    MAX_ARC_SIZE is always held; the remainder of the division is spread over the
    first chunks (e.g. 101 chapters @ 80 -> 51 + 50, never 80 + 21) to
    avoid tail arcs that distort arc summaries (50-100 design).
    """
    length = end - start + 1
    n_chunks = max(1, -(-length // MAX_ARC_SIZE), int(length / size + 0.5))
    base, rem = divmod(length, n_chunks)
    spans: list[tuple[int, int]] = []
    cursor = start
    for i in range(n_chunks):
        chunk_len = base + (1 if i < rem else 0)
        spans.append((cursor, cursor + chunk_len - 1))
        cursor += chunk_len
    return spans


def split_arcs(
    chapters: list[Chapter],
    default_size: int = 80,
    volume_starts: dict[int, str | None] | None = None,
) -> list[Arc]:
    if not chapters:
        return []
    if not MIN_ARC_SIZE <= default_size <= MAX_ARC_SIZE:
        raise ValueError(f"default_size doit être dans [{MIN_ARC_SIZE}, {MAX_ARC_SIZE}]")

    starts = volume_starts or {}
    boundaries = [c.index for c in chapters[1:] if c.index in starts]

    raw_spans: list[tuple[int, int]] = []
    start = chapters[0].index
    if boundaries:
        for b in boundaries:
            if b - start >= MERGE_THRESHOLD:
                raw_spans.append((start, b - 1))
                start = b
        raw_spans.append((start, chapters[-1].index))
    else:
        while start <= chapters[-1].index:
            end = min(start + default_size - 1, chapters[-1].index)
            raw_spans.append((start, end))
            start = end + 1

    # Natural boundary: the open span remains subject to MAX_ARC_SIZE (gap F) -
    # an overly long arc is split into chunks of `default_size`.
    spans: list[tuple[int, int]] = []
    for span_start, span_end in raw_spans:
        if span_end - span_start + 1 <= MAX_ARC_SIZE:
            spans.append((span_start, span_end))
        else:
            spans.extend(_chunk_span(span_start, span_end, default_size))

    arcs: list[Arc] = []
    for arc_index, (span_start, span_end) in enumerate(spans, start=1):
        name = None
        opening = next((c for c in chapters if c.index == span_start), None)
        # Only a volume opening names the arc (including arc 1 if
        # the work opens on a volume): the title of an ordinary chapter is
        # misleading for an artificially split chunk (ARC block).
        if opening is not None and opening.index in starts:
            name = starts.get(opening.index) or None
        arcs.append(
            Arc(
                index=arc_index,
                name=name,
                chapter_start=span_start,
                chapter_end=span_end,
            )
        )
    return arcs
