"""Tests du rendu du contexte : guide de style structuré (R13/F9), version de
rendu dans l'empreinte (N3), préfixe-scène sans guide complet — extrait
voix/temps (R12/F10, F-4)."""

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


def _bible(*, style: dict | None = None, work_summary: str = "", style_version: int = 1) -> Bible:
    summaries = []
    if work_summary:
        summaries.append(
            Summary(work_id="w1", scope="work", ref_id="w1", text=work_summary, version=1)
        )
    return Bible(
        work_id="w1",
        version=style_version,
        style_guide=StyleGuide(work_id="w1", version=style_version, content=style) if style else None,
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


# --- R12/F10 + F-4 : préfixe-scène, guide réduit à voix/temps ------------------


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
    # Le préfixe stable (traducteur) garde, lui, le guide de style complet.
    assert "GUIDE DE STYLE" in ctx.stable_prefix
    # Le préfixe-scène = extrait voix/temps + le corps du préfixe stable, moins
    # les blocs réservés au traducteur : la convention horaire (universelle)
    # reste hors du message de scène.
    assert ctx.time_block
    assert ctx.time_block in ctx.stable_prefix
    assert ctx.time_block not in ctx.scene_prefix
    stable_body = ctx.stable_prefix.split("\n\n", 1)[1]
    expected_scene_body = stable_body.removesuffix(f"\n\n{ctx.time_block}")
    assert ctx.scene_prefix.endswith(expected_scene_body)


def test_scene_prefix_carries_voice_tense_extract() -> None:
    """F-4 : `voice`/`tense` entrent dans le préfixe-scène (au moins)."""
    ctx = _context(_bible(style={"voice": "3e personne", "tense": "passé", "poetry": "rime"}))
    assert "== VOIX ET TEMPS DU RÉCIT ==" in ctx.scene_prefix
    assert "voix : 3e personne" in ctx.scene_prefix
    assert "temps : passé" in ctx.scene_prefix
    assert "rime" not in ctx.scene_prefix, "les autres facettes restent hors du préfixe-scène"
    assert "rime" in ctx.style_guide, "le guide complet reste au traducteur et au juge"


def test_scene_prefix_voice_tense_block_is_omitted_when_absent() -> None:
    ctx = _context(_bible(style={"poetry": "rime"}))
    assert "VOIX ET TEMPS DU RÉCIT" not in ctx.scene_prefix
    assert ctx.scene_prefix, "le reste du préfixe-scène est intact"


def test_scene_hash_covers_voice_tense_content() -> None:
    """F-4 : retoucher `voice` change le message de scène → nouvelle empreinte.

    Régime contenu (comme les citations hachées) : c'est le bloc **rendu** qui
    entre dans la clé, pas la version agrégée du guide.
    """
    before = _context(_bible(style={"voice": "3e personne", "tense": "passé"}))
    edited = _context(_bible(style={"voice": "1re personne", "tense": "passé"}))
    assert before.scene_hash != edited.scene_hash, "le message de scène a changé"
    same = _context(_bible(style={"voice": "3e personne", "tense": "passé"}))
    assert before.scene_hash == same.scene_hash, "empreinte stable à message égal"


def test_scene_hash_ignores_style_facets_outside_the_message() -> None:
    """R12/F10 préservé : les facettes hors voix/temps ne re-paient pas l'analyse."""
    before = _context(_bible(style={"voice": "3e personne", "poetry": "rime"}, style_version=1))
    edited = _context(
        _bible(style={"voice": "3e personne", "poetry": "vers libre"}, style_version=2)
    )
    assert before.scene_hash == edited.scene_hash, "message de scène identique"
    assert before.context_hash != edited.context_hash, (
        "la traduction reste invalidée (guide dans le préfixe stable)"
    )
