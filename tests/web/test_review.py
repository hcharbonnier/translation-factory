"""W4: review - bilingual view, human editing, targeted re-translation, audit, export."""

from __future__ import annotations

import asyncio
import contextlib
import json
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.audit import invalidation
from factory.config import Settings
from factory.db import persist
from factory.db.orm import Alias as AliasRow
from factory.db.orm import (
    AuditFindingRow,
    Job,
    LlmBackend,
    LlmCall,
    LlmModel,
    QaResult,
    SegmentTerm,
    Translation,
)
from factory.db.orm import Chapter as ChapterRow
from factory.db.orm import Entity as EntityRow
from factory.db.orm import Segment as SegmentRow
from factory.db.orm import TermDecision as TermDecisionRow
from factory.models.ir import Arc, Chapter, Segment, SegmentType, Work, source_hash
from factory.orchestration.manager import JobManager
from factory.qa import routing
from factory.translation import pipeline as translation_pipeline
from factory.web.app import create_app
from factory.web.routers import review as review_router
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


@contextlib.asynccontextmanager
async def _build_harness(
    engine: Any, tmp_path: Any, *, judge_issues: bool = False, partial_repair: bool = False
) -> Any:
    """Stub review station; `judge_issues=True` = the judge reports a major issue.

    `partial_repair=True`: the repair returns a **partial** output (no
    segment) - fallback to the current text (reported provenance, invariant 9).
    """
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    def respond(model: str, body: dict[str, Any]) -> str:
        del model
        system = body["messages"][0]["content"]
        if "m\u00e9tadonn\u00e9es" in system:
            # "Metadata" stage (E-4): target title/author for the DC export.
            return json.dumps({"title": "Le R\u00e9veil", "author": "Cao Xueqin"})
        if partial_repair and "R\u00e9paration cibl\u00e9e" in system:
            return json.dumps({"translations": []})
        tools = body.get("tools") or []
        name = tools[0]["function"]["name"] if tools else ""
        if name == "judge_output":
            if judge_issues:
                return json.dumps(
                    {
                        "issues": [
                            {
                                "segment_id": SEGMENTS[0],
                                "category": "accuracy",
                                "severity": "major",
                                "description": "sens inversé",
                            }
                        ],
                        "confidence": 0.3,
                        "notes": "",
                    }
                )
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

    transport = make_transport(respond, cost=1.0)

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
                    score_version=routing.SEGMENT_SCORE_VERSION,
                    verdict="accepted",
                    judge_model="openai/gpt-5",
                )
            )
            await session.commit()
        yield ReviewHarness(app, session_factory, manager)


@pytest_asyncio.fixture
async def harness(engine, tmp_path) -> ReviewHarness:
    async with _build_harness(engine, tmp_path) as built:
        yield built


@pytest_asyncio.fixture
async def flag_harness(engine, tmp_path) -> ReviewHarness:
    """Same station, but the judge reports a **major** issue (BF-04)."""
    async with _build_harness(engine, tmp_path, judge_issues=True) as built:
        yield built


@pytest_asyncio.fixture
async def partial_repair_harness(engine, tmp_path) -> ReviewHarness:
    """Same station, but the repair returns a partial output (empty)."""
    async with _build_harness(engine, tmp_path, partial_repair=True) as built:
        yield built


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
        assert seg["flag_reasons"] == []


async def test_flagged_segment_exposes_readable_flag_reasons(harness: ReviewHarness) -> None:
    """A flagged segment exposes readable reasons, without raw narrative text."""
    async with harness.session_factory() as session:
        translation = (
            await session.execute(
                select(Translation).where(Translation.segment_id == SEGMENTS[0])
            )
        ).scalar_one()
        translation.status = "flagged"
        deterministic = (
            await session.execute(
                select(QaResult).where(
                    QaResult.translation_id == translation.id,
                    QaResult.kind == "deterministic",
                )
            )
        ).scalar_one()
        deterministic.checks = json.dumps(
            [
                {
                    "name": "numbers",
                    "passed": False,
                    "severity": "blocking",
                    "details": "raw story text",
                }
            ]
        )
        deterministic.verdict = "flagged"
        judge = (
            await session.execute(
                select(QaResult).where(
                    QaResult.translation_id == translation.id,
                    QaResult.kind == "judge",
                )
            )
        ).scalar_one()
        judge.checks = json.dumps(
            {
                "issues": [
                    {
                        "segment_id": SEGMENTS[0],
                        "category": "accuracy",
                        "severity": "major",
                        "description": "raw story text",
                    }
                ],
                "confidence": 0.3,
                "notes": None,
            }
        )
        judge.verdict = "flagged"
        await session.commit()

    client = harness.client()
    async with client:
        await login(client, "admin", "admin")
        segment = (await client.get("/api/works/w1/chapters/1/segments")).json()[0]

    reasons = segment["flag_reasons"]
    assert segment["flag_severity"] == "blocking"
    assert reasons[0]["source"] == "status"
    assert reasons[0]["code"] == "status_flagged"
    assert reasons[0]["severity"] == "blocking"
    async with harness.session_factory() as session:
        view = await review_router.segment_view(session, SEGMENTS[0])
    assert view.flag_severity == "blocking", "même niveau sur la vue de segment"
    deterministic_reason = next(
        reason for reason in reasons if reason["code"] == "deterministic_check_failed"
    )
    assert deterministic_reason["severity"] == "blocking"
    assert deterministic_reason["detail"] == "numbers"
    judge_reason = next(reason for reason in reasons if reason["code"] == "judge_issue")
    assert judge_reason["severity"] == "major"
    assert judge_reason["segment_id"] == SEGMENTS[0]
    assert judge_reason["detail"] == "accuracy"
    confidence_reason = next(
        reason for reason in reasons if reason["code"] == "judge_low_confidence"
    )
    assert confidence_reason["confidence"] == 0.3
    assert all("raw story" not in (reason["detail"] or "") for reason in reasons)


async def test_warning_only_flag_is_not_blocking(harness: ReviewHarness) -> None:
    """A flag carried by a `warning` check/the judge stays `warning`, never `blocking`."""
    async with harness.session_factory() as session:
        translation = (
            await session.execute(select(Translation).where(Translation.segment_id == SEGMENTS[0]))
        ).scalar_one()
        translation.status = "flagged"
        deterministic = (
            await session.execute(
                select(QaResult).where(
                    QaResult.translation_id == translation.id,
                    QaResult.kind == "deterministic",
                )
            )
        ).scalar_one()
        deterministic.checks = json.dumps(
            [{"name": "ratio", "passed": False, "severity": "warning"}]
        )
        deterministic.verdict = "flagged"
        judge = (
            await session.execute(
                select(QaResult).where(
                    QaResult.translation_id == translation.id,
                    QaResult.kind == "judge",
                )
            )
        ).scalar_one()
        judge.checks = json.dumps(
            {
                "issues": [
                    {
                        "segment_id": SEGMENTS[0],
                        "category": "style",
                        "severity": "major",
                        "description": "registre",
                    }
                ],
                "confidence": 0.9,
                "notes": None,
            }
        )
        judge.verdict = "flagged"
        await session.commit()

    client = harness.client()
    async with client:
        await login(client, "admin", "admin")
        segment = (await client.get("/api/works/w1/chapters/1/segments")).json()[0]

    assert segment["flag_severity"] == "warning"
    assert segment["flag_reasons"][0]["severity"] == "warning"
    async with harness.session_factory() as session:
        view = await review_router.segment_view(session, SEGMENTS[0])
    assert view.flag_severity == "warning", "même niveau sur la vue de segment"


