"""Integration: complete translation pipeline (M2).

Ingestion -> pre-pass (bible) -> translation (context -> scene -> translation -> QA ->
repair) on a miniature corpus with an LLM stub. Criterion M2: translations
persisted, QA recorded, idempotency (re-run without duplicate). SQLite file database
(the parallel map of the pre-pass opens one session per chapter).
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from factory.audit.invalidation import find_stale_chapters, invalidate_stale
from factory.config import Settings
from factory.context.alias_index import AliasIndex
from factory.db import persist
from factory.db.orm import Alias as AliasRow
from factory.db.orm import Arc as ArcRow
from factory.db.orm import Base, Job, LlmCall, QaResult, Segment, SegmentRisk, Translation
from factory.db.orm import Chapter as ChapterRow
from factory.db.orm import Entity as EntityRow
from factory.db.qa_payload import decode_qa_payload
from factory.ingestion import pipeline
from factory.llm.client import LlmError, LlmTruncatedError, Usage, idempotency_key
from factory.llm.roles import ModelsConfig, RoleConfig, escalate_effort, without_thinking
from factory.models.qa import DeterministicCheck, QaCategory, QaIssue, QaSeverity
from factory.models.translation import SceneAnalysis
from factory.orchestration.stages import _filter_chapters
from factory.prepass import pipeline as prepass_pipeline
from factory.prepass.delta import DeltaObservation, DeltaPhaseResult, persist_delta_entities
from factory.qa import judge as judge_mod
from factory.translation import pipeline as translation_pipeline
from factory.translation import repair as repair_mod
from factory.translation import scene as scene_mod
from factory.translation import translator as translator_mod
from tests.helpers import build_stub_gateway, default_models, make_transport, never_called

REPO_ROOT = Path(__file__).resolve().parents[2]

WORK = """第一章 醒来
他睁开眼睛。
"你醒了。"林黛玉说。
第二章 入城
他来到洛阳城。
林黛玉在等他。
"""


def _handler(model: str, body: dict) -> str:
    system = body["messages"][0]["content"]
    user = body["messages"][1]["content"]
    # --- Scene analysis (M2): detected on the user message - the system
    # prompt shares "style guide" with the pre-pass prompt. ---
    if "Analyze the scene of the source window" in user:
        return json.dumps(
            {
                "register": "martial",
                "speakers": [],
                "implicits": [],
                "references": [],
                "risk_segments": [],
            },
            ensure_ascii=False,
        )
    # --- Pre-pass (M1) ---
    if "extractor" in system:
        return json.dumps(
            {
                "entities": [
                    {"form": "林黛玉", "type": "character", "role": "protagonist"},
                    {"form": "洛阳城", "type": "place", "role": "mention"},
                ],
                "register": {"dominant": "martial", "notes": ""},
                "summary": "Résumé du chapitre.",
                "risks": [],
            },
            ensure_ascii=False,
        )
    # --- Translation (M2) ---
    if "bilingual proofreader" in system:
        return json.dumps({"issues": [], "confidence": 0.9, "notes": "ok"}, ensure_ascii=False)
    if "style guide" in system and "literary translator" not in system:
        return json.dumps(
            {
                "voice": "3e personne",
                "tense": "passé",
                "register_by_scene": {"dialogue": "vivant"},
                "chengyu": "sens",
                "poetry": "vers",
                "onomatopoeia": "adaptées",
                "system_messages": "crochets",
            },
            ensure_ascii=False,
        )
    if "relecteur" in system:
        return json.dumps({"verdicts": []}, ensure_ascii=False)
    if "conseil" in system:
        return json.dumps({"target_form": "X", "justification": "ok"}, ensure_ascii=False)
    if "entité ambiguë" in system:
        return json.dumps({"type": "character", "reason": "ok"}, ensure_ascii=False)
    if "Targeted repair" in system:
        seg_ids = re.findall(r"\[(w1\.c\d+\.p\d+)\]", user)
        return json.dumps(
            {"translations": [{"id": sid, "target": f"Lin Daiyu {sid}"} for sid in seg_ids]},
            ensure_ascii=False,
        )
    if "literary translator" in system:
        window_block = user.split("== SOURCE WINDOW")[1]
        translations = []
        for match in re.finditer(r"\[(w1\.c\d+\.p\d+)(?:\|[^\]]+)?\]\s*(.+)", window_block):
            seg_id, source = match.group(1), match.group(2).strip()
            if seg_id.endswith(".p00000"):
                fr = "Titre."  # `title` segment (E-4): distinct text (otherwise `check_loops`)
            elif "林黛玉" in source:
                fr = "Lin Daiyu."
            else:
                fr = "Il vint."
            translations.append({"id": seg_id, "target": fr})
        return json.dumps({"translations": translations}, ensure_ascii=False)
    if "résumé de synthèse" in system:
        return json.dumps({"summary": "Résumé de synthèse."}, ensure_ascii=False)
    if "namer" in system:
        payload = json.loads(user)
        decisions = []
        for e in payload["entites_a_trancher"]:
            candidates = e.get("formes_mecaniques_candidates") or []
            decisions.append(
                {
                    "entity_id": e["entity_id"],
                    "strategie": "transliterate" if candidates else "keep",
                    "target_form": candidates[0] if candidates else e["canonical_form"],
                    "confidence": 0.9,
                    "justification": "Décision de test.",
                }
            )
        return json.dumps({"decisions": decisions}, ensure_ascii=False)
    raise AssertionError(f"prompt inattendu : {system[:60]}")


def _settings() -> Settings:
    # **Explicit** `second_chance=False`: the gate must be closed for the base
    # tests even if `FACTORY_SECOND_CHANCE=1` lingers in `.env` (the second
    # chance tests arm the gate via `_sc_settings()`).
    return Settings(
        second_chance=False,
        prompts_dir=REPO_ROOT / "prompts",
        artifacts_dir=REPO_ROOT / "artifacts",
    )


@pytest.fixture
async def file_engine(tmp_path: Path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
        connect_args={"timeout": 30},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


async def _ingest_and_prepass(session_factory, tmp_path: Path):
    async with session_factory() as session:
        path = tmp_path / "w.txt"
        path.write_text(WORK, encoding="utf-8")
        work, rep = await pipeline.ingest_file(session, path, work_id="w1")
        assert not rep.fatal
        gateway = build_stub_gateway(session, make_transport(_handler), tmp_path / "art", run_id="prepass-w1")
        await prepass_pipeline.run_prepass(
            session, session_factory, work, gateway, _settings(), default_models(), concurrency=2
        )
        await session.commit()


async def test_translation_pipeline(file_engine, tmp_path: Path) -> None:
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="translate-w1"
        )
        result = await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _settings(), default_models()
        )
        await session.commit()

        assert len(result.chapters) == 2
        assert result.total_segments == 6  # 3 segments per chapter (2 body + E-4 title)
        assert result.total_accepted + result.total_flagged == result.total_segments
        # A-8 (D-Q9): single-arc work - the seam pass is useless,
        # its skip is carried by the job summary, never silent; the
        # zh-s -> fr languages are registered profiles (no fallback).
        assert result.seam_skipped is True
        assert result.profile_fallbacks == {}

        # The translations are persisted with the bible term respected.
        translations = (await session.execute(select(Translation))).scalars().all()
        final = [t for t in translations if t.status in ("accepted", "flagged")]
        assert len(final) == 6
        for t in final:
            assert t.context_hash
            assert t.idempotency_key
        # The segment containing 林黛玉 must contain "Lin Daiyu" (names check).
        daiyu_final = [t for t in final if "林黛玉" in (await session.get(Segment, t.segment_id)).source_text]
        assert daiyu_final
        assert all("Lin Daiyu" in t.texte for t in daiyu_final)

        # The QA results are recorded (deterministic + judge).
        qa = (await session.execute(select(QaResult))).scalars().all()
        kinds = {q.kind for q in qa}
        assert "deterministic" in kinds
        assert "judge" in kinds


async def test_judge_truncation_is_non_blocking_and_marks_unavailable(
    file_engine, tmp_path: Path
) -> None:
    """Judge truncation: the run continues, the translation is persisted, the judge
    QA is marked unavailable with `score=None` (never a fabricated `1.0`)."""
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    def truncating_judge(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "bilingual proofreader" in system:
            raise LlmTruncatedError("sortie tronquée")
        return _handler(model, body)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session,
            make_transport(truncating_judge),
            tmp_path / "art",
            run_id="translate-w1",
        )
        result = await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _settings(), default_models()
        )
        await session.commit()

        # The run did not fail: all the windows are published.
        assert result.total_segments == 6
        final = [
            t
            for t in (await session.execute(select(Translation))).scalars().all()
            if t.status in ("accepted", "flagged")
        ]
        assert len(final) == 6

        judge_rows = [
            q
            for q in (await session.execute(select(QaResult))).scalars().all()
            if q.kind == "judge"
        ]
        assert judge_rows, "une ligne juge est écrite même indisponible"
        for row in judge_rows:
            payload = decode_qa_payload(row.checks)
            assert isinstance(payload, dict)
            assert payload.get("unavailable") == "truncated"
            assert payload.get("issues") == []
            assert row.score is None, "aucun score fabriqué pour un juge indisponible"
            assert row.verdict is not None


async def test_judge_empty_pass_is_non_blocking_and_marks_unavailable(
    file_engine, tmp_path: Path
) -> None:
    """Empty pass (0.0, no issue): bounded unavailable, never a score 1.0.

    The run continues, the segments are published on the deterministic checks
    alone, and the judge QA carries `unavailable="empty"` with `score=None`.
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    def empty_judge(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "bilingual proofreader" in system:
            return json.dumps({"issues": [], "confidence": 0.0, "notes": None})
        return _handler(model, body)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session,
            make_transport(empty_judge),
            tmp_path / "art",
            run_id="translate-w1",
        )
        result = await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _settings(), default_models()
        )
        await session.commit()

        assert result.total_segments == 6
        final = [
            t
            for t in (await session.execute(select(Translation))).scalars().all()
            if t.status in ("accepted", "flagged")
        ]
        assert len(final) == 6
        judge_rows = [
            q
            for q in (await session.execute(select(QaResult))).scalars().all()
            if q.kind == "judge"
        ]
        assert judge_rows
        for row in judge_rows:
            payload = decode_qa_payload(row.checks)
            assert isinstance(payload, dict)
            assert payload.get("unavailable") == "empty"
            assert payload.get("issues") == []
            assert payload.get("confidence") is None
            assert row.score is None, "aucun score fabriqué pour une passe vide"
            assert row.verdict is not None


async def test_rejudge_releases_sqlite_write_lock_before_judging(
    file_engine, tmp_path: Path
) -> None:
    """Re-judge: the scene is validated before the judge calls.

    On SQLite, keeping the `analyze_scene` transaction open while the
    judge passes write their `llm_calls` in a separate session
    blocks writing until `database is locked`. The scene prompt is
    modified here to force a real call (and not a cache replay).
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)
    base = _settings()
    prompts = tmp_path / "prompts-rejudge"
    shutil.copytree(base.prompts_dir, prompts)
    scene_path = prompts / base.prompts_version / "scene.md"
    scene_path.write_text(
        scene_path.read_text(encoding="utf-8") + "\n<!-- cache miss -->\n",
        encoding="utf-8",
    )

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="translate-w1"
        )
        await translation_pipeline.run_translation(
            session, session_factory, work, gateway, base, default_models()
        )
        await session.commit()

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="rejudge-w1"
        )
        settings = base.model_copy(
            update={"prompts_dir": prompts, "judge_passes": 1}
        )
        counts = await translation_pipeline.rejudge_windows(
            session, session_factory, work, gateway, settings, default_models()
        )
        await session.commit()

    assert counts["windows"] == 2
    assert counts["judge_calls"] == 2
    async with session_factory() as session:
        judge_rows = (
            await session.execute(select(QaResult).where(QaResult.kind == "judge"))
        ).scalars().all()
        assert len(judge_rows) == 2


async def test_retranslate_commits_scene_before_repair(
    file_engine, tmp_path: Path, monkeypatch
) -> None:
    """Targeted re-translation: the scene is validated before the repair call.

    The `llm_calls` log of `analyze_scene` is flushed. As long as it is not
    committed, the `_one_group` session holds the SQLite write lock during
    the LLM call of `repair_window`. A second session (short timeout) updates
    `jobs` at the start of the repair: it must pass, and the scene log
    must already be visible.
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    async with session_factory() as session:
        job = Job(work_id="w1", stage="translate", status="running")
        session.add(job)
        await session.commit()
        await session.refresh(job)
        job_id = job.id
        baseline = (
            await session.execute(select(func.count()).select_from(LlmCall))
        ).scalar_one()

    probe_engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
        connect_args={"timeout": 0.1},
    )
    probe_factory = async_sessionmaker(probe_engine, expire_on_commit=False)
    real_repair = repair_mod.repair_window
    visible_counts: list[int] = []

    async def repair_with_probe(*args, **kwargs):
        async with probe_factory() as other:
            job = await other.get(Job, job_id)
            assert job is not None
            job.progress = {"probe": "repair"}
            await other.commit()
            count = (
                await other.execute(select(func.count()).select_from(LlmCall))
            ).scalar_one()
        visible_counts.append(count)
        return await real_repair(*args, **kwargs)

    monkeypatch.setattr(repair_mod, "repair_window", repair_with_probe)

    try:
        async with session_factory() as session:
            work = await persist.load_work(session, "w1")
            assert work is not None
            gateway = build_stub_gateway(
                session, make_transport(_handler), tmp_path / "art", run_id="retranslate-w1"
            )
            target = next(
                segment.id
                for segment in work.chapters[0].segments
                if not segment.id.endswith(".p00000")
            )
            result = await translation_pipeline.retranslate_segments(
                session,
                session_factory,
                work,
                gateway,
                _settings(),
                default_models(),
                [target],
            )
            await session.commit()
    finally:
        await probe_engine.dispose()

    assert result["segments"] == 1
    assert visible_counts == [baseline + 1]


