"""Tests du rendu du contexte : guide de style structuré (R13/F9), version de
rendu dans l'empreinte (N3), préfixe-scène sans guide de style (R12/F10)."""

from __future__ import annotations

from factory.context.alias_index import AliasIndex
from factory.context.assembler import (
    CONTEXT_RENDER_VERSION,
    Continuity,
    Window,
    assemble_context,
)
from factory.models.bible import Bible, StyleGuide, Summary
from factory.models.ir import Segment


def _segment(index: int = 1) -> Segment:
    return Segment(
        id=f"w1.c0002.p{index:05d}",
        chapter_index=2,
        index=index,
        source_text="林黛玉说话。",
        source_hash=f"{index:064d}",
        char_count=6,
    )


def _bible(*, style: dict | None = None, work_summary: str = "") -> Bible:
    summaries = []
    if work_summary:
        summaries.append(
            Summary(work_id="w1", scope="work", ref_id="w1", text=work_summary, version=1)
        )
    return Bible(
        work_id="w1",
        version=1,
        style_guide=StyleGuide(work_id="w1", version=1, content=style) if style else None,
        summaries=summaries,
    )


def _context(bible: Bible) -> object:
    window = Window(work_id="w1", chapter_index=2, segments=(_segment(1),))
    return assemble_context(
        window=window,
        bible=bible,
        alias_index=AliasIndex([]),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/t",
        prompt_version="v1",
    )


# --- R13/F9 : guide de style structuré ---------------------------------------


def test_style_guide_renders_register_dict_as_lines() -> None:
    """`register_by_scene` est un dict : rendu en lignes, jamais en repr Python."""
    ctx = _context(
        _bible(
            style={
                "voice": "3e personne",
                "tense": "passé",
                "register_by_scene": {"dialogue": "vivant", "narration": "soutenu"},
            }
        )
    )
    block = ctx.style_guide
    assert "== GUIDE DE STYLE ==" in block
    assert "{'dialogue'" not in block
    assert '{"dialogue"' not in block
    assert "registres par scène :" in block
    assert "  - dialogue : vivant" in block
    assert "  - narration : soutenu" in block
    assert "voix : 3e personne" in block
    assert "temps : passé" in block


def test_style_guide_skips_empty_fields() -> None:
    ctx = _context(_bible(style={"voice": "voix", "chengyu": "", "poetry": ""}))
    assert "voix : voix" in ctx.style_guide
    assert "chengyu" not in ctx.style_guide
    assert "poésie" not in ctx.style_guide


def test_style_guide_without_guide() -> None:
    ctx = _context(_bible())
    assert ctx.style_guide == "== GUIDE DE STYLE ==\n(aucun guide de style)"


# --- N3 : la version de rendu entre dans l'empreinte ---------------------------


def test_context_hash_covers_render_version(monkeypatch) -> None:
    """Un changement de rendu change le `context_hash` (invariant 6)."""
    bible = _bible(style={"voice": "3e personne"})
    before = _context(bible).context_hash
    monkeypatch.setattr("factory.context.assembler.CONTEXT_RENDER_VERSION", CONTEXT_RENDER_VERSION + 1)
    after = _context(bible).context_hash
    assert before != after, "la version de rendu doit invalider l'empreinte"


# --- R12/F10 : préfixe-scène sans guide de style ------------------------------


def test_scene_prefix_excludes_style_guide() -> None:
    ctx = _context(
        _bible(
            style={"voice": "3e personne"},
            work_summary="Résumé de l'œuvre.",
        )
    )
    assert "GUIDE DE STYLE" not in ctx.scene_prefix
    assert "NOYAU DE LA BIBLE" in ctx.scene_prefix
    assert "Résumé de l'œuvre." in ctx.scene_prefix
    # Le préfixe stable (traducteur) garde, lui, le guide de style.
    assert "GUIDE DE STYLE" in ctx.stable_prefix
    assert ctx.stable_prefix.endswith(ctx.scene_prefix)
