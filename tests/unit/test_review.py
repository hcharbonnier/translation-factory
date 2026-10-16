"""Tests de la revue croisée : détection de collisions (fonction pure)."""

from __future__ import annotations

from factory.models.bible import EntityType
from factory.prepass.nomenclature import NomenclatureDecision
from factory.prepass.reduce import ResolvedEntity
from factory.prepass.review import detect_collisions


def _dec(zh: str, fr: str) -> NomenclatureDecision:
    ent = ResolvedEntity(
        canonical_form=zh,
        type=EntityType.CHARACTER,
        first_chapter=1,
        revealed_at_chapter=1,
        frequency=1,
        chapters=[1],
    )
    return NomenclatureDecision(entity=ent, target_form=fr, strategie="s", justification="j")


def test_no_collision() -> None:
    decisions = [_dec("甲", "Jia"), _dec("乙", "Yi")]
    assert detect_collisions("w1", decisions) == []


def test_collision_detected() -> None:
    decisions = [_dec("甲", "Jia"), _dec("乙", "Jia")]
    collisions = detect_collisions("w1", decisions)
    assert len(collisions) == 1
    assert collisions[0].target_form == "Jia"
    assert len(collisions[0].entity_ids) == 2


def test_collision_sorted_by_fr() -> None:
    decisions = [
        _dec("甲", "B"),
        _dec("乙", "B"),
        _dec("丙", "A"),
        _dec("丁", "A"),
    ]
    collisions = detect_collisions("w1", decisions)
    assert [c.target_form for c in collisions] == ["A", "B"]
