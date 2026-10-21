"""Tests de la revue croisée : détection de collisions (fonction pure)."""

from __future__ import annotations

import json

from factory.models.bible import EntityType
from factory.prepass.nomenclature import NomenclatureDecision
from factory.prepass.reduce import ResolvedEntity
from factory.prepass.review import detect_collisions


def _council_stub(
    body: dict, target_of: dict[str, str], justification: str = "choix du conseil"
) -> str:
    """Réponse du conseil pour un lot de désaccords (une décision par désaccord).

    Le lot est lu dans la requête : le stub répond pour chaque `entity_id`
    transmis, comme le ferait le modèle.
    """
    payload = json.loads(body["messages"][1]["content"].split(":\n", 1)[1])
    return json.dumps(
        {
            "decisions": [
                {
                    "entity_id": item["entity_id"],
                    "target_form": target_of.get(item["entity_id"], item["entity_id"]),
                    "justification": justification,
                }
                for item in payload
            ]
        }
    )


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


async def _seed(session, work, entity_ids: list[str]) -> None:
    """Œuvre + entités persistées (FK d'`entities`/`term_decisions`, comme en prod).

    Les IDs sont ceux que le stub du juge renvoie dans ses verdicts.
    """
    from factory.db.orm import Entity as EntityRow
    from factory.db.orm import Work as WorkRow

    session.add(
        WorkRow(id=work.id, title="T", source_language="zh-s", target_language="fr")
    )
    await session.flush()
    for eid in entity_ids:
        session.add(
            EntityRow(id=eid, work_id=work.id, type="character", canonical_form=eid)
        )
    await session.flush()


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

async def test_review_judge_agree_no_council(session, tmp_path) -> None:
    """Verdict d'accord : aucun appel au conseil, aucune correction."""
    from factory.models.ir import Work
    from factory.prepass import review as review_mod
    from tests.helpers import build_stub_gateway, make_transport

    calls = {"judge": 0, "council": 0}

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "conseil" in system.lower() or "tranches" in system or "arbitre" in system:
            calls["council"] += 1
            return '{"target_form": "X", "justification": "ok"}'
        calls["judge"] += 1
        return '{"verdicts": [{"entity_id": "w1.e1", "agree": true}]}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    decisions = [_dec("甲", "Jia")]
    outcome = await review_mod.review_decisions(
        gateway,
        session,
        work,
        decisions,
        prompt_version="v1",
        reviewer_model="m",
        council_model="m",
    )
    assert calls["judge"] == 1
    assert calls["council"] == 0
    assert outcome.corrections == []
    assert outcome.remaining_collisions == []


async def test_review_disagreement_routes_to_council(session, tmp_path) -> None:
    """Désaccord du juge → conseil → correction persistée (append-only)."""
    from sqlalchemy import select

    from factory.db.orm import TermDecision
    from factory.models.ir import Work
    from factory.prepass import review as review_mod
    from tests.helpers import build_stub_gateway, make_transport

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "conseil" in system.lower() or "tranches" in system or "arbitre" in system:
            return _council_stub(body, {"w1.e1": "Jia corrige"})
        return (
            '{"verdicts": [{"entity_id": "w1.e1", "agree": false, '
            '"proposed_target_form": "Jia bis", "reason": "ambigu"}]}'
        )

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    decisions = [_dec("甲", "Jia")]
    await _seed(session, work, ["w1.e1"])
    outcome = await review_mod.review_decisions(
        gateway,
        session,
        work,
        decisions,
        prompt_version="v1",
        reviewer_model="m",
        council_model="m",
    )
    assert len(outcome.corrections) == 1
    assert outcome.corrections[0].target_form == "Jia corrige"
    assert outcome.corrections[0].auteur == "council"
    await session.commit()
    rows = (await session.execute(select(TermDecision))).scalars().all()
    assert len(rows) == 1
    assert rows[0].target_form == "Jia corrige"
    assert rows[0].auteur == "council"
    assert rows[0].version == 1


async def test_review_idempotent_no_duplicate_correction(session, tmp_path) -> None:
    """Revue re-jouée : la correction n'est pas dupliquée (append-only idempotent)."""
    from sqlalchemy import select

    from factory.db.orm import TermDecision
    from factory.models.ir import Work
    from factory.prepass import review as review_mod
    from tests.helpers import build_stub_gateway, make_transport

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "conseil" in system.lower() or "tranches" in system or "arbitre" in system:
            return _council_stub(body, {"w1.e1": "Jia corrige"}, "choix")
        return (
            '{"verdicts": [{"entity_id": "w1.e1", "agree": false, '
            '"proposed_target_form": "Jia bis", "reason": "ambigu"}]}'
        )

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    decisions = [_dec("甲", "Jia")]
    await _seed(session, work, ["w1.e1"])
    for _ in range(2):
        await review_mod.review_decisions(
            gateway,
            session,
            work,
            decisions,
            prompt_version="v1",
            reviewer_model="m",
            council_model="m",
        )
    await session.commit()
    rows = (await session.execute(select(TermDecision))).scalars().all()
    assert len(rows) == 1, "la même correction n'est pas réécrite"


async def test_review_collision_residual_reported(session, tmp_path) -> None:
    """Deux entités → même forme : la collision reste résiduelle sans correction."""
    from factory.models.ir import Work
    from factory.prepass import review as review_mod
    from tests.helpers import build_stub_gateway, make_transport

    def handler(model: str, body: dict) -> str:
        return '{"verdicts": []}'

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    decisions = [_dec("甲", "Jia"), _dec("乙", "Jia")]
    outcome = await review_mod.review_decisions(
        gateway,
        session,
        work,
        decisions,
        prompt_version="v1",
        reviewer_model="m",
        council_model="m",
    )
    assert len(outcome.remaining_collisions) == 1
    assert outcome.remaining_collisions[0].target_form == "Jia"



