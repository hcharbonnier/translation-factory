"""W6.3 : évaluation — banc d'essai (job) et calibration du juge."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.db.orm import Work as WorkRow
from factory.evaluation.bench import BenchResult
from factory.evaluation.contamination import ContaminationReport
from factory.orchestration.manager import JobManager
from factory.web.app import create_app
from tests.web.conftest import login, make_user

BENCH_RESULT = BenchResult(
    work_id="w1",
    chapters_tested=2,
    total_chapters=10,
    segments_tested=8,
    accepted=7,
    flagged=1,
    repairs=1,
    llm_calls=12,
    input_tokens=100,
    output_tokens=50,
    cost_usd=0.25,
    duration_s=3.5,
    type_distribution={"narration": 6, "dialogue": 2},
    strata={"dialogue": 1},
    est_cost_usd=1.25,
    est_duration_s=17.5,
    est_llm_calls=60,
    contamination=ContaminationReport(
        segments_probed=3,
        substitution_drop=0.1,
        reconstruction_score=0.5,
        reconstructed_names=("Lin Daiyu",),
        is_witness=True,
        warnings=(),
    ),
    is_witness=True,
)


class Harness:
    def __init__(self, app: Any, manager: JobManager, session_factory: Any) -> None:
        self.app = app
        self.manager = manager
        self.session_factory = session_factory

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://testserver"
        )


@pytest_asyncio.fixture
async def harness(engine) -> Harness:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def fake_bench(ctx: Any) -> dict[str, Any]:
        await ctx.checkpoint()
        return BENCH_RESULT.as_dict()

    manager = JobManager(session_factory, runners={"bench": fake_bench}, poll_interval=0.05)
    app = create_app(session_factory, cookie_secure=False, orchestrator=manager)
    async with app.router.lifespan_context(app):
        async with session_factory() as session:
            session.add(
                WorkRow(id="w1", title="Test", source_language="zh-s", target_language="fr")
            )
            await session.commit()
        yield Harness(app, manager, session_factory)


async def test_bench_job_and_result(harness: Harness) -> None:
    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        missing = await client.get("/api/works/w1/bench")
        assert missing.status_code == 404

        created = await client.post(
            "/api/works/w1/bench",
            headers=headers,
            json={"sample_size": 2, "is_witness": True, "probe_size": 3},
        )
        assert created.status_code == 201, created.text
        job = created.json()
        assert job["stage"] == "bench"
        assert job["params"]["sample_size"] == 2
        assert job["params"]["is_witness"] is True
        await harness.manager.wait(job["id"])

        result = (await client.get("/api/works/w1/bench")).json()
        assert result["job_id"] == job["id"]
        assert result["chapters_tested"] == 2
        assert result["accepted"] == 7
        assert result["contamination"]["segments_probed"] == 3
        assert result["contamination"]["is_witness"] is True
        assert result["is_witness"] is True
        assert result["est_cost_usd"] == 1.25
        assert result["type_distribution"] == {"narration": 6, "dialogue": 2}


async def test_bench_requires_editor(make_client, app) -> None:
    await make_user(app, "lecteur", "motdepasse1", "reader")
    client = await make_client()
    headers = await login(client, "lecteur", "motdepasse1")
    response = await client.post("/api/works/w1/bench", headers=headers, json={})
    assert response.status_code == 403


def _annotation_lines(n: int) -> str:
    lines = []
    for i in range(n):
        human = "accepted" if i % 2 == 0 else "flagged"
        confidence = 0.9 if i % 3 else 0.2
        lines.append(
            json.dumps(
                {
                    "segment_id": f"w1.c0001.p{i:05d}",
                    "human": human,
                    "issues": [],
                    "confidence": confidence,
                },
                ensure_ascii=False,
            )
        )
    return "\n".join(lines)


async def test_calibrate_judge(harness: Harness) -> None:
    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        response = await client.post(
            "/api/calibrate",
            headers=headers,
            json={"annotations": _annotation_lines(30)},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["agreement"]["n"] == 30
        assert 0.0 <= body["suggested_threshold"] <= 1.0
        assert body["operational_threshold"] > 0
        assert "kappa" in body["report"]

        saved = await client.put(
            "/api/llm/settings/confidence_threshold",
            headers=headers,
            json={"value": 0.8},
        )
        assert saved.status_code == 200, saved.text
        overridden = await client.post(
            "/api/calibrate",
            headers=headers,
            json={"annotations": _annotation_lines(30)},
        )
        assert overridden.status_code == 200, overridden.text
        overridden_body = overridden.json()
        assert overridden_body["operational_threshold"] == 0.8
        assert "opérationnel : 0.80" in overridden_body["report"]


async def test_calibrate_rejects_small_sample(harness: Harness) -> None:
    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        response = await client.post(
            "/api/calibrate",
            headers=headers,
            json={"annotations": _annotation_lines(10)},
        )
        assert response.status_code == 422
        assert "trop petit" in response.json()["detail"]
