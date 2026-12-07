"""Tests de la revue croisée : détection de collisions (fonction pure),
couverture complète, routage par risque et arbitrage (plan nommage N3)."""

from __future__ import annotations

import json

from factory.models.bible import EntityType
from factory.models.prepass import ReviewVerdict
from factory.prepass.nomenclature import NomenclatureDecision
from factory.prepass.reduce import ResolvedEntity, entity_id
from factory.prepass.review import detect_collisions


def _council_stub(
    body: dict, target_of: dict[str, str], justification: str = "choix du conseil"
) -> str:
    """Réponse du conseil pour un lot de points (une décision par point).

    Le lot est lu dans la requête : le stub répond pour chaque `entity_id`
    transmis, comme le ferait le modèle. Chaque décision déclare sa stratégie
    et sa confiance, exigées par le schéma (traçabilité alignée sur le namer).
    """
    payload = json.loads(body["messages"][1]["content"].split(":\n", 1)[1])
    return json.dumps(
        {
            "decisions": [
                {
                    "entity_id": item["entity_id"],
                    "target_form": target_of.get(item["entity_id"], item["entity_id"]),
                    "strategie": "translate",
                    "confidence": 0.9,
                    "justification": justification,
                }
                for item in payload
            ]
        }
    )


def _dec(
    zh: str,
    fr: str,
    *,
    type_: EntityType = EntityType.CHARACTER,
    strategie: str = "s",
    confidence: float | None = None,
    frequency: int = 1,
    mechanical_form: str | None = None,
) -> NomenclatureDecision:
    ent = ResolvedEntity(
        canonical_form=zh,
        type=type_,
        first_chapter=1,
        revealed_at_chapter=1,
        frequency=frequency,
        chapters=[1],
    )
    return NomenclatureDecision(
        entity=ent,
        target_form=fr,
        strategie=strategie,
        justification="j",
        confidence=confidence,
        mechanical_form=mechanical_form,
    )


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
            return (
                '{"target_form": "X", "strategie": "translate", '
                '"confidence": 0.9, "justification": "ok"}'
            )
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

    eid = entity_id("w1", "甲")

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "conseil" in system.lower() or "tranches" in system or "arbitre" in system:
            return _council_stub(body, {eid: "Jia corrige"})
        return (
            '{"verdicts": [{"entity_id": "' + eid + '", "agree": false, '
            '"proposed_target_form": "Jia bis", "reason": "ambigu"}]}'
        )

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    decisions = [_dec("甲", "Jia")]
    await _seed(session, work, [eid])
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
    assert outcome.corrections[0].strategie == "council : translate"
    assert outcome.corrections[0].confidence == 0.9
    assert outcome.corrections[0].valid_from_chapter == 1
    await session.commit()
    rows = (await session.execute(select(TermDecision))).scalars().all()
    assert len(rows) == 1
    assert rows[0].target_form == "Jia corrige"
    assert rows[0].auteur == "council"
    assert rows[0].version == 1
    assert rows[0].strategie == "council : translate"
    assert rows[0].confidence == 0.9
    assert rows[0].valid_from_chapter == 1
    assert rows[0].valid_to_chapter is None
    assert rows[0].justification == "choix du conseil"
    assert rows[0].origin_work_id is None
    assert rows[0].origin_ref_id is None


def test_council_schema_requires_strategy_and_confidence() -> None:
    """Une décision du conseil sans stratégie ni confiance est invalide au schéma."""
    import pytest
    from pydantic import ValidationError

    from factory.models.prepass import CouncilVerdict

    with pytest.raises(ValidationError):
        CouncilVerdict(entity_id="w1.e1", target_form="Jia")
    with pytest.raises(ValidationError):
        CouncilVerdict(entity_id="w1.e1", target_form="Jia", strategie="translate")
    with pytest.raises(ValidationError):
        CouncilVerdict(
            entity_id="w1.e1", target_form="Jia", strategie="translate", confidence=None
        )
    # Stratégie hors vocabulaire : refusée, jamais persistée telle quelle.
    with pytest.raises(ValidationError):
        CouncilVerdict(
            entity_id="w1.e1", target_form="Jia", strategie="identity", confidence=0.9
        )
    valid = CouncilVerdict(
        entity_id="w1.e1", target_form="Jia", strategie="translate", confidence=0.9
    )
    assert valid.strategie == "translate"
    assert valid.confidence == 0.9


async def test_persist_corrections_rejects_untraced_council(session) -> None:
    """La persistance refuse une décision council sans stratégie ni confiance."""
    import pytest

    from factory.models.ir import Work
    from factory.prepass.review import Correction, persist_corrections

    work = Work(id="w1", title="T")
    with pytest.raises(ValueError, match="sans stratégie ni confiance"):
        await persist_corrections(
            session,
            work,
            [Correction(entity_id="w1.e1", target_form="Jia", justification="j", auteur="council")],
        )
    with pytest.raises(ValueError, match="sans stratégie ni confiance"):
        await persist_corrections(
            session,
            work,
            [
                Correction(
                    entity_id="w1.e1",
                    target_form="Jia",
                    justification="j",
                    auteur="council",
                    strategie="council : translate",
                )
            ],
        )
    # Confiance hors bornes : refusée aussi (défense en profondeur).
    with pytest.raises(ValueError, match="sans stratégie ni confiance"):
        await persist_corrections(
            session,
            work,
            [
                Correction(
                    entity_id="w1.e1",
                    target_form="Jia",
                    justification="j",
                    auteur="council",
                    strategie="council : translate",
                    confidence=1.5,
                )
            ],
        )


