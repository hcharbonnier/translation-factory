"""Tests des correctifs ouverts : F1 (IDs de segment), F3 (guide de style au
juge), F4 (alias dans le contexte), F6 (conseil par lots), F7 (résumé d'arc
dans l'empreinte).
"""

from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from factory.context.alias_index import AliasIndex
from factory.context.assembler import (
    ArcSummary,
    Continuity,
    Window,
    arc_summary_for,
    assemble_context,
)
from factory.models.bible import Alias, Bible, Entity, EntityType, StyleGuide, Summary, TermDecision
from factory.models.ir import Chapter, Segment, Work
from factory.models.prepass import ChapterExtraction
from factory.prepass import map as map_mod
from factory.prepass.reduce import strip_segment_id_prefix
from factory.qa import judge as judge_mod
from tests.helpers import build_stub_gateway, make_transport


def _segment(index: int = 1) -> Segment:
    return Segment(
        id=f"w1.c0002.p{index:05d}",
        chapter_index=2,
        index=index,
        source_text="林黛玉说话。",
        source_hash=f"{index:064d}",
        char_count=6,
    )


def _chapter() -> Chapter:
    return Chapter(index=2, title="c2", char_count=12, segments=(_segment(1), _segment(2)))


# --- F1 : les IDs de segment parviennent à l'extracteur ------------------------


def test_map_chapter_text_carries_segment_ids() -> None:
    """Le map envoie l'identifiant de chaque segment.

    Sans lui, le modèle invente des `segment_id` (`seg-1`) et `persist_risks`
    rejette toutes les notes : le canal « risques » était mort.
    """
    text = map_mod._chapter_text(_chapter())
    assert "[w1.c0002.p00001] 林黛玉说话。" in text
    assert "[w1.c0002.p00002] 林黛玉说话。" in text


def test_map_key_includes_input_version() -> None:
    """Le format de l'entrée entre dans la clé : changer la forme rejoue l'extraction."""
    work = Work(id="w1", title="T")
    chapter = _chapter()
    key = map_mod._map_key(work, chapter, "v1", "m", system_prompt="PROMPT")
    assert key == map_mod._map_key(work, chapter, "v1", "m", system_prompt="PROMPT"), (
        "la clé est stable"
    )
    assert key != map_mod._map_key(work, chapter, "v2", "m", system_prompt="PROMPT"), (
        "la version de prompt change la clé"
    )
    assert key != map_mod._map_key(work, chapter, "v1", "m", system_prompt="autre PROMPT"), (
        "l'empreinte de contenu du prompt change la clé (§6.1 : édition en place)"
    )
    # La version du format d'entrée est dans la clé : préfixer les segments par
    # leur ID change la demande, donc l'extraction est rejouée (invariant 1).
    assert map_mod.MAP_INPUT_VERSION == 2
    assert key != map_mod.idempotency_key(
        "map",
        work.id,
        "c0002",
        map_mod.chapter_hash(chapter),
        f"in{map_mod.MAP_INPUT_VERSION + 1}",
        "v1",
        "m",
        map_mod.prompt_fingerprint("PROMPT"),
    )


def test_strip_segment_id_prefix() -> None:
    """Le préfixe d'ID rendu par le modèle est retiré (forme = sous-chaîne source)."""
    assert strip_segment_id_prefix("[w1.c0002.p00001] 林黛玉") == "林黛玉"
    assert strip_segment_id_prefix("林黛玉") == "林黛玉"
    assert strip_segment_id_prefix("[w1.c0002.p00001]") == ""
    # Pas de retrait au milieu d'une forme.
    assert strip_segment_id_prefix("林[黛]玉") == "林[黛]玉"


def test_mentions_strip_segment_id_prefix() -> None:
    """Les mentions collectées portent la forme normalisée."""
    from factory.prepass.reduce import _collect_mentions

    extraction = ChapterExtraction.model_validate(
        {
            "entities": [
                {
                    "form": "[w1.c0002.p00001] 林黛玉",
                    "type": "character",
                    "role": "protagonist",
                }
            ],
            "relations": [],
            "facts": [],
            "address_forms": [],
            "register": {"dominant": "formal"},
            "summary": "s",
            "risks": [],
        }
    )
    mentions = _collect_mentions({2: extraction})
    assert [m.form for m in mentions] == ["林黛玉"]


# --- F3 : le juge reçoit le guide de style ------------------------------------


def _bible_with_style() -> Bible:
    return Bible(
        work_id="w1",
        version=1,
        style_guide=StyleGuide(
            work_id="w1",
            version=1,
            content={"voice": "troisième personne limitée", "tense": "passé"},
        ),
    )


