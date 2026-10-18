"""Tests de la phase reduce : résolution d'entités, fréquences, 1re apparition."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from factory.models.bible import EntityType
from factory.models.ir import Work
from factory.models.prepass import (
    ChapterExtraction,
    ExtractedEntity,
    ExtractedFact,
    RegisterInfo,
)
from factory.prepass import reduce as reduce_mod
from tests.helpers import build_stub_gateway, make_transport, never_called


def _ext(entities: list[ExtractedEntity], summary: str = "Résumé.") -> ChapterExtraction:
    return ChapterExtraction(
        entities=entities,
        register_info=RegisterInfo(dominant="martial"),
        summary=summary,
    )


def _char(zh: str) -> ExtractedEntity:
    return ExtractedEntity(form=zh, type=EntityType.CHARACTER, role="protagonist")


def test_group_by_form() -> None:
    mentions = reduce_mod._collect_mentions(
        {
            1: _ext([_char("林黛玉")]),
            2: _ext([_char("林黛玉")]),
        }
    )
    groups = reduce_mod.group_by_form(mentions)
    assert list(groups) == ["林黛玉"]
    assert len(groups["林黛玉"]) == 2


def test_is_ambiguous_on_type_conflict() -> None:
    group = [
        reduce_mod._Mention(form="X", type=EntityType.CHARACTER, chapter=1, role="protagonist"),
        reduce_mod._Mention(form="X", type=EntityType.PLACE, chapter=2, role="mention"),
    ]
    assert reduce_mod.is_ambiguous(group)


def test_entity_id_stable_and_bounded() -> None:
    a = reduce_mod.entity_id("w1", "林黛玉")
    b = reduce_mod.entity_id("w1", "林黛玉")
    c = reduce_mod.entity_id("w2", "林黛玉")
    assert a == b
    assert a != c
    assert len(a) <= 40


async def test_resolve_no_conflict(session: AsyncSession, tmp_path: Path) -> None:
    gateway = build_stub_gateway(session, never_called(), tmp_path)
    work = Work(id="w1", title="T")
    extractions = {
        1: _ext([_char("林黛玉")]),
        2: _ext([_char("林黛玉")]),
        3: _ext([ExtractedEntity(form="洛阳城", type=EntityType.PLACE, role="mention")]),
    }
    resolved = await reduce_mod.resolve_entities(
        gateway, session, work, extractions, prompt_version="v1", model="m"
    )
    by_zh = {e.canonical_form: e for e in resolved}
    assert by_zh["林黛玉"].frequency == 2
    assert by_zh["林黛玉"].first_chapter == 1
    assert by_zh["林黛玉"].chapters == [1, 2]
    assert by_zh["洛阳城"].frequency == 1
    # ordre décroissant de fréquence
    assert resolved[0].canonical_form == "林黛玉"


async def test_resolve_type_conflict_uses_llm(session: AsyncSession, tmp_path: Path) -> None:
    calls: list[str] = []

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        assert "entité ambiguë" in system
        calls.append(model)
        return '{"type": "character", "reason": "personnage"}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    extractions = {
        1: _ext([_char("X")]),
        2: _ext([ExtractedEntity(form="X", type=EntityType.PLACE, role="mention")]),
    }
    resolved = await reduce_mod.resolve_entities(
        gateway, session, work, extractions, prompt_version="v1", model="m"
    )
    assert calls, "le rôle analyst doit être consulté pour un conflit de type"
    assert resolved[0].type == EntityType.CHARACTER


async def test_persist_entities_idempotent(session: AsyncSession, tmp_path: Path) -> None:
    gateway = build_stub_gateway(session, never_called(), tmp_path)
    work = Work(id="w1", title="T")
    extractions = {1: _ext([_char("林黛玉")])}
    resolved = await reduce_mod.resolve_entities(
        gateway, session, work, extractions, prompt_version="v1", model="m"
    )
    await reduce_mod.persist_entities(session, work, resolved)
    await session.commit()

    from sqlalchemy import func, select

    from factory.db.orm import Alias, Entity

    n_entities = (await session.execute(select(func.count(Entity.id)))).scalar_one()
    n_aliases = (await session.execute(select(func.count(Alias.id)))).scalar_one()
    assert n_entities == 1
    assert n_aliases == 1

    # Re-persistance : pas de doublon.
    await reduce_mod.persist_entities(session, work, resolved)
    await session.commit()
    n_entities2 = (await session.execute(select(func.count(Entity.id)))).scalar_one()
    n_aliases2 = (await session.execute(select(func.count(Alias.id)))).scalar_one()
    assert n_entities2 == 1
    assert n_aliases2 == 1

async def test_variant_merge_llm_confirmed(session: AsyncSession, tmp_path: Path) -> None:
    """`黛玉` ⊂ `林黛玉` : fusion seulement si le LLM confirme (même entité)."""

    def handler(model: str, body: dict) -> str:
        assert "même entité" in body["messages"][0]["content"]
        return '{"same_entity": true, "reason": "surnom"}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    extractions = {
        1: _ext([_char("林黛玉")]),
        2: _ext([_char("黛玉")]),
        3: _ext([_char("黛玉")]),
    }
    resolved = await reduce_mod.resolve_entities(
        gateway, session, work, extractions, prompt_version="v1", model="m"
    )
    assert len(resolved) == 1
    ent = resolved[0]
    assert ent.canonical_form == "林黛玉"
    assert set(ent.aliases) == {"林黛玉", "黛玉"}
    assert ent.chapters == [1, 2, 3]


async def test_variant_not_merged_when_distinct(session: AsyncSession, tmp_path: Path) -> None:
    """`Han` ⊂ `Hannah` : contenance n'est pas une fusion — le LLM dit non."""

    def handler(model: str, body: dict) -> str:
        return '{"same_entity": false, "reason": "homonymes"}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    extractions = {
        1: _ext([_char("Han")]),
        2: _ext([_char("Hannah")]),
    }
    resolved = await reduce_mod.resolve_entities(
        gateway, session, work, extractions, prompt_version="v1", model="m"
    )
    assert len(resolved) == 2
    assert {e.canonical_form for e in resolved} == {"Han", "Hannah"}


