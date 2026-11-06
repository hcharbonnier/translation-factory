"""Tests de l'assemblage de contexte (invariant 3 : déterministe) et du context_hash."""

from __future__ import annotations

from factory.context.alias_index import AliasIndex
from factory.context.assembler import (
    WORK_SUMMARY_CHARS,
    ArcSummary,
    Continuity,
    Window,
    assemble_context,
    effective_translator,
    is_hard_window,
)
from factory.llm.roles import RoleConfig
from factory.models.bible import (
    AddressRule,
    Alias,
    Bible,
    CharacterFact,
    Entity,
    EntityRelation,
    EntityType,
    RelationEvidence,
    SegmentRisk,
    StyleGuide,
    Summary,
    TermDecision,
)
from factory.models.ir import Arc, Segment, SegmentType, source_hash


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


def _window(text: str, chapter_index: int = 2, seg_type: SegmentType = SegmentType.NARRATION) -> Window:
    seg = Segment(
        id=f"w1.c{chapter_index:04d}.p00001",
        chapter_index=chapter_index,
        index=1,
        source_text=text,
        source_hash=source_hash(text),
        char_count=len(text),
        type=seg_type,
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
        arc_summary=ArcSummary(ref="w1.a00", version=1, text="arc résumé"),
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
        continuity=Continuity(last_translated=(("w1.c0001.p00001", "bonjour", True),)),
        **kwargs,
    ).context_hash
    assert h1 != h2


def test_source_fallback_is_labelled_not_presented_as_translated() -> None:
    """F-8 : le repli sur la source est étiqueté « source non traduite »."""
    ctx = assemble_context(
        window=_window("林黛玉。"),
        bible=_bible(),
        alias_index=_index(),
        arc=None,
        arc_summary=None,
        continuity=Continuity(
            last_translated=(
                ("w1.c0001.p00001", "texte source non traduit", False),
                ("w1.c0001.p00002", "ligne traduite", True),
            )
        ),
        translator_model="m/translator",
        prompt_version="v1",
    )
    block = ctx.blocks[3]
    assert "[w1.c0001.p00001] (source non traduite) texte source non traduit" in block
    assert "[w1.c0001.p00002] ligne traduite" in block
    assert "(source non traduite) ligne traduite" not in block


def test_verbatim_is_omitted_at_first_passage() -> None:
    """F-8 : au premier passage (rien de traduit avant la fenêtre), pas de verbatim.

    Du source nu n'aide pas la continuité de style : la section entière est
    omise, jamais affichée — même étiquetée.
    """
    ctx = assemble_context(
        window=_window("林黛玉。"),
        bible=_bible(),
        alias_index=_index(),
        arc=None,
        arc_summary=None,
        continuity=Continuity(
            last_translated=(
                ("w1.c0001.p00001", "texte source non traduit", False),
                ("w1.c0001.p00002", "autre source nu", False),
            )
        ),
        translator_model="m/translator",
        prompt_version="v1",
    )
    block = ctx.blocks[3]
    assert "== CONTINUITÉ ==" in block
    assert "Dernières lignes traduites" not in block
    assert "texte source non traduit" not in block
    assert "autre source nu" not in block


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


def test_repere_block_shows_relations_and_risks() -> None:
    """C2.2 : relations et risques du pré-passe dans les repères (bloc entités)."""
    bible = _bible()
    bible.relations = [
        EntityRelation(
            subject_id="w1.e1",
            object_id="w1.e2",
            relation="maître",
            evidence=[
                RelationEvidence(chapter=1, quote="« son maître »"),
                RelationEvidence(chapter=7, quote="« révélation future »"),
            ],
            from_chapter=1,
            version=1,
        )
    ]
    bible.risks = [
        SegmentRisk(
            segment_id="w1.c0002.p00001", note="jeu de mots", chapter_index=2, version=1
        )
    ]
    ctx = assemble_context(
        window=_window("林黛玉来到洛阳城。"),
        bible=bible,
        alias_index=_index(),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )
    block = ctx.blocks[2]
    # blocks[2] reste le bloc entités (consommé par repair.build_repair_messages).
    assert "ENTITÉS PRÉSENTES" in block
    assert "REPÈRES DE TRADUCTION" in block
    assert "林黛玉 → 洛阳城 : maître" in block
    assert "(dès le chapitre 1)" in block
    assert "son maître" in block
    assert "[w1.c0002.p00001] risque : jeu de mots" in block
    # Invariant 3 : la citation du chapitre 7 n'entre pas dans la fenêtre ch. 2.
    assert "révélation future" not in block


