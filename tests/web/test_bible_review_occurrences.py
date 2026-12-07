"""Aperçu de relecture (rapport seul) et occurrences source d'une entité (W3/W6).

Les deux fonctions sont en lecture seule : la relecture ne persiste aucune
décision (D-N8), les occurrences ne font que lire les segments source. Les
tests couvrent les bornes, l'ancrage des extraits, la pagination par chapitre,
la provenance de traduction et les erreurs HTTP.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest_asyncio
from sqlalchemy import delete, func, select

from factory.db import persist
from factory.db.orm import Alias as AliasRow
from factory.db.orm import AuditLog, Translation
from factory.db.orm import Entity as EntityRow
from factory.db.orm import LlmCall as LlmCallRow
from factory.db.orm import LlmRole as LlmRoleRow
from factory.db.orm import TermDecision as TermDecisionRow
from factory.db.orm import Work as WorkRow
from factory.models.ir import Arc, Chapter, Segment, SegmentType, Work, segment_id, source_hash
from factory.orchestration.manager import JobManager
from factory.prepass.reduce import entity_id
from factory.web.app import create_app
from tests.helpers import build_stub_gateway, make_transport
from tests.web.conftest import login, make_user, seed_llm_config

LIN = "林黛玉"
LIN_ID = entity_id("w1", LIN)
LUO = "洛阳城"
LUO_ID = entity_id("w1", LUO)
GHOST = "孤影"
GHOST_ID = entity_id("w1", GHOST)
PCT = "A%B"
PCT_ID = entity_id("w1", PCT)
YI = "乙"
YI_ID = entity_id("w1", YI)
MECH = "孙悟空"
MECH_ID = entity_id("w1", MECH)


def _make_work() -> Work:
    def seg(chapter: int, index: int, text: str) -> Segment:
        return Segment(
            id=segment_id("w1", chapter, index),
            chapter_index=chapter,
            index=index,
            source_text=text,
            source_hash=source_hash(text),
            char_count=len(text),
            type=SegmentType.NARRATION,
        )

    return Work(
        id="w1",
        title="Test",
        chapters=[
            Chapter(
                index=1,
                title="Chapitre 1",
                segments=[
                    seg(1, 0, "林黛玉走在路上，黛玉想起林妹妹。"),
                    seg(1, 1, "他看见林黛玉。"),
                    seg(1, 2, "黛玉笑了。"),
                ],
            ),
            Chapter(
                index=2,
                title="Chapitre 2",
                segments=[
                    seg(2, 0, "林黛玉来到洛阳城。"),
                    seg(2, 1, "林妹妹离开。"),
                    seg(2, 2, "黛玉离开。"),
                ],
            ),
            Chapter(
                index=3,
                title="Chapitre 3",
                segments=[seg(3, 0, "林黛玉归来。")],
            ),
            Chapter(
                index=4,
                title="Chapitre 4",
                segments=[
                    seg(4, 0, "Le code AxB est différent."),
                    seg(4, 1, "Le code A%B est exact."),
                ],
            ),
        ],
        arcs=[Arc(index=0, chapter_start=1, chapter_end=4)],
    )


async def _seed_corpus(factory: Any) -> None:
    async with factory() as session:
        await persist.save_work(session, _make_work())
        session.add_all(
            [
                EntityRow(
                    id=LIN_ID, work_id="w1", type="character",
                    canonical_form=LIN, first_chapter=1,
                ),
                EntityRow(
                    id=LUO_ID, work_id="w1", type="place",
                    canonical_form=LUO, first_chapter=2,
                ),
                EntityRow(
                    id=GHOST_ID, work_id="w1", type="character",
                    canonical_form=GHOST, first_chapter=1,
                ),
                EntityRow(
                    id=PCT_ID, work_id="w1", type="character",
                    canonical_form=PCT, first_chapter=4,
                ),
                EntityRow(
                    id=YI_ID, work_id="w1", type="character",
                    canonical_form=YI, first_chapter=1,
                ),
                EntityRow(
                    id=MECH_ID, work_id="w1", type="character",
                    canonical_form=MECH, first_chapter=1,
                ),
                AliasRow(entity_id=LIN_ID, alias_form=LIN, frequency=10),
                AliasRow(entity_id=LIN_ID, alias_form="黛玉", frequency=6),
                # Alias daté : seule la forme « 林妹妹 » du chapitre 1 est valable.
                AliasRow(
                    entity_id=LIN_ID, alias_form="林妹妹", frequency=3,
                    from_chapter=1, to_chapter=1,
                ),
                AliasRow(entity_id=LUO_ID, alias_form=LUO, frequency=2),
                # Forme contenant un joker SQL : `autoescape` doit la traiter
                # littéralement (sinon « A%B » matcherait aussi « AxB »).
                AliasRow(entity_id=PCT_ID, alias_form=PCT, frequency=1),
                TermDecisionRow(
                    entity_id=LIN_ID,
                    target_form="Lin Daiyu",
                    strategie="namer : transliterate",
                    justification="décision humaine existante",
                    version=1,
                    auteur="human",
                ),
                TermDecisionRow(
                    entity_id=YI_ID,
                    target_form="Yi",
                    strategie="namer : translate",
                    justification="autre entité",
                    version=1,
                    auteur="nomenclature",
                ),
                TermDecisionRow(
                    entity_id=MECH_ID,
                    target_form="Sun Wukong",
                    strategie="pinyin (nom de famille d'abord)",
                    justification="décision mécanique",
                    version=1,
                    auteur="nomenclature",
                ),
                Translation(
                    segment_id=segment_id("w1", 1, 0),
                    attempt=1,
                    texte="Traduction acceptée",
                    context_hash="h1",
                    idempotency_key="tr-1",
                    model="m",
                    prompt_version="v3",
                    bible_version=1,
                    status="accepted",
                ),
                Translation(
                    segment_id=segment_id("w1", 1, 1),
                    attempt=1,
                    texte="Traduction signalée",
                    context_hash="h2",
                    idempotency_key="tr-2",
                    model="m",
                    prompt_version="v3",
                    bible_version=1,
                    status="flagged",
                ),
                Translation(
                    segment_id=segment_id("w1", 2, 0),
                    attempt=1,
                    texte="Brouillon non publié",
                    context_hash="h3",
                    idempotency_key="tr-3",
                    model="m",
                    prompt_version="v3",
                    bible_version=1,
                    status="draft",
                ),
                Translation(
                    segment_id=segment_id("w1", 1, 2),
                    attempt=1,
                    texte="Ancienne traduction",
                    context_hash="h4",
                    idempotency_key="tr-4a",
                    model="m",
                    prompt_version="v3",
                    bible_version=1,
                    status="accepted",
                ),
                Translation(
                    segment_id=segment_id("w1", 1, 2),
                    attempt=2,
                    texte="Traduction la plus récente",
                    context_hash="h4",
                    idempotency_key="tr-4b",
                    model="m",
                    prompt_version="v3",
                    bible_version=1,
                    status="accepted",
                ),
            ]
        )
        await session.commit()


class Harness:
    def __init__(self, app: Any, session_factory: Any) -> None:
        self.app = app
        self.session_factory = session_factory

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://testserver"
        )


@asynccontextmanager
async def harness(
    engine: Any,
    tmp_path: Any,
    handler: Callable[[str, dict], Any],
    *,
    seed_roles: bool = True,
) -> AsyncIterator[Harness]:
    from sqlalchemy.ext.asyncio import async_sessionmaker

    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    transport = make_transport(handler)

    async def gateway_factory(run_id: str) -> Any:
        return build_stub_gateway(
            None,
            transport,
            tmp_path,
            run_id=run_id,
            max_attempts=1,
            retry_base_delay_s=0.0,
        )

    manager = JobManager(
        session_factory, gateway_factory=gateway_factory, poll_interval=0.05
    )
    app = create_app(session_factory, cookie_secure=False, orchestrator=manager)
    if seed_roles:
        await seed_llm_config(session_factory)
    async with app.router.lifespan_context(app):
        await _seed_corpus(session_factory)
        yield Harness(app, session_factory)


def _never_called(model: str, body: dict) -> Any:
    raise AssertionError(f"appel LLM inattendu ({model})")


async def _occurrences(
    harness: Harness, entity: str, **params: Any
) -> dict[str, Any]:
    client = harness.client()
    async with client:
        await login(client, "admin", "admin")
        response = await client.get(
            f"/api/works/w1/bible/entities/{entity}/occurrences", params=params
        )
    assert response.status_code == 200, response.text
    return response.json()


@pytest_asyncio.fixture
async def occurrence_harness(engine, tmp_path) -> AsyncIterator[Harness]:
    async with harness(engine, tmp_path, _never_called) as h:
        yield h


async def test_occurrences_order_anchors_and_titles(occurrence_harness: Harness) -> None:
    """Ordre chapitre/segment, ancres relatives à l'extrait, titres de chapitre."""
    payload = await _occurrences(occurrence_harness, LIN_ID)
    assert payload["entity_id"] == LIN_ID
    assert payload["canonical_form"] == LIN
    assert payload["total"] == 6
    assert payload["truncated"] is False
    # « 林妹妹 » daté au chapitre 1 seulement : l'occurrence du chapitre 2 est exclue.
    assert [(item["chapter_index"], item["segment_index"]) for item in payload["items"]] == [
        (1, 0),
        (1, 1),
        (1, 2),
        (2, 0),
        (2, 2),
        (3, 0),
    ]
    for item in payload["items"]:
        assert item["excerpt"][item["match_start"] : item["match_end"]] == item["form"]
    assert payload["items"][0]["chapter_title"] == "Chapitre 1"
    assert payload["items"][3]["chapter_title"] == "Chapitre 2"
    assert {item["form"] for item in payload["items"]} == {LIN, "黛玉"}


