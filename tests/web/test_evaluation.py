"""W6.3 : évaluation — banc d'essai (job) et calibration du juge."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.config import Settings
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
    def __init__(self, app: Any, manager: JobManager, session_factory: Any, artifacts_dir: Path) -> None:
        self.app = app
        self.manager = manager
        self.session_factory = session_factory
        self.artifacts_dir = artifacts_dir

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://testserver")


@pytest_asyncio.fixture
async def harness(engine, tmp_path: Path) -> Harness:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def fake_bench(ctx: Any) -> dict[str, Any]:
        await ctx.checkpoint()
        return BENCH_RESULT.as_dict()

    artifacts_dir = tmp_path / "artifacts"
    manager = JobManager(
        session_factory,
        settings=Settings(artifacts_dir=artifacts_dir),
        runners={"bench": fake_bench},
        poll_interval=0.05,
    )
    app = create_app(session_factory, cookie_secure=False, orchestrator=manager)
    async with app.router.lifespan_context(app):
        async with session_factory() as session:
            session.add(WorkRow(id="w1", title="Test", source_language="zh-s", target_language="fr"))
            await session.commit()
        yield Harness(app, manager, session_factory, artifacts_dir)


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


def _probe_payload(
    date: str, probe: str, verdict: str, *, schema_version: Any = 1
) -> dict[str, Any]:
    return {
        "schema": "probe-report",
        "schema_version": schema_version,
        "spec_version": "V-10a",
        "probe": probe,
        "work": "w1",
        "parameters": {"min_len": 4},
        "versions": {"probe": 2, "threshold_fixed_on": "2026-10-26"},
        "commit": "abc1234",
        "timestamp": f"{date}T12:00:00Z",
        "date": date,
        "verdict": verdict,
        "result": {
            "name": probe,
            "value": 0.25,
            "threshold": 0.1,
            "verdict": verdict,
            "n": 12,
            "detail": {},
            "version": 2,
            "threshold_fixed_on": "2026-10-26",
        },
    }


def _write_probe_report(
    harness: Harness, date: str, probe: str, verdict: str, *, schema_version: Any = 1
) -> Path:
    directory = harness.artifacts_dir / "probes" / "w1"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{date}.json"
    path.write_text(
        json.dumps(
            _probe_payload(date, probe, verdict, schema_version=schema_version),
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    return path


async def test_probe_reports_empty(harness: Harness) -> None:
    async with harness.client() as client:
        await login(client, "admin", "admin")
        response = await client.get("/api/works/w1/probes")
        assert response.status_code == 200, response.text
        assert response.json() == {"items": []}


async def test_probe_reports_newest_first_and_skip_malformed(harness: Harness) -> None:
    _write_probe_report(harness, "2026-11-30", "variant_cap", "ok")
    _write_probe_report(harness, "2026-12-01", "names", "alert")
    malformed = harness.artifacts_dir / "probes" / "w1" / "2026-12-02.json"
    malformed.write_text("{not json", encoding="utf-8")
    not_object = harness.artifacts_dir / "probes" / "w1" / "2026-12-03.json"
    not_object.write_text("[]", encoding="utf-8")

    async with harness.client() as client:
        await login(client, "admin", "admin")
        response = await client.get("/api/works/w1/probes")
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert [item["date"] for item in items] == ["2026-12-01", "2026-11-30"]
    assert items[0]["report"]["probe"] == "names"
    assert items[0]["report"]["verdict"] == "alert"
    assert items[0]["report"]["versions"]["probe"] == 2
    assert items[1]["report"]["probe"] == "variant_cap"

    async with harness.client() as client:
        await login(client, "admin", "admin")
        limited = await client.get("/api/works/w1/probes?limit=1")
    assert limited.status_code == 200, limited.text
    assert [item["date"] for item in limited.json()["items"]] == ["2026-12-01"]


async def test_probe_reports_reject_traversal(harness: Harness) -> None:
    async with harness.client() as client:
        await login(client, "admin", "admin")
        response = await client.get("/api/works/%2E%2E/probes")
        assert response.status_code == 404
        assert response.json()["detail"] == "oeuvre introuvable"


@pytest.mark.parametrize("schema_version", [2, "1", True, None])
async def test_probe_reports_skip_unsupported_schema_version(
    harness: Harness, schema_version: Any
) -> None:
    """Un schema inconnu est ignore : la webui ne devine pas un contrat futur."""
    _write_probe_report(harness, "2026-12-01", "names", "ok")
    _write_probe_report(
        harness, "2026-12-02", "names", "ok", schema_version=schema_version
    )

    async with harness.client() as client:
        await login(client, "admin", "admin")
        response = await client.get("/api/works/w1/probes")
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert [item["date"] for item in items] == ["2026-12-01"]
    assert items[0]["report"]["schema_version"] == 1


async def test_probe_reports_skip_unreadable_entries(harness: Harness) -> None:
    _write_probe_report(harness, "2026-12-01", "names", "ok")
    directory = harness.artifacts_dir / "probes" / "w1"
    (directory / "2026-12-02.json").mkdir()
    (directory / "2026-12-03.json").write_bytes(b"\xff\xfe\x00")
    (directory / "2026-12-04.json").write_text(
        json.dumps({"schema": "probe-report", "schema_version": 1}), encoding="utf-8"
    )

    async with harness.client() as client:
        await login(client, "admin", "admin")
        response = await client.get("/api/works/w1/probes")
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert [item["date"] for item in items] == ["2026-12-01"]


async def test_probe_reports_skip_symlink_escape(harness: Harness) -> None:
    directory = harness.artifacts_dir / "probes" / "w1"
    directory.mkdir(parents=True, exist_ok=True)
    outside = harness.artifacts_dir.parent / "outside-report.json"
    outside.write_text(
        json.dumps(_probe_payload("2026-12-01", "names", "ok")), encoding="utf-8"
    )
    link = directory / "2026-12-01.json"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("liens symboliques indisponibles sur cette plateforme")

    async with harness.client() as client:
        await login(client, "admin", "admin")
        response = await client.get("/api/works/w1/probes")
    assert response.status_code == 200, response.text
    assert response.json()["items"] == []


async def test_probe_reports_skip_probes_root_symlink(harness: Harness) -> None:
    outside = harness.artifacts_dir.parent / "outside-probes"
    (outside / "w1").mkdir(parents=True)
    (outside / "w1" / "2026-12-01.json").write_text(
        json.dumps(_probe_payload("2026-12-01", "names", "ok")), encoding="utf-8"
    )
    harness.artifacts_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(outside, harness.artifacts_dir / "probes", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("liens symboliques indisponibles sur cette plateforme")

    async with harness.client() as client:
        await login(client, "admin", "admin")
        response = await client.get("/api/works/w1/probes")
    assert response.status_code == 200, response.text
    assert response.json()["items"] == []


@pytest.mark.parametrize("value", ["0", "-1", "101", "abc"])
async def test_probe_reports_reject_invalid_limit(harness: Harness, value: str) -> None:
    async with harness.client() as client:
        await login(client, "admin", "admin")
        response = await client.get(f"/api/works/w1/probes?limit={value}")
    assert response.status_code == 422
