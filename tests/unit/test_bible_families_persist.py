"""Familles de bible (W6) : vue courante (dedup/supersede) et préservation humaine."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.context import assembler
from factory.db import persist
from factory.db.orm import Alias as AliasRow
from factory.db.orm import CharacterFact as CharacterFactRow
from factory.db.orm import Entity as EntityRow
from factory.db.orm import TermDecision as TermDecisionRow
from factory.db.orm import Work as WorkRow
from factory.models.bible import AddressRule, Bible, Entity, EntityType
from factory.models.ir import Work
from factory.models.prepass import ChapterExtraction, ExtractedEntity, RegisterInfo
from factory.prepass import reduce as reduce_mod
from tests.helpers import build_stub_gateway, never_called


async def _seed_work(session: AsyncSession) -> None:
    session.add(WorkRow(id="w1", title="T", source_language="zh-s", target_language="fr"))
    await session.flush()


async def test_load_bible_alias_dedup_latest_version(session: AsyncSession) -> None:
    """Une forme alias : la dernière version gagne (égalité → `human`, puis id)."""
    await _seed_work(session)
    session.add(EntityRow(id="e1", work_id="w1", type="character", canonical_form="林黛玉"))
    session.add(AliasRow(entity_id="e1", alias_form="黛玉", from_chapter=1, version=1))
    session.add(
        AliasRow(
            entity_id="e1", alias_form="黛玉", from_chapter=2, to_chapter=5, version=2, auteur="human"
        )
    )
    session.add(AliasRow(entity_id="e1", alias_form="林妹妹", version=1))
    await session.flush()

    bible = await persist.load_bible(session, "w1")
    assert bible is not None
    by_form = {a.alias_form: a for a in bible.aliases}
    assert set(by_form) == {"黛玉", "林妹妹"}
    assert by_form["黛玉"].version == 2
    assert by_form["黛玉"].from_chapter == 2
    assert by_form["黛玉"].to_chapter == 5
    assert by_form["黛玉"].auteur == "human"


async def test_load_bible_alias_human_wins_version_tie(session: AsyncSession) -> None:
    await _seed_work(session)
    session.add(EntityRow(id="e1", work_id="w1", type="character", canonical_form="林黛玉"))
    session.add(AliasRow(entity_id="e1", alias_form="黛玉", version=1, auteur="human"))
    session.add(AliasRow(entity_id="e1", alias_form="黛玉", version=1, auteur="prepass"))
    await session.flush()

    bible = await persist.load_bible(session, "w1")
    assert bible is not None
    assert [a.auteur for a in bible.aliases] == ["human"]


async def test_load_bible_facts_supersede(session: AsyncSession) -> None:
    """Un fait remplacé sort de la vue ; les deux lignes restent (append-only)."""
    await _seed_work(session)
    session.add(EntityRow(id="e1", work_id="w1", type="character", canonical_form="林黛玉"))
    await session.flush()
    first = CharacterFactRow(
        entity_id="e1", fact="fait initial", revealed_at_chapter=1, version=1
    )
    session.add(first)
    await session.flush()
    session.add(
        CharacterFactRow(
            entity_id="e1",
            fact="fait corrigé",
            revealed_at_chapter=1,
            version=2,
            auteur="human",
            supersedes_id=first.id,
        )
    )
    await session.flush()

    bible = await persist.load_bible(session, "w1")
    assert bible is not None
    assert [f.fact for f in bible.facts] == ["fait corrigé"]
    rows = (await session.execute(select(CharacterFactRow))).scalars().all()
    assert len(rows) == 2


async def test_address_rules_human_override_wins_for_chapter() -> None:
    """Chevauchement d'une édition : la ligne `human` prévaut sur la projection."""
    bible = Bible(
        work_id="w1",
        version=2,
        entities=[
            Entity(id="e1", work_id="w1", type=EntityType.CHARACTER, canonical_form="A"),
            Entity(id="e2", work_id="w1", type=EntityType.CHARACTER, canonical_form="B"),
        ],
        address_rules=[
            AddressRule(
                entity_a="e1", entity_b="e2", form="tu", from_chapter=1, version=1, auteur="prepass"
            ),
            AddressRule(
                entity_a="e1",
                entity_b="e2",
                form="vous",
                from_chapter=1,
                version=2,
                auteur="human",
            ),
        ],
    )
    rules = assembler._address_rules_a_date(bible, {"e1", "e2"}, 3)  # noqa: SLF001
    assert [(r.form, r.version) for r in rules] == [("vous", 2)]

    # Pas de chevauchement (plages disjointes) : les deux restent visibles.
    disjoint = Bible(
        work_id="w1",
        version=2,
        entities=bible.entities,
        address_rules=[
            AddressRule(
                entity_a="e1", entity_b="e2", form="tu", from_chapter=1, to_chapter=5, version=1
            ),
            AddressRule(
                entity_a="e1", entity_b="e2", form="vous", from_chapter=6, to_chapter=10, version=2
            ),
        ],
    )
    early = assembler._address_rules_a_date(disjoint, {"e1", "e2"}, 3)  # noqa: SLF001
    late = assembler._address_rules_a_date(disjoint, {"e1", "e2"}, 8)  # noqa: SLF001
    assert [r.form for r in early] == ["tu"]
    assert [r.form for r in late] == ["vous"]


