"""Tests de l'analyse de scène (rôle analyst) : messages, parsing, idempotence."""

from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from factory.context.alias_index import AliasIndex
from factory.context.assembler import Continuity, Window, assemble_context
from factory.models.bible import Bible
from factory.models.ir import Segment
from factory.models.translation import SceneAnalysis
from factory.translation import scene as scene_mod
from tests.helpers import build_stub_gateway, make_transport


def _context() -> object:
    seg = Segment(
        id="w1.c0002.p00001",
        chapter_index=2,
        index=1,
        source_text="林黛玉说话。",
        source_hash="h" * 64,
        char_count=6,
    )
    window = Window(work_id="w1", chapter_index=2, segments=(seg,))
    bible = Bible(work_id="w1", version=1)
    return assemble_context(
        window=window,
        bible=bible,
        alias_index=AliasIndex([]),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )


def test_scene_messages_include_context() -> None:
    ctx = _context()
    messages = scene_mod.build_scene_messages(ctx, "PROMPT_SCÈNE")
    assert messages[0] == {"role": "system", "content": "PROMPT_SCÈNE"}
    assert "FENÊTRE SOURCE" in messages[1]["content"]
    assert "林黛玉说话。" in messages[1]["content"]


def test_scene_to_text() -> None:
    scene = SceneAnalysis(
        register_info="martial",
        speakers=[],
        implicits=["sous-entendu"],
        risk_segments=["w1.c0002.p00001"],
    )
    text = scene_mod.scene_to_text(scene)
    assert "Registre : martial" in text
    assert "sous-entendu" in text
    assert "w1.c0002.p00001" in text


async def test_analyze_scene_parses(session: AsyncSession, tmp_path: Path) -> None:
    payload = json.dumps(
        {
            "register": "martial",
            "speakers": [{"segment_id": "w1.c0002.p00001", "entity": "林黛玉", "politeness": "tu"}],
            "implicits": ["x"],
            "references": [],
            "risk_segments": [],
        },
        ensure_ascii=False,
    )
    calls = 0

    def handler(model: str, body: dict) -> str:
        nonlocal calls
        calls += 1
        return payload

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    ctx = _context()
    analysis = await scene_mod.analyze_scene(
        gateway, session, ctx, scene_prompt="PROMPT", prompt_version="v1", analyst_model="m/analyst"
    )
    assert isinstance(analysis, SceneAnalysis)
    assert analysis.register_info == "martial"
    assert analysis.speakers[0].entity == "林黛玉"
    assert calls == 1


async def test_analyze_scene_idempotent(session: AsyncSession, tmp_path: Path) -> None:
    payload = json.dumps({"register": "mixed", "speakers": [], "implicits": []}, ensure_ascii=False)
    calls = 0

    def handler(model: str, body: dict) -> str:
        nonlocal calls
        calls += 1
        return payload

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    ctx = _context()
    await scene_mod.analyze_scene(
        gateway, session, ctx, scene_prompt="PROMPT", prompt_version="v1", analyst_model="m/analyst"
    )
    await scene_mod.analyze_scene(
        gateway, session, ctx, scene_prompt="PROMPT", prompt_version="v1", analyst_model="m/analyst"
    )
    assert calls == 1, "l'analyse de scène doit être mise en cache (idempotence)"
