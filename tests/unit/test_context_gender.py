"""Gender rendering (C-3), dated alias link (D-1) and directed matrix (P9).

Gender is a dated regime: a chapter's prompt never contains a
gender revealed later (anti-spoiler, invariant 3), and the fingerprint (`gv`)
changes if and only if the rendered line changes (invariant 6, without
over-invalidation).
"""

from __future__ import annotations

from factory.context.alias_index import AliasIndex
from factory.context.assembler import (
    Continuity,
    Window,
    assemble_context,
)
from factory.models.bible import (
    AddressRule,
    Alias,
    Bible,
    Entity,
    EntityType,
    PersonMarker,
    TermDecision,
)
from factory.models.ir import Segment, SegmentType, source_hash


def _window(text: str, chapter_index: int) -> Window:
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


def _bible(*, markers: tuple[PersonMarker, ...] = (), gender: str | None = None,
           gender_from: int | None = None, **extra: object) -> Bible:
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
                gender=gender,
                gender_from_chapter=gender_from,
            ),
            Entity(
                id="w1.e2",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="l'Empereur",
                first_chapter=1,
                revealed_at_chapter=1,
            ),
        ],
        aliases=[
            Alias(entity_id="w1.e1", alias_form="林黛玉", frequency=10),
            Alias(entity_id="w1.e2", alias_form="l'Empereur", frequency=8),
        ],
        decisions=[
            TermDecision(id="1", entity_id="w1.e1", target_form="Lin Daiyu", version=1),
            TermDecision(id="2", entity_id="w1.e2", target_form="l'Empereur", version=1),
        ],
        person_markers=list(markers),
        **extra,  # type: ignore[arg-type]
    )


_INDEX = AliasIndex([("林黛玉", "w1.e1"), ("l'Empereur", "w1.e2")])


def _assemble(bible: Bible, chapter: int, *, text: str = "林黛玉", **kwargs: object):
    return assemble_context(
        window=_window(text, chapter),
        bible=bible,
        alias_index=_INDEX,
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v5",
        **kwargs,  # type: ignore[arg-type]
    )


def test_gender_line_rendered_from_markers_with_pronouns() -> None:
    bible = _bible(
        markers=(
            PersonMarker(
                id=1,
                entity_id="w1.e1",
                kind="gender",
                form="她",
                chapter=1,
                gender="feminine",
                evidence="她拭去眼泪",
                version=1,
            ),
        )
    )
    ctx = _assemble(bible, 2)
    block = ctx.blocks[2]
    assert "gender: féminin - expected pronouns: elle, la, lui" in block


def test_gender_line_is_absent_before_the_regime_entry() -> None:
    """Anti-spoiler: a gender regime observed at chapter 10 does not enter at 5."""
    bible = _bible(
        markers=(
            PersonMarker(
                id=1,
                entity_id="w1.e1",
                kind="gender",
                form="她",
                chapter=10,
                gender="feminine",
                version=1,
            ),
        )
    )
    assert "gender:" not in _assemble(bible, 5).blocks[2]
    assert "gender: féminin" in _assemble(bible, 10).blocks[2]


def test_unknown_gender_renders_nothing() -> None:
    bible = _bible(
        markers=(
            PersonMarker(
                id=1,
                entity_id="w1.e1",
                kind="gender",
                form="ta",
                chapter=1,
                gender="unknown",
                version=1,
            ),
        )
    )
    assert "gender:" not in _assemble(bible, 2).blocks[2]


def test_gender_falls_back_to_the_entity_regime_without_markers() -> None:
    """Fallback (inheritance, direct constructions): the regime column, as of a date."""
    bible = _bible(gender="masculine", gender_from=3)
    assert "gender:" not in _assemble(bible, 2).blocks[2]
    assert "gender: masculin" in _assemble(bible, 3).blocks[2]