async def test_superseded_flagged_attempt_is_not_current(harness: ReviewHarness) -> None:
    """A superseded attempt carries neither the current status nor the flag reasons.

    The history keeps it (invariant 9), but only the current attempt
    feeds the display: an old flag cannot be presented as current.
    """
    async with harness.session_factory() as session:
        translation = (
            await session.execute(select(Translation).where(Translation.segment_id == SEGMENTS[0]))
        ).scalar_one()
        translation.status = "superseded"
        judge = (
            await session.execute(
                select(QaResult).where(
                    QaResult.translation_id == translation.id,
                    QaResult.kind == "judge",
                )
            )
        ).scalar_one()
        judge.checks = json.dumps(
            {
                "issues": [
                    {
                        "segment_id": SEGMENTS[0],
                        "category": "accuracy",
                        "severity": "major",
                        "description": "ancien défaut",
                    }
                ],
                "confidence": 0.3,
                "notes": None,
            }
        )
        judge.verdict = "flagged"
        await session.commit()

    client = harness.client()
    async with client:
        await login(client, "admin", "admin")
        segment = (await client.get("/api/works/w1/chapters/1/segments")).json()[0]

    assert segment["translation"] is None, "aucune tentative courante"
    assert segment["flag_reasons"] == []
    assert segment["flag_severity"] is None
    assert len(segment["history"]) == 1, "l'historique est conservé"
    async with harness.session_factory() as session:
        view = await review_router.segment_view(session, SEGMENTS[0])
    assert view.translation is None
    assert view.flag_reasons == []
    assert view.flag_severity is None


async def test_stale_text_is_visible_but_carries_no_current_flag(harness: ReviewHarness) -> None:
    """A `stale` row keeps its text and its status, never a current flag."""
    async with harness.session_factory() as session:
        translation = (
            await session.execute(select(Translation).where(Translation.segment_id == SEGMENTS[0]))
        ).scalar_one()
        translation.status = "stale"
        judge = (
            await session.execute(
                select(QaResult).where(
                    QaResult.translation_id == translation.id,
                    QaResult.kind == "judge",
                )
            )
        ).scalar_one()
        judge.checks = json.dumps(
            {
                "issues": [
                    {
                        "segment_id": SEGMENTS[0],
                        "category": "accuracy",
                        "severity": "major",
                        "description": "défaut avant invalidation",
                    }
                ],
                "confidence": 0.3,
                "notes": None,
            }
        )
        judge.verdict = "flagged"
        await session.commit()

    client = harness.client()
    async with client:
        await login(client, "admin", "admin")
        segment = (await client.get("/api/works/w1/chapters/1/segments")).json()[0]

    assert segment["translation"] is not None
    assert segment["translation"]["status"] == "stale", "texte invalidé toujours visible"
    assert segment["flag_reasons"] == []
    assert segment["flag_severity"] is None
    assert len(segment["history"]) == 1


async def test_historical_empty_judge_pass_reads_as_unavailable(harness: ReviewHarness) -> None:
    """Load 0.0 / no issue: normalized `unavailable=empty` in the read model.

    A pass persisted before the unavailability rule must not be read
    as a clean verdict (nor displayed with a 0.00 confidence).
    """
    async with harness.session_factory() as session:
        translation = (
            await session.execute(select(Translation).where(Translation.segment_id == SEGMENTS[0]))
        ).scalar_one()
        judge = (
            await session.execute(
                select(QaResult).where(
                    QaResult.translation_id == translation.id,
                    QaResult.kind == "judge",
                )
            )
        ).scalar_one()
        judge.checks = json.dumps({"issues": [], "confidence": 0.0, "notes": None})
        judge.verdict = "accepted"
        await session.commit()

    client = harness.client()
    async with client:
        await login(client, "admin", "admin")
        segment = (await client.get("/api/works/w1/chapters/1/segments")).json()[0]

    judge_qa = next(q for q in segment["qa"] if q["kind"] == "judge")
    assert judge_qa["checks"]["unavailable"] == "empty"
    assert segment["flag_severity"] is None


async def test_judge_unavailable_is_distinct_from_clean(harness: ReviewHarness) -> None:
    """The web reader distinguishes an unavailable judge from a clean verdict."""
    async with harness.session_factory() as session:
        translation = (
            await session.execute(
                select(Translation).where(Translation.segment_id == SEGMENTS[0])
            )
        ).scalar_one()
        judge = (
            await session.execute(
                select(QaResult).where(
                    QaResult.translation_id == translation.id,
                    QaResult.kind == "judge",
                )
            )
        ).scalar_one()
        judge.checks = json.dumps(
            {"issues": [], "confidence": None, "notes": None, "unavailable": "truncated"}
        )
        judge.score = None
        judge.verdict = "accepted"
        translation.status = "accepted"
        await session.commit()

    client = harness.client()
    async with client:
        await login(client, "admin", "admin")
        segment = (await client.get("/api/works/w1/chapters/1/segments")).json()[0]

    assert segment["translation"]["status"] == "accepted"
    judge_out = next(q for q in segment["qa"] if q["kind"] == "judge")
    assert judge_out["score"] is None, "aucun score fabriqué pour un juge indisponible"
    assert judge_out["checks"]["unavailable"] == "truncated"
    assert segment["flag_reasons"] == [], "un statut accepté n'expose pas de raison de flag"

    # Flagged status: the unavailability is an explicit reason, not a verdict.
    async with harness.session_factory() as session:
        translation = (
            await session.execute(
                select(Translation).where(Translation.segment_id == SEGMENTS[0])
            )
        ).scalar_one()
        translation.status = "flagged"
        await session.commit()

    client = harness.client()
    async with client:
        await login(client, "admin", "admin")
        segment = (await client.get("/api/works/w1/chapters/1/segments")).json()[0]
    codes = [reason["code"] for reason in segment["flag_reasons"]]
    assert "judge_unavailable" in codes
    unavailable = next(
        reason for reason in segment["flag_reasons"] if reason["code"] == "judge_unavailable"
    )
    assert unavailable["severity"] == "warning"
    assert unavailable["detail"] == "truncated"