async def test_retranslate_passes_raw_unlimited_phase_concurrency(
    file_engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`llm_phase_concurrency=0` passes through as is and the adjacent chapters
    stay in distinct waves (never two consecutive chapters)."""
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    waves: list[tuple[int, int]] = []

    async def fake_fan_out(items, worker, *, limit):
        waves.append((limit, len(items)))
        return []

    monkeypatch.setattr(translation_pipeline, "fan_out", fake_fan_out)
    settings = _settings().model_copy(update={"llm_phase_concurrency": 0})
    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, never_called(), tmp_path / "art", run_id="retranslate-unlimited"
        )
        targets = [
            next(
                segment.id
                for segment in chapter.segments
                if not segment.id.endswith(".p00000")
            )
            for chapter in work.chapters[:2]
        ]
        result = await translation_pipeline.retranslate_segments(
            session,
            session_factory,
            work,
            gateway,
            settings,
            default_models(),
            targets,
        )

    assert waves == [(0, 1), (0, 1)], (
        "0 traverse tel quel ; chapitres adjacents dans des vagues distinctes"
    )
    assert result["missing"] == sorted(targets)


async def test_retranslate_goal_follows_known_defects(
    file_engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The re-translation goal follows the known defects, without value change.

    With audit defects, the call and the row key carry `repair`;
    without a provided defect, they carry `reformulate` (historical behavior).
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    call_goals: list[str] = []
    row_goals: list[str] = []
    real_repair = repair_mod.repair_window
    real_row_key = repair_mod.repair_row_key

    async def capture_repair(*args, **kwargs):
        call_goals.append(kwargs["goal"])
        return await real_repair(*args, **kwargs)

    def capture_row_key(*args, **kwargs):
        row_goals.append(kwargs["goal"])
        return real_row_key(*args, **kwargs)

    monkeypatch.setattr(repair_mod, "repair_window", capture_repair)
    monkeypatch.setattr(repair_mod, "repair_row_key", capture_row_key)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="retranslate-goal-w1"
        )
        target = next(
            segment.id
            for segment in work.chapters[0].segments
            if not segment.id.endswith(".p00000")
        )
        issue = QaIssue(
            segment_id=target,
            category=QaCategory.TERMINOLOGY,
            severity=QaSeverity.MAJOR,
            description="terme impose",
        )
        result = await translation_pipeline.retranslate_segments(
            session,
            session_factory,
            work,
            gateway,
            _settings(),
            default_models(),
            [target],
            issues_by_segment={target: [issue]},
        )
        await session.commit()

    assert result["segments"] == 1
    assert call_goals == ["repair"]
    assert row_goals == ["repair"]

    call_goals.clear()
    row_goals.clear()

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="retranslate-goal-w2"
        )
        result = await translation_pipeline.retranslate_segments(
            session,
            session_factory,
            work,
            gateway,
            _settings(),
            default_models(),
            [target],
        )
        await session.commit()

    assert result["segments"] == 1
    assert call_goals == ["reformulate"]
    assert row_goals == ["reformulate"]


async def test_retranslate_purges_old_window_qa_and_keeps_final_pair(
    file_engine, tmp_path: Path
) -> None:
    """Targeted repair: the QA of the old window publication
    disappear, the new pair is anchored on the current final row.

    Finding w007: the window anchor (first segment, outside targets) kept the
    QA of the old attempt; the non-re-translated segments kept resolving it
    and the report aggregated a stale verdict.
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="translate-w1"
        )
        await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _settings(), default_models()
        )
        await session.commit()

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        chapter = work.chapters[0]
        anchor = chapter.segments[0].id
        target = next(s.id for s in chapter.segments if s.id != anchor)
        old_anchor = (
            await session.execute(
                select(Translation).where(
                    Translation.segment_id == anchor,
                    Translation.status.in_(("accepted", "flagged")),
                )
            )
        ).scalars().one()
        old_qa_ids = {
            row.id
            for row in (
                await session.execute(
                    select(QaResult).where(QaResult.translation_id == old_anchor.id)
                )
            ).scalars()
        }
        assert old_qa_ids, "la fenetre initiale porte une paire QA"
        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="retranslate-w1"
        )
        await translation_pipeline.retranslate_segments(
            session,
            session_factory,
            work,
            gateway,
            _settings(),
            default_models(),
            [target],
        )
        await session.commit()

    async with session_factory() as session:
        remaining_old = (
            await session.execute(select(QaResult.id).where(QaResult.id.in_(old_qa_ids)))
        ).scalars().all()
        assert remaining_old == [], "aucune QA de l'ancienne publication ne survit"

        new_final = (
            await session.execute(
                select(Translation).where(
                    Translation.segment_id == target,
                    Translation.status.in_(("accepted", "flagged")),
                )
            )
        ).scalars().one()
        new_qa = (
            await session.execute(
                select(QaResult).where(QaResult.translation_id == new_final.id)
            )
        ).scalars().all()
        assert {row.kind for row in new_qa} == {"deterministic", "judge"}
        deterministic = next(row for row in new_qa if row.kind == "deterministic")
        checks = decode_qa_payload(deterministic.checks)
        assert isinstance(checks, list)
        names = next(check for check in checks if check.get("name") == "names")
        assert names.get("passed") is True, "le texte final corrige ne porte plus de warning names"


async def test_rejudge_failure_preserves_previous_qa(
    file_engine, tmp_path: Path
) -> None:
    """A judge failure does not delete the previous QA pairs.

    The replacement of the chapter pairs is a single transaction, after
    the judge calls: no intermediate state without a pair is visible.
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="translate-w1"
        )
        await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _settings(), default_models()
        )
        await session.commit()

    async with session_factory() as session:
        previous = (
            await session.execute(select(QaResult).where(QaResult.kind == "judge"))
        ).scalars().all()
        previous_ids = {row.id for row in previous}
        assert len(previous_ids) == 2

    def failing(model: str, body: dict) -> str:
        if model == "openai/gpt-5":
            raise RuntimeError("juge indisponible")
        return _handler(model, body)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(failing), tmp_path / "art", run_id="rejudge-w1"
        )
        settings = _settings().model_copy(update={"judge_passes": 1})
        with pytest.raises(LlmError):
            await translation_pipeline.rejudge_windows(
                session, session_factory, work, gateway, settings, default_models()
            )

    async with session_factory() as session:
        after = (
            await session.execute(select(QaResult).where(QaResult.kind == "judge"))
        ).scalars().all()
        assert {row.id for row in after} == previous_ids


async def test_rejudge_replaces_unavailable_marker_with_clean_verdict(
    file_engine, tmp_path: Path
) -> None:
    """A successful re-judge replaces the `unavailable` marker with a clean verdict.

    Unavailability is a datum of the last evaluation, not a definitive
    state: the re-judge replaces the QA pair (never two coexisting verdicts).
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    def truncating_judge(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "bilingual proofreader" in system:
            raise LlmTruncatedError("sortie tronquée")
        return _handler(model, body)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session,
            make_transport(truncating_judge),
            tmp_path / "art",
            run_id="translate-w1",
        )
        await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _settings(), default_models()
        )
        await session.commit()

    async with session_factory() as session:
        unavailable_rows = (
            await session.execute(select(QaResult).where(QaResult.kind == "judge"))
        ).scalars().all()
        assert len(unavailable_rows) == 2
        assert all(
            isinstance(decode_qa_payload(row.checks), dict)
            and decode_qa_payload(row.checks).get("unavailable") == "truncated"
            for row in unavailable_rows
        )

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="rejudge-w1"
        )
        settings = _settings().model_copy(update={"judge_passes": 1})
        counts = await translation_pipeline.rejudge_windows(
            session, session_factory, work, gateway, settings, default_models()
        )
        await session.commit()

    assert counts["windows"] == 2
    async with session_factory() as session:
        rows = (
            await session.execute(select(QaResult).where(QaResult.kind == "judge"))
        ).scalars().all()
        assert len(rows) == 2, "la paire QA est remplacée, jamais dupliquée"
        for row in rows:
            payload = decode_qa_payload(row.checks)
            assert isinstance(payload, dict)
            assert "unavailable" not in payload
            assert row.score is not None


async def test_translation_is_idempotent(file_engine, tmp_path: Path) -> None:
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        settings = _settings()
        models = default_models()

        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="translate-w1"
        )
        await translation_pipeline.run_translation(session, session_factory, work, gateway, settings, models)
        await session.commit()
        n1 = len((await session.execute(select(Translation))).scalars().all())

        gateway2 = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="translate-w1"
        )
        await translation_pipeline.run_translation(session, session_factory, work, gateway2, settings, models)
        await session.commit()
        n2 = len((await session.execute(select(Translation))).scalars().all())

        assert n1 == n2, "le re-run ne doit pas créer de doublon (idempotence par context_hash)"


async def test_translation_resume_replays_segments_marked_stale(
    file_engine, tmp_path: Path
) -> None:
    """CLI resume: an already marked `stale` segment is re-translated, never served.

    Same rule as Temporal (`_is_finalized`): a `stale` row is not
    final, so the window is not finalized and the fixed point resumes the
    chapter. The stale history stays consultable (append-only, invariant 9)
    and a new current final row is published.
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="translate-w1"
        )
        await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _settings(), default_models()
        )
        await session.commit()
        chapter1 = (
            select(Segment.id)
            .join(ChapterRow, Segment.chapter_id == ChapterRow.id)
            .where(ChapterRow.work_id == "w1", ChapterRow.index == 1)
        )
        await session.execute(
            update(Translation)
            .where(
                Translation.segment_id.in_(chapter1),
                Translation.status.in_(("accepted", "flagged")),
            )
            .values(status="stale")
        )
        await session.commit()
        rows_before = len((await session.execute(select(Translation))).scalars().all())

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="translate-w1"
        )
        await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _settings(), default_models()
        )
        await session.commit()

    async with session_factory() as session:
        rows_after = len((await session.execute(select(Translation))).scalars().all())
        stale = (
            await session.execute(
                select(func.count(Translation.id)).where(
                    Translation.segment_id.in_(chapter1),
                    Translation.status == "stale",
                )
            )
        ).scalar_one()
        finals = (
            await session.execute(
                select(func.count(func.distinct(Translation.segment_id))).where(
                    Translation.segment_id.in_(chapter1),
                    Translation.status.in_(("accepted", "flagged")),
                )
            )
        ).scalar_one()
    # The context has not changed: the same idempotency key republishes the row
    # (no duplicate), without adding any (invariant 6).
    assert rows_after == rows_before
    assert stale == 0, "le segment stale doit etre republie avec une ligne finale"
    assert finals == 3, "une ligne finale courante par segment du chapitre 1"


async def _empty_delta(
    session,
    session_factory,
    work,
    chapters,
    *,
    speaker_observations,
    gateway,
    settings,
    models,
    progress=None,
):
    """Delta phase without discovery: no invalidated chapter."""
    return DeltaPhaseResult(work_id=work.id)


async def _delta_alias_invalidation(
    session,
    session_factory,
    work,
    chapters,
    *,
    speaker_observations,
    gateway,
    settings,
    models,
    progress=None,
):
    """Simulate a delta discovery: new alias then real invalidation.

    The alias is attached to a known entity and present in the text of both
    chapters: the windows really change `context_hash`, as after
    a delta discovery (undecided entities enter the alias ref).
    """
    entity_id = (
        await session.execute(
            select(EntityRow.id).where(
                EntityRow.work_id == work.id,
                EntityRow.canonical_form == "\u6797\u9edb\u7389",
            )
        )
    ).scalar_one()
    session.add(
        AliasRow(
            entity_id=entity_id,
            alias_form="\u9edb\u7389",
            from_chapter=1,
            to_chapter=None,
            frequency=len(work.chapters),
            version=1,
            auteur="delta",
        )
    )
    await session.commit()
    bible = await persist.load_bible(session, work.id)
    assert bible is not None
    alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
    invalidated = await invalidate_stale(
        session,
        work.id,
        bible,
        alias_index,
        models.get("translator"),
        settings.prompts_version,
    )
    await session.commit()
    return DeltaPhaseResult(work_id=work.id, invalidated_chapters=invalidated)


async def _delta_new_entity_chapter1(
    session,
    session_factory,
    work,
    chapters,
    *,
    speaker_observations,
    gateway,
    settings,
    models,
    progress=None,
):
    """Delta discovery of an entity present only in chapter 1.

    The form `\u9192\u6765` (title of chapter 1) does not exist in chapter 2: only
    the window of chapter 1 changes `context_hash`. This case isolates the continuity
    cascade: re-translating chapter 1 changes its final verbatim, hence the
    context of chapter 2, without chapter 2 being invalidated by the delta.
    """
    await persist_delta_entities(
        session,
        work,
        [DeltaObservation(form="\u9192\u6765", chapter=1)],
    )
    await session.commit()
    bible = await persist.load_bible(session, work.id)
    assert bible is not None
    alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
    invalidated = await invalidate_stale(
        session,
        work.id,
        bible,
        alias_index,
        models.get("translator"),
        settings.prompts_version,
    )
    await session.commit()
    return DeltaPhaseResult(work_id=work.id, invalidated_chapters=invalidated)


async def test_delta_invalidated_chapters_are_retranslated_once(
    file_engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The delta invalidates chapters: a single re-translation, without final stale.

    The initial pass publishes final rows, then the delta phase discovers an
    alias and marks the windows `stale`. The job re-translates exactly these
    chapters once (same chapters, canonical order), the final rows are no
    longer `stale` and the chapters go back to `translated` / `flagged`: the
    audit prerequisites (`accepted` / `flagged`) are satisfied.
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    original = translation_pipeline._translate_chapter
    calls: list[int] = []

    async def counting_translate_chapter(session, work, bible, alias_index, chapter, **kwargs):
        calls.append(chapter.index)
        return await original(session, work, bible, alias_index, chapter, **kwargs)

    monkeypatch.setattr(translation_pipeline, "_translate_chapter", counting_translate_chapter)
    monkeypatch.setattr(
        translation_pipeline, "run_delta_phase", _delta_alias_invalidation
    )

    events: list[dict] = []

    async def collect(event: dict) -> None:
        events.append(event)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="translate-w1"
        )
        result = await translation_pipeline.run_translation(
            session,
            session_factory,
            work,
            gateway,
            _settings(),
            default_models(),
            progress=collect,
        )
        await session.commit()

    # Initial pass (2 chapters) + one re-translation per invalidated chapter.
    assert calls == [1, 2, 1, 2], "une seule re-traduction par chapitre invalide"
    assert result.delta_invalidated_chapters == [1, 2]
    assert result.delta_retranslated_chapters == [1, 2]
    assert result.delta_retranslation_segments == 6
    # The totals carry the final rows, never the sum of the two passes.
    assert result.total_segments == 6
    assert result.total_accepted + result.total_flagged == 6
    assert [e["phase"] for e in events if e["phase"] == "re_translation"], (
        "la re-traduction delta doit etre visible en progression"
    )

    async with session_factory() as session:
        statuses = dict(
            (await session.execute(select(ChapterRow.index, ChapterRow.status))).all()
        )
        assert set(statuses) == {1, 2}
        assert set(statuses.values()) <= {"translated", "flagged"}, (
            "aucun chapitre ne doit rester stale apres la re-traduction"
        )
        finals = (
            await session.execute(
                select(func.count(Translation.id)).where(
                    Translation.status.in_(("accepted", "flagged"))
                )
            )
        ).scalar_one()
        # The stale history stays consultable (append-only), but each
        # segment has a current final row: the audit sees the complete corpus.
        assert finals == 6
        stale_rows = (
            await session.execute(
                select(func.count(Translation.id)).where(Translation.status == "stale")
            )
        ).scalar_one()
        assert stale_rows == 6, "la re-traduction delta publie un nouveau hash"

    # Resume: a delta without discovery replays nothing. The `stale` history
    # rows do not fool `_is_finalized` and no final row is
    # duplicated.
    monkeypatch.setattr(translation_pipeline, "run_delta_phase", _empty_delta)
    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session,
            make_transport(_handler),
            tmp_path / "art",
            run_id="translate-w1-retry",
        )
        retry = await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _settings(), default_models()
        )
        await session.commit()
    assert all(c.skipped for c in retry.chapters), (
        "reprise a jour : chaque chapitre est saute, aucun appel LLM"
    )
    assert retry.delta_invalidated_chapters == []
    assert retry.delta_retranslated_chapters == []
    async with session_factory() as session:
        finals = (
            await session.execute(
                select(func.count(Translation.id)).where(
                    Translation.status.in_(("accepted", "flagged"))
                )
            )
        ).scalar_one()
        total_rows = (
            await session.execute(select(func.count(Translation.id)))
        ).scalar_one()
    assert finals == 6
    assert total_rows == 12, "6 lignes stale d'historique + 6 lignes finales"


async def test_delta_without_invalidation_adds_no_retranslation(
    file_engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Delta without invalidation: no additional pass (unchanged behavior)."""
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    original = translation_pipeline._translate_chapter
    calls: list[int] = []

    async def counting_translate_chapter(session, work, bible, alias_index, chapter, **kwargs):
        calls.append(chapter.index)
        return await original(session, work, bible, alias_index, chapter, **kwargs)

    monkeypatch.setattr(translation_pipeline, "_translate_chapter", counting_translate_chapter)
    monkeypatch.setattr(translation_pipeline, "run_delta_phase", _empty_delta)

    events: list[dict] = []

    async def collect(event: dict) -> None:
        events.append(event)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="translate-w1"
        )
        result = await translation_pipeline.run_translation(
            session,
            session_factory,
            work,
            gateway,
            _settings(),
            default_models(),
            progress=collect,
        )
        await session.commit()

    assert calls == [1, 2], "aucune seconde passe quand le delta n'invalide rien"
    assert result.delta_invalidated_chapters == []
    assert result.delta_retranslated_chapters == []
    assert result.delta_retranslation_segments == 0
    assert not [e for e in events if e["phase"] == "re_translation"]
    assert result.total_accepted + result.total_flagged == 6