def test_repere_block_empty_marker() -> None:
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
    assert "(aucun repère)" in ctx.blocks[2]


def test_context_hash_changes_with_relation_version() -> None:
    """Invariant 6 : une ref (subject, object, version) change → hash change."""
    kwargs = dict(
        alias_index=_index(),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )
    b1, b2 = _bible(), _bible()
    b1.relations = [
        EntityRelation(subject_id="w1.e1", object_id="w1.e2", relation="maître", version=1)
    ]
    b2.relations = [
        EntityRelation(subject_id="w1.e1", object_id="w1.e2", relation="ancien maître", version=2)
    ]
    h1 = assemble_context(window=_window("林黛玉来到洛阳城。"), bible=b1, **kwargs).context_hash
    h2 = assemble_context(window=_window("林黛玉来到洛阳城。"), bible=b2, **kwargs).context_hash
    assert h1 != h2


def test_context_hash_changes_with_fact_version() -> None:
    """Invariant 6 : un fait ajouté ou révisé change le hash (refs `fv`)."""
    kwargs = dict(
        alias_index=_index(),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )
    b1, b2 = _bible(), _bible()
    b1.facts = [CharacterFact(entity_id="w1.e1", fact="origine inconnue", revealed_at_chapter=1)]
    b2.facts = [
        CharacterFact(entity_id="w1.e1", fact="origine inconnue", revealed_at_chapter=1),
        CharacterFact(
            entity_id="w1.e1", fact="origine révélée", revealed_at_chapter=2, version=2
        ),
    ]
    h1 = assemble_context(window=_window("林黛玉来到洛阳城。"), bible=b1, **kwargs).context_hash
    h2 = assemble_context(window=_window("林黛玉来到洛阳城。"), bible=b2, **kwargs).context_hash
    assert h1 != h2


def test_context_hash_changes_with_relation_evidence() -> None:
    """Invariant 6 : une citation de preuve révélée change le hash (hachée)."""
    kwargs = dict(
        alias_index=_index(),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )
    b1, b2 = _bible(), _bible()
    b1.relations = [
        EntityRelation(
            subject_id="w1.e1",
            object_id="w1.e2",
            relation="maître",
            version=1,
            evidence=[RelationEvidence(chapter=1, quote="a")],
        )
    ]
    b2.relations = [
        EntityRelation(
            subject_id="w1.e1",
            object_id="w1.e2",
            relation="maître",
            version=1,
            evidence=[RelationEvidence(chapter=1, quote="a"), RelationEvidence(chapter=2, quote="b")],
        )
    ]
    h1 = assemble_context(window=_window("林黛玉来到洛阳城。"), bible=b1, **kwargs).context_hash
    h2 = assemble_context(window=_window("林黛玉来到洛阳城。"), bible=b2, **kwargs).context_hash
    assert h1 != h2


def test_context_hash_changes_with_address_ranges() -> None:
    """Invariant 6 : les bornes de plage d'appel entrent dans le hash."""
    kwargs = dict(
        alias_index=_index(),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )
    b1, b2 = _bible(), _bible()
    b1.address_rules = [
        AddressRule(entity_a="w1.e1", entity_b="w1.e2", form="tu", version=1, to_chapter=None)
    ]
    b2.address_rules = [
        AddressRule(entity_a="w1.e1", entity_b="w1.e2", form="tu", version=1, to_chapter=2)
    ]
    h1 = assemble_context(window=_window("林黛玉来到洛阳城。"), bible=b1, **kwargs).context_hash
    h2 = assemble_context(window=_window("林黛玉来到洛阳城。"), bible=b2, **kwargs).context_hash
    assert h1 != h2