async def test_malformed_qa_checks_do_not_break_segments(harness: ReviewHarness) -> None:
    """A historical/unreadable QA payload never produces a 500."""
    async with harness.session_factory() as session:
        translation = (
            await session.execute(
                select(Translation).where(Translation.segment_id == SEGMENTS[0])
            )
        ).scalar_one()
        translation.status = "flagged"
        for qa in (
            await session.execute(
                select(QaResult).where(QaResult.translation_id == translation.id)
            )
        ).scalars():
            if qa.kind == "deterministic":
                qa.checks = "not json"
            else:
                qa.checks = {"issues": "oops", "confidence": "high"}
                qa.verdict = None
        await session.commit()

    client = harness.client()
    async with client:
        await login(client, "admin", "admin")
        response = await client.get("/api/works/w1/chapters/1/segments")
    assert response.status_code == 200
    reasons = response.json()[0]["flag_reasons"]
    assert [reason["code"] for reason in reasons] == ["status_flagged"]
    assert reasons[0]["detail"] == "reason not recorded"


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
        # Provenance intact: attempt 1 is kept, replaced as final.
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
    """The flag follows the review: `chapters.status` reflects the state of the segments.

    A `flagged` chapter returns to `translated` as soon as its flagged segments are
    accepted - otherwise the badge was cleared only on the next translation.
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
    """Each segment exposes its expressions (entities) + terminology decision."""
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
    """The usage context lists the occurrences in the work, translation included."""
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")

        # Text query: empty `segment_terms` index -> fallback to the source.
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

        # By entity: indexed path (`segment_terms`).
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

        # A flagged segment is reported in the usage context.
        await client.patch(
            f"/api/segments/{SEGMENTS[0]}", headers=headers, json={"status": "flagged"}
        )
        flagged = (await client.get("/api/works/w1/expression-usages?q=林黛玉")).json()
        assert flagged["items"][0]["translation_status"] == "flagged"
        assert flagged["items"][0]["flagged"] is True

        # Without criteria: explicit refusal.
        bad = await client.get("/api/works/w1/expression-usages")
        assert bad.status_code == 400


async def test_manual_proposal_judged_before_acceptance(harness: ReviewHarness) -> None:
    """Two steps (W9): the manual proposal is judged before any acceptance.

    `evaluate=true` creates an evaluated draft (deterministic + judge, issues
    consultable) without touching the final; the acceptance then promotes the
    draft (the former final is replaced - invariant 9).
    """
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")

        # 1. Proposal submitted to the judge - the response does not wait for the LLM calls.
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

        # The out-of-request evaluation ran: the verdicts are on the draft.
        evaluated = (await client.get("/api/works/w1/chapters/1/segments")).json()[0]
        kinds = {q["kind"] for q in evaluated["qa"]}
        assert kinds == {"deterministic", "judge"}
        judge = next(q for q in evaluated["qa"] if q["kind"] == "judge")
        assert judge["judge_model"]  # judge provenance pinned (invariant 9)
        assert judge["score"] is not None
        assert isinstance(judge["checks"]["issues"], list)
        assert "confidence" in judge["checks"]
        det = next(q for q in evaluated["qa"] if q["kind"] == "deterministic")
        assert isinstance(det["checks"], list) and len(det["checks"]) > 0

        # Nothing is final: the former final is kept.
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

        # 2. Final acceptance: promotion of the draft.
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
        # The evaluation did cost LLM calls, logged (judge role).
        assert any(c.role == "judge" for c in calls)


async def test_original_score_comparison_on_proposal(harness: ReviewHarness) -> None:
    """The original score is comparable to that of the proposal (same protocol).

    The replaced row without a verdict receives the same evaluation (deterministic +
    judge) as the proposal: `original_qa` exposes the same score grid.
    An already evaluated row is reused as is - never re-evaluated.
    """
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")

        # SEGMENTS[1]: the replaced row has no QA -> it is evaluated
        # (best effort) before the proposal, to make the comparison fair.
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
        assert original["score_version"] == routing.SEGMENT_SCORE_VERSION
        assert original["judge_model"]
        assert judge["score"] is not None

        # SEGMENTS[0]: the replaced row already carries a pinned verdict (0.9),
        # visible from the proposal response and never re-evaluated.
        proposed0 = await client.patch(
            f"/api/segments/{SEGMENTS[0]}",
            headers=headers,
            json={"texte": "Lin Daiyu s'éveilla.", "reason": "relecture", "evaluate": True},
        )
        assert proposed0.status_code == 200
        seeded = next(q for q in proposed0.json()["original_qa"] if q["kind"] == "judge")
        assert seeded["score"] == 0.9
        assert seeded["score_version"] == routing.SEGMENT_SCORE_VERSION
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


async def test_original_score_hidden_for_legacy_protocol(harness: ReviewHarness) -> None:
    """A score from another protocol is never compared (migration `0021`).

    The replaced row carries a historical score (`score_version` NULL, confidence
    x severity scale): the comparison **masks** it (`score=None`,
    `score_version` exposed for provenance) - never a delta between two
    scoring grids. The proposal, for its part, is scored with the current
    protocol.
    """
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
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
            judge_row = (
                (
                    await session.execute(
                        select(QaResult).where(
                            QaResult.translation_id == baseline.id, QaResult.kind == "judge"
                        )
                    )
                )
                .scalars()
                .one()
            )
            judge_row.score = 0.42  # historical scale
            judge_row.score_version = None  # written before migration 0021
            await session.commit()

        proposed = await client.patch(
            f"/api/segments/{SEGMENTS[0]}",
            headers=headers,
            json={"texte": "Lin Daiyu s'éveilla.", "reason": "relecture", "evaluate": True},
        )
        assert proposed.status_code == 200
        evaluated = (await client.get("/api/works/w1/chapters/1/segments")).json()[0]
        original = next(q for q in evaluated["original_qa"] if q["kind"] == "judge")
        judge = next(q for q in evaluated["qa"] if q["kind"] == "judge")
        assert original["score"] is None, "jamais de comparaison entre deux versions de score"
        assert original["score_version"] is None
        assert judge["score"] is not None
        assert judge["score_version"] == routing.SEGMENT_SCORE_VERSION


async def test_proposal_lifecycle_guards(harness: ReviewHarness) -> None:
    """The proposal lifecycle is locked (W9): never a blind promotion.

    `evaluate` + `status` is refused (promotion is a separate request); a
    proposal without a judge verdict cannot be promoted; `rejected`
    discards it and leaves the previous final in place; re-proposing supersedes the
    previous draft (never two open proposals).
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

        # Draft without a verdict (evaluation not finished): promotion impossible.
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

        # Explicit rejection: the proposal is discarded, the final stays current.
        rejected = await client.patch(
            f"/api/segments/{SEGMENTS[0]}", headers=headers, json={"status": "rejected"}
        )
        assert rejected.status_code == 200
        body = rejected.json()
        assert body["translation"]["texte"] == "traduction 0"
        assert body["translation"]["status"] == "accepted"

        # Re-proposing: the previous draft is superseded, never orphaned.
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
    """Targeted re-translation: new attempt **with** QA and routing (BF-04).

    The machine publication goes through the deterministic checks and the judge of the
    normal pass - never an automatic `accepted`. The window QA is
    attached to the published row (BF-10) and visible in review.
    """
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
        # QA published on the re-translated row: deterministic + judge verdict.
        assert {q["kind"] for q in body["qa"]} == {"deterministic", "judge"}
        assert {q["verdict"] for q in body["qa"]} == {"accepted"}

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
        # 1 scene analysis (F-5: the attempt frame carries it - replayed
        # from cache when the window already produced it) + 1 translation + the
        # judge passes (`judge_passes`) + the "metadata" stage (E-4) - the
        # QA is not bypassed: the judge calls are logged.
        assert len(calls) == 6
        assert [c.role for c in calls].count("translator") == 2
        assert [c.role for c in calls].count("judge") == 3
        assert [c.role for c in calls].count("analyst") == 1
        # Provenance: the row produced by the repair prompt carries its
        # fingerprint (plan §2.3).
        assert next(r for r in rows if r.status == "accepted").prompt_fingerprint