async def test_occurrences_total_cap_sets_truncated(
    occurrence_harness: Harness, monkeypatch
) -> None:
    """Le comptage s'arrête au plafond et `truncated` le signale."""
    import factory.bible.occurrences as occurrences_mod

    monkeypatch.setattr(occurrences_mod, "OCCURRENCE_TOTAL_CAP", 2)
    payload = await _occurrences(occurrence_harness, LIN_ID)
    assert payload["total"] == 2
    assert payload["truncated"] is True
    assert len(payload["items"]) == 2


async def test_occurrences_scan_cap_sets_truncated(
    occurrence_harness: Harness, monkeypatch
) -> None:
    """Le nombre de lignes préfiltrées lues est plafonné (`truncated`)."""
    import factory.bible.occurrences as occurrences_mod

    monkeypatch.setattr(occurrences_mod, "_OCCURRENCE_BATCH", 1)
    monkeypatch.setattr(occurrences_mod, "OCCURRENCE_SCAN_CAP", 1)
    payload = await _occurrences(occurrence_harness, LIN_ID)
    assert payload["truncated"] is True
    assert payload["total"] == 1


async def test_occurrences_prefilter_autoescapes_special_forms(
    occurrence_harness: Harness, monkeypatch
) -> None:
    """Le préfiltre SQL traite `%` littéralement (pas un joker).

    `AxB` précède `A%B` et le budget de lecture vaut une ligne : sans
    `autoescape`, le LIKE élargi chargerait `AxB` en premier, l'automate le
    rejetterait, et `A%B` ne serait jamais atteint. Le test prouve donc le
    préfiltre, pas seulement la confirmation.
    """
    import factory.bible.occurrences as occurrences_mod

    monkeypatch.setattr(occurrences_mod, "_OCCURRENCE_BATCH", 1)
    monkeypatch.setattr(occurrences_mod, "OCCURRENCE_SCAN_CAP", 1)
    payload = await _occurrences(occurrence_harness, PCT_ID)
    assert payload["total"] == 1
    assert payload["truncated"] is False
    assert [item["segment_id"] for item in payload["items"]] == [segment_id("w1", 4, 1)]
    assert payload["items"][0]["form"] == PCT
    assert payload["items"][0]["excerpt"][
        payload["items"][0]["match_start"] : payload["items"][0]["match_end"]
    ] == PCT