async def test_review_judge_chunked_and_progress_segments(
    session, tmp_path, monkeypatch
) -> None:
    """La relecture passe par lots bornés (timeout de la passerelle) avec paliers.

    Un seul lot de TOP_N décisions faisait déborder la génération du juge :
    chaque lot a sa clé d'idempotence et ses paliers de progression.
    """
    from factory.db import persist
    from factory.models.ir import Work
    from factory.prepass import review as review_mod
    from tests.helpers import build_stub_gateway, make_transport

    monkeypatch.setattr(review_mod, "JUDGE_CHUNK", 1)
    calls = {"n": 0}

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        assert "relecteur" in system
        calls["n"] += 1
        return '{"verdicts": [{"entity_id": "w1.e1", "agree": true}]}'

    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
    decisions = [_dec("甲", "Jia"), _dec("乙", "Yi"), _dec("丙", "Bing")]
    events: list[dict] = []

    async def collect(event: dict) -> None:
        events.append(dict(event))

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await review_mod.review_decisions(
        gateway,
        session,
        work,
        decisions,
        prompt_version="v1",
        reviewer_model="j",
        council_model="c",
        progress=collect,
    )
    assert calls["n"] == 3, "un appel par lot (JUDGE_CHUNK=1)"
    assert [v.entity_id for v in outcome.verdicts] == ["w1.e1", "w1.e1", "w1.e1"]
    assert not outcome.corrections

    judge_events = [e for e in events if e["message"] == "relecture des décisions" or "lot " in e["message"]]
    assert [(e["current"], e["total"]) for e in judge_events] == [(0, 3), (1, 3), (2, 3), (3, 3)]
    assert any(e["message"] == "arbitrage des désaccords" for e in events)
    assert events[-1] == {
        "phase": "revue",
        "current": 1,
        "total": 1,
        "message": "persistance des corrections",
    }


async def test_review_parallel_chunks_and_council_keep_order(
    session, session_factory, tmp_path, monkeypatch
) -> None:
    """Lots du juge et désaccords en parallèle : verdicts et corrections dans l'ordre.

    Le stub répond par la forme canonique lue dans chaque payload (insensible à
    l'ordre d'arrivée) : l'agrégation reste celle du mode séquentiel.
    """
    import json

    from factory.models.ir import Work
    from factory.prepass import review as review_mod
    from factory.prepass.reduce import entity_id
    from tests.helpers import build_stub_gateway, make_transport

    monkeypatch.setattr(review_mod, "JUDGE_CHUNK", 1)

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        if "conseil" in system.lower() or "tranches" in system or "arbitre" in system:
            payload = json.loads(user.split("Désaccords à trancher :\n")[1])
            return json.dumps(
                {
                    "decisions": [
                        {
                            "entity_id": item["entity_id"],
                            "target_form": f"C-{item['entity_id'][-4:]}",
                            "justification": "ok",
                        }
                        for item in payload
                    ]
                }
            )
        payload = json.loads(user.split("Décisions à relire :\n")[1])
        ent = payload[0]["entity_id"]
        return json.dumps(
            {
                "verdicts": [
                    {
                        "entity_id": ent,
                        "agree": False,
                        "proposed_target_form": "C",
                        "reason": "désaccord",
                    }
                ]
            }
        )

    work = Work(id="w1", title="T")
    ids = [entity_id("w1", "甲"), entity_id("w1", "乙"), entity_id("w1", "丙")]
    await _seed(session, work, ids)
    await session.commit()
    decisions = [_dec("甲", "Jia"), _dec("乙", "Yi"), _dec("丙", "Bing")]
    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    outcome = await review_mod.review_decisions(
        gateway,
        session,
        work,
        decisions,
        prompt_version="v1",
        reviewer_model="m",
        council_model="c",
        session_factory=session_factory,
    )
    assert [v.entity_id for v in outcome.verdicts] == ids, "verdicts dans l'ordre des lots"
    assert [c.entity_id for c in outcome.corrections] == ids, "corrections dans l'ordre des désaccords"
    assert all(c.auteur == "council" and c.target_form.startswith("C-") for c in outcome.corrections)


async def test_review_uses_reviewer_role(session, tmp_path) -> None:
    """La relecture de nomenclature passe par le rôle `reviewer`, pas `judge`.

    Le `judge` est un petit modèle dédié à la traduction (volume élevé, QA des
    fenêtres) ; la relecture de la bible relève du modèle le plus capable.
    """
    import json

    from sqlalchemy import select

    from factory.db.orm import LlmCall
    from factory.models.ir import Work
    from factory.prepass import review as review_mod
    from tests.helpers import build_stub_gateway, default_models, make_transport

    def handler(model: str, body: dict) -> str:
        return json.dumps({"verdicts": [{"entity_id": "w1.e1", "agree": True}]})

    models = default_models()
    gateway = build_stub_gateway(
        session, make_transport(handler), tmp_path, models=models
    )
    work = Work(id="w1", title="T")
    decisions = [_dec("甲", "Jia")]
    await review_mod.review_decisions(
        gateway,
        session,
        work,
        decisions,
        prompt_version="v1",
        reviewer_model=models.get("reviewer").spec,
        reviewer_role="reviewer",
        council_model=models.get("council").spec,
    )
    calls = (await session.execute(select(LlmCall))).scalars().all()
    assert calls, "appel LLM journalisé"
    assert {c.role for c in calls} == {"reviewer"}, "relecture hors du rôle `judge`"
    assert calls[0].model == models.get("reviewer").model
