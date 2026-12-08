"""W7 : agregats de `GET /api/analytics` sur donnees semees."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import select

from factory.db.orm import (
    Alias as AliasRow,
)
from factory.db.orm import (
    AuditLog,
)
from factory.db.orm import (
    Chapter as ChapterRow,
)
from factory.db.orm import (
    Entity as EntityRow,
)
from factory.db.orm import (
    Job as JobRow,
)
from factory.db.orm import (
    LlmCall as LlmCallRow,
)
from factory.db.orm import (
    QaResult as QaResultRow,
)
from factory.db.orm import (
    Run as RunRow,
)
from factory.db.orm import (
    Segment as SegmentRow,
)
from factory.db.orm import (
    TermDecision as TermDecisionRow,
)
from factory.db.orm import (
    Translation as TranslationRow,
)
from factory.db.orm import (
    Work as WorkRow,
)
from tests.web.conftest import login, make_user

NOW = datetime.now(UTC)
OLD = NOW - timedelta(days=40)


def _chapter(chapter_id: str, work_id: str, index: int, status: str, chars: int) -> ChapterRow:
    return ChapterRow(id=chapter_id, work_id=work_id, index=index, status=status, char_count=chars)


def _segment(segment_id: str, chapter_id: str, index: int) -> SegmentRow:
    return SegmentRow(
        id=segment_id,
        chapter_id=chapter_id,
        index=index,
        source_text="x",
        source_hash=f"h{segment_id}",
        char_count=5,
    )


async def _seed(app: Any) -> None:
    async with app.state.session_factory() as session:
        session.add(
            WorkRow(
                id="w1",
                title="Alpha",
                source_language="zh-s",
                target_language="fr",
            )
        )
        session.add(
            WorkRow(
                id="w2",
                title="Beta",
                source_language="zh-s",
                target_language="fr",
                archived_at=NOW,
            )
        )
        await session.flush()

        session.add(_chapter("c1", "w1", 1, "translated", 10))
        session.add(_chapter("c2", "w1", 2, "flagged", 20))
        session.add(_chapter("c3", "w1", 3, "stale", 30))
        session.add(_chapter("c4", "w2", 1, "ingested", 40))
        await session.flush()

        session.add(_segment("s1", "c1", 1))
        session.add(_segment("s2", "c2", 1))
        session.add(_segment("s3", "c3", 1))
        session.add(_segment("s4", "c4", 1))
        await session.flush()

        session.add(
            EntityRow(
                id="e1",
                work_id="w1",
                type="person",
                canonical_form="Alice",
                gender=None,
            )
        )
        await session.flush()
        session.add(AliasRow(entity_id="e1", alias_form="Ali", frequency=2))
        session.add(TermDecisionRow(entity_id="e1", target_form="Alice", version=1))

        session.add(
            TranslationRow(
                segment_id="s1",
                attempt=1,
                texte="un",
                context_hash="ctx",
                idempotency_key="t1",
                model="translator",
                status="accepted",
                created_at=NOW - timedelta(hours=1),
            )
        )
        session.add(
            TranslationRow(
                segment_id="s2",
                attempt=1,
                texte="deux",
                context_hash="ctx",
                idempotency_key="t2",
                model="translator",
                status="flagged",
                created_at=NOW - timedelta(hours=2),
            )
        )
        session.add(
            TranslationRow(
                segment_id="s3",
                attempt=1,
                texte="trois",
                context_hash="ctx",
                idempotency_key="t3",
                model="second_chance_translator|x",
                status="draft",
                created_at=NOW - timedelta(hours=3),
            )
        )
        session.add(
            TranslationRow(
                segment_id="s4",
                attempt=1,
                texte="quatre",
                context_hash="ctx",
                idempotency_key="t4",
                model="translator",
                status="rejected",
                created_at=OLD,
            )
        )
        await session.flush()

        rows = (await session.execute(select(TranslationRow).order_by(TranslationRow.id))).scalars().all()
        by_key = {row.idempotency_key: row.id for row in rows}

        session.add(
            QaResultRow(
                translation_id=by_key["t1"],
                kind="deterministic",
                checks={"ok": True},
                verdict="ok",
                created_at=NOW - timedelta(hours=1),
            )
        )
        session.add(
            QaResultRow(
                translation_id=by_key["t2"],
                kind="judge",
                checks={"ok": False},
                verdict="flagged",
                created_at=NOW - timedelta(hours=2),
            )
        )

        session.add(
            LlmCallRow(
                role="translator",
                model="m/translator",
                backend_id="b1",
                input_tokens=10,
                output_tokens=20,
                cached_tokens=3,
                reasoning_tokens=1,
                latency_ms=100,
                cost_usd=0.01,
                status="ok",
                run_id="translate-w1",
                created_at=NOW - timedelta(hours=1),
            )
        )
        session.add(
            LlmCallRow(
                role="judge",
                model="m/judge",
                backend_id="b2",
                input_tokens=5,
                output_tokens=7,
                latency_ms=300,
                cost_usd=0.02,
                status="ok",
                run_id="translate-w1",
                created_at=NOW - timedelta(hours=2),
            )
        )
        session.add(
            LlmCallRow(
                role="translator",
                model="m/translator",
                backend_id="b1",
                input_tokens=1,
                output_tokens=1,
                latency_ms=50,
                cost_usd=0.005,
                status="ok",
                run_id="translate-w2",
                created_at=OLD,
            )
        )
        session.add(
            LlmCallRow(
                role="second_chance_translator",
                model="second_chance_translator|x",
                backend_id="b1",
                input_tokens=1,
                output_tokens=1,
                cost_usd=0.001,
                run_id="translate-w1",
                created_at=NOW - timedelta(hours=1),
            )
        )

        session.add(
            RunRow(
                id="translate-w1",
                started_at=NOW - timedelta(hours=1),
                finished_at=NOW,
                status="done",
                prompts_version="p1",
                bible_version=2,
            )
        )
        session.add(
            RunRow(
                id="translate-w2",
                started_at=OLD,
                finished_at=OLD,
                status="done",
                prompts_version="p0",
                bible_version=1,
            )
        )

        session.add(
            JobRow(
                work_id="w1",
                stage="translate",
                status="done",
                triggered_by="tester",
                params={},
                started_at=NOW - timedelta(hours=1),
                finished_at=NOW,
                created_at=NOW - timedelta(hours=1),
            )
        )
        session.add(
            JobRow(
                work_id="w1",
                stage="audit",
                status="failed",
                triggered_by="tester",
                params={},
                error="boom sk-test1234567890 password=hunter2",
                started_at=NOW - timedelta(hours=1),
                finished_at=NOW,
                created_at=NOW - timedelta(hours=1),
            )
        )
        session.add(
            JobRow(
                work_id="w2",
                stage="export",
                status="canceled",
                triggered_by="tester",
                params={},
                created_at=OLD,
                finished_at=OLD,
            )
        )
        await session.commit()


def _walk_keys(value: Any) -> set[str]:
    keys: set[str] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            keys.add(str(key))
            keys.update(_walk_keys(item))
    elif isinstance(value, list):
        for item in value:
            keys.update(_walk_keys(item))
    return keys


async def test_analytics_volumes_cost_quality_and_jobs(client: httpx.AsyncClient, app) -> None:
    await _seed(app)
    headers = await login(client, "admin", "admin")
    response = await client.get("/api/analytics?days=0", headers=headers)

    assert response.status_code == 200, response.text
    body = response.json()

    assert body["volumes"]["scope"] == "all-time"
    assert body["volumes"]["works"] == {"total": 2, "archived": 1, "active": 1}
    chapters = body["volumes"]["chapters"]
    assert chapters["total"] == 4
    assert chapters["ingested"] == 1
    assert chapters["translated"] == 2
    assert chapters["finalized"] == 1
    assert chapters["flagged"] == 1
    assert chapters["stale"] == 1
    segments = body["volumes"]["segments"]
    assert segments["total"] == 4
    assert segments["translated"] == 3
    assert segments["finalized"] == 1
    assert segments["flagged"] == 1
    assert segments["draft"] == 1
    assert body["volumes"]["entities"] == {
        "total": 1,
        "aliases": 1,
        "decisions": 1,
        "unknown_gender": 1,
    }

    cost = body["cost"]
    assert cost["totals"]["calls"] == 4
    roles = {row["key"]: row for row in cost["by_role"]}
    assert roles["translator"]["calls"] == 2
    assert roles["judge"]["calls"] == 1
    models = {row["key"]: row for row in cost["by_model"]}
    assert models["m/translator"]["calls"] == 2
    backends = {row["key"]: row for row in cost["by_backend"]}
    assert backends["b1"]["calls"] == 3

    quality = body["quality"]
    assert quality["translations"]["accepted"] == 1
    assert quality["translations"]["flagged"] == 1
    assert quality["translations"]["draft"] == 1
    assert quality["translations"]["rejected"] == 1
    assert quality["qa"]["by_verdict"] == {"ok": 1, "flagged": 1}
    assert quality["qa"]["by_kind"] == {"deterministic": 1, "judge": 1}
    assert quality["second_chance"]["attempted"] == 1

    assert body["throughput"]["jobs"]["total"] == 3
    assert body["throughput"]["jobs"]["failed"] == 1
    assert body["throughput"]["jobs"]["canceled"] == 1
    failed_error = body["throughput"]["failed_jobs"][0]["error"]
    assert failed_error.startswith("boom")
    assert "sk-test1234567890" not in failed_error
    assert "hunter2" not in failed_error
    assert "[redacted]" in failed_error
    assert body["throughput"]["runs"]["latest"]["id"] == "translate-w1"
    latest_run = body["throughput"]["runs"]["latest"]
    assert latest_run["effective_model_switches"] == 1
    assert latest_run["model_switch_by_phase"] == {"unknown": 1}
    assert latest_run["model_switch_events"][0]["role"] == "second_chance_translator"

    keys = _walk_keys(body)
    for forbidden in ("prompt", "api_key", "password", "headers", "source_text"):
        assert forbidden not in keys


async def test_analytics_qa_excludes_stale_and_superseded(
    client: httpx.AsyncClient, app
) -> None:
    """Les QA de lignes non finales ne gonflent jamais le rapport qualite.

    Constat w007 : les verdicts d'anciennes tentatives (`stale` / `superseded`)
    etaient agreges avec ceux de la traduction finale courante.
    """
    async with app.state.session_factory() as session:
        session.add(
            WorkRow(
                id="w1",
                title="Alpha",
                source_language="zh-s",
                target_language="fr",
            )
        )
        session.add(_chapter("c1", "w1", 1, "flagged", 10))
        await session.flush()
        session.add(_segment("s1", "c1", 1))
        await session.flush()
        older_final = TranslationRow(
            segment_id="s1",
            attempt=2,
            texte="finale precedente",
            context_hash="ctx",
            idempotency_key="t-older-final",
            model="translator",
            status="flagged",
        )
        current_final = TranslationRow(
            segment_id="s1",
            attempt=3,
            texte="finale courante",
            context_hash="ctx",
            idempotency_key="t-current-final",
            model="translator",
            status="flagged",
        )
        stale = TranslationRow(
            segment_id="s1",
            attempt=1,
            texte="ancienne",
            context_hash="ctx",
            idempotency_key="t-stale",
            model="translator",
            status="stale",
        )
        superseded = TranslationRow(
            segment_id="s1",
            attempt=0,
            texte="supplantee",
            context_hash="ctx",
            idempotency_key="t-superseded",
            model="translator",
            status="superseded",
        )
        session.add_all([older_final, current_final, stale, superseded])
        await session.flush()
        session.add_all(
            [
                QaResultRow(
                    translation_id=older_final.id,
                    kind="deterministic",
                    checks=[],
                    verdict="flagged",
                ),
                QaResultRow(
                    translation_id=older_final.id,
                    kind="judge",
                    checks={},
                    verdict="flagged",
                ),
                QaResultRow(
                    translation_id=current_final.id,
                    kind="deterministic",
                    checks=[],
                    verdict="flagged",
                ),
                QaResultRow(
                    translation_id=current_final.id,
                    kind="judge",
                    checks={},
                    verdict="flagged",
                ),
                QaResultRow(
                    translation_id=stale.id,
                    kind="deterministic",
                    checks=[],
                    verdict="flagged",
                ),
                QaResultRow(
                    translation_id=superseded.id,
                    kind="judge",
                    checks={},
                    verdict="flagged",
                ),
            ]
        )
        await session.commit()

    headers = await login(client, "admin", "admin")
    response = await client.get("/api/analytics?days=0", headers=headers)
    assert response.status_code == 200, response.text
    quality = response.json()["quality"]
    assert quality["qa"]["total"] == 2
    assert quality["qa"]["by_kind"] == {"deterministic": 1, "judge": 1}


async def test_analytics_work_filter_and_unknown(client: httpx.AsyncClient, app) -> None:
    await _seed(app)
    headers = await login(client, "admin", "admin")

    filtered = await client.get("/api/analytics?work_id=w1", headers=headers)
    assert filtered.status_code == 200, filtered.text
    body = filtered.json()
    assert body["work"] == {"id": "w1", "title": "Alpha"}
    assert body["volumes"]["works"]["total"] == 1
    assert body["volumes"]["chapters"]["total"] == 3
    assert body["volumes"]["segments"]["total"] == 3
    assert body["cost"]["totals"]["calls"] == 3
    assert body["throughput"]["jobs"]["total"] == 2

    missing = await client.get("/api/analytics?work_id=nope", headers=headers)
    assert missing.status_code == 404


async def test_analytics_days_window(client: httpx.AsyncClient, app) -> None:
    await _seed(app)
    headers = await login(client, "admin", "admin")

    recent = (await client.get("/api/analytics?days=7", headers=headers)).json()
    assert recent["cost"]["totals"]["calls"] == 3
    assert recent["throughput"]["jobs"]["total"] == 2
    assert recent["throughput"]["runs"]["count"] == 1
    assert recent["volumes"]["works"]["total"] == 2, "volumes restent all-time"

    all_time = (await client.get("/api/analytics?days=0", headers=headers)).json()
    assert all_time["window"]["all_time"] is True
    assert all_time["cost"]["totals"]["calls"] == 4
    assert all_time["throughput"]["runs"]["count"] == 2


async def test_analytics_empty_database_is_zero(client: httpx.AsyncClient) -> None:
    headers = await login(client, "admin", "admin")
    body = (await client.get("/api/analytics", headers=headers)).json()

    assert body["volumes"]["works"]["total"] == 0
    assert body["volumes"]["chapters"]["translated_pct"] == 0.0
    assert body["volumes"]["segments"]["coverage_pct"] == 0.0
    assert body["cost"]["totals"]["calls"] == 0
    assert body["quality"]["flagged_pct"] == 0.0
    assert body["throughput"]["jobs"]["total"] == 0


async def test_analytics_requires_authentication(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/analytics")
    assert response.status_code == 401


async def test_analytics_reset_requires_editor_and_csrf(client: httpx.AsyncClient, app) -> None:
    await _seed(app)

    unauth = await client.post("/api/analytics/reset", json={})
    assert unauth.status_code == 401

    await make_user(app, "reader1", "readerpass1", "reader")
    reader_headers = await login(client, "reader1", "readerpass1")
    forbidden = await client.post("/api/analytics/reset", headers=reader_headers, json={})
    assert forbidden.status_code == 403

    await login(client, "admin", "admin")
    no_csrf = await client.post("/api/analytics/reset", json={})
    assert no_csrf.status_code == 403


async def test_analytics_reset_work_scope_and_all(client: httpx.AsyncClient, app) -> None:
    await _seed(app)
    headers = await login(client, "admin", "admin")

    missing = await client.post(
        "/api/analytics/reset", headers=headers, json={"work_id": "nope"}
    )
    assert missing.status_code == 404

    empty = await client.post(
        "/api/analytics/reset", headers=headers, json={"work_id": ""}
    )
    assert empty.status_code == 404

    scoped = await client.post(
        "/api/analytics/reset", headers=headers, json={"work_id": "w1"}
    )
    assert scoped.status_code == 200, scoped.text
    assert scoped.json() == {"deleted": 3, "work_id": "w1"}

    async with app.state.session_factory() as session:
        remaining = (await session.execute(select(LlmCallRow))).scalars().all()
        assert {row.run_id for row in remaining} == {"translate-w2"}
        audit_rows = (
            await session.execute(select(AuditLog).where(AuditLog.action == "analytics.reset"))
        ).scalars().all()
    assert len(audit_rows) == 1
    assert audit_rows[0].entity_type == "analytics"
    assert audit_rows[0].entity_id == "w1"
    assert audit_rows[0].detail == {"deleted": 3, "work_id": "w1"}

    all_rows = await client.post("/api/analytics/reset", headers=headers)
    assert all_rows.status_code == 200, all_rows.text
    assert all_rows.json() == {"deleted": 1, "work_id": None}

    async with app.state.session_factory() as session:
        assert (await session.execute(select(LlmCallRow))).scalars().all() == []
        assert len((await session.execute(select(RunRow))).scalars().all()) == 2
        assert len((await session.execute(select(JobRow))).scalars().all()) == 3
        assert len((await session.execute(select(ChapterRow))).scalars().all()) == 4
        assert len((await session.execute(select(SegmentRow))).scalars().all()) == 4
        assert len((await session.execute(select(TranslationRow))).scalars().all()) == 4
        assert len((await session.execute(select(QaResultRow))).scalars().all()) == 2
        assert len((await session.execute(select(WorkRow))).scalars().all()) == 2
        audit_rows = (
            await session.execute(
                select(AuditLog)
                .where(AuditLog.action == "analytics.reset")
                .order_by(AuditLog.id)
            )
        ).scalars().all()
        assert len(audit_rows) == 2
        assert audit_rows[1].entity_id is None
        assert audit_rows[1].detail == {"deleted": 1, "work_id": None}
    budget = (await client.get("/api/budget")).json()
    assert budget["spent_usd"] == 0.0


async def test_analytics_reset_run_prefixes_and_provenance(
    client: httpx.AsyncClient, app
) -> None:
    await _seed(app)
    async with app.state.session_factory() as session:
        job_id = (
            await session.execute(select(JobRow.id).where(JobRow.work_id == "w1").limit(1))
        ).scalar_one()
        session.add_all(
            [
                LlmCallRow(
                    role="judge", model="m/judge", cost_usd=0.0, status="ok", run_id="audit-w1"
                ),
                LlmCallRow(
                    role="namer", model="m/namer", cost_usd=0.0, status="ok", run_id="rename-w1"
                ),
                LlmCallRow(
                    role="translator",
                    model="m/translator",
                    cost_usd=0.0,
                    status="ok",
                    run_id="translate-w10",
                ),
                LlmCallRow(
                    role="judge", model="m/judge", cost_usd=0.0, status="ok", run_id="audit-w2"
                ),
                LlmCallRow(
                    role="translator",
                    model="m/translator",
                    cost_usd=0.0,
                    status="ok",
                    job_id=job_id,
                ),
                LlmCallRow(
                    role="translator",
                    model="m/translator",
                    cost_usd=0.0,
                    status="ok",
                    chapter_id="c1",
                ),
                LlmCallRow(role="judge", model="m/judge", cost_usd=0.0, status="ok"),
            ]
        )
        await session.commit()

    headers = await login(client, "admin", "admin")
    scoped = await client.post(
        "/api/analytics/reset", headers=headers, json={"work_id": "w1"}
    )
    assert scoped.status_code == 200, scoped.text
    assert scoped.json() == {"deleted": 7, "work_id": "w1"}

    async with app.state.session_factory() as session:
        remaining = (await session.execute(select(LlmCallRow))).scalars().all()
    assert {(row.run_id, row.job_id, row.chapter_id) for row in remaining} == {
        ("translate-w2", None, None),
        ("translate-w10", None, None),
        ("audit-w2", None, None),
        (None, None, None),
    }