async def test_retranslate_partial_repair_carries_previous_fingerprint(
    partial_repair_harness: ReviewHarness,
) -> None:
    """Partial repair output: fallback to the current text, provenance reported.

    The text not produced by the repair prompt does **not** carry its
    fingerprint - otherwise the "produced by an earlier version of the
    prompt" indicator can no longer flag the row (invariant 9, plan §2.3).
    """
    client = partial_repair_harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        response = await client.post(
            f"/api/segments/{SEGMENTS[0]}/retranslate", headers=headers
        )
        assert response.status_code == 200
        body = response.json()
        assert body["translation"]["texte"] == "traduction 0"

        async with partial_repair_harness.session_factory() as session:
            rows = (
                (
                    await session.execute(
                        select(Translation).where(Translation.segment_id == SEGMENTS[0])
                    )
                )
                .scalars()
                .all()
            )
    current_row = next(r for r in rows if r.status in ("accepted", "flagged"))
    assert current_row.texte == "traduction 0"
    assert current_row.prompt_fingerprint is None


async def test_retranslate_with_judge_issue_is_flagged(flag_harness: ReviewHarness) -> None:
    """A major judge issue -> publication `flagged`, never `accepted` (BF-04)."""
    client = flag_harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        response = await client.post(
            f"/api/segments/{SEGMENTS[0]}/retranslate", headers=headers
        )
        assert response.status_code == 200
        body = response.json()
        assert body["translation"]["status"] == "flagged"
        assert body["translation"]["attempt"] == 2
        qa = {q["kind"]: q for q in body["qa"]}
        assert qa["judge"]["verdict"] == "flagged"
        assert qa["deterministic"]["verdict"] == "flagged"

        async with flag_harness.session_factory() as session:
            rows = (
                (
                    await session.execute(
                        select(Translation).where(Translation.segment_id == SEGMENTS[0])
                    )
                )
                .scalars()
                .all()
            )
        assert {r.status for r in rows} == {"superseded", "flagged"}


# ------------------------------------------------------ BF-06: execution guards


async def test_retranslate_refused_while_a_job_is_active(harness: ReviewHarness) -> None:
    """The review does not write while a job writes: same locks as `start()` (BF-06)."""
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        async with harness.session_factory() as session:
            job = Job(
                work_id="w1", stage="translate", status="running", params={}, triggered_by="admin"
            )
            session.add(job)
            await session.commit()
            await session.refresh(job)
            job_id = job.id

        refused = await client.post(
            f"/api/segments/{SEGMENTS[0]}/retranslate", headers=headers
        )
        assert refused.status_code == 409

        forced = await client.post(
            "/api/works/w1/chapters/1/retranslate", headers=headers, json={"force": True}
        )
        assert forced.status_code == 409

        async with harness.session_factory() as session:
            row = await session.get(Job, job_id)
            row.status = "canceled"
            await session.commit()

        ok = await client.post(f"/api/segments/{SEGMENTS[0]}/retranslate", headers=headers)
        assert ok.status_code == 200


async def test_retranslate_refused_on_archived_work(harness: ReviewHarness) -> None:
    """No LLM mutation on an archived work (BF-06)."""
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        archived = await client.delete("/api/works/w1", headers=headers)
        assert archived.status_code == 200

        refused = await client.post(
            f"/api/segments/{SEGMENTS[0]}/retranslate", headers=headers
        )
        assert refused.status_code == 409

        export = await client.post(
            "/api/works/w1/export", headers=headers, json={"glossary": True}
        )
        assert export.status_code == 409

        proposed = await client.patch(
            f"/api/segments/{SEGMENTS[0]}",
            headers=headers,
            json={"texte": "proposition interdite", "evaluate": True},
        )
        assert proposed.status_code == 409
        async with harness.session_factory() as session:
            calls = (await session.execute(select(LlmCall))).scalars().all()
        assert calls == [], "une œuvre archivée ne doit lancer aucune évaluation LLM"


async def test_retranslate_refused_while_budget_paused(harness: ReviewHarness) -> None:
    """Budget pause: no re-translation, no LLM call (BF-06)."""
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        paused = await client.post("/api/budget/pause", headers=headers)
        assert paused.status_code == 200

        refused = await client.post(
            f"/api/segments/{SEGMENTS[0]}/retranslate", headers=headers
        )
        assert refused.status_code == 409
        async with harness.session_factory() as session:
            calls = (await session.execute(select(LlmCall))).scalars().all()
        assert calls == []

        await client.post("/api/budget/resume", headers=headers)
        ok = await client.post(f"/api/segments/{SEGMENTS[0]}/retranslate", headers=headers)
        assert ok.status_code == 200


async def test_retranslate_holds_job_lock_until_completion(harness: ReviewHarness, monkeypatch) -> None:
    """BF-06: no other job starts during the direct re-translation.

    The first LLM call is blocked: the review request has already created its
    own `translate` job, whose lock must stay active until its end.
    """
    original_factory = harness.manager._gateway_factory
    assert original_factory is not None
    started, release = asyncio.Event(), asyncio.Event()
    blocked = False

    async def blocking_factory(run_id: str) -> Any:
        gateway = await original_factory(run_id)
        original_transport = gateway._transport
        assert original_transport is not None

        async def transport(model: str, body: dict[str, Any]) -> Any:
            nonlocal blocked
            if not blocked:
                blocked = True
                started.set()
                await release.wait()
            return await original_transport(model, body)

        gateway._transport = transport
        return gateway

    monkeypatch.setattr(harness.manager, "_gateway_factory", blocking_factory)
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        pending = asyncio.create_task(
            client.post(f"/api/segments/{SEGMENTS[0]}/retranslate", headers=headers)
        )
        await asyncio.wait_for(started.wait(), timeout=15)
        try:
            conflict = await client.post(
                "/api/works/w1/jobs",
                headers=headers,
                json={"stage": "translate", "params": {}},
            )
            assert conflict.status_code == 409
        finally:
            release.set()
        completed = await asyncio.wait_for(pending, timeout=30)
        assert completed.status_code == 200


# ------------------------------------------------------- BF-10: shared window QA

async def _seed_two_segment_chapter(session_factory: Any) -> tuple[str, str]:
    """Chapter 3: two segments published in the **same** window (same `context_hash`),
    QA anchored on the first row - the convention of `_persist_qa`."""
    ids = ("w1.c0003.p00001", "w1.c0003.p00002")
    async with session_factory() as session:
        session.add(
            ChapterRow(
                id="w1.c0003", work_id="w1", index=3, status="translated", segment_count=2
            )
        )
        for idx, seg_id in enumerate(ids):
            session.add(
                SegmentRow(
                    id=seg_id,
                    chapter_id="w1.c0003",
                    index=idx,
                    source_text=f"source {idx}",
                    source_hash=f"h{idx}",
                    char_count=8,
                )
            )
        await session.commit()
        for idx, seg_id in enumerate(ids):
            session.add(
                Translation(
                    segment_id=seg_id,
                    attempt=1,
                    texte=f"fenêtre {idx}",
                    context_hash="hash-fenetre",
                    idempotency_key=f"tr3-{idx}",
                    model="m",
                    prompt_version="v3",
                    bible_version=1,
                    status="accepted",
                )
            )
        await session.commit()
        rows = (
            (
                await session.execute(
                    select(Translation).where(Translation.segment_id.in_(ids)).order_by(Translation.id)
                )
            )
            .scalars()
            .all()
        )
        anchor = rows[0].id
        session.add(
            QaResult(
                translation_id=anchor,
                kind="deterministic",
                checks=json.dumps([{"name": "names", "passed": True}]),
                verdict="accepted",
            )
        )
        session.add(
            QaResult(
                translation_id=anchor,
                kind="judge",
                score=0.8,
                verdict="accepted",
                judge_model="openai/gpt-5",
            )
        )
        await session.commit()
    return ids


