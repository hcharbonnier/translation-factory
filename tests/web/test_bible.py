"""W3 : éditeur de bible — versions `human`, invalidation, aperçu d'impact, synonymes."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.db import persist
from factory.db.orm import Alias as AliasRow
from factory.db.orm import Entity as EntityRow
from factory.db.orm import LlmCall, Translation
from factory.db.orm import TermDecision as TermDecisionRow
from factory.models.ir import Arc, Chapter, Segment, SegmentType, Work, source_hash
from factory.orchestration.manager import JobManager
from factory.web.app import create_app
from tests.helpers import build_stub_gateway, make_transport
from tests.web.conftest import login, make_user, seed_llm_config


def _make_work() -> Work:
    segments_c1 = [
        Segment(
            id="w1.c0001.p00001",
            chapter_index=1,
            index=0,
            source_text="林黛玉醒来。",
            source_hash=source_hash("林黛玉醒来。"),
            char_count=6,
            type=SegmentType.NARRATION,
        ),
    ]
    segments_c2 = [
        Segment(
            id="w1.c0002.p00001",
            chapter_index=2,
            index=0,
            source_text="他来到洛阳城。",
            source_hash=source_hash("他来到洛阳城。"),
            char_count=7,
            type=SegmentType.NARRATION,
        ),
    ]
    return Work(
        id="w1",
        title="Test",
        chapters=[
            Chapter(index=1, segments=segments_c1),
            Chapter(index=2, segments=segments_c2),
        ],
        arcs=[Arc(index=0, chapter_start=1, chapter_end=2)],
    )


class BibleHarness:
    def __init__(self, app: Any, session_factory: Any) -> None:
        self.app = app
        self.session_factory = session_factory

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://testserver"
        )


@pytest_asyncio.fixture
async def harness(engine, tmp_path) -> BibleHarness:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    transport = make_transport(
        lambda model, body: json.dumps(
            {
                "candidates": [
                    {"form": "Lin Daiyu", "justification": "forme retenue"},
                    {"form": "Daiyu", "justification": "raccourci familier"},
                ]
            }
        )
    )

    async def gateway_factory(run_id: str) -> Any:
        return build_stub_gateway(None, transport, tmp_path, run_id=run_id)

    manager = JobManager(session_factory, gateway_factory=gateway_factory, poll_interval=0.05)
    app = create_app(session_factory, cookie_secure=False, orchestrator=manager)
    await seed_llm_config(session_factory)

    async with app.router.lifespan_context(app):
        async with session_factory() as session:
            await persist.save_work(session, _make_work())
            session.add(
                EntityRow(
                    id="e1", work_id="w1", type="character", canonical_form="林黛玉", first_chapter=1
                )
            )
            session.add(AliasRow(entity_id="e1", alias_form="林黛玉", frequency=5))
            session.add(
                TermDecisionRow(
                    entity_id="e1",
                    target_form="Lin Daiyu",
                    strategie="transcription",
                    version=1,
                    auteur="nomenclature",
                )
            )
            for i, seg_id in enumerate(["w1.c0001.p00001", "w1.c0002.p00001"]):
                session.add(
                    Translation(
                        segment_id=seg_id,
                        attempt=1,
                        texte="traduction",
                        context_hash="hash-obsolette",
                        idempotency_key=f"tr-{i}",
                        model="m",
                        prompt_version="v3",
                        bible_version=1,
                        status="accepted",
                    )
                )
            await session.commit()
        yield BibleHarness(app, session_factory)


async def _statuses(harness: BibleHarness) -> list[str]:
    async with harness.session_factory() as session:
        rows = (await session.execute(select(Translation))).scalars().all()
    return sorted(r.status for r in rows)


async def test_bible_read_endpoint(harness: BibleHarness) -> None:
    client = harness.client()
    async with client:
        await login(client, "admin", "admin")
        response = await client.get("/api/works/w1/bible")
        assert response.status_code == 200
        body = response.json()
        assert body["work_id"] == "w1"
        assert body["version"] == 1
        entity = body["entities"][0]
        assert entity["id"] == "e1"
        assert entity["canonical_form"] == "林黛玉"
        assert entity["frequency"] == 5
        assert entity["current_decision"]["target_form"] == "Lin Daiyu"
        assert entity["current_decision"]["version"] == 1
        # N5 (migration 0020) : la confiance déclarée est exposée par le contrat ;
        # `None` pour la décision mécanique du seed.
        assert entity["current_decision"]["confidence"] is None


async def test_edit_creates_human_version_and_invalidates(harness: BibleHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        response = await client.patch(
            "/api/works/w1/bible/entities/e1",
            headers=headers,
            json={
                "expected_version": 1,
                "target_form": "Lin Daiyu (Daiyu)",
                "strategie": "transcription + hypocoristique",
                "justification": "cohérence avec le récit",
                "invalidate": True,
                "reason": "relecture éditoriale",
            },
        )
        assert response.status_code == 200
        body = response.json()
        assert body["decision"]["version"] == 2
        assert body["decision"]["auteur"] == "human"
        assert body["impact"] is not None
        assert body["impact"]["stale_chapters"] == [1, 2]
        assert body["impact"]["segment_count"] == 2

        assert await _statuses(harness) == ["stale", "stale"]

        async with harness.session_factory() as session:
            rows = (
                (
                    await session.execute(
                        select(TermDecisionRow)
                        .where(TermDecisionRow.entity_id == "e1")
                        .order_by(TermDecisionRow.version)
                    )
                )
                .scalars()
                .all()
            )
        # Append-only : la v1 (nomenclature) est conservée, la v2 est `human`.
        assert [(r.version, r.auteur) for r in rows] == [(1, "nomenclature"), (2, "human")]
        assert rows[0].target_form == "Lin Daiyu"
        assert rows[1].target_form == "Lin Daiyu (Daiyu)"


async def test_edit_without_invalidation_keeps_translations(harness: BibleHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        response = await client.patch(
            "/api/works/w1/bible/entities/e1",
            headers=headers,
            json={"expected_version": 1, "target_form": "Autre forme", "invalidate": False},
        )
        assert response.status_code == 200
        assert response.json()["impact"] is None
        assert await _statuses(harness) == ["accepted", "accepted"]


async def test_optimistic_lock_conflict(harness: BibleHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        first = await client.patch(
            "/api/works/w1/bible/entities/e1",
            headers=headers,
            json={"expected_version": 1, "target_form": "Forme A", "invalidate": False},
        )
        assert first.status_code == 200
        second = await client.patch(
            "/api/works/w1/bible/entities/e1",
            headers=headers,
            json={"expected_version": 1, "target_form": "Forme B", "invalidate": False},
        )
        assert second.status_code == 409

        async with harness.session_factory() as session:
            rows = (
                (
                    await session.execute(
                        select(TermDecisionRow).where(TermDecisionRow.entity_id == "e1")
                    )
                )
                .scalars()
                .all()
            )
        assert [r.version for r in rows] == [1, 2]  # pas d'écrasement


async def test_impact_preview_without_writes(harness: BibleHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        response = await client.post(
            "/api/works/w1/bible/entities/e1/impact",
            headers=headers,
            json={"expected_version": 1, "target_form": "Forme hypothétique"},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["stale_chapters"] == [1, 2]
        assert body["segment_count"] == 2

        async with harness.session_factory() as session:
            rows = (
                (await session.execute(select(TermDecisionRow).where(TermDecisionRow.entity_id == "e1")))
                .scalars()
                .all()
            )
        assert len(rows) == 1  # aucune écriture
        assert await _statuses(harness) == ["accepted", "accepted"]


async def test_synonyms_traced_and_cached(harness: BibleHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        response = await client.post(
            "/api/works/w1/bible/entities/e1/synonyms",
            headers=headers,
            json={"context": "林黛玉醒來，心中煩悶。"},
        )
        assert response.status_code == 200
        body = response.json()
        assert [c["form"] for c in body["candidates"]] == ["Lin Daiyu", "Daiyu"]

        async with harness.session_factory() as session:
            calls = (await session.execute(select(LlmCall))).scalars().all()
        assert len(calls) == 1
        assert calls[0].role == "analyst"  # jamais `translator` (invariant 5)
        assert calls[0].prompt_version == "v5"  # bascule v5 (namer, N2/N9)
        assert calls[0].bible_version == 1

        # Même requête → cache par clé d'idempotence (plan §9) : aucun nouvel appel.
        again = await client.post(
            "/api/works/w1/bible/entities/e1/synonyms",
            headers=headers,
            json={"context": "林黛玉醒來，心中煩悶。"},
        )
        assert again.status_code == 200
        assert again.json() == body
        async with harness.session_factory() as session:
            calls = (await session.execute(select(LlmCall))).scalars().all()
        assert len(calls) == 1

        # Contexte différent → nouvelle clé → nouvel appel tracé.
        await client.post(
            "/api/works/w1/bible/entities/e1/synonyms",
            headers=headers,
            json={"context": "autre extrait"},
        )
        async with harness.session_factory() as session:
            calls = (await session.execute(select(LlmCall))).scalars().all()
        assert len(calls) == 2


async def test_bible_entity_history_diffs(harness: BibleHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        await client.patch(
            "/api/works/w1/bible/entities/e1",
            headers=headers,
            json={"expected_version": 1, "target_form": "Nouvelle forme", "invalidate": False},
        )
        response = await client.get("/api/works/w1/bible/entities/e1")
        assert response.status_code == 200
        body = response.json()
        assert [d["version"] for d in body["decision_history"]] == [1, 2]
        assert body["decision_history"][0]["auteur"] == "nomenclature"
        assert body["decision_history"][1]["auteur"] == "human"
        # N5 : la confiance est exposée sur chaque version (None hors namer),
        # et l'édition humaine n'en déclare pas.
        assert body["decision_history"][0]["confidence"] is None
        assert body["decision_history"][1]["confidence"] is None
        assert "confidence" not in body["diffs"][0]["changes"], (
            "None → None : pas de changement de confiance à montrer"
        )
        diff = body["diffs"][0]
        assert diff["from_version"] == 1
        assert diff["to_version"] == 2
        assert diff["changes"]["target_form"] == {"from": "Lin Daiyu", "to": "Nouvelle forme"}


async def test_bible_rights(harness: BibleHarness) -> None:
    await make_user(harness.app, "reader1", "readerpass1", "reader")
    client = harness.client()
    async with client:
        headers = await login(client, "reader1", "readerpass1")
        assert (await client.get("/api/works/w1/bible")).status_code == 200
        assert (
            await client.patch(
                "/api/works/w1/bible/entities/e1",
                headers=headers,
                json={"expected_version": 1, "target_form": "X"},
            )
        ).status_code == 403
        assert (
            await client.post(
                "/api/works/w1/bible/entities/e1/synonyms", headers=headers, json={}
            )
        ).status_code == 403

    async with harness.client() as anonymous:
        assert (await anonymous.get("/api/works/w1/bible")).status_code == 401


async def test_unknown_entity(harness: BibleHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        assert (
            await client.get("/api/works/w1/bible/entities/absente")
        ).status_code == 404
        assert (
            await client.patch(
                "/api/works/w1/bible/entities/absente",
                headers=headers,
                json={"expected_version": 0, "target_form": "X"},
            )
        ).status_code == 404


async def test_bible_rename_preview_endpoint(harness: BibleHarness) -> None:
    """GET rename-preview (N7) : périmètre + impact borne haute, sans écriture.

    Le repli « identité » est le seul sélectionnable ; les chapitres traduits
    passent en borne haute (la v+1 à venir fait bifurquer `bible_version`).
    """
    async with harness.session_factory() as session:
        session.add(
            EntityRow(
                id="e2", work_id="w1", type="place", canonical_form="洛阳城", first_chapter=1
            )
        )
        session.add(AliasRow(entity_id="e2", alias_form="洛阳城", frequency=3))
        session.add(
            TermDecisionRow(
                entity_id="e2",
                target_form="洛阳城",
                strategie="identité",
                justification=(
                    "Romanisation non nécessaire : la forme source est conservée telle quelle."
                ),
                version=1,
                auteur="nomenclature",
            )
        )
        await session.commit()

    client = harness.client()
    async with client:
        await login(client, "admin", "admin")
        response = await client.get("/api/works/w1/bible/rename-preview")
        assert response.status_code == 200
        body = response.json()
        assert body["selected"] == 1
        assert [e["entity_id"] for e in body["entities"]] == ["e2"]
        assert body["entities"][0]["canonical_form"] == "洛阳城"
        assert body["entities"][0]["target_form"] == "洛阳城"
        assert body["entities"][0]["version"] == 1
        assert body["stale_chapters"] == [1, 2]
        assert body["chapter_count"] == 2
        assert body["segment_count"] == 2
        assert (
            await client.get("/api/works/w-absente/bible/rename-preview")
        ).status_code == 404
