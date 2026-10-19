"""Découpage en arcs : 50–100 chapitres, frontières naturelles d'abord.

Une frontière naturelle est une **ouverture de volume** : le marqueur de la couche
``volume_rules`` du profil (``第N卷``, ``Partie N``…), vu par le parser et porté par
``volume_starts`` (index de chapitre → titre de volume). Ce chapitre OUVRE l'arc
suivant, nommé d'après le volume. Une frontière est ignorée (fusion) si l'arc
précédant serait trop court (< ``MERGE_THRESHOLD``). À défaut de frontière,
découpage par taille fixe (``default_size``, dans l'intervalle 50–100).
"""

from __future__ import annotations

from factory.models.ir import Arc, Chapter

MIN_ARC_SIZE = 50
MAX_ARC_SIZE = 100
MERGE_THRESHOLD = 25


def _chunk_span(start: int, end: int, size: int) -> list[tuple[int, int]]:
    """Découpe un span trop long en tranches équilibrées proches de `size`.

    MAX_ARC_SIZE est toujours tenu ; le reste de la division est réparti sur les
    premières tranches (ex. 101 chapitres @ 80 → 51 + 50, jamais 80 + 21) pour
    éviter les arcs-queues qui déforment les résumés d'arc (design 50–100).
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

    # Frontière naturelle : le span ouvert reste soumis à MAX_ARC_SIZE (écart F) —
    # un arc trop long est découpé en tranches de `default_size`.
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
        # Seule une ouverture de volume nomme l'arc (y compris l'arc 1 si
        # l'œuvre s'ouvre sur un volume) : le titre d'un chapitre ordinaire est
        # trompeur pour une tranche découpée artificiellement (bloc ARC).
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