async def test_window_qa_shared_with_every_segment(harness: ReviewHarness) -> None:
    """The window QA is visible on **all** its segments (BF-10).

    Attached to the anchor row on publication, it is resolved by context hash
    for the sibling segments - no more segment without a check or verdict.
    """
    ids = await _seed_two_segment_chapter(harness.session_factory)
    client = harness.client()
    async with client:
        await login(client, "admin", "admin")
        segments = (await client.get("/api/works/w1/chapters/3/segments")).json()
        assert [s["id"] for s in segments] == list(ids)
        for seg in segments:
            assert {q["kind"] for q in seg["qa"]} == {"deterministic", "judge"}
            assert {q["verdict"] for q in seg["qa"]} == {"accepted"}


async def test_segment_flag_reasons_are_localized_per_segment(harness: ReviewHarness) -> None:
    """Two segments sharing a deterministic check expose their own evidence.

    The window QA is shared, but each row shows only the evidence
    localized on its segment (no more generic reason when the evidence exists);
    the judge quote and the expected form are present in the JSON.
    """
    ids = await _seed_two_segment_chapter(harness.session_factory)
    async with harness.session_factory() as session:
        translations = (
            (
                await session.execute(
                    select(Translation).where(Translation.segment_id.in_(ids))
                )
            )
            .scalars()
            .all()
        )
        for translation in translations:
            translation.status = "flagged"
        anchor = next(item for item in translations if item.segment_id == ids[0])
        deterministic = (
            await session.execute(
                select(QaResult).where(
                    QaResult.translation_id == anchor.id,
                    QaResult.kind == "deterministic",
                )
            )
        ).scalar_one()
        deterministic.checks = json.dumps(
            [
                {
                    "name": "names",
                    "passed": False,
                    "severity": "warning",
                    "segment_ids": list(ids),
                    "evidence": [
                        {"segment_id": ids[0], "kind": "missing", "expected": "Lin Daiyu"},
                        {
                            "segment_id": ids[1],
                            "kind": "stray",
                            "expected": "Bao Yu",
                            "found": "Daiyu",
                        },
                    ],
                }
            ]
        )
        deterministic.verdict = "flagged"
        judge = (
            await session.execute(
                select(QaResult).where(
                    QaResult.translation_id == anchor.id,
                    QaResult.kind == "judge",
                )
            )
        ).scalar_one()
        judge.checks = json.dumps(
            {
                "issues": [
                    {
                        "segment_id": ids[0],
                        "category": "accuracy",
                        "severity": "major",
                        "description": "raw story text",
                        "quote": "\u00c9lise \u9edb",
                    },
                    {
                        "segment_id": ids[1],
                        "category": "style",
                        "severity": "major",
                        "description": "raw story text",
                        "quote": "Bao Yu",
                    },
                ],
                "confidence": 0.9,
                "notes": None,
            }
        )
        judge.verdict = "flagged"
        await session.commit()

    client = harness.client()
    async with client:
        await login(client, "admin", "admin")
        segments = (await client.get("/api/works/w1/chapters/3/segments")).json()

    first, second = segments
    assert [reason["code"] for reason in first["flag_reasons"]] == [
        "status_flagged",
        "bible_name_missing",
        "judge_issue",
    ]
    missing = next(
        reason for reason in first["flag_reasons"] if reason["code"] == "bible_name_missing"
    )
    assert missing["segment_id"] == ids[0]
    assert missing["expected"] == "Lin Daiyu"
    assert missing["quote"] is None
    first_judge = next(
        reason for reason in first["flag_reasons"] if reason["code"] == "judge_issue"
    )
    assert first_judge["quote"] == "\u00c9lise \u9edb"

    assert [reason["code"] for reason in second["flag_reasons"]] == [
        "status_flagged",
        "bible_name_stray",
        "judge_issue",
    ]
    stray = next(
        reason for reason in second["flag_reasons"] if reason["code"] == "bible_name_stray"
    )
    assert stray["segment_id"] == ids[1]
    assert stray["expected"] == "Bao Yu"
    assert stray["quote"] == "Daiyu"
    second_judge = next(
        reason for reason in second["flag_reasons"] if reason["code"] == "judge_issue"
    )
    assert second_judge["quote"] == "Bao Yu"
    assert all(
        "deterministic_check_failed" not in {reason["code"] for reason in segment["flag_reasons"]}
        for segment in segments
    )


async def test_targeted_retranslation_replaces_window_qa_for_every_segment(
    harness: ReviewHarness,
) -> None:
    """BF-10: a new targeted attempt replaces the QA of the whole window.

    The former anchor stays open on the first segment; the second row
    receives a more recent attempt and QA, with the same `context_hash`.
    All the segments must then expose this latest publication.
    """
    ids = await _seed_two_segment_chapter(harness.session_factory)
    async with harness.session_factory() as session:
        old_target = (
            await session.execute(select(Translation).where(Translation.segment_id == ids[1]))
        ).scalar_one()
        old_target.status = "superseded"
        replacement = Translation(
            segment_id=ids[1],
            attempt=2,
            texte="nouvelle cible",
            context_hash="hash-fenetre",
            idempotency_key="tr3-cible-2",
            model="m",
            prompt_version="v3",
            bible_version=1,
            status="flagged",
        )
        session.add(replacement)
        await session.flush()
        session.add_all(
            [
                QaResult(
                    translation_id=replacement.id,
                    kind="deterministic",
                    checks=json.dumps([{"name": "names", "passed": False}]),
                    verdict="flagged",
                ),
                QaResult(
                    translation_id=replacement.id,
                    kind="judge",
                    score=0.1,
                    verdict="flagged",
                    judge_model="new-judge",
                ),
            ]
        )
        await session.commit()

    client = harness.client()
    async with client:
        await login(client, "admin", "admin")
        segments = (await client.get("/api/works/w1/chapters/3/segments")).json()
        assert [s["id"] for s in segments] == list(ids)
        for segment in segments:
            assert {q["verdict"] for q in segment["qa"]} == {"flagged"}
            judge = next(q for q in segment["qa"] if q["kind"] == "judge")
            assert judge["score"] == 0.1
            assert judge["judge_model"] == "new-judge"

        # A promoted human proposal keeps its own QA but never becomes
        # the machine anchor of its siblings, even with a higher attempt.
        async with harness.session_factory() as session:
            old_anchor = (
                await session.execute(select(Translation).where(Translation.segment_id == ids[0]))
            ).scalar_one()
            old_anchor.status = "superseded"
            human = Translation(
                segment_id=ids[0],
                attempt=3,
                texte="édition humaine",
                context_hash="hash-fenetre",
                idempotency_key="human-cible-3",
                model="human",
                status="accepted",
            )
            session.add(human)
            await session.flush()
            session.add(
                QaResult(
                    translation_id=human.id,
                    kind="judge",
                    score=0.9,
                    verdict="accepted",
                    judge_model="human-review",
                )
            )
            await session.commit()
        mixed = (await client.get("/api/works/w1/chapters/3/segments")).json()
        human_judge = next(q for q in mixed[0]["qa"] if q["kind"] == "judge")
        machine_judge = next(q for q in mixed[1]["qa"] if q["kind"] == "judge")
        assert human_judge["judge_model"] == "human-review"
        assert machine_judge["judge_model"] == "new-judge"


