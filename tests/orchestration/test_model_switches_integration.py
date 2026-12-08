"""Job result persistence of the in-run effective model switch metric."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.config import Settings
from factory.db.orm import Chapter, LlmCall
from factory.db.orm import Work as WorkRow
from factory.orchestration import manager as manager_mod
from factory.orchestration.manager import JobManager
from factory.orchestration.stages import StageContext

REPO_ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


def _settings(tmp_path: Path) -> Settings:
    return Settings(prompts_dir=REPO_ROOT / "prompts", artifacts_dir=tmp_path / "art")


async def _seed_work(session_factory: Any, work_id: str = "w-switch") -> None:
    async with session_factory() as session:
        session.add(
            WorkRow(
                id=work_id,
                title="T",
                source_language="zh-s",
                target_language="fr",
            )
        )
        session.add(
            Chapter(id=f"{work_id}.c0001", work_id=work_id, index=1, status="ingested")
        )
        await session.commit()


async def test_job_result_persists_effective_model_switches(
    engine, tmp_path: Path
) -> None:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await _seed_work(session_factory)

    async def stage(ctx: StageContext) -> dict[str, Any]:
        async with ctx.session_factory() as session:
            session.add_all(
                [
                    LlmCall(
                        run_id="translate-w-switch",
                        job_id=ctx.job_id,
                        role="translator",
                        model="a/m",
                        status="ok",
                        created_at=NOW,
                    ),
                    LlmCall(
                        run_id="translate-w-switch",
                        job_id=ctx.job_id,
                        role="translator",
                        model="a/m",
                        status="ok",
                        created_at=NOW,
                    ),
                    LlmCall(
                        run_id="translate-w-switch",
                        job_id=ctx.job_id,
                        role="second_chance_translator",
                        model="b/m",
                        status="ok",
                        created_at=NOW,
                    ),
                ]
            )
            await session.commit()
        return {"units": 1}

    manager = JobManager(
        session_factory,
        settings=_settings(tmp_path),
        runners={"translate": stage},
        poll_interval=0.05,
    )
    job = await manager.start("w-switch", "translate", triggered_by="test")
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    done = await manager.get(job.id)

    assert done.status == "done"
    assert done.result is not None
    assert done.result["units"] == 1
    assert done.result["model_switches"] == 0
    assert done.result["effective_model_switches"] == 1
    assert done.result["model_switch_by_phase"] == {"translate": 1}
    events = done.result["model_switch_events"]
    assert len(events) == 1
    assert events[0]["role"] == "second_chance_translator"
    assert events[0]["from_model"] == "a/m"
    assert events[0]["to_model"] == "b/m"
    assert events[0]["phase"] == "translate"
    assert events[0]["call_id"] is not None


async def test_job_without_llm_calls_keeps_the_historical_result_shape(
    engine, tmp_path: Path
) -> None:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await _seed_work(session_factory)

    async def stage(_ctx: StageContext) -> dict[str, Any]:
        return {"units": 2}

    manager = JobManager(
        session_factory,
        settings=_settings(tmp_path),
        runners={"translate": stage},
        poll_interval=0.05,
    )
    job = await manager.start("w-switch", "translate", triggered_by="test")
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    done = await manager.get(job.id)

    assert done.status == "done"
    assert done.result == {"units": 2, "model_switches": 0}


async def test_sequence_aggregates_a_cross_job_model_switch(
    engine, tmp_path: Path, monkeypatch
) -> None:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await _seed_work(session_factory)

    class Plan:
        stages = ("translate", "audit")
        skipped: tuple[str, ...] = ()

        def stage_params(self, stage: str) -> dict[str, Any]:
            return {}

    async def fake_plan(*_args: Any, **_kwargs: Any) -> Plan:
        return Plan()

    async def fake_skip(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(manager_mod, "pipeline_plan", fake_plan)
    monkeypatch.setattr(manager_mod, "pipeline_stage_skip_reason", fake_skip)

    async def translate_stage(ctx: StageContext) -> dict[str, Any]:
        async with ctx.session_factory() as session:
            session.add(
                LlmCall(
                    run_id="translate-w-switch",
                    job_id=ctx.job_id,
                    role="translator",
                    model="a/m",
                    status="ok",
                    created_at=NOW,
                )
            )
            await session.commit()
        return {"units": 1}

    async def audit_stage(ctx: StageContext) -> dict[str, Any]:
        async with ctx.session_factory() as session:
            session.add(
                LlmCall(
                    run_id="audit-w-switch",
                    job_id=ctx.job_id,
                    role="translator",
                    model="b/m",
                    status="ok",
                    created_at=NOW,
                )
            )
            await session.commit()
        return {"units": 1}

    manager = JobManager(
        session_factory,
        settings=_settings(tmp_path),
        runners={"translate": translate_stage, "audit": audit_stage},
        poll_interval=0.05,
    )
    job = await manager.start_sequence("w-switch", params={})
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    done = await manager.get(job.id)

    assert done.status == "done"
    assert done.result is not None
    assert done.result["effective_model_switches"] == 1
    assert done.result["model_switch_by_phase"] == {"audit": 1}
    events = done.result["model_switch_events"]
    assert len(events) == 1
    assert events[0]["from_model"] == "a/m"
    assert events[0]["to_model"] == "b/m"
    assert events[0]["phase"] == "audit"


async def test_switch_metric_is_fail_open_when_provenance_is_unreadable(
    engine, tmp_path: Path, monkeypatch
) -> None:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await _seed_work(session_factory)

    async def broken_collect(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("provenance unavailable")

    monkeypatch.setattr(manager_mod, "collect_model_switches", broken_collect)

    async def stage(_ctx: StageContext) -> dict[str, Any]:
        return {"units": 1}

    manager = JobManager(
        session_factory,
        settings=_settings(tmp_path),
        runners={"translate": stage},
        poll_interval=0.05,
    )
    job = await manager.start("w-switch", "translate", triggered_by="test")
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    done = await manager.get(job.id)

    assert done.status == "done"
    assert done.result is not None
    assert done.result["units"] == 1
    assert "effective_model_switches" not in done.result


async def test_uncommitted_calls_do_not_fail_the_job(engine, tmp_path: Path) -> None:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await _seed_work(session_factory)

    async def stage(ctx: StageContext) -> dict[str, Any]:
        async with ctx.session_factory() as session:
            session.add(
                LlmCall(
                    run_id="translate-w-switch",
                    job_id=ctx.job_id,
                    role="translator",
                    model="a/m",
                    status="ok",
                    created_at=NOW,
                )
            )
            await session.flush()
            # No commit: the call is not visible to the post-job scan.
        return {"units": 1}

    manager = JobManager(
        session_factory,
        settings=_settings(tmp_path),
        runners={"translate": stage},
        poll_interval=0.05,
    )
    job = await manager.start("w-switch", "translate", triggered_by="test")
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    done = await manager.get(job.id)

    assert done.status == "done"
    assert done.result is not None
    assert done.result["units"] == 1
    assert "effective_model_switches" not in done.result