async def test_occurrences_does_not_require_translator_role(engine, tmp_path) -> None:
    """La lecture source ne dépend d'aucun rôle LLM (pas de `translator` requis)."""
    async with harness(engine, tmp_path, _never_called, seed_roles=False) as h:
        payload = await _occurrences(h, LIN_ID)
    assert payload["total"] == 6
    assert payload["items"][0]["form"] == LIN


async def test_occurrences_per_chapter_limit(occurrence_harness: Harness) -> None:
    """`per_chapter` borne les exemples par chapitre avant pagination."""
    payload = await _occurrences(occurrence_harness, LIN_ID, per_chapter=1)
    assert payload["total"] == 3
    assert [item["chapter_index"] for item in payload["items"]] == [1, 2, 3]


async def test_occurrences_pagination_and_max_chars(occurrence_harness: Harness) -> None:
    """Pagination stable et extrait borné, ancres toujours valides."""
    first = await _occurrences(occurrence_harness, LIN_ID, limit=2)
    second = await _occurrences(occurrence_harness, LIN_ID, limit=2, offset=2)
    assert [item["segment_id"] for item in first["items"]] == [
        segment_id("w1", 1, 0),
        segment_id("w1", 1, 1),
    ]
    assert [item["segment_id"] for item in second["items"]] == [
        segment_id("w1", 1, 2),
        segment_id("w1", 2, 0),
    ]
    narrowed = await _occurrences(occurrence_harness, LIN_ID, max_chars=10)
    for item in narrowed["items"]:
        assert len(item["excerpt"]) <= 10
        assert item["excerpt"][item["match_start"] : item["match_end"]] == item["form"]
    # `max_chars` plus court que la forme : l'extrait vaut la forme seule
    # (l'ancre prime sur la borne de contexte).
    tiny = await _occurrences(occurrence_harness, LIN_ID, max_chars=1)
    for item in tiny["items"]:
        assert item["excerpt"] == item["form"]
        assert item["excerpt"][item["match_start"] : item["match_end"]] == item["form"]
    beyond = await _occurrences(occurrence_harness, LIN_ID, offset=100)
    assert beyond["total"] == 6
    assert beyond["items"] == []


