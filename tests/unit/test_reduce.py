"""Reduce phase tests: entity resolution, frequencies, 1st appearance."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db import persist
from factory.db.orm import Entity as EntityRow
from factory.llm.client import LlmTruncatedError
from factory.llm.roles import ModelsConfig, RoleConfig
from factory.models.bible import EntityType
from factory.models.ir import Work
from factory.models.prepass import (
    ChapterExtraction,
    ExtractedEntity,
    ExtractedFact,
    RegisterInfo,
)
from factory.prepass import reduce as reduce_mod
from tests.helpers import alias_batch_response, build_stub_gateway, make_transport, never_called


def _ext(entities: list[ExtractedEntity], summary: str = "Résumé.") -> ChapterExtraction:
    return ChapterExtraction(
        entities=entities,
        register_info=RegisterInfo(dominant="martial"),
        summary=summary,
    )


def _char(zh: str, **kwargs: object) -> ExtractedEntity:
    return ExtractedEntity(form=zh, type=EntityType.CHARACTER, role="protagonist", **kwargs)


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
    await persist.save_work(session, work)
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
    # decreasing frequency order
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
    await persist.save_work(session, work)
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
    await persist.save_work(session, work)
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

    # Re-persistence: no duplicate.
    await reduce_mod.persist_entities(session, work, resolved)
    await session.commit()
    n_entities2 = (await session.execute(select(func.count(Entity.id)))).scalar_one()
    n_aliases2 = (await session.execute(select(func.count(Alias.id)))).scalar_one()
    assert n_entities2 == 1
    assert n_aliases2 == 1

async def test_variant_merge_llm_confirmed(session: AsyncSession, tmp_path: Path) -> None:
    """`黛玉` ⊂ `林黛玉`: merge only if the LLM confirms (same entity)."""

    def handler(model: str, body: dict) -> str:
        assert "même entité" in body["messages"][0]["content"]
        return alias_batch_response([("黛玉", "林黛玉", True)])

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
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
    """`Daiyu` ⊂ `Lin Daiyu` bounded by the word: the LLM can say no (homonyms)."""

    def handler(model: str, body: dict) -> str:
        return alias_batch_response([("daiyu", "lin daiyu", False)])

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
    extractions = {
        1: _ext([_char("Daiyu")]),
        2: _ext([_char("Lin Daiyu")]),
    }
    resolved = await reduce_mod.resolve_entities(
        gateway, session, work, extractions, prompt_version="v1", model="m"
    )
    assert len(resolved) == 2
    assert {e.canonical_form for e in resolved} == {"Daiyu", "Lin Daiyu"}


def test_variant_candidates_respect_word_boundaries() -> None:
    """D-2: "Han" ⊂ "Hannah" is not even a candidate (word boundaries).

    "Daiyu" ⊂ "Lin Daiyu" stays a candidate (whole word); scripts without
    spaces keep the raw containment ("黛玉" ⊂ "林黛玉").
    """

    def m(form: str) -> reduce_mod._Mention:
        return reduce_mod._Mention(
            form=form, type=EntityType.CHARACTER, chapter=1, role="protagonist"
        )

    groups = {"han": [m("Han")], "hannah": [m("Hannah")]}
    assert reduce_mod.variant_candidates(groups) == []
    groups = {"daiyu": [m("Daiyu")], "lin daiyu": [m("Lin Daiyu")]}
    assert reduce_mod.variant_candidates(groups) == [("daiyu", "lin daiyu")]
    groups = {"黛玉": [m("黛玉")], "林黛玉": [m("林黛玉")]}
    assert reduce_mod.variant_candidates(groups) == [("黛玉", "林黛玉")]


def test_variant_candidate_whole_word_occurrence_beyond_first() -> None:
    """D-2: a whole occurrence **further away** suffices for candidacy.

    "han" is drowned in "hannah" at the first occurrence but appears
    as a whole word afterward ("hannah han"): the pair stays a candidate -
    otherwise it disappears silently, without even joining the residual.
    """

    def m(form: str) -> reduce_mod._Mention:
        return reduce_mod._Mention(
            form=form, type=EntityType.CHARACTER, chapter=1, role="protagonist"
        )

    groups = {"han": [m("Han")], "hannah han": [m("Hannah Han")]}
    assert reduce_mod.variant_candidates(groups) == [("han", "hannah han")]
    groups = {"han": [m("Han")], "hannah": [m("Hannah")]}
    assert reduce_mod.variant_candidates(groups) == []


async def test_orthographic_variant_no_llm(session: AsyncSession, tmp_path: Path) -> None:
    """Orthographic variant: merge by rule, never an LLM.

    D-2: case alone is non-significant; internal spaces no longer
    are in a spaced script ("LinDaiyu" != "Lin Daiyu").
    """
    gateway = build_stub_gateway(session, never_called(), tmp_path)
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
    extractions = {
        1: _ext([_char("Lin Daiyu")]),
        2: _ext([_char("LIN DAIYU")]),
        3: _ext([_char("LinDaiyu")]),
    }
    resolved = await reduce_mod.resolve_entities(
        gateway, session, work, extractions, prompt_version="v1", model="m"
    )
    assert len(resolved) == 2, "« LinDaiyu » est une surface distincte (D-2)"
    merged = next(e for e in resolved if len(e.aliases) == 2)
    assert set(merged.aliases) == {"Lin Daiyu", "LIN DAIYU"}
    other = next(e for e in resolved if len(e.aliases) == 1)
    assert set(other.aliases) == {"LinDaiyu"}


async def test_variant_merge_idempotent(session: AsyncSession, tmp_path: Path) -> None:
    """The per-batch idempotency key prevents a re-merge (resume without duplicate)."""
    calls = {"n": 0}

    def handler(model: str, body: dict) -> str:
        calls["n"] += 1
        return alias_batch_response([("黛玉", "林黛玉", True)])

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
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
    """All merged surfaces become aliases (Aho-Corasick matches)."""

    def handler(model: str, body: dict) -> str:
        return alias_batch_response([("黛玉", "林黛玉", True)])

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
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
    """A fact carrying a nickname joins the merged entity (no orphan ID)."""

    def handler(model: str, body: dict) -> str:
        return alias_batch_response([("黛玉", "林黛玉", True)])

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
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


def test_compact_script_aware_keeps_latin_spaces() -> None:
    """D-2: variant key per script - Latin keeps spaces and apostrophes.

    "Ma Ry" != "Mary", "l'Ordre" != "lOrdre"; curved and straight
    apostrophes stay equivalent to each other; scripts without spaces erase
    spaces and apostrophes ("林 黛 玉" == "林黛玉").
    """
    assert reduce_mod._compact("Ma Ry") != reduce_mod._compact("Mary")
    assert reduce_mod._compact("l'Ordre") != reduce_mod._compact("lOrdre")
    assert reduce_mod._compact("l\u2019Ordre") == reduce_mod._compact("L'ORDRE")
    assert reduce_mod._compact("Lin Daiyu") == reduce_mod._compact("LIN DAIYU")
    assert reduce_mod._compact("林 黛 玉") == reduce_mod._compact("林黛玉")


def test_rejected_pair_blocks_transitive_merge() -> None:
    """An explicit rejection survives the transitivity of accepted merges."""

    def m(form: str) -> reduce_mod._Mention:
        return reduce_mod._Mention(
            form=form, type=EntityType.CHARACTER, chapter=1, role="protagonist"
        )

    groups = {"Han": [m("Han")], "Ha": [m("Ha")], "Hannah": [m("Hannah")]}
    merged = reduce_mod.merge_groups(
        groups, {"Han": "Ha", "Ha": "Hannah"}, rejected={("Han", "Hannah")}
    )
    assert len(merged) == 2, "Han et Hannah restent distincts malgré la chaîne"
    assert sorted(len(v) for v in merged.values()) == [1, 2]
    # Without rejection: the chain merges everything.
    assert len(reduce_mod.merge_groups(groups, {"Han": "Ha", "Ha": "Hannah"})) == 1


async def test_multi_candidate_merges_keep_first_ranked(
    session: AsyncSession, tmp_path: Path
) -> None:
    """A short form with two confirmed candidates joins the first (deterministic
    rank), not the last assigned."""

    def handler(model: str, body: dict) -> str:
        return alias_batch_response([("黛玉", "林黛玉", True), ("黛玉", "贾黛玉", True)])

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
    extractions = {
        1: _ext([_char("林黛玉")]),
        2: _ext([_char("林黛玉")]),
        3: _ext([_char("黛玉")]),
        4: _ext([_char("贾黛玉")]),
    }
    verdicts = await reduce_mod.resolve_variants(
        gateway,
        session,
        work,
        reduce_mod.group_by_form(reduce_mod._collect_mentions(extractions)),
        extractions,
        prompt_version="v1",
        model="m",
    )
    assert verdicts.merges["黛玉"] == "林黛玉", "la candidate la mieux classée l'emporte"


async def test_multi_candidate_merges_keep_first_ranked_parallel(
    session: AsyncSession, session_factory, tmp_path: Path
) -> None:
    """Same in parallel (session per batch): the deterministic rank decides,
    never the arrival order of the responses."""

    def handler(model: str, body: dict) -> str:
        return alias_batch_response([("黛玉", "林黛玉", True), ("黛玉", "贾黛玉", True)])

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
    await session.commit()
    extractions = {
        1: _ext([_char("林黛玉")]),
        2: _ext([_char("林黛玉")]),
        3: _ext([_char("黛玉")]),
        4: _ext([_char("贾黛玉")]),
    }
    verdicts = await reduce_mod.resolve_variants(
        gateway,
        session,
        work,
        reduce_mod.group_by_form(reduce_mod._collect_mentions(extractions)),
        extractions,
        prompt_version="v1",
        model="m",
        session_factory=session_factory,
    )
    assert verdicts.merges["黛玉"] == "林黛玉", "la candidate la mieux classée l'emporte"


async def test_compact_type_conflict_split_when_not_same_entity(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Type conflict in a compact group: merge only if the LLM
    confirms the same entity - otherwise split by type (no overwrite)."""

    def handler(model: str, body: dict) -> str:
        user = body["messages"][1]["content"]
        assert "Types observés" in user
        return '{"same_entity": false, "type": "character", "reason": "entités distinctes"}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
    extractions = {
        1: _ext([ExtractedEntity(form="LaCroix", type=EntityType.PLACE, role="mention")]),
        2: _ext([ExtractedEntity(form="LACROIX", type=EntityType.FACTION, role="mention")]),
    }
    resolved = await reduce_mod.resolve_entities(
        gateway, session, work, extractions, prompt_version="v1", model="m"
    )
    assert len(resolved) == 2
    assert {e.type for e in resolved} == {EntityType.PLACE, EntityType.FACTION}