def test_context_hash_changes_with_risk_version() -> None:
    """Invariant 6 : une ref de risque (segment_id, version) change → hash change."""
    kwargs = dict(
        alias_index=_index(),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )
    b1, b2 = _bible(), _bible()
    b1.risks = [
        SegmentRisk(segment_id="w1.c0002.p00001", note="a", chapter_index=2, version=1)
    ]
    b2.risks = [
        SegmentRisk(segment_id="w1.c0002.p00001", note="b", chapter_index=2, version=2)
    ]
    h1 = assemble_context(window=_window("林黛玉来到洛阳城。"), bible=b1, **kwargs).context_hash
    h2 = assemble_context(window=_window("林黛玉来到洛阳城。"), bible=b2, **kwargs).context_hash
    assert h1 != h2


def test_hard_window_signal() -> None:
    """C2.2 : poem/system OU note de risque persistée → fenêtre difficile."""
    assert not is_hard_window(_window("林黛玉来到洛阳城。"), _bible())
    assert is_hard_window(_window("明月几时有。", seg_type=SegmentType.POEM), _bible())
    assert is_hard_window(_window("[系统] 获得奖励。", seg_type=SegmentType.SYSTEM), _bible())
    bible = _bible()
    bible.risks = [
        SegmentRisk(segment_id="w1.c0002.p00001", note="jeu de mots", chapter_index=2)
    ]
    assert is_hard_window(_window("林黛玉来到洛阳城。"), bible)


def _typed_window(types: list[SegmentType], chapter_index: int = 2) -> Window:
    segments = tuple(
        Segment(
            id=f"w1.c{chapter_index:04d}.p{i:05d}",
            chapter_index=chapter_index,
            index=i,
            source_text=f"segment {i}",
            source_hash=source_hash(f"segment {i}"),
            char_count=9,
            type=seg_type,
        )
        for i, seg_type in enumerate(types, start=1)
    )
    return Window(work_id="w1", chapter_index=chapter_index, segments=segments)


def test_hard_window_is_proportional() -> None:
    """F-9/T9 : un segment dur isolé n'escalade plus tout le chapitre.

    Seuil pré-enregistré `HARD_WINDOW_SHARE` = 20 % : 1 poème sur 10 segments
    (10 %) ne déclenche rien ; 1 sur 5 (20 %) escalade d'un cran ; la moitié de
    segments durs escalade de deux crans (sommet de l'échelle).
    """
    isolated = _typed_window([SegmentType.POEM] + [SegmentType.NARRATION] * 9)
    assert not is_hard_window(isolated, _bible())
    assert effective_translator(RoleConfig(model="m/t"), isolated, _bible()) == (
        RoleConfig(model="m/t"),
        None,
    )

    shared = _typed_window([SegmentType.POEM] + [SegmentType.NARRATION] * 4)
    assert is_hard_window(shared, _bible())
    _, effort = effective_translator(RoleConfig(model="m/t"), shared, _bible())
    assert effort == "high", "un cran : part au seuil"

    full = _typed_window([SegmentType.POEM] * 2 + [SegmentType.NARRATION] * 2)
    assert is_hard_window(full, _bible())
    _, top_effort = effective_translator(RoleConfig(model="m/t"), full, _bible())
    assert top_effort == "xhigh", "deux crans : part ≥ 50 %"


def _bible_with_work_summary(version: int = 1, text: str = "Lin Daiyu quitte Luoyang.") -> Bible:
    bible = _bible()
    bible.summaries.append(
        Summary(work_id="w1", scope="work", ref_id="w1", text=text, version=version)
    )
    return bible


def test_work_summary_injected_in_stable_prefix() -> None:
    """Le résumé d'œuvre (`scope="work"`) entre dans le préfixe stable, pas ailleurs."""
    ctx = assemble_context(
        window=_window("林黛玉来到洛阳城。"),
        bible=_bible_with_work_summary(),
        alias_index=_index(),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )
    assert "RÉSUMÉ DE L'ŒUVRE" in ctx.blocks[0]
    assert "Lin Daiyu quitte Luoyang." in ctx.blocks[0]
    for block in ctx.blocks[1:]:
        assert "Lin Daiyu quitte Luoyang." not in block
    assert ctx.work_summary == "Lin Daiyu quitte Luoyang."