async def test_delta_retranslation_failure_fails_the_job(
    file_engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A re-translation failure fails the job, never a success with stale."""
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    original = translation_pipeline._translate_chapter
    calls: list[int] = []

    async def failing_translate_chapter(session, work, bible, alias_index, chapter, **kwargs):
        calls.append(chapter.index)
        if chapter.index == 1 and calls.count(1) == 2:
            raise RuntimeError("panne simulee")
        return await original(session, work, bible, alias_index, chapter, **kwargs)

    monkeypatch.setattr(translation_pipeline, "_translate_chapter", failing_translate_chapter)
    monkeypatch.setattr(
        translation_pipeline, "run_delta_phase", _delta_alias_invalidation
    )

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="translate-w1"
        )
        with pytest.raises(RuntimeError, match="re-traduction apres delta echouee"):
            await translation_pipeline.run_translation(
                session, session_factory, work, gateway, _settings(), default_models()
            )
    assert calls.count(1) == 2, "la re-traduction du chapitre 1 a bien ete tentee"


async def test_delta_subset_invalidation_does_not_cascade(
    file_engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A partial invalidation stays bounded: no cascade within the pass.

    The delta discovers an entity only in chapter 1. The re-translation
    changes the final verbatim of chapter 1, so the `context_hash` of chapter 2
    (continuity) is no longer reproducible. The bounded pass does not re-translate
    chapter 2: it stays `translated` / `flagged` (the audit sees it) and a
    later invalidation will flag it. This test freezes this assumed behavior.
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    original = translation_pipeline._translate_chapter
    calls: list[int] = []

    async def counting_translate_chapter(session, work, bible, alias_index, chapter, **kwargs):
        calls.append(chapter.index)
        return await original(session, work, bible, alias_index, chapter, **kwargs)

    monkeypatch.setattr(translation_pipeline, "_translate_chapter", counting_translate_chapter)
    monkeypatch.setattr(
        translation_pipeline, "run_delta_phase", _delta_new_entity_chapter1
    )

    translation_calls: dict[int, int] = {}

    def changing_handler(model: str, body: dict) -> str:
        out = _handler(model, body)
        if "literary translator" not in body["messages"][0]["content"]:
            return out
        user = body["messages"][1]["content"]
        match = re.search(r"\[w1\.c(\d+)\.p", user)
        if match is None:
            return out
        chapter = int(match.group(1))
        translation_calls[chapter] = translation_calls.get(chapter, 0) + 1
        if chapter == 1 and translation_calls[chapter] >= 2:
            payload = json.loads(out)
            for item in payload["translations"]:
                item["target"] = f"{item['target']} Encore."
            return json.dumps(payload, ensure_ascii=False)
        return out

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(changing_handler), tmp_path / "art", run_id="translate-w1"
        )
        result = await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _settings(), default_models()
        )
        await session.commit()

    assert calls == [1, 2, 1], "seul le chapitre invalide est re-traduit"
    assert result.delta_invalidated_chapters == [1]
    assert result.delta_retranslated_chapters == [1]
    assert result.delta_retranslation_segments == 3
    assert result.total_accepted + result.total_flagged == 6

    async with session_factory() as session:
        statuses = dict(
            (await session.execute(select(ChapterRow.index, ChapterRow.status))).all()
        )
        assert set(statuses.values()) <= {"translated", "flagged"}
        bible = await persist.load_bible(session, "w1")
        assert bible is not None
        alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
        stale = await find_stale_chapters(
            session,
            "w1",
            bible,
            alias_index,
            default_models().get("translator"),
            _settings().prompts_version,
        )
    assert stale == [2], (
        "la cascade de continuite est signalee par l'invalidation, pas rattrapee "
        "dans la passe bornee"
    )


async def test_out_of_run_invalidated_chapters_stay_stale(
    file_engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bounded run does not re-translate invalidated chapters outside its scope.

    The first run finalizes both chapters. The second is restricted to
    chapter 1; the delta invalidates both (alias visible everywhere). The bounded
    pass re-translates chapter 1 (within the run) and leaves chapter 2
    `stale`: it appears in `delta_invalidated_chapters`, not in
    `delta_retranslated_chapters`.
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    monkeypatch.setattr(translation_pipeline, "run_delta_phase", _empty_delta)
    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="translate-w1"
        )
        await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _settings(), default_models()
        )
        await session.commit()

    monkeypatch.setattr(
        translation_pipeline, "run_delta_phase", _delta_alias_invalidation
    )
    async with session_factory() as session:
        full = await persist.load_work(session, "w1")
        assert full is not None
        work = _filter_chapters(full, {1})
        gateway = build_stub_gateway(
            session,
            make_transport(_handler),
            tmp_path / "art",
            run_id="translate-w1-scoped",
        )
        result = await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _settings(), default_models()
        )
        await session.commit()

    assert result.delta_invalidated_chapters == [1, 2]
    assert result.delta_retranslated_chapters == [1]
    assert result.delta_retranslation_segments == 3
    assert result.total_accepted + result.total_flagged == 3

    async with session_factory() as session:
        statuses = dict(
            (await session.execute(select(ChapterRow.index, ChapterRow.status))).all()
        )
        assert statuses[1] in ("translated", "flagged")
        assert statuses[2] == "stale", "hors perimetre du run : jamais re-traduit ici"
        finals = dict(
            (
                await session.execute(
                    select(ChapterRow.index, func.count(Translation.id))
                    .join(Segment, Segment.chapter_id == ChapterRow.id)
                    .join(Translation, Translation.segment_id == Segment.id)
                    .where(Translation.status.in_(("accepted", "flagged")))
                    .group_by(ChapterRow.index)
                )
            ).all()
        )
    assert finals == {1: 3}, "l'audit ne voit que les lignes finales du run"


async def test_stop_keeps_finalized_chapters_and_reuses_paid_calls(
    file_engine, tmp_path: Path
) -> None:
    """A stop mid-way does not lose the work already done (invariant 6).

    Scenario: chapter 1 is finalized, chapter 2 is interrupted (the
    judge of chapter 2 is cancelled). On restart:

    - chapter 1 **stays in the database** and is **not re-translated** (`skipped`);
    - chapter 2 is resumed, but its already paid LLM calls (scene analysis,
      translation pass) are **replayed from the idempotent cache**: the
      restart only pays for what was interrupted.
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    def kind_of(body: dict) -> str:
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        if "Targeted repair" in system:
            return "repair"
        if "bilingual proofreader" in system:
            return "judge"
        if "literary translator" in system:
            return "translate"
        if "Analyze the scene of the source window" in user:
            return "scene"
        return "other"

    # --- Pass 1: interrupted on the judge of chapter 2 ----------------------
    async def interrupting(model: str, body: dict) -> tuple[str, Usage, int, float]:
        user = body["messages"][1]["content"]
        if kind_of(body) == "judge" and "w1.c0002" in user:
            raise asyncio.CancelledError()
        return _handler(model, body), Usage(input_tokens=10, output_tokens=5), 1, 0.0

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, interrupting, tmp_path / "art", run_id="translate-w1"
        )
        with pytest.raises(asyncio.CancelledError):
            await translation_pipeline.run_translation(
                session, session_factory, work, gateway, _settings(), default_models()
            )
        await session.commit()
        final = [
            t
            for t in (await session.execute(select(Translation))).scalars().all()
            if t.status in ("accepted", "flagged")
        ]
        assert len(final) == 3, "le chapitre 1 finalisé doit rester en base"

    # --- Pass 2: restart ---------------------------------------------------
    replayed: list[str] = []

    def counting(model: str, body: dict) -> str:
        replayed.append(kind_of(body))
        return _handler(model, body)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(counting), tmp_path / "art", run_id="translate-w1"
        )
        result = await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _settings(), default_models()
        )
        await session.commit()

    skipped = {c.chapter_index for c in result.chapters if c.skipped}
    assert skipped == {1}, f"le chapitre 1 finalisé doit être sauté, pas retraduit ({skipped})"
    # The scene and the translation of chapter 2 were paid AND logged
    # before the stop (step commit boundaries): the restart does not replay
    # them - it only pays for the interrupted judge passes and the
    # repair rounds, which are after the stop.
    assert "scene" not in replayed, f"scene analysis rejouée : {replayed}"
    assert "translate" not in replayed, f"passe de traduction rejouée : {replayed}"
    assert replayed, "le chapitre 2 doit bien reprendre son QA"


WORK4 = """第一章 醒来
他睁开眼睛。
"你醒了。"林黛玉说。
第二章 入城
他来到洛阳城。
林黛玉在等他。
第三章 修炼
林黛玉开始修炼。
他感到力量增长。
第四章 出关
他离开了洛阳城。
林黛玉在门口等他。
"""


async def test_run_translation_multi_arc_reaches_fixed_point(file_engine, tmp_path: Path) -> None:
    """Multi-arc work: the run closes on an M4 fixed point, the re-run is a no-op.

    The arcs run in parallel (invariant 8): a seam may be
    translated with the continuity fallen back on the source, and the `context_hash`
    (which includes the continuity verbatim) then makes the following chapters
    stale. The stabilization of `run_translation` resumes all of this in
    dependency order: the re-run strictly re-translates nothing - any
    LLM request would raise `AssertionError` - and adds no row
    (invariant 6, a single final row per segment).
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    async with session_factory() as session:
        path = tmp_path / "w4.txt"
        path.write_text(WORK4, encoding="utf-8")
        work, rep = await pipeline.ingest_file(session, path, work_id="w1")
        assert not rep.fatal
        # Forced multi-arc split: ch 1-2 / ch 3-4 (M4 seam boundary).
        arc0 = (
            (await session.execute(select(ArcRow).where(ArcRow.work_id == "w1"))).scalars().first()
        )
        assert arc0 is not None
        arc0.chapter_end = 2
        session.add(ArcRow(id="w1.a02", work_id="w1", index=arc0.index + 1, chapter_start=3, chapter_end=4))
        await session.flush()
        await session.execute(
            update(ChapterRow)
            .where(ChapterRow.work_id == "w1", ChapterRow.index >= 3)
            .values(arc_id="w1.a02")
        )
        await session.commit()
        work = await persist.load_work(session, "w1")
        assert work is not None and len(work.arcs) >= 2
        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="prepass-w1"
        )
        await prepass_pipeline.run_prepass(
            session, session_factory, work, gateway, _settings(), default_models(), concurrency=2
        )
        await session.commit()

    async with session_factory() as session:
        work2 = await persist.load_work(session, "w1")
        assert work2 is not None
        assert len(work2.arcs) >= 2, "corpus multi-arcs attendu"
        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="translate-w1"
        )
        result = await translation_pipeline.run_translation(
            session, session_factory, work2, gateway, _settings(), default_models()
        )
        await session.commit()
        assert result.total_segments == 12
        assert result.total_accepted + result.total_flagged == result.total_segments
        # Multi-arc: the seam pass (M4 stabilization) did run.
        assert result.seam_skipped is False

    async with session_factory() as session:
        finals = (
            await session.execute(
                select(Translation).where(Translation.status.in_(("accepted", "flagged")))
            )
        ).scalars().all()
        assert len(finals) == 12, "une seule ligne finale par segment"
        assert len({t.segment_id for t in finals}) == 12
        rows_before = len((await session.execute(select(Translation))).scalars().all())

    def _boom(model: str, body: dict) -> str:
        raise AssertionError("appel LLM inattendu au re-run : point fixe non atteint")

    async with session_factory() as session:
        work3 = await persist.load_work(session, "w1")
        assert work3 is not None
        gateway2 = build_stub_gateway(
            session, make_transport(_boom), tmp_path / "art", run_id="translate-w1-re"
        )
        result2 = await translation_pipeline.run_translation(
            session, session_factory, work3, gateway2, _settings(), default_models()
        )
        await session.commit()
        assert all(c.skipped for c in result2.chapters)

    async with session_factory() as session:
        rows_after = len((await session.execute(select(Translation))).scalars().all())
        assert rows_after == rows_before, "re-run : aucune ligne ajoutée"


async def _seed_multi_arc_work(engine, tmp_path: Path, name: str) -> None:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        path = tmp_path / f"{name}.txt"
        path.write_text(WORK4, encoding="utf-8")
        work, rep = await pipeline.ingest_file(session, path, work_id="w1")
        assert not rep.fatal
        arc0 = (
            (await session.execute(select(ArcRow).where(ArcRow.work_id == "w1"))).scalars().first()
        )
        assert arc0 is not None
        arc0.chapter_end = 2
        session.add(
            ArcRow(
                id="w1.a02",
                work_id="w1",
                index=arc0.index + 1,
                chapter_start=3,
                chapter_end=4,
            )
        )
        await session.flush()
        await session.execute(
            update(ChapterRow)
            .where(ChapterRow.work_id == "w1", ChapterRow.index >= 3)
            .values(arc_id="w1.a02")
        )
        await session.commit()
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session,
            make_transport(_handler),
            tmp_path / f"{name}-prepass",
            run_id=f"prepass-{name}",
        )
        await prepass_pipeline.run_prepass(
            session, session_factory, work, gateway, _settings(), default_models(), concurrency=2
        )
        await session.commit()


async def _final_hashes(session) -> dict[str, str]:
    rows = (
        await session.execute(
            select(Translation.segment_id, Translation.context_hash).where(
                Translation.status.in_(("accepted", "flagged"))
            )
        )
    ).all()
    return {segment_id: context_hash for segment_id, context_hash in rows}


async def test_seam_excluded_from_parallel_and_matches_sequential(
    file_engine, tmp_path: Path, monkeypatch
) -> None:
    """F1: a seam is never translated before its predecessor.

    The arc fan-out is forced in reverse order (arc 1 before arc 0), which,
    without exclusion, would translate chapter 3 (seam) before chapter 2.
    With the fix, chapter 3 only appears after chapter 2, in the ordered
    M4 pass, and the final fixed point equals the reference sequential run
    (same `context_hash` per segment).
    """
    # Sequential reference: chapters translated in order N-1 -> N.
    await _seed_multi_arc_work(file_engine, tmp_path, "seq")
    ref_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    async with ref_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "seq-art", run_id="translate-seq"
        )
        for chapter in sorted(work.chapters, key=lambda c: c.index):
            await translation_pipeline.translate_chapter(
                session,
                "w1",
                chapter.index,
                gateway=gateway,
                settings=_settings(),
                models=default_models(),
            )
            await session.commit()
        reference = await _final_hashes(session)

    # Adversarial parallel run: arc groups executed backwards.
    parallel_engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'parallel.db'}",
        connect_args={"timeout": 30},
    )
    try:
        async with parallel_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await _seed_multi_arc_work(parallel_engine, tmp_path, "parallel")
        parallel_factory = async_sessionmaker(parallel_engine, expire_on_commit=False)

        translate_order: list[int] = []

        def recording_handler(model: str, body: dict) -> str:
            system = body["messages"][0]["content"]
            if "literary translator" in system:
                user = body["messages"][1]["content"]
                match = re.search(r"\[w1\.c(\d+)\.p\d+", user)
                if match:
                    translate_order.append(int(match.group(1)))
            return _handler(model, body)

        real_fan_out = translation_pipeline.fan_out

        async def reversed_fan_out(items, worker, *, limit):
            if isinstance(items, list) and len(items) > 1 and all(
                isinstance(item, list) for item in items
            ):
                items = list(reversed(items))
                limit = 1
            return await real_fan_out(items, worker, limit=limit)

        monkeypatch.setattr(translation_pipeline, "fan_out", reversed_fan_out)
        progress_events: list[dict] = []

        async def collect_progress(event: dict) -> None:
            progress_events.append(event)

        async with parallel_factory() as session:
            work = await persist.load_work(session, "w1")
            assert work is not None
            gateway = build_stub_gateway(
                session,
                make_transport(recording_handler),
                tmp_path / "parallel-art",
                run_id="translate-parallel",
            )
            result = await translation_pipeline.run_translation(
                session,
                parallel_factory,
                work,
                gateway,
                _settings(),
                default_models(),
                progress=collect_progress,
            )
            await session.commit()
            assert result.total_segments == 12
            # F2: no write into the gateway's shared state.
            assert "translator" not in gateway.models.window_limits
            final = await _final_hashes(session)

        overall_values = [
            int(event["overall"]["current"])
            for event in progress_events
            if isinstance(event.get("overall"), dict)
        ]
        assert overall_values, "jauge globale emise"
        assert overall_values == sorted(overall_values), "jauge globale monotone"
        assert overall_values[-1] == 12, "les coutures alimentent la jauge globale"
        assert 2 in translate_order and 3 in translate_order
        assert translate_order.index(2) < translate_order.index(3), (
            "la couture 3 ne doit etre traduite qu'apres son predecesseur 2"
        )
        assert final == reference, "point fixe identique au run sequentiel"
    finally:
        await parallel_engine.dispose()


async def test_hard_window_escalates_effort(file_engine, tmp_path: Path) -> None:
    """C2.2: persisted risk note -> translator pass at high effort.

    The request body carries `reasoning_effort: high` + `enable_thinking` for
    the hard window only; the other chapter stays on the low pass. And
    the immediate invalidation flags no stale (same inputs on both
    sides - no mass invalidation).
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    async with session_factory() as session:
        seg = (await session.execute(select(Segment).order_by(Segment.id))).scalars().first()
        assert seg is not None
        # Pre-pass risk note persisted on a segment of chapter 1.
        session.add(
            SegmentRisk(
                segment_id=seg.id,
                note="jeu de mots intraduisible",
                chapter_index=1,
                version=1,
                auteur="prepass",
            )
        )
        await session.commit()

    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return _handler(model, body)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(handler), tmp_path / "art", run_id="translate-w1"
        )
        await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _settings(), default_models()
        )
        await session.commit()

    translate_bodies = [
        b for b in bodies if any("literary translator" in m["content"] for m in b["messages"])
    ]
    assert len(translate_bodies) == 2
    hard = [b for b in translate_bodies if b.get("reasoning_effort") == "high"]
    easy = [b for b in translate_bodies if "reasoning_effort" not in b]
    assert len(hard) == 1, "la fenêtre dure passe à effort élevé"
    assert hard[0].get("thinking") is None and hard[0].get("reasoning_effort") == "high", (
        "leviers natifs du SDK (D-M21) : effort porté tel quel, pas de dialecte maison"
    )
    assert len(easy) == 1, "l'autre chapitre reste en passe basse"

    # Same translation / invalidation inputs: no phantom stale.
    from factory.audit.invalidation import find_stale_chapters
    from factory.context.alias_index import AliasIndex

    async with session_factory() as session:
        bible = await persist.load_bible(session, "w1")
        assert bible is not None
        index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
        stale = await find_stale_chapters(
            session, "w1", bible, index,
            default_models().get("translator"), _settings().prompts_version,
        )
    assert stale == [], "invalidation de masse si le spec escaladé n'est pas reproduit"


