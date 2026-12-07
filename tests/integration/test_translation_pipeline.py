"""Intégration : pipeline de traduction complet (M2).

Ingestion → pré-passe (bible) → traduction (contexte → scène → traduction → QA →
réparation) sur un corpus miniature avec LLM stub. Critère M2 : traductions
persistées, QA enregistrée, idempotence (re-run sans doublon). Base SQLite fichier
(le map parallèle du pré-passe ouvre une session par chapitre).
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
    # --- Analyse de scène (M2) : détectée sur le message utilisateur — le prompt
    # système partage « guide de style » avec le prompt de pré-passe. ---
    if "Analyse la scène de la fenêtre source" in user:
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
    # --- Pré-passe (M1) ---
    if "extracteur" in system:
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
    # --- Traduction (M2) ---
    if "correcteur bilingue" in system:
        return json.dumps({"issues": [], "confidence": 0.9, "notes": "ok"}, ensure_ascii=False)
    if "guide de style" in system and "traducteur littéraire" not in system:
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
    if "Réparation ciblée" in system:
        seg_ids = re.findall(r"\[(w1\.c\d+\.p\d+)\]", user)
        return json.dumps(
            {"translations": [{"id": sid, "target": f"Lin Daiyu {sid}"} for sid in seg_ids]},
            ensure_ascii=False,
        )
    if "traducteur littéraire" in system:
        window_block = user.split("== FENÊTRE SOURCE")[1]
        translations = []
        for match in re.finditer(r"\[(w1\.c\d+\.p\d+)(?:\|[^\]]+)?\]\s*(.+)", window_block):
            seg_id, source = match.group(1), match.group(2).strip()
            if seg_id.endswith(".p00000"):
                fr = "Titre."  # segment `title` (E-4) : texte distinct (sinon `check_loops`)
            elif "林黛玉" in source:
                fr = "Lin Daiyu."
            else:
                fr = "Il vint."
            translations.append({"id": seg_id, "target": fr})
        return json.dumps({"translations": translations}, ensure_ascii=False)
    if "résumé de synthèse" in system:
        return json.dumps({"summary": "Résumé de synthèse."}, ensure_ascii=False)
    if "nommeur" in system:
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
    # `second_chance=False` **explicite** : le gate doit être fermé pour les tests
    # de base même si `FACTORY_SECOND_CHANCE=1` traîne dans `.env` (les tests de
    # seconde chance arment le gate via `_sc_settings()`).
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
        assert result.total_segments == 6  # 3 segments par chapitre (2 corps + titre E-4)
        assert result.total_accepted + result.total_flagged == result.total_segments
        # A-8 (D-Q9) : œuvre à arc unique — la passe de couture est inutile,
        # son saut est porté par le bilan du job, jamais silencieux ; les
        # langues zh-s → fr sont des profils enregistrés (aucun repli).
        assert result.seam_skipped is True
        assert result.profile_fallbacks == {}

        # Les traductions sont persistées avec le terme de bible respecté.
        translations = (await session.execute(select(Translation))).scalars().all()
        final = [t for t in translations if t.status in ("accepted", "flagged")]
        assert len(final) == 6
        for t in final:
            assert t.context_hash
            assert t.idempotency_key
        # Le segment contenant 林黛玉 doit contenir "Lin Daiyu" (contrôle names).
        daiyu_final = [t for t in final if "林黛玉" in (await session.get(Segment, t.segment_id)).source_text]
        assert daiyu_final
        assert all("Lin Daiyu" in t.texte for t in daiyu_final)

        # Les résultats QA sont enregistrés (déterministe + juge).
        qa = (await session.execute(select(QaResult))).scalars().all()
        kinds = {q.kind for q in qa}
        assert "deterministic" in kinds
        assert "judge" in kinds


async def test_judge_truncation_is_non_blocking_and_marks_unavailable(
    file_engine, tmp_path: Path
) -> None:
    """Troncature du juge : le run continue, la traduction est persistée, la QA
    juge est marquée indisponible avec `score=None` (jamais un `1.0` fabriqué)."""
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    def truncating_judge(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "correcteur bilingue" in system:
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

        # Le run n'a pas échoué : toutes les fenêtres sont publiées.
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
    """Passe vide (0.0, aucune issue) : indisponible borné, jamais un score 1.0.

    Le run continue, les segments sont publiés sur les seuls contrôles
    déterministes, et la QA juge porte `unavailable="empty"` avec `score=None`.
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    def empty_judge(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "correcteur bilingue" in system:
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
    """Re-juge : la scene est validee avant les appels de juge.

    Sur SQLite, garder ouverte la transaction de `analyze_scene` pendant que
    les passes du juge ecrivent leur `llm_calls` dans une session separee
    bloque l'ecriture jusqu'au `database is locked`. Le prompt de scene est
    modifie ici pour forcer un appel reel (et non un rejeu du cache).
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
    """Re-traduction ciblee : la scene est validee avant l'appel de reparation.

    Le journal `llm_calls` de `analyze_scene` est flushe. Tant qu'il n'est pas
    commite, la session `_one_group` tient le verrou d'ecriture SQLite pendant
    l'appel LLM de `repair_window`. Une seconde session (delai court) met a
    jour `jobs` au demarrage de la reparation : elle doit passer, et le journal
    de scene doit deja etre visible.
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
    """`llm_phase_concurrency=0` traverse tel quel et les chapitres adjacents
    restent dans des vagues distinctes (jamais deux chapitres consecutifs)."""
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
    """Le but de re-traduction suit les defauts connus, sans changement de valeur.

    Avec des defauts d'audit, l'appel et la cle de ligne portent `repair` ;
    sans defaut fourni, ils portent `reformulate` (comportement historique).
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
    """Reparation ciblee : les QA de l'ancienne publication de fenetre
    disparaissent, la nouvelle paire est ancree sur la ligne finale courante.

    Constat w007 : l'ancre de fenetre (premier segment, hors cibles) gardait la
    QA de l'ancienne tentative ; les segments non re-traduits continuaient de la
    resoudre et le rapport agregeait un verdict perime.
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
    """Un echec du juge ne supprime pas les paires QA precedentes.

    Le remplacement des paires du chapitre est une seule transaction, apres
    les appels de juge : aucun etat intermediaire sans paire n'est visible.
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
    """Un re-juge réussi remplace la marque `unavailable` par un verdict propre.

    L'indisponibilité est une donnée de la dernière évaluation, pas un état
    définitif : le re-juge remplace la paire QA (jamais deux verdicts coexistants).
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    def truncating_judge(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "correcteur bilingue" in system:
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
    """Reprise CLI : un segment `stale` deja marque est re-traduit, jamais servi.

    Meme regle que Temporal (`_is_finalized`) : une ligne `stale` n'est pas
    finale, donc la fenetre n'est pas finalisee et le point fixe reprend le
    chapitre. L'historique stale reste consultable (append-only, invariant 9)
    et une nouvelle ligne finale courante est publiee.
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
    # Le contexte n'a pas change : la meme cle d'idempotence republie la ligne
    # (aucun doublon), sans en ajouter (invariant 6).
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
    """Phase delta sans decouverte : aucun chapitre invalide."""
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
    """Simule une decouverte delta : alias nouveau puis invalidation reelle.

    L'alias est rattache a une entite connue et present dans le texte des deux
    chapitres : les fenetres changent reellement de `context_hash`, comme apres
    une decouverte delta (les entites non decidees entrent dans la ref d'alias).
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
    """Decouverte delta d'une entite presente seulement dans le chapitre 1.

    La forme `\u9192\u6765` (titre du chapitre 1) n'existe pas au chapitre 2 : seule
    la fenetre du chapitre 1 change de `context_hash`. Ce cas isole la cascade de
    continuite : re-traduire le chapitre 1 change son verbatim final, donc le
    contexte du chapitre 2, sans que le chapitre 2 soit invalide par le delta.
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
    """Le delta invalide des chapitres : une seule re-traduction, sans stale final.

    La passe initiale publie des lignes finales, puis la phase delta decouvre un
    alias et marque les fenetres `stale`. Le job re-traduit exactement ces
    chapitres une fois (memes chapitres, ordre canonique), les lignes finales ne
    sont plus `stale` et les chapitres repassent `translated` / `flagged` : les
    prerequis de l'audit (`accepted` / `flagged`) sont satisfaits.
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

    # Passe initiale (2 chapitres) + une re-traduction par chapitre invalide.
    assert calls == [1, 2, 1, 2], "une seule re-traduction par chapitre invalide"
    assert result.delta_invalidated_chapters == [1, 2]
    assert result.delta_retranslated_chapters == [1, 2]
    assert result.delta_retranslation_segments == 6
    # Les totaux portent les lignes finales, jamais le cumul des deux passes.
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
        # L'historique stale reste consultable (append-only), mais chaque
        # segment a une ligne finale courante : l'audit voit le corpus complet.
        assert finals == 6
        stale_rows = (
            await session.execute(
                select(func.count(Translation.id)).where(Translation.status == "stale")
            )
        ).scalar_one()
        assert stale_rows == 6, "la re-traduction delta publie un nouveau hash"

    # Reprise : un delta sans decouverte ne rejoue rien. Les lignes `stale`
    # d'historique ne trompent pas `_is_finalized` et aucune ligne finale n'est
    # dupliquee.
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
    """Delta sans invalidation : aucune passe supplementaire (comportement inchange)."""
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
    """Un echec de re-traduction echoue le job, jamais un succes avec du stale."""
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
    """Une invalidation partielle reste bornee : pas de cascade dans la passe.

    Le delta ne decouvre une entite que dans le chapitre 1. La re-traduction
    change le verbatim final du chapitre 1, donc le `context_hash` du chapitre 2
    (continuite) n'est plus reproductible. La passe bornee ne re-traduit pas le
    chapitre 2 : il reste `translated` / `flagged` (l'audit le voit) et une
    invalidation ulterieure le signalera. Ce test fige ce comportement assume.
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
        if "traducteur littéraire" not in body["messages"][0]["content"]:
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
    """Un run borne ne re-traduit pas les chapitres invalides hors de son perimetre.

    Le premier run finalise les deux chapitres. Le second est restreint au
    chapitre 1 ; le delta invalide les deux (alias visible partout). La passe
    bornee re-traduit le chapitre 1 (dans le run) et laisse le chapitre 2
    `stale` : il figure dans `delta_invalidated_chapters`, pas dans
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
    """Un arrêt en cours de route ne perd pas le travail déjà fait (invariant 6).

    Scénario : le chapitre 1 est finalisé, le chapitre 2 est interrompu (le
    juge du chapitre 2 est annulé). Au relancement :

    - le chapitre 1 **reste en base** et n'est **pas re-traduit** (`skipped`) ;
    - le chapitre 2 est repris, mais ses appels LLM déjà payés (analyse de
      scène, passe de traduction) sont **repris du cache idempotent** : le
      relancement ne paie que ce qui a été interrompu.
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    def kind_of(body: dict) -> str:
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        if "Réparation ciblée" in system:
            return "repair"
        if "correcteur bilingue" in system:
            return "judge"
        if "traducteur littéraire" in system:
            return "translate"
        if "Analyse la scène de la fenêtre source" in user:
            return "scene"
        return "other"

    # --- Passe 1 : interrompue sur le juge du chapitre 2 --------------------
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

    # --- Passe 2 : relance -------------------------------------------------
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
    # La scène et la traduction du chapitre 2 ont été payées ET journalisées
    # avant l'arrêt (frontières de commit de l'étape) : le relancement ne les
    # rejoue pas — il ne paie que les passes de juge interrompues et les
    # rondes de réparation, qui sont postérieures à l'arrêt.
    assert "scene" not in replayed, f"analyse de scène rejouée : {replayed}"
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
    """Œuvre multi-arcs : le run clôture sur un point fixe M4, le re-run est un no-op.

    Les arcs tournent en parallèle (invariant 8) : une couture peut être
    traduite avec la continuité retombée sur la source, et le `context_hash`
    (qui inclut la continuité verbatim) rend alors les chapitres suivants
    périmés. La stabilisation de `run_translation` reprend tout cela dans
    l'ordre de dépendance : le re-run ne re-traduit strictement rien — toute
    requête LLM lèverait `AssertionError` — et n'ajoute aucune ligne
    (invariant 6, une seule ligne finale par segment).
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    async with session_factory() as session:
        path = tmp_path / "w4.txt"
        path.write_text(WORK4, encoding="utf-8")
        work, rep = await pipeline.ingest_file(session, path, work_id="w1")
        assert not rep.fatal
        # Découpage multi-arcs forcé : ch 1-2 / ch 3-4 (frontière de couture M4).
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
        # Multi-arcs : la passe de couture (stabilisation M4) a bien tourné.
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
    """F1 : une couture n'est jamais traduite avant son predecesseur.

    Le fan-out des arcs est force dans l'ordre inverse (arc 1 avant arc 0), ce
    qui, sans exclusion, traduirait le chapitre 3 (couture) avant le chapitre 2.
    Avec la correction, le chapitre 3 n'apparait qu'apres le chapitre 2, dans la
    passe M4 ordonnee, et le point fixe final egale le run sequentiel de
    reference (memes `context_hash` par segment).
    """
    # Reference sequentielle : chapitres traduits dans l'ordre N-1 -> N.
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

    # Run parallele adversarial : groupes d'arcs executes a l'envers.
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
            if "traducteur littéraire" in system:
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
            # F2 : aucune ecriture dans l'etat partage de la passerelle.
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
    """C2.2 : note de risque persistée → passe traducteur à effort élevé.

    Le corps de requête porte `reasoning_effort: high` + `enable_thinking` pour
    la fenêtre dure seulement ; l'autre chapitre reste en passe basse. Et
    l'invalidation immédiate ne signale aucun stale (mêmes entrées des deux
    côtés — pas d'invalidation de masse).
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    async with session_factory() as session:
        seg = (await session.execute(select(Segment).order_by(Segment.id))).scalars().first()
        assert seg is not None
        # Note de risque du pré-passe persistée sur un segment du chapitre 1.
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
        b for b in bodies if any("traducteur littéraire" in m["content"] for m in b["messages"])
    ]
    assert len(translate_bodies) == 2
    hard = [b for b in translate_bodies if b.get("reasoning_effort") == "high"]
    easy = [b for b in translate_bodies if "reasoning_effort" not in b]
    assert len(hard) == 1, "la fenêtre dure passe à effort élevé"
    assert hard[0].get("thinking") is None and hard[0].get("reasoning_effort") == "high", (
        "leviers natifs du SDK (D-M21) : effort porté tel quel, pas de dialecte maison"
    )
    assert len(easy) == 1, "l'autre chapitre reste en passe basse"

    # Mêmes entrées traduction / invalidation : aucun stale fantôme.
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
    """F-9/C2.2 : `scene.risk_segments` escalade la passe initiale.

    L'analyse de scène arrive après l'assemblage : les segments à risque sont
    re-traduits par un **second appel ciblé** (`goal="reformulate"`) à effort
    élevé, avant la QA ; la passe initiale, elle, reste en effort bas. La
    réparation QA conserve l'escalade des risques de scène ; elle est pilotée
    ici par un contrôle deterministe bloquant (le juge est consultatif, D-J30).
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
        if "Analyse la scène de la fenêtre source" in user:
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
        if "correcteur bilingue" in system:
            # D-J30 : le juge est consultatif, aucun defaut n'est signale ici.
            return json.dumps(
                {"issues": [], "confidence": 0.9, "notes": "ok"}, ensure_ascii=False
            )
        if "traducteur littéraire" in system and "FENÊTRE SOURCE" in user:
            # Defaut bloquant deterministe sur le segment a risque : la ronde QA
            # reste pilotee par le deterministe (le juge ne repare jamais).
            window_block = user.split("== FENÊTRE SOURCE")[1]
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
        if "Réparation ciblée" in system:
            seg_ids = re.findall(r"\[(w1\.c\d+\.p\d+)\]", user)
            if "SEGMENTS À REFORMULER" in user:
                # Le second appel cible ne corrige pas le residu : la QA doit
                # encore le voir et declencher la ronde deterministe.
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
        b for b in bodies if any("traducteur littéraire" in m["content"] for m in b["messages"])
    ]
    repair_bodies = [
        b for b in bodies if any("Réparation ciblée" in m["content"] for m in b["messages"])
    ]
    reformulate_bodies = [
        b
        for b in repair_bodies
        if "SEGMENTS À REFORMULER" in b["messages"][1]["content"]
    ]
    repair_round_bodies = [
        b for b in repair_bodies if "SEGMENTS À CORRIGER" in b["messages"][1]["content"]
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
    # Ordre : second appel ciblé avant la première passe du juge.
    judge_index = next(
        i for i, b in enumerate(bodies) if "correcteur bilingue" in b["messages"][0]["content"]
    )
    assert bodies.index(reformulate_bodies[0]) < judge_index


async def test_scene_risk_second_pass_keeps_effort_at_ladder_top(
    file_engine, tmp_path: Path
) -> None:
    """F-9 (correctif revue) : au sommet de l'échelle, le second appel ciblé
    porte quand même l'effort du spec.

    `escalate_effort` est un no-op au palier de tête : `repair_effort` est alors
    `None`, mais `repair_model` (le spec) enregistré en clé `scene_risk` et en
    provenance prétend `effort:<sommet>`. La requête doit l'envoyer
    explicitement — sinon elle retombe sur l'effort de base du rôle.
    """
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    async with session_factory() as session:
        seg = (await session.execute(select(Segment).order_by(Segment.id))).scalars().first()
        assert seg is not None
        seg_id = seg.id
        # Note de risque du pré-passe → fenêtre dure (1 cran)…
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
        if "Analyse la scène de la fenêtre source" in user:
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

    # …couplée à une échelle courte `low → high` : le cran d'escalade atteint
    # **le sommet**, où `escalate_effort` n'a plus rien à ajouter.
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
        if any("Réparation ciblée" in m["content"] for m in b["messages"])
        and "SEGMENTS À REFORMULER" in b["messages"][1]["content"]
    ]
    assert len(reformulate_bodies) == 1
    assert reformulate_bodies[0].get("reasoning_effort") == "high", (
        "le second appel ciblé porte l'effort du spec escaladé (sommet "
        "`high`), jamais l'effort de base du rôle (`low`)"
    )


# --- Tests ciblés (correctifs de revue) : clés de réparation, persistance,    ---
# --- ciblage des suspects, arrêt après 2 rondes, passes de juge renforcées.   ---


def test_repair_keys_ignore_llm_descriptions() -> None:
    """Invariant 1 : la description libre du juge (texte LLM) n'entre pas dans les clés.

    Deux séries de défauts identiques (mêmes IDs, catégories, gravités) mais
    décrites avec d'autres mots partagent la même clé d'appel et de ligne.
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

SEG0 = "w1.c0001.p00000"  # segment `title` (E-4)
SEG1 = "w1.c0001.p00001"
SEG2 = "w1.c0001.p00002"
SEG3 = "w1.c0001.p00003"


def _long_work_handler(model: str, body: dict) -> str:
    """Stub : traduction réelle (la branche `traducteur littéraire` est servie la
    première), résidu CJK sur SEG2 (échec **bloquant**), juge sans défaut,
    réparation qui corrige."""
    system = body["messages"][0]["content"]
    user = body["messages"][1]["content"]
    if "traducteur littéraire" in system and "FENÊTRE SOURCE" in user:
        return json.dumps(
            {
                "translations": [
                    {"id": SEG0, "target": "Devant la fen\u00eatre."},
                    {"id": SEG1, "target": "Il ouvrit les yeux sur le paysage dehors."},
                    {
                        "id": SEG2,
                        # Résidu CJK : `cjk_residual` est bloquant (B-6) et
                        # déclenche seul la réparation ciblée.
                        "target": "Il se remémora la pluie de la veille avec émotion, à 昨夜.",
                    },
                    {"id": SEG3, "target": "Lin Daiyu dit qu'elle avait attendu très longtemps déjà."},
                ]
            },
            ensure_ascii=False,
        )
    if "Analyse la scène de la fenêtre source" in user:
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
    if "correcteur bilingue" in system:
        return json.dumps({"issues": [], "confidence": 0.9, "notes": "ok"}, ensure_ascii=False)
    if "Réparation ciblée" in system:
        seg_ids = re.findall(r"\[(w1\.c\d+\.p\d+)\]", user)
        if "SEGMENTS À REFORMULER" in user:
            # F-9 : le second appel ciblé de scène ne corrige pas le défaut dans
            # ce scénario — la QA doit encore le voir et déclencher la ronde.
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
    """F10/F7/F6 : échec **bloquant** seul (résidu de script) → réparation
    ciblée, provenance préservée. (Depuis la gradation B-6, `omission` est un
    contrôle `warning` et ne répare plus seul — voir
    `test_warning_only_failure_flags_without_repair`.)

        - le message de réparation nomme le segment suspect, avec ses voisins
          sains en lecture seule (cadre v2 : style, continuité, cohérence) ;
    - les segments intacts gardent modèle traducteur + tentative 1 ;
    - le segment réparé porte le modèle de réparation (escaladé) + sa tentative ;
    - la clé de ligne dérive du matériel pré-réparation (pas du QA post-réparation).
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
            if any("Réparation ciblée" in m["content"] for m in b["messages"])
            and "SEGMENTS À CORRIGER" in b["messages"][1]["content"]
        ]
        assert len(repair_bodies) == 1
        repair_user = repair_bodies[0]["messages"][1]["content"]
        assert SEG2 in repair_user, "le message nomme le segment suspect"
        assert "segments suspects" in repair_user, "les suspects des contrôles sont nommés"
        # Cadre v2 : les segments sains entrent en **voisins** (lecture seule,
        # « ne pas modifier ») mais ne sont jamais des cibles de correction.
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
        # Segments intacts : ligne initiale (modèle traducteur, tentative 1).
        for seg_id in (SEG1, SEG3):
            assert rows[seg_id].model == translator_spec
            assert rows[seg_id].attempt == 1
        # Segment réparé : modèle de réparation escaladé, tentative de la ronde.
        repaired = rows[SEG2]
        assert repaired.model == repair_spec
        assert repaired.model != translator_spec
        assert repaired.attempt == 1
        # F6 : la clé de ligne dérive du QA pré-réparation (résidu CJK en échec),
        # jamais du QA post-réparation (où plus aucun contrôle ne manque). La
        # clé porte aussi l'empreinte de contenu du prompt de réparation
        # (§6.1 : édition en place re-joue la tentative).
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
        # F-5 : le matériel porte en plus le but (`goal:repair`) et l'empreinte du
        # bloc scène rendu (la scène stub de ce flux : registre `martial`,
        # segment à risque SEG2).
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
    """Stub F-6/D-J30 : defaut du juge **sans segment** (persistant), scene avec locus `risk`.

    Traductions saines (aucun controle ne nomme de suspect) : le juge est
    consultatif, son defaut non localise ne declenche jamais de reparation, meme
    avec des locus probables dans la scene.
    """

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        if "traducteur littéraire" in system and "FENÊTRE SOURCE" in user:
            window_block = user.split("== FENÊTRE SOURCE")[1]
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
        if "Analyse la scène de la fenêtre source" in user:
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
        if "correcteur bilingue" in system:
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
        if "Réparation ciblée" in system:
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
    """D-J30 : un `major` du juge non localise ne repare jamais, meme avec locus."""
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
        if any("Réparation ciblée" in m["content"] for m in b["messages"])
        and "SEGMENTS À CORRIGER" in b["messages"][1]["content"]
    ]
    assert repair_bodies == [], "aucune reparation pilotee par le juge"