async def test_persist_entities_keeps_human_aliases(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Re-dérivation du pré-passe : les alias édités (`human`) survivent."""
    work = Work(id="w1", title="T")
    eid = reduce_mod.entity_id("w1", "林黛玉")
    await _seed_work(session)
    session.add(EntityRow(id=eid, work_id="w1", type="character", canonical_form="林黛玉"))
    session.add(
        AliasRow(entity_id=eid, alias_form="黛玉", from_chapter=2, version=1, auteur="human")
    )
    session.add(AliasRow(entity_id=eid, alias_form="林黛玉", version=1, auteur="prepass"))
    await session.flush()

    gateway = build_stub_gateway(session, never_called(), tmp_path)
    extraction = {
        1: ChapterExtraction(
            entities=[
                ExtractedEntity(form="林黛玉", type=EntityType.CHARACTER, role="protagonist")
            ],
            address_forms=[],
            register_info=RegisterInfo(dominant="martial"),
            summary="Résumé.",
        )
    }
    entities = await reduce_mod.resolve_entities(
        gateway, session, work, extraction, prompt_version="v1", model="m"
    )
    await reduce_mod.persist_entities(session, work, entities)
    await session.flush()

    rows = (
        (await session.execute(select(AliasRow).where(AliasRow.entity_id == eid)))
        .scalars()
        .all()
    )
    by_form = {r.alias_form: r for r in rows}
    assert by_form["黛玉"].auteur == "human"
    assert by_form["黛玉"].from_chapter == 2


async def test_load_bible_exposes_decision_confidence(session: AsyncSession) -> None:
    """N5 (migration 0020) : la confiance déclarée du namer voyage en colonne —
    `load_bible` et `load_bible_terms` l'exposent, `None` quand elle n'est pas
    déclarée (mécanique, humaine, legacy)."""
    await _seed_work(session)
    session.add(EntityRow(id="e1", work_id="w1", type="character", canonical_form="Gareth"))
    session.add(EntityRow(id="e2", work_id="w1", type="place", canonical_form="Belmont"))
    session.add(
        TermDecisionRow(
            entity_id="e1",
            target_form="Gareth",
            strategie="namer : keep",
            justification="Usage établi.",
            version=1,
            auteur="namer",
            confidence=0.85,
        )
    )
    session.add(
        TermDecisionRow(
            entity_id="e2",
            target_form="Belmont",
            strategie="pinyin",
            justification="Romanisation.",
            version=1,
            auteur="nomenclature",
        )
    )
    await session.flush()

    bible = await persist.load_bible(session, "w1")
    assert bible is not None
    by_entity = {d.entity_id: d.confidence for d in bible.decisions}
    assert by_entity == {"e1": 0.85, "e2": None}

    terms = await persist.load_bible_terms(session, "w1")
    assert terms is not None
    by_entity_terms = {d.entity_id: d.confidence for d in terms.decisions}
    assert by_entity_terms == {"e1": 0.85, "e2": None}