async def test_proposal_on_sibling_reuses_window_qa(harness: ReviewHarness) -> None:
    """A proposal on a sibling segment reuses the reference QA (BF-10).

    The replaced row shares the window QA: it is **not** re-evaluated
    - a single judgment call (that of the proposal), never two.
    """
    ids = await _seed_two_segment_chapter(harness.session_factory)
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        segments = (await client.get("/api/works/w1/chapters/3/segments")).json()
        current_id = segments[1]["translation"]["id"]
        proposed = await client.patch(
            f"/api/segments/{ids[1]}",
            headers=headers,
            json={
                "texte": "proposition frère",
                "reason": "relecture",
                "evaluate": True,
                "expected_translation_id": current_id,
            },
        )
        assert proposed.status_code == 200
        async with harness.session_factory() as session:
            calls = (await session.execute(select(LlmCall))).scalars().all()
        # `evaluate_candidate` = a single evaluation (3 judge passes): the shared
        # reference QA of the window is **not** re-evaluated (BF-10).
        assert len(calls) == 3, "la QA de référence partagée n'est pas ré-évaluée"
        assert {c.role for c in calls} == {"judge"}


# ---------------------------------------------- BF-12: optimistic edit lock


async def test_edit_with_stale_expected_translation_conflicts(harness: ReviewHarness) -> None:
    """A stale translation identifier is refused **without supersession** (BF-12)."""
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        before = (await client.get("/api/works/w1/chapters/1/segments")).json()[0]
        displayed_id = before["translation"]["id"]

        retr = await client.post(
            f"/api/segments/{SEGMENTS[0]}/retranslate", headers=headers
        )
        assert retr.status_code == 200
        fresh_id = retr.json()["translation"]["id"]
        assert fresh_id != displayed_id

        stale = await client.patch(
            f"/api/segments/{SEGMENTS[0]}",
            headers=headers,
            json={
                "texte": "modification périmée",
                "expected_translation_id": displayed_id,
            },
        )
        assert stale.status_code == 409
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
        assert "modification périmée" not in {r.texte for r in rows}
        assert {r.status for r in rows} == {"superseded", "accepted"}

        ok = await client.patch(
            f"/api/segments/{SEGMENTS[0]}",
            headers=headers,
            json={
                "texte": "correction courante",
                "reason": "relecture",
                "expected_translation_id": fresh_id,
            },
        )
        assert ok.status_code == 200
        assert ok.json()["translation"]["texte"] == "correction courante"


async def test_concurrent_edits_with_same_expected_id_only_one_wins(harness: ReviewHarness) -> None:
    """BF-12: two concurrent edits cannot both pass."""
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        before = (await client.get("/api/works/w1/chapters/1/segments")).json()[0]
        displayed_id = before["translation"]["id"]

        def payload(text: str) -> dict[str, Any]:
            return {"texte": text, "reason": "concurrence", "expected_translation_id": displayed_id}

        first, second = await asyncio.gather(
            client.patch(f"/api/segments/{SEGMENTS[0]}", headers=headers, json=payload("édition A")),
            client.patch(f"/api/segments/{SEGMENTS[0]}", headers=headers, json=payload("édition B")),
        )
        assert sorted([first.status_code, second.status_code]) == [200, 409]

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
        open_rows = [row for row in rows if row.status in {"accepted", "flagged", "draft"}]
        assert len(open_rows) == 1
        assert open_rows[0].texte in {"édition A", "édition B"}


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


async def test_invalidate_scans_before_taking_the_write_lock(
    harness: ReviewHarness, monkeypatch
) -> None:
    """The read-only replay precedes the short write lock (finding 5)."""
    order: list[str] = []
    original_find = invalidation.find_stale_chapters
    original_lock = review_router._lock_review_write

    async def find_spy(*args: Any, **kwargs: Any) -> Any:
        order.append("scan")
        return await original_find(*args, **kwargs)

    async def lock_spy(*args: Any, **kwargs: Any) -> Any:
        order.append("lock")
        return await original_lock(*args, **kwargs)

    monkeypatch.setattr(invalidation, "find_stale_chapters", find_spy)
    monkeypatch.setattr(review_router, "_lock_review_write", lock_spy)

    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        response = await client.post("/api/works/w1/invalidate", headers=headers)
    assert response.status_code == 200, response.text
    assert order == ["scan", "lock"]


async def test_audit_findings_expose_severity_and_persisted_rounds(
    harness: ReviewHarness,
) -> None:
    """G-1/G-4: the API exposes the severity and the persisted rounds (append-only)."""
    async with harness.session_factory() as session:
        session.add_all(
            [
                AuditFindingRow(
                    work_id="w1",
                    round=0,
                    kind="term_variant",
                    severity="blocking",
                    entity_id="e1",
                    segment_id=SEGMENTS[0],
                    details="forme parasite",
                    status="repaired",
                ),
                AuditFindingRow(
                    work_id="w1",
                    round=0,
                    kind="new_entity",
                    severity="warning",
                    entity_id="e2",
                    segment_id=None,
                    details="entité non décidée",
                    status="reported",
                ),
                AuditFindingRow(
                    work_id="w1",
                    round=1,
                    kind="tu_vous",
                    severity="blocking",
                    entity_id=None,
                    segment_id=SEGMENTS[1],
                    details="tutoiement",
                    status="remaining",
                ),
            ]
        )
        await session.commit()

    client = harness.client()
    async with client:
        await login(client, "admin", "admin")
        response = await client.get("/api/works/w1/audit/history")
        assert response.status_code == 200
        records = response.json()
        assert [(r["round"], r["kind"], r["severity"], r["status"]) for r in records] == [
            (1, "tu_vous", "blocking", "remaining"),
            (0, "term_variant", "blocking", "repaired"),
            (0, "new_entity", "warning", "reported"),
        ]
        assert records[0]["segment_id"] == SEGMENTS[1]
        assert records[0]["created_at"]

        limited = await client.get("/api/works/w1/audit/history?limit=1")
        assert limited.status_code == 200
        assert len(limited.json()) == 1

        live = await client.get("/api/works/w1/audit")
        assert live.status_code == 200
        assert all(item["severity"] in {"blocking", "warning"} for item in live.json())

        missing = await client.get("/api/works/nope/audit/history")
        assert missing.status_code == 404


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
        assert download.content[:2] == b"PK"  # EPUB container (zip)

        # Identifier outside the artifact store -> refused (no arbitrary read).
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
        assert (
            body["total_calls"] == 6
        )  # 1 scene analysis (F-5) + 1 translation + judge passes + metadata (E-4)
        roles = {entry["role"] for entry in body["by_role"]}
        assert {"translator", "judge"} <= roles
        assert body["total_cost_usd"] >= 0
        direct_cost = float(body["total_cost_usd"])
        assert direct_cost == 6.0

        # BF-15: the five production families enter the work cost only once;
        # bench and the other works stay out of scope.
        extra_costs = {
            "prepass-w1": 0.5,
            "seam-w1": 0.25,
            "retranslate-w1": 0.75,  # former direct runs, still counted
            "review-w1": 1.5,
        }
        async with harness.session_factory() as session:
            for run_id, cost in extra_costs.items():
                session.add(
                    LlmCall(
                        run_id=run_id,
                        role="translator",
                        model="m",
                        prompt_version="v",
                        latency_ms=1,
                        cost_usd=cost,
                        created_at=datetime.now(UTC),
                    )
                )
            for run_id in ("bench-w1", "translate-w2"):
                session.add(
                    LlmCall(
                        run_id=run_id,
                        role="translator",
                        model="m",
                        prompt_version="v",
                        latency_ms=1,
                        cost_usd=100.0,
                        created_at=datetime.now(UTC),
                    )
                )
            await session.commit()
        work = (await client.get("/api/works/w1")).json()
        assert work["cost_usd"] == direct_cost + sum(extra_costs.values()) == 9.0