async def test_unattributed_defect_without_locus_flags_without_repair(
    file_engine, tmp_path: Path
) -> None:
    """F-6 : sans locus probable, le défaut dégrade en `warning` — aucune réparation."""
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
        b for b in bodies if any("Réparation ciblée" in m["content"] for m in b["messages"])
    ]
    assert repair_bodies == [], "aucune réparation déclenchée par un défaut non localisable"


def _omission_only_handler(model: str, body: dict) -> str:
    """Stub : omission seule sur SEG2 (contrôle `warning` depuis la gradation B-6)."""
    system = body["messages"][0]["content"]
    user = body["messages"][1]["content"]
    if "traducteur littéraire" in system and "FENÊTRE SOURCE" in user:
        return json.dumps(
            {
                "translations": [
                    {"id": SEG0, "target": "Le paysage."},
                    {"id": SEG1, "target": "Il ouvrit les yeux sur le paysage dehors."},
                    {"id": SEG2, "target": "Il y songea."},  # cible trop courte : omission
                    {"id": SEG3, "target": "Lin Daiyu dit qu'elle avait attendu très longtemps déjà."},
                ]
            },
            ensure_ascii=False,
        )
    if "Réparation ciblée" in system and "SEGMENTS À REFORMULER" in user:
        # F-9 : le second appel ciblé ne corrige pas l'omission dans ce scénario.
        return json.dumps(
            {"translations": [{"id": SEG2, "target": "Il y songea."}]},
            ensure_ascii=False,
        )
    return _long_work_handler(model, body)


