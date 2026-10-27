"""Propriété anti-spoiler des alias et entités à date (V-4/H3, D-1)."""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from factory.context.alias_index import AliasIndex
from factory.context.assembler import Continuity, Window, assemble_context
from factory.models.bible import Alias, Bible, CharacterFact, Entity, EntityType
from factory.models.ir import Segment, SegmentType, source_hash


@settings(max_examples=200, derandomize=True, deadline=None)
@given(
    revealed=st.integers(min_value=2, max_value=30),
    chapter=st.integers(min_value=1, max_value=30),
)
def test_future_alias_is_never_rendered(revealed: int, chapter: int) -> None:
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="e1",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="Identité secrète",
                first_chapter=revealed,
                revealed_at_chapter=revealed,
            )
        ],
        aliases=[Alias(entity_id="e1", alias_form="Nom futur", from_chapter=revealed)],
        facts=[
            CharacterFact(entity_id="e1", fact="Révélation future", revealed_at_chapter=revealed)
        ],
    )
    segment = Segment(
        id=f"w1.c{chapter:04d}.p00001",
        chapter_index=chapter,
        index=1,
        source_text="Nom futur",
        source_hash=source_hash("Nom futur"),
        char_count=9,
        type=SegmentType.NARRATION,
    )
    context = assemble_context(
        window=Window(work_id="w1", chapter_index=chapter, segments=(segment,)),
        bible=bible,
        alias_index=AliasIndex([("Nom futur", "e1")]),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v4",
    )

    if chapter < revealed:
        assert context.present_entity_ids == []
        assert "Nom futur" not in context.blocks[2]
        assert "Identité secrète" not in context.blocks[2]
        assert "Révélation future" not in context.blocks[2]
    else:
        assert context.present_entity_ids == ["e1"]
        assert "Nom futur" in context.blocks[2]
        assert "Révélation future" in context.blocks[2]
