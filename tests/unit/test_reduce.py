"""Tests de la phase reduce : résolution d'entités, fréquences, 1re apparition."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from factory.db import persist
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
        return '{"same_entity": true, "reason": "surnom"}'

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
    """`Han` ⊂ `Hannah` : contenance n'est pas une fusion — le LLM dit non."""

    def handler(model: str, body: dict) -> str:
        return '{"same_entity": false, "reason": "homonymes"}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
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
    await persist.save_work(session, work)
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
        return '{"same_entity": true}'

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
        return '{"same_entity": true}'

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


def test_compact_strips_apostrophes_like_spaces() -> None:
    """Équivalence orthographique complète : apostrophes retirées comme espaces."""
    assert reduce_mod._compact("l'Ordre") == reduce_mod._compact("lOrdre")
    assert reduce_mod._compact("l\u2019Ordre") == reduce_mod._compact("L'ORDRE")
    assert reduce_mod._compact("Lin Daiyu") == reduce_mod._compact("LinDaiyu")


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
    """Une courte forme à deux candidates confirmées rejoint la première (rang de
    fréquence déterministe), pas la dernière assignée."""

    def handler(model: str, body: dict) -> str:
        return '{"same_entity": true}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
    extractions = {
        1: _ext([_char("abcd")]),
        2: _ext([_char("abcd")]),
        3: _ext([_char("ab")]),
        4: _ext([_char("xabcd")]),
    }
    verdicts = await reduce_mod.resolve_variants(
        gateway,
        session,
        work,
        reduce_mod.group_by_form(reduce_mod._collect_mentions(extractions)),
        prompt_version="v1",
        model="m",
    )
    assert verdicts.merges["ab"] == "abcd", "la candidate la mieux classée l'emporte"


async def test_multi_candidate_merges_keep_first_ranked_parallel(
    session: AsyncSession, session_factory, tmp_path: Path
) -> None:
    """Idem en parallèle (session par validation) : le rang de fréquence décide,
    jamais l'ordre d'arrivée des réponses."""

    def handler(model: str, body: dict) -> str:
        return '{"same_entity": true}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
    await session.commit()
    extractions = {
        1: _ext([_char("abcd")]),
        2: _ext([_char("abcd")]),
        3: _ext([_char("ab")]),
        4: _ext([_char("xabcd")]),
    }
    verdicts = await reduce_mod.resolve_variants(
        gateway,
        session,
        work,
        reduce_mod.group_by_form(reduce_mod._collect_mentions(extractions)),
        prompt_version="v1",
        model="m",
        session_factory=session_factory,
    )
    assert verdicts.merges["ab"] == "abcd", "la candidate la mieux classée l'emporte"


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
        1: _ext([ExtractedEntity(form="La Croix", type=EntityType.PLACE, role="mention")]),
        2: _ext([ExtractedEntity(form="LaCroix", type=EntityType.FACTION, role="mention")]),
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
        assert "contenance" in system or "m\u00eame entit\u00e9" in system
        return '{"same_entity": true}'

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
    assert events[1]["message"] == "variante han ⊂ hansolo", "formes compactées"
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
        return '{"same_entity": true, "reason": "surnom"}'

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