async def test_scene_risks_trigger_targeted_second_pass(file_engine, tmp_path: Path) -> None:
    """F-9/C2.2: `scene.risk_segments` escalates the initial pass.

    The scene analysis arrives after assembly: the risk segments are
    re-translated by a **second targeted call** (`goal="reformulate"`) at high
    effort, before the QA; the initial pass stays at low effort. The
    QA repair keeps the scene risk escalation; it is driven
    here by a blocking deterministic check (the judge is advisory, D-J30).
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    async with session_factory() as session:
        seg = (await session.execute(select(Segment).order_by(Segment.id))).scalars().first()
        assert seg is not None
        seg_id = seg.id

    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        if "Analyze the scene of the source window" in user:
            return json.dumps(
                {
                    "register": "martial",
                    "speakers": [],
                    "implicits": [],
                    "references": [],
                    "risk_segments": [seg_id],
                },
                ensure_ascii=False,
            )
        if "bilingual proofreader" in system:
            # D-J30: the judge is advisory, no defect is flagged here.
            return json.dumps(
                {"issues": [], "confidence": 0.9, "notes": "ok"}, ensure_ascii=False
            )
        if "literary translator" in system and "SOURCE WINDOW" in user:
            # Deterministic blocking defect on the risk segment: the QA round
            # stays driven by the deterministic check (the judge never repairs).
            window_block = user.split("== SOURCE WINDOW")[1]
            translations = []
            for match in re.finditer(r"\[(w1\.c\d+\.p\d+)(?:\|[^\]]+)?\]\s*(.+)", window_block):
                sid, source = match.group(1), match.group(2).strip()
                if sid.endswith(".p00000"):
                    fr = "Titre."
                elif "林黛玉" in source:
                    fr = "Lin Daiyu."
                else:
                    fr = "Il vint."
                if sid == seg_id:
                    fr = fr + " 昨夜"
                translations.append({"id": sid, "target": fr})
            return json.dumps({"translations": translations}, ensure_ascii=False)
        if "Targeted repair" in system:
            seg_ids = re.findall(r"\[(w1\.c\d+\.p\d+)\]", user)
            if "SEGMENTS TO REWORD" in user:
                # The second targeted call does not fix the residue: the QA must
                # still see it and trigger the deterministic round.
                return json.dumps(
                    {
                        "translations": [
                            {
                                "id": sid,
                                "target": "Il vint. 昨夜" if sid == seg_id else "Il vint.",
                            }
                            for sid in seg_ids
                        ]
                    },
                    ensure_ascii=False,
                )
            return json.dumps(
                {"translations": [{"id": sid, "target": "Il vint."} for sid in seg_ids]},
                ensure_ascii=False,
            )
        return _handler(model, body)

    async with session_factory() as session:
        gateway = build_stub_gateway(
            session, make_transport(handler), tmp_path / "art", run_id="translate-w1"
        )
        result = await translation_pipeline.translate_chapter(
            session, "w1", 1, gateway=gateway, settings=_settings(), models=default_models()
        )
        await session.commit()
    assert result.repair_attempts >= 1

    translate_bodies = [
        b for b in bodies if any("literary translator" in m["content"] for m in b["messages"])
    ]
    repair_bodies = [
        b for b in bodies if any("Targeted repair" in m["content"] for m in b["messages"])
    ]
    reformulate_bodies = [
        b
        for b in repair_bodies
        if "SEGMENTS TO REWORD" in b["messages"][1]["content"]
    ]
    repair_round_bodies = [
        b for b in repair_bodies if "SEGMENTS TO FIX" in b["messages"][1]["content"]
    ]
    assert translate_bodies and repair_bodies
    assert all("reasoning_effort" not in b for b in translate_bodies), (
        "la passe initiale reste en effort bas (contexte déjà assemblé)"
    )
    assert len(reformulate_bodies) == 1, "un seul second appel ciblé par fenêtre"
    assert reformulate_bodies[0].get("reasoning_effort") == "high", (
        "les risques de scène escaladent le second appel ciblé"
    )
    assert any(b.get("reasoning_effort") == "high" for b in repair_round_bodies), (
        "la réparation QA conserve l'escalade des risques de scène"
    )
    # Order: second targeted call before the first judge pass.
    judge_index = next(
        i for i, b in enumerate(bodies) if "bilingual proofreader" in b["messages"][0]["content"]
    )
    assert bodies.index(reformulate_bodies[0]) < judge_index


async def test_scene_risk_second_pass_keeps_effort_at_ladder_top(
    file_engine, tmp_path: Path
) -> None:
    """F-9 (review fix): at the top of the ladder, the second targeted call
    still carries the spec's effort.

    `escalate_effort` is a no-op at the top tier: `repair_effort` is then
    `None`, but `repair_model` (the spec) recorded under key `scene_risk` and in
    provenance claims `effort:<top>`. The request must send it
    explicitly - otherwise it falls back on the role's base effort.
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    async with session_factory() as session:
        seg = (await session.execute(select(Segment).order_by(Segment.id))).scalars().first()
        assert seg is not None
        seg_id = seg.id
        # Pre-pass risk note -> hard window (1 notch)...
        session.add(
            SegmentRisk(
                segment_id=seg_id,
                note="jeu de mots intraduisible",
                chapter_index=1,
                version=1,
                auteur="prepass",
            )
        )
        await session.commit()

    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        user = body["messages"][1]["content"]
        if "Analyze the scene of the source window" in user:
            return json.dumps(
                {
                    "register": "martial",
                    "speakers": [],
                    "implicits": [],
                    "references": [],
                    "risk_segments": [seg_id],
                },
                ensure_ascii=False,
            )
        return _handler(model, body)

    # ...coupled to a short `low -> high` ladder: the escalation notch reaches
    # **the top**, where `escalate_effort` has nothing left to add.
    roles = dict(default_models().roles)
    roles["translator"] = RoleConfig(
        model="anthropic/claude-opus-4-1",
        reasoning_effort="low",
        effort_ladder=("low", "high"),
    )
    models = ModelsConfig(version=1, roles=roles)

    async with session_factory() as session:
        gateway = build_stub_gateway(
            session, make_transport(handler), tmp_path / "art",
            run_id="translate-w1", models=models,
        )
        result = await translation_pipeline.translate_chapter(
            session, "w1", 1, gateway=gateway, settings=_settings(), models=models
        )
        await session.commit()
    assert result.repair_attempts == 0

    reformulate_bodies = [
        b
        for b in bodies
        if any("Targeted repair" in m["content"] for m in b["messages"])
        and "SEGMENTS TO REWORD" in b["messages"][1]["content"]
    ]
    assert len(reformulate_bodies) == 1
    assert reformulate_bodies[0].get("reasoning_effort") == "high", (
        "le second appel ciblé porte l'effort du spec escaladé (sommet "
        "`high`), jamais l'effort de base du rôle (`low`)"
    )


# --- Targeted tests (review fixes): repair keys, persistence,                ---
# --- suspect targeting, stop after 2 rounds, reinforced judge passes.       ---


def test_repair_keys_ignore_llm_descriptions() -> None:
    """Invariant 1: the judge's free description (LLM text) does not enter the keys.

    Two series of identical defects (same IDs, categories, severities) but
    described with other words share the same call and row key.
    """
    from factory.context.alias_index import AliasIndex
    from factory.context.assembler import Continuity, Window, assemble_context
    from factory.models.bible import Bible
    from factory.models.ir import Segment as IrSegment

    seg = IrSegment(
        id="w1.c0001.p00001",
        chapter_index=1,
        index=1,
        source_text="他说话。",
        source_hash="h" * 64,
        char_count=4,
    )
    window = Window(work_id="w1", chapter_index=1, segments=(seg,))
    ctx = assemble_context(
        window=window,
        bible=Bible(work_id="w1", version=1),
        alias_index=AliasIndex([]),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/t",
        prompt_version="v1",
    )
    issues_a = [
        QaIssue(
            segment_id="s1",
            category=QaCategory.ACCURACY,
            severity=QaSeverity.MAJOR,
            description="omission de X",
        )
    ]
    issues_b = [
        QaIssue(
            segment_id="s1",
            category=QaCategory.ACCURACY,
            severity=QaSeverity.MAJOR,
            description="X absent du texte cible",
        )
    ]
    assert repair_mod.repair_key(
        ctx, ["s1"], issues_a, [], 1, "m", repair_prompt="PROMPT"
    ) == repair_mod.repair_key(ctx, ["s1"], issues_b, [], 1, "m", repair_prompt="PROMPT")
    assert repair_mod.repair_row_key(
        ctx, ["s1"], issues_a, [], 1, "m", "s1", repair_prompt="PROMPT"
    ) == repair_mod.repair_row_key(ctx, ["s1"], issues_b, [], 1, "m", "s1", repair_prompt="PROMPT")
    assert repair_mod.repair_row_key(
        ctx, ["s1"], issues_a, [], 1, "m", "s1", repair_prompt="PROMPT"
    ) != repair_mod.repair_row_key(ctx, ["s1"], issues_a, [], 1, "m", "s2", repair_prompt="PROMPT"), (
        "la clé de ligne = matériel de l'appel + segment"
    )
    assert repair_mod.repair_key(
        ctx, ["s1"], issues_a, [], 1, "m", repair_prompt="autre PROMPT"
    ) != repair_mod.repair_key(ctx, ["s1"], issues_a, [], 1, "m", repair_prompt="PROMPT"), (
        "l'empreinte de contenu du prompt change la clé (§6.1 : édition en place)"
    )


LONG_WORK = """第一章 窗前
他睁开眼睛看向窗外的景色，阳光洒在地板上。
他想起昨夜的那场大雨，心中不禁感慨万千。
林黛玉说她已经等了很久很久的时间了。
"""

SEG0 = "w1.c0001.p00000"  # `title` segment (E-4)
SEG1 = "w1.c0001.p00001"
SEG2 = "w1.c0001.p00002"
SEG3 = "w1.c0001.p00003"


def _long_work_handler(model: str, body: dict) -> str:
    """Stub: real translation (the `literary translator` branch is served
    first), CJK residue on SEG2 (**blocking** failure), judge without defect,
    repair that fixes."""
    system = body["messages"][0]["content"]
    user = body["messages"][1]["content"]
    if "literary translator" in system and "SOURCE WINDOW" in user:
        return json.dumps(
            {
                "translations": [
                    {"id": SEG0, "target": "Devant la fen\u00eatre."},
                    {"id": SEG1, "target": "Il ouvrit les yeux sur le paysage dehors."},
                    {
                        "id": SEG2,
                        # CJK residue: `cjk_residual` is blocking (B-6) and
                        # alone triggers the targeted repair.
                        "target": "Il se remémora la pluie de la veille avec émotion, à 昨夜.",
                    },
                    {"id": SEG3, "target": "Lin Daiyu dit qu'elle avait attendu très longtemps déjà."},
                ]
            },
            ensure_ascii=False,
        )
    if "Analyze the scene of the source window" in user:
        return json.dumps(
            {
                "register": "martial",
                "speakers": [],
                "implicits": [],
                "references": [],
                "risk_segments": [SEG2],
            },
            ensure_ascii=False,
        )
    if "bilingual proofreader" in system:
        return json.dumps({"issues": [], "confidence": 0.9, "notes": "ok"}, ensure_ascii=False)
    if "Targeted repair" in system:
        seg_ids = re.findall(r"\[(w1\.c\d+\.p\d+)\]", user)
        if "SEGMENTS TO REWORD" in user:
            # F-9: the second scene targeted call does not fix the defect in
            # this scenario - the QA must still see it and trigger the round.
            return json.dumps(
                {
                    "translations": [
                        {
                            "id": SEG2,
                            "target": "Il se remémora la pluie de la veille avec émotion, à 昨夜.",
                        }
                    ]
                },
                ensure_ascii=False,
            )
        return json.dumps(
            {
                "translations": [
                    {"id": sid, "target": "Il se remémora la pluie de la veille avec émotion."}
                    for sid in seg_ids
                ]
            },
            ensure_ascii=False,
        )
    return _handler(model, body)