async def test_glossary_export_route_contract_and_read_only(harness: ReviewHarness) -> None:
    async with harness.session_factory() as session:
        session.add(EntityRow(id="e2", work_id="w1", type="place", canonical_form="Luoyang"))
        session.add(
            TermDecisionRow(
                entity_id="e2",
                target_form="Luoyang",
                strategie="transliterate",
                version=1,
                auteur="inherited",
                origin_work_id="w0",
                origin_ref_id="e9",
            )
        )
        await session.commit()

    async def snapshot() -> tuple[object, ...]:
        async with harness.session_factory() as session:
            bible = await persist.load_bible_terms(session, "w1")
            assert bible is not None
            decisions = tuple(
                sorted(
                    (d.id, d.entity_id, d.target_form, d.version, d.auteur)
                    for d in bible.decisions
                )
            )
            translations = tuple(
                sorted(
                    (row.segment_id, row.attempt, row.context_hash)
                    for row in (await session.execute(select(Translation))).scalars()
                )
            )
            return (bible.version, decisions, translations)

    before = await snapshot()
    client = harness.client()
    async with client:
        await login(client, "admin", "admin")
        first = await client.get("/api/works/w1/glossary-export")
        second = await client.get("/api/works/w1/glossary-export")
        assert first.status_code == 200
        assert first.text == second.text
        payload = first.json()
        assert payload["schema_version"] == 1
        assert payload["work_id"] == "w1"
        assert payload["target_language"] == "fr"
        assert payload["entry_count"] == 2
        assert payload["own_count"] == 1
        assert payload["inherited_count"] == 1
        by_entity = {entry["entity_id"]: entry for entry in payload["entries"]}
        assert by_entity["e1"]["inherited"] is False
        assert by_entity["e1"]["origin_work_id"] is None
        assert by_entity["e2"]["inherited"] is True
        assert by_entity["e2"]["source_form"] == "Luoyang"
        assert by_entity["e2"]["origin_work_id"] == "w0"
        assert by_entity["e2"]["origin_ref_id"] == "e9"
    assert await snapshot() == before

    async with harness.client() as anonymous:
        assert (
            await anonymous.get("/api/works/w1/glossary-export")
        ).status_code == 401

    await make_user(harness.app, "glossaryreader", "glossarypass1", "reader")
    async with harness.client() as reader:
        await login(reader, "glossaryreader", "glossarypass1")
        assert (await reader.get("/api/works/w1/glossary-export")).status_code == 200

    async with harness.client() as missing:
        await login(missing, "admin", "admin")
        assert (
            await missing.get("/api/works/nope/glossary-export")
        ).status_code == 404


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


async def test_author_notes_display_edit_delete(harness: ReviewHarness) -> None:
    """E-5: author notes listed, edited and deleted from the review.

    The cause (`rule` / `repeated-header`) is immutable: the edit applies only
    to the text; the deletion is a traced human decision (audit).
    """
    from factory.db.orm import ChapterAuthorNote

    async with harness.session_factory() as session:
        session.add(ChapterAuthorNote(chapter_id="w1.c0001", text="Translator: Ash", cause="rule"))
        session.add(
            ChapterAuthorNote(
                chapter_id="w1.c0001", text="Fantasy Translations", cause="repeated-header"
            )
        )
        session.add(ChapterAuthorNote(chapter_id="w1.c0002", text="Note de tête", cause="rule"))
        await session.commit()

    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")

        notes = (await client.get("/api/works/w1/chapters/1/author-notes")).json()
        assert [(n["text"], n["cause"], n["chapter_index"]) for n in notes] == [
            ("Translator: Ash", "rule", 1),
            ("Fantasy Translations", "repeated-header", 1),
        ]
        note_id = notes[0]["id"]

        edited = await client.patch(
            f"/api/author-notes/{note_id}", headers=headers, json={"text": "Traduction : Ash"}
        )
        assert edited.status_code == 200
        body = edited.json()
        assert body["text"] == "Traduction : Ash"
        assert body["cause"] == "rule"
        assert body["chapter_index"] == 1

        missing = await client.patch(
            "/api/author-notes/9999", headers=headers, json={"text": "x"}
        )
        assert missing.status_code == 404

        deleted = await client.delete(f"/api/author-notes/{note_id}", headers=headers)
        assert deleted.status_code == 200
        remaining = (await client.get("/api/works/w1/chapters/1/author-notes")).json()
        assert [n["text"] for n in remaining] == ["Fantasy Translations"]

        other = (await client.get("/api/works/w1/chapters/2/author-notes")).json()
        assert [n["text"] for n in other] == ["Note de tête"]


async def _active_model(
    harness: ReviewHarness,
    *,
    name: str = "m/proposal",
    active: bool = True,
    reasoning_options: dict[str, Any] | None = None,
) -> int:
    """Adds a model to the test instance and returns its `llm_models.id`."""
    async with harness.session_factory() as session:
        backend = (await session.execute(select(LlmBackend))).scalars().first()
        assert backend is not None
        row = LlmModel(
            backend_id=backend.id,
            model_name=name,
            source="manual",
            active=active,
            reasoning_options=reasoning_options,
        )
        session.add(row)
        await session.commit()
        await session.refresh(row)
        return row.id


