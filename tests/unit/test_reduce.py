"""Tests de la phase reduce : résolution d'entités, fréquences, 1re apparition."""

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
    """`Daiyu` ⊂ `Lin Daiyu` borné par le mot : le LLM peut dire non (homonymes)."""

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
    """D-2 : « Han » ⊂ « Hannah » n'est même pas un candidat (frontières de mot).

    « Daiyu » ⊂ « Lin Daiyu » reste candidat (mot entier) ; les scripts sans
    espaces gardent la contenance brute (« 黛玉 » ⊂ « 林黛玉 »).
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
    """D-2 : une occurrence entière **plus loin** suffit pour la candidature.

    « han » est noyé dans « hannah » à la première occurrence mais apparaît
    comme mot entier ensuite (« hannah han ») : la paire reste candidate —
    sinon elle disparaît silencieusement, sans même rejoindre le reliquat.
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
    """Variante orthographique : fusion par règle, jamais de LLM.

    D-2 : la casse seule est non significative ; les espaces internes ne le
    sont plus en script à espaces (« LinDaiyu » ≢ « Lin Daiyu »).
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
    """La clé d'idempotence par lot empêche une re-fusion (reprise sans doublon)."""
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
    """Toutes les surfaces fusionnées deviennent des alias (Aho-Corasick matche)."""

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
    """Un fait portant un surnom rejoint l'entité fusionnée (pas d'ID orphelin)."""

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
    """D-2 : clé de variante par script — latin garde espaces et apostrophes.

    « Ma Ry » ≠ « Mary », « l'Ordre » ≠ « lOrdre » ; les apostrophes courbe et
    droite restent équivalentes entre elles ; les scripts sans espaces effacent
    espaces et apostrophes (« 林 黛 玉 » ≡ « 林黛玉 »).
    """
    assert reduce_mod._compact("Ma Ry") != reduce_mod._compact("Mary")
    assert reduce_mod._compact("l'Ordre") != reduce_mod._compact("lOrdre")
    assert reduce_mod._compact("l\u2019Ordre") == reduce_mod._compact("L'ORDRE")
    assert reduce_mod._compact("Lin Daiyu") == reduce_mod._compact("LIN DAIYU")
    assert reduce_mod._compact("林 黛 玉") == reduce_mod._compact("林黛玉")


def test_rejected_pair_blocks_transitive_merge() -> None:
    """Un rejet explicite survit à la transitivité des fusions acceptées."""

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
    # Sans rejet : la chaîne fusionne tout.
    assert len(reduce_mod.merge_groups(groups, {"Han": "Ha", "Ha": "Hannah"})) == 1


