"""Tests de la nomenclature : candidats mécaniques par type, ordre de fréquence."""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from factory.models.bible import EntityType
from factory.prepass import nomenclature as nomenclature_mod
from factory.prepass.nomenclature import (
    MECHANICAL_CANDIDATE_VERSION,
    MECHANICAL_CANDIDATES_MAX,
    build_decisions,
    decide,
    decided_decisions,
    mechanical_candidates,
)
from factory.prepass.reduce import ResolvedEntity


def _ent(zh: str, etype: EntityType, freq: int = 1) -> ResolvedEntity:
    return ResolvedEntity(
        canonical_form=zh,
        type=etype,
        first_chapter=1,
        revealed_at_chapter=1,
        frequency=freq,
        chapters=[1],
    )


def test_character_pinyin_surname_first() -> None:
    d = decide(_ent("林黛玉", EntityType.CHARACTER))
    assert d.target_form == "Lin Daiyu"
    assert "pinyin" in d.strategie
    assert d.justification
    assert d.mechanical_form == "Lin Daiyu", "décision mécanique : la forme produite (D-N2)"
    assert d.confidence is None, "une décision mécanique ne déclare pas de confiance"


def test_place_with_generic() -> None:
    d = decide(_ent("洛阳城", EntityType.PLACE))
    assert d.target_form == "Luoyang (ville)"
    assert "générique" in d.strategie


def test_place_without_generic() -> None:
    d = decide(_ent("洛阳", EntityType.PLACE))
    assert d.target_form == "Luoyang"


def test_faction_suffix_semantic() -> None:
    d = decide(_ent("青云宗", EntityType.FACTION))
    assert d.target_form == "Secte de Qingyun"
    assert d.strategie == "sémantique stable"


def test_faction_unknown_suffix_romanized() -> None:
    d = decide(_ent("玄天", EntityType.FACTION))
    assert d.target_form == "Xuantian"


def test_technique_suffix() -> None:
    d = decide(_ent("御剑术", EntityType.TECHNIQUE))
    assert d.target_form == "Technique de Yujian"


def test_title_semantic() -> None:
    d = decide(_ent("剑圣", EntityType.TITLE))
    assert d.target_form == "Saint de l'Épée"


def test_title_romanized_fallback() -> None:
    d = decide(_ent("剑尊", EntityType.TITLE))
    assert d.target_form == "Jianzun"


def test_item_romanization() -> None:
    d = decide(_ent("玄铁剑", EntityType.ITEM))
    assert d.target_form == "Xuantiejian"


def test_ordering_by_frequency_desc() -> None:
    ents = [
        _ent("甲", EntityType.CHARACTER, freq=1),
        _ent("乙", EntityType.CHARACTER, freq=5),
        _ent("丙", EntityType.CHARACTER, freq=3),
    ]
    ents.sort(key=lambda e: (-e.frequency, e.canonical_form))
    decisions = build_decisions(ents)
    assert [d.entity.canonical_form for d in decisions] == ["乙", "丙", "甲"]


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
        assert d.target_form, f"traduction vide pour {zh}"
        assert d.justification, f"justification manquante pour {zh}"


def test_identity_nomenclature_outside_zh_is_undecided() -> None:
    """Hors règle mécanique, l'entité reste non décidée : aucune terminologie forcée."""
    d = decide(_ent("Le Châtelain", EntityType.CHARACTER), source_language="fr")
    assert d.target_form is None
    assert d.mechanical_form is None
    assert d.strategie is None
    assert decided_decisions([d]) == []


def test_identity_nomenclature_zh_default_unchanged() -> None:
    """Le défaut (source zh) conserve la romanisation pinyin (non-régression)."""
    d = decide(_ent("林黛玉", EntityType.CHARACTER), source_language="zh-s")
    assert d.target_form == "Lin Daiyu"
    assert "pinyin" in d.strategie


def test_hepburn_nomenclature_character_spaced() -> None:
    """Japonais : romanisation Hepburn mot à mot capitalisée (pykakasi)."""
    d = decide(_ent("田中太郎", EntityType.CHARACTER), source_language="ja")
    assert d.target_form == "Tanaka Tarou"
    assert d.strategie == "hepburn"
    assert "revue" in d.justification


def test_hepburn_nomenclature_non_character_nospace() -> None:
    """Japonais hors personnage : romanisation jointive (aucune table sémantique)."""
    d = decide(_ent("魔王", EntityType.FACTION), source_language="ja")
    assert d.target_form == "Maou"
    assert d.strategie == "hepburn"


def test_mechanical_candidates_character_default_first_and_variants() -> None:
    """Le candidat par défaut vient en tête ; ordre et espacement sont bornés."""
    candidates = mechanical_candidates(_ent("林黛玉", EntityType.CHARACTER), "zh-s")
    assert candidates[0] == "Lin Daiyu", "la forme mécanique par défaut est première"
    assert len(candidates) == len(set(candidates)), "liste dédupliquée"
    assert "Daiyu Lin" in candidates, "variante prénom d'abord"
    assert "LinDaiyu" in candidates, "variante sans espace"
    assert len(candidates) <= MECHANICAL_CANDIDATES_MAX


def test_mechanical_candidates_identity_profile_empty() -> None:
    """Profil identité : aucun candidat mécanique, l'entité reste non décidée."""
    assert mechanical_candidates(_ent("Le Châtelain", EntityType.CHARACTER), "fr") == []