async def test_occurrences_translation_and_untranslated(
    occurrence_harness: Harness,
) -> None:
    """Traduction finale (accepted/flagged) jointe, jamais le brouillon."""
    payload = await _occurrences(occurrence_harness, LIN_ID)
    by_segment = {item["segment_id"]: item for item in payload["items"]}
    accepted = by_segment[segment_id("w1", 1, 0)]
    assert accepted["translation_status"] == "accepted"
    assert accepted["translation_text"] == "Traduction acceptée"
    assert by_segment[segment_id("w1", 1, 1)]["translation_status"] == "flagged"
    assert (
        by_segment[segment_id("w1", 2, 0)]["translation_text"] is None
    ), "brouillon ignoré"
    assert by_segment[segment_id("w1", 3, 0)]["translation_status"] is None
    latest = by_segment[segment_id("w1", 1, 2)]
    assert latest["translation_status"] == "accepted"
    assert latest["translation_text"] == "Traduction la plus récente"


async def test_occurrences_entity_filter_and_empty(occurrence_harness: Harness) -> None:
    """Le matching est filtré sur l'entité ; une entité sans alias ni surface est vide."""
    place = await _occurrences(occurrence_harness, LUO_ID)
    assert place["total"] == 1
    assert [item["form"] for item in place["items"]] == [LUO]
    ghost = await _occurrences(occurrence_harness, GHOST_ID)
    assert ghost["total"] == 0
    assert ghost["items"] == []


async def test_occurrences_unknown_entity_404(occurrence_harness: Harness) -> None:
    client = occurrence_harness.client()
    async with client:
        await login(client, "admin", "admin")
        response = await client.get(
            "/api/works/w1/bible/entities/inconnu/occurrences"
        )
    assert response.status_code == 404


async def _review(
    harness: Harness,
    body: dict[str, Any] | None = None,
    *,
    entity_id: str = LIN_ID,
) -> httpx.Response:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        return await client.post(
            f"/api/works/w1/bible/entities/{entity_id}/review",
            headers=headers,
            json=body or {},
        )


def _reviewer_agree(model: str, body: dict) -> str:
    payload = json.loads(body["messages"][1]["content"].split("Décisions à relire :\n")[1])
    return json.dumps(
        {"verdicts": [{"entity_id": item["entity_id"], "agree": True} for item in payload]}
    )


def _reviewer_disagree(model: str, body: dict) -> str:
    payload = json.loads(body["messages"][1]["content"].split("Décisions à relire :\n")[1])
    return json.dumps(
        {
            "verdicts": [
                {
                    "entity_id": item["entity_id"],
                    "agree": False,
                    "proposed_target_form": "Lin Daiyu corrigé",
                    "reason": "translittération discutable",
                }
                for item in payload
            ]
        }
    )