async def test_warning_only_failure_flags_without_repair(file_engine, tmp_path: Path) -> None:
    """B-6 : un échec `warning` seul (omission) ne répare pas — il signale.

    La fenêtre sort `flagged` (visible pour comparaison, invariant 5), aucune
    réparation n'est lancée : jamais de réécriture déclenchée par un contrôle
    non calibré. B-3 : le statut est **par segment** — seul le segment suspecté
    (SEG2) est `flagged`, les deux autres sont `accepted`.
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
        # B-3 : le doute est **localisé** (SEG2 suspecté par l'omission) — les
        # segments sains sont publiés `accepted`, seul SEG2 est `flagged`.
        assert result.accepted == 3
        assert result.flagged == 1
        repair_bodies = [
            b
            for b in bodies
            if any("Réparation ciblée" in m["content"] for m in b["messages"])
            and "SEGMENTS À CORRIGER" in b["messages"][1]["content"]
        ]
        assert repair_bodies == [], "aucune réparation déclenchée par un contrôle warning"


def _sticky_blocking_handler(model: str, body: dict) -> str:
    """Stub : residu CJK bloquant sur SEG1, reparation qui ne corrige jamais.

    Le juge ne signale rien (consultatif, D-J30) : seule la boucle deterministe
    s'execute, jusqu'au plafond de rondes.
    """
    system = body["messages"][0]["content"]
    user = body["messages"][1]["content"]
    if "traducteur littéraire" in system and "FENÊTRE SOURCE" in user:
        window_block = user.split("== FENÊTRE SOURCE")[1]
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
    if "Analyse la scène de la fenêtre source" in user:
        return json.dumps(
            {"register": "martial", "speakers": [], "implicits": [], "references": [], "risk_segments": []},
            ensure_ascii=False,
        )
    if "correcteur bilingue" in system:
        return json.dumps({"issues": [], "confidence": 0.9, "notes": "ok"}, ensure_ascii=False)
    if "Réparation ciblée" in system:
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
    """F8 : « max 2 tentatives » = 2 rondes de reparation, jamais une 3e.

    Un controle deterministe bloquant signale un defaut persistant (residu CJK)
    et la reparation ne corrige rien : deux rondes s'executent (tentatives 1 et
    2), puis la fenetre est publiee flaggee.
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
        # B-3 : le défaut persistant est **localisé** (SEG1) — seul SEG1 est
        # publié `flagged`, SEG2 et le titre (sans signal) restent `accepted`.
        assert result.flagged == 1
        assert result.accepted == 2

        repair_bodies = [
            b for b in bodies if any("Réparation ciblée" in m["content"] for m in b["messages"])
        ]
        assert len(repair_bodies) == 2, "la 3e ronde ne s'exécute jamais"


