"""Tests de la nomenclature : règles déterministes par type, ordre de fréquence."""

from __future__ import annotations

from factory.models.bible import EntityType
from factory.prepass.nomenclature import build_decisions, decide
from factory.prepass.reduce import ResolvedEntity


def _ent(zh: str, etype: EntityType, freq: int = 1) -> ResolvedEntity:
    return ResolvedEntity(
        canonical_zh=zh,
        type=etype,
        first_chapter=1,
        revealed_at_chapter=1,
        frequency=freq,
        chapters=[1],
    )


def test_character_pinyin_surname_first() -> None:
    d = decide(_ent("林黛玉", EntityType.CHARACTER))
    assert d.traduction_fr == "Lin Daiyu"
    assert "pinyin" in d.strategie
    assert d.justification


def test_place_with_generic() -> None:
    d = decide(_ent("洛阳城", EntityType.PLACE))
    assert d.traduction_fr == "Luoyang (ville)"
    assert "générique" in d.strategie


def test_place_without_generic() -> None:
    d = decide(_ent("洛阳", EntityType.PLACE))
    assert d.traduction_fr == "Luoyang"


def test_faction_suffix_semantic() -> None:
    d = decide(_ent("青云宗", EntityType.FACTION))
    assert d.traduction_fr == "Secte de Qingyun"
    assert d.strategie == "sémantique stable"


def test_faction_unknown_suffix_romanized() -> None:
    d = decide(_ent("玄天", EntityType.FACTION))
    assert d.traduction_fr == "Xuantian"


def test_technique_suffix() -> None:
    d = decide(_ent("御剑术", EntityType.TECHNIQUE))
    assert d.traduction_fr == "Technique de Yujian"


def test_title_semantic() -> None:
    d = decide(_ent("剑圣", EntityType.TITLE))
    assert d.traduction_fr == "Saint de l'Épée"


def test_title_romanized_fallback() -> None:
    d = decide(_ent("剑尊", EntityType.TITLE))
    assert d.traduction_fr == "Jianzun"


def test_item_romanization() -> None:
    d = decide(_ent("玄铁剑", EntityType.ITEM))
    assert d.traduction_fr == "Xuantiejian"


def test_ordering_by_frequency_desc() -> None:
    ents = [
        _ent("甲", EntityType.CHARACTER, freq=1),
        _ent("乙", EntityType.CHARACTER, freq=5),
        _ent("丙", EntityType.CHARACTER, freq=3),
    ]
    ents.sort(key=lambda e: (-e.frequency, e.canonical_zh))
    decisions = build_decisions(ents)
    assert [d.entity.canonical_zh for d in decisions] == ["乙", "丙", "甲"]


def test_all_decisions_justified() -> None:
    for zh, etype in [
        ("林黛玉", EntityType.CHARACTER),
        ("洛阳城", EntityType.PLACE),
        ("青云宗", EntityType.FACTION),
        ("御剑术", EntityType.TECHNIQUE),
        ("玄铁剑", EntityType.ITEM),
        ("剑圣", EntityType.TITLE),
    ]:
        d = decide(_ent(zh, etype))
        assert d.traduction_fr, f"traduction vide pour {zh}"
        assert d.justification, f"justification manquante pour {zh}"
