"""Intégration : pipeline de traduction complet (M2).

Ingestion → pré-passe (bible) → traduction (contexte → scène → traduction → QA →
réparation) sur un corpus miniature avec LLM stub. Critère M2 : traductions
persistées, QA enregistrée, idempotence (re-run sans doublon). Base SQLite fichier
(le map parallèle du pré-passe ouvre une session par chapitre).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from factory.config import Settings
from factory.db import persist
from factory.db.orm import Base, QaResult, Segment, Translation
from factory.ingestion import pipeline
from factory.prepass import pipeline as prepass_pipeline
from factory.translation import pipeline as translation_pipeline
from tests.helpers import build_stub_gateway, default_models, make_transport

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
    if "guide de style" in system:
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
    # --- Traduction (M2) ---
    if "prépare la traduction" in system:
        return json.dumps(
            {"register": "martial", "speakers": [], "implicits": [], "references": [], "risk_segments": []},
            ensure_ascii=False,
        )
    if "correcteur bilingue" in system:
        return json.dumps({"issues": [], "confidence": 0.9, "notes": "ok"}, ensure_ascii=False)
    if "Réparation ciblée" in system:
        seg_ids = re.findall(r"\[(w1\.c\d+\.p\d+)\]", user)
        return json.dumps(
            {"translations": [{"id": sid, "target": f"Lin Daiyu {sid}"} for sid in seg_ids]},
            ensure_ascii=False,
        )
    if "traducteur littéraire" in system:
        window_block = user.split("== FENÊTRE SOURCE")[1]
        translations = []
        for match in re.finditer(r"\[(w1\.c\d+\.p\d+)\]\s*(.+)", window_block):
            seg_id, source = match.group(1), match.group(2).strip()
            fr = "Lin Daiyu." if "林黛玉" in source else "Il vint."
            translations.append({"id": seg_id, "target": fr})
        return json.dumps({"translations": translations}, ensure_ascii=False)
    raise AssertionError(f"prompt inattendu : {system[:60]}")


def _settings() -> Settings:
    return Settings(prompts_dir=REPO_ROOT / "prompts", artifacts_dir=REPO_ROOT / "artifacts")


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
        assert result.total_segments == 4  # 2 segments par chapitre
        assert result.total_accepted + result.total_flagged == result.total_segments

        # Les traductions sont persistées avec le terme de bible respecté.
        translations = (await session.execute(select(Translation))).scalars().all()
        final = [t for t in translations if t.status in ("accepted", "flagged")]
        assert len(final) == 4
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
