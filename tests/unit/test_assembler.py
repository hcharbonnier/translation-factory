"""Tests de l'assemblage de contexte (invariant 3 : déterministe) et du context_hash."""

from __future__ import annotations

from factory.context.alias_index import AliasIndex
from factory.context.assembler import Continuity, Window, assemble_context
from factory.models.bible import (
    AddressRule,
    Alias,
    Bible,
    CharacterFact,
    Entity,
    EntityType,
    StyleGuide,
    Summary,
    TermDecision,
)
from factory.models.ir import Arc, Segment, source_hash


def _bible() -> Bible:
    return Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(id="w1.e1", work_id="w1", type=EntityType.CHARACTER, canonical_form="林黛玉"),
            Entity(id="w1.e2", work_id="w1", type=EntityType.PLACE, canonical_form="洛阳城"),
        ],
        aliases=[
            Alias(entity_id="w1.e1", alias_form="林黛玉", frequency=10),
            Alias(entity_id="w1.e2", alias_form="洛阳城", frequency=5),
        ],
        decisions=[
            TermDecision(id="1", entity_id="w1.e1", target_form="Lin Daiyu", version=1),
            TermDecision(id="2", entity_id="w1.e2", target_form="Luoyang (ville)", version=1),
        ],
        facts=[
            CharacterFact(entity_id="w1.e1", fact="héroïne", revealed_at_chapter=1),
            CharacterFact(entity_id="w1.e1", fact="devient maître", revealed_at_chapter=5),
        ],
        address_rules=[
            AddressRule(entity_a="w1.e1", entity_b="w1.e2", form="tu", version=1),
        ],
        style_guide=StyleGuide(work_id="w1", version=1, content={"voice": "3e personne"}),
        summaries=[
            Summary(work_id="w1", scope="chapter", ref_id="w1.c0001", text="résumé ch1", version=1),
        ],
    )


def _window(text: str, chapter_index: int = 2) -> Window:
    seg = Segment(
        id=f"w1.c{chapter_index:04d}.p00001",
        chapter_index=chapter_index,
        index=1,
        source_text=text,
        source_hash=source_hash(text),
        char_count=len(text),
    )
    return Window(work_id="w1", chapter_index=chapter_index, segments=(seg,))


def _index() -> AliasIndex:
    return AliasIndex([("林黛玉", "w1.e1"), ("洛阳城", "w1.e2")])


def test_five_blocks_built() -> None:
    ctx = assemble_context(
        window=_window("林黛玉来到洛阳城。"),
        bible=_bible(),
        alias_index=_index(),
        arc=Arc(index=1, chapter_start=1, chapter_end=10),
        arc_summary="arc résumé",
        continuity=Continuity(prev_summary_text="résumé ch1"),
        translator_model="m/translator",
        prompt_version="v1",
    )
    assert len(ctx.blocks) == 5
    assert "GUIDE DE STYLE" in ctx.blocks[0]
    assert "NOYAU DE LA BIBLE" in ctx.blocks[0]
    assert "ARC" in ctx.blocks[1]
    assert "ENTITÉS PRÉSENTES" in ctx.blocks[2]
    assert "CONTINUITÉ" in ctx.blocks[3]
    assert "FENÊTRE SOURCE" in ctx.blocks[4]


def test_present_entities_detected() -> None:
    ctx = assemble_context(
        window=_window("林黛玉来到洛阳城。"),
        bible=_bible(),
        alias_index=_index(),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )
    assert ctx.present_entity_ids == ["w1.e1", "w1.e2"]
    assert "Lin Daiyu" in ctx.blocks[2]
    assert "Luoyang (ville)" in ctx.blocks[2]


def test_context_hash_deterministic() -> None:
    kwargs = dict(
        bible=_bible(),
        alias_index=_index(),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )
    h1 = assemble_context(window=_window("林黛玉。"), **kwargs).context_hash
    h2 = assemble_context(window=_window("林黛玉。"), **kwargs).context_hash
    assert h1 == h2
    assert len(h1) == 64


def test_context_hash_changes_with_translator_reasoning() -> None:
    """Invariant 6 : l'identifiant effectif du rôle (modèle + raisonnement) entre
    dans `context_hash` — changer `thinking`/`reasoning_effort` invalide et
    re-traduit."""
    kwargs = dict(
        bible=_bible(),
        alias_index=_index(),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )
    h1 = assemble_context(window=_window("林黛玉。"), **kwargs).context_hash
    kwargs["translator_model"] = "m/translator|thinking:on|effort:xhigh"
    h2 = assemble_context(window=_window("林黛玉。"), **kwargs).context_hash
    assert h1 != h2


def test_context_hash_changes_with_window() -> None:
    kwargs = dict(
        bible=_bible(),
        alias_index=_index(),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )
    h1 = assemble_context(window=_window("林黛玉。"), **kwargs).context_hash
    h2 = assemble_context(window=_window("林黛玉说话。"), **kwargs).context_hash
    assert h1 != h2


def test_context_hash_changes_with_bible_version() -> None:
    bible = _bible()
    bible2 = bible.model_copy(deep=True)
    bible2.version = 2
    kwargs = dict(
        alias_index=_index(),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )
    h1 = assemble_context(window=_window("林黛玉。"), bible=bible, **kwargs).context_hash
    h2 = assemble_context(window=_window("林黛玉。"), bible=bible2, **kwargs).context_hash
    assert h1 != h2


def test_context_hash_changes_with_continuity() -> None:
    kwargs = dict(
        bible=_bible(),
        alias_index=_index(),
        arc=None,
        arc_summary=None,
        translator_model="m/translator",
        prompt_version="v1",
    )
    h1 = assemble_context(window=_window("林黛玉。"), continuity=Continuity(), **kwargs).context_hash
    h2 = assemble_context(
        window=_window("林黛玉。"),
        continuity=Continuity(last_translated=(("w1.c0001.p00001", "bonjour"),)),
        **kwargs,
    ).context_hash
    assert h1 != h2


def test_facts_a_date_filtered() -> None:
    # Au chapitre 2, seul le fait révélé au ch1 est divulgué (pas celui du ch5).
    ctx = assemble_context(
        window=_window("林黛玉。", chapter_index=2),
        bible=_bible(),
        alias_index=_index(),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )
    assert "héroïne" in ctx.blocks[2]
    assert "devient maître" not in ctx.blocks[2]


def test_facts_revealed_later_included() -> None:
    ctx = assemble_context(
        window=_window("林黛玉。", chapter_index=5),
        bible=_bible(),
        alias_index=_index(),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )
    assert "héroïne" in ctx.blocks[2]
    assert "devient maître" in ctx.blocks[2]


def test_stable_prefix_excludes_window() -> None:
    # Le préfixe stable ne dépend pas de la fenêtre (pour le prompt caching).
    kwargs = dict(
        bible=_bible(),
        alias_index=_index(),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )
    p1 = assemble_context(window=_window("林黛玉。"), **kwargs).stable_prefix
    p2 = assemble_context(window=_window("texte totalement différent"), **kwargs).stable_prefix
    assert p1 == p2
