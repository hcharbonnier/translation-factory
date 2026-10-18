"""Intégration : pré-passe avec le map par lot (Batch API) branché.

Corpus miniature. L'extraction (rôle `extractor`) passe par le client batch (transport
injectable) ; les autres rôles (analyst/judge) passent par la passerelle synchrone.
Critère : pipeline complet vert via le batch, extraction journalisée, idempotence du
re-run (le map par lot re-soumet seulement les échecs — ici aucun).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from factory.config import Settings
from factory.db.orm import Base, Entity, LlmCall, Run, Summary, TermDecision
from factory.ingestion import pipeline
from factory.prepass import pipeline as prepass_pipeline
from tests.helpers import (
    build_batch_client,
    build_stub_gateway,
    default_models,
    make_batch_transport,
    make_transport,
    ok_batch_line,
)

REPO_ROOT = Path(__file__).resolve().parents[2]

WORK = """第一章 醒来
他睁开眼睛。
"你醒了。"林黛玉说。
第二章 入城
他来到洛阳城。
青云宗的人在等他。
"""


def _extractor_json() -> str:
    return json.dumps(
        {
            "entities": [
                {"form": "林黛玉", "type": "character", "role": "protagonist"},
                {"form": "洛阳城", "type": "place", "role": "mention"},
                {"form": "青云宗", "type": "faction", "role": "secondary"},
            ],
            "register": {"dominant": "martial", "notes": ""},
            "summary": "Résumé du chapitre.",
            "risks": [],
        },
        ensure_ascii=False,
    )


def _batch_handler(line: dict) -> dict:
    # toutes les requêtes du lot d'extraction sont du rôle `extractor`
    return ok_batch_line(line["custom_id"], _extractor_json())


def _realtime_handler(model: str, body: dict) -> str:
    system = body["messages"][0]["content"]
    if "extracteur" in system:
        raise AssertionError("l'extraction doit passer par le lot batch, pas par l'appel synchrone")
    if "guide de style" in system:
        return json.dumps(
            {
                "voice": "narration à la 3e personne",
                "tense": "passé",
                "register_by_scene": {"dialogue": "vivant", "narration": "soutenu"},
                "chengyu": "traduire le sens",
                "poetry": "vers libres",
                "onomatopoeia": "adaptées",
                "system_messages": "entre crochets",
            },
            ensure_ascii=False,
        )
    if "relecteur" in system:
        return json.dumps({"verdicts": []})
    if "conseil" in system:
        return json.dumps({"target_form": "X", "justification": "ok"})
    if "entité ambiguë" in system:
        return json.dumps({"type": "character", "reason": "ok"})
    if "résumé de synthèse" in system:
        return json.dumps({"summary": "Résumé de synthèse."}, ensure_ascii=False)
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


def _build_gateway(artifacts_dir: Path, run_id: str):
    gateway = build_stub_gateway(None, make_transport(_realtime_handler), artifacts_dir, run_id=run_id)
    gateway.batch = build_batch_client(artifacts_dir, make_batch_transport(_batch_handler), run_id=run_id)
    return gateway


async def test_prepass_with_batch(file_engine, tmp_path: Path) -> None:
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    async with session_factory() as session:
        path = tmp_path / "w.txt"
        path.write_text(WORK, encoding="utf-8")
        work, rep = await pipeline.ingest_file(session, path, work_id="w1")
        assert not rep.fatal

        gateway = _build_gateway(tmp_path / "art", "prepass-w1")
        result = await prepass_pipeline.run_prepass(
            session, session_factory, work, gateway, _settings(), default_models(), concurrency=2
        )
        await session.commit()

        assert result.entity_count == 3
        assert result.decision_count == 3
        assert result.collision_count == 0
        assert result.bible_version == 1

        entities = (await session.execute(select(Entity))).scalars().all()
        assert {e.canonical_form for e in entities} == {"林黛玉", "洛阳城", "青云宗"}

        summaries = (await session.execute(select(Summary))).scalars().all()
        scopes = {s.scope for s in summaries}
        assert scopes == {"chapter", "arc", "work"}, (
            "résumés hiérarchiques produits (C1.2)"
        )
        assert sum(1 for s in summaries if s.scope == "chapter") == 2

        # l'extraction a été journalisée par le client batch (rôle extractor, status ok)
        extractor_calls = (
            await session.execute(
                select(LlmCall).where(LlmCall.role == "extractor", LlmCall.status == "ok")
            )
        ).scalars().all()
        assert len(extractor_calls) == 2
        assert all(c.payload_ref for c in extractor_calls)

        runs = (await session.execute(select(Run))).scalars().all()
        assert len(runs) == 1 and runs[0].status == "frozen"


async def test_prepass_with_batch_is_idempotent(file_engine, tmp_path: Path) -> None:
    session_factory = async_sessionmaker(file_engine, expire_on_commit=False)
    async with session_factory() as session:
        path = tmp_path / "w.txt"
        path.write_text(WORK, encoding="utf-8")
        work, _rep = await pipeline.ingest_file(session, path, work_id="w1")
        await session.commit()

        settings = _settings()
        models = default_models()

        submitted: list[int] = []

        def counting_batch_handler(line: dict) -> dict:
            submitted.append(1)
            return ok_batch_line(line["custom_id"], _extractor_json())

        async def counting_transport(lines: list[dict]) -> list[dict]:
            return [counting_batch_handler(line) for line in lines]

        for _ in range(2):
            gateway = build_stub_gateway(
                None, make_transport(_realtime_handler), tmp_path / "art", run_id="prepass-w1"
            )
            gateway.batch = build_batch_client(
                tmp_path / "art", counting_transport, run_id="prepass-w1"
            )
            await prepass_pipeline.run_prepass(session, session_factory, work, gateway, settings, models)
            await session.commit()

        # le 2e run ne re-soumet aucun chapitre d'extraction (idempotence du map par lot)
        assert len(submitted) == 2, "un chapitre par run pour le 1er run, zéro pour le 2e"
        decisions = (await session.execute(select(TermDecision))).scalars().all()
        assert len(decisions) == 3
        summaries = (await session.execute(select(Summary))).scalars().all()
        scopes = {s.scope for s in summaries}
        assert scopes == {"chapter", "arc", "work"}, (
            "résumés hiérarchiques produits (C1.2)"
        )
        assert sum(1 for s in summaries if s.scope == "chapter") == 2