def test_mechanical_candidates_place_has_space_variant() -> None:
    """Hors personnage : la variante syllabes espacées est fournie, jamais en tête."""
    candidates = mechanical_candidates(_ent("洛阳", EntityType.PLACE), "zh-s")
    assert candidates[0] == "Luoyang"
    assert "Luo Yang" in candidates
    assert len(candidates) == len(set(candidates))
    assert len(candidates) <= MECHANICAL_CANDIDATES_MAX


def test_mechanical_candidates_deterministic_and_capped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entity = _ent("田中太郎", EntityType.CHARACTER)
    first = mechanical_candidates(entity, "ja")
    assert first == mechanical_candidates(entity, "ja"), "génération déterministe"
    assert first[0] == "Tanaka Tarou"
    assert len(first) <= MECHANICAL_CANDIDATES_MAX
    monkeypatch.setattr(nomenclature_mod, "MECHANICAL_CANDIDATES_MAX", 2)
    assert mechanical_candidates(entity, "ja") == first[:2], "plafond dur respecté"


def test_mechanical_candidate_version_is_exposed() -> None:
    """La version du générateur entre dans la clé d'idempotence du nommage."""
    assert MECHANICAL_CANDIDATE_VERSION >= 1


async def test_identity_proposal_is_not_persisted(session: AsyncSession) -> None:
    from sqlalchemy import select

    from factory.db.orm import Entity as EntityRow
    from factory.db.orm import TermDecision as TermDecisionRow
    from factory.db.orm import Work as WorkRow
    from factory.models.ir import Work
    from factory.prepass.nomenclature import persist_decisions
    from factory.prepass.reduce import entity_id

    work = Work(id="w1", title="T", source_language="en")
    proposal = decide(_ent("Lake Rusty", EntityType.PLACE), source_language="en")
    session.add(WorkRow(id=work.id, title=work.title, source_language="en", target_language="fr"))
    await session.flush()
    session.add(
        EntityRow(
            id=entity_id(work.id, "Lake Rusty"),
            work_id=work.id,
            type="place",
            canonical_form="Lake Rusty",
        )
    )
    await session.flush()

    await persist_decisions(session, work, [proposal])

    rows = (await session.execute(select(TermDecisionRow))).scalars().all()
    assert rows == []


async def test_mechanical_decision_persists_null_confidence(session: AsyncSession) -> None:
    """N5 (migration 0020) : une décision mécanique persiste `confidence=NULL` —
    jamais routée sur la confiance (revue N3)."""
    from sqlalchemy import select

    from factory.db.orm import Entity as EntityRow
    from factory.db.orm import TermDecision as TermDecisionRow
    from factory.db.orm import Work as WorkRow
    from factory.models.ir import Work
    from factory.prepass.nomenclature import persist_decisions
    from factory.prepass.reduce import entity_id

    work = Work(id="w1", title="T", source_language="zh-s")
    decision = decide(_ent("林黛玉", EntityType.CHARACTER), source_language="zh-s")
    session.add(WorkRow(id=work.id, title=work.title, source_language="zh-s", target_language="fr"))
    await session.flush()
    session.add(
        EntityRow(
            id=entity_id(work.id, "林黛玉"),
            work_id=work.id,
            type="character",
            canonical_form="林黛玉",
        )
    )
    await session.flush()

    await persist_decisions(session, work, [decision])

    rows = (await session.execute(select(TermDecisionRow))).scalars().all()
    assert len(rows) == 1
    assert rows[0].auteur == "nomenclature"
    assert rows[0].confidence is None


# --- w002 (3) : collisions de forme cible -----------------------------------


def test_mechanical_collision_is_marked_without_leaking_in_target_form() -> None:
    """小明 et 肖明 partagent « Xiao Ming » : marquage interne, cible non annotee.

    Le marquage vit dans la `justification` (décisions / admin), jamais dans
    `target_form` : celui-ci entre tel quel dans le prompt de traduction, la QA
    et l'export.
    """
    entities = [
        _ent("小明", EntityType.CHARACTER, freq=5),
        _ent("肖明", EntityType.CHARACTER, freq=2),
    ]
    decisions = build_decisions(entities)
    by_source = {d.entity.canonical_form: d for d in decisions}
    assert by_source["小明"].target_form == "Xiao Ming"
    assert by_source["肖明"].target_form == "Xiao Ming"
    assert "collision de forme cible" in (by_source["小明"].justification or "")
    assert "collision de forme cible" in (by_source["肖明"].justification or "")
    for decision in decisions:
        assert "(" not in decision.target_form
        assert "#" not in decision.target_form


def test_collision_marks_are_order_independent() -> None:
    """Le rang dépend de la fréquence, jamais de l'ordre d'entrée."""
    winner = _ent("小明", EntityType.CHARACTER, freq=5)
    loser = _ent("肖明", EntityType.CHARACTER, freq=2)
    forward = {
        d.entity.canonical_form: d.justification for d in build_decisions([winner, loser])
    }
    backward = {
        d.entity.canonical_form: d.justification for d in build_decisions([loser, winner])
    }
    assert forward == backward
    assert "rang 1/2" in (forward["小明"] or "")
    assert "rang 2/2" in (forward["肖明"] or "")


def test_unique_target_forms_are_untouched() -> None:
    """Aucune collision : les formes mecaniques restent inchangees."""
    decisions = build_decisions(
        [_ent("林黛玉", EntityType.CHARACTER), _ent("贾宝玉", EntityType.CHARACTER)]
    )
    assert [d.target_form for d in decisions] == ["Lin Daiyu", "Jia Baoyu"]


