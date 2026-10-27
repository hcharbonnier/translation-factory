"""Couverture du context_hash par les données rendues (V-3/H4, A-1/A-2)."""

from __future__ import annotations

from factory.context.alias_index import AliasIndex
from factory.context.assembler import ArcSummary, Continuity, Window, assemble_context
from factory.models.bible import Alias, Bible, Entity, EntityType, Summary, TermDecision
from factory.models.ir import Segment, SegmentType, source_hash


def _window(text: str = "Alice") -> Window:
    segment = Segment(
        id="w1.c0001.p00001",
        chapter_index=1,
        index=1,
        source_text=text,
        source_hash=source_hash(text),
        char_count=len(text),
        type=SegmentType.NARRATION,
    )
    return Window(work_id="w1", chapter_index=1, segments=(segment,))


def _bible() -> Bible:
    return Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(id="e1", work_id="w1", type=EntityType.CHARACTER, canonical_form="Alice"),
            Entity(id="e2", work_id="w1", type=EntityType.PLACE, canonical_form="Lake"),
        ],
        aliases=[
            Alias(entity_id="e1", alias_form="Alice", frequency=20),
            Alias(entity_id="e2", alias_form="Lake", frequency=10),
        ],
        decisions=[
            TermDecision(id="d1", entity_id="e1", target_form="Alicia", version=1),
            TermDecision(id="d2", entity_id="e2", target_form="Lac", version=1),
        ],
        summaries=[
            Summary(work_id="w1", scope="work", ref_id="w1", text="Le héros part.", version=1)
        ],
    )


def _assemble(
    bible: Bible,
    *,
    arc_summary: ArcSummary | None = None,
    continuity: Continuity | None = None,
    aliases: list[tuple[str, str]] | None = None,
    core_limit: int = 50,
):
    return assemble_context(
        window=_window(),
        bible=bible,
        alias_index=AliasIndex(aliases if aliases is not None else [("Alice", "e1"), ("Lake", "e2")]),
        arc=None,
        arc_summary=arc_summary,
        continuity=continuity or Continuity(),
        translator_model="m/translator",
        prompt_version="v4",
        core_limit=core_limit,
    )


def test_arc_summary_text_change_changes_hash_at_same_version() -> None:
    bible = _bible()
    before = _assemble(bible, arc_summary=ArcSummary(ref="w1.a00", version=1, text="Le héros part."))
    after = _assemble(bible, arc_summary=ArcSummary(ref="w1.a00", version=1, text="Le héros reste."))
    assert before.blocks[1] != after.blocks[1]
    assert before.context_hash != after.context_hash


def test_work_summary_text_change_changes_hash_at_same_version() -> None:
    before_bible = _bible()
    after_bible = _bible().model_copy(
        update={
            "summaries": [
                Summary(work_id="w1", scope="work", ref_id="w1", text="Le héros reste.", version=1)
            ]
        }
    )
    before = _assemble(before_bible)
    after = _assemble(after_bible)
    assert before.stable_prefix != after.stable_prefix
    assert before.context_hash != after.context_hash


def test_previous_summary_text_change_changes_hash_at_same_version() -> None:
    bible = _bible()
    before = _assemble(
        bible,
        continuity=Continuity(
            prev_summary_ref="w1.c0000", prev_summary_version=1, prev_summary_text="Avant."
        ),
    )
    after = _assemble(
        bible,
        continuity=Continuity(
            prev_summary_ref="w1.c0000", prev_summary_version=1, prev_summary_text="Après."
        ),
    )
    assert before.blocks[3] != after.blocks[3]
    assert before.context_hash != after.context_hash


def test_alias_added_to_present_entity_changes_hash() -> None:
    bible = _bible()
    before = _assemble(bible)
    aliases = [("Alice", "e1"), ("Al", "e1"), ("Lake", "e2")]
    after_bible = _bible().model_copy(
        update={"aliases": [*bible.aliases, Alias(entity_id="e1", alias_form="Al", frequency=3)]}
    )
    after = _assemble(after_bible, aliases=aliases)
    assert before.blocks[2] != after.blocks[2]
    assert before.context_hash != after.context_hash


def test_core_decision_change_changes_hash_at_fixed_bible_version() -> None:
    before_bible = _bible().model_copy(update={"decisions": []})
    after_bible = _bible()
    before = _assemble(before_bible)
    after = _assemble(after_bible)
    assert before.stable_prefix != after.stable_prefix
    assert before.context_hash != after.context_hash


def test_core_limit_is_applied_to_render_and_hash() -> None:
    bible = _bible()
    limited = _assemble(bible, core_limit=1)
    unlimited = _assemble(bible, core_limit=2)
    assert limited.stable_prefix.count("→") == 1
    assert unlimited.stable_prefix.count("→") == 2
    assert limited.context_hash != unlimited.context_hash
