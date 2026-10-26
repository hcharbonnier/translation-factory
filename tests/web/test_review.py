"""W4 : relecture — vue bilingue, édition humaine, re-traduction ciblée, audit, export."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.config import Settings
from factory.db import persist
from factory.db.orm import Alias as AliasRow
from factory.db.orm import Entity as EntityRow
from factory.db.orm import LlmCall, QaResult, SegmentTerm, Translation
from factory.db.orm import TermDecision as TermDecisionRow
from factory.models.ir import Arc, Chapter, Segment, SegmentType, Work, source_hash
from factory.orchestration.manager import JobManager
from factory.web.app import create_app
from tests.helpers import build_stub_gateway, make_transport
from tests.web.conftest import login, make_user, seed_llm_config

SEGMENTS = ("w1.c0001.p00001", "w1.c0002.p00001")


def _make_work() -> Work:
    return Work(
        id="w1",
        title="Test",
        chapters=[
            Chapter(
                index=1,
                segments=[
                    Segment(
                        id=SEGMENTS[0],
                        chapter_index=1,
                        index=0,
                        source_text="林黛玉醒来。",
                        source_hash=source_hash("林黛玉醒来。"),
                        char_count=6,
                        type=SegmentType.NARRATION,
                    )
                ],
            ),
            Chapter(
                index=2,
                segments=[
                    Segment(
                        id=SEGMENTS[1],
                        chapter_index=2,
                        index=0,
                        source_text="他来到洛阳城。",
                        source_hash=source_hash("他来到洛阳城。"),
                        char_count=7,
                        type=SegmentType.NARRATION,
                    )
                ],
            ),
        ],
        arcs=[Arc(index=0, chapter_start=1, chapter_end=2)],
    )


class ReviewHarness:
    def __init__(self, app: Any, session_factory: Any, manager: JobManager) -> None:
        self.app = app
        self.session_factory = session_factory
        self.manager = manager

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://testserver"
        )


@pytest_asyncio.fixture
async def harness(engine, tmp_path) -> ReviewHarness:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    def respond(model: str, body: dict[str, Any]) -> str:
        del model
        tools = body.get("tools") or []
        name = tools[0]["function"]["name"] if tools else ""
        if name == "judge_output":
            return json.dumps({"issues": [], "confidence": 0.9, "notes": ""})
        if name == "analyst_output":
            return json.dumps(
                {
                    "speakers": [],
                    "register": "narration",
                    "implicits": [],
                    "references": [],
                    "risk_segments": [],
                }
            )
        return json.dumps(
            {
                "translations": [
                    {"id": SEGMENTS[0], "target": "Lin Daiyu s'éveilla."},
                    {"id": SEGMENTS[1], "target": "Il arriva à Luoyang."},
                ]
            }
        )

    transport = make_transport(respond)

    async def gateway_factory(run_id: str) -> Any:
        return build_stub_gateway(None, transport, tmp_path, run_id=run_id)

    settings = Settings(artifacts_dir=tmp_path / "artifacts")
    manager = JobManager(
        session_factory, settings=settings, gateway_factory=gateway_factory, poll_interval=0.05
    )
    app = create_app(session_factory, cookie_secure=False, orchestrator=manager)

    async with app.router.lifespan_context(app):
        await seed_llm_config(session_factory)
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
                    entity_id="e1", target_form="Lin Daiyu", version=1, auteur="nomenclature"
                )
            )
            for i, seg_id in enumerate(SEGMENTS):
                session.add(
                    Translation(
                        segment_id=seg_id,
                        attempt=1,
                        texte=f"traduction {i}",
                        context_hash="hash-obsolette",
                        idempotency_key=f"tr-{i}",
                        model="m",
                        prompt_version="v3",
                        bible_version=1,
                        status="accepted",
                    )
                )
            await session.commit()
            rows = (await session.execute(select(Translation))).scalars().all()
            session.add(
                QaResult(
                    translation_id=rows[0].id,
                    kind="deterministic",
                    checks=json.dumps([{"name": "names", "passed": True}]),
                    verdict="accepted",
                )
            )
            session.add(
                QaResult(
                    translation_id=rows[0].id,
                    kind="judge",
                    score=0.9,
                    verdict="accepted",
                    judge_model="openai/gpt-5",
                )
            )
            await session.commit()
        yield ReviewHarness(app, session_factory, manager)


async def test_segments_bilingual_with_qa(harness: ReviewHarness) -> None:
    client = harness.client()
    async with client:
        await login(client, "admin", "admin")
        chapters = (await client.get("/api/works/w1/chapters")).json()
        assert [c["index"] for c in chapters] == [1, 2]

        segments = (await client.get("/api/works/w1/chapters/1/segments")).json()
        assert len(segments) == 1
        seg = segments[0]
        assert seg["source_text"] == "林黛玉醒来。"
        assert seg["translation"]["texte"] == "traduction 0"
        assert seg["translation"]["status"] == "accepted"
        assert len(seg["history"]) == 1
        kinds = {q["kind"] for q in seg["qa"]}
        assert kinds == {"deterministic", "judge"}
        judge = next(q for q in seg["qa"] if q["kind"] == "judge")
        assert judge["score"] == 0.9
        assert judge["judge_model"] == "openai/gpt-5"


async def test_human_edit_creates_new_attempt(harness: ReviewHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        response = await client.patch(
            f"/api/segments/{SEGMENTS[0]}",
            headers=headers,
            json={"texte": "correction humaine", "reason": "typo"},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["translation"]["attempt"] == 2
        assert body["translation"]["model"] == "human"
        assert body["translation"]["texte"] == "correction humaine"
        assert body["translation"]["status"] == "accepted"
        assert len(body["history"]) == 2

        async with harness.session_factory() as session:
            rows = (
                (
                    await session.execute(
                        select(Translation)
                        .where(Translation.segment_id == SEGMENTS[0])
                        .order_by(Translation.attempt)
                    )
                )
                .scalars()
                .all()
            )
        # Provenance intacte : la tentative 1 est conservée, remplacée comme finale.
        assert [(r.attempt, r.model, r.status) for r in rows] == [
            (1, "m", "superseded"),
            (2, "human", "accepted"),
        ]

        again = await client.patch(
            f"/api/segments/{SEGMENTS[0]}",
            headers=headers,
            json={"texte": "seconde correction"},
        )
        assert again.json()["translation"]["attempt"] == 3


async def test_mark_accepted_flagged(harness: ReviewHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        response = await client.patch(
            f"/api/segments/{SEGMENTS[1]}",
            headers=headers,
            json={"status": "flagged", "reason": "à relire"},
        )
        assert response.status_code == 200
        assert response.json()["translation"]["status"] == "flagged"

        empty = await client.patch(
            "/api/segments/segment-inexistant", headers=headers, json={"texte": "x"}
        )
        assert empty.status_code == 404

        none = await client.patch(
            f"/api/segments/{SEGMENTS[1]}", headers=headers, json={"reason": "sans action"}
        )
        assert none.status_code == 400


async def test_mark_resyncs_chapter_status(harness: ReviewHarness) -> None:
    """Le drapeau suit la relecture : `chapters.status` reflète l'état des segments.

    Un chapitre `flagged` repasse `translated` dès que ses segments flaggés sont
    acceptés — sinon le badge ne s'effaçait qu'à la prochaine traduction.
    """
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")

        marked = await client.patch(
            f"/api/segments/{SEGMENTS[0]}", headers=headers, json={"status": "flagged"}
        )
        assert marked.status_code == 200
        chapters = (await client.get("/api/works/w1/chapters")).json()
        assert next(c for c in chapters if c["index"] == 1)["status"] == "flagged"

        accepted = await client.patch(
            f"/api/segments/{SEGMENTS[0]}", headers=headers, json={"status": "accepted"}
        )
        assert accepted.status_code == 200
        chapters = (await client.get("/api/works/w1/chapters")).json()
        assert next(c for c in chapters if c["index"] == 1)["status"] == "translated"


async def test_segment_expressions(harness: ReviewHarness) -> None:
    """Chaque segment expose ses expressions (entités) + décision de terminologie."""
    client = harness.client()
    async with client:
        await login(client, "admin", "admin")
        expressions = (
            await client.get(f"/api/works/w1/segments/{SEGMENTS[0]}/expressions")
        ).json()
        assert [e["form"] for e in expressions] == ["林黛玉"]
        expr = expressions[0]
        assert expr["entity_id"] == "e1"
        assert expr["canonical_form"] == "林黛玉"
        assert expr["target_form"] == "Lin Daiyu"
        assert expr["decision_version"] == 1
        assert expr["occurrences"] == 1

        empty = (await client.get(f"/api/works/w1/segments/{SEGMENTS[1]}/expressions")).json()
        assert empty == []


async def test_expression_usages_context(harness: ReviewHarness) -> None:
    """Le contexte d'utilisation liste les occurrences dans l'œuvre, traduction incluse."""
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")

        # Requête texte : index `segment_terms` vide → repli sur le source.
        usages = (await client.get("/api/works/w1/expression-usages?q=林黛玉")).json()
        assert usages["expression"] == "林黛玉"
        assert usages["total"] == 1
        assert usages["entity"]["target_form"] == "Lin Daiyu"
        item = usages["items"][0]
        assert item["segment_id"] == SEGMENTS[0]
        assert item["chapter_index"] == 1
        assert item["source_text"] == "林黛玉醒来。"
        assert item["translation_text"] == "traduction 0"
        assert item["translation_status"] == "accepted"
        assert item["flagged"] is False

        # Par entité : voie indexée (`segment_terms`).
        async with harness.session_factory() as session:
            session.add(
                SegmentTerm(
                    segment_id=SEGMENTS[0], entity_id="e1", decision_version=1, occurrence_count=1
                )
            )
            await session.commit()
        by_entity = (await client.get("/api/works/w1/expression-usages?entity_id=e1")).json()
        assert by_entity["total"] == 1
        assert by_entity["items"][0]["segment_id"] == SEGMENTS[0]

        # Un segment flaggué se signale dans le contexte d'utilisation.
        await client.patch(
            f"/api/segments/{SEGMENTS[0]}", headers=headers, json={"status": "flagged"}
        )
        flagged = (await client.get("/api/works/w1/expression-usages?q=林黛玉")).json()
        assert flagged["items"][0]["translation_status"] == "flagged"
        assert flagged["items"][0]["flagged"] is True

        # Sans critère : refus explicite.
        bad = await client.get("/api/works/w1/expression-usages")
        assert bad.status_code == 400


async def test_manual_proposal_judged_before_acceptance(harness: ReviewHarness) -> None:
    """Deux temps (W9) : la proposition manuelle est jugée avant toute acceptation.

    `evaluate=true` crée un brouillon évalué (déterministe + juge, issues
    consultables) sans toucher à la finale ; l'acceptation promeut ensuite le
    brouillon (l'ancienne finale est remplacée — invariant 9).
    """
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")

        # 1. Proposition soumise au juge — la réponse n'attend pas les appels LLM.
        proposed = await client.patch(
            f"/api/segments/{SEGMENTS[0]}",
            headers=headers,
            json={"texte": "Lin Daiyu s'éveilla.", "reason": "relecture", "evaluate": True},
        )
        assert proposed.status_code == 200
        body = proposed.json()
        assert body["translation"]["status"] == "draft"
        assert body["translation"]["model"] == "human"
        assert body["qa"] == []

        # L'évaluation hors requête a tourné : les verdicts sont sur le brouillon.
        evaluated = (await client.get("/api/works/w1/chapters/1/segments")).json()[0]
        kinds = {q["kind"] for q in evaluated["qa"]}
        assert kinds == {"deterministic", "judge"}
        judge = next(q for q in evaluated["qa"] if q["kind"] == "judge")
        assert judge["judge_model"]  # provenance du juge épinglée (invariant 9)
        assert judge["score"] is not None
        assert isinstance(judge["checks"]["issues"], list)
        assert "confidence" in judge["checks"]
        det = next(q for q in evaluated["qa"] if q["kind"] == "deterministic")
        assert isinstance(det["checks"], list) and len(det["checks"]) > 0

        # Rien n'est définitif : l'ancienne finale est conservée.
        async with harness.session_factory() as session:
            rows = (
                (
                    await session.execute(
                        select(Translation)
                        .where(Translation.segment_id == SEGMENTS[0])
                        .order_by(Translation.attempt)
                    )
                )
                .scalars()
                .all()
            )
        assert [(r.attempt, r.model, r.status) for r in rows] == [
            (1, "m", "accepted"),
            (2, "human", "draft"),
        ]

        # 2. Acceptation définitive : promotion du brouillon.
        accepted = await client.patch(
            f"/api/segments/{SEGMENTS[0]}", headers=headers, json={"status": "accepted"}
        )
        assert accepted.status_code == 200
        body = accepted.json()
        assert body["translation"]["status"] == "accepted"
        assert body["translation"]["model"] == "human"
        assert body["translation"]["texte"] == "Lin Daiyu s'éveilla."

        async with harness.session_factory() as session:
            rows = (
                (
                    await session.execute(
                        select(Translation)
                        .where(Translation.segment_id == SEGMENTS[0])
                        .order_by(Translation.attempt)
                    )
                )
                .scalars()
                .all()
            )
            calls = (await session.execute(select(LlmCall))).scalars().all()
        assert [(r.attempt, r.model, r.status) for r in rows] == [
            (1, "m", "superseded"),
            (2, "human", "accepted"),
        ]
        # L'évaluation a bien coûté des appels LLM, journalisés (rôle juge).
        assert any(c.role == "judge" for c in calls)


async def test_original_score_comparison_on_proposal(harness: ReviewHarness) -> None:
    """Le score original est comparable à celui de la proposition (même protocole).

    La ligne remplacée sans verdict reçoit la même évaluation (déterministe +
    juge) que la proposition : `original_qa` expose la même grille de scores.
    Une ligne déjà évaluée est réutilisée telle quelle — jamais ré-évaluée.
    """
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")

        # SEGMENTS[1] : la ligne remplacée n'a aucune QA → elle est évaluée
        # (best effort) avant la proposition, pour rendre la comparaison juste.
        proposed = await client.patch(
            f"/api/segments/{SEGMENTS[1]}",
            headers=headers,
            json={"texte": "Il arriva à Luoyang.", "reason": "relecture", "evaluate": True},
        )
        assert proposed.status_code == 200
        evaluated = (await client.get("/api/works/w1/chapters/2/segments")).json()[0]
        assert evaluated["translation"]["status"] == "draft"
        original = next(q for q in evaluated["original_qa"] if q["kind"] == "judge")
        judge = next(q for q in evaluated["qa"] if q["kind"] == "judge")
        assert original["score"] is not None
        assert original["judge_model"]
        assert judge["score"] is not None

        # SEGMENTS[0] : la ligne remplacée porte déjà un verdict épinglé (0.9),
        # visible dès la réponse de la proposition et jamais ré-évalué.
        proposed0 = await client.patch(
            f"/api/segments/{SEGMENTS[0]}",
            headers=headers,
            json={"texte": "Lin Daiyu s'éveilla.", "reason": "relecture", "evaluate": True},
        )
        assert proposed0.status_code == 200
        seeded = next(q for q in proposed0.json()["original_qa"] if q["kind"] == "judge")
        assert seeded["score"] == 0.9
        async with harness.session_factory() as session:
            baseline = (
                (
                    await session.execute(
                        select(Translation).where(
                            Translation.segment_id == SEGMENTS[0], Translation.model == "m"
                        )
                    )
                )
                .scalars()
                .one()
            )
            qa_rows = (
                (await session.execute(select(QaResult).where(QaResult.translation_id == baseline.id)))
                .scalars()
                .all()
            )
        assert len(qa_rows) == 2


async def test_proposal_lifecycle_guards(harness: ReviewHarness) -> None:
    """Le cycle de la proposition est verrouillé (W9) : jamais de promotion à l'aveugle.

    `evaluate` + `status` est refusé (la promotion est une requête séparée) ; une
    proposition sans verdict du juge ne peut pas être promue ; `rejected`
    l'écarte et laisse la finale précédente en place ; re-proposer supplante le
    brouillon précédent (jamais deux propositions ouvertes).
    """
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")

        refused = await client.patch(
            f"/api/segments/{SEGMENTS[0]}",
            headers=headers,
            json={"texte": "x", "evaluate": True, "status": "accepted"},
        )
        assert refused.status_code == 400
        also = await client.patch(
            f"/api/segments/{SEGMENTS[0]}",
            headers=headers,
            json={"texte": "x", "status": "rejected"},
        )
        assert also.status_code == 400

        # Brouillon sans verdict (évaluation non terminée) : promotion impossible.
        async with harness.session_factory() as session:
            session.add(
                Translation(
                    segment_id=SEGMENTS[0],
                    attempt=2,
                    texte="proposition non évaluée",
                    context_hash="hash-obsolette",
                    idempotency_key=f"human:{SEGMENTS[0]}:2",
                    model="human",
                    status="draft",
                )
            )
            await session.commit()

        blocked = await client.patch(
            f"/api/segments/{SEGMENTS[0]}", headers=headers, json={"status": "accepted"}
        )
        assert blocked.status_code == 409

        # Rejet explicite : la proposition est écartée, la finale reste courante.
        rejected = await client.patch(
            f"/api/segments/{SEGMENTS[0]}", headers=headers, json={"status": "rejected"}
        )
        assert rejected.status_code == 200
        body = rejected.json()
        assert body["translation"]["texte"] == "traduction 0"
        assert body["translation"]["status"] == "accepted"

        # Re-proposer : le brouillon précédent est supplanté, jamais orphelin.
        for texte in ("proposition 1", "proposition 2"):
            proposed = await client.patch(
                f"/api/segments/{SEGMENTS[0]}",
                headers=headers,
                json={"texte": texte, "evaluate": True},
            )
            assert proposed.status_code == 200

        async with harness.session_factory() as session:
            rows = (
                (
                    await session.execute(
                        select(Translation)
                        .where(Translation.segment_id == SEGMENTS[0])
                        .order_by(Translation.attempt)
                    )
                )
                .scalars()
                .all()
            )
        assert [(r.attempt, r.status) for r in rows] == [
            (1, "accepted"),
            (2, "superseded"),
            (3, "superseded"),
            (4, "draft"),
        ]


async def test_retranslate_segment_targeted(harness: ReviewHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        response = await client.post(
            f"/api/segments/{SEGMENTS[0]}/retranslate", headers=headers
        )
        assert response.status_code == 200
        body = response.json()
        assert body["translation"]["attempt"] == 2
        assert body["translation"]["model"] != "human"
        assert body["translation"]["texte"] == "Lin Daiyu s'éveilla."
        assert len(body["history"]) == 2

        async with harness.session_factory() as session:
            rows = (
                (
                    await session.execute(
                        select(Translation).where(Translation.segment_id == SEGMENTS[0])
                    )
                )
                .scalars()
                .all()
            )
            calls = (await session.execute(select(LlmCall))).scalars().all()
        assert {r.status for r in rows} == {"superseded", "accepted"}
        assert len(calls) == 1  # appel LLM tracé (une fenêtre, une réparation)
        assert calls[0].role == "translator"


async def test_chapter_retranslate_force_and_job(harness: ReviewHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        forced = await client.post(
            "/api/works/w1/chapters/1/retranslate", headers=headers, json={"force": True}
        )
        assert forced.status_code == 200
        segments = forced.json()
        assert segments[0]["translation"]["attempt"] == 2
        assert segments[0]["translation"]["texte"] == "Lin Daiyu s'éveilla."

        job = await client.post(
            "/api/works/w1/chapters/2/retranslate", headers=headers, json={"force": False}
        )
        assert job.status_code == 200
        payload = job.json()
        assert payload["stage"] == "translate"
        assert payload["params"]["only_chapters"] == [2]
        await harness.manager.wait(payload["id"])
        final = (await client.get("/api/works/w1/jobs")).json()
        assert next(j for j in final if j["id"] == payload["id"])["status"] == "done"


async def test_audit_findings_and_invalidate(harness: ReviewHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        findings = await client.get("/api/works/w1/audit")
        assert findings.status_code == 200
        assert isinstance(findings.json(), list)

        invalidated = await client.post("/api/works/w1/invalidate", headers=headers)
        assert invalidated.status_code == 200
        body = invalidated.json()
        assert body["stale_chapters"] == [1, 2]
        assert body["segment_count"] == 2

        async with harness.session_factory() as session:
            rows = (await session.execute(select(Translation))).scalars().all()
        assert {r.status for r in rows} == {"stale"}


async def test_export_job_and_artifact_download(harness: ReviewHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        created = await client.post(
            "/api/works/w1/export", headers=headers, json={"glossary": True}
        )
        assert created.status_code == 201
        job_id = created.json()["id"]
        await harness.manager.wait(job_id)
        jobs = (await client.get("/api/works/w1/jobs")).json()
        job = next(j for j in jobs if j["id"] == job_id)
        assert job["status"] == "done"
        epub_path = job["result"]["epub_path"]
        assert epub_path.endswith(".epub")

        from factory.web.routers.review import encode_artifact_id

        artifact_id = encode_artifact_id(epub_path, harness.manager.settings.artifacts_dir)
        download = await client.get(f"/api/artifacts/{artifact_id}")
        assert download.status_code == 200
        assert download.content[:2] == b"PK"  # conteneur EPUB (zip)

        # Identifiant hors dépôt d'artefacts → refusé (pas de lecture arbitraire).
        import base64

        evil = base64.urlsafe_b64encode(b"../secret.txt").decode()
        assert (await client.get(f"/api/artifacts/{evil}")).status_code == 404


async def test_llm_costs_endpoint(harness: ReviewHarness) -> None:
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        await client.post(f"/api/segments/{SEGMENTS[0]}/retranslate", headers=headers)
        response = await client.get("/api/llm-calls")
        assert response.status_code == 200
        body = response.json()
        assert body["total_calls"] == 1
        assert body["by_role"][0]["role"] == "translator"
        assert body["total_cost_usd"] >= 0


async def test_review_rights(harness: ReviewHarness) -> None:
    await make_user(harness.app, "reader1", "readerpass1", "reader")
    client = harness.client()
    async with client:
        headers = await login(client, "reader1", "readerpass1")
        assert (await client.get("/api/works/w1/chapters/1/segments")).status_code == 200
        assert (await client.get("/api/works/w1/audit")).status_code == 200
        assert (await client.get("/api/llm-calls")).status_code == 200
        assert (
            await client.patch(
                f"/api/segments/{SEGMENTS[0]}", headers=headers, json={"texte": "x"}
            )
        ).status_code == 403
        assert (
            await client.post(f"/api/segments/{SEGMENTS[0]}/retranslate", headers=headers)
        ).status_code == 403
        assert (
            await client.post("/api/works/w1/invalidate", headers=headers)
        ).status_code == 403
        assert (
            await client.post("/api/works/w1/export", headers=headers, json={})
        ).status_code == 403

    async with harness.client() as anonymous:
        assert (await anonymous.get("/api/works/w1/chapters/1/segments")).status_code == 401