async def test_unresolved_fact_form_skipped(session: AsyncSession, tmp_path: Path) -> None:
    """A fact carrying an unresolved form is ignored - never an orphan ID."""
    gateway = build_stub_gateway(session, never_called(), tmp_path)
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
    extractions = {
        1: ChapterExtraction(
            entities=[_char("林黛玉")],
            facts=[ExtractedFact(entity="神秘人", fact="origine inconnue")],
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
    assert facts == []


async def test_persist_facts_appends_new_versions(session: AsyncSession, tmp_path: Path) -> None:
    """A new fact on an already endowed entity is added in the next version."""
    gateway = build_stub_gateway(session, never_called(), tmp_path)
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
    ext1 = {
        1: ChapterExtraction(
            entities=[_char("林黛玉")],
            facts=[ExtractedFact(entity="林黛玉", fact="soeur cadette")],
            register_info=RegisterInfo(dominant="martial"),
            summary="Résumé.",
        )
    }
    resolved = await reduce_mod.resolve_entities(
        gateway, session, work, ext1, prompt_version="v1", model="m"
    )
    await reduce_mod.persist_entities(session, work, resolved)
    await reduce_mod.persist_facts(session, work, ext1, resolved)
    await reduce_mod.persist_facts(session, work, ext1, resolved)

    from sqlalchemy import select

    from factory.db.orm import CharacterFact

    rows = (await session.execute(select(CharacterFact))).scalars().all()
    assert len(rows) == 1, "re-jeu identique : pas de doublon"

    ext2 = {
        1: ext1[1],
        2: ChapterExtraction(
            entities=[_char("林黛玉")],
            facts=[ExtractedFact(entity="林黛玉", fact="origine noble")],
            register_info=RegisterInfo(dominant="martial"),
            summary="Résumé.",
        ),
    }
    await reduce_mod.persist_facts(session, work, ext2, resolved)
    await session.commit()

    facts = (
        await session.execute(select(CharacterFact).order_by(CharacterFact.version))
    ).scalars().all()
    assert [(f.fact, f.version) for f in facts] == [
        ("soeur cadette", 1),
        ("origine noble", 2),
    ], "append-only : le fait nouveau porte max(version) + 1, le doublon sauté"


async def test_persist_entities_prunes_removed_entities(
    session: AsyncSession, tmp_path: Path
) -> None:
    """An entity gone from the derived set is pruned with its dependencies (no ghost)."""
    gateway = build_stub_gateway(session, never_called(), tmp_path)
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
    extractions = {
        1: ChapterExtraction(
            entities=[_char("林黛玉"), _char("洛阳城")],
            facts=[ExtractedFact(entity="洛阳城", fact="ville fortifiée")],
            register_info=RegisterInfo(dominant="martial"),
            summary="Résumé.",
        )
    }
    resolved = await reduce_mod.resolve_entities(
        gateway, session, work, extractions, prompt_version="v1", model="m"
    )
    assert len(resolved) == 2
    await reduce_mod.persist_entities(session, work, resolved)
    await reduce_mod.persist_facts(session, work, extractions, resolved)
    await session.commit()

    from sqlalchemy import select

    from factory.db.orm import Alias, CharacterFact, Entity

    # Re-extraction without "洛阳城": the entity and its dependencies disappear.
    extractions2 = {1: _ext([_char("林黛玉")])}
    resolved2 = await reduce_mod.resolve_entities(
        gateway, session, work, extractions2, prompt_version="v1", model="m"
    )
    await reduce_mod.persist_entities(session, work, resolved2)
    await session.commit()

    entities = (await session.execute(select(Entity))).scalars().all()
    assert [e.canonical_form for e in entities] == ["林黛玉"]
    aliases = (await session.execute(select(Alias))).scalars().all()
    assert all(a.alias_form == "林黛玉" for a in aliases)
    facts = (await session.execute(select(CharacterFact))).scalars().all()
    assert facts == [], "les faits de l'entité élaguée partent avec elle"


async def test_resolve_progress_segments_by_request_type(
    session: AsyncSession, tmp_path: Path
) -> None:
    """W6: milestone per LLM call; each request type restarts from zero.

    Two requests of different natures: variant validation (pairs of
    forms) then type validation (ambiguous groups) - two segments
    `{phase: "reduction"}` with their own totals.
    """

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "ambigu" in system:
            return '{"type": "character", "reason": "personnage"}'
        assert "m\u00eame entit\u00e9" in system
        return alias_batch_response([("han", "han solo", True)])

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
    extractions = {
        1: _ext(
            [
                _char("Han"),
                ExtractedEntity(form="Han Solo", type=EntityType.CHARACTER, role="protagonist"),
                _char("X"),
            ]
        ),
        2: _ext([ExtractedEntity(form="X", type=EntityType.PLACE, role="mention")]),
    }
    events: list[dict] = []

    async def collect(event: dict) -> None:
        events.append(dict(event))

    await reduce_mod.resolve_entities(
        gateway,
        session,
        work,
        extractions,
        prompt_version="v1",
        model="m",
        progress=collect,
    )
    assert [(e["current"], e["total"]) for e in events] == [(0, 1), (1, 1), (0, 1), (1, 1)]
    assert all(e["phase"] == "réduction" for e in events)
    assert events[0]["message"] == "validation des variantes"
    assert events[1]["message"] == "lot de 1 paire(s)", "un lot par appel (D-3)"
    assert events[2]["message"] == "validation des types"


async def test_resolve_progress_zero_segments_without_calls(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Without variant or conflict: the announced segments stay at zero calls."""
    gateway = build_stub_gateway(session, never_called(), tmp_path)
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
    extractions = {1: _ext([_char("林黛玉")])}
    events: list[dict] = []

    async def collect(event: dict) -> None:
        events.append(dict(event))

    await reduce_mod.resolve_entities(
        gateway,
        session,
        work,
        extractions,
        prompt_version="v1",
        model="m",
        progress=collect,
    )
    assert [(e["current"], e["total"], e["message"]) for e in events] == [
        (0, 0, "validation des variantes"),
        (0, 0, "validation des types"),
    ]


async def test_variant_truncation_is_repaired_without_thinking(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Truncation on alias validation -> fallback **without reasoning trace**.

    The trace can loop in repetition (w009, 21/10): the fallback cuts the
    thought. It is a *different call*: it carries its own idempotency key
    (invariant 6).
    """
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        if len(bodies) == 1:
            raise LlmTruncatedError("réponse structurée tronquée")
        return alias_batch_response([("黛玉", "林黛玉", True)])

    # Role without fallback: the truncation propagates to the caller, which repairs it.
    models = ModelsConfig(
        version=1, roles={"analyst": RoleConfig(model="anthropic/claude-sonnet-4-5")}
    )
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path, models=models)
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
    extractions = {
        1: _ext([_char("林黛玉")]),
        2: _ext([_char("黛玉")]),
        3: _ext([_char("黛玉")]),
    }
    resolved = await reduce_mod.resolve_entities(
        gateway,
        session,
        work,
        extractions,
        prompt_version="v1",
        model="m",
        model_plain="m|thinking:off",
    )
    assert len(resolved) == 1, "la validation réparée donne son verdict"
    assert len(bodies) == 2, "troncature → un appel de repli"
    assert bodies[1].get("thinking") == {"type": "disabled"}, (
        "kill-switch natif du SDK (D-M21) : plus de dialecte maison"
    )


# --- D-3: merge context and residual summary --------------------------------


def test_alias_messages_carry_excerpts_and_extracted_context() -> None:
    """D-3: 2-3 excerpts (`segment_id`) and the already extracted facts/relations."""
    from factory.models.ir import Chapter, Segment

    segment = Segment(
        id="w1.c0001.p00001",
        chapter_index=1,
        index=1,
        source_text="黛玉 revint au manoir pour la cérémonie du thé.",
        source_hash="h",
        char_count=24,
    )
    work = Work(
        id="w1",
        title="T",
        chapters=[Chapter(index=1, char_count=24, segments=[segment])],
    )
    extractions = {
        1: ChapterExtraction(
            entities=[_char("林黛玉"), _char("黛玉")],
            facts=[ExtractedFact(entity="黛玉", fact="sœur cadette")],
            register_info=RegisterInfo(dominant="martial"),
            summary="Résumé.",
        )
    }
    groups = reduce_mod.group_by_form(reduce_mod._collect_mentions(extractions))
    messages = reduce_mod._alias_messages(
        work, extractions, groups, [("黛玉", "林黛玉")]
    )
    user = messages[1]["content"]
    assert "[w1.c0001.p00001]" in user, "extraits datés par segment_id"
    assert "fait ch.1 : sœur cadette" in user, "contexte extrait déjà connu"


async def test_variant_reliquat_counts_undecided_pairs(
    session: AsyncSession, tmp_path: Path
) -> None:
    """D-3: a pair without a verdict is the residual - never merged (A-8)."""

    def handler(model: str, body: dict) -> str:
        # A single verdict for two pairs: the second stays in the residual.
        return alias_batch_response([("黛玉", "林黛玉", True)])

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
    extractions = {
        1: _ext([_char("林黛玉"), _char("贾黛玉")]),
        2: _ext([_char("黛玉")]),
    }
    outcome = await reduce_mod.resolve_entities(
        gateway, session, work, extractions, prompt_version="v1", model="m"
    )
    assert outcome.reliquat == 1
    # The residual is never merged: "贾黛玉" stays a distinct entity.
    assert {e.canonical_form for e in outcome} == {"林黛玉", "贾黛玉"}


async def test_variant_reliquat_counts_pairs_left_out_of_plan(
    session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-3: a pair never planned joins the residual - never merged.

    A revived cap in the batch plan can no longer make candidates disappear
    silently: any candidate without a verdict is counted (A-8).
    """

    def capped(candidates: list, *, batch_size: int = 10) -> list:
        return [candidates[:1]]

    monkeypatch.setattr(reduce_mod, "variant_batch_plan", capped)

    def handler(model: str, body: dict) -> str:
        return alias_batch_response([("黛玉", "林黛玉", True)])

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
    extractions = {
        1: _ext([_char("林黛玉"), _char("贾黛玉")]),
        2: _ext([_char("黛玉")]),
    }
    outcome = await reduce_mod.resolve_entities(
        gateway, session, work, extractions, prompt_version="v1", model="m"
    )
    assert outcome.reliquat == 1, "la paire hors plan est comptée, jamais fusionnée"
    assert {e.canonical_form for e in outcome} == {"林黛玉", "贾黛玉"}


# --- D-4: homonyms (split) and dated alias link -----------------------------


async def test_homonym_split_when_disambiguators_diverge(
    session: AsyncSession, tmp_path: Path
) -> None:
    """D-4: same form, diverging disambiguators -> validated split (LLM)."""

    def handler(model: str, body: dict) -> str:
        assert "homonyme" in body["messages"][0]["content"]
        return '{"split": true, "reason": "deux personnages distincts"}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
    extractions = {
        1: _ext([_char("Han", disambiguator="le mendiant")]),
        2: _ext([_char("Han", disambiguator="l'empereur")]),
        3: _ext([_char("Han")]),
    }
    resolved = await reduce_mod.resolve_entities(
        gateway, session, work, extractions, prompt_version="v1", model="m"
    )
    assert len(resolved) == 2
    disambiguators = {e.disambiguator for e in resolved}
    assert disambiguators == {"le mendiant", "l'empereur"}
    # Bare mentions join the majority subgroup (deterministic).
    total = sum(len(e.chapters) for e in resolved)
    assert total == 3


async def test_homonym_split_persists_distinct_entities(
    session: AsyncSession, tmp_path: Path
) -> None:
    """D-4: the partitions of a split persist as **distinct** entities.

    Both partitions carry the same surface: the disambiguator enters the
    canonical form (hence `entity_id`), otherwise the two entities
    would derive the same ID and overwrite each other on persistence (aliases and facts
    mixed - the two characters merged silently).
    """

    def handler(model: str, body: dict) -> str:
        return '{"split": true, "reason": "deux personnages distincts"}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
    extractions = {
        1: _ext([_char("Han", disambiguator="le mendiant")]),
        2: _ext([_char("Han", disambiguator="le mendiant")]),
        3: _ext([_char("Han", disambiguator="l'empereur")]),
    }
    resolved = await reduce_mod.resolve_entities(
        gateway, session, work, extractions, prompt_version="v1", model="m"
    )
    assert {e.canonical_form for e in resolved} == {"Han le mendiant", "Han l'empereur"}
    await reduce_mod.persist_entities(session, work, resolved)
    await session.commit()
    rows = (
        (await session.execute(select(EntityRow).where(EntityRow.work_id == "w1"))).scalars().all()
    )
    assert len(rows) == 2, "les deux homonymes persistent en lignes distinctes"
    assert {r.canonical_form for r in rows} == {"Han le mendiant", "Han l'empereur"}
    assert {r.disambiguator for r in rows} == {"le mendiant", "l'empereur"}
    assert {r.id for r in rows} == {
        reduce_mod.entity_id("w1", e.canonical_form) for e in resolved
    }, "chaque partition dérive son propre ID d'entité"


async def test_homonym_kept_when_split_refused(
    session: AsyncSession, tmp_path: Path
) -> None:
    """D-4: `split=false` keeps a single entity (the dominant disambiguator)."""

    def handler(model: str, body: dict) -> str:
        return '{"split": false, "reason": "même personne, deux titres"}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
    extractions = {
        1: _ext([_char("Han", disambiguator="le mendiant")]),
        2: _ext([_char("Han", disambiguator="l'empereur")]),
    }
    resolved = await reduce_mod.resolve_entities(
        gateway, session, work, extractions, prompt_version="v1", model="m"
    )
    assert len(resolved) == 1
    assert resolved[0].disambiguator == "le mendiant"


async def test_alias_of_link_dated_at_revelation(
    session: AsyncSession, tmp_path: Path
) -> None:
    """D-4: `alias_of` is dated from the revelation chapter, not the 1st occurrence.

    "le vieux mendiant" (ch1) = "l'Empereur" revealed at ch50: the link carries
    50, never 1 - the two entities stay distinct (no merge).
    """
    gateway = build_stub_gateway(session, never_called(), tmp_path)
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
    extractions = {
        1: _ext([_char("le vieux mendiant")]),
        5: _ext([_char("l'Empereur")]),
        50: _ext([_char("le vieux mendiant", alias_of="l'Empereur")]),
    }
    resolved = await reduce_mod.resolve_entities(
        gateway, session, work, extractions, prompt_version="v1", model="m"
    )
    by_form = {e.canonical_form: e for e in resolved}
    assert set(by_form) == {"le vieux mendiant", "l'Empereur"}
    source = by_form["le vieux mendiant"]
    assert source.alias_of_form == "l'Empereur"
    assert source.alias_of_chapter == 50, "le chapitre de révélation, pas le ch1"
    assert source.first_chapter == 1, "la surface reste datée de sa 1re occurrence"


async def test_alias_of_link_dropped_when_unresolved(
    session: AsyncSession, tmp_path: Path
) -> None:
    """D-4: an unresolved target creates no link (never an orphan ID)."""
    gateway = build_stub_gateway(session, never_called(), tmp_path)
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
    extractions = {
        1: _ext([_char("le vieux mendiant", alias_of="神秘人")]),
    }
    resolved = await reduce_mod.resolve_entities(
        gateway, session, work, extractions, prompt_version="v1", model="m"
    )
    assert resolved[0].alias_of_form is None
    assert resolved[0].alias_of_chapter is None

# --- w002: form normalization, deduplication, generic labels ----------------


def test_normalize_entity_form_strips_decorative_wrappers() -> None:
    """w002 (1): `《X》`, `「X」`, `"X"` and `X` are the same surface."""
    assert reduce_mod.normalize_entity_form("《青云宗》") == "青云宗"
    assert reduce_mod.normalize_entity_form("「林黛玉」") == "林黛玉"
    assert reduce_mod.normalize_entity_form("“林黛玉”") == "林黛玉"
    assert reduce_mod.normalize_entity_form('"Lin Daiyu"') == "Lin Daiyu"
    assert reduce_mod.normalize_entity_form("《「林黛玉」》") == "林黛玉"
    assert reduce_mod.normalize_entity_form("[w1.c0001.p00001] 《青云宗》") == "青云宗"
    # Unmatched form: never truncated.
    assert reduce_mod.normalize_entity_form("《青云宗") == "《青云宗"


def test_title_mark_variants_group_together() -> None:
    """w002 (1): `《X》` and `X` join the same mention group."""
    extractions = {
        1: _ext([ExtractedEntity(form="《青云宗》", type=EntityType.FACTION, role="mention")]),
        2: _ext([ExtractedEntity(form="青云宗", type=EntityType.FACTION, role="mention")]),
    }
    groups = reduce_mod.group_by_form(reduce_mod._collect_mentions(extractions))
    assert list(groups) == ["青云宗"]
    assert len(groups["青云宗"]) == 2


async def test_title_mark_variants_resolve_to_one_entity(
    session: AsyncSession, tmp_path: Path
) -> None:
    """w002 (1): normalization is applied at resolution, without LLM."""
    gateway = build_stub_gateway(session, never_called(), tmp_path)
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
    extractions = {
        1: _ext([ExtractedEntity(form="《青云宗》", type=EntityType.FACTION, role="mention")]),
        2: _ext([ExtractedEntity(form="青云宗", type=EntityType.FACTION, role="mention")]),
    }
    resolved = await reduce_mod.resolve_entities(
        gateway, session, work, extractions, prompt_version="v1", model="m"
    )
    assert len(resolved) == 1
    assert resolved[0].canonical_form == "青云宗"
    assert resolved[0].frequency == 2


async def test_fact_with_title_marks_attaches_to_normalized_entity(
    session: AsyncSession, tmp_path: Path
) -> None:
    """w002 (1): a fact on `《X》` joins the entity `X` (no orphan ID)."""
    gateway = build_stub_gateway(session, never_called(), tmp_path)
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
    extractions = {
        1: ChapterExtraction(
            entities=[_char("林黛玉")],
            facts=[ExtractedFact(entity="《林黛玉》", fact="soeur cadette")],
            register_info=RegisterInfo(dominant="martial"),
            summary="Resume.",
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


def test_deduplicate_resolved_merges_same_type_aliases() -> None:
    """w002 (2): same compact key and same type -> one entity, merged aliases."""
    first = reduce_mod.ResolvedEntity(
        canonical_form="Lin Daiyu",
        type=EntityType.CHARACTER,
        first_chapter=1,
        revealed_at_chapter=1,
        frequency=1,
        chapters=[1],
        aliases={"Lin Daiyu": [1]},
    )
    second = reduce_mod.ResolvedEntity(
        canonical_form="LIN DAIYU",
        type=EntityType.CHARACTER,
        first_chapter=2,
        revealed_at_chapter=2,
        frequency=1,
        chapters=[2],
        aliases={"LIN DAIYU": [2]},
    )
    merged = reduce_mod.deduplicate_resolved([first, second])
    assert len(merged) == 1
    assert set(merged[0].aliases) == {"Lin Daiyu", "LIN DAIYU"}
    assert merged[0].chapters == [1, 2]
    assert merged[0].frequency == 2


def test_deduplicate_resolved_keeps_disambiguated_homonyms() -> None:
    """w002 (2): distinct homonyms (disambiguator folded in) do not merge."""
    mendiant = reduce_mod.ResolvedEntity(
        canonical_form="Han le mendiant",
        type=EntityType.CHARACTER,
        first_chapter=1,
        revealed_at_chapter=1,
        frequency=1,
        chapters=[1],
        aliases={"Han le mendiant": [1]},
        disambiguator="le mendiant",
    )
    empereur = reduce_mod.ResolvedEntity(
        canonical_form="Han l'empereur",
        type=EntityType.CHARACTER,
        first_chapter=2,
        revealed_at_chapter=2,
        frequency=1,
        chapters=[2],
        aliases={"Han l'empereur": [2]},
        disambiguator="l'empereur",
    )
    merged = reduce_mod.deduplicate_resolved([mendiant, empereur])
    assert len(merged) == 2
    assert {e.canonical_form for e in merged} == {"Han le mendiant", "Han l'empereur"}


def test_deduplicate_resolved_keeps_distinct_types_separate() -> None:
    """w002 (2): two types on the same surface stay distinct, without a marker.

    The canonical form stays a real surface (it enters the translation
    prompt and the export): no internal suffix is added to it.
    """
    place = reduce_mod.ResolvedEntity(
        canonical_form="LaCroix",
        type=EntityType.PLACE,
        first_chapter=1,
        revealed_at_chapter=1,
        frequency=1,
        chapters=[1],
        aliases={"LaCroix": [1]},
    )
    faction = reduce_mod.ResolvedEntity(
        canonical_form="LaCroix",
        type=EntityType.FACTION,
        first_chapter=2,
        revealed_at_chapter=2,
        frequency=1,
        chapters=[2],
        aliases={"LaCroix": [2]},
    )
    merged = reduce_mod.deduplicate_resolved([place, faction])
    assert len(merged) == 2
    assert {e.canonical_form for e in merged} == {"LaCroix"}
    assert all("[" not in e.canonical_form for e in merged)


def test_generic_descriptive_labels_are_recognized() -> None:
    """w002 (5): generic descriptions filtered, proper names preserved."""
    for form in ("一名阔少", "两名阔少", "体操男", "中年修真者", "阔少"):
        assert reduce_mod.is_generic_descriptive_label(form, EntityType.CHARACTER), form
    for form in ("林黛玉", "小明", "Xiao Ming", "青云宗", "Han Solo"):
        assert not reduce_mod.is_generic_descriptive_label(form, EntityType.CHARACTER), form
    # The filter applies only to characters.
    assert not reduce_mod.is_generic_descriptive_label("一名阔少", EntityType.PLACE)


async def test_generic_labels_do_not_become_characters(
    session: AsyncSession, tmp_path: Path
) -> None:
    """w002 (5): descriptive labels leave the character list."""
    gateway = build_stub_gateway(session, never_called(), tmp_path)
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
    extractions = {
        1: _ext([_char("林黛玉"), _char("一名阔少"), _char("体操男")]),
    }
    resolved = await reduce_mod.resolve_entities(
        gateway, session, work, extractions, prompt_version="v1", model="m"
    )
    assert {e.canonical_form for e in resolved} == {"林黛玉"}
    assert resolved.filtered_generic == 2
