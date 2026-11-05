"""Tests de la matrice d'appel (C1.6) : extraction persistée, T-V, idempotence."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import AddressRule
from factory.db.persist import save_work
from factory.models.bible import EntityType
from factory.models.ir import Work
from factory.models.prepass import (
    ChapterExtraction,
    ExtractedAddress,
    ExtractedEntity,
    RegisterInfo,
)
from factory.prepass import reduce as reduce_mod
from tests.helpers import alias_batch_response, build_stub_gateway, make_transport, never_called


def _ext(
    entities: list[ExtractedEntity],
    addresses: list[ExtractedAddress],
) -> ChapterExtraction:
    return ChapterExtraction(
        entities=entities,
        address_forms=addresses,
        register_info=RegisterInfo(dominant="martial"),
        summary="Résumé.",
    )


def _char(zh: str) -> ExtractedEntity:
    return ExtractedEntity(form=zh, type=EntityType.CHARACTER, role="protagonist")


async def _resolved(session: AsyncSession, tmp_path: Path, work: Work, extractions) -> list:
    # IR persistée d'abord (comme en prod, après ingestion) : `entities` a une FK
    # stricte vers `works`.
    await save_work(session, work)
    gateway = build_stub_gateway(session, never_called(), tmp_path)
    return await reduce_mod.resolve_entities(
        gateway, session, work, extractions, prompt_version="v1", model="m"
    )


async def test_address_rules_persisted(session: AsyncSession, tmp_path: Path) -> None:
    """Extraction → matrice : couple, forme T-V, borne de départ, auteur=prepass."""
    work = Work(id="w1", title="T")
    extractions = {
        1: _ext(
            [_char("林黛玉"), _char("宝玉")],
            [
                ExtractedAddress(
                    subject="宝玉", object="林黛玉", form="vous", evidence="您"
                )
            ],
        ),
        2: _ext(
            [_char("林黛玉"), _char("宝玉")],
            [
                ExtractedAddress(
                    subject="宝玉", object="林黛玉", form="vous", evidence="您"
                )
            ],
        ),
    }
    entities = await _resolved(session, tmp_path, work, extractions)
    await reduce_mod.persist_entities(session, work, entities)
    n = await reduce_mod.persist_address_rules(session, work, extractions, entities)
    await session.commit()
    assert n == 1
    rules = (await session.execute(select(AddressRule))).scalars().all()
    assert len(rules) == 1
    rule = rules[0]
    assert rule.form == "vous"
    assert rule.from_chapter == 1
    assert rule.to_chapter is None
    assert rule.version == 1
    assert rule.auteur == "prepass"
    assert rule.entity_a == reduce_mod.entity_id("w1", "宝玉")
    assert rule.entity_b == reduce_mod.entity_id("w1", "林黛玉")


async def test_address_forms_attached_to_merged_variants(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Les formes extraites rattachent l'entité par sa variante (canonique)."""

    def handler(model: str, body: dict) -> str:
        return alias_batch_response([("黛玉", "林黛玉", True)])

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    await save_work(session, work)
    extractions = {
        1: _ext(
            [_char("林黛玉"), _char("黛玉"), _char("宝玉")],
            [ExtractedAddress(subject="宝玉", object="黛玉", form="vous", evidence="")],
        )
    }
    entities = await reduce_mod.resolve_entities(
        gateway, session, work, extractions, prompt_version="v1", model="m"
    )
    await reduce_mod.persist_entities(session, work, entities)
    await reduce_mod.persist_address_rules(session, work, extractions, entities)
    await session.commit()
    rules = (await session.execute(select(AddressRule))).scalars().all()
    assert len(rules) == 1
    assert rules[0].entity_b == reduce_mod.entity_id("w1", "林黛玉"), (
        "le surnom黛玉 rejoint l'entité fusionnée"
    )