async def test_ai_proposal_returns_text_without_persisting(harness: ReviewHarness) -> None:
    """The AI proposal fills the editor but writes no translation or QA."""
    model_id = await _active_model(harness)
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        async with harness.session_factory() as session:
            before = [
                (r.id, r.attempt, r.status, r.texte)
                for r in (
                    await session.execute(
                        select(Translation).where(Translation.segment_id == SEGMENTS[0])
                    )
                )
                .scalars()
                .all()
            ]
            total_before = len((await session.execute(select(Translation))).scalars().all())
            qa_before = len((await session.execute(select(QaResult))).scalars().all())

        response = await client.post(
            f"/api/segments/{SEGMENTS[0]}/ai-proposal",
            headers=headers,
            json={"model": model_id},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["text"] == "Lin Daiyu s'éveilla."
        assert body["model"] == "m/proposal"
        assert body["model_label"].endswith("m/proposal")
        assert body["latency_ms"] >= 0
        assert body["cost_usd"] == 1.0
        assert body["cached"] is False
        # No secret or raw prompt in the response.
        assert "messages" not in body and "prompt" not in body and "api_key" not in body

        async with harness.session_factory() as session:
            after = [
                (r.id, r.attempt, r.status, r.texte)
                for r in (
                    await session.execute(
                        select(Translation).where(Translation.segment_id == SEGMENTS[0])
                    )
                )
                .scalars()
                .all()
            ]
            total_after = len((await session.execute(select(Translation))).scalars().all())
            qa_after = len((await session.execute(select(QaResult))).scalars().all())
            calls = (await session.execute(select(LlmCall))).scalars().all()
        assert after == before
        assert total_after == total_before
        assert qa_after == qa_before
        translator_calls = [c for c in calls if c.role == "translator"]
        assert len(translator_calls) == 1
        assert translator_calls[0].model == "m/proposal"
        assert translator_calls[0].idempotency_key is not None
        assert translator_calls[0].idempotency_key.startswith("ai-proposal")


async def test_ai_proposal_is_cached_on_repeat(harness: ReviewHarness) -> None:
    """An identical request is served from cache: no new LLM request."""
    model_id = await _active_model(harness)
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        first = await client.post(
            f"/api/segments/{SEGMENTS[0]}/ai-proposal",
            headers=headers,
            json={"model": model_id},
        )
        assert first.status_code == 200, first.text
        assert first.json()["cached"] is False
        async with harness.session_factory() as session:
            calls_after_first = len((await session.execute(select(LlmCall))).scalars().all())

        second = await client.post(
            f"/api/segments/{SEGMENTS[0]}/ai-proposal",
            headers=headers,
            json={"model": model_id},
        )
        assert second.status_code == 200, second.text
        assert second.json()["cached"] is True
        assert second.json()["text"] == first.json()["text"]
        async with harness.session_factory() as session:
            calls_after_second = len((await session.execute(select(LlmCall))).scalars().all())
        assert calls_after_second == calls_after_first


async def test_ai_proposal_rejects_unknown_or_inactive_model(harness: ReviewHarness) -> None:
    inactive_id = await _active_model(harness, name="m/inactive", active=False)
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        unknown = await client.post(
            f"/api/segments/{SEGMENTS[0]}/ai-proposal",
            headers=headers,
            json={"model": 999999},
        )
        assert unknown.status_code == 404
        inactive = await client.post(
            f"/api/segments/{SEGMENTS[0]}/ai-proposal",
            headers=headers,
            json={"model": inactive_id},
        )
        assert inactive.status_code == 409


async def test_ai_proposal_rejects_disabled_backend(harness: ReviewHarness) -> None:
    model_id = await _active_model(harness)
    async with harness.session_factory() as session:
        backend = (await session.execute(select(LlmBackend))).scalars().first()
        assert backend is not None
        backend.enabled = False
        await session.commit()
    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        refused = await client.post(
            f"/api/segments/{SEGMENTS[0]}/ai-proposal",
            headers=headers,
            json={"model": model_id},
        )
        assert refused.status_code == 409


async def test_ai_proposal_requires_editor_and_csrf(harness: ReviewHarness) -> None:
    model_id = await _active_model(harness)
    await make_user(harness.app, "reader2", "readerpass2", "reader")
    client = harness.client()
    async with client:
        headers = await login(client, "reader2", "readerpass2")
        refused = await client.post(
            f"/api/segments/{SEGMENTS[0]}/ai-proposal",
            headers=headers,
            json={"model": model_id},
        )
        assert refused.status_code == 403

    async with harness.client() as admin:
        await login(admin, "admin", "admin")
        no_csrf = await admin.post(
            f"/api/segments/{SEGMENTS[0]}/ai-proposal", json={"model": model_id}
        )
        assert no_csrf.status_code == 403


async def test_ai_proposal_reuses_production_context_and_prompt(
    harness: ReviewHarness, monkeypatch
) -> None:
    """The context (bible, continuity, scene) and the translation prompt are those of production."""
    from factory.llm.roles import RoleConfig
    from factory.translation import translator as translator_mod

    model_id = await _active_model(harness)
    captured: dict[str, Any] = {}
    real_build = translation_pipeline._build_window_context
    real_translate = translator_mod.translate_segment_proposal

    async def spy_build(*args: Any, **kwargs: Any) -> Any:
        window = args[4]
        captured["window_ids"] = list(window.segment_ids)
        captured["prompt_version"] = kwargs["prompt_version"]
        captured["translator_cfg"] = kwargs["translator_cfg"]
        return await real_build(*args, **kwargs)

    async def spy_translate(*args: Any, **kwargs: Any) -> Any:
        context = args[2]
        captured["translate_prompt"] = kwargs["translate_prompt"]
        captured["translator_model"] = kwargs["translator_model"]
        captured["context_hash"] = context.context_hash
        return await real_translate(*args, **kwargs)

    monkeypatch.setattr(translation_pipeline, "_build_window_context", spy_build)
    monkeypatch.setattr(translator_mod, "translate_segment_proposal", spy_translate)

    client = harness.client()
    async with client:
        headers = await login(client, "admin", "admin")
        response = await client.post(
            f"/api/segments/{SEGMENTS[0]}/ai-proposal",
            headers=headers,
            json={"model": model_id},
        )
        assert response.status_code == 200, response.text

    assert captured["window_ids"] == [SEGMENTS[0]]
    cfg = captured["translator_cfg"]
    assert isinstance(cfg, RoleConfig)
    assert cfg.model == "m/proposal"
    assert captured["translator_model"] == cfg.spec
    assert "m/proposal" in captured["translator_model"]
    from factory.translation.translator import load_translate_prompt

    raw_prompt = load_translate_prompt(
        harness.manager.settings.prompts_dir, captured["prompt_version"]
    )
    # Same transformation as production (languages substituted, never the raw text).
    source = _make_work()
    expected = translation_pipeline._format_prompt_text(
        raw_prompt, source.source_language, source.target_language
    )
    assert captured["translate_prompt"] == expected


def test_proposal_reasoning_never_sends_incompatible_lever() -> None:
    """A lever configured outside the published profile falls back to "no reasoning"."""
    from factory.llm.roles import RoleConfig
    from factory.web.routers.review import _proposal_reasoning

    base = RoleConfig(model="m/x", thinking=None, reasoning_effort="high", reasoning_budget=None)
    thinking, effort, budget, fallback, note, allow = _proposal_reasoning(
        {"type": "toggle"}, base
    )
    assert (thinking, effort, budget) == (False, None, None)
    assert fallback is True and note and allow is False

    thinking, effort, budget, fallback, note, allow = _proposal_reasoning(
        {"type": "effort", "values": ["low", "mid", "high"]}, base
    )
    assert (thinking, effort, budget, fallback, allow) == (None, "high", None, False, True)

    # Missing profile: a configured lever cannot be declared compatible.
    thinking, effort, budget, fallback, note, allow = _proposal_reasoning(None, base)
    assert (thinking, effort, budget) == (False, None, None)
    assert fallback is True and note and allow is False

    # Without a configured lever, the absence of a profile triggers no fallback.
    plain = RoleConfig(model="m/x", thinking=None, reasoning_effort=None, reasoning_budget=None)
    thinking, effort, budget, fallback, note, allow = _proposal_reasoning(None, plain)
    assert (thinking, effort, budget, fallback, note) == (False, None, None, False, None)
    assert allow is False