async def test_partial_repair_targets_only_suspects(file_engine, tmp_path: Path) -> None:
    """F10/F7/F6: **blocking** failure alone (script residue) -> targeted
    repair, provenance preserved. (Since gradation B-6, `omission` is a
    `warning` check and no longer repairs alone - see
    `test_warning_only_failure_flags_without_repair`.)

        - the repair message names the suspect segment, with its healthy
          neighbors in read-only (v2 frame: style, continuity, consistency);
    - the intact segments keep the translator model + attempt 1;
    - the repaired segment carries the repair model (escalated) + its attempt;
    - the row key derives from the pre-repair material (not the post-repair QA).
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    async with session_factory() as session:
        path = tmp_path / "w.txt"
        path.write_text(LONG_WORK, encoding="utf-8")
        work, rep = await pipeline.ingest_file(session, path, work_id="w1")
        assert not rep.fatal
        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="prepass-w1"
        )
        await prepass_pipeline.run_prepass(
            session, session_factory, work, gateway, _settings(), default_models(), concurrency=2
        )
        await session.commit()

    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return _long_work_handler(model, body)

    async with session_factory() as session:
        gateway = build_stub_gateway(
            session, make_transport(handler), tmp_path / "art", run_id="translate-w1"
        )
        result = await translation_pipeline.translate_chapter(
            session, "w1", 1, gateway=gateway, settings=_settings(), models=default_models()
        )
        await session.commit()
        assert result.accepted == 4
        assert result.repair_attempts == 1

        repair_bodies = [
            b
            for b in bodies
            if any("Targeted repair" in m["content"] for m in b["messages"])
            and "SEGMENTS TO FIX" in b["messages"][1]["content"]
        ]
        assert len(repair_bodies) == 1
        repair_user = repair_bodies[0]["messages"][1]["content"]
        assert SEG2 in repair_user, "le message nomme le segment suspect"
        assert "segments suspects" in repair_user, "les suspects des contrôles sont nommés"
        # v2 frame: the healthy segments enter as **neighbors** (read-only,
        # "do not modify") but are never correction targets.
        assert f"[{SEG1}] voisin" in repair_user and f"[{SEG3}] voisin" in repair_user
        assert "ne pas modifier" in repair_user
        assert f"[{SEG1}] source :" not in repair_user and f"[{SEG3}] source :" not in repair_user, (
            "réparation ciblée : les segments sains ne sont pas des cibles"
        )

        rows = {
            t.segment_id: t
            for t in (await session.execute(select(Translation))).scalars().all()
            if t.status in ("accepted", "flagged")
        }
        assert set(rows) == {SEG0, SEG1, SEG2, SEG3}
        translator_spec = default_models().get("translator").spec
        repair_spec = escalate_effort(default_models().get("translator"))[0].spec
        # Intact segments: initial row (translator model, attempt 1).
        for seg_id in (SEG1, SEG3):
            assert rows[seg_id].model == translator_spec
            assert rows[seg_id].attempt == 1
        # Repaired segment: escalated repair model, attempt of the round.
        repaired = rows[SEG2]
        assert repaired.model == repair_spec
        assert repaired.model != translator_spec
        assert repaired.attempt == 1
        # F6: the row key derives from the pre-repair QA (CJK residue failing),
        # never from the post-repair QA (where no check is missing anymore). The
        # key also carries the content fingerprint of the repair prompt
        # (section 6.1: in-place edit replays the attempt).
        work = await persist.load_work(session, "w1")
        assert work is not None
        s = _settings()
        _, _, _, repair_prompt, _ = translation_pipeline._format_prompts(
            "", "", "",
            repair_mod.load_repair_prompt(s.prompts_dir, s.prompts_version),
            None,
            work.source_language,
            work.target_language,
        )
        prompt_fp = repair_mod.prompt_fingerprint(repair_prompt)
        pre_material = repair_mod._issues_digest(
            [SEG2], [], [DeterministicCheck(name="cjk_residual", passed=False)]
        )
        # F-5: the material also carries the goal (`goal:repair`) and the fingerprint of the
        # rendered scene block (the stub scene of this flow: `martial` register,
        # risk segment SEG2).
        goal_part = "goal:repair"
        scene_part = repair_mod._scene_block_fingerprint(
            SceneAnalysis(register_info="martial", risk_segments=[SEG2])
        )
        neighbor_window = SimpleNamespace(
            segments=[SimpleNamespace(id=seg) for seg in (SEG0, SEG1, SEG2, SEG3)]
        )
        neighbor_part = repair_mod._neighbor_fingerprint(
            neighbor_window,
            [SEG2],
            {seg_id: row.texte for seg_id, row in rows.items()},
        )
        expected = idempotency_key(
            "repair", repaired.context_hash, pre_material, "1", repaired.model, prompt_fp,
            f"msg:{repair_mod.ATTEMPT_MESSAGE_VERSION}", goal_part, scene_part, neighbor_part,
            SEG2,
        )
        assert repaired.idempotency_key == expected
        post_material = repair_mod._issues_digest([SEG2], [], [])
        assert repaired.idempotency_key != idempotency_key(
            "repair", repaired.context_hash, post_material, "1", repaired.model, prompt_fp,
            f"msg:{repair_mod.ATTEMPT_MESSAGE_VERSION}", goal_part, scene_part, neighbor_part,
            SEG2,
        )


def _unattributed_judge_handler(risk: list[str]):
    """Stub F-6/D-J30: judge defect **without segment** (persistent), scene with `risk` locus.

    Healthy translations (no check names a suspect): the judge is
    advisory, its non-localized defect never triggers a repair, even
    with probable loci in the scene.
    """

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        if "literary translator" in system and "SOURCE WINDOW" in user:
            window_block = user.split("== SOURCE WINDOW")[1]
            translations = []
            for match in re.finditer(r"\[(w1\.c\d+\.p\d+)(?:\|[^\]]+)?\]\s*(.+)", window_block):
                seg_id, source = match.group(1), match.group(2).strip()
                if seg_id == SEG0:
                    fr = "Chapitre : le réveil."
                elif "林黛玉" in source:
                    fr = '"Bonjour," dit Lin Daiyu.'
                else:
                    fr = "Il ouvrit les yeux."
                translations.append({"id": seg_id, "target": fr})
            return json.dumps({"translations": translations}, ensure_ascii=False)
        if "Analyze the scene of the source window" in user:
            return json.dumps(
                {
                    "register": "martial",
                    "speakers": [],
                    "implicits": [],
                    "references": [],
                    "risk_segments": risk,
                },
                ensure_ascii=False,
            )
        if "bilingual proofreader" in system:
            return json.dumps(
                {
                    "issues": [
                        {
                            "segment_id": "",
                            "category": "accuracy",
                            "severity": "major",
                            "description": "défaut global non localisé",
                        }
                    ],
                    "confidence": 0.9,
                    "notes": "",
                },
                ensure_ascii=False,
            )
        if "Targeted repair" in system:
            seg_ids = re.findall(r"\[(w1\.c\d+\.p\d+)\]", user)
            return json.dumps(
                {"translations": [{"id": sid, "target": "Il ouvrit les yeux."} for sid in seg_ids]},
                ensure_ascii=False,
            )
        return _handler(model, body)

    return handler


async def test_judge_only_unattributed_major_never_repairs(
    file_engine, tmp_path: Path
) -> None:
    """D-J30: a non-localized judge `major` never repairs, even with a locus."""
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)
    bodies: list[dict] = []
    handler = _unattributed_judge_handler([SEG1])

    def capture(model: str, body: dict) -> str:
        bodies.append(body)
        return handler(model, body)

    async with session_factory() as session:
        gateway = build_stub_gateway(
            session, make_transport(capture), tmp_path / "art", run_id="translate-w1"
        )
        result = await translation_pipeline.translate_chapter(
            session, "w1", 1, gateway=gateway, settings=_settings(), models=default_models()
        )
        await session.commit()
        assert result.repair_attempts == 0, "le juge ne declenche jamais de reparation"
        assert result.flagged == 3, "defaut persistant non localisable : fenetre flagged (B-3)"

    repair_bodies = [
        b
        for b in bodies
        if any("Targeted repair" in m["content"] for m in b["messages"])
        and "SEGMENTS TO FIX" in b["messages"][1]["content"]
    ]
    assert repair_bodies == [], "aucune reparation pilotee par le juge"


async def test_unattributed_defect_without_locus_flags_without_repair(
    file_engine, tmp_path: Path
) -> None:
    """F-6: without a probable locus, the defect degrades to `warning` - no repair."""
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)
    bodies: list[dict] = []
    handler = _unattributed_judge_handler([])

    def capture(model: str, body: dict) -> str:
        bodies.append(body)
        return handler(model, body)

    async with session_factory() as session:
        gateway = build_stub_gateway(
            session, make_transport(capture), tmp_path / "art", run_id="translate-w1"
        )
        result = await translation_pipeline.translate_chapter(
            session, "w1", 1, gateway=gateway, settings=_settings(), models=default_models()
        )
        await session.commit()
        assert result.repair_attempts == 0, "jamais la réparation de la fenêtre entière"
        assert result.flagged == 3, "défaut non localisable : la fenêtre reste flagged (B-3)"

    repair_bodies = [
        b for b in bodies if any("Targeted repair" in m["content"] for m in b["messages"])
    ]
    assert repair_bodies == [], "aucune réparation déclenchée par un défaut non localisable"


def _omission_only_handler(model: str, body: dict) -> str:
    """Stub: omission alone on SEG2 (`warning` check since gradation B-6)."""
    system = body["messages"][0]["content"]
    user = body["messages"][1]["content"]
    if "literary translator" in system and "SOURCE WINDOW" in user:
        return json.dumps(
            {
                "translations": [
                    {"id": SEG0, "target": "Le paysage."},
                    {"id": SEG1, "target": "Il ouvrit les yeux sur le paysage dehors."},
                    {"id": SEG2, "target": "Il y songea."},  # target too short: omission
                    {"id": SEG3, "target": "Lin Daiyu dit qu'elle avait attendu très longtemps déjà."},
                ]
            },
            ensure_ascii=False,
        )
    if "Targeted repair" in system and "SEGMENTS TO REWORD" in user:
        # F-9: the second targeted call does not fix the omission in this scenario.
        return json.dumps(
            {"translations": [{"id": SEG2, "target": "Il y songea."}]},
            ensure_ascii=False,
        )
    return _long_work_handler(model, body)


async def test_warning_only_failure_flags_without_repair(file_engine, tmp_path: Path) -> None:
    """B-6: a `warning` failure alone (omission) does not repair - it flags.

    The window comes out `flagged` (visible for comparison, invariant 5), no
    repair is launched: never a rewrite triggered by an uncalibrated check.
    B-3: the status is **per segment** - only the suspected segment
    (SEG2) is `flagged`, the other two are `accepted`.
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    async with session_factory() as session:
        path = tmp_path / "w.txt"
        path.write_text(LONG_WORK, encoding="utf-8")
        work, rep = await pipeline.ingest_file(session, path, work_id="w1")
        assert not rep.fatal
        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="prepass-w1"
        )
        await prepass_pipeline.run_prepass(
            session, session_factory, work, gateway, _settings(), default_models(), concurrency=2
        )
        await session.commit()

    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return _omission_only_handler(model, body)

    async with session_factory() as session:
        gateway = build_stub_gateway(
            session, make_transport(handler), tmp_path / "art", run_id="translate-w1"
        )
        result = await translation_pipeline.translate_chapter(
            session, "w1", 1, gateway=gateway, settings=_settings(), models=default_models()
        )
        await session.commit()
        assert result.repair_attempts == 0
        # B-3: the doubt is **localized** (SEG2 suspected by the omission) - the
        # healthy segments are published `accepted`, only SEG2 is `flagged`.
        assert result.accepted == 3
        assert result.flagged == 1
        repair_bodies = [
            b
            for b in bodies
            if any("Targeted repair" in m["content"] for m in b["messages"])
            and "SEGMENTS TO FIX" in b["messages"][1]["content"]
        ]
        assert repair_bodies == [], "aucune réparation déclenchée par un contrôle warning"


def _sticky_blocking_handler(model: str, body: dict) -> str:
    """Stub: blocking CJK residue on SEG1, repair that never fixes.

    The judge flags nothing (advisory, D-J30): only the deterministic loop
    runs, up to the round cap.
    """
    system = body["messages"][0]["content"]
    user = body["messages"][1]["content"]
    if "literary translator" in system and "SOURCE WINDOW" in user:
        window_block = user.split("== SOURCE WINDOW")[1]
        translations = []
        for match in re.finditer(r"\[(w1\.c\d+\.p\d+)(?:\|[^\]]+)?\]\s*(.+)", window_block):
            seg_id, source = match.group(1), match.group(2).strip()
            if seg_id == SEG1:
                fr = '"Bonjour," dit Lin Daiyu. 昨夜'
            elif "林黛玉" in source:
                fr = '"Bonjour," dit Lin Daiyu.'
            else:
                fr = "Il ouvrit les yeux."
            translations.append({"id": seg_id, "target": fr})
        return json.dumps({"translations": translations}, ensure_ascii=False)
    if "Analyze the scene of the source window" in user:
        return json.dumps(
            {"register": "martial", "speakers": [], "implicits": [], "references": [], "risk_segments": []},
            ensure_ascii=False,
        )
    if "bilingual proofreader" in system:
        return json.dumps({"issues": [], "confidence": 0.9, "notes": "ok"}, ensure_ascii=False)
    if "Targeted repair" in system:
        seg_ids = re.findall(r"\[(w1\.c\d+\.p\d+)\]", user)
        return json.dumps(
            {
                "translations": [
                    {
                        "id": sid,
                        "target": (
                            '"Bonjour," dit Lin Daiyu. 昨夜'
                            if sid == SEG1
                            else "Il ouvrit les yeux."
                        ),
                    }
                    for sid in seg_ids
                ]
            },
            ensure_ascii=False,
        )
    return _handler(model, body)


async def test_repair_stops_after_two_rounds(file_engine, tmp_path: Path) -> None:
    """F8: "max 2 attempts" = 2 repair rounds, never a 3rd.

    A blocking deterministic check flags a persistent defect (CJK residue)
    and the repair fixes nothing: two rounds run (attempts 1 and
    2), then the window is published flagged.
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return _sticky_blocking_handler(model, body)

    async with session_factory() as session:
        gateway = build_stub_gateway(
            session, make_transport(handler), tmp_path / "art", run_id="translate-w1"
        )
        result = await translation_pipeline.translate_chapter(
            session, "w1", 1, gateway=gateway, settings=_settings(), models=default_models()
        )
        await session.commit()
        assert result.repair_attempts == 2, "exactement 2 rondes de réparation"
        # B-3: the persistent defect is **localized** (SEG1) - only SEG1 is
        # published `flagged`, SEG2 and the title (without signal) stay `accepted`.
        assert result.flagged == 1
        assert result.accepted == 2

        repair_bodies = [
            b for b in bodies if any("Targeted repair" in m["content"] for m in b["messages"])
        ]
        assert len(repair_bodies) == 2, "la 3e ronde ne s'exécute jamais"


async def test_hard_window_runs_reinforced_judge_passes(file_engine, tmp_path: Path) -> None:
    """F3: a hard window does run the reinforced mode (10 distinct passes).

    The chapter with a risk note switches to `judge_passes_reinforced` (10 distinct
    seeds); the other chapter stays at `judge_passes` (3).
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    async with session_factory() as session:
        seg = (await session.execute(select(Segment).order_by(Segment.id))).scalars().first()
        assert seg is not None
        session.add(
            SegmentRisk(
                segment_id=seg.id,
                note="jeu de mots intraduisible",
                chapter_index=1,
                version=1,
                auteur="prepass",
            )
        )
        await session.commit()

    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return _clean_handler(model, body)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(handler), tmp_path / "art", run_id="translate-w1"
        )
        await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _settings(), default_models()
        )
        await session.commit()

    judge_bodies = [
        b for b in bodies if any("bilingual proofreader" in m["content"] for m in b["messages"])
    ]
    reinforced = [
        b for b in judge_bodies if re.search(r"\(passe \d+/10\)", b["messages"][1]["content"])
    ]
    default = [
        b for b in judge_bodies if re.search(r"\(passe \d+/3\)", b["messages"][1]["content"])
    ]
    assert len(reinforced) == 10, "fenêtre dure : 10 passes de juge"
    assert len(default) == 3, "fenêtre normale : 3 passes de juge"
    assert len({b["messages"][1]["content"] for b in reinforced}) == 10, (
        "chaque passe renforcée reçoit une amorce distincte"
    )