async def test_multi_candidate_merges_keep_first_ranked(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Une courte forme à deux candidates confirmées rejoint la première (rang
    déterministe), pas la dernière assignée."""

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
    """Idem en parallèle (session par lot) : le rang déterministe décide,
    jamais l'ordre d'arrivée des réponses."""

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
    """Conflit de type dans un groupe compact : fusion seulement si le LLM
    confirme la même entité — sinon scission par type (pas d'écrasement)."""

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
    """Un fait portant une forme non résolue est ignoré — jamais d'ID orphelin."""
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
    """Un fait nouveau sur une entité déjà dotée est ajouté en version suivante."""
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
    """Une entité disparue du dérivé est élaguée avec ses dépendances (pas de fantôme)."""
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

    # Re-extraction sans « 洛阳城 » : l'entité et ses dépendances disparaissent.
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
    """W6 : palier par appel LLM ; chaque type de requête repart à zéro.

    Deux requêtes de natures différentes : validation des variantes (paires de
    formes) puis validation des types (groupes ambigus) — deux segments
    `{phase: "réduction"}` avec leurs propres totaux.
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
    """Sans variante ni conflit : les segments annoncés restent à zéro appel."""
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
    """Troncature sur la validation d'alias → repli **sans trace de raisonnement**.

    La trace peut boucler en répétition (w009, 21/10) : le repli coupe la
    pensée. C'est un *appel différent* : il porte sa propre clé d'idempotence
    (invariant 6).
    """
    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        if len(bodies) == 1:
            raise LlmTruncatedError("réponse structurée tronquée")
        return alias_batch_response([("黛玉", "林黛玉", True)])

    # Rôle sans repli : la troncature remonte à l'appelant, qui la répare.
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


# --- D-3 : contexte des fusions et bilan du reliquat -------------------------


def test_alias_messages_carry_excerpts_and_extracted_context() -> None:
    """D-3 : 2–3 extraits (`segment_id`) et les faits/relations déjà extraits."""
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
    """D-3 : une paire sans verdict est le reliquat — jamais fusionnée (A-8)."""

    def handler(model: str, body: dict) -> str:
        # Un seul verdict pour deux paires : la seconde reste au reliquat.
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
    # Le reliquat n'est jamais fusionné : « 贾黛玉 » reste une entité distincte.
    assert {e.canonical_form for e in outcome} == {"林黛玉", "贾黛玉"}


async def test_variant_reliquat_counts_pairs_left_out_of_plan(
    session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-3 : une paire jamais planifiée rejoint le reliquat — jamais fusionnée.

    Un plafond ressuscité dans le plan de lots ne peut plus faire disparaître
    des candidats en silence : tout candidat sans verdict est compté (A-8).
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


# --- D-4 : homonymes (split) et lien d'alias daté ---------------------------


async def test_homonym_split_when_disambiguators_diverge(
    session: AsyncSession, tmp_path: Path
) -> None:
    """D-4 : même forme, désambiguïsants divergents → séparation validée (LLM)."""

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
    # Les mentions nues rejoignent le sous-groupe majoritaire (déterministe).
    total = sum(len(e.chapters) for e in resolved)
    assert total == 3


async def test_homonym_split_persists_distinct_entities(
    session: AsyncSession, tmp_path: Path
) -> None:
    """D-4 : les partitions d'un split persistent en entités **distinctes**.

    Les deux partitions portent la même surface : le désambiguïsant entre dans
    la forme canonique (donc dans `entity_id`), sinon les deux entités
    dériveraient le même ID et s'écraseraient à la persistance (alias et faits
    mélangés — les deux personnages fusionnés en silence).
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
    """D-4 : `split=false` garde une seule entité (le désambiguïsant dominant)."""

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
    """D-4 : `alias_of` est daté du chapitre de révélation, pas de la 1re occurrence.

    « le vieux mendiant » (ch1) = « l'Empereur » révélé au ch50 : le lien porte
    50, jamais 1 — les deux entités restent distinctes (pas de fusion).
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
    """D-4 : une cible non résolue ne crée aucun lien (jamais d'ID orphelin)."""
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

# --- w002 : normalisation des formes, deduplication, labels generiques --------


def test_normalize_entity_form_strips_decorative_wrappers() -> None:
    """w002 (1) : `《X》`, `「X」`, `"X"` et `X` sont la meme surface."""
    assert reduce_mod.normalize_entity_form("《青云宗》") == "青云宗"
    assert reduce_mod.normalize_entity_form("「林黛玉」") == "林黛玉"
    assert reduce_mod.normalize_entity_form("“林黛玉”") == "林黛玉"
    assert reduce_mod.normalize_entity_form('"Lin Daiyu"') == "Lin Daiyu"
    assert reduce_mod.normalize_entity_form("《「林黛玉」》") == "林黛玉"
    assert reduce_mod.normalize_entity_form("[w1.c0001.p00001] 《青云宗》") == "青云宗"
    # Forme non appariee : jamais tronquee.
    assert reduce_mod.normalize_entity_form("《青云宗") == "《青云宗"


def test_title_mark_variants_group_together() -> None:
    """w002 (1) : `《X》` et `X` rejoignent le meme groupe de mentions."""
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
    """w002 (1) : la normalisation est appliquee a la resolution, sans LLM."""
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
    """w002 (1) : un fait sur `《X》` rejoint l'entite `X` (pas d'ID orphelin)."""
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
    """w002 (2) : meme cle compacte et meme type -> une entite, alias fusionnes."""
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
    """w002 (2) : des homonymes distincts (désambiguïsant versé) ne fusionnent pas."""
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
    """w002 (2) : deux types sur la meme surface restent distincts, sans marqueur.

    La forme canonique reste une surface reelle (elle entre dans le prompt de
    traduction et l'export) : aucun suffixe interne n'y est ajoute.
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
    """w002 (5) : descriptions generiques filtrees, noms propres preserves."""
    for form in ("一名阔少", "两名阔少", "体操男", "中年修真者", "阔少"):
        assert reduce_mod.is_generic_descriptive_label(form, EntityType.CHARACTER), form
    for form in ("林黛玉", "小明", "Xiao Ming", "青云宗", "Han Solo"):
        assert not reduce_mod.is_generic_descriptive_label(form, EntityType.CHARACTER), form
    # Le filtre ne s'applique qu'aux personnages.
    assert not reduce_mod.is_generic_descriptive_label("一名阔少", EntityType.PLACE)


async def test_generic_labels_do_not_become_characters(
    session: AsyncSession, tmp_path: Path
) -> None:
    """w002 (5) : les labels descriptifs sortent de la liste des personnages."""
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