async def test_hard_window_runs_reinforced_judge_passes(file_engine, tmp_path: Path) -> None:
    """F3 : une fenêtre dure exécute bien le mode renforcé (10 passes distinctes).

    Le chapitre à note de risque passe à `judge_passes_reinforced` (10 amorces
    distinctes) ; l'autre chapitre reste à `judge_passes` (3).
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
        b for b in bodies if any("correcteur bilingue" in m["content"] for m in b["messages"])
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
    """Stub : traductions saines (aucune réparation), juge sans défaut."""
    system = body["messages"][0]["content"]
    user = body["messages"][1]["content"]
    if "traducteur littéraire" in system and "FENÊTRE SOURCE" in user:
        window_block = user.split("== FENÊTRE SOURCE")[1]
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
    if "Analyse la scène de la fenêtre source" in user:
        return json.dumps(
            {"register": "martial", "speakers": [], "implicits": [], "references": [], "risk_segments": []},
            ensure_ascii=False,
        )
    if "correcteur bilingue" in system:
        return json.dumps({"issues": [], "confidence": 0.9, "notes": "ok"}, ensure_ascii=False)
    return _handler(model, body)

async def test_translation_progress_and_chapter_status(file_engine, tmp_path: Path) -> None:
    """W6 fine : sous-étapes de progression (traduction + QA) et statut de chapitre.

    Chaque chapitre déroule ses sous-étapes (scène, traduction, juge,
    finalisation) ; `chapters.status` reflète le verdict QA de la fenêtre.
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
        assert "analyse de scène" in trad_messages
        assert "passe de traduction" in trad_messages
        assert "finalisation" in trad_messages
        assert "juge" in qa_messages
        assert "verdict " in qa_messages
        # Sous-étapes et paliers partagent l'échelle des chapitres de l'œuvre.
        structured = [e for e in events if e["phase"] in ("traduction", "qa")]
        for e in structured:
            assert e["total"] == 2
            # W6 detail : legacy conserve + jauge globale (segments) et tache.
            assert e["overall"]["label"] == "translate"
            assert e["overall"]["unit"] == "segments"
            assert "task" in e
        overall = [int(e["overall"]["current"]) for e in structured]
        assert overall == sorted(overall), "jauge globale de traduction monotone"
        # Paliers de fin de chapitre : `chapitre i` sans détail de sous-étape.
        completions = [e for e in trad_events if " · " not in str(e.get("message", ""))]
        assert [(e["message"], e["current"]) for e in completions] == [
            ("chapitre 1", 1),
            ("chapitre 2", 2),
        ]
        # Les messages de sous-étape portent le chapitre courant.
        assert all(str(e.get("message", "")).startswith("chapitre ") for e in qa_events)

        statuses = dict(
            (await session.execute(select(ChapterRow.index, ChapterRow.status))).all()
        )
        assert set(statuses) == {1, 2}
        # `chapters.status` suit le verdict QA de chaque fenêtre.
        for e in qa_events:
            message = str(e.get("message", ""))
            verdict = "translated" if "verdict accepted" in message else None
            verdict = "flagged" if "verdict flagged" in message else verdict
            if verdict is None:
                continue
            chapter_index = int(message.split(" ")[1])
            assert statuses[chapter_index] == verdict


