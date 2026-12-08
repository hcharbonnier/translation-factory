"""Budget de préfixe et noyau composite (D-8) ; troncature des résumés (D-7).

Le préfixe stable (guide + résumé de série + résumé d'œuvre + noyau) tient un
budget de tokens : la périphérie du noyau cède **en premier** (l'ordre composite
garde le cœur), puis les résumés — et chaque retrait est annoncé (jamais de
troncature silencieuse, A-8). Les résumés tronquent **par la tête** : la fin
(jamais la fin de l'arc) est conservée.
"""

from __future__ import annotations

import pytest

from factory.context.alias_index import AliasIndex
from factory.context.assembler import (
    PREFIX_BUDGET_TOKENS,
    PRIOR_MIN_CHARS,
    Continuity,
    Window,
    assemble_context,
)
from factory.languages import truncate_head
from factory.llm.tokens import estimate_tokens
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
from factory.models.relations import RelationKind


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
    prior_summary: str | None = None,
    prior_kind: RelationKind | None = RelationKind.SEQUEL,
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
        prior_summary=(
            Summary(
                work_id="w0",
                scope="work",
                ref_id="w0",
                text=prior_summary,
                version=1,
            )
            if prior_summary is not None
            else None
        ),
        prior_kind=prior_kind if prior_summary is not None else None,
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


# --- Plancher du résumé de série (fix 08/12/2026) ------------------------------


def _prior_text(length: int) -> str:
    """Résumé de série réaliste : phrases latines séparées, longueur exacte."""
    unit = "Le tome precedent raconte une longue histoire. "
    return (unit * (length // len(unit) + 1))[:length]


#: Guide de style qui sature le préfixe sans dépasser le budget après repli :
#: ~3000 tokens de guide, résumés d'œuvre et de série encore à plein.
_SATURATED_GUIDE = "voix posee " * 545


@pytest.mark.parametrize("prior_len", [729, 1500, 3047])
def test_prior_summary_keeps_a_usable_minimum_under_saturated_prefix(
    prior_len: int,
) -> None:
    """Un résumé de série présent ne descend jamais sous son plancher utilisable.

    L'ancien repli partagé laissait 104 à 183 caractères visibles (recalage sur
    une fin de phrase) pour des résumés de 729 à 3047 caractères. Le plancher
    `PRIOR_MIN_CHARS` réserve la place : le résumé d'œuvre cède avant lui.
    """
    prior = _prior_text(prior_len)
    work = _prior_text(2000)
    bible = _bible(
        decisions=[],
        guide_text=_SATURATED_GUIDE,
        work_summary=work,
        prior_summary=prior,
    )
    ctx = _assemble(bible)

    expected = min(PRIOR_MIN_CHARS, prior_len)
    assert len(ctx.prior_work_summary) >= expected
    if prior_len >= PRIOR_MIN_CHARS:
        assert len(ctx.prior_work_summary) >= PRIOR_MIN_CHARS
    # Le résumé d'œuvre cède **en premier**, et plus que le résumé de série.
    assert len(ctx.work_summary) < len(work)
    assert len(ctx.work_summary) <= len(ctx.prior_work_summary)
    # Ordre de dégradation explicite : les deux notes, l'œuvre avant la série.
    prefix = ctx.blocks[0]
    assert "résumé de l'œuvre tronqué" in prefix
    if len(ctx.prior_work_summary) < len(prior):
        assert prefix.index("résumé de l'œuvre tronqué") < prefix.index(
            "résumé de série tronqué"
        )
    else:
        # Résumé plus court que le plancher : conservé entier, donc pas de note.
        assert "résumé de série tronqué" not in prefix
    # Le préfixe total reste borné (réservation comprise).
    assert estimate_tokens(prefix) <= PREFIX_BUDGET_TOKENS


def test_prior_summary_short_is_never_collapsed() -> None:
    """Régression : un résumé de 729 caractères n'est plus réduit à 104 à 183."""
    prior = _prior_text(729)
    # Reproduction de l'ancien défaut : la coupe partagée à 200 caractères.
    old = truncate_head(prior, 200)[0]
    assert 0 < len(old) < 200, "l'ancien repli doit reproduire l'effondrement"

    bible = _bible(
        decisions=[],
        guide_text=_SATURATED_GUIDE,
        work_summary=_prior_text(2000),
        prior_summary=prior,
    )
    ctx = _assemble(bible)
    # Sous le plancher, un résumé court est conservé **entier**.
    assert ctx.prior_work_summary == prior


def test_truncate_head_minimum_falls_back_to_a_hard_tail() -> None:
    """Le plancher ne se perd pas dans le recalage sur une fin de phrase."""
    text = "A" * 3000 + ". " + "B" * 990
    without_floor = truncate_head(text, 1000)[0]
    assert len(without_floor) < 1000, "le recalage doit mordre sous le plancher"
    kept, removed = truncate_head(text, 1000, min_chars=1000)
    assert len(kept) >= 1000
    assert removed == len(text) - len(kept)
    assert kept.endswith("B" * 990)


def test_truncate_head_minimum_is_clamped_to_the_limit() -> None:
    text = "mot " * 1000
    kept, _ = truncate_head(text, 50, min_chars=10_000)
    assert len(kept) <= 50