async def test_orthographic_variant_no_llm(session: AsyncSession, tmp_path: Path) -> None:
    """Variante orthographique : fusion par règle, jamais de LLM."""
    gateway = build_stub_gateway(session, never_called(), tmp_path)
    work = Work(id="w1", title="T")
    extractions = {
        1: _ext([_char("Lin Daiyu")]),
        2: _ext([_char("LIN DAIYU")]),
        3: _ext([_char("LinDaiyu")]),
    }
    resolved = await reduce_mod.resolve_entities(
        gateway, session, work, extractions, prompt_version="v1", model="m"
    )
    assert len(resolved) == 1
    assert set(resolved[0].aliases) == {"Lin Daiyu", "LIN DAIYU", "LinDaiyu"}


async def test_variant_merge_idempotent(session: AsyncSession, tmp_path: Path) -> None:
    """La clé d'idempotence par paire empêche une re-fusion (reprise sans doublon)."""
    calls = {"n": 0}

    def handler(model: str, body: dict) -> str:
        calls["n"] += 1
        return '{"same_entity": true}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    extractions = {1: _ext([_char("林黛玉")]), 2: _ext([_char("黛玉")])}
    await reduce_mod.resolve_entities(
        gateway, session, work, extractions, prompt_version="v1", model="m"
    )
    first = calls["n"]
    assert first == 1
    await reduce_mod.resolve_entities(
        gateway, session, work, extractions, prompt_version="v1", model="m"
    )
    assert calls["n"] == first, "la paire déjà tranchée n'est pas re-demandée"


async def test_persist_entities_stores_all_aliases(session: AsyncSession, tmp_path: Path) -> None:
    """Toutes les surfaces fusionnées deviennent des alias (Aho-Corasick matche)."""

    def handler(model: str, body: dict) -> str:
        return '{"same_entity": true}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    extractions = {1: _ext([_char("林黛玉")]), 2: _ext([_char("黛玉")])}
    resolved = await reduce_mod.resolve_entities(
        gateway, session, work, extractions, prompt_version="v1", model="m"
    )
    await reduce_mod.persist_entities(session, work, resolved)
    await session.commit()

    from sqlalchemy import select

    from factory.context.alias_index import AliasIndex
    from factory.db.orm import Alias

    alias_rows = (await session.execute(select(Alias))).scalars().all()
    forms = {a.alias_form for a in alias_rows}
    assert forms == {"林黛玉", "黛玉"}
    index = AliasIndex([(a.alias_form, a.entity_id) for a in alias_rows])
    assert index.entities_in("黛玉 parla.") == index.entities_in("林黛玉 parla.")


async def test_facts_attached_to_merged_entity(session: AsyncSession, tmp_path: Path) -> None:
    """Un fait portant un surnom rejoint l'entité fusionnée (pas d'ID orphelin)."""

    def handler(model: str, body: dict) -> str:
        return '{"same_entity": true}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    extractions = {
        1: ChapterExtraction(
            entities=[_char("林黛玉"), _char("黛玉")],
            facts=[ExtractedFact(entity="黛玉", fact="sœur cadette")],
            register_info=RegisterInfo(dominant="martial"),
            summary="Résumé.",
        )
    }
    resolved = await reduce_mod.resolve_entities(
        gateway, session, work, extractions, prompt_version="v1", model="m"
    )
    await reduce_mod.persist_entities(session, work, resolved)
    await reduce_mod.persist_facts(session, work, extractions, resolved)
    await session.commit()

    from sqlalchemy import select

    from factory.db.orm import CharacterFact

    facts = (await session.execute(select(CharacterFact))).scalars().all()
    assert len(facts) == 1
    assert facts[0].entity_id == reduce_mod.entity_id("w1", "林黛玉")
