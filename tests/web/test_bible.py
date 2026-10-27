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
from factory.db.orm import AuditLog, Job, LlmCall, Translation
from factory.db.orm import Entity as EntityRow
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


async def test_bible_rename_preview_scope_undecided(harness: BibleHarness) -> None:
    """GET rename-preview?scope=undecided (N6) : entités **sans décision
    courante** seules, forme cible inconnue (`target_form=None`), sans
    écriture — le périmètre `identity` par défaut reste inchangé."""
    async with harness.session_factory() as session:
        session.add(
            EntityRow(
                id="e3",
                work_id="w1",
                type="place",
                canonical_form="洛阳城",
                first_chapter=2,
            )
        )
        session.add(AliasRow(entity_id="e3", alias_form="洛阳城", frequency=2))
        await session.commit()

    client = harness.client()
    async with client:
        await login(client, "admin", "admin")
        response = await client.get(
            "/api/works/w1/bible/rename-preview?scope=undecided"
        )
        assert response.status_code == 200
        body = response.json()
        assert body["selected"] == 1
        assert [e["entity_id"] for e in body["entities"]] == ["e3"]
        assert body["entities"][0]["target_form"] is None
        assert body["entities"][0]["version"] == 0
        assert body["stale_chapters"] == [1, 2], "empreintes stockées périmées : borne haute"
        # Périmètre par défaut (`identity`) : les décisions existantes ne sont
        # pas des « non décidées » — la vue reste celle de N7.
        identity = (await client.get("/api/works/w1/bible/rename-preview")).json()
        assert identity["selected"] == 0
        assert (
            await client.get("/api/works/w1/bible/rename-preview?scope=bogus")
        ).status_code == 400