def _council_correction(model: str, body: dict) -> str:
    payload = json.loads(body["messages"][1]["content"].split(":\n", 1)[1])
    return json.dumps(
        {
            "decisions": [
                {
                    "entity_id": item["entity_id"],
                    "target_form": "Lin Daiyu, la Perle",
                    "strategie": "translate",
                    "confidence": 0.9,
                    "justification": "le nom porte un sens",
                }
                for item in payload
            ]
        }
    )


async def test_review_agrees_and_does_not_write(engine, tmp_path) -> None:
    """Le relecteur approuve : verdict rendu, décision humaine intacte, aucun écrit."""
    async with harness(engine, tmp_path, _reviewer_agree) as h:
        before = await _decision_count(h)
        response = await _review(h, {"target_form": "Lin Daiyu", "strategie": "namer : translate"})
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["entity_id"] == LIN_ID
        assert payload["agree"] is True
        assert payload["council_target_form"] is None
        assert "m/reviewer" in payload["reviewer_model"]
        assert payload["llm_call_id"] is not None
        assert await _decision_count(h) == before, "aucune décision écrite (D-N8)"
        async with h.session_factory() as session:
            row = (
                await session.execute(
                    select(TermDecisionRow).where(TermDecisionRow.entity_id == LIN_ID)
                )
            ).scalar_one()
            assert row.auteur == "human"
            assert row.target_form == "Lin Daiyu"
            audit = (
                await session.execute(
                    select(AuditLog).where(AuditLog.action == "bible.term_review")
                )
            ).scalar_one()
            assert audit.entity_id == LIN_ID
            assert audit.detail["llm_call_id"] == payload["llm_call_id"]
            call = await session.get(LlmCallRow, payload["llm_call_id"])
            assert call is not None, "la ligne llm_calls est committée (provenance)"
            assert call.role in {"reviewer", "judge"}
            assert call.prompt_version


async def test_review_council_correction_is_advisory_only(engine, tmp_path) -> None:
    """Le conseil tranche : sa forme est rendue, jamais persistée."""

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "conseil" in system.lower() or "tranches" in system or "arbitre" in system:
            return _council_correction(model, body)
        return _reviewer_disagree(model, body)

    async with harness(engine, tmp_path, handler) as h:
        before = await _decision_count(h)
        response = await _review(h, {"target_form": "Lin", "strategie": "namer : transliterate"})
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["agree"] is False
        assert payload["proposed_target_form"] == "Lin Daiyu corrigé"
        assert payload["council_target_form"] == "Lin Daiyu, la Perle"
        assert payload["council_justification"] == "le nom porte un sens"
        assert await _decision_count(h) == before
        async with h.session_factory() as session:
            forms = (
                await session.execute(select(TermDecisionRow.target_form))
            ).scalars().all()
        assert "Lin Daiyu" in forms, "la décision courante reste intacte"
        assert "Lin Daiyu, la Perle" not in forms, "la correction reste un avis (D-N8)"


async def test_review_meaningful_policy_routes_to_council(engine, tmp_path) -> None:
    """La politique `meaningful` du projet entre dans le routage de l'aperçu.

    Une translittération sur un personnage laisse ouverte la question du sens :
    même si le relecteur approuve, le conseil est saisi. Sa correction reste un
    avis, et la décision humaine n'est pas réécrite.
    """

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "conseil" in system.lower() or "tranches" in system or "arbitre" in system:
            return _council_correction(model, body)
        return _reviewer_agree(model, body)

    async with harness(engine, tmp_path, handler) as h:
        async with h.session_factory() as session:
            work = await session.get(WorkRow, "w1")
            assert work is not None
            work.translation_policy = {"characters": "meaningful"}
            await session.commit()
        response = await _review(h, {"strategie": "namer : transliterate"})
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["agree"] is True
        assert payload["council_target_form"] == "Lin Daiyu, la Perle"
        async with h.session_factory() as session:
            row = (
                await session.execute(
                    select(TermDecisionRow).where(TermDecisionRow.entity_id == LIN_ID)
                )
            ).scalar_one()
        assert row.auteur == "human"
        assert row.target_form == "Lin Daiyu"
        assert row.strategie == "namer : transliterate"


