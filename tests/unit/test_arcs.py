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