async def test_bible_proposals_preview_and_apply(harness: BibleHarness) -> None:
    """Ratification en masse (N6) : aperçu des propositions namer puis v+1
    `auteur="human"` à l'identique (confiance NULL, N5), invalidation via le
    chemin d'édition partagé, journal d'activité."""
    async with harness.session_factory() as session:
        session.add(
            EntityRow(
                id="e4", work_id="w1", type="character", canonical_form="林黛玉妹", first_chapter=1
            )
        )
        session.add(AliasRow(entity_id="e4", alias_form="林黛玉妹", frequency=2))
        session.add(
            TermDecisionRow(
                entity_id="e4",
                target_form="Daiyu Cadette",
                strategie="namer : keep",
                justification="Proposition du nommeur.",
                version=1,
                auteur="namer",
                confidence=0.9,
            )
        )
        await session.commit()

    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        preview = await client.get("/api/works/w1/bible/proposals")
        assert preview.status_code == 200
        body = preview.json()
        assert body["selected"] == 1
        assert body["entities"][0]["entity_id"] == "e4"
        assert body["entities"][0]["target_form"] == "Daiyu Cadette"
        assert body["entities"][0]["version"] == 1
        assert body["chapter_count"] == 2, "empreintes stockées périmées : borne haute"

        response = await client.post(
            "/api/works/w1/bible/proposals/apply",
            headers=headers,
            json={"invalidate": True, "reason": "relecture des propositions"},
        )
        assert response.status_code == 200
        assert response.json() == {
            "applied": 1,
            "skipped": 0,
            "impact": {
                "stale_chapters": [1, 2],
                "chapter_count": 2,
                "segment_count": 2,
            },
        }
        assert await _statuses(harness) == ["stale", "stale"], "invalidation (invariant 6)"

        async with harness.session_factory() as session:
            rows = (
                (
                    await session.execute(
                        select(TermDecisionRow).order_by(
                            TermDecisionRow.entity_id, TermDecisionRow.version
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert [(r.version, r.auteur, r.target_form) for r in rows] == [
                (1, "nomenclature", "Lin Daiyu"),  # e1 : décision mécanique intacte
                (1, "namer", "Daiyu Cadette"),
                (2, "human", "Daiyu Cadette"),  # ratification : forme inchangée
            ]
            ratified = rows[-1]
            assert ratified.confidence is None, "une édition humaine ne porte pas de confiance (N5)"
            audit_rows = (
                (
                    await session.execute(
                        select(AuditLog).where(AuditLog.action == "bible.proposals_apply")
                    )
                )
                .scalars()
                .all()
            )
            assert len(audit_rows) == 1, "l'action en masse est journalisée"
            assert audit_rows[0].detail["reason"] == "relecture des propositions"

        # Tout est ratifié : l'aperçu ne propose plus rien.
        second = await client.get("/api/works/w1/bible/proposals")
        assert second.json()["selected"] == 0

        # Périmètre restreint à une entité sans proposition : rien à ratifier.
        scoped = await client.post(
            "/api/works/w1/bible/proposals/apply",
            headers=headers,
            json={"entity_ids": ["e1"]},
        )
        assert scoped.status_code == 200
        assert scoped.json()["applied"] == 0


async def test_bible_proposals_apply_locked_to_previewed_versions(
    harness: BibleHarness,
) -> None:
    """Verrou optimiste **ancré sur l'aperçu** : seules les versions
    prévisualisées peuvent être ratifiées. Une proposition apparue ou changée
    depuis l'aperçu est écartée sans écriture — jamais gelée `human` à
    l'insu du relecteur (D-N8)."""
    async with harness.session_factory() as session:
        session.add(
            EntityRow(
                id="e4", work_id="w1", type="character", canonical_form="林黛玉妹", first_chapter=1
            )
        )
        session.add(AliasRow(entity_id="e4", alias_form="林黛玉妹", frequency=2))
        session.add(
            TermDecisionRow(
                entity_id="e4",
                target_form="Daiyu Cadette",
                strategie="namer : keep",
                justification="Proposition du nommeur.",
                version=1,
                auteur="namer",
            )
        )
        session.add(
            EntityRow(
                id="e5", work_id="w1", type="character", canonical_form="薛宝钗", first_chapter=1
            )
        )
        session.add(AliasRow(entity_id="e5", alias_form="薛宝钗", frequency=2))
        session.add(
            TermDecisionRow(
                entity_id="e5",
                target_form="Baochai",
                strategie="namer : keep",
                justification="Proposition du nommeur.",
                version=1,
                auteur="namer",
            )
        )
        await session.commit()

    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        preview = (await client.get("/api/works/w1/bible/proposals")).json()
        assert preview["selected"] == 2
        assert [(e["entity_id"], e["version"]) for e in preview["entities"]] == [
            ("e4", 1),
            ("e5", 1),
        ]

        # Carte vide : rien n'a été prévisualisé, rien n'est ratifié — une
        # carte vide ne désactive jamais le verrou ancré sur l'aperçu.
        empty = await client.post(
            "/api/works/w1/bible/proposals/apply",
            headers=headers,
            json={"invalidate": False, "expected_versions": {}},
        )
        assert empty.status_code == 200
        assert empty.json()["applied"] == 0
        assert empty.json()["skipped"] == 2, "aucune proposition sans prévisualisation"

        # La carte renvoyée ne porte que e4 : e5 n'est pas ratifiée.
        ratified = await client.post(
            "/api/works/w1/bible/proposals/apply",
            headers=headers,
            json={"invalidate": False, "expected_versions": {"e4": 1}},
        )
        assert ratified.status_code == 200
        assert ratified.json()["applied"] == 1
        assert ratified.json()["skipped"] == 1, "e5 : absente de la carte renvoyée"

        # e5 est corrigée par le conseil après l'aperçu : la version
        # prévisualisée (v1) ne correspond plus — écartée sans écriture.
        async with harness.session_factory() as session:
            session.add(
                TermDecisionRow(
                    entity_id="e5",
                    target_form="Xue Baochai",
                    justification="Choix du conseil.",
                    version=2,
                    auteur="council",
                )
            )
            await session.commit()
        stale = await client.post(
            "/api/works/w1/bible/proposals/apply",
            headers=headers,
            json={"invalidate": False, "expected_versions": {"e5": 1}},
        )
        assert stale.status_code == 200
        assert stale.json()["applied"] == 0
        assert stale.json()["skipped"] == 1

        async with harness.session_factory() as session:
            rows = {
                (r.entity_id, r.version): (r.auteur, r.target_form)
                for r in (await session.execute(select(TermDecisionRow))).scalars()
            }
        assert rows[("e4", 1)] == ("namer", "Daiyu Cadette")
        assert rows[("e4", 2)] == ("human", "Daiyu Cadette"), "ratification : forme inchangée"
        assert rows[("e5", 1)] == ("namer", "Baochai")
        assert rows[("e5", 2)] == ("council", "Xue Baochai")
        assert ("e5", 3) not in rows, "la correction du conseil n'est jamais survécue"


async def test_bible_proposals_apply_refused_while_naming_job_active(
    harness: BibleHarness,
) -> None:
    """409 tant qu'un job qui écrit des décisions namer tourne (pré-passe ou
    re-nommage) : les propositions bougent pendant le run et la revue ciblée
    peut ne pas les avoir relues. Un job terminé ne bloque plus rien."""
    async with harness.session_factory() as session:
        session.add(
            EntityRow(
                id="e4", work_id="w1", type="character", canonical_form="林黛玉妹", first_chapter=1
            )
        )
        session.add(AliasRow(entity_id="e4", alias_form="林黛玉妹", frequency=2))
        session.add(
            TermDecisionRow(
                entity_id="e4",
                target_form="Daiyu Cadette",
                strategie="namer : keep",
                justification="Proposition du nommeur.",
                version=1,
                auteur="namer",
            )
        )
        # Job CLI de pré-passe en cours : non réclamé par le manager (visible
        # et verrouillé), représentatif d'un nommage qui écrit en parallèle.
        session.add(Job(work_id="w1", stage="prepass", status="running", triggered_by="cli", params={}))
        await session.commit()

    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        refused = await client.post(
            "/api/works/w1/bible/proposals/apply",
            headers=headers,
            json={"invalidate": False},
        )
        assert refused.status_code == 409
        assert "job de nommage en cours" in refused.json()["detail"]

        # Le job se termine : la ratification passe.
        async with harness.session_factory() as session:
            row = (await session.execute(select(Job))).scalars().one()
            row.status = "done"
            await session.commit()
        allowed = await client.post(
            "/api/works/w1/bible/proposals/apply",
            headers=headers,
            json={"invalidate": False},
        )
        assert allowed.status_code == 200
        assert allowed.json()["applied"] == 1

        # Un pipeline enchaîne la pré-passe : il écrit des décisions namer,
        # le garde-fou s'applique à lui aussi.
        async with harness.session_factory() as session:
            session.add(
                Job(
                    work_id="w1",
                    stage="pipeline",
                    status="running",
                    triggered_by="cli",
                    params={},
                )
            )
            await session.commit()
        chained = await client.post(
            "/api/works/w1/bible/proposals/apply",
            headers=headers,
            json={"invalidate": False},
        )
        assert chained.status_code == 409
        assert "job de nommage en cours" in chained.json()["detail"]
