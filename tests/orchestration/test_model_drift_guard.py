"""Model drift guard: a role spec change during a run warns, never stops.

The guard snapshots the active role specs at run start and compares them at
stage boundaries. Warnings are deduplicated per (role, expected, current) so
repeated boundaries do not spam the same divergence.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.config import Settings
from factory.db.orm import Chapter
from factory.db.orm import Work as WorkRow
from factory.orchestration import guards
from factory.orchestration.guards import ModelDriftGuard, role_specs
from factory.orchestration.manager import JobManager
from factory.orchestration.stages import StageContext, run_pipeline_stage
from factory.web.schemas import JobOut

REPO_ROOT = Path(__file__).resolve().parents[2]


class _Role:
    def __init__(self, spec: str) -> None:
        self.spec = spec


class _Models:
    def __init__(self, specs: dict[str, str]) -> None:
        self.roles = {role: _Role(spec) for role, spec in specs.items()}


def _settings(tmp_path: Path) -> Settings:
    return Settings(prompts_dir=REPO_ROOT / "prompts", artifacts_dir=tmp_path / "art")


async def _seed_work(session_factory: Any, work_id: str = "w-drift") -> None:
    async with session_factory() as session:
        session.add(WorkRow(id=work_id, title="T", source_language="zh-s", target_language="fr"))
        session.add(Chapter(id=f"{work_id}.c0001", work_id=work_id, index=1, status="ingested"))
        await session.commit()


def test_role_specs_reads_effective_specs() -> None:
    models = _Models({"translator": "bk_1:gpt-5", "judge": "bk_2:claude"})
    assert role_specs(models) == {"translator": "bk_1:gpt-5", "judge": "bk_2:claude"}


def test_matching_snapshot_produces_no_warning() -> None:
    guard = ModelDriftGuard({"translator": "a", "judge": "b"})
    assert guard.observe({"translator": "a", "judge": "b"}) == []
    assert guard.divergences == []


def test_changed_specs_warn_once_and_do_not_repeat() -> None:
    guard = ModelDriftGuard({"translator": "a", "judge": "b"})
    first = guard.observe({"translator": "a2", "judge": "b2"})
    assert {entry["role"] for entry in first} == {"translator", "judge"}
    assert len(first) == 2
    assert guard.observe({"translator": "a2", "judge": "b2"}) == []
    assert len(guard.divergences) == 2
    assert {entry["expected"] for entry in guard.divergences} == {"a", "b"}


def test_a_new_spec_value_is_a_new_divergence() -> None:
    guard = ModelDriftGuard({"translator": "a"})
    assert len(guard.observe({"translator": "a2"})) == 1
    assert len(guard.observe({"translator": "a3"})) == 1
    assert len(guard.divergences) == 2


def test_stable_run_counts_zero_switches() -> None:
    guard = ModelDriftGuard({"translator": "a", "judge": "b"})
    assert guard.model_switches == 0
    guard.observe({"translator": "a", "judge": "b"})
    guard.observe({"translator": "a", "judge": "b"})
    assert guard.model_switches == 0


def test_translator_and_judge_switches_are_counted_once_per_change() -> None:
    guard = ModelDriftGuard({"translator": "a", "judge": "b"})
    guard.observe({"translator": "a2", "judge": "b"})
    assert guard.model_switches == 1
    guard.observe({"translator": "a2", "judge": "b"})
    assert guard.model_switches == 1
    guard.observe({"translator": "a2", "judge": "b2"})
    assert guard.model_switches == 2
    guard.observe({"translator": "a", "judge": "b2"})
    assert guard.model_switches == 3


def test_replayed_observation_does_not_increment_twice() -> None:
    guard = ModelDriftGuard({"translator": "a"})
    guard.observe({"translator": "a2"})
    for _ in range(3):
        guard.observe({"translator": "a2"})
    assert guard.model_switches == 1


def test_judge_switches_are_independent_and_return_counts() -> None:
    guard = ModelDriftGuard({"translator": "a", "judge": "b"})
    guard.observe({"translator": "a", "judge": "b2"})
    assert guard.model_switches == 1
    guard.observe({"translator": "a", "judge": "b2"})
    assert guard.model_switches == 1
    guard.observe({"translator": "a2", "judge": "b2"})
    assert guard.model_switches == 2
    guard.observe({"translator": "a2", "judge": "b"})
    assert guard.model_switches == 3


def test_other_role_changes_are_not_counted() -> None:
    guard = ModelDriftGuard({"translator": "a", "judge": "b", "summarizer": "s"})
    guard.observe({"translator": "a", "judge": "b", "summarizer": "s2"})
    assert guard.model_switches == 0


def test_empty_and_absent_specs_are_handled() -> None:
    guard = ModelDriftGuard({"translator": ""})
    assert guard.observe({"translator": ""}) == []
    assert guard.observe({}) == [{"role": "translator", "expected": "", "current": None}]


def test_matching_snapshot_logs_nothing(caplog) -> None:
    guard = ModelDriftGuard({"translator": "same", "judge": "same"})
    with caplog.at_level(logging.WARNING, logger="factory.orchestration.guards"):
        assert guard.observe({"translator": "same", "judge": "same"}) == []
    assert [record for record in caplog.records if record.name == "factory.orchestration.guards"] == []


def test_divergence_logs_once_per_divergence(caplog) -> None:
    guard = ModelDriftGuard({"translator": "a", "judge": "b"})
    with caplog.at_level(logging.WARNING, logger="factory.orchestration.guards"):
        guard.observe({"translator": "a2", "judge": "b2"})
        guard.observe({"translator": "a2", "judge": "b2"})
        guard.observe({"translator": "a2", "judge": "b2"})
    records = [record for record in caplog.records if record.name == "factory.orchestration.guards"]
    assert len(records) == 2


async def test_check_fails_open_when_config_is_unreadable(monkeypatch) -> None:
    guard = ModelDriftGuard({"translator": "a"})

    async def broken_snapshot(_session_factory: Any) -> dict[str, str]:
        raise RuntimeError("db down")

    monkeypatch.setattr(guards, "snapshot_role_specs", broken_snapshot)
    assert await guard.check(object()) == []
    assert guard.divergences == []


async def test_pipeline_boundaries_warn_once_per_divergence(engine, tmp_path: Path, monkeypatch) -> None:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await _seed_work(session_factory)
    calls: list[str] = []

    def make_stage(name: str) -> Any:
        async def stage(ctx: StageContext) -> dict[str, Any]:
            calls.append(name)
            await ctx.checkpoint()
            return {name: True}

        return stage

    stage_names = ("prepass", "translate", "audit", "export")
    runners = {name: make_stage(name) for name in stage_names}
    runners["pipeline"] = run_pipeline_stage
    guard = ModelDriftGuard({"translator": "old", "judge": "old-judge"})

    async def fake_snapshot(_session_factory: Any) -> dict[str, str]:
        return {"translator": "new", "judge": "new-judge"}

    monkeypatch.setattr(guards, "snapshot_role_specs", fake_snapshot)

    async def gateway_factory(run_id: str) -> Any:
        raise AssertionError(f"gateway not used by fake stages: {run_id}")

    ctx = StageContext(
        work_id="w-drift",
        params={"force": True},
        session_factory=session_factory,
        settings=_settings(tmp_path),
        gateway_factory=gateway_factory,
        runners=runners,
        model_guard=guard,
    )
    summary = await run_pipeline_stage(ctx)

    assert calls == list(stage_names)
    assert len(guard.divergences) == 2
    assert {entry["role"] for entry in guard.divergences} == {"translator", "judge"}
    assert summary["model_drift"] == guard.divergences
    assert summary["model_switches"] == 2


async def test_matching_pipeline_has_no_drift_key_and_checks_once_per_boundary(
    engine, tmp_path: Path, monkeypatch, caplog
) -> None:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await _seed_work(session_factory)
    checkpoints: list[int] = []
    snapshot_calls: list[int] = []

    def make_stage(name: str) -> Any:
        async def stage(ctx: StageContext) -> dict[str, Any]:
            for _ in range(5):
                await ctx.checkpoint()
                checkpoints.append(1)
            return {name: True}

        return stage

    stage_names = ("prepass", "translate", "audit", "export")
    runners = {name: make_stage(name) for name in stage_names}
    runners["pipeline"] = run_pipeline_stage
    guard = ModelDriftGuard({"translator": "same"})

    async def fake_snapshot(_session_factory: Any) -> dict[str, str]:
        snapshot_calls.append(1)
        return {"translator": "same"}

    monkeypatch.setattr(guards, "snapshot_role_specs", fake_snapshot)

    async def gateway_factory(run_id: str) -> Any:
        raise AssertionError(f"gateway not used by fake stages: {run_id}")

    ctx = StageContext(
        work_id="w-drift",
        params={"force": True},
        session_factory=session_factory,
        settings=_settings(tmp_path),
        gateway_factory=gateway_factory,
        runners=runners,
        model_guard=guard,
    )
    with caplog.at_level(logging.WARNING, logger="factory.orchestration.guards"):
        summary = await run_pipeline_stage(ctx)

    assert "model_drift" not in summary
    assert summary["model_switches"] == 0
    assert guard.divergences == []
    assert [record for record in caplog.records if record.name == "factory.orchestration.guards"] == []
    assert len(checkpoints) == 20
    assert len(snapshot_calls) == len(stage_names)


async def test_pipeline_without_guard_has_no_switch_key(engine, tmp_path: Path) -> None:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await _seed_work(session_factory)

    def make_stage(name: str) -> Any:
        async def stage(_ctx: StageContext) -> dict[str, Any]:
            return {name: True}

        return stage

    stage_names = ("prepass", "translate", "audit", "export")
    runners = {name: make_stage(name) for name in stage_names}
    runners["pipeline"] = run_pipeline_stage

    async def gateway_factory(run_id: str) -> Any:
        raise AssertionError(f"gateway not used by fake stages: {run_id}")

    ctx = StageContext(
        work_id="w-drift",
        params={"force": True},
        session_factory=session_factory,
        settings=_settings(tmp_path),
        gateway_factory=gateway_factory,
        runners=runners,
    )
    summary = await run_pipeline_stage(ctx)

    assert "model_switches" not in summary
    assert "model_drift" not in summary


async def test_manager_records_drift_in_run_summary(engine, tmp_path: Path, monkeypatch) -> None:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await _seed_work(session_factory)

    async def stage(ctx: StageContext) -> dict[str, Any]:
        await ctx.checkpoint()
        return {"units": 1}

    async def fake_snapshot(_session_factory: Any) -> dict[str, str]:
        return {"translator": "new"}

    monkeypatch.setattr(guards, "snapshot_role_specs", fake_snapshot)
    monkeypatch.setattr(guards, "role_specs", lambda _models: {"translator": "old"})

    manager = JobManager(
        session_factory,
        settings=_settings(tmp_path),
        runners={"translate": stage},
        poll_interval=0.05,
    )
    job = await manager.start("w-drift", "translate", triggered_by="test")
    await asyncio.wait_for(manager.wait(job.id), timeout=15)
    done = await manager.get(job.id)

    assert done.status == "done"
    assert done.result is not None
    assert done.result["units"] == 1
    assert done.result["model_switches"] == 1
    assert done.result["model_drift"] == [{"role": "translator", "expected": "old", "current": "new"}]
    view = JobOut.model_validate(done)
    assert view.status == "done"
    assert view.result is not None
    assert view.result["units"] == 1
    assert view.result["model_switches"] == 1
