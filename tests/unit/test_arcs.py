"""Tests du découpage en arcs : frontières naturelles, taille fixe, bornes."""

import pytest

from factory.ingestion.arcs import split_arcs
from factory.models.ir import Chapter


def _chapters(n: int, titles: list[str | None] | None = None) -> list[Chapter]:
    return [
        Chapter(index=i, title=titles[i - 1] if titles else None) for i in range(1, n + 1)
    ]


def test_no_volumes_fixed_size() -> None:
    arcs = split_arcs(_chapters(200), default_size=80)
    assert [a.chapter_start for a in arcs] == [1, 81, 161]
    assert arcs[-1].chapter_end == 200
    for a in arcs[:-1]:
        size = a.chapter_end - a.chapter_start + 1
        assert 50 <= size <= 100
    # Le dernier arc peut être plus court (fin d'œuvre).
    assert arcs[-1].chapter_end - arcs[-1].chapter_start + 1 <= 100


def test_volume_boundaries() -> None:
    titles = [None] * 200
    titles[49] = "第一卷 风起"  # chapitre 50 ouvre l'arc 2
    titles[149] = "第二卷 云涌"  # chapitre 150 ouvre l'arc 3
    arcs = split_arcs(_chapters(200, titles))
    assert [a.chapter_start for a in arcs] == [1, 50, 150]
    assert [a.chapter_end for a in arcs] == [49, 149, 200]
    assert arcs[1].name == "第一卷 风起"
    assert arcs[2].name == "第二卷 云涌"


def test_small_volume_merged() -> None:
    # Volume au chapitre 20 : arc de 19 chapitres < 50 → fusionné.
    titles = [None] * 100
    titles[19] = "第一卷 短"
    arcs = split_arcs(_chapters(100, titles))
    assert [a.chapter_start for a in arcs] == [1]
    assert arcs[0].chapter_end == 100


def test_empty() -> None:
    assert split_arcs([]) == []


def test_size_bounds_enforced() -> None:
    with pytest.raises(ValueError):
        split_arcs(_chapters(60), default_size=10)


def test_no_volume_for_non_zh_language() -> None:
    # Les titres "Volume 1" ne sont pas des frontières pour le profil en (pas de volume_pattern).
    titles = [None] * 200
    titles[49] = "Volume 1 Wind"
    titles[149] = "Volume 2 Clouds"
    arcs = split_arcs(_chapters(200, titles), language="en")
    # Découpage par taille fixe uniquement (pas de frontières naturelles pour en).
    assert [a.chapter_start for a in arcs] == [1, 81, 161]


def test_max_arc_size_enforced_with_natural_boundaries() -> None:
    """Un arc ouvert par une frontière naturelle dépasse MAX_ARC_SIZE → découpé.

    Écart F : `MAX_ARC_SIZE=100` n'était pas appliqué aux arcs à frontières
    naturelles — un volume de 250 chapitres donnait un arc de 250.
    """
    titles = [None] * 300
    titles[249] = "第一卷 长卷"  # chapitre 250 ouvre un volume de 51 chapitres
    arcs = split_arcs(_chapters(300, titles), default_size=80)
    for a in arcs:
        assert a.chapter_end - a.chapter_start + 1 <= 100, f"arc {a.index} trop long"
    # Couverture continue et disjointe de [1, 300].
    assert arcs[0].chapter_start == 1
    assert arcs[-1].chapter_end == 300
    for prev, cur in zip(arcs, arcs[1:], strict=False):
        assert cur.chapter_start == prev.chapter_end + 1


def test_long_first_span_chunked() -> None:
    """Le premier span (avant toute frontière) est lui aussi borné à MAX_ARC_SIZE."""
    titles = [None] * 260
    titles[259] = "第一卷 貌似 tard"  # frontière au tout dernier chapitre : span 1-259
    arcs = split_arcs(_chapters(260, titles), default_size=80)
    for a in arcs:
        assert a.chapter_end - a.chapter_start + 1 <= 100


def test_chunk_span_balances_remainder() -> None:
    """Répartition équilibrée du reste : 101 @ 80 → 51 + 50, jamais 80 + 21."""
    from factory.ingestion.arcs import _chunk_span

    assert _chunk_span(1, 101, 80) == [(1, 51), (52, 101)]
    assert _chunk_span(1, 150, 50) == [(1, 50), (51, 100), (101, 150)]
    # MAX_ARC_SIZE toujours tenu.
    for start, end in _chunk_span(1, 250, 80):
        assert 1 <= end - start + 1 <= 100


def test_split_arcs_names_only_from_volume_boundaries() -> None:
    """Une tranche découpée artificiellement n'est pas nommée d'après un titre de
    chapitre ordinaire (trompeur dans le bloc ARC et les résumés)."""
    titles = [f"Chapitre {i} — passage" for i in range(1, 301)]
    titles[249] = "第一卷 长卷"  # frontière naturelle au chapitre 250
    arcs = split_arcs(_chapters(300, titles), default_size=80)
    by_start = {a.chapter_start: a for a in arcs}
    assert by_start[250].name == "第一卷 长卷"
    for a in arcs:
        if a.name is not None:
            assert "卷" in (a.name or ""), f"arc {a.index} nommé hors frontière naturelle"
