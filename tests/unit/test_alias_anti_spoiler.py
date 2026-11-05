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


# --- D-4 : lien d'alias daté (révélation d'identité) — H3 étendu -------------


@settings(max_examples=200, derandomize=True, deadline=None)
@given(
    reveal=st.integers(min_value=2, max_value=30),
    chapter=st.integers(min_value=1, max_value=30),
)
def test_identity_reveal_link_never_leaks_before_its_date(reveal: int, chapter: int) -> None:
    """H3 étendu (D-4/D-1) : le lien `alias_of` daté ne fuite jamais avant sa date.

    « le vieux mendiant » (dès le ch1) est un alias de « l'Empereur » (révélé au
    chapitre `reveal`) : avant la révélation, les deux entités restent distinctes
    et la carte du mendiant ne contient ni l'identité ni les faits de l'Empereur ;
    à partir de la révélation (D-1 « reste »), le lien est **consommé** —
    l'identité est rendue et la fiche de l'Empereur amorce la fenêtre.
    """
    bible = Bible(
        work_id="w1",
        version=1,
        entities=[
            Entity(
                id="e_beggar",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="le vieux mendiant",
                first_chapter=1,
                revealed_at_chapter=1,
                alias_of="e_emperor",
                alias_of_from_chapter=reveal,
            ),
            Entity(
                id="e_emperor",
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form="l'Empereur",
                first_chapter=5,
                revealed_at_chapter=5,
            ),
        ],
        aliases=[
            Alias(entity_id="e_beggar", alias_form="le vieux mendiant", from_chapter=1),
            Alias(entity_id="e_emperor", alias_form="l'Empereur", from_chapter=5),
        ],
        facts=[
            CharacterFact(
                entity_id="e_emperor", fact="règne sur l'Empire", revealed_at_chapter=5
            ),
        ],
    )
    segment = Segment(
        id=f"w1.c{chapter:04d}.p00001",
        chapter_index=chapter,
        index=1,
        source_text="le vieux mendiant",
        source_hash=source_hash("le vieux mendiant"),
        char_count=16,
        type=SegmentType.NARRATION,
    )
    context = assemble_context(
        window=Window(work_id="w1", chapter_index=chapter, segments=(segment,)),
        bible=bible,
        alias_index=AliasIndex(
            [("le vieux mendiant", "e_beggar"), ("l'Empereur", "e_emperor")]
        ),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v4",
    )
    if chapter < reveal:
        assert context.present_entity_ids == ["e_beggar"]
        assert "l'Empereur" not in context.blocks[2], "identité jamais divulguée par la carte"
        assert "règne sur l'Empire" not in context.blocks[2], "faits de l'identité jamais attirés"
    else:
        # D-1 : à la révélation, le lien est consommé dans le rendu.
        assert "alias de l'Empereur" in context.blocks[2]
        if chapter >= 5:
            # La fiche de l'Empereur rejoint la fenêtre (index) — ses faits
            # restent bornés à leur propre date de révélation.
            assert context.present_entity_ids == ["e_beggar", "e_emperor"]
            assert "règne sur l'Empire" in context.blocks[2]
        else:
            assert context.present_entity_ids == ["e_beggar"]
            assert "règne sur l'Empire" not in context.blocks[2]
