"""Budget de préfixe et noyau composite (D-8) ; troncature des résumés (D-7).

Le préfixe stable (guide + résumé de série + résumé d'œuvre + noyau) tient un
budget de tokens : la périphérie du noyau cède **en premier** (l'ordre composite
garde le cœur), puis les résumés — et chaque retrait est annoncé (jamais de
troncature silencieuse, A-8). Les résumés tronquent **par la tête** : la fin
(jamais la fin de l'arc) est conservée.
"""

from __future__ import annotations

from factory.context.alias_index import AliasIndex
from factory.context.assembler import (
    Continuity,
    Window,
    assemble_context,
)
from factory.models.bible import (
    Alias,
    Bible,
    Entity,
    EntityType,
    StyleGuide,
    Summary,
    TermDecision,
)
from factory.models.ir import Segment, SegmentType, source_hash


def _window(text: str = "texte sans entité", chapter_index: int = 2) -> Window:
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


def _bible(
    *,
    decisions: list[TermDecision],
    entities: list[Entity] | None = None,
    guide_text: str = "voix posée",
    work_summary: str | None = None,
    arc_count: int = 0,
) -> Bible:
    if entities is None:
        entities = [
            Entity(
                id=d.entity_id,
                work_id="w1",
                type=EntityType.CHARACTER,
                canonical_form=d.entity_id,
                first_chapter=1,
                revealed_at_chapter=1,
            )
            for d in decisions
        ]
    summaries = [
        Summary(
            work_id="w1",
            scope="chapter",
            ref_id=f"w1.c{i:04d}",
            text=f"résumé {i}",
            version=1,
        )
        for i in range(1, 3)
    ]
    summaries.extend(
        Summary(
            work_id="w1",
            scope="arc",
            ref_id=f"w1.a{i:02d}",
            text=f"résumé arc {i}",
            version=1,
        )
        for i in range(1, arc_count + 1)
    )
    if work_summary is not None:
        summaries.append(
            Summary(work_id="w1", scope="work", ref_id="w1", text=work_summary, version=1)
        )
    return Bible(
        work_id="w1",
        version=1,
        entities=entities,
        aliases=[
            Alias(entity_id=d.entity_id, alias_form=d.entity_id, frequency=1)
            for d in decisions
        ],
        decisions=decisions,
        style_guide=StyleGuide(work_id="w1", version=1, content={"voice": guide_text}),
        summaries=summaries,
    )


def _assemble(bible: Bible, **kwargs: object):
    return assemble_context(
        window=_window(),
        bible=bible,
        alias_index=AliasIndex([]),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v5",
        **kwargs,  # type: ignore[arg-type]
    )


def test_core_orders_protagonists_first_then_composite_score() -> None:
    """D-8 : `role == protagonist` d'abord, puis chapitres × poids du type."""
    decisions = [
        TermDecision(id=str(i), entity_id=f"e{i}", target_form=f"T{i}", version=1)
        for i in range(1, 4)
    ]
    entities = [
        Entity(
            id="e1",
            work_id="w1",
            type=EntityType.ITEM,
            canonical_form="e1",
            role="mention",
        ),
        Entity(
            id="e2",
            work_id="w1",
            type=EntityType.CHARACTER,
            canonical_form="e2",
            role="protagonist",
        ),
        Entity(
            id="e3",
            work_id="w1",
            type=EntityType.PLACE,
            canonical_form="e3",
            role="secondary",
        ),
    ]
    bible = _bible(decisions=decisions, entities=entities)
    bible.aliases = [
        Alias(entity_id="e1", alias_form="e1", frequency=3),
        Alias(entity_id="e2", alias_form="e2", frequency=1),
        Alias(entity_id="e3", alias_form="e3", frequency=4),
    ]
    prefix = _assemble(bible).stable_prefix
    assert prefix.index("- e2 → T2") < prefix.index("- e3 → T3") < prefix.index("- e1 → T1")


def test_core_lines_carry_alias_and_strategy() -> None:
    decisions = [
        TermDecision(
            id="1",
            entity_id="e1",
            target_form="T1",
            strategie="translittération pinyin",
            version=1,
        )
    ]
    bible = _bible(decisions=decisions)
    bible.aliases = [
        Alias(entity_id="e1", alias_form="e1", frequency=3),
        Alias(entity_id="e1", alias_form="forme B", frequency=2),
    ]
    prefix = _assemble(bible).stable_prefix
    assert "— alias : e1, forme B" in prefix
    assert "— stratégie : translittération pinyin" in prefix


def test_prefix_budget_drops_peripheral_core_and_says_so() -> None:
    """Dégradation visible : la périphérie cède, la note l'annonce (A-8)."""
    decisions = [
        TermDecision(id=str(i), entity_id=f"e{i:03d}", target_form=f"t{i:03d}", version=1)
        for i in range(1, 60)
    ]
    bible = _bible(decisions=decisions, guide_text="voix " + "posée " * 1000)
    ctx = _assemble(bible)
    assert "NOTE : noyau de bible réduit" in ctx.stable_prefix
    assert "budget de préfixe" in ctx.stable_prefix
    kept = ctx.stable_prefix.count("→")
    assert 0 < kept < 50
    # Déterministe : le même budget rend le même noyau.
    assert _assemble(bible).stable_prefix == ctx.stable_prefix


def test_budget_degradation_is_covered_exactly_by_the_hash() -> None:
    """Invariant 6 : le noyau **retenu** porte l'empreinte, ni plus ni moins.

    Sous budget dégradé, deux limites de noyau qui convergent vers le même
    noyau tenu rendent la même empreinte (pas de sur-invalidation) ; hors
    dégradation, la limite change le noyau rendu → l'empreinte change.
    """
    decisions = [
        TermDecision(id=str(i), entity_id=f"e{i:03d}", target_form=f"t{i:03d}", version=1)
        for i in range(1, 60)
    ]
    big = _bible(decisions=decisions, guide_text="voix " + "posée " * 1000)
    assert _assemble(big, core_limit=50).context_hash == _assemble(
        big, core_limit=55
    ).context_hash
    small = _bible(decisions=decisions, guide_text="voix posée")
    assert _assemble(small, core_limit=10).context_hash != _assemble(
        small, core_limit=50
    ).context_hash


def test_work_summary_budget_is_proportional_to_the_arc_count() -> None:
    text = "phrase de remplissage. " * 400
    one_arc = _bible(decisions=[], work_summary=text, arc_count=1)
    many_arcs = _bible(decisions=[], work_summary=text, arc_count=20)
    assert len(_assemble(many_arcs).work_summary) > len(_assemble(one_arc).work_summary)


def test_summary_truncation_keeps_the_end_of_the_arc() -> None:
    """D-7 : la troncature est **par la tête** — jamais la fin de l'arc."""
    text = "SENTINELLE. " + "milieu lointain. " * 400 + "Fin de l'arc."
    bible = _bible(decisions=[], work_summary=text, arc_count=1)
    ctx = _assemble(bible)
    assert ctx.work_summary.endswith("Fin de l'arc.")
    assert "SENTINELLE" not in ctx.work_summary