def _clean_handler(model: str, body: dict) -> str:
    """Stub: healthy translations (no repair), judge without defect."""
    system = body["messages"][0]["content"]
    user = body["messages"][1]["content"]
    if "literary translator" in system and "SOURCE WINDOW" in user:
        window_block = user.split("== SOURCE WINDOW")[1]
        translations = []
        for match in re.finditer(r"\[(w1\.c\d+\.p\d+)(?:\|[^\]]+)?\]\s*(.+)", window_block):
            seg_id, source = match.group(1), match.group(2).strip()
            if "林黛玉" in source:
                fr = '"Bonjour," dit Lin Daiyu.'
            elif "洛阳城" in source:
                fr = 'Il vit "Luoyang (ville)".'
            else:
                fr = "Il ouvrit les yeux."
            translations.append({"id": seg_id, "target": fr})
        return json.dumps({"translations": translations}, ensure_ascii=False)
    if "Analyze the scene of the source window" in user:
        return json.dumps(
            {"register": "martial", "speakers": [], "implicits": [], "references": [], "risk_segments": []},
            ensure_ascii=False,
        )
    if "bilingual proofreader" in system:
        return json.dumps({"issues": [], "confidence": 0.9, "notes": "ok"}, ensure_ascii=False)
    return _handler(model, body)

async def test_translation_progress_and_chapter_status(file_engine, tmp_path: Path) -> None:
    """W6 fine: progress sub-steps (translation + QA) and chapter status.

    Each chapter runs its sub-steps (scene, translation, judge,
    finalization); `chapters.status` reflects the QA verdict of the window.
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    events: list[dict] = []

    async def collect(event: dict) -> None:
        events.append(event)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="translate-w1"
        )
        await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _settings(), default_models(), progress=collect
        )
        await session.commit()

        trad_events = [e for e in events if e["phase"] == "traduction"]
        qa_events = [e for e in events if e["phase"] == "qa"]
        assert trad_events, "phase « traduction » absente de la progression"
        assert qa_events, "phase « qa » absente de la progression"
        trad_messages = " ".join(str(e.get("message", "")) for e in trad_events)
        qa_messages = " ".join(str(e.get("message", "")) for e in qa_events)
        assert "scene analysis" in trad_messages
        assert "passe de traduction" in trad_messages
        assert "finalisation" in trad_messages
        assert "juge" in qa_messages
        assert "verdict " in qa_messages
        # Sub-steps and steps share the chapter scale of the work.
        structured = [e for e in events if e["phase"] in ("traduction", "qa")]
        for e in structured:
            assert e["total"] == 2
            # W6 detail: legacy preserved + overall gauge (segments) and task.
            assert e["overall"]["label"] == "translate"
            assert e["overall"]["unit"] == "segments"
            assert "task" in e
        overall = [int(e["overall"]["current"]) for e in structured]
        assert overall == sorted(overall), "jauge globale de traduction monotone"
        # End-of-chapter steps: `chapitre i` without sub-step detail.
        completions = [e for e in trad_events if " · " not in str(e.get("message", ""))]
        assert [(e["message"], e["current"]) for e in completions] == [
            ("chapitre 1", 1),
            ("chapitre 2", 2),
        ]
        # The sub-step messages carry the current chapter.
        assert all(str(e.get("message", "")).startswith("chapitre ") for e in qa_events)

        statuses = dict(
            (await session.execute(select(ChapterRow.index, ChapterRow.status))).all()
        )
        assert set(statuses) == {1, 2}
        # `chapters.status` follows the QA verdict of each window.
        for e in qa_events:
            message = str(e.get("message", ""))
            verdict = "translated" if "verdict accepted" in message else None
            verdict = "flagged" if "verdict flagged" in message else verdict
            if verdict is None:
                continue
            chapter_index = int(message.split(" ")[1])
            assert statuses[chapter_index] == verdict


async def test_qa_progress_reports_repair_rounds(file_engine, tmp_path: Path) -> None:
    """W6 fine: the repair rounds and the flagged verdict are visible in progress."""
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    events: list[dict] = []

    async def collect(event: dict) -> None:
        events.append(event)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(_sticky_blocking_handler), tmp_path / "art", run_id="translate-w1"
        )
        result = await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _settings(), default_models(), progress=collect
        )
        await session.commit()
        # B-3: the doubt is **localized** - SEG1 (chapter 1, blocking CJK residue)
        # and the chapter 2 segment suspected by `names` are the only `flagged`;
        # the two segments without signal stay `accepted`.
        assert result.total_flagged == 2
        assert result.total_accepted == 4

        qa_messages = [str(e.get("message", "")) for e in events if e["phase"] == "qa"]
        assert any("réparation ronde 1" in m for m in qa_messages)
        assert any("réparation ronde 2" in m for m in qa_messages)
        assert not any("réparation ronde 3" in m for m in qa_messages)
        assert any("verdict flagged" in m for m in qa_messages)

        statuses = dict(
            (await session.execute(select(ChapterRow.index, ChapterRow.status))).all()
        )
        assert statuses == {1: "flagged", 2: "flagged"}


# ---------------------------------------------------------------------------
# Second chance on flagged segments (gate `settings.second_chance`):
# guided re-translation attempt with the dedicated model, full re-QA,
# selection of the best candidate (never against the judge verdict) - then
# publication or status quo, with complete provenance (invariant 9).
# ---------------------------------------------------------------------------

SC_MODEL = "unsloth/qwen3.8-27b"
SC_ROLE = "second_chance_translator"


def _sc_settings() -> Settings:
    return Settings(
        second_chance=True,
        prompts_dir=REPO_ROOT / "prompts",
        artifacts_dir=REPO_ROOT / "artifacts",
    )


def _base_text(source: str) -> str:
    """Initial stub translation: bible terms respected (`names` check)."""
    if "林黛玉" in source:
        return "Lin Daiyu."
    if "洛阳城" in source:
        return "Luoyang (ville)."
    return "Il vint."


def _sc_text(source: str) -> str:
    """Second chance re-translation: same content, `Sc` marker."""
    return "Sc " + _base_text(source)


def _second_chance_handler(*, judge_flags_sc: bool):
    """Handler with second chance: the judge flags (low confidence) the
    initial translations and - except `judge_flags_sc` - validates the
    re-translations of the dedicated model (`Sc` marker in the text)."""

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        # Second chance attempt: same targeted repair prompt, dedicated
        # (model) role - targeting by the segment IDs of the message.
        if model == SC_MODEL and "Targeted repair" in system:
            pairs = re.findall(r"\[(w1\.c\d+\.p\d+)\] source : (.+)", user)
            return json.dumps(
                {
                    "translations": [
                        {
                            "id": sid,
                            "target": (
                                "Sc Titre."  # `title` segment (E-4): distinct text
                                if sid.endswith(".p00000")
                                else _sc_text(src)
                            ),
                        }
                        for sid, src in pairs
                    ]
                },
                ensure_ascii=False,
            )
        # Initial translation: dispatched here - the translation prompt cites
        # "style guide" (stable prefix) and `_handler` would answer with the
        # style guide JSON.
        if "literary translator" in system:
            window_block = user.split("== SOURCE WINDOW")[1]
            translations = [
                {
                    "id": m.group(1),
                    "target": (
                        "Titre."  # `title` segment (E-4): distinct text (otherwise `check_loops`)
                        if m.group(1).endswith(".p00000")
                        else _base_text(m.group(2).strip())
                    ),
                }
                for m in re.finditer(r"\[(w1\.c\d+\.p\d+)(?:\|[^\]]+)?\]\s*(.+)", window_block)
            ]
            return json.dumps({"translations": translations}, ensure_ascii=False)
        if "bilingual proofreader" in system:
            flagged = judge_flags_sc or "Sc " not in user
            confidence = 0.35 if flagged else 0.95
            return json.dumps(
                {"issues": [], "confidence": confidence, "notes": "ok"}, ensure_ascii=False
            )
        return _handler(model, body)

    return handler


async def test_second_chance_rescues_flagged_window(file_engine, tmp_path: Path) -> None:
    """Flagged window -> second chance -> `accepted` published with `attempt=2` and the
    dedicated model; counters and provenance (`llm_calls` dedicated role, `translations`
    rows) in support."""
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session,
            make_transport(_second_chance_handler(judge_flags_sc=False)),
            tmp_path / "art",
            run_id="translate-w1",
        )
        result = await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _sc_settings(), default_models()
        )
        await session.commit()

        # The second chance candidate (accepted) wins over the initial
        # candidate (flagged): published, counted.
        assert result.total_accepted == result.total_segments == 6
        assert result.total_flagged == 0
        assert result.total_second_chance == 6
        assert result.total_second_chance_attempts == 2  # one attempt per window (2 chapters)
        assert result.total_repairs == 0

        rows = (await session.execute(select(Translation))).scalars().all()
        final = [t for t in rows if t.status in ("accepted", "flagged")]
        assert len(final) == 6
        for t in final:
            assert t.model == SC_MODEL, "ligne publiée = spec du modèle de seconde chance"
            assert t.attempt == 2, "tentative = max + 1 (lignes précédentes conservées)"
            assert t.status == "accepted"
            assert t.idempotency_key

        # Provenance: each second chance call is logged under the
        # dedicated role (invariant 9).
        calls = (
            (await session.execute(select(LlmCall).where(LlmCall.role == SC_ROLE))).scalars().all()
        )
        assert len(calls) == 2, "une tentative de seconde chance par fenêtre"
        assert all(c.model == SC_MODEL and c.idempotency_key for c in calls)


async def test_second_chance_keeps_initial_candidate_when_still_flagged(
    file_engine, tmp_path: Path
) -> None:
    """Second chance without improvement: the initial candidate is kept and the
    flag is published as before - the discarded attempt stays readable (bounding to
    a single attempt, provenance kept)."""
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session,
            make_transport(_second_chance_handler(judge_flags_sc=True)),
            tmp_path / "art",
            run_id="translate-w1",
        )
        result = await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _sc_settings(), default_models()
        )
        await session.commit()

        # Still flagged on both sides, equal scores -> status quo (never
        # against the judge verdict, never a replay of the initial candidate).
        assert result.total_flagged == result.total_segments == 6
        assert result.total_second_chance == 0
        assert result.total_second_chance_attempts == 2  # bounding: one attempt per window

        rows = (await session.execute(select(Translation))).scalars().all()
        final = [t for t in rows if t.status in ("accepted", "flagged")]
        assert len(final) == 6
        for t in final:
            assert t.model == "anthropic/claude-opus-4-1", "candidat initial conservé"
            assert t.attempt == 1
            assert t.status == "flagged"
        # The discarded attempt is kept, never published (invariant 9).
        discarded = [t for t in rows if t.model == SC_MODEL]
        assert len(discarded) == 6
        assert all(t.status == "superseded" and t.attempt == 2 for t in discarded)

        # Bounding: a single second chance attempt per window (2 chapters).
        calls = (
            (await session.execute(select(LlmCall).where(LlmCall.role == SC_ROLE))).scalars().all()
        )
        assert len(calls) == 2

        # The re-QA of the discarded attempt is attached to its row (provenance).
        qa_on_discarded = (
            (
                await session.execute(
                    select(QaResult)
                    .join(Translation, QaResult.translation_id == Translation.id)
                    .where(Translation.model == SC_MODEL, QaResult.kind == "judge")
                )
            )
            .scalars()
            .all()
        )
        assert qa_on_discarded


async def test_second_chance_gate_off_is_a_noop(file_engine, tmp_path: Path) -> None:
    """Gate closed (default): unchanged behavior - no attempt, no
    counter, no row under the dedicated model."""
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session,
            make_transport(_second_chance_handler(judge_flags_sc=False)),
            tmp_path / "art",
            run_id="translate-w1",
        )
        result = await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _settings(), default_models()
        )
        await session.commit()

        assert result.total_flagged == result.total_segments == 6
        assert result.total_second_chance == 0
        assert result.total_second_chance_attempts == 0

        rows = (await session.execute(select(Translation))).scalars().all()
        assert [t for t in rows if t.model == SC_MODEL] == []
        calls = (
            (await session.execute(select(LlmCall).where(LlmCall.role == SC_ROLE))).scalars().all()
        )
        assert calls == []


# ---------------------------------------------------------------------------
# Anti-overwrite guard of the deferred phase: a segment is eligible again only
# if its row published by the translation pass is still its current
# `flagged` row, without a pending draft - a human edition always wins.
# ---------------------------------------------------------------------------


async def _sc_guard_run(
    session_factory, tmp_path: Path, interject, handler=None
) -> translation_pipeline.ChapterResult:
    """(1) translation pass of a chapter (gate open) collecting the second chance
    candidate, (2) `interject(session_factory, candidate)` before the phase
    (simulated human edition), (3) direct execution of the deferred phase."""
    settings = _sc_settings()
    models = default_models()
    queue: list = []
    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        bible = await persist.load_bible(session, work.id)
        assert bible is not None
        alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
        prompt_version = settings.prompts_version
        scene_prompt, translate_prompt, judge_prompt, repair_prompt, judge_confirm_prompt = (
            translation_pipeline._format_prompts(
                scene_mod.load_scene_prompt(settings.prompts_dir, prompt_version),
                translator_mod.load_translate_prompt(settings.prompts_dir, prompt_version),
                judge_mod.load_judge_prompt(settings.prompts_dir, prompt_version),
                repair_mod.load_repair_prompt(settings.prompts_dir, prompt_version),
                judge_mod.load_judge_confirm_prompt(settings.prompts_dir, prompt_version),
                work.source_language,
                work.target_language,
            )
        )
        gateway = build_stub_gateway(
            session,
            make_transport(handler or _second_chance_handler(judge_flags_sc=False)),
            tmp_path / "art", run_id="translate-w1",
        )
        chapter = min(work.chapters, key=lambda c: c.index)
        result = await translation_pipeline._translate_chapter(
            session, work, bible, alias_index, chapter,
            gateway=gateway, settings=settings, prompt_version=prompt_version,
            analyst_model=models.get("analyst").spec,
            analyst_model_plain=without_thinking(models.get("analyst")).spec,
            translator_cfg=models.get("translator"),
            judge_model=models.get("judge").spec,
            scene_prompt=scene_prompt, translate_prompt=translate_prompt,
            judge_prompt=judge_prompt, judge_confirm_prompt=judge_confirm_prompt,
            repair_prompt=repair_prompt,
            second_chance_cfg=translation_pipeline._second_chance_cfg(models, settings),
            sc_queue=queue,
            session_factory=session_factory,
        )
        await session.commit()

    assert len(queue) == 1, "la fenêtre flaggée doit être en file pour la seconde chance"
    candidate = queue[0]
    assert candidate.sc_targets
    await interject(session_factory, candidate)

    await translation_pipeline._run_second_chance_phase(
        queue,
        session_factory=session_factory,
        work=work,
        bible=bible,
        alias_index=alias_index,
        gateway=gateway,
        settings=settings,
        judge_model=models.get("judge").spec,
        judge_prompt=judge_prompt,
        judge_confirm_prompt=judge_confirm_prompt,
        repair_prompt=repair_prompt,
        prompt_version=prompt_version,
    )
    return result


async def _previous_final_row(session_factory, segment_id: str):
    async with session_factory() as session:
        previous = (
            (
                await session.execute(
                    select(Translation)
                    .where(
                        Translation.segment_id == segment_id,
                        Translation.status.in_(("accepted", "flagged")),
                    )
                    .order_by(Translation.attempt.desc(), Translation.id.desc())
                )
            )
            .scalars()
            .first()
        )
        assert previous is not None
        return previous


async def _human_edit(session_factory, candidate) -> str:
    """Direct human edition (`review.edit_segment`): the `human` row
    supersedes the published row and becomes the current `accepted` row."""
    return await _apply_human_edit(session_factory, candidate.sc_targets[0])


async def _apply_human_edit(session_factory, seg_id: str) -> str:
    previous = await _previous_final_row(session_factory, seg_id)
    async with session_factory() as session:
        await persist.supersede_open_translations(session, seg_id)
        attempt = await persist.next_attempt(session, [seg_id])
        session.add(
            Translation(
                segment_id=seg_id,
                attempt=attempt,
                texte="Retouche humaine.",
                context_hash=previous.context_hash,
                idempotency_key=f"human:{seg_id}:{attempt}",
                model="human",
                prompt_version=previous.prompt_version,
                bible_version=previous.bible_version,
                status="accepted",
            )
        )
        await session.commit()
    return seg_id


async def _human_draft(session_factory, candidate) -> str:
    """Pending human proposal (`review.edit_segment`, `evaluate=true`):
    a `draft` row is added but the published row stays current."""
    seg_id = candidate.sc_targets[0]
    previous = await _previous_final_row(session_factory, seg_id)
    async with session_factory() as session:
        attempt = await persist.next_attempt(session, [seg_id])
        session.add(
            Translation(
                segment_id=seg_id,
                attempt=attempt,
                texte="Proposition humaine.",
                context_hash=previous.context_hash,
                idempotency_key=f"human:{seg_id}:{attempt}",
                model="human",
                prompt_version=previous.prompt_version,
                bible_version=previous.bible_version,
                status="draft",
            )
        )
        await session.commit()
    return seg_id


async def test_second_chance_guard_respects_human_edit(file_engine, tmp_path: Path) -> None:
    """Guard: a human edit makes the segment ineligible - no second chance
    row for it, the human row survives; the intact segments are
    processed normally (one attempt per window)."""
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    touched_ids: list[str] = []
    captured: list = []

    async def interject(session_factory_, candidate) -> None:
        captured.append(candidate)
        touched_ids.append(await _human_edit(session_factory_, candidate))

    result = await _sc_guard_run(session_factory, tmp_path, interject)
    seg_touched = touched_ids[0]
    seg_free = [s for s in captured[0].sc_targets if s != seg_touched]
    assert seg_free, "au moins un segment intact dans la fenêtre"
    seg_free = seg_free[0]
    assert result.second_chance_attempts == 1
    assert result.second_chance_used == 2

    async with session_factory() as session:
        rows = (await session.execute(select(Translation))).scalars().all()

        # The human-edited segment: never re-translated, never rewritten.
        assert [t for t in rows if t.segment_id == seg_touched and t.model == SC_MODEL] == []
        touched_rows = [t for t in rows if t.segment_id == seg_touched]
        human_rows = [t for t in touched_rows if t.model == "human"]
        assert len(human_rows) == 1
        assert human_rows[0].status == "accepted", "la retouche humaine survit"
        latest = max(touched_rows, key=lambda t: (t.attempt, t.id))
        assert latest.id == human_rows[0].id, "la ligne humaine reste la ligne courante"

        # The intact segment is indeed handled by the second chance.
        sc_rows = [t for t in rows if t.segment_id == seg_free and t.model == SC_MODEL]
        assert len(sc_rows) == 1
        assert sc_rows[0].status == "accepted"
        assert sc_rows[0].attempt == 2


async def test_second_chance_guard_respects_pending_draft(file_engine, tmp_path: Path) -> None:
    """Guard: a pending human draft makes the segment ineligible - neither
    re-translation nor rewrite; the proposal and the published row stay
    intact, the intact segments are processed normally."""
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    touched_ids: list[str] = []
    captured: list = []

    async def interject(session_factory_, candidate) -> None:
        captured.append(candidate)
        touched_ids.append(await _human_draft(session_factory_, candidate))

    result = await _sc_guard_run(session_factory, tmp_path, interject)
    seg_touched = touched_ids[0]
    seg_free = [s for s in captured[0].sc_targets if s != seg_touched]
    assert seg_free, "au moins un segment intact dans la fenêtre"
    seg_free = seg_free[0]
    assert result.second_chance_attempts == 1
    assert result.second_chance_used == 2

    async with session_factory() as session:
        rows = (await session.execute(select(Translation))).scalars().all()

        # The segment with a pending proposal: never re-translated, never rewritten.
        assert [t for t in rows if t.segment_id == seg_touched and t.model == SC_MODEL] == []
        touched_rows = [t for t in rows if t.segment_id == seg_touched]
        draft_rows = [t for t in touched_rows if t.status == "draft"]
        assert len(draft_rows) == 1, "la proposition humaine en attente survit"
        assert [
            t for t in touched_rows if t.status == "flagged"
        ], "la ligne publiée flaggée n'est pas réécrite par la phase"

        # The intact segment is indeed handled by the second chance.
        sc_rows = [t for t in rows if t.segment_id == seg_free and t.model == SC_MODEL]
        assert len(sc_rows) == 1
        assert sc_rows[0].status == "accepted"
        assert sc_rows[0].attempt == 2


async def test_second_chance_calls_are_batched_at_end_of_run(file_engine, tmp_path: Path) -> None:
    """The second chance calls are grouped at the end of the run: no call
    of the dedicated role is logged before the last translation call of the run."""
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session,
            make_transport(_second_chance_handler(judge_flags_sc=True)),
            tmp_path / "art",
            run_id="translate-w1",
        )
        result = await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _sc_settings(), default_models()
        )
        await session.commit()

        assert result.total_second_chance_attempts == 2  # one attempt per window (2 chapters)
        calls = (
            (
                await session.execute(select(LlmCall).where(LlmCall.run_id == "translate-w1"))
            )
            .scalars()
            .all()
        )
        translate_ids = sorted(c.id for c in calls if c.role == "translator")
        sc_ids = sorted(c.id for c in calls if c.role == SC_ROLE)
        assert translate_ids, "appels de traduction attendus"
        assert len(sc_ids) == 2, "une tentative de seconde chance par fenêtre"
        assert min(sc_ids) > max(translate_ids), (
            "les appels de seconde chance sont groupés en fin de run, "
            "jamais intercalés avec les appels de traduction"
        )


# ---------------------------------------------------------------------------
# Deferred phase fixes: visibility of published rows, guard by
# pinned ID, re-check at write time, resume of an interrupted run, and
# a single QA pair per published row.
# ---------------------------------------------------------------------------


async def test_translate_chapter_second_chance_sees_committed_rows(
    file_engine, tmp_path: Path
) -> None:
    """Finalization is committed before the deferred phase: with
    `session_factory` (Temporal path), the guard must see the published rows
    from the phase sessions - otherwise it reads an empty state, abandons
    everything and the second_chance never runs (silently)."""
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        chapter_index = min(work.chapters, key=lambda c: c.index).index
        gateway = build_stub_gateway(
            session, make_transport(_second_chance_handler(judge_flags_sc=False)),
            tmp_path / "art", run_id="translate-w1",
        )
        result = await translation_pipeline.translate_chapter(
            session, "w1", chapter_index,
            gateway=gateway, settings=_sc_settings(), models=default_models(),
            session_factory=session_factory,
        )
        await session.commit()

    assert result.second_chance_attempts == 1
    assert result.second_chance_used == result.segment_count
    async with session_factory() as session:
        rows = (
            (await session.execute(select(Translation).where(Translation.model == SC_MODEL)))
            .scalars()
            .all()
        )
    assert rows, "la phase doit voir les lignes publiées et traiter la fenêtre"
    assert all(t.status == "accepted" for t in rows)


async def test_second_chance_guard_ignores_superseded_history(
    file_engine, tmp_path: Path
) -> None:
    """The guard identifies the current row by its **pinned ID**: a row
    superseded at a higher attempt (repair, old second chance) must
    not make it fail - otherwise the window is abandoned silently
    as soon as an attempt history exists."""
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    captured: list = []
    seeded: list[str] = []

    async def interject(session_factory_, candidate) -> None:
        captured.append(candidate)
        seg_id = candidate.sc_targets[0]
        previous = await _previous_final_row(session_factory_, seg_id)
        async with session_factory_() as session:
            session.add(
                Translation(
                    segment_id=seg_id,
                    attempt=previous.attempt + 8,
                    texte="Ancienne tentative supplantée.",
                    context_hash=previous.context_hash,
                    idempotency_key=f"stale:{seg_id}",
                    model=SC_MODEL,
                    prompt_version=previous.prompt_version,
                    bible_version=previous.bible_version,
                    status="superseded",
                )
            )
            await session.commit()
        seeded.append(seg_id)

    result = await _sc_guard_run(session_factory, tmp_path, interject)
    seg_seeded = seeded[0]
    assert result.second_chance_attempts == 1
    assert result.second_chance_used == len(captured[0].sc_targets)

    async with session_factory() as session:
        rows = (await session.execute(select(Translation))).scalars().all()
    sc_rows = [
        t for t in rows
        if t.segment_id == seg_seeded and t.model == SC_MODEL and t.status == "accepted"
    ]
    assert len(sc_rows) == 1, "l'historique supplanté ne doit pas faire échouer la garde"


async def test_second_chance_guard_rechecked_before_writes(
    file_engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guard is **re-checked at write time**: a human edition occurring
    during the re-translation call (TOCTOU window between the first
    check and the writes) excludes the segment - never against a
    human decision, never a second chance row for it."""
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    edited: list[str] = []
    captured: list = []
    original_repair = repair_mod.repair_window

    async def repair_with_human_edit(*args, **kwargs):
        failed_ids = args[4]
        if not edited and kwargs.get("key_namespace") == "second_chance" and failed_ids:
            edited.append(await _apply_human_edit(session_factory, sorted(failed_ids)[0]))
        return await original_repair(*args, **kwargs)

    monkeypatch.setattr(repair_mod, "repair_window", repair_with_human_edit)

    async def interject(session_factory_, candidate) -> None:
        captured.append(candidate)

    result = await _sc_guard_run(session_factory, tmp_path, interject)
    seg_edited = edited[0]
    seg_free = [s for s in captured[0].sc_targets if s != seg_edited][0]
    assert result.second_chance_attempts == 1
    assert result.second_chance_used == 2

    async with session_factory() as session:
        rows = (await session.execute(select(Translation))).scalars().all()
    # The segment edited during the call: never written by the phase.
    assert [t for t in rows if t.segment_id == seg_edited and t.model == SC_MODEL] == []
    human_rows = [t for t in rows if t.segment_id == seg_edited and t.model == "human"]
    assert len(human_rows) == 1 and human_rows[0].status == "accepted"
    # The intact segment is handled normally.
    sc_rows = [t for t in rows if t.segment_id == seg_free and t.model == SC_MODEL]
    assert len(sc_rows) == 1 and sc_rows[0].status == "accepted"


