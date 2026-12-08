"""In-run effective model switch metric: tracker and provenance scan."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.db.orm import Job, LlmCall, Work
from factory.llm.model_switches import (
    ModelSwitchTracker,
    collect_model_switches,
    stream_key,
)

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
DB_NOW = datetime(2026, 12, 8, 12, 0)


def test_translation_roles_share_one_stream() -> None:
    assert stream_key("translator") == "translation"
    assert stream_key("second_chance_translator") == "translation"
    assert stream_key("judge") == "judge"


def test_no_switch_when_the_model_is_stable() -> None:
    tracker = ModelSwitchTracker()
    assert tracker.observe(role="translator", model="a/m", call_id=1) is None
    assert tracker.observe(role="translator", model="a/m", call_id=2) is None
    assert tracker.observe(role="translator", model="a/m", call_id=3) is None
    assert tracker.count == 0
    assert tracker.events == []


def test_fallback_switch_is_detected_with_provenance() -> None:
    tracker = ModelSwitchTracker()
    tracker.observe(role="translator", model="a/m", call_id=1, phase="translate")
    event = tracker.observe(
        role="translator",
        model="b/fallback",
        call_id=2,
        phase="translate",
        timestamp=NOW,
    )

    assert event is not None
    assert tracker.count == 1
    assert event.as_dict() == {
        "role": "translator",
        "from_model": "a/m",
        "to_model": "b/fallback",
        "call_id": 2,
        "run_id": None,
        "phase": "translate",
        "timestamp": NOW.isoformat(),
    }
    assert tracker.by_phase() == {"translate": 1}


def test_retry_with_the_same_model_is_not_a_switch() -> None:
    tracker = ModelSwitchTracker()
    tracker.observe(role="translator", model="a/m", call_id=1)
    tracker.observe(role="translator", model="a/m", call_id=2)
    tracker.observe(role="translator", model="a/m", call_id=3)

    assert tracker.count == 0
    assert tracker.events == []


def test_second_chance_with_a_different_model_is_a_switch() -> None:
    tracker = ModelSwitchTracker()
    tracker.observe(role="translator", model="a/m", call_id=1)
    event = tracker.observe(
        role="second_chance_translator", model="b/stronger", call_id=2
    )

    assert event is not None
    assert event.role == "second_chance_translator"
    assert event.from_model == "a/m"
    assert event.to_model == "b/stronger"
    assert tracker.count == 1


def test_second_chance_with_the_same_model_is_not_a_switch() -> None:
    tracker = ModelSwitchTracker()
    tracker.observe(role="translator", model="a/m", call_id=1)
    tracker.observe(role="second_chance_translator", model="a/m", call_id=2)

    assert tracker.count == 0


def test_roles_are_independent_streams() -> None:
    tracker = ModelSwitchTracker()
    tracker.observe(role="translator", model="a/m", call_id=1)
    tracker.observe(role="judge", model="j/m", call_id=2)
    tracker.observe(role="judge", model="j/m2", call_id=3)

    assert tracker.count == 1
    assert tracker.events[0].role == "judge"


def test_concurrent_same_model_observations_never_count_a_switch() -> None:
    tracker = ModelSwitchTracker()
    barrier = threading.Barrier(16)

    def worker(_: int) -> None:
        barrier.wait()
        for call_id in range(50):
            tracker.observe(role="translator", model="a/m", call_id=call_id)

    with ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(worker, range(16)))

    assert tracker.count == 0
    assert tracker.events == []


def test_concurrent_observers_count_one_switch_per_independent_stream() -> None:
    tracker = ModelSwitchTracker()
    roles = [f"role-{index}" for index in range(8)]
    barrier = threading.Barrier(len(roles))

    def worker(role: str) -> None:
        barrier.wait()
        tracker.observe(role=role, model="a/m", call_id=1)
        tracker.observe(role=role, model="b/m", call_id=2)

    with ThreadPoolExecutor(max_workers=len(roles)) as pool:
        list(pool.map(worker, roles))

    assert tracker.count == len(roles)


def test_concurrent_baseline_then_switch_counts_exactly_once() -> None:
    tracker = ModelSwitchTracker()
    workers = 8
    baseline_done = threading.Barrier(workers)

    def worker(_: int) -> None:
        tracker.observe(role="translator", model="a/m", call_id=1)
        baseline_done.wait()
        tracker.observe(role="translator", model="b/m", call_id=2)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(worker, range(workers)))

    assert tracker.count == 1
    assert tracker.events[0].from_model == "a/m"
    assert tracker.events[0].to_model == "b/m"


def test_fallback_chain_counts_each_model_change() -> None:
    tracker = ModelSwitchTracker()
    for model in ("a/m", "b/m", "c/m", "a/m"):
        tracker.observe(role="translator", model=model)

    assert [event.to_model for event in tracker.events] == ["b/m", "c/m", "a/m"]
    assert tracker.count == 3


async def test_empty_scope_has_no_result_fields(engine) -> None:
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        report = await collect_model_switches(session, job_id=999)

    assert report.calls == 0
    assert report.count == 0
    assert report.as_dict() == {
        "calls": 0,
        "effective_model_switches": 0,
        "model_switch_by_phase": {},
        "model_switch_events": [],
    }
    assert report.result_fields() == {}


async def _seed_work(session: AsyncSession, work_id: str = "w-switch") -> None:
    session.add(
        Work(id=work_id, title="T", source_language="zh-s", target_language="fr")
    )
    await session.flush()


async def test_collector_reads_ordered_provenance_and_retries(
    engine,
) -> None:
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        await _seed_work(session)
        job = Job(work_id="w-switch", stage="translate", status="done")
        session.add(job)
        await session.flush()

        rows = [
            LlmCall(
                run_id="translate-w-switch",
                job_id=job.id,
                role="translator",
                model="a/m",
                status="ok",
                created_at=DB_NOW,
            ),
            LlmCall(
                run_id="translate-w-switch",
                job_id=job.id,
                role="translator",
                model="a/m",
                status="error",
                created_at=DB_NOW + timedelta(seconds=1),
            ),
            LlmCall(
                run_id="translate-w-switch",
                job_id=job.id,
                role="second_chance_translator",
                model="b/m",
                status="ok",
                created_at=DB_NOW + timedelta(seconds=2),
            ),
            LlmCall(
                run_id="translate-w-switch",
                job_id=job.id,
                role="judge",
                model="j/m",
                status="ok",
                created_at=DB_NOW + timedelta(seconds=3),
            ),
            LlmCall(
                run_id="translate-w-switch",
                job_id=job.id,
                role="judge",
                model="j/m",
                status="ok",
                created_at=DB_NOW + timedelta(seconds=4),
            ),
        ]
        session.add_all(rows)
        await session.commit()

        report = await collect_model_switches(session, job_id=job.id)

    assert report.calls == 5
    assert report.count == 1
    event = report.events[0]
    assert event.role == "second_chance_translator"
    assert event.from_model == "a/m"
    assert event.to_model == "b/m"
    assert event.phase == "translate"
    assert event.call_id == rows[2].id
    assert event.timestamp == DB_NOW + timedelta(seconds=2)
    assert report.by_phase() == {"translate": 1}


async def test_collector_scopes_by_run_id(engine) -> None:
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        session.add_all(
            [
                LlmCall(
                    run_id="translate-a",
                    role="translator",
                    model="a/m",
                    status="ok",
                    created_at=DB_NOW,
                ),
                LlmCall(
                    run_id="translate-a",
                    role="translator",
                    model="b/m",
                    status="ok",
                    created_at=DB_NOW + timedelta(seconds=1),
                ),
                LlmCall(
                    run_id="translate-b",
                    role="translator",
                    model="c/m",
                    status="ok",
                    created_at=DB_NOW + timedelta(seconds=2),
                ),
            ]
        )
        await session.commit()

        report = await collect_model_switches(session, run_id="translate-a")

    assert report.calls == 2
    assert report.count == 1
    assert report.events[0].to_model == "b/m"
    assert report.events[0].phase is None


async def test_collector_counts_cross_job_change_and_reports_phases(engine) -> None:
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        await _seed_work(session, "w-cross")
        first = Job(work_id="w-cross", stage="translate", status="done")
        second = Job(work_id="w-cross", stage="audit", status="done")
        session.add_all([first, second])
        await session.flush()

        session.add_all(
            [
                LlmCall(
                    run_id="translate-w-cross",
                    job_id=first.id,
                    role="translator",
                    model="a/m",
                    status="ok",
                    created_at=DB_NOW,
                ),
                LlmCall(
                    run_id="translate-w-cross",
                    job_id=second.id,
                    role="translator",
                    model="b/m",
                    status="ok",
                    created_at=DB_NOW + timedelta(seconds=1),
                ),
            ]
        )
        await session.commit()

        report = await collect_model_switches(
            session, job_ids=[first.id, second.id]
        )

    assert report.calls == 2
    assert report.count == 1
    event = report.events[0]
    assert event.from_model == "a/m"
    assert event.to_model == "b/m"
    assert event.phase == "audit"
    assert report.by_phase() == {"audit": 1}