async def test_qa_progress_reports_repair_rounds(file_engine, tmp_path: Path) -> None:
    """W6 fine : les rondes de réparation et le verdict flaggé sont visibles en progression."""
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
        # B-3 : le doute est **localise** - SEG1 (chapitre 1, residu CJK bloquant)
        # et le segment du chapitre 2 suspecte par `names` sont seuls `flagged` ;
        # les deux segments sans signal restent `accepted`.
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
# Seconde chance sur les segments flaggés (gate `settings.second_chance`) :
# tentative de re-traduction guidée avec le modèle dédié, re-QA complet,
# sélection du meilleur candidat (jamais contre le verdict du juge) — puis
# publication ou statu quo, avec provenance complète (invariant 9).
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
    """Traduction initiale stub : termes de bible respectés (contrôle `names`)."""
    if "林黛玉" in source:
        return "Lin Daiyu."
    if "洛阳城" in source:
        return "Luoyang (ville)."
    return "Il vint."


def _sc_text(source: str) -> str:
    """Re-traduction de seconde chance : même contenu, marqueur `Sc`."""
    return "Sc " + _base_text(source)


def _second_chance_handler(*, judge_flags_sc: bool):
    """Handler avec seconde chance : le juge flaggue (confiance basse) les
    traductions initiales et — sauf `judge_flags_sc` — valide les re-traductions
    du modèle dédié (marqueur `Sc` dans le texte)."""

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        # Tentative de seconde chance : même prompt de réparation ciblée, rôle
        # (modèle) dédié — ciblage par les IDs de segments du message.
        if model == SC_MODEL and "Réparation ciblée" in system:
            pairs = re.findall(r"\[(w1\.c\d+\.p\d+)\] source : (.+)", user)
            return json.dumps(
                {
                    "translations": [
                        {
                            "id": sid,
                            "target": (
                                "Sc Titre."  # segment `title` (E-4) : texte distinct
                                if sid.endswith(".p00000")
                                else _sc_text(src)
                            ),
                        }
                        for sid, src in pairs
                    ]
                },
                ensure_ascii=False,
            )
        # Traduction initiale : dispatchée ici — le prompt de traduction cite
        # « guide de style » (préfixe stable) et `_handler` répondrait avec le
        # JSON du guide de style.
        if "traducteur littéraire" in system:
            window_block = user.split("== FENÊTRE SOURCE")[1]
            translations = [
                {
                    "id": m.group(1),
                    "target": (
                        "Titre."  # segment `title` (E-4) : texte distinct (sinon `check_loops`)
                        if m.group(1).endswith(".p00000")
                        else _base_text(m.group(2).strip())
                    ),
                }
                for m in re.finditer(r"\[(w1\.c\d+\.p\d+)(?:\|[^\]]+)?\]\s*(.+)", window_block)
            ]
            return json.dumps({"translations": translations}, ensure_ascii=False)
        if "correcteur bilingue" in system:
            flagged = judge_flags_sc or "Sc " not in user
            confidence = 0.35 if flagged else 0.95
            return json.dumps(
                {"issues": [], "confidence": confidence, "notes": "ok"}, ensure_ascii=False
            )
        return _handler(model, body)

    return handler


