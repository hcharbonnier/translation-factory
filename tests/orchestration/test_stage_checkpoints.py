"""BF-07 : chaque stage local expose des points de pause/arrêt coopératifs.

Ingestion, audit, export et bench n'appellent pas `ctx.checkpoint` directement :
leur progression est bornée par `_checkpointed_progress` — chaque palier de
progression est la frontière d'une unité de travail où la pause et l'arrêt sont
consultés **avant** de poursuivre. Un stage sans aucun point de pause laissait
une pause demandée sans effet, puis le job repasserait `done`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.config import Settings
from factory.db import persist
from factory.db.orm import Alias as AliasRow
from factory.db.orm import Chapter as ChapterRow
from factory.db.orm import Entity as EntityRow
from factory.db.orm import TermDecision as TermDecisionRow
from factory.db.orm import Translation
from factory.models.ir import Arc, Chapter, Segment, SegmentType, Work, source_hash
from factory.orchestration.stages import (
    StageContext,
    run_audit_stage,
    run_bench_stage,
    run_export_stage,
    run_ingest_stage,
)
from tests.helpers import build_stub_gateway, make_transport

REPO_ROOT = Path(__file__).resolve().parents[2]


def _handler(model: str, body: dict[str, Any]) -> str:
    del model
    system = body["messages"][0]["content"]
    user = body["messages"][1]["content"]
    if "traducteur littéraire" in system or "Réparation ciblée" in system:
        block = user.split("== FENÊTRE SOURCE")[-1]
        ids = re.findall(r"\[([A-Za-z0-9._]+)\]", block)
        return json.dumps(
            {"translations": [{"id": i, "target": "Il vint."} for i in ids]},
            ensure_ascii=False,
        )
    if "Analyse de scène" in system:
        return json.dumps(
            {
                "register": "narration",
                "speakers": [],
                "implicits": [],
                "references": [],
                "risk_segments": [],
            },
            ensure_ascii=False,
        )
    if "correcteur bilingue" in system:
        return json.dumps({"issues": [], "confidence": 0.9, "notes": "ok"}, ensure_ascii=False)
    raise AssertionError(f"prompt inattendu : {system[:60]}")


def _ctx(
    session_factory: Any,
    tmp_path: Path,
    checkpoints: list[int],
    *,
    params: dict[str, Any] | None = None,
    work_id: str = "w-cp",
) -> StageContext:
    async def checkpoint() -> None:
        checkpoints.append(1)

    async def progress(event: dict[str, Any]) -> None:
        del event

    async def gateway_factory(run_id: str) -> Any:
        return build_stub_gateway(
            None, make_transport(_handler), tmp_path / "art", run_id=run_id
        )

    return StageContext(
        work_id=work_id,
        params=params or {},
        session_factory=session_factory,
        settings=Settings(prompts_dir=REPO_ROOT / "prompts", artifacts_dir=tmp_path / "art"),
        gateway_factory=gateway_factory,
        checkpoint=checkpoint,
        progress=progress,
    )


async def _seed_work(session_factory: Any, work_id: str = "w-cp", chapters: int = 2) -> None:
    work = Work(
        id=work_id,
        title="T",
        chapters=[
            Chapter(
                index=i,
                segments=[
                    Segment(
                        id=f"{work_id}.c{i:04d}.p00001",
                        chapter_index=i,
                        index=0,
                        source_text=f"林黛玉醒来。{i}",
                        source_hash=source_hash(f"林黛玉醒来。{i}"),
                        char_count=7,
                        type=SegmentType.NARRATION,
                    )
                ],
            )
            for i in range(1, chapters + 1)
        ],
        arcs=[Arc(index=0, chapter_start=1, chapter_end=chapters)],
    )
    async with session_factory() as session:
        await persist.save_work(session, work)
        session.add(
            EntityRow(
                id="e1", work_id=work_id, type="character", canonical_form="林黛玉", first_chapter=1
            )
        )
        session.add(AliasRow(entity_id="e1", alias_form="林黛玉", frequency=5))
        session.add(
            TermDecisionRow(entity_id="e1", target_form="Lin Daiyu", version=1, auteur="nomenclature")
        )
        await session.commit()


async def test_ingest_stage_exposes_pause_points(engine, tmp_path: Path) -> None:
    checkpoints: list[int] = []
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    txt = tmp_path / "src.txt"
    txt.write_text("第一章 醒来\n林黛玉醒来。\n", encoding="utf-8")
    ctx = _ctx(
        session_factory,
        tmp_path,
        checkpoints,
        params={
            "path": str(txt),
            "work_id": "w-cp",
            "source_lang": "zh",
            "target_lang": "fr",
        },
    )
    await run_ingest_stage(ctx)
    assert checkpoints, "l'ingestion consulte la pause/arrêt entre ses phases"


async def test_audit_stage_exposes_pause_points(engine, tmp_path: Path) -> None:
    checkpoints: list[int] = []
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await _seed_work(session_factory)
    ctx = _ctx(session_factory, tmp_path, checkpoints)
    result = await run_audit_stage(ctx)
    assert checkpoints, "l'audit consulte la pause/arrêt à chaque palier de chapitre"
    assert result["work_id"] == "w-cp"


async def test_export_stage_exposes_pause_points(engine, tmp_path: Path) -> None:
    checkpoints: list[int] = []
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await _seed_work(session_factory)
    async with session_factory() as session:
        for i in (1, 2):
            session.add(
                Translation(
                    segment_id=f"w-cp.c{i:04d}.p00001",
                    attempt=1,
                    texte="Il vint.",
                    context_hash="h",
                    idempotency_key=f"k{i}",
                    model="m",
                    status="accepted",
                )
            )
        await session.commit()
    ctx = _ctx(session_factory, tmp_path, checkpoints, params={"glossary": False})
    result = await run_export_stage(ctx)
    assert checkpoints, "l'export consulte la pause/arrêt à chaque chapitre écrit"
    assert result["epub_path"]
    assert result["epub_artifact"]
    assert result["jsonl_artifact"]


async def test_export_stage_refuses_empty_export(
    engine, tmp_path: Path
) -> None:
    """Zero chapitre final : echec explicite, aucune ecriture (pas d'ecrasement)."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await _seed_work(session_factory)
    # Cause du cas mesure : tous les chapitres sont `stale` (invalidation delta).
    async with session_factory() as session:
        await session.execute(
            update(ChapterRow).where(ChapterRow.work_id == "w-cp").values(status="stale")
        )
        await session.commit()
    ctx = _ctx(session_factory, tmp_path, [], params={"glossary": True})
    out = tmp_path / "art" / "export"
    with pytest.raises(ValueError) as raised:
        await run_export_stage(ctx)
    message = str(raised.value)
    assert "Translate" in message
    assert "stale" in message
    assert not out.exists(), "l'echec ne cree meme pas le repertoire de sortie"
    assert not (out / "w-cp.epub").exists()
    assert not (out / "w-cp.jsonl").exists()

    # Une exportation valide anterieure n'est jamais detruite par une sortie vide.
    out.mkdir(parents=True, exist_ok=True)
    epub = out / "w-cp.epub"
    jsonl = out / "w-cp.jsonl"
    epub.write_bytes(b"valid-epub")
    jsonl.write_text("valid-jsonl\n", encoding="utf-8")
    with pytest.raises(ValueError):
        await run_export_stage(ctx)
    assert epub.read_bytes() == b"valid-epub"
    assert jsonl.read_text(encoding="utf-8") == "valid-jsonl\n"


async def test_bench_stage_exposes_pause_points(engine, tmp_path: Path) -> None:
    checkpoints: list[int] = []
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    await _seed_work(session_factory, chapters=2)
    ctx = _ctx(
        session_factory,
        tmp_path,
        checkpoints,
        params={"sample_size": 1, "probe_size": 0},
    )
    result = await run_bench_stage(ctx)
    assert checkpoints, "le banc d'essai consulte la pause/arrêt sur ses paliers"
    assert result["chapters_tested"] == 1