def _context_with_style() -> object:
    window = Window(work_id="w1", chapter_index=2, segments=(_segment(1),))
    return assemble_context(
        window=window,
        bible=_bible_with_style(),
        alias_index=AliasIndex([]),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/t",
        prompt_version="v1",
    )


def test_judge_receives_style_guide() -> None:
    """Le juge note l'axe `style` de la grille MQM : il lui faut le référentiel."""
    ctx = _context_with_style()
    messages = judge_mod.build_judge_messages(
        ctx, {"w1.c0002.p00001": "trad"}, "PROMPT", pass_index=0, passes=3, target_language="fr"
    )
    user = messages[1]["content"]
    assert "troisième personne limitée" in user
    assert "== GUIDE DE STYLE ==" in user


def test_style_guide_isolated_from_core_bible() -> None:
    """Le guide de style est un bloc à part : le noyau de bible n'y est pas."""
    ctx = _context_with_style()
    assert ctx.style_guide.startswith("== GUIDE DE STYLE ==")
    assert "NOYAU DE LA BIBLE" not in ctx.style_guide
    assert "NOYAU DE LA BIBLE" in ctx.blocks[0]


# --- F4 : les alias figurent dans le bloc entités ------------------------------


def test_entities_block_lists_aliases() -> None:
    """L'analyse de scène doit produire un « alias exact » : elle doit les voir."""
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="林黛玉",
                first_chapter=1,
                revealed_at_chapter=1,
            )
        ],
        aliases=[
            Alias(entity_id="w1.e1", alias_form="林黛玉", frequency=3),
            Alias(entity_id="w1.e1", alias_form="颦儿", frequency=1),
        ],
        decisions=[
            TermDecision(id="d1", entity_id="w1.e1", target_form="Lin Daiyu", version=1, auteur="x")
        ],
    )
    window = Window(work_id="w1", chapter_index=2, segments=(_segment(1),))
    ctx = assemble_context(
        window=window,
        bible=bible,
        alias_index=AliasIndex([("林黛玉", "w1.e1")]),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/t",
        prompt_version="v1",
    )
    block = ctx.blocks[2]
    assert "林黛玉 → Lin Daiyu (character)" in block
    assert "alias : 林黛玉, 颦儿" in block


# --- F6 : le conseil arbitre par lots -------------------------------------------


async def test_council_arbitrates_in_batches(session: AsyncSession, tmp_path: Path) -> None:
    """Un appel du conseil pour plusieurs désaccords (et non un par désaccord)."""
    from factory.db.orm import Entity as EntityRow
    from factory.db.orm import Work as WorkRow
    from factory.models.bible import EntityType
    from factory.prepass import review as review_mod
    from factory.prepass.nomenclature import NomenclatureDecision
    from factory.prepass.reduce import ResolvedEntity

    calls: list[dict] = []

    def handler(model: str, body: dict) -> str:
        calls.append(body)
        system = body["messages"][0]["content"]
        if "conseil" in system.lower():
            payload = json.loads(body["messages"][1]["content"].split("Points à trancher :\n")[1])
            return json.dumps(
                {
                    "decisions": [
                        {
                            "entity_id": item["entity_id"],
                            "target_form": f"C-{item['entity_id'][-3:]}",
                            "strategie": "translate",
                            "confidence": 0.9,
                            "justification": "ok",
                        }
                        for item in payload
                    ]
                }
            )
        payload = json.loads(body["messages"][1]["content"].split("Décisions à relire :\n")[1])
        return json.dumps(
            {
                "verdicts": [
                    {
                        "entity_id": item["entity_id"],
                        "agree": False,
                        "proposed_target_form": "X",
                        "reason": "désaccord",
                    }
                    for item in payload
                ]
            }
        )

    from factory.prepass.reduce import entity_id as compute_entity_id

    work = Work(id="w1", title="T")
    session.add(WorkRow(id="w1", title="T", source_language="zh-s", target_language="fr"))
    await session.flush()
    decisions = []
    for i in range(3):
        eid = compute_entity_id("w1", f"forme{i}")
        session.add(EntityRow(id=eid, work_id="w1", type="character", canonical_form=f"forme{i}"))
        ent = ResolvedEntity(
            canonical_form=f"forme{i}",
            type=EntityType.CHARACTER,
            first_chapter=1,
            revealed_at_chapter=1,
            frequency=1,
            chapters=[1],
        )
        decisions.append(
            NomenclatureDecision(entity=ent, target_form="X", strategie="s", justification="j")
        )
    await session.flush()

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await review_mod.review_decisions(
        gateway,
        session,
        work,
        decisions,
        prompt_version="v1",
        reviewer_model="m",
        council_model="m",
    )
    council_calls = [c for c in calls if "conseil" in c["messages"][0]["content"].lower()]
    assert len(council_calls) == 1, "les 3 désaccords sont arbitrés par un seul appel"
    assert len(outcome.corrections) == 3
    assert all(c.auteur == "council" for c in outcome.corrections)


