"""Tests de l'analyse de scène (rôle analyst) : messages, parsing, idempotence."""

from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from factory.context.alias_index import AliasIndex
from factory.context.assembler import Continuity, Window, assemble_context
from factory.models.bible import Bible, StyleGuide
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


def test_scene_messages_exclude_style_guide() -> None:
    """R12/F10/F-4 : pas de guide complet, mais l'extrait voix/temps (F-4)."""
    from factory.models.bible import StyleGuide

    seg = Segment(
        id="w1.c0002.p00001",
        chapter_index=2,
        index=1,
        source_text="林黛玉说话。",
        source_hash="h" * 64,
        char_count=6,
    )
    window = Window(work_id="w1", chapter_index=2, segments=(seg,))
    bible = Bible(
        work_id="w1",
        version=1,
        style_guide=StyleGuide(work_id="w1", version=1, content={"voice": "3e personne"}),
    )
    ctx = assemble_context(
        window=window,
        bible=bible,
        alias_index=AliasIndex([]),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )
    user = scene_mod.build_scene_messages(ctx, "PROMPT_SCÈNE")[1]["content"]
    assert "GUIDE DE STYLE" not in user, "le guide complet reste hors du message de scène"
    assert "voix : 3e personne" in user, "F-4 : voix/temps dans le préfixe-scène"
    assert "NOYAU DE LA BIBLE" in user


def _context_variant(
    source_hash: str = "h" * 64,
    style_version: int | None = None,
    style_content: dict | None = None,
) -> object:
    seg = Segment(
        id="w1.c0002.p00001",
        chapter_index=2,
        index=1,
        source_text="林黛玉说话。",
        source_hash=source_hash,
        char_count=6,
    )
    window = Window(work_id="w1", chapter_index=2, segments=(seg,))
    bible = Bible(work_id="w1", version=style_version if style_version is not None else 1)
    if style_version is not None:
        bible = Bible(
            work_id="w1",
            version=style_version,
            style_guide=StyleGuide(
                work_id="w1",
                version=style_version,
                content=(
                    style_content
                    if style_content is not None
                    else {"voice": f"voix {style_version}"}
                ),
            ),
        )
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


def test_scene_key_stable_under_style_edit() -> None:
    """Une retouche du guide hors voix/temps ne re-paie pas l'analyse de scène.

    Le préfixe-scène ne porte pas le guide complet (R12/F10) : l'empreinte scène
    ignore donc les facettes absentes du message, alors que le `context_hash`
    (traduction) change bien.
    """
    a = _context_variant(style_version=1, style_content={"poetry": "rime"})
    b = _context_variant(style_version=2, style_content={"poetry": "vers libre"})
    assert a.context_hash != b.context_hash, "la traduction est invalidée (guide dans le préfixe stable)"
    assert scene_mod.scene_key(a, "m/analyst", scene_prompt="PROMPT") == scene_mod.scene_key(
        b, "m/analyst", scene_prompt="PROMPT"
    )


def test_scene_key_tracks_voice_tense_edit() -> None:
    """F-4 : voix/temps entrent dans le préfixe-scène — la retouche re-paie l'analyse.

    Le message de scène change : la clé doit changer (invariant 6). Le régime
    est **contenu** (l'empreinte du bloc rendu), pas la version agrégée.
    """
    a = _context_variant(style_version=1, style_content={"voice": "3e personne", "tense": "passé"})
    b = _context_variant(style_version=1, style_content={"voice": "1re personne", "tense": "passé"})
    assert scene_mod.scene_key(a, "m/analyst", scene_prompt="PROMPT") != scene_mod.scene_key(
        b, "m/analyst", scene_prompt="PROMPT"
    )


def test_scene_key_changes_with_window() -> None:
    """Garde-fou symétrique : un changement de fenêtre change la clé de scène."""
    a = _context_variant(source_hash="a" * 64)
    b = _context_variant(source_hash="b" * 64)
    assert scene_mod.scene_key(a, "m/analyst", scene_prompt="PROMPT") != scene_mod.scene_key(
        b, "m/analyst", scene_prompt="PROMPT"
    )


def test_scene_key_tracks_prompt_content() -> None:
    """Éditer `scene.md` en place re-joue l'analyse (§6.1, invariant 6)."""
    a = _context_variant(source_hash="a" * 64)
    assert scene_mod.scene_key(a, "m/analyst", scene_prompt="PROMPT") != scene_mod.scene_key(
        a, "m/analyst", scene_prompt="autre PROMPT"
    )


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
