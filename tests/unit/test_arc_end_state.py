"""End-of-arc state (D-7): seeding of parallel arcs (invariant 8).

The state is derived from the bible **at the end date of the previous arc** - never
from its translations - and injected into the arc block of the next arc. Anti-spoiler:
nothing revealed after the date enters it; its fingerprint (`arc_state`) changes if
and only if the rendered text changes.
"""

from __future__ import annotations

from factory.context.alias_index import AliasIndex
from factory.context.assembler import (
    ArcSummary,
    Continuity,
    Window,
    assemble_context,
)
from factory.models.bible import (
    AddressRule,
    Alias,
    Bible,
    CharacterFact,
    Entity,
    EntityType,
    TermDecision,
)
from factory.models.ir import Arc, Segment, SegmentType, source_hash

_ARC_1 = Arc(index=1, name="Arc 1", chapter_start=1, chapter_end=3)
_ARC_2 = Arc(index=2, name="Arc 2", chapter_start=4, chapter_end=6)


def _bible() -> Bible:
    return Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="w1.e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="林黛玉",
                first_chapter=1,
                revealed_at_chapter=1,
                gender="feminine",
                role="protagonist",
            ),
            Entity(
                id="w1.e2",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="l'Empereur",
                first_chapter=2,
                revealed_at_chapter=2,
            ),
        ],
        aliases=[
            Alias(entity_id="w1.e1", alias_form="林黛玉", from_chapter=1, to_chapter=6, frequency=6),
            Alias(entity_id="w1.e2", alias_form="l'Empereur", from_chapter=2, to_chapter=6, frequency=5),
        ],
        decisions=[
            TermDecision(id="1", entity_id="w1.e1", target_form="Lin Daiyu", version=1),
            TermDecision(id="2", entity_id="w1.e2", target_form="l'Empereur", version=1),
        ],
        facts=[
            CharacterFact(entity_id="w1.e1", fact="héroïne", revealed_at_chapter=1),
            CharacterFact(entity_id="w1.e2", fact="règne sur l'Empire", revealed_at_chapter=2),
            CharacterFact(entity_id="w1.e2", fact="meurt", revealed_at_chapter=5),
        ],
        address_rules=[
            AddressRule(
                entity_a="w1.e1",
                entity_b="w1.e2",
                form="vous",
                niveau="honorifique",
                version=1,
            )
        ],
    )


def _window(chapter_index: int, text: str) -> Window:
    seg = Segment(
        id=f"w1.c{chapter_index:04d}.p00001",
        chapter_index=chapter_index,
        index=1,
        source_text=text,
        source_hash=source_hash(text),
        char_count=len(text),
        type=SegmentType.NARRATION,
    )
    return Window(work_id="w1", chapter_index=chapter_index, segments=(seg,))


def _assemble(bible: Bible, chapter: int, *, text: str = "texte sans entité", **kwargs: object):
    return assemble_context(
        window=_window(chapter, text),
        bible=bible,
        alias_index=AliasIndex([("林黛玉", "w1.e1"), ("l'Empereur", "w1.e2")]),
        arc=_ARC_2 if chapter >= 4 else _ARC_1,
        arc_summary=ArcSummary(ref="w1.a02", version=1, text="résumé arc 2"),
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v5",
        **kwargs,  # type: ignore[arg-type]
    )


def test_end_of_arc_state_amorces_the_next_arc() -> None:
    ctx = _assemble(_bible(), 4, prev_arc=_ARC_1)
    block = ctx.blocks[1]
    assert "END STATE OF PREVIOUS ARC (through chapter 3)" in block
    assert "- 林黛玉 → Lin Daiyu (character)" in block
    assert "genre : féminin" in block
    assert "fact: héroïne" in block
    assert "fact: règne sur l'Empire" in block
    assert "Address matrix:" in block
    assert "林黛玉 → l'Empereur : vous (honorifique)" in block


def test_end_of_arc_state_never_leaks_post_arc_revelations() -> None:
    """Anti-spoiler: the fact revealed at chapter 5 does not enter the state at 3."""
    ctx = _assemble(_bible(), 4, prev_arc=_ARC_1)
    assert "fact: meurt" not in ctx.blocks[1]


def test_state_is_absent_without_a_previous_arc() -> None:
    ctx = _assemble(_bible(), 2, prev_arc=None)
    assert "END STATE OF PREVIOUS ARC" not in ctx.blocks[1]


def test_arc_state_ref_covers_exactly_the_rendered_state() -> None:
    base = _bible()
    h_base = _assemble(base, 4, prev_arc=_ARC_1).context_hash
    # Without a previous arc: the key does not exist.
    assert _assemble(base, 4, prev_arc=None).context_hash != h_base
    # Visible change in the state (fact as of a date) -> fingerprint changes.
    edited = _bible()
    edited.facts[0].fact = "héroïne rebelle"
    assert _assemble(edited, 4, prev_arc=_ARC_1).context_hash != h_base
    # Invisible change in the state (fact revealed after the date) -> equality.
    later = _bible()
    later.facts.append(
        CharacterFact(entity_id="w1.e1", fact="secret", revealed_at_chapter=9)
    )
    assert _assemble(later, 4, prev_arc=_ARC_1).context_hash == h_base