async def test_second_chance_rescues_flagged_window(file_engine, tmp_path: Path) -> None:
    """Fenêtre flaggée → seconde chance → `accepted` publié avec `attempt=2` et le
    modèle dédié ; compteurs et provenance (`llm_calls` rôle dédié, lignes
    `translations`) à l'appui."""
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

        # Le candidat de seconde chance (accepted) l'emporte sur le candidat
        # initial (flagged) : publié, compté.
        assert result.total_accepted == result.total_segments == 6
        assert result.total_flagged == 0
        assert result.total_second_chance == 6
        assert result.total_second_chance_attempts == 2  # une tentative par fenêtre (2 chapitres)
        assert result.total_repairs == 0

        rows = (await session.execute(select(Translation))).scalars().all()
        final = [t for t in rows if t.status in ("accepted", "flagged")]
        assert len(final) == 6
        for t in final:
            assert t.model == SC_MODEL, "ligne publiée = spec du modèle de seconde chance"
            assert t.attempt == 2, "tentative = max + 1 (lignes précédentes conservées)"
            assert t.status == "accepted"
            assert t.idempotency_key

        # Provenance : chaque appel de la seconde chance est journalisé sous le
        # rôle dédié (invariant 9).
        calls = (
            (await session.execute(select(LlmCall).where(LlmCall.role == SC_ROLE))).scalars().all()
        )
        assert len(calls) == 2, "une tentative de seconde chance par fenêtre"
        assert all(c.model == SC_MODEL and c.idempotency_key for c in calls)


async def test_second_chance_keeps_initial_candidate_when_still_flagged(
    file_engine, tmp_path: Path
) -> None:
    """Seconde chance sans amélioration : le candidat initial est conservé et le
    flag est publié comme avant — la tentative écartée reste lisible (bornage à
    une seule tentative, provenance conservée)."""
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

        # Toujours flaggé des deux côtés, scores égaux → statu quo (jamais
        # contre le verdict du juge, jamais de rejeu du candidat initial).
        assert result.total_flagged == result.total_segments == 6
        assert result.total_second_chance == 0
        assert result.total_second_chance_attempts == 2  # bornage : une tentative par fenêtre

        rows = (await session.execute(select(Translation))).scalars().all()
        final = [t for t in rows if t.status in ("accepted", "flagged")]
        assert len(final) == 6
        for t in final:
            assert t.model == "anthropic/claude-opus-4-1", "candidat initial conservé"
            assert t.attempt == 1
            assert t.status == "flagged"
        # La tentative écartée est conservée, jamais publiée (invariant 9).
        discarded = [t for t in rows if t.model == SC_MODEL]
        assert len(discarded) == 6
        assert all(t.status == "superseded" and t.attempt == 2 for t in discarded)

        # Bornage : une seule tentative de seconde chance par fenêtre (2 chapitres).
        calls = (
            (await session.execute(select(LlmCall).where(LlmCall.role == SC_ROLE))).scalars().all()
        )
        assert len(calls) == 2

        # Le re-QA de la tentative écartée est rattaché à sa ligne (provenance).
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
    """Gate fermé (défaut) : comportement inchangé — aucune tentative, aucun
    compteur, aucune ligne sous le modèle dédié."""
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
# Garde anti-écrasement de la phase différée : un segment n'est rééligible que
# si sa ligne publiée par la passe de traduction est toujours sa ligne courante
# `flagged`, sans brouillon en attente — une édition humaine gagne toujours.
# ---------------------------------------------------------------------------


async def _sc_guard_run(
    session_factory, tmp_path: Path, interject, handler=None
) -> translation_pipeline.ChapterResult:
    """(1) passe de traduction d'un chapitre (gate ouvert) collectant le candidat
    de seconde chance, (2) `interject(session_factory, candidate)` avant la phase
    (édition humaine simulée), (3) exécution directe de la phase différée."""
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
    """Édition humaine directe (`review.edit_segment`) : la ligne `human`
    supplante la ligne publiée et devient la ligne courante `accepted`."""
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
    """Proposition humaine en attente (`review.edit_segment`, `evaluate=true`) :
    une ligne `draft` est ajoutée mais la ligne publiée reste courante."""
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
    """Garde : une retouche humaine rend le segment inéligible — aucune ligne de
    seconde chance pour lui, la ligne humaine survit ; les segments intacts sont
    traités normalement (une tentative par fenêtre)."""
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

        # Le segment édité par un humain : jamais re-traduit, jamais réécrit.
        assert [t for t in rows if t.segment_id == seg_touched and t.model == SC_MODEL] == []
        touched_rows = [t for t in rows if t.segment_id == seg_touched]
        human_rows = [t for t in touched_rows if t.model == "human"]
        assert len(human_rows) == 1
        assert human_rows[0].status == "accepted", "la retouche humaine survit"
        latest = max(touched_rows, key=lambda t: (t.attempt, t.id))
        assert latest.id == human_rows[0].id, "la ligne humaine reste la ligne courante"

        # Le segment intact est bien pris en charge par la seconde chance.
        sc_rows = [t for t in rows if t.segment_id == seg_free and t.model == SC_MODEL]
        assert len(sc_rows) == 1
        assert sc_rows[0].status == "accepted"
        assert sc_rows[0].attempt == 2