async def test_review_override_collision_uses_full_bible_table(engine, tmp_path) -> None:
    """Une forme saisie qui collisionne avec une autre entité route au conseil.

    La collision est détectée contre la table complète de la bible (l'autre
    entité n'est pas dans la requête), et rien n'est écrit.
    """

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "conseil" in system.lower() or "tranches" in system or "arbitre" in system:
            return _council_correction(model, body)
        return _reviewer_agree(model, body)

    async with harness(engine, tmp_path, handler) as h:
        before = await _decision_count(h)
        response = await _review(h, {"target_form": "Yi"})
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["agree"] is True
        assert payload["council_target_form"] == "Lin Daiyu, la Perle"
        assert await _decision_count(h) == before, "la collision n'écrit rien"
        async with h.session_factory() as session:
            lin = (
                await session.execute(
                    select(TermDecisionRow).where(TermDecisionRow.entity_id == LIN_ID)
                )
            ).scalar_one()
            yi = (
                await session.execute(
                    select(TermDecisionRow).where(TermDecisionRow.entity_id == YI_ID)
                )
            ).scalar_one()
        assert lin.target_form == "Lin Daiyu"
        assert yi.target_form == "Yi"


async def test_review_mechanical_decision_passes_candidate(engine, tmp_path) -> None:
    """Une décision mécanique courante garde son candidat mécanique.

    Une forme éditée à la main devient éditoriale : le candidat mécanique
    disparaît (le relecteur ne juge pas une forme qui ne serait pas celle du
    profil).
    """
    captured: dict[str, Any] = {}

    def handler(model: str, body: dict) -> str:
        payload = json.loads(body["messages"][1]["content"].split("Décisions à relire :\n")[1])
        captured["decision"] = payload[0]
        return json.dumps(
            {"verdicts": [{"entity_id": item["entity_id"], "agree": True} for item in payload]}
        )

    async with harness(engine, tmp_path, handler) as h:
        response = await _review(h, {}, entity_id=MECH_ID)
        assert response.status_code == 200, response.text
        assert captured["decision"]["mechanical_form"] is not None
        captured.clear()
        response = await _review(h, {"target_form": "Sun Wukong"}, entity_id=MECH_ID)
        assert response.status_code == 200, response.text
        assert captured["decision"]["mechanical_form"] is None


async def test_review_without_current_decision_400(engine, tmp_path) -> None:
    async with harness(engine, tmp_path, _never_called) as h:
        client = h.client()
        async with client:
            headers = await login(client, "admin", "admin")
            response = await client.post(
                f"/api/works/w1/bible/entities/{GHOST_ID}/review",
                headers=headers,
                json={},
            )
        assert response.status_code == 400


async def test_review_unknown_entity_404(engine, tmp_path) -> None:
    async with harness(engine, tmp_path, _never_called) as h:
        client = h.client()
        async with client:
            headers = await login(client, "admin", "admin")
            response = await client.post(
                "/api/works/w1/bible/entities/inconnu/review",
                headers=headers,
                json={},
            )
        assert response.status_code == 404


async def test_review_requires_csrf(engine, tmp_path) -> None:
    """L'aperçu est une action d'écriture d'audit : CSRF exigé."""
    async with harness(engine, tmp_path, _reviewer_agree) as h:
        client = h.client()
        async with client:
            await login(client, "admin", "admin")
            response = await client.post(
                f"/api/works/w1/bible/entities/{LIN_ID}/review", json={}
            )
        assert response.status_code == 403


async def test_occurrences_viewer_review_editor_only(engine, tmp_path) -> None:
    """Occurrences lisibles par un `reader`, aperçu réservé à `editor`."""
    async with harness(engine, tmp_path, _never_called) as h:
        await make_user(h.app, "reader1", "readerpass1", "reader")
        client = h.client()
        async with client:
            headers = await login(client, "reader1", "readerpass1")
            occurrences = await client.get(
                f"/api/works/w1/bible/entities/{LIN_ID}/occurrences"
            )
            assert occurrences.status_code == 200
            review = await client.post(
                f"/api/works/w1/bible/entities/{LIN_ID}/review",
                headers=headers,
                json={},
            )
            assert review.status_code == 403