def test_work_summary_absent_keeps_prompt_and_hash_unchanged() -> None:
    """Sans résumé d'œuvre : ni section dans le préfixe, ni clé dans l'empreinte.

    La section et la clé du hash partagent le même prédicat (texte non vide) :
    jamais de stale fantôme sur une œuvre sans résumé (invariant 6).
    """
    kwargs = dict(
        alias_index=_index(),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )
    bare = assemble_context(window=_window("林黛玉来到洛阳城。"), bible=_bible(), **kwargs)
    empty = _bible_with_work_summary(text="")
    with_empty = assemble_context(window=_window("林黛玉来到洛阳城。"), bible=empty, **kwargs)
    assert "RÉSUMÉ DE L'ŒUVRE" not in bare.blocks[0]
    assert bare.work_summary == ""
    assert with_empty.blocks[0] == bare.blocks[0]
    assert with_empty.context_hash == bare.context_hash


def test_work_summary_in_stable_prefix_is_window_independent() -> None:
    """Invariant 3 : le préfixe (résumé d'œuvre compris) ne dépend pas de la fenêtre."""
    bible = _bible_with_work_summary()
    kwargs = dict(
        bible=bible,
        alias_index=_index(),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )
    p1 = assemble_context(window=_window("林黛玉来到洛阳城。"), **kwargs).stable_prefix
    p2 = assemble_context(window=_window("texte totalement différent"), **kwargs).stable_prefix
    assert p1 == p2


def test_context_hash_changes_with_work_summary_version() -> None:
    """Invariant 6 : la ref (work, version) du résumé d'œuvre change → hash change."""
    kwargs = dict(
        alias_index=_index(),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )
    h1 = assemble_context(
        window=_window("林黛玉来到洛阳城。"), bible=_bible_with_work_summary(version=1), **kwargs
    ).context_hash
    h2 = assemble_context(
        window=_window("林黛玉来到洛阳城。"), bible=_bible_with_work_summary(version=2), **kwargs
    ).context_hash
    assert h1 != h2


def test_context_hash_changes_with_work_summary_presence() -> None:
    """Invariant 6 : l'apparition d'un résumé d'œuvre change l'empreinte."""
    kwargs = dict(
        alias_index=_index(),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )
    h1 = assemble_context(window=_window("林黛玉来到洛阳城。"), bible=_bible(), **kwargs).context_hash
    h2 = assemble_context(
        window=_window("林黛玉来到洛阳城。"), bible=_bible_with_work_summary(), **kwargs
    ).context_hash
    assert h1 != h2


def test_work_summary_clipped_to_budget() -> None:
    """Résumé hors budget : troncature déterministe sur une fin de phrase."""
    long_text = "phrase. " * 1000
    ctx = assemble_context(
        window=_window("林黛玉来到洛阳城。"),
        bible=_bible_with_work_summary(text=long_text),
        alias_index=_index(),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )
    assert len(ctx.work_summary) <= WORK_SUMMARY_CHARS
    assert ctx.work_summary.endswith(".")
    assert ctx.work_summary in ctx.blocks[0]
    assert long_text not in ctx.blocks[0]


def test_work_summary_clip_keeps_budget_with_early_abbreviation() -> None:
    """Une abréviation « . » en tête ne doit pas vider le budget de troncature.

    La borne retenue est la dernière fin de phrase du budget (position maximale
    sur tous les séparateurs), pas le premier type de séparateur présent.
    """
    long_text = "M. Tartempion " + "il dit ceci。il dit cela。" * 200
    ctx = assemble_context(
        window=_window("林黛玉来到洛阳城。"),
        bible=_bible_with_work_summary(text=long_text),
        alias_index=_index(),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )
    assert len(ctx.work_summary) > WORK_SUMMARY_CHARS - 100
    assert ctx.work_summary.endswith("。")
    assert ctx.work_summary != "M."