async def test_form_change_creates_versioned_ranges(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Tu puis vous en cours d'œuvre : deux règles versionnées, plages consécutives."""
    work = Work(id="w1", title="T")
    extractions = {
        1: _ext(
            [_char("甲"), _char("乙")],
            [ExtractedAddress(subject="甲", object="乙", form="tu", evidence="你")],
        ),
        2: _ext(
            [_char("甲"), _char("乙")],
            [ExtractedAddress(subject="甲", object="乙", form="tu", evidence="你")],
        ),
        3: _ext(
            [_char("甲"), _char("乙")],
            [ExtractedAddress(subject="甲", object="乙", form="vous", evidence="您")],
        ),
    }
    entities = await _resolved(session, tmp_path, work, extractions)
    await reduce_mod.persist_entities(session, work, entities)
    n = await reduce_mod.persist_address_rules(session, work, extractions, entities)
    await session.commit()
    assert n == 2
    rules = (
        await session.execute(select(AddressRule).order_by(AddressRule.version))
    ).scalars().all()
    assert [(r.form, r.from_chapter, r.to_chapter) for r in rules] == [
        ("tu", 1, 2),
        ("vous", 3, None),
    ]


async def test_alternating_forms_keep_true_ranges(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Alternance tu/vous/tu : trois plages justes, jamais « vous » pour toujours.

    L'ancien découpage par premières apparitions attribuait [2, ∞) à `vous`.
    """
    work = Work(id="w1", title="T")
    extractions = {
        1: _ext(
            [_char("甲"), _char("乙")],
            [ExtractedAddress(subject="甲", object="乙", form="tu", evidence="")],
        ),
        2: _ext(
            [_char("甲"), _char("乙")],
            [ExtractedAddress(subject="甲", object="乙", form="vous", evidence="")],
        ),
        3: _ext(
            [_char("甲"), _char("乙")],
            [ExtractedAddress(subject="甲", object="乙", form="tu", evidence="")],
        ),
    }
    entities = await _resolved(session, tmp_path, work, extractions)
    await reduce_mod.persist_entities(session, work, entities)
    await reduce_mod.persist_address_rules(session, work, extractions, entities)
    await session.commit()
    rules = (
        await session.execute(select(AddressRule).order_by(AddressRule.version))
    ).scalars().all()
    assert [(r.form, r.from_chapter, r.to_chapter) for r in rules] == [
        ("tu", 1, 1),
        ("vous", 2, 2),
        ("tu", 3, None),
    ]


async def test_same_chapter_forms_last_entry_wins(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Deux formes au même chapitre : la dernière entrée de l'extraction gagne
    (jamais de plage inversée `to = from - 1`)."""
    work = Work(id="w1", title="T")
    extractions = {
        1: _ext(
            [_char("甲"), _char("乙")],
            [
                ExtractedAddress(subject="甲", object="乙", form="vous", evidence=""),
                ExtractedAddress(subject="甲", object="乙", form="tu", evidence=""),
            ],
        ),
    }
    entities = await _resolved(session, tmp_path, work, extractions)
    await reduce_mod.persist_entities(session, work, entities)
    await reduce_mod.persist_address_rules(session, work, extractions, entities)
    await session.commit()
    rules = (
        await session.execute(select(AddressRule).order_by(AddressRule.version))
    ).scalars().all()
    assert [(r.form, r.from_chapter, r.to_chapter) for r in rules] == [("tu", 1, None)]


async def test_address_matrix_rewritten_on_change(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Une matrice changée remplace les lignes `prepass` du couple (projection
    dérivée) — une re-extraction enrichie ne perd pas les nouvelles plages."""
    work = Work(id="w1", title="T")
    ext1 = {
        1: _ext(
            [_char("甲"), _char("乙")],
            [ExtractedAddress(subject="甲", object="乙", form="tu", evidence="")],
        ),
    }
    entities = await _resolved(session, tmp_path, work, ext1)
    await reduce_mod.persist_entities(session, work, entities)
    await reduce_mod.persist_address_rules(session, work, ext1, entities)

    ext2 = {
        1: ext1[1],
        2: _ext(
            [_char("甲"), _char("乙")],
            [ExtractedAddress(subject="甲", object="乙", form="vous", evidence="")],
        ),
    }
    n = await reduce_mod.persist_address_rules(session, work, ext2, entities)
    await session.commit()
    assert n == 2
    rules = (
        await session.execute(select(AddressRule).order_by(AddressRule.version))
    ).scalars().all()
    assert [(r.form, r.from_chapter, r.to_chapter) for r in rules] == [
        ("tu", 1, 1),
        ("vous", 2, None),
    ]


async def test_address_rules_idempotent(session: AsyncSession, tmp_path: Path) -> None:
    """Un couple déjà présent n'est pas réécrit (re-persistance sans doublon)."""
    work = Work(id="w1", title="T")
    extractions = {
        1: _ext(
            [_char("甲"), _char("乙")],
            [ExtractedAddress(subject="甲", object="乙", form="tu", evidence="")],
        )
    }
    entities = await _resolved(session, tmp_path, work, extractions)
    await reduce_mod.persist_entities(session, work, entities)
    await reduce_mod.persist_address_rules(session, work, extractions, entities)
    n2 = await reduce_mod.persist_address_rules(session, work, extractions, entities)
    await session.commit()
    assert n2 == 0
    rules = (await session.execute(select(AddressRule))).scalars().all()
    assert len(rules) == 1


async def test_unknown_forms_skipped(session: AsyncSession, tmp_path: Path) -> None:
    """Un couple dont une forme ne rattachent à aucune entité est ignoré."""
    work = Work(id="w1", title="T")
    extractions = {
        1: _ext(
            [_char("甲")],
            [ExtractedAddress(subject="甲", object="丙", form="tu", evidence="")],
        )
    }
    entities = await _resolved(session, tmp_path, work, extractions)
    await reduce_mod.persist_entities(session, work, entities)
    n = await reduce_mod.persist_address_rules(session, work, extractions, entities)
    await session.commit()
    assert n == 0
    assert (await session.execute(select(AddressRule))).scalars().all() == []


async def test_same_entity_pair_skipped(session: AsyncSession, tmp_path: Path) -> None:
    """Un couple reflexif (a → a) n'a pas de règle d'appel."""
    work = Work(id="w1", title="T")
    extractions = {
        1: _ext(
            [_char("甲")],
            [ExtractedAddress(subject="甲", object="甲", form="tu", evidence="")],
        )
    }
    entities = await _resolved(session, tmp_path, work, extractions)
    await reduce_mod.persist_entities(session, work, entities)
    n = await reduce_mod.persist_address_rules(session, work, extractions, entities)
    await session.commit()
    assert n == 0


async def test_extracted_rules_activate_tu_vous_check(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Les règles extraites rendent le check tu/vous de l'audit actif (écart B4)."""
    from factory.audit.arc_audit import check_tu_vous
    from factory.context.alias_index import AliasIndex
    from factory.db.orm import Work as WorkRow
    from factory.db.persist import load_bible
    from factory.models.ir import Segment, SegmentType

    session.add(WorkRow(id="w1", title="T", source_language="zh-s", target_language="fr"))
    await session.flush()
    work = Work(id="w1", title="T")
    extractions = {
        1: _ext(
            [_char("甲"), _char("乙")],
            [ExtractedAddress(subject="甲", object="乙", form="tu", evidence="你")],
        )
    }
    entities = await _resolved(session, tmp_path, work, extractions)
    await reduce_mod.persist_entities(session, work, entities)
    await reduce_mod.persist_address_rules(session, work, extractions, entities)
    await session.commit()

    bible = await load_bible(session, work.id)
    assert bible is not None and bible.address_rules, "matrice chargée depuis la base"
    index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
    segment = Segment(
        id="s1",
        chapter_index=1,
        index=0,
        source_text="甲对乙说。",
        source_hash="h",
        char_count=5,
        type=SegmentType.DIALOGUE,
    )
    findings = check_tu_vous(
        [segment], {"s1": "甲 dit à 乙 : vous partez."}, bible, index, "fr"
    )
    assert len(findings) == 1 and findings[0].kind == "tu_vous", (
        "règle « tu » extraite, traduction vouvoyante : signalement"
    )