async def test_review_llm_failure_502(engine, tmp_path) -> None:
    def handler(model: str, body: dict) -> str:
        raise RuntimeError("backend indisponible")

    async with harness(engine, tmp_path, handler) as h:
        response = await _review(h, {})
        assert response.status_code == 502


async def test_review_falls_back_to_judge_when_reviewer_missing(engine, tmp_path) -> None:
    """Sans rôle `reviewer`, la relecture utilise `judge` (configuration cible)."""
    async with harness(engine, tmp_path, _reviewer_agree) as h:
        await _delete_role(h, "reviewer")
        response = await _review(h, {"target_form": "Lin Daiyu"})
        assert response.status_code == 200, response.text
        model_name = response.json()["reviewer_model"]
        assert "m/judge" in model_name
        assert "m/reviewer" not in model_name


async def test_review_missing_council_role_409(engine, tmp_path) -> None:
    """Le conseil est requis par l'aperçu : son absence est un 409 explicite."""
    async with harness(engine, tmp_path, _reviewer_agree) as h:
        await _delete_role(h, "council")
        response = await _review(h, {})
        assert response.status_code == 409


async def _delete_role(h: Harness, role: str) -> None:
    async with h.session_factory() as session:
        await session.execute(delete(LlmRoleRow).where(LlmRoleRow.role == role))
        await session.commit()


async def _decision_count(h: Harness) -> int:
    async with h.session_factory() as session:
        total = await session.scalar(select(func.count(TermDecisionRow.id)))
    return int(total or 0)


async def _alias_count(h: Harness) -> int:
    async with h.session_factory() as session:
        total = await session.scalar(select(func.count(AliasRow.id)))
    return int(total or 0)


async def _quality(harness: Harness, work_id: str = "w1") -> httpx.Response:
    client = harness.client()
    async with client:
        await login(client, "admin", "admin")
        return await client.get(f"/api/works/{work_id}/bible/quality")


async def test_quality_reports_alias_unused_read_only(
    occurrence_harness: Harness,
) -> None:
    """L'audit signale un alias sans occurrence, avec compteurs, sans écrire."""
    async with occurrence_harness.session_factory() as session:
        session.add(AliasRow(entity_id=LIN_ID, alias_form="不存在", frequency=0))
        await session.commit()
    before = await _alias_count(occurrence_harness)
    decisions_before = await _decision_count(occurrence_harness)

    response = await _quality(occurrence_harness)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["work_id"] == "w1"
    assert payload["counts_by_code"]["alias_unused"] == 1
    assert payload["counts_by_severity"]["warning"] == 1
    issue = payload["issues"][0]
    assert issue["code"] == "alias_unused"
    assert issue["entity_id"] == LIN_ID
    assert issue["canonical_form"] == LIN
    assert issue["alias_form"] == "不存在"
    assert issue["occurrence_count"] == 0
    assert issue["sample_chapters"] == []
    assert await _alias_count(occurrence_harness) == before, "aucune écriture"
    assert (
        await _decision_count(occurrence_harness) == decisions_before
    ), "aucune décision écrite"


async def test_quality_is_empty_for_clean_corpus(occurrence_harness: Harness) -> None:
    response = await _quality(occurrence_harness)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["issues"] == []
    assert payload["counts_by_code"] == {}
    assert payload["counts_by_severity"] == {}
    assert payload["truncated"] is False


async def test_quality_readable_by_reader(engine, tmp_path) -> None:
    async with harness(engine, tmp_path, _never_called) as h:
        await make_user(h.app, "reader1", "readerpass1", "reader")
        client = h.client()
        async with client:
            await login(client, "reader1", "readerpass1")
            response = await client.get("/api/works/w1/bible/quality")
        assert response.status_code == 200


async def test_quality_does_not_require_translator_role(engine, tmp_path) -> None:
    """L'audit ne dépend d'aucun rôle LLM (pas de `translator` requis)."""
    async with harness(engine, tmp_path, _never_called, seed_roles=False) as h:
        client = h.client()
        async with client:
            await login(client, "admin", "admin")
            response = await client.get("/api/works/w1/bible/quality")
        assert response.status_code == 200, response.text


async def test_quality_unknown_work_404(occurrence_harness: Harness) -> None:
    response = await _quality(occurrence_harness, work_id="inconnu")
    assert response.status_code == 404