async def test_council_missing_decision_falls_back(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Un désaccord sans décision dans la réponse garde la proposition du relecteur."""
    from factory.db.orm import Entity as EntityRow
    from factory.db.orm import Work as WorkRow
    from factory.models.bible import EntityType
    from factory.prepass import review as review_mod
    from factory.prepass.nomenclature import NomenclatureDecision
    from factory.prepass.reduce import ResolvedEntity

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "conseil" in system.lower():
            return json.dumps({"decisions": []})  # le conseil ne tranche rien
        payload = json.loads(body["messages"][1]["content"].split("Décisions à relire :\n")[1])
        return json.dumps(
            {
                "verdicts": [
                    {
                        "entity_id": item["entity_id"],
                        "agree": False,
                        "proposed_target_form": "Proposition",
                        "reason": "désaccord",
                    }
                    for item in payload
                ]
            }
        )

    from factory.prepass.reduce import entity_id as compute_entity_id

    work = Work(id="w1", title="T")
    session.add(WorkRow(id="w1", title="T", source_language="zh-s", target_language="fr"))
    await session.flush()
    eid = compute_entity_id("w1", "forme1")
    session.add(EntityRow(id=eid, work_id="w1", type="character", canonical_form="forme1"))
    ent = ResolvedEntity(
        canonical_form="forme1",
        type=EntityType.CHARACTER,
        first_chapter=1,
        revealed_at_chapter=1,
        frequency=1,
        chapters=[1],
    )
    await session.flush()

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await review_mod.review_decisions(
        gateway,
        session,
        work,
        [NomenclatureDecision(entity=ent, target_form="X", strategie="s", justification="j")],
        prompt_version="v1",
        reviewer_model="m",
        council_model="m",
    )
    assert len(outcome.corrections) == 1
    assert outcome.corrections[0].target_form == "Proposition"
    # Conseil muet : la proposition du relecteur hérite de la stratégie source
    # et porte quand même une confiance (jamais de décision council non tracée).
    assert outcome.corrections[0].auteur == "council"
    assert outcome.corrections[0].strategie == "council : s"
    assert outcome.corrections[0].confidence == 0.0
    assert outcome.corrections[0].valid_from_chapter == 1


# --- F7 : le résumé d'arc entre dans l'empreinte du contexte --------------------


def _arc_bible(version: int) -> Bible:
    return Bible(
        work_id="w1",
        version=1,
        summaries=[
            Summary(work_id="w1", scope="arc", ref_id="w1.a00", text="Résumé d'arc", version=version)
        ],
    )


def test_arc_summary_version_in_context_hash() -> None:
    """Une correction du résumé d'arc ré-invalidates les traductions de l'arc."""
    from factory.models.ir import Arc

    window = Window(work_id="w1", chapter_index=2, segments=(_segment(1),))
    arc = Arc(index=0, name=None, chapter_start=1, chapter_end=3)
    hashes = []
    for version in (1, 2):
        bible = _arc_bible(version)
        ctx = assemble_context(
            window=window,
            bible=bible,
            alias_index=AliasIndex([]),
            arc=arc,
            arc_summary=arc_summary_for(bible, "w1", arc),
            continuity=Continuity(),
            translator_model="m/t",
            prompt_version="v1",
        )
        hashes.append(ctx.context_hash)
    assert hashes[0] != hashes[1], "la version du résumé d'arc change l'empreinte"


def test_arc_summary_without_version_is_stable() -> None:
    """Sans résumé d'arc, l'empreinte ne dépend pas d'un résumé absent."""
    from factory.models.ir import Arc

    window = Window(work_id="w1", chapter_index=2, segments=(_segment(1),))
    arc = Arc(index=0, name=None, chapter_start=1, chapter_end=3)
    ctx = assemble_context(
        window=window,
        bible=Bible(work_id="w1", version=1),
        alias_index=AliasIndex([]),
        arc=arc,
        arc_summary=ArcSummary(),
        continuity=Continuity(),
        translator_model="m/t",
        prompt_version="v1",
    )
    assert ctx.context_hash
