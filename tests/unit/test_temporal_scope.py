"""BF-02 : périmètre de chapitres du mode durable (`build_arcs`).

Le mode Temporal ne doit **jamais** ignorer silencieusement `only_chapters` ni
`chapters` : un run limité au chapitre 2 ne traduit que le chapitre 2, et un
filtre sans correspondance est refusé explicitement (jamais un run complet).
"""

from __future__ import annotations

import pytest

from factory.models.ir import Arc, Chapter, Segment, SegmentType, Work, source_hash
from factory.orchestration.temporal import build_arcs


def _work() -> Work:
    def seg(chapter: int) -> Segment:
        text = f"source {chapter}"
        return Segment(
            id=f"w1.c{chapter:04d}.p00001",
            chapter_index=chapter,
            index=0,
            source_text=text,
            source_hash=source_hash(text),
            char_count=7,
            type=SegmentType.NARRATION,
        )

    return Work(
        id="w1",
        title="T",
        chapters=[Chapter(index=i, segments=[seg(i)]) for i in (1, 2, 3)],
        arcs=[
            Arc(index=0, chapter_start=1, chapter_end=2),
            Arc(index=1, chapter_start=3, chapter_end=3),
        ],
    )


def test_build_arcs_without_scope_keeps_everything() -> None:
    arcs = build_arcs(_work(), {})
    assert [(a.arc_index, a.chapter_indices) for a in arcs] == [(0, [1, 2]), (1, [3])]


def test_build_arcs_filters_only_chapters() -> None:
    """`only_chapters=[2]` : seul le chapitre 2 reste — l'arc vidé est retiré."""
    arcs = build_arcs(_work(), {"only_chapters": [2]})
    assert [(a.arc_index, a.chapter_indices) for a in arcs] == [(0, [2])]


def test_build_arcs_filters_sample_chapters() -> None:
    """`chapters` explicite (liste de la webui) : mêmes règles que le mode local."""
    arcs = build_arcs(_work(), {"chapters": [3]})
    assert [(a.arc_index, a.chapter_indices) for a in arcs] == [(1, [3])]


def test_build_arcs_refuses_scope_without_match() -> None:
    with pytest.raises(ValueError, match="aucun chapitre demandé"):
        build_arcs(_work(), {"only_chapters": [99]})