def test_corrections_for_source_less_verdict_degrades_safely() -> None:
    """Verdict hors périmètre : jamais de correction council non tracée.

    Sans décision source, aucune stratégie n'est dérivable : une proposition du
    relecteur est ignorée, une décision du conseil garde sa propre traçabilité
    (valid_from inconnu, résolu plus tard depuis l'entité en base).
    """
    from factory.models.prepass import CouncilVerdict
    from factory.prepass.review import Arbitration, ReviewVerdict, _corrections_for

    verdict = ReviewVerdict(
        entity_id="w1.e1",
        agree=False,
        proposed_target_form="Jia bis",
        reason="ambigu",
    )
    arbitration = Arbitration(verdict, None, ["désaccord du relecteur"])
    assert _corrections_for([arbitration], {}) == []

    decided = CouncilVerdict(
        entity_id="w1.e1",
        target_form="Jia",
        strategie="translate",
        confidence=0.8,
    )
    out = _corrections_for([arbitration], {"w1.e1": decided})
    assert len(out) == 1
    assert out[0].strategie == "council : translate"
    assert out[0].confidence == 0.8
    assert out[0].valid_from_chapter is None, "chapitre résolu depuis l'entité en base"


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
    assert any(e["message"] == "arbitrage du conseil" for e in events)
    assert events[-1] == {
        "phase": "revue",
        "current": 1,
        "total": 1,
        "message": "persistance des corrections",
        "task": {"current": 1, "total": 1, "unit": "calls", "label": "review"},
    }