async def test_second_chance_guard_respects_pending_draft(file_engine, tmp_path: Path) -> None:
    """Garde : un brouillon humain en attente rend le segment inéligible — ni
    re-traduction ni réécriture ; la proposition et la ligne publiée restent
    intactes, les segments intacts sont traités normalement."""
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

        # Le segment à proposition en attente : jamais re-traduit, jamais réécrit.
        assert [t for t in rows if t.segment_id == seg_touched and t.model == SC_MODEL] == []
        touched_rows = [t for t in rows if t.segment_id == seg_touched]
        draft_rows = [t for t in touched_rows if t.status == "draft"]
        assert len(draft_rows) == 1, "la proposition humaine en attente survit"
        assert [
            t for t in touched_rows if t.status == "flagged"
        ], "la ligne publiée flaggée n'est pas réécrite par la phase"

        # Le segment intact est bien pris en charge par la seconde chance.
        sc_rows = [t for t in rows if t.segment_id == seg_free and t.model == SC_MODEL]
        assert len(sc_rows) == 1
        assert sc_rows[0].status == "accepted"
        assert sc_rows[0].attempt == 2


async def test_second_chance_calls_are_batched_at_end_of_run(file_engine, tmp_path: Path) -> None:
    """Les appels de la seconde chance sont groupés en fin de run : aucun appel
    du rôle dédié n'est journalisé avant le dernier appel de traduction du run."""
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

        assert result.total_second_chance_attempts == 2  # une tentative par fenêtre (2 chapitres)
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
# Correctifs de la phase différée : visibilité des lignes publiées, garde par
# ID épinglé, re-vérification à l'écriture, reprise d'un run interrompu, et
# une seule paire QA par ligne publiée.
# ---------------------------------------------------------------------------


async def test_translate_chapter_second_chance_sees_committed_rows(
    file_engine, tmp_path: Path
) -> None:
    """La finalisation est engagée avant la phase différée : avec
    `session_factory` (chemin Temporal), la garde doit voir les lignes publiées
    depuis les sessions de la phase — sinon elle lit un état vide, abandonne
    tout et la seconde_chance ne tourne jamais (silencieusement)."""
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
    """La garde identifie la ligne courante par son **ID épinglé** : une ligne
    supplantée à tentative plus haute (réparation, ancienne seconde chance) ne
    doit pas la faire échouer — sinon la fenêtre est abandonnée silencieusement
    dès qu'un historique de tentatives existe."""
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
    """La garde est **re-vérifiée à l'écriture** : une édition humaine survenue
    pendant l'appel de re-traduction (fenêtre TOCTOU entre la première
    vérification et les écritures) exclut le segment — jamais contre une
    décision humaine, jamais de ligne de seconde chance pour lui."""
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
    # Le segment édité pendant l'appel : jamais écrit par la phase.
    assert [t for t in rows if t.segment_id == seg_edited and t.model == SC_MODEL] == []
    human_rows = [t for t in rows if t.segment_id == seg_edited and t.model == "human"]
    assert len(human_rows) == 1 and human_rows[0].status == "accepted"
    # Le segment intact est pris en charge normalement.
    sc_rows = [t for t in rows if t.segment_id == seg_free and t.model == SC_MODEL]
    assert len(sc_rows) == 1 and sc_rows[0].status == "accepted"


async def test_second_chance_recovers_candidate_after_lost_run(
    file_engine, tmp_path: Path
) -> None:
    """Reprise : la file d'un run interrompu meurt avec lui — un passage
    ultérieur saute le chapitre « déjà finalisé » mais **re-collecte** la
    fenêtre `flagged` sans tentative persistée (une tentative par fenêtre,
    jamais deux)."""
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)
    settings = _sc_settings()
    models = default_models()

    # (1) passe de traduction : le candidat est collecté dans une file… perdue
    # avec le run interrompu (jamais traitée).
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
            sc_queue=[],  # la file meurt avec le run interrompu
            session_factory=session_factory,
        )
        await session.commit()
        chapter_index = chapter.index

    # (2) reprise : le chapitre est sauté (déjà finalisé) mais la fenêtre due
    # est re-collectée et la phase différée tourne.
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

    # (3) bornage : un second passage ne re-collecte rien (tentative persistée).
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
    """Publication SC : une ligne re-publiée **à l'identique** (ancre de la QA
    de fenêtre, hors cibles) ne porte jamais deux paires QA de même nature —
    la paire post-SC remplace la paire pré-SC (le verdict décrit le texte
    courant)."""
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    await _ingest_and_prepass(session_factory, tmp_path)

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        if model == SC_MODEL and "Réparation ciblée" in system:
            pairs = re.findall(r"\[(w1\.c\d+\.p\d+)\] source : (.+)", user)
            return json.dumps(
                {
                    "translations": [
                        {
                            "id": sid,
                            "target": (
                                "Sc Titre."  # segment `title` (E-4) : texte distinct
                                if sid.endswith(".p00000")
                                else _sc_text(src)
                            ),
                        }
                        for sid, src in pairs
                    ]
                },
                ensure_ascii=False,
            )
        if "traducteur littéraire" in system:
            window_block = user.split("== FENÊTRE SOURCE")[1]
            translations = [
                {
                    "id": m.group(1),
                    "target": (
                        "Titre."  # segment `title` (E-4) : texte distinct (sinon `check_loops`)
                        if m.group(1).endswith(".p00000")
                        else _base_text(m.group(2).strip())
                    ),
                }
                for m in re.finditer(r"\[(w1\.c\d+\.p\d+)(?:\|[^\]]+)?\]\s*(.+)", window_block)
            ]
            return json.dumps({"translations": translations}, ensure_ascii=False)
        if "correcteur bilingue" in system:
            if "Sc " in user:
                return json.dumps(
                    {"issues": [], "confidence": 0.95, "notes": "ok"}, ensure_ascii=False
                )
            # Un seul défaut `minor` sur le **dernier** segment de la fenêtre :
            # cibles = ce segment seul, l'ancre (premier segment) est re-publiée
            # à l'identique par la sélection.
            candidate_block = user.split("== TRADUCTION CANDIDATE ==")[1]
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
    """Stub : désaccord inter-passes sur la présence d'un défaut `major+` (B-6).

    Mode par défaut : la passe 1/3 signale un `major` sur SEG1 (confiance 0.9),
    les passes 2/3 et 3/3 sont silencieuses (confiance < seuil) → agrégat sans
    défaut conservé mais confiance basse = verdict `flagged`, dissidence `major+`
    1/3 → le re-juge renforcé (10 passes, saines) doit s'exécuter **avant**
    publication. Mode renforcé : toutes saines (confiance 0.9) → accepté.
    """

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        if "traducteur littéraire" in system and "FENÊTRE SOURCE" in user:
            window_block = user.split("== FENÊTRE SOURCE")[1]
            translations = []
            for match in re.finditer(r"\[(w1\.c\d+\.p\d+)(?:\|[^\]]+)?\]\s*(.+)", window_block):
                seg_id, source = match.group(1), match.group(2).strip()
                if seg_id.endswith(".p00000"):
                    # Segment `title` (E-4) : texte distinct (sinon `check_loops`).
                    fr = "Le paysage."
                elif "林黛玉" in source:
                    fr = '"Bonjour," dit Lin Daiyu.'
                else:
                    fr = "Il ouvrit les yeux."
                translations.append({"id": seg_id, "target": fr})
            return json.dumps({"translations": translations}, ensure_ascii=False)
        if "Analyse la scène de la fenêtre source" in user:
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
        if "correcteur bilingue" in system:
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
    """Stub : verdict `flagged` sans désaccord — aucune clé `major+`, confiance
    basse sur **toutes** les passes (dissidence 0.0 → pas de re-juge)."""

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        if "correcteur bilingue" in system:
            return json.dumps({"issues": [], "confidence": 0.3, "notes": ""}, ensure_ascii=False)
        return _disagreement_handler()(model, body)

    return handler