async def test_second_chance_recovers_candidate_after_lost_run(
    file_engine, tmp_path: Path
) -> None:
    """Resume: the queue of an interrupted run dies with it - a later
    pass skips the "already finalized" chapter but **re-collects** the
    `flagged` window without a persisted attempt (one attempt per window,
    never two)."""
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)
    settings = _sc_settings()
    models = default_models()

    # (1) translation pass: the candidate is collected in a queue... lost
    # with the interrupted run (never processed).
    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        bible = await persist.load_bible(session, work.id)
        assert bible is not None
        alias_index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
        prompt_version = settings.prompts_version
        scene_prompt, translate_prompt, judge_prompt, repair_prompt, judge_confirm_prompt = (
            translation_pipeline._format_prompts(
                scene_mod.load_scene_prompt(settings.prompts_dir, prompt_version),
                translator_mod.load_translate_prompt(settings.prompts_dir, prompt_version),
                judge_mod.load_judge_prompt(settings.prompts_dir, prompt_version),
                repair_mod.load_repair_prompt(settings.prompts_dir, prompt_version),
                judge_mod.load_judge_confirm_prompt(settings.prompts_dir, prompt_version),
                work.source_language,
                work.target_language,
            )
        )
        gateway = build_stub_gateway(
            session, make_transport(_second_chance_handler(judge_flags_sc=False)),
            tmp_path / "art", run_id="translate-w1",
        )
        chapter = min(work.chapters, key=lambda c: c.index)
        await translation_pipeline._translate_chapter(
            session, work, bible, alias_index, chapter,
            gateway=gateway, settings=settings, prompt_version=prompt_version,
            analyst_model=models.get("analyst").spec,
            analyst_model_plain=without_thinking(models.get("analyst")).spec,
            translator_cfg=models.get("translator"),
            judge_model=models.get("judge").spec,
            scene_prompt=scene_prompt, translate_prompt=translate_prompt,
            judge_prompt=judge_prompt, judge_confirm_prompt=judge_confirm_prompt,
            repair_prompt=repair_prompt,
            second_chance_cfg=translation_pipeline._second_chance_cfg(models, settings),
            sc_queue=[],  # the queue dies with the interrupted run
            session_factory=session_factory,
        )
        await session.commit()
        chapter_index = chapter.index

    # (2) resume: the chapter is skipped (already finalized) but the due window
    # is re-collected and the deferred phase runs.
    async with session_factory() as session:
        gateway = build_stub_gateway(
            session, make_transport(_second_chance_handler(judge_flags_sc=False)),
            tmp_path / "art", run_id="translate-w1-bis",
        )
        result = await translation_pipeline.translate_chapter(
            session, "w1", chapter_index,
            gateway=gateway, settings=settings, models=default_models(),
            session_factory=session_factory,
        )
        await session.commit()

    assert result.skipped, "chapitre déjà finalisé : sauté"
    assert result.second_chance_attempts == 1, "la fenêtre due est re-collectée puis traitée"
    async with session_factory() as session:
        rows = (
            (await session.execute(select(Translation).where(Translation.model == SC_MODEL)))
            .scalars()
            .all()
        )
    assert rows and all(t.status == "accepted" for t in rows)

    # (3) bounding: a second pass re-collects nothing (persisted attempt).
    async with session_factory() as session:
        gateway = build_stub_gateway(
            session, make_transport(_second_chance_handler(judge_flags_sc=False)),
            tmp_path / "art", run_id="translate-w1-ter",
        )
        again = await translation_pipeline.translate_chapter(
            session, "w1", chapter_index,
            gateway=gateway, settings=settings, models=default_models(),
            session_factory=session_factory,
        )
        await session.commit()
    assert again.skipped
    assert again.second_chance_attempts == 0