async def test_review_parallel_chunks_and_council_keep_order(
    session, session_factory, tmp_path, monkeypatch
) -> None:
    """Lots du juge et points du conseil en parallèle : ordre déterministe.

    Le tri de la revue est `(-fréquence, forme canonique)` (couverture N3) :
    à fréquences égales l'ordre est l'ordre des formes canoniques (丙 < 乙 < 甲).
    Le stub répond par la forme canonique lue dans chaque payload (insensible à
    l'ordre d'arrivée) : l'agrégation reste celle du mode séquentiel.
    """
    import json

    from factory.models.ir import Work
    from factory.prepass import review as review_mod
    from tests.helpers import build_stub_gateway, make_transport

    monkeypatch.setattr(review_mod, "JUDGE_CHUNK", 1)

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        if "conseil" in system.lower() or "tranches" in system or "arbitre" in system:
            payload = json.loads(user.split("Points à trancher :\n")[1])
            return json.dumps(
                {
                    "decisions": [
                        {
                            "entity_id": item["entity_id"],
                            "target_form": f"C-{item['entity_id'][-4:]}",
                            "strategie": "translate",
                            "confidence": 0.9,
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
    ids = [entity_id("w1", "丙"), entity_id("w1", "乙"), entity_id("w1", "甲")]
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
    assert [v.entity_id for v in outcome.verdicts] == ids, "verdicts dans l'ordre trié"
    assert [c.entity_id for c in outcome.corrections] == ids, "corrections dans l'ordre des points"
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


# --- N3 : couverture complète, payload enrichi, routage par risque ------------


def test_needs_council_truth_table() -> None:
    """Table de vérité du routage (D-N6) : chaque motif saisit le conseil seul.

    Le seuil de confiance est lu depuis `Settings` quand il n'est pas passé
    (défaut 0.6, fixé avant mesure le 27/10/2026).
    """
    from factory.config import Settings
    from factory.prepass.review import needs_council

    assert Settings().naming_confidence_threshold == 0.6
    agree = ReviewVerdict(entity_id="w1.e1", agree=True)
    # Accord simple : jamais le conseil.
    assert not needs_council(agree, _dec("甲", "Jia"))
    # (i) Désaccord avec proposition (comportement historique).
    assert needs_council(
        ReviewVerdict(entity_id="w1.e1", agree=False, proposed_target_form="Jia bis"),
        _dec("甲", "Jia"),
    )
    # (ii) `keep` sur un type commun non confirmé — même en cas d'accord.
    keep_faction = _dec("青云宗", "Qingyun", type_=EntityType.FACTION, strategie="namer : keep")
    assert needs_council(agree, keep_faction)
    confirmed = ReviewVerdict(entity_id="w1.e1", agree=True, confirm_keep=True)
    assert not needs_council(confirmed, keep_faction)
    # Un personnage n'est pas un type commun : le keep y est conventionnel.
    assert not needs_council(agree, _dec("甲", "Jia", strategie="namer : keep"))
    # Une stratégie mécanique n'est jamais un keep.
    assert not needs_council(agree, _dec("甲", "Jia", strategie="pinyin (nom de famille d'abord)"))
    # (iii) Confiance sous le seuil ; une décision mécanique (None) ne route jamais.
    assert needs_council(agree, _dec("甲", "Jia", confidence=0.4))
    assert not needs_council(agree, _dec("甲", "Jia", confidence=0.9))
    assert not needs_council(agree, _dec("甲", "Jia", confidence=None))
    assert needs_council(agree, _dec("甲", "Jia", confidence=0.59))
    assert not needs_council(agree, _dec("甲", "Jia", confidence=0.6))
    # Seuil explicite : la décision à 0.4 n'est plus routée.
    assert not needs_council(agree, _dec("甲", "Jia", confidence=0.4), threshold=0.2)
    # (iv) Collision résiduelle, même d'accord.
    assert needs_council(agree, _dec("甲", "Jia"), in_collision=True)
    # (v) Incohérence d'entité composée (entité englobante), même d'accord.
    assert needs_council(agree, _dec("甲", "Jia"), in_composite=True)


def _policy(**overrides: str) -> dict[str, str]:
    """Politique normalisée : `auto` partout, catégories surchargées."""
    from factory.translation_policy import default_policy

    return {**default_policy(), **overrides}


def test_policy_keep_routes_until_source_form_is_chosen() -> None:
    """(vi) `keep` : stratégie `keep` **et** forme source exigées (D-N10).

    Une conservation tracée n'existe que si la forme cible est la forme source ;
    toute autre stratégie (translate, transliterate, hybrid) contredit le choix.
    """
    from factory.prepass.review import _council_reasons, needs_council

    agree = ReviewVerdict(entity_id="w1.e1", agree=True)
    policy = _policy(characters="keep")
    # Stratégie `keep` + forme cible = forme source : rien à arbitrer.
    assert not needs_council(
        agree, _dec("甲", "甲", strategie="namer : keep"), policy=policy
    )
    assert not needs_council(agree, _dec("甲", "甲", strategie="keep"), policy=policy)
    # Stratégie `keep` mais forme cible différente de la source : violation.
    assert needs_council(
        agree, _dec("甲", "Jia", strategie="namer : keep"), policy=policy
    )
    assert (
        _council_reasons(
            agree,
            _dec("甲", "Jia", strategie="namer : keep"),
            in_collision=False,
            threshold=0.6,
            policy=policy,
        )
        == ["politique de noms : conservation exigée"]
    )
    # Chaque autre stratégie contredit la conservation explicite.
    for strategie in ("translate", "transliterate", "hybrid"):
        assert needs_council(
            agree,
            _dec("甲", "甲", strategie=strategie),
            policy=policy,
        ), strategie


def test_policy_translate_accepts_translate_and_hybrid_only() -> None:
    """(vi) `translate` : seules `translate` et `hybrid` respectent le choix.

    `keep` et `transliterate` violent une politique de traduction explicite.
    """
    from factory.prepass.review import needs_council

    agree = ReviewVerdict(entity_id="w1.e1", agree=True)
    policy = _policy(characters="translate")
    for strategie in ("keep", "transliterate"):
        assert needs_council(
            agree,
            _dec("甲", "Jia", strategie=f"namer : {strategie}"),
            policy=policy,
        ), strategie
    for strategie in ("translate", "hybrid"):
        assert not needs_council(
            agree,
            _dec("甲", "Jia", strategie=f"namer : {strategie}"),
            policy=policy,
        ), strategie


def test_policy_applies_to_entity_category_only() -> None:
    """La politique d'une catégorie ne contraint pas les autres types."""
    from factory.prepass.review import needs_council

    agree = ReviewVerdict(entity_id="w1.e1", agree=True)
    policy = _policy(places="translate")
    # Une organisation (faction) n'est pas un lieu : aucune contrainte.
    assert not needs_council(
        agree,
        _dec("青云宗", "Qingyun", type_=EntityType.FACTION, strategie="namer : transliterate"),
        policy=policy,
    )
    # Le lieu, lui, est soumis à la traduction exigée.
    assert needs_council(
        agree,
        _dec("Aldervale", "Aldervale", type_=EntityType.PLACE, strategie="namer : transliterate"),
        policy=policy,
    )


def test_policy_auto_adds_no_reason() -> None:
    """`auto` ne contraint pas le routage (D-N10)."""
    from factory.prepass.review import _council_reasons, needs_council

    agree = ReviewVerdict(entity_id="w1.e1", agree=True)
    policy = _policy(characters="auto")
    for strategie in ("keep", "translate", "transliterate", "hybrid"):
        decision = _dec("甲", "Jia", strategie=strategie)
        assert not needs_council(agree, decision, policy=policy), strategie
        reasons = _council_reasons(
            agree, decision, in_collision=False, threshold=0.6, policy=policy
        )
        assert not any(reason.startswith("politique de noms") for reason in reasons)


def test_policy_meaningful_routes_ambiguous_strategies_to_council() -> None:
    """`meaningful` : « le nom porte-t-il un sens ? » est un jugement (D-N10).

    Une translittération, un hybride ou une conservation sur une catégorie
    contraignable laisse la question ouverte : le conseil tranche. Une décision
    déjà traduite n'a rien à arbitrer.
    """
    from factory.prepass.review import _council_reasons, needs_council

    agree = ReviewVerdict(entity_id="w1.e1", agree=True)
    policy = _policy(characters="meaningful")
    for strategie in ("transliterate", "hybrid", "keep"):
        decision = _dec("甲", "Jia", strategie=f"namer : {strategie}")
        assert needs_council(agree, decision, policy=policy), strategie
        assert (
            _council_reasons(
                agree, decision, in_collision=False, threshold=0.6, policy=policy
            )
            == ["politique de noms : sens du nom à arbitrer"]
        ), strategie
    # Stratégie nue (hors préfixe namer) : même règle.
    assert needs_council(
        agree, _dec("甲", "Jia", strategie="transliterate"), policy=policy
    )
    # Une traduction tranche déjà la question du sens : aucun arbitrage.
    assert not needs_council(
        agree,
        _dec("甲", "Jia", strategie="namer : translate"),
        policy=policy,
    )


def test_policy_meaningful_ignores_unmapped_types() -> None:
    """Les types hors personnages/organisations/lieux restent sans politique.

    `value_for_entity` rend `auto` pour un objet, une technique ou un titre :
    `meaningful` ne les route pas (seule la conservation à risque historique
    peut les concerner, motif (`ii`) indépendant de la politique).
    """
    from factory.prepass.review import needs_council

    agree = ReviewVerdict(entity_id="w1.e1", agree=True)
    policy = _policy(characters="meaningful")
    for type_ in (EntityType.ITEM, EntityType.TECHNIQUE, EntityType.TITLE):
        for strategie in ("transliterate", "hybrid"):
            assert not needs_council(
                agree,
                _dec("甲", "Jia", type_=type_, strategie=f"namer : {strategie}"),
                policy=policy,
            ), (type_, strategie)


def test_policy_reasons_are_additive_and_after_existing_ones() -> None:
    """Les motifs de politique s'ajoutent après les motifs historiques.

    Un désaccord de relecteur **et** une violation de politique produisent les
    deux motifs, dans l'ordre historique puis politique.
    """
    from factory.prepass.review import _council_reasons

    verdict = ReviewVerdict(
        entity_id="w1.e1", agree=False, proposed_target_form="Jia bis", reason="ambigu"
    )
    reasons = _council_reasons(
        verdict,
        _dec("甲", "Jia", strategie="namer : keep"),
        in_collision=False,
        threshold=0.6,
        policy=_policy(characters="translate"),
    )
    assert reasons == ["désaccord du relecteur", "politique de noms : traduction exigée"]


def test_policy_unknown_or_partial_value_falls_back_to_auto() -> None:
    """Valeur inconnue ou catégorie absente : dégradation sûre vers `auto`.

    `_policy_reasons` passe par `value_for_entity`, qui normalise la politique :
    une politique brute illisible ne contraint rien (aucune exception).
    """
    from factory.prepass.review import needs_council

    agree = ReviewVerdict(entity_id="w1.e1", agree=True)
    decision = _dec("甲", "Jia", strategie="namer : keep")
    assert not needs_council(agree, decision, policy={"characters": "bogus"})
    assert not needs_council(agree, decision, policy={})
    # Catégorie absente de la politique : `auto` pour les personnages.
    assert not needs_council(agree, decision, policy={"places": "translate"})


def test_no_policy_preserves_backward_compatible_routing() -> None:
    """Sans politique (`None`), le routage est identique à l'historique.

    `None` et une politique entièrement `auto` n'ajoutent aucun motif ; une
    décision auparavant non routée le reste.
    """
    from factory.prepass.review import _council_reasons, needs_council

    agree = ReviewVerdict(entity_id="w1.e1", agree=True)
    decision = _dec("甲", "Jia", strategie="namer : keep")
    assert not needs_council(agree, decision)
    assert not needs_council(agree, decision, policy=None)
    assert not needs_council(agree, decision, policy=_policy())
    assert _council_reasons(
        agree, decision, in_collision=False, threshold=0.6
    ) == _council_reasons(
        agree, decision, in_collision=False, threshold=0.6, policy=None
    )


def test_review_payload_carries_full_decision() -> None:
    """Payload relecteur enrichi (N3) : stratégie, confiance, forme mécanique.

    L'empreinte du lot en dépend (invariant 6) : deux décisions ne différant
    que par la confiance sont relues séparément.
    """
    from factory.prepass import review as review_mod

    mechanical = _dec(
        "林黛玉",
        "Lin Daiyu",
        strategie="pinyin (nom de famille d'abord)",
        mechanical_form="Lin Daiyu",
    )
    editorial = _dec(
        "Aldervale",
        "Val-d'Aulne",
        type_=EntityType.PLACE,
        strategie="namer : translate",
        confidence=0.75,
    )
    payload = review_mod._decisions_payload("w1", [mechanical, editorial])
    assert payload[0]["strategie"] == "pinyin (nom de famille d'abord)"
    assert payload[0]["confidence"] is None
    assert payload[0]["mechanical_form"] == "Lin Daiyu", "décision mécanique : la forme produite"
    assert payload[1]["confidence"] == 0.75
    assert payload[1]["mechanical_form"] is None, "décision éditoriale : pas de forme mécanique"
    assert payload[1]["justification"], "la justification du namer reste fournie (vrai raisonnement)"
    low = review_mod._decisions_digest("w1", [_dec("甲", "Jia", confidence=0.4)])
    high = review_mod._decisions_digest("w1", [_dec("甲", "Jia", confidence=0.9)])
    assert low != high, "la confiance entre dans l'empreinte (invariant 6)"


async def test_review_covers_all_decisions(session, tmp_path) -> None:
    """Couverture complète (N3) : plus de plafond de 200 — tout est relu.

    205 décisions relues par lots de `JUDGE_CHUNK` (6 appels), verdicts dans
    l'ordre de fréquence décroissante, aucun appel au conseil (tout est d'accord).
    """
    from factory.models.ir import Work
    from factory.prepass import review as review_mod
    from tests.helpers import build_stub_gateway, make_transport

    calls = {"reviewer": 0, "council": 0}

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "conseil" in system.lower() or "tranches" in system or "arbitre" in system:
            calls["council"] += 1
            return '{"decisions": []}'
        calls["reviewer"] += 1
        payload = json.loads(body["messages"][1]["content"].split("Décisions à relire :\n")[1])
        return json.dumps(
            {"verdicts": [{"entity_id": item["entity_id"], "agree": True} for item in payload]}
        )

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    decisions = [_dec(f"甲{i:03d}", f"Jia{i:03d}", frequency=250 - i) for i in range(205)]
    outcome = await review_mod.review_decisions(
        gateway,
        session,
        work,
        decisions,
        prompt_version="v1",
        reviewer_model="m",
        council_model="m",
    )
    assert calls["reviewer"] == 6, "205 décisions / lots de 40 : 6 appels, aucun plafond"
    assert calls["council"] == 0
    assert len(outcome.verdicts) == 205, "toutes les décisions sont relues"
    assert [v.entity_id for v in outcome.verdicts] == [
        entity_id("w1", f"甲{i:03d}") for i in range(205)
    ], "ordre de fréquence décroissante"
    assert outcome.corrections == []
    assert outcome.remaining_collisions == []


async def test_review_max_decisions_caps_by_frequency(session, tmp_path) -> None:
    """Borne de coût (`review_max_decisions`) : les plus fréquentes d'abord, visible."""
    from factory.models.ir import Work
    from factory.prepass import review as review_mod
    from tests.helpers import build_stub_gateway, make_transport

    reviewed: list[list[str]] = []

    def handler(model: str, body: dict) -> str:
        payload = json.loads(body["messages"][1]["content"].split("Décisions à relire :\n")[1])
        reviewed.append([item["canonical_form"] for item in payload])
        return json.dumps(
            {"verdicts": [{"entity_id": item["entity_id"], "agree": True} for item in payload]}
        )

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    decisions = [
        _dec("甲", "Jia", frequency=1),
        _dec("乙", "Yi", frequency=9),
        _dec("丙", "Bing", frequency=5),
    ]
    events: list[dict] = []

    async def collect(event: dict) -> None:
        events.append(dict(event))

    outcome = await review_mod.review_decisions(
        gateway,
        session,
        work,
        decisions,
        prompt_version="v1",
        reviewer_model="m",
        council_model="m",
        max_decisions=2,
        progress=collect,
    )
    assert reviewed == [["乙", "丙"]], "seules les deux décisions les plus fréquentes"
    assert outcome.verdicts[0].entity_id == entity_id("w1", "乙")
    assert outcome.corrections == []
    assert events[0]["message"].startswith("relecture plafonnée à 2 décision(s)")


async def test_review_keep_on_common_type_routes_even_when_agreed(session, tmp_path) -> None:
    """(ii) `keep` non confirmé sur une faction : le conseil tranche malgré l'accord."""
    from factory.models.ir import Work
    from factory.prepass import review as review_mod
    from tests.helpers import build_stub_gateway, make_transport

    council_payloads: list[list[dict]] = []

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "conseil" in system.lower() or "tranches" in system or "arbitre" in system:
            council_payloads.append(json.loads(body["messages"][1]["content"].split(":\n", 1)[1]))
            return _council_stub(body, {entity_id("w1", "Red Company"): "Compagnie Rouge"})
        payload = json.loads(body["messages"][1]["content"].split("Décisions à relire :\n")[1])
        return json.dumps(
            {"verdicts": [{"entity_id": item["entity_id"], "agree": True} for item in payload]}
        )

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    eid = entity_id("w1", "Red Company")
    await _seed(session, work, [eid])
    decision = _dec(
        "Red Company", "Red Company", type_=EntityType.FACTION,
        strategie="namer : keep", confidence=0.9,
    )
    outcome = await review_mod.review_decisions(
        gateway,
        session,
        work,
        [decision],
        prompt_version="v1",
        reviewer_model="m",
        council_model="m",
    )
    assert len(outcome.corrections) == 1
    assert outcome.corrections[0].entity_id == eid
    assert outcome.corrections[0].target_form == "Compagnie Rouge"
    assert outcome.corrections[0].auteur == "council"
    assert council_payloads[0][0]["motifs"] == ["conservation non confirmée (keep)"]


async def test_review_policy_violation_routes_when_reviewer_agrees(session, tmp_path) -> None:
    """(vi) Politique `translate` violée : le conseil tranche malgré l'accord.

    Le relecteur approuve une translittération, mais la politique explicite du
    travail exige une traduction : le motif est objectif et additif.
    """
    from factory.models.ir import Work
    from factory.prepass import review as review_mod
    from tests.helpers import build_stub_gateway, make_transport

    council_payloads: list[list[dict]] = []
    eid = entity_id("w1", "甲")

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "conseil" in system.lower() or "tranches" in system or "arbitre" in system:
            council_payloads.append(json.loads(body["messages"][1]["content"].split(":\n", 1)[1]))
            return _council_stub(body, {eid: "Jia traduit"})
        payload = json.loads(body["messages"][1]["content"].split("Décisions à relire :\n")[1])
        return json.dumps(
            {"verdicts": [{"entity_id": item["entity_id"], "agree": True} for item in payload]}
        )

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(
        id="w1",
        title="T",
        translation_policy=_policy(characters="translate"),
    )
    await _seed(session, work, [eid])
    decision = _dec("甲", "Jia", strategie="namer : transliterate", confidence=0.9)
    outcome = await review_mod.review_decisions(
        gateway,
        session,
        work,
        [decision],
        prompt_version="v1",
        reviewer_model="m",
        council_model="m",
    )
    assert len(outcome.corrections) == 1
    assert outcome.corrections[0].target_form == "Jia traduit"
    assert council_payloads[0][0]["motifs"] == ["politique de noms : traduction exigée"]


async def test_review_policy_and_disagreement_reasons_are_additive(session, tmp_path) -> None:
    """Désaccord **et** violation de politique : les deux motifs sont transmis."""
    from factory.models.ir import Work
    from factory.prepass import review as review_mod
    from tests.helpers import build_stub_gateway, make_transport

    council_payloads: list[list[dict]] = []
    eid = entity_id("w1", "甲")

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "conseil" in system.lower() or "tranches" in system or "arbitre" in system:
            council_payloads.append(json.loads(body["messages"][1]["content"].split(":\n", 1)[1]))
            return _council_stub(body, {eid: "Jia traduit"})
        payload = json.loads(body["messages"][1]["content"].split("Décisions à relire :\n")[1])
        return json.dumps(
            {
                "verdicts": [
                    {
                        "entity_id": item["entity_id"],
                        "agree": False,
                        "proposed_target_form": "Jia autre",
                        "reason": "ambigu",
                    }
                    for item in payload
                ]
            }
        )

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(
        id="w1",
        title="T",
        translation_policy=_policy(characters="translate"),
    )
    await _seed(session, work, [eid])
    decision = _dec("甲", "Jia", strategie="namer : keep", confidence=0.9)
    outcome = await review_mod.review_decisions(
        gateway,
        session,
        work,
        [decision],
        prompt_version="v1",
        reviewer_model="m",
        council_model="m",
    )
    assert len(outcome.corrections) == 1
    assert council_payloads[0][0]["motifs"] == [
        "désaccord du relecteur",
        "politique de noms : traduction exigée",
    ]


async def test_review_confirmed_keep_skips_council(session, tmp_path) -> None:
    """`confirm_keep` explicite : le conseil n'est pas saisi (accord informé)."""
    from factory.models.ir import Work
    from factory.prepass import review as review_mod
    from tests.helpers import build_stub_gateway, make_transport

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        assert "conseil" not in system.lower(), "le conseil ne doit pas être saisi"
        payload = json.loads(body["messages"][1]["content"].split("Décisions à relire :\n")[1])
        return json.dumps(
            {
                "verdicts": [
                    {"entity_id": item["entity_id"], "agree": True, "confirm_keep": True}
                    for item in payload
                ]
            }
        )

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    decision = _dec(
        "Red Company", "Red Company", type_=EntityType.FACTION,
        strategie="namer : keep", confidence=0.9,
    )
    outcome = await review_mod.review_decisions(
        gateway,
        session,
        work,
        [decision],
        prompt_version="v1",
        reviewer_model="m",
        council_model="m",
    )
    assert outcome.corrections == []
    assert outcome.remaining_collisions == []


async def test_review_low_confidence_routes_to_council(session, tmp_path) -> None:
    """(iii) Confiance 0.4 sous le seuil : routage même d'accord (hors keep)."""
    from factory.models.ir import Work
    from factory.prepass import review as review_mod
    from tests.helpers import build_stub_gateway, make_transport

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "conseil" in system.lower() or "tranches" in system or "arbitre" in system:
            return _council_stub(body, {entity_id("w1", "Gareth"): "Gareth d'Aldervale"})
        payload = json.loads(body["messages"][1]["content"].split("Décisions à relire :\n")[1])
        return json.dumps(
            {"verdicts": [{"entity_id": item["entity_id"], "agree": True} for item in payload]}
        )

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    eid = entity_id("w1", "Gareth")
    await _seed(session, work, [eid])
    decision = _dec("Gareth", "Gareth", confidence=0.4)
    outcome = await review_mod.review_decisions(
        gateway,
        session,
        work,
        [decision],
        prompt_version="v1",
        reviewer_model="m",
        council_model="m",
    )
    assert len(outcome.corrections) == 1
    assert outcome.corrections[0].target_form == "Gareth d'Aldervale"
    assert outcome.corrections[0].auteur == "council"


async def test_review_collision_resolved_by_council(session, tmp_path) -> None:
    """(iv) Collision : le conseil la reçoit comme point à trancher et la résout."""
    from factory.models.ir import Work
    from factory.prepass import review as review_mod
    from tests.helpers import build_stub_gateway, make_transport

    council_payloads: list[list[dict]] = []
    eid_jia, eid_yi = entity_id("w1", "甲"), entity_id("w1", "乙")

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "conseil" in system.lower() or "tranches" in system or "arbitre" in system:
            council_payloads.append(json.loads(body["messages"][1]["content"].split(":\n", 1)[1]))
            return _council_stub(
                body, {eid_jia: "Jia l'Ancien", eid_yi: "Jia le Jeune"}
            )
        payload = json.loads(body["messages"][1]["content"].split("Décisions à relire :\n")[1])
        return json.dumps(
            {"verdicts": [{"entity_id": item["entity_id"], "agree": True} for item in payload]}
        )

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    await _seed(session, work, [eid_jia, eid_yi])
    decisions = [_dec("甲", "Jia", frequency=2), _dec("乙", "Jia", frequency=1)]
    outcome = await review_mod.review_decisions(
        gateway,
        session,
        work,
        decisions,
        prompt_version="v1",
        reviewer_model="m",
        council_model="m",
    )
    assert len(outcome.corrections) == 2, "chaque entité en collision est re-tranchée"
    assert outcome.remaining_collisions == [], "collision résolue (B5 résiduel)"
    forms = {c.entity_id: c.target_form for c in outcome.corrections}
    assert forms == {eid_jia: "Jia l'Ancien", eid_yi: "Jia le Jeune"}
    items = {item["entity_id"]: item for item in council_payloads[0]}
    assert items[eid_jia]["collision_with"] == ["乙"], "contexte de collision transmis"
    assert "collision de forme cible" in items[eid_jia]["motifs"]


async def test_review_collision_left_identical_is_justified(session, tmp_path) -> None:
    """Le conseil peut laisser une identité délibérée : elle reste, justifiée.

    Le conseil re-tranche les deux entités vers la **même** forme : la collision
    subsiste mais porte la justification du conseil — c'est une identité
    délibérée, plus une collision anonyme.
    """
    from factory.models.ir import Work
    from factory.prepass import review as review_mod
    from tests.helpers import build_stub_gateway, make_transport

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "conseil" in system.lower() or "tranches" in system or "arbitre" in system:
            payload = json.loads(body["messages"][1]["content"].split(":\n", 1)[1])
            return json.dumps(
                {
                    "decisions": [
                        {
                            "entity_id": item["entity_id"],
                            "target_form": "Jia",
                            "strategie": "keep",
                            "confidence": 0.9,
                            "justification": "Identité délibérée.",
                        }
                        for item in payload
                    ]
                }
            )
        payload = json.loads(body["messages"][1]["content"].split("Décisions à relire :\n")[1])
        return json.dumps(
            {"verdicts": [{"entity_id": item["entity_id"], "agree": True} for item in payload]}
        )

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    eid_jia, eid_yi = entity_id("w1", "甲"), entity_id("w1", "乙")
    await _seed(session, work, [eid_jia, eid_yi])
    decisions = [_dec("甲", "Jia", frequency=2), _dec("乙", "Jia", frequency=1)]
    outcome = await review_mod.review_decisions(
        gateway,
        session,
        work,
        decisions,
        prompt_version="v1",
        reviewer_model="m",
        council_model="m",
    )
    assert len(outcome.corrections) == 2
    assert all(c.target_form == "Jia" for c in outcome.corrections), "identité délibérée"
    assert len(outcome.remaining_collisions) == 1
    remaining = outcome.remaining_collisions[0]
    assert remaining.target_form == "Jia"
    assert remaining.justification is not None
    assert "Identité délibérée" in remaining.justification


async def test_review_routed_item_without_council_decision_stays(session, tmp_path) -> None:
    """Point routé mais non tranché par le conseil : aucun changement, aucune forme vide."""
    from factory.models.ir import Work
    from factory.prepass import review as review_mod
    from tests.helpers import build_stub_gateway, make_transport

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "conseil" in system.lower() or "tranches" in system or "arbitre" in system:
            return '{"decisions": []}'
        payload = json.loads(body["messages"][1]["content"].split("Décisions à relire :\n")[1])
        return json.dumps(
            {"verdicts": [{"entity_id": item["entity_id"], "agree": True} for item in payload]}
        )

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    decision = _dec(
        "Red Company", "Red Company", type_=EntityType.FACTION,
        strategie="namer : keep", confidence=0.9,
    )
    outcome = await review_mod.review_decisions(
        gateway,
        session,
        work,
        [decision],
        prompt_version="v1",
        reviewer_model="m",
        council_model="m",
    )
    assert outcome.corrections == [], "jamais de correction vide (dégradation sûre)"
    assert outcome.remaining_collisions == []


# --- N4 : cohérence des entités composées (signal mécanique) ------------------


def _composite_decisions() -> list[NomenclatureDecision]:
    """Corpus en→fr : la taverne **sur** le lac, formes cibles divergentes.

    Stratégies et confiances saines : le seul motif de routage possible est
    l'incohérence d'entité composée (v) — aucun autre motif ne doit interférer.
    """
    lake = ResolvedEntity(
        canonical_form="Rusty Lake",
        type=EntityType.PLACE,
        first_chapter=1,
        revealed_at_chapter=1,
        frequency=9,
        chapters=[1],
    )
    tavern = ResolvedEntity(
        canonical_form="Rusty Lake Tavern",
        type=EntityType.PLACE,
        first_chapter=1,
        revealed_at_chapter=1,
        frequency=5,
        chapters=[1],
    )
    return [
        NomenclatureDecision(
            entity=lake,
            target_form="Lac Rouillé",
            strategie="namer : translate",
            justification="j",
            confidence=0.9,
        ),
        NomenclatureDecision(
            entity=tavern,
            target_form="Taverne de Rusty Lake",
            strategie="namer : translate",
            justification="j",
            confidence=0.9,
        ),
    ]


def test_composite_digest_covers_issues() -> None:
    """L'empreinte composite entre dans la clé du lot (invariant 6)."""
    from factory.prepass import composition
    from factory.prepass.review import _composite_digest

    issue = composition.CompositeIssue(
        entity_long="w1.tavern",
        entity_short="w1.lake",
        alias_long="Rusty Lake Tavern",
        alias_short="Rusty Lake",
        target_long="Taverne de Rusty Lake",
        target_short="Lac Rouillé",
    )
    empty = _composite_digest([])
    assert _composite_digest([issue]) != empty
    assert _composite_digest([issue]) == _composite_digest([issue])
    assert empty == _composite_digest([])


async def test_review_composite_injected_and_routed(session, tmp_path) -> None:
    """(v) Incohérence composée : injectée au relecteur par ID, routée au conseil
    même d'accord, résolue par une correction cohérente."""
    from factory.models.ir import Work
    from factory.prepass import review as review_mod
    from tests.helpers import build_stub_gateway, make_transport

    lake_eid = entity_id("w1", "Rusty Lake")
    tavern_eid = entity_id("w1", "Rusty Lake Tavern")
    reviewer_users: list[str] = []
    council_payloads: list[list[dict]] = []

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "conseil" in system.lower() or "tranches" in system or "arbitre" in system:
            council_payloads.append(json.loads(body["messages"][1]["content"].split(":\n", 1)[1]))
            return _council_stub(body, {tavern_eid: "Taverne du Lac Rouillé"})
        user = body["messages"][1]["content"]
        reviewer_users.append(user)
        payload = json.loads(user.split("Décisions à relire :\n")[1])
        return json.dumps(
            {"verdicts": [{"entity_id": item["entity_id"], "agree": True} for item in payload]}
        )

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T", source_language="en", target_language="fr")
    await _seed(session, work, [lake_eid, tavern_eid])
    outcome = await review_mod.review_decisions(
        gateway,
        session,
        work,
        _composite_decisions(),
        prompt_version="v1",
        reviewer_model="m",
        council_model="m",
    )

    # Injection au relecteur : section dédiée, IDs stables et formes cibles.
    composite_section = json.loads(
        reviewer_users[0]
        .split("Incohérences d'entités composées détectées : ")[1]
        .split("\n")[0]
    )
    assert composite_section == [
        {
            "entite_longue": tavern_eid,
            "alias_long": "Rusty Lake Tavern",
            "forme_cible_longue": "Taverne de Rusty Lake",
            "entite_courte": lake_eid,
            "alias_court": "Rusty Lake",
            "forme_cible_courte": "Lac Rouillé",
        }
    ]
    # Routage : seule l'englobante est saisie, motif unique, matière complète.
    assert len(council_payloads) == 1
    items = {item["entity_id"]: item for item in council_payloads[0]}
    assert set(items) == {tavern_eid}, "seule l'entité englobante est routée"
    assert items[tavern_eid]["motifs"] == ["incohérence d'entité composée"]
    assert items[tavern_eid]["composite_with"] == [
        {
            "entity_id": lake_eid,
            "canonical_form": "Rusty Lake",
            "forme_cible": "Lac Rouillé",
            "alias_long": "Rusty Lake Tavern",
            "alias_court": "Rusty Lake",
        }
    ]
    # La correction du conseil rétablit la cohérence : plus d'incohérence résiduelle.
    assert [c.entity_id for c in outcome.corrections] == [tavern_eid]
    assert outcome.corrections[0].target_form == "Taverne du Lac Rouillé"
    assert outcome.remaining_composite_issues == []


async def test_review_composite_left_unresolved_remains(session, tmp_path) -> None:
    """Point composé non tranché : l'incohérence reste et reste visible.

    Jamais de réécriture automatique (D-N7) : sans décision du conseil, la
    forme divergente subsiste et `remaining_composite_issues` la porte —
    un run suivant la représente au conseil.
    """
    from factory.models.ir import Work
    from factory.prepass import review as review_mod
    from tests.helpers import build_stub_gateway, make_transport

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "conseil" in system.lower() or "tranches" in system or "arbitre" in system:
            return '{"decisions": []}'
        user = body["messages"][1]["content"]
        payload = json.loads(user.split("Décisions à relire :\n")[1])
        return json.dumps(
            {"verdicts": [{"entity_id": item["entity_id"], "agree": True} for item in payload]}
        )

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    lake_eid = entity_id("w1", "Rusty Lake")
    tavern_eid = entity_id("w1", "Rusty Lake Tavern")
    work = Work(id="w1", title="T", source_language="en", target_language="fr")
    await _seed(session, work, [lake_eid, tavern_eid])
    outcome = await review_mod.review_decisions(
        gateway,
        session,
        work,
        _composite_decisions(),
        prompt_version="v1",
        reviewer_model="m",
        council_model="m",
    )
    assert outcome.corrections == []
    assert len(outcome.remaining_composite_issues) == 1
    issue = outcome.remaining_composite_issues[0]
    assert issue.entity_long == tavern_eid
    assert issue.entity_short == lake_eid
    assert issue.target_short == "Lac Rouillé"


async def test_review_decision_report_only_agrees_without_writing(session, tmp_path) -> None:
    """Aperçu de relecture : verdict borné, aucune décision écrite (D-N8)."""
    from sqlalchemy import select

    from factory.db.orm import TermDecision
    from factory.models.ir import Work
    from factory.prepass import review as review_mod
    from tests.helpers import build_stub_gateway, make_transport

    def handler(model: str, body: dict) -> str:
        payload = json.loads(body["messages"][1]["content"].split("Décisions à relire :\n")[1])
        return json.dumps(
            {"verdicts": [{"entity_id": item["entity_id"], "agree": True} for item in payload]}
        )

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    eid = entity_id("w1", "甲")
    await _seed(session, work, [eid])
    await session.commit()
    decision = _dec("甲", "Jia")

    review = await review_mod.review_decision(
        gateway,
        session,
        work,
        decision,
        all_decisions=[decision],
        prompt_version="v1",
        reviewer_model="m",
        council_model="m",
    )
    assert review.agree is True
    assert review.reviewer_model == "m"
    assert review.llm_call_id is not None
    assert review.council_target_form is None
    rows = (await session.execute(select(TermDecision))).scalars().all()
    assert rows == [], "aucune décision écrite par l'aperçu"


async def test_review_decision_returns_council_but_never_persists(session, tmp_path) -> None:
    """Le conseil peut trancher, mais l'aperçu ne persiste jamais sa correction."""
    from sqlalchemy import select

    from factory.db.orm import TermDecision
    from factory.models.ir import Work
    from factory.prepass import review as review_mod
    from tests.helpers import build_stub_gateway, make_transport

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "conseil" in system.lower() or "tranches" in system or "arbitre" in system:
            payload = json.loads(body["messages"][1]["content"].split(":\n", 1)[1])
            return json.dumps(
                {
                    "decisions": [
                        {
                            "entity_id": item["entity_id"],
                            "target_form": "Jia corrige",
                            "strategie": "translate",
                            "confidence": 0.9,
                            "justification": "sens retenu",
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
                        "proposed_target_form": "Jia bis",
                        "reason": "ambigu",
                    }
                    for item in payload
                ]
            }
        )

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    eid = entity_id("w1", "甲")
    await _seed(session, work, [eid])
    await session.commit()
    decision = _dec("甲", "Jia")

    review = await review_mod.review_decision(
        gateway,
        session,
        work,
        decision,
        all_decisions=[decision],
        prompt_version="v1",
        reviewer_model="m",
        council_model="m",
    )
    assert review.agree is False
    assert review.council_target_form == "Jia corrige"
    assert review.council_justification == "sens retenu"
    rows = (await session.execute(select(TermDecision))).scalars().all()
    assert rows == [], "la correction du conseil reste un avis (D-N8)"


async def test_review_decision_collision_uses_full_bible_table(session, tmp_path) -> None:
    """La collision est détectée contre la table complète, pas le seul point relu.

    La décision modifiée reprend la forme cible d'une autre entité : même si le
    relecteur approuve, le conseil est saisi (motif collision) et sa correction
    reste un avis, jamais persistée.
    """
    from sqlalchemy import select

    from factory.db.orm import TermDecision
    from factory.models.ir import Work
    from factory.prepass import review as review_mod
    from tests.helpers import build_stub_gateway, make_transport

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "conseil" in system.lower() or "tranches" in system or "arbitre" in system:
            payload = json.loads(body["messages"][1]["content"].split(":\n", 1)[1])
            return json.dumps(
                {
                    "decisions": [
                        {
                            "entity_id": item["entity_id"],
                            "target_form": "Yi distinct",
                            "strategie": "translate",
                            "confidence": 0.9,
                            "justification": "collision résolue",
                        }
                        for item in payload
                    ]
                }
            )
        payload = json.loads(body["messages"][1]["content"].split("Décisions à relire :\n")[1])
        return json.dumps(
            {"verdicts": [{"entity_id": item["entity_id"], "agree": True} for item in payload]}
        )

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T")
    eid_jia = entity_id("w1", "甲")
    eid_yi = entity_id("w1", "乙")
    await _seed(session, work, [eid_jia, eid_yi])
    await session.commit()
    other = _dec("甲", "Jia", frequency=2)
    modified = NomenclatureDecision(
        entity=_dec("乙", "Yi", frequency=1).entity,
        target_form="Jia",
        strategie="namer : translate",
        justification="forme reprise",
        confidence=0.9,
    )

    review = await review_mod.review_decision(
        gateway,
        session,
        work,
        modified,
        all_decisions=[other, modified],
        prompt_version="v1",
        reviewer_model="m",
        council_model="m",
    )
    assert review.agree is True
    assert review.council_target_form == "Yi distinct"
    rows = (await session.execute(select(TermDecision))).scalars().all()
    assert rows == []


async def test_review_composite_consistent_not_routed(session, tmp_path) -> None:
    """Formes cohérentes (« Lac Rouillé » ⊂ « Taverne du Lac Rouillé ») : ni
    section injectée, ni appel au conseil."""
    from factory.models.ir import Work
    from factory.prepass import review as review_mod
    from tests.helpers import build_stub_gateway, make_transport

    council_calls = {"n": 0}
    reviewer_users: list[str] = []

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "conseil" in system.lower() or "tranches" in system or "arbitre" in system:
            council_calls["n"] += 1
            return '{"decisions": []}'
        user = body["messages"][1]["content"]
        reviewer_users.append(user)
        payload = json.loads(user.split("Décisions à relire :\n")[1])
        return json.dumps(
            {"verdicts": [{"entity_id": item["entity_id"], "agree": True} for item in payload]}
        )

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    work = Work(id="w1", title="T", source_language="en", target_language="fr")
    decisions = _composite_decisions()
    decisions[1] = NomenclatureDecision(
        entity=decisions[1].entity,
        target_form="Taverne du Lac Rouillé",
        strategie=decisions[1].strategie,
        justification=decisions[1].justification,
        confidence=decisions[1].confidence,
    )
    outcome = await review_mod.review_decisions(
        gateway,
        session,
        work,
        decisions,
        prompt_version="v1",
        reviewer_model="m",
        council_model="m",
    )
    assert "Incohérences d'entités composées détectées" not in reviewer_users[0]
    assert council_calls["n"] == 0, "composé cohérent : rien à arbitrer"
    assert outcome.corrections == []
    assert outcome.remaining_composite_issues == []