async def test_flagged_window_rejudges_on_interpass_disagreement(
    file_engine, tmp_path: Path
) -> None:
    """B-6 : le verdict `flagged` n'est publié qu'après re-juge renforcé si le
    désaccord inter-passes atteint le seuil (1/3 de dissidence `major+` ici).

    Séquence attendue : 3 passes par défaut (dissidence 1/3 ≥ seuil) → re-juge
    en mode renforcé (10 passes saines) → la fenêtre est publiée **acceptée**,
    sans réparation. La confiance auto-déclarée ne déclenche jamais le re-juge.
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
        b for b in bodies if any("correcteur bilingue" in m["content"] for m in b["messages"])
    ]
    default_passes = [b for b in judge_bodies if re.search(r"\(passe \d+/3\)", b["messages"][1]["content"])]
    reinforced = [b for b in judge_bodies if re.search(r"\(passe \d+/10\)", b["messages"][1]["content"])]
    assert len(default_passes) == 3, "le premier jugement reste à 3 passes"
    assert len(reinforced) == 10, "le re-juge renforcé s'exécute avant publication"
    repair_bodies = [
        b for b in bodies if any("Réparation ciblée" in m["content"] for m in b["messages"])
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
    """B-6 : sans désaccord inter-passes (aucune clé `major+`), pas de re-juge —
    le verdict `flagged` (confiance sous le seuil) est publié avec ses 3 passes.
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
        b for b in bodies if any("correcteur bilingue" in m["content"] for m in b["messages"])
    ]
    assert len(judge_bodies) == 3, "aucun re-juge sans désaccord"
    assert not any(re.search(r"\(passe \d+/10\)", b["messages"][1]["content"]) for b in judge_bodies)


def _sc_disagreement_handler():
    """Stub : traductions initiales flagguées sans défaut (confiance basse, pas
    de désaccord) ; le re-QA de seconde chance (3 passes) est **en désaccord** :
    passe 1/3 signale un `major`, passes 2/3 silencieuses (confiance basse) →
    verdict `flagged` en désaccord `major+` (1/3) ; le re-juge renforcé
    (10 passes saines) tranche `accepted`."""

    def handler(model: str, body: dict) -> str:
        system = body["messages"][0]["content"]
        user = body["messages"][1]["content"]
        if "traducteur littéraire" in system:
            window_block = user.split("== FENÊTRE SOURCE")[1]
            translations = [
                {
                    "id": m.group(1),
                    "target": (
                        "Titre."  # segment `title` (E-4) : texte distinct (sinon `check_loops`)
                        if m.group(1).endswith(".p00000")
                        else _base_text(m.group(2).strip())
                    ),
                }
                for m in re.finditer(r"\[(w1\.c\d+\.p\d+)(?:\|[^\]]+)?\]\s*(.+)", window_block)
            ]
            return json.dumps({"translations": translations}, ensure_ascii=False)
        if model == SC_MODEL and "Réparation ciblée" in system:
            pairs = re.findall(r"\[(w1\.c\d+\.p\d+)\] source : (.+)", user)
            return json.dumps(
                {
                    "translations": [
                        {
                            "id": sid,
                            "target": (
                                "Sc Titre."  # segment `title` (E-4) : texte distinct
                                if sid.endswith(".p00000")
                                else _sc_text(src)
                            ),
                        }
                        for sid, src in pairs
                    ]
                },
                ensure_ascii=False,
            )
        if "correcteur bilingue" in system:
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
    """B-6 : la porte de re-juge vaut aussi pour la seconde chance — un verdict
    `flagged` (donc comparé, parfois publié) n'est pas laissé à un jugement en
    désaccord inter-passes. Séquence : re-QA de seconde chance à 3 passes en
    désaccord (1/3) → re-juge renforcé (10 passes saines) → candidat publié
    `accepted`. Une seule bascule par fenêtre, jamais de boucle."""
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
        b for b in bodies if any("correcteur bilingue" in m["content"] for m in b["messages"])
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
    """F-7 : un chapitre long est traduit par sous-fenêtres (`context_hash` par
    sous-fenêtre) — il ne échoue pas entièrement, et la reprise est gratuite."""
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

    # Plafond de sortie minuscule → chaque segment dans sa propre sous-fenêtre.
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
        # context_hash par sous-fenêtre : plusieurs fenêtres pour un seul chapitre.
        assert len({r.context_hash for r in rows}) >= 2

    # Reprise : chaque sous-fenêtre finalisée est sautée — zéro appel LLM.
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