def test_human_erase_suppresses_the_regime_despite_the_column() -> None:
    """C-5: human erasure prevails over the column fallback (never re-decided)."""
    bible = _bible(
        gender="masculine",
        gender_from=1,
        markers=(
            PersonMarker(
                id=1,
                entity_id="w1.e1",
                kind="gender",
                form="他",
                chapter=1,
                gender="masculine",
                version=1,
                auteur="prepass",
            ),
            PersonMarker(
                id=2,
                entity_id="w1.e1",
                kind="gender",
                form="genre (webui)",
                chapter=2,
                gender=None,
                version=2,
                auteur="human",
            ),
        ),
    )
    assert "gender: masculin" in _assemble(bible, 1).blocks[2]
    assert "gender:" not in _assemble(bible, 2).blocks[2]


def test_gender_version_ref_changes_with_the_rendered_line() -> None:
    """`gv`: the hash changes if and only if the gender line changes."""
    base = _bible(
        markers=(
            PersonMarker(
                id=1,
                entity_id="w1.e1",
                kind="gender",
                form="她",
                chapter=1,
                gender="feminine",
                version=1,
            ),
        )
    )
    # Later observation (chapter 200): same rendering at chapter 2 -> same
    # fingerprint (no over-invalidation).
    later = _bible(
        markers=(
            PersonMarker(
                id=1,
                entity_id="w1.e1",
                kind="gender",
                form="她",
                chapter=1,
                gender="feminine",
                version=1,
            ),
            PersonMarker(
                id=2,
                entity_id="w1.e1",
                kind="gender",
                form="她",
                chapter=200,
                gender="feminine",
                version=2,
            ),
        )
    )
    h_base = _assemble(base, 2).context_hash
    assert _assemble(later, 2).context_hash == h_base
    # Explicit transition before the date: the regime changes -> fingerprint changes.
    flipped = _bible(
        markers=(
            PersonMarker(
                id=1,
                entity_id="w1.e1",
                kind="gender",
                form="她",
                chapter=1,
                gender="feminine",
                version=1,
            ),
            PersonMarker(
                id=2,
                entity_id="w1.e1",
                kind="gender",
                form="他",
                chapter=2,
                gender="masculine",
                version=1,
            ),
        )
    )
    assert _assemble(flipped, 2).context_hash != h_base


def test_identity_link_rendered_only_after_its_reveal() -> None:
    linked = _bible()
    linked.entities[0].alias_of = "w1.e2"
    linked.entities[0].alias_of_from_chapter = 50
    before = _assemble(linked, 30, text="林黛玉 l'Empereur")
    after = _assemble(linked, 50, text="林黛玉 l'Empereur")
    assert "identity:" not in before.blocks[2]
    assert "alias of l'Empereur" in after.blocks[2]
    # The link is not yet consumed: the fingerprint is that of the linkless case.
    bare = _bible()
    assert before.context_hash == _assemble(bare, 30, text="林黛玉 l'Empereur").context_hash
    assert after.context_hash != before.context_hash


def test_address_matrix_is_directed_with_level() -> None:
    bible = _bible(
        address_rules=[
            AddressRule(
                entity_a="w1.e1",
                entity_b="w1.e2",
                form="vous",
                niveau="respectueux",
                version=1,
            )
        ]
    )
    block = _assemble(bible, 2, text="林黛玉 l'Empereur").blocks[2]
    assert "ADDRESS MATRIX (A -> B" in block
    assert "- 林黛玉 → l'Empereur : vous (respectueux)" in block
    assert "↔" not in block


def test_address_matrix_level_absent_on_legacy_rows() -> None:
    bible = _bible(
        address_rules=[
            AddressRule(entity_a="w1.e1", entity_b="w1.e2", form="tu", version=1)
        ]
    )
    block = _assemble(bible, 2, text="林黛玉 l'Empereur").blocks[2]
    assert "- 林黛玉 → l'Empereur : tu" in block