async def test_second_chance_replaces_pre_sc_qa_on_republished_row(
    file_engine, tmp_path: Path
) -> None:
    """SC publication: a row republished **identically** (window QA
    anchor, outside targets) never carries two QA pairs of the same nature -
    the post-SC pair replaces the pre-SC pair (the verdict describes the current
    text)."""
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        if model == SC_MODEL and "Targeted repair" in system:
            pairs = re.findall(r"\[(w1\.c\d+\.p\d+)\] source : (.+)", user)
            return json.dumps(
                {
                    "translations": [
                        {
                            "id": sid,
                            "target": (
                                "Sc Titre."  # `title` segment (E-4): distinct text
                                if sid.endswith(".p00000")
                                else _sc_text(src)
                            ),
                        }
                        for sid, src in pairs
                    ]
                },
                ensure_ascii=False,
            )
        if "literary translator" in system:
            window_block = user.split("== SOURCE WINDOW")[1]
            translations = [
                {
                    "id": m.group(1),
                    "target": (
                        "Titre."  # `title` segment (E-4): distinct text (otherwise `check_loops`)
                        if m.group(1).endswith(".p00000")
                        else _base_text(m.group(2).strip())
                    ),
                }
                for m in re.finditer(r"\[(w1\.c\d+\.p\d+)(?:\|[^\]]+)?\]\s*(.+)", window_block)
            ]
            return json.dumps({"translations": translations}, ensure_ascii=False)
        if "bilingual proofreader" in system:
            if "Sc " in user:
                return json.dumps(
                    {"issues": [], "confidence": 0.95, "notes": "ok"}, ensure_ascii=False
                )
            # A single `minor` defect on the **last** segment of the window:
            # targets = this segment alone, the anchor (first segment) is republished
            # identically by the selection.
            candidate_block = user.split("== CANDIDATE TRANSLATION ==")[1]
            seg_ids = re.findall(r"\[(w1\.c\d+\.p\d+)\]", candidate_block)
            return json.dumps(
                {
                    "issues": [
                        {
                            "segment_id": seg_ids[-1],
                            "category": "fluency",
                            "severity": "minor",
                            "description": "test",
                        }
                    ],
                    "confidence": 0.35,
                    "notes": "ok",
                },
                ensure_ascii=False,
            )
        return _handler(model, body)

    captured: list = []

    async def interject(session_factory_, candidate) -> None:
        captured.append(candidate)

    result = await _sc_guard_run(session_factory, tmp_path, interject, handler=handler)
    anchor = captured[0].window.segment_ids[0]
    assert anchor not in captured[0].sc_targets, "l'ancre doit être hors cibles"
    assert result.second_chance_used == 1

    async with session_factory() as session:
        rows = (await session.execute(select(Translation))).scalars().all()
        qa_rows = (await session.execute(select(QaResult))).scalars().all()

    anchor_rows = [
        t for t in rows if t.segment_id == anchor and t.status in ("accepted", "flagged")
    ]
    assert len(anchor_rows) == 1
    anchor_qa = [q for q in qa_rows if q.translation_id == anchor_rows[0].id]
    kinds = sorted(q.kind for q in anchor_qa)
    assert kinds == ["deterministic", "judge"], "une seule paire QA par ligne et par nature"
    assert all(q.verdict == "accepted" for q in anchor_qa), "le verdict décrit le texte courant"
    superseded_ids = {t.id for t in rows if t.status == "superseded"}
    assert not [q for q in qa_rows if q.translation_id in superseded_ids], (
        "une tentative supplantée par la seconde chance ne conserve pas de verdict"
    )


def _disagreement_handler(*, silent_confidence: float = 0.3):
    """Stub: inter-pass disagreement on the presence of a `major+` defect (B-6).

    Default mode: pass 1/3 flags a `major` on SEG1 (confidence 0.9),
    passes 2/3 and 3/3 are silent (confidence < threshold) -> aggregate without
    retained defect but low confidence = `flagged` verdict, `major+` dissent
    1/3 -> the reinforced re-judge (10 passes, healthy) must run **before**
    publication. Reinforced mode: all healthy (confidence 0.9) -> accepted.
    """

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        if "literary translator" in system and "SOURCE WINDOW" in user:
            window_block = user.split("== SOURCE WINDOW")[1]
            translations = []
            for match in re.finditer(r"\[(w1\.c\d+\.p\d+)(?:\|[^\]]+)?\]\s*(.+)", window_block):
                seg_id, source = match.group(1), match.group(2).strip()
                if seg_id.endswith(".p00000"):
                    # `title` segment (E-4): distinct text (otherwise `check_loops`).
                    fr = "Le paysage."
                elif "林黛玉" in source:
                    fr = '"Bonjour," dit Lin Daiyu.'
                else:
                    fr = "Il ouvrit les yeux."
                translations.append({"id": seg_id, "target": fr})
            return json.dumps({"translations": translations}, ensure_ascii=False)
        if "Analyze the scene of the source window" in user:
            return json.dumps(
                {
                    "register": "martial",
                    "speakers": [],
                    "implicits": [],
                    "references": [],
                    "risk_segments": [],
                },
                ensure_ascii=False,
            )
        if "bilingual proofreader" in system:
            m = re.search(r"\(passe (\d+)/(\d+)\)", user)
            passe, total = (int(m.group(1)), int(m.group(2))) if m else (1, 1)
            if total == 3 and passe == 1:
                return json.dumps(
                    {
                        "issues": [
                            {
                                "segment_id": SEG1,
                                "category": "accuracy",
                                "severity": "major",
                                "description": "souvent faux",
                            }
                        ],
                        "confidence": 0.9,
                        "notes": "",
                    },
                    ensure_ascii=False,
                )
            if total == 3:
                return json.dumps(
                    {"issues": [], "confidence": silent_confidence, "notes": ""}, ensure_ascii=False
                )
            return json.dumps({"issues": [], "confidence": 0.9, "notes": "ok"}, ensure_ascii=False)
        return _handler(model, body)

    return handler


def _no_disagreement_handler():
    """Stub: `flagged` verdict without disagreement - no `major+` key, low
    confidence on **all** the passes (dissent 0.0 -> no re-judge)."""

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "bilingual proofreader" in system:
            return json.dumps({"issues": [], "confidence": 0.3, "notes": ""}, ensure_ascii=False)
        return _disagreement_handler()(model, body)

    return handler


async def test_flagged_window_rejudges_on_interpass_disagreement(
    file_engine, tmp_path: Path
) -> None:
    """B-6: the `flagged` verdict is published only after a reinforced re-judge if the
    inter-pass disagreement reaches the threshold (1/3 `major+` dissent here).

    Expected sequence: 3 default passes (dissent 1/3 >= threshold) -> re-judge
    in reinforced mode (10 healthy passes) -> the window is published **accepted**,
    without repair. The self-declared confidence never triggers the re-judge.
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return _disagreement_handler()(model, body)

    async with session_factory() as session:
        gateway = build_stub_gateway(
            session, make_transport(handler), tmp_path / "art", run_id="translate-w1"
        )
        result = await translation_pipeline.translate_chapter(
            session, "w1", 1, gateway=gateway, settings=_settings(), models=default_models()
        )
        await session.commit()
        assert result.repair_attempts == 0
        assert result.accepted == 3, "le re-juge renforcé tranche : fenêtre saine"

    judge_bodies = [
        b for b in bodies if any("bilingual proofreader" in m["content"] for m in b["messages"])
    ]
    default_passes = [b for b in judge_bodies if re.search(r"\(passe \d+/3\)", b["messages"][1]["content"])]
    reinforced = [b for b in judge_bodies if re.search(r"\(passe \d+/10\)", b["messages"][1]["content"])]
    assert len(default_passes) == 3, "le premier jugement reste à 3 passes"
    assert len(reinforced) == 10, "le re-juge renforcé s'exécute avant publication"
    repair_bodies = [
        b for b in bodies if any("Targeted repair" in m["content"] for m in b["messages"])
    ]
    assert repair_bodies == [], "aucune réparation : le juge a tranché sain"

    async with session_factory() as session:
        qa_rows = (await session.execute(select(QaResult))).scalars().all()
    assert qa_rows, "QA persistée"
    assert all(
        q.threshold_set is not None
        and re.fullmatch(r"ts-\d{4}-\d{2}-\d{2}-[0-9a-f]{12}", q.threshold_set)
        for q in qa_rows
    ), "chaque ligne QA porte l'estampille du jeu de seuils (migration 0022)"


async def test_flagged_window_without_disagreement_does_not_rejudge(
    file_engine, tmp_path: Path
) -> None:
    """B-6: without inter-pass disagreement (no `major+` key), no re-judge -
    the `flagged` verdict (confidence below the threshold) is published with its 3 passes.
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    bodies: list[dict] = []

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return _no_disagreement_handler()(model, body)

    async with session_factory() as session:
        gateway = build_stub_gateway(
            session, make_transport(handler), tmp_path / "art", run_id="translate-w1"
        )
        result = await translation_pipeline.translate_chapter(
            session, "w1", 1, gateway=gateway, settings=_settings(), models=default_models()
        )
        await session.commit()
        assert result.flagged == 3, "verdict défavorable sans signal localisable : fenêtre entière"

    judge_bodies = [
        b for b in bodies if any("bilingual proofreader" in m["content"] for m in b["messages"])
    ]
    assert len(judge_bodies) == 3, "aucun re-juge sans désaccord"
    assert not any(re.search(r"\(passe \d+/10\)", b["messages"][1]["content"]) for b in judge_bodies)


def _sc_disagreement_handler():
    """Stub: initial translations flagged without defect (low confidence, no
    disagreement); the second chance re-QA (3 passes) is **in disagreement**:
    pass 1/3 flags a `major`, passes 2/3 silent (low confidence) ->
    `flagged` verdict in `major+` disagreement (1/3); the reinforced re-judge
    (10 healthy passes) settles `accepted`."""

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        if "literary translator" in system:
            window_block = user.split("== SOURCE WINDOW")[1]
            translations = [
                {
                    "id": m.group(1),
                    "target": (
                        "Titre."  # `title` segment (E-4): distinct text (otherwise `check_loops`)
                        if m.group(1).endswith(".p00000")
                        else _base_text(m.group(2).strip())
                    ),
                }
                for m in re.finditer(r"\[(w1\.c\d+\.p\d+)(?:\|[^\]]+)?\]\s*(.+)", window_block)
            ]
            return json.dumps({"translations": translations}, ensure_ascii=False)
        if model == SC_MODEL and "Targeted repair" in system:
            pairs = re.findall(r"\[(w1\.c\d+\.p\d+)\] source : (.+)", user)
            return json.dumps(
                {
                    "translations": [
                        {
                            "id": sid,
                            "target": (
                                "Sc Titre."  # `title` segment (E-4): distinct text
                                if sid.endswith(".p00000")
                                else _sc_text(src)
                            ),
                        }
                        for sid, src in pairs
                    ]
                },
                ensure_ascii=False,
            )
        if "bilingual proofreader" in system:
            m = re.search(r"\(passe (\d+)/(\d+)\)", user)
            passe, total = (int(m.group(1)), int(m.group(2))) if m else (1, 1)
            if "Sc " not in user:
                return json.dumps(
                    {"issues": [], "confidence": 0.3, "notes": ""}, ensure_ascii=False
                )
            if total == 3 and passe == 1:
                seg = re.search(r"\[(w1\.c\d+\.p\d+)", user)
                return json.dumps(
                    {
                        "issues": [
                            {
                                "segment_id": seg.group(1),
                                "category": "accuracy",
                                "severity": "major",
                                "description": "souvent faux",
                            }
                        ],
                        "confidence": 0.9,
                        "notes": "",
                    },
                    ensure_ascii=False,
                )
            if total == 3:
                return json.dumps(
                    {"issues": [], "confidence": 0.3, "notes": ""}, ensure_ascii=False
                )
            return json.dumps({"issues": [], "confidence": 0.9, "notes": "ok"}, ensure_ascii=False)
        return _handler(model, body)

    return handler


async def test_second_chance_rejudges_on_interpass_disagreement(
    file_engine, tmp_path: Path
) -> None:
    """B-6: the re-judge gate also applies to the second chance - a `flagged`
    verdict (thus compared, sometimes published) is not left to a judgment in
    inter-pass disagreement. Sequence: second chance re-QA at 3 passes in
    disagreement (1/3) -> reinforced re-judge (10 healthy passes) -> candidate published
    `accepted`. A single switch per window, never a loop."""
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    bodies: list[dict] = []
    inner = _sc_disagreement_handler()

    def handler(model: str, body: dict) -> str:
        bodies.append(body)
        return inner(model, body)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(handler), tmp_path / "art", run_id="translate-w1"
        )
        result = await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _sc_settings(), default_models()
        )
        await session.commit()
        assert result.total_second_chance == 6, "candidat de seconde chance publié après re-juge"
        assert result.total_flagged == 0, "fenêtre saine après re-juge renforcé"
        assert result.total_second_chance_attempts == 2, "une tentative par fenêtre (2 chapitres)"

    rows = (await session.execute(select(Translation))).scalars().all()
    final = [t for t in rows if t.status in ("accepted", "flagged")]
    assert len(final) == 6
    for t in final:
        assert t.model == SC_MODEL and t.status == "accepted"

    judge_bodies = [
        b for b in bodies if any("bilingual proofreader" in m["content"] for m in b["messages"])
    ]
    sc_default = [
        b
        for b in judge_bodies
        if "Sc " in b["messages"][1]["content"]
        and re.search(r"\(passe \d+/3\)", b["messages"][1]["content"])
    ]
    sc_reinforced = [
        b
        for b in judge_bodies
        if "Sc " in b["messages"][1]["content"]
        and re.search(r"\(passe \d+/10\)", b["messages"][1]["content"])
    ]
    assert len(sc_default) == 6, "re-QA de seconde chance : 3 passes par fenêtre"
    assert len(sc_reinforced) == 20, "re-juge renforcé : 10 passes par fenêtre, une seule bascule"
    initial_reinforced = [
        b
        for b in judge_bodies
        if "Sc " not in b["messages"][1]["content"]
        and re.search(r"\(passe \d+/10\)", b["messages"][1]["content"])
    ]
    assert initial_reinforced == [], "phase initiale sans clé major+ : jamais de re-juge"


async def test_f7_subwindows_cover_long_chapter(file_engine, tmp_path: Path) -> None:
    """F-7: a long chapter is translated by sub-windows (`context_hash` per
    sub-window) - it does not fail entirely, and the resume is free."""
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    long_work = "第一章 醒来\n" + "\n".join(f"他睁开眼睛{i}。" for i in range(10)) + "\n"
    async with session_factory() as session:
        path = tmp_path / "long.txt"
        path.write_text(long_work, encoding="utf-8")
        work, rep = await pipeline.ingest_file(session, path, work_id="w1")
        assert not rep.fatal
        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="prepass-w1"
        )
        await prepass_pipeline.run_prepass(
            session, session_factory, work, gateway, _settings(), default_models(), concurrency=2
        )
        await session.commit()

    # Tiny output cap -> each segment in its own sub-window.
    roles = dict(default_models().roles)
    roles["translator"] = RoleConfig(model="anthropic/claude-opus-4-1", max_token=100)
    models = ModelsConfig(version=1, roles=roles)

    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(_handler), tmp_path / "art", run_id="translate-w1"
        )
        result = await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _settings(), models
        )
        await session.commit()
        assert result.total_segments == 11
        assert result.total_accepted + result.total_flagged == 11
        rows = (
            (
                await session.execute(
                    select(Translation).where(Translation.status.in_(("accepted", "flagged")))
                )
            )
            .scalars()
            .all()
        )
        assert len(rows) == 11
        # context_hash per sub-window: several windows for a single chapter.
        assert len({r.context_hash for r in rows}) >= 2

    # Resume: each finalized sub-window is skipped - zero LLM call.
    async with session_factory() as session:
        work = await persist.load_work(session, "w1")
        assert work is not None
        gateway = build_stub_gateway(
            session, make_transport(never_called()), tmp_path / "art", run_id="translate-w2"
        )
        again = await translation_pipeline.run_translation(
            session, session_factory, work, gateway, _settings(), models
        )
        assert len(again.chapters) == 1
        assert again.chapters[0].skipped is True