def test_work_summary_clip_keeps_ending_punctuation() -> None:
    """« ! » / « ? » : la coupe inclut la ponctuation, pas le blanc qui suit."""
    long_text = "il cria ! " * 400
    ctx = assemble_context(
        window=_window("林黛玉来到洛阳城。"),
        bible=_bible_with_work_summary(text=long_text),
        alias_index=_index(),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )
    assert ctx.work_summary.endswith(" !")
    assert not ctx.work_summary.endswith(" ")


def test_effective_translator_escalates_hard_windows() -> None:
    """C2.2 : la passe dure utilise le spec escaladé — clé ≠ passe basse (invariant 6)."""
    cfg = RoleConfig(model="m/t")
    easy_cfg, easy_effort = effective_translator(cfg, _window("林黛玉来到洛阳城。"), _bible())
    assert (easy_cfg, easy_effort) == (cfg, None)

    hard_window = _typed_window([SegmentType.POEM] + [SegmentType.NARRATION] * 4)
    hard_cfg, effort = effective_translator(cfg, hard_window, _bible())
    assert effort == "high"
    assert hard_cfg.spec == "m/t|thinking:on|effort:high"
    assert hard_cfg.spec != cfg.spec

    kwargs = dict(
        alias_index=_index(),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        prompt_version="v1",
    )
    h_base = assemble_context(
        window=hard_window, bible=_bible(), translator_model=cfg.spec, **kwargs
    )
    h_hard = assemble_context(
        window=hard_window, bible=_bible(), translator_model=hard_cfg.spec, **kwargs
    )
    assert h_hard.context_hash != h_base.context_hash, "clé ≠ passe basse"


# --- D-5 : fiche bornée, facettes statut/camp --------------------------------


def test_facts_card_is_bounded() -> None:
    """D-5 : au-delà de `FACT_CARD_LIMIT`, la fiche montre les faits récents."""
    from factory.models.bible import FACT_CARD_LIMIT

    bible = _bible()
    bible.facts = [
        CharacterFact(entity_id="w1.e1", fact=f"fait {i}", revealed_at_chapter=i, version=i)
        for i in range(1, 10)
    ]
    ctx = assemble_context(
        window=_window("林黛玉。", chapter_index=10),
        bible=bible,
        alias_index=_index(),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )
    block = ctx.blocks[2]
    assert block.count("fait :") == FACT_CARD_LIMIT
    assert "fait 9" in block
    assert "fait 1" not in block, "le surplus ancien est écarté (borne visible)"


def test_statut_and_camp_rendered() -> None:
    """D-5 : les facettes structurées apparaissent en tête de fiche."""
    bible = _bible()
    bible.facts = [
        CharacterFact(
            entity_id="w1.e1",
            fact="a rejoint l'Empire",
            revealed_at_chapter=1,
            statut="vivant",
            camp="Empire",
        )
    ]
    ctx = assemble_context(
        window=_window("林黛玉。", chapter_index=2),
        bible=bible,
        alias_index=_index(),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )
    block = ctx.blocks[2]
    assert "statut : vivant" in block
    assert "camp : Empire" in block


def test_style_guide_legacy_chengyu_rendered_neutral() -> None:
    """D-6 : lecture tolérante des anciens guides (`chengyu`) et libellés neutres."""
    bible = _bible()
    bible.style_guide = StyleGuide(
        work_id="w1",
        version=1,
        content={
            "voice": "3e personne",
            "chengyu": "expressions de quatre caractères",
            "address_and_names": "tutoiement, honorifiques -sama",
        },
    )
    ctx = assemble_context(
        window=_window("林黛玉。", chapter_index=2),
        bible=bible,
        alias_index=_index(),
        arc=None,
        arc_summary=None,
        continuity=Continuity(),
        translator_model="m/translator",
        prompt_version="v1",
    )
    block = ctx.blocks[0]
    assert "expressions idiomatiques et figées : expressions de quatre caractères" in block
    assert "chengyu :" not in block
    assert "noms et formes d'appel : tutoiement, honorifiques -sama" in block
