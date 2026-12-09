"""Literary series: inter-work relations and bible inheritance (D1-D7).

Covers the `sequel` / `same_universe` / `prequel` declaration (validation: no
self-link, no cycle, identical target language), the **copy** of the lexicon
(parent -> child, `auteur="inherited"` + `origin_*` provenance, deterministic
re-minted IDs, idempotency, respected `human` divergence), the inheritance
profiles (prequel without facts or summary, `same_universe` filtered to the
entities present), the read-through of the parent summary in the context (prefix,
continuity of chapter 1, judge) and the two fingerprints (`context_hash` and
`scene_hash`), the parity with `_recompute_hash`, and the purge guards.
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

import factory.context.assembler as assembler
from factory.bible.inherit import (
    RelationError,
    declare_relation,
    inherit_bible,
    refresh_inheritance,
    validate_relation,
)
from factory.context.alias_index import AliasIndex
from factory.context.assembler import (
    ArcSummary,
    Continuity,
    Window,
    assemble_context,
    effective_translator,
)
from factory.db import persist
from factory.db.orm import AddressRule as AddressRuleRow
from factory.db.orm import Alias as AliasRow
from factory.db.orm import CharacterFact as CharacterFactRow
from factory.db.orm import Entity as EntityRow
from factory.db.orm import EntityRelation as EntityRelationRow
from factory.db.orm import StyleGuide as StyleGuideRow
from factory.db.orm import Summary as SummaryRow
from factory.db.orm import TermDecision as TermDecisionRow
from factory.db.orm import Work as WorkRow
from factory.db.orm import WorkRelation as WorkRelationRow
from factory.models.bible import Bible, EntityType
from factory.models.ir import Arc, Chapter, Segment, SegmentType, source_hash
from factory.models.ir import Work as WorkIR
from factory.models.relations import RelationKind
from factory.prepass import reduce as reduce_mod
from factory.prepass.reduce import ResolvedEntity, entity_id
from factory.qa.judge import build_judge_messages
from tests.helpers import default_models

PARENT = "w0"
CHILD = "w1"
CHILD_TEXT = "黛玉回到了洛阳城。"


async def _seed_work(
    session: AsyncSession,
    work_id: str,
    *,
    source: str = "zh-s",
    target: str = "fr",
    archived: bool = False,
) -> None:
    from factory.db.orm import utcnow

    session.add(
        WorkRow(
            id=work_id,
            title=work_id,
            source_language=source,
            target_language=target,
            archived_at=utcnow() if archived else None,
        )
    )
    await session.flush()


async def _seed_parent_bible(session: AsyncSession) -> None:
    """Minimal reference bible: entities, aliases, decision, fact, relation,
    address rule, style guide and work summary."""
    session.add(EntityRow(id=f"{PARENT}.e1", work_id=PARENT, type="character", canonical_form="林黛玉"))
    session.add(EntityRow(id=f"{PARENT}.e2", work_id=PARENT, type="place", canonical_form="洛阳城"))
    await session.flush()
    session.add(AliasRow(entity_id=f"{PARENT}.e1", alias_form="黛玉", frequency=12, version=1))
    session.add(AliasRow(entity_id=f"{PARENT}.e2", alias_form="洛阳城", frequency=4, version=1))
    session.add(
        TermDecisionRow(
            entity_id=f"{PARENT}.e1",
            target_form="Lin Daiyu",
            strategie="pinyin",
            justification="personnage principal",
            version=1,
            auteur="nomenclature",
        )
    )
    session.add(
        CharacterFactRow(entity_id=f"{PARENT}.e1", fact="héroïne", revealed_at_chapter=1, version=1)
    )
    session.add(
        EntityRelationRow(
            subject_id=f"{PARENT}.e1",
            object_id=f"{PARENT}.e2",
            relation="vit à",
            evidence='[{"c": 3, "q": "黛玉到了洛阳城"}]',
            version=1,
        )
    )
    session.add(
        AddressRuleRow(entity_a=f"{PARENT}.e1", entity_b=f"{PARENT}.e2", form="tu", version=1)
    )
    session.add(StyleGuideRow(work_id=PARENT, version=1, content={"voice": "3e personne"}))
    session.add(
        SummaryRow(work_id=PARENT, scope="work", ref_id=PARENT, text="Résumé du tome 1", version=1)
    )
    await session.flush()


def _child_ir(texts: list[str]) -> WorkIR:
    segments = [
        Segment(
            id=f"{CHILD}.c0001.p{i:05d}",
            chapter_index=1,
            index=i,
            source_text=t,
            source_hash=source_hash(t),
            char_count=len(t),
            type=SegmentType.NARRATION,
        )
        for i, t in enumerate(texts, start=1)
    ]
    chapter = Chapter(index=1, title="c1", segments=segments, char_count=sum(len(t) for t in texts))
    return WorkIR(
        id=CHILD,
        title="Tome 2",
        source_language="zh-s",
        target_language="fr",
        chapters=[chapter],
        arcs=[Arc(index=0, chapter_start=1, chapter_end=1)],
    )


async def _seed_child_work(session: AsyncSession, texts: list[str] | None = None) -> None:
    """Child record + IR (segments) - the `same_universe` filter reads the text."""
    await persist.save_work(session, _child_ir(texts or [CHILD_TEXT]))


# --- Relation declaration and validation -------------------------------------


async def test_declare_relation_persists_and_is_idempotent(session: AsyncSession) -> None:
    await _seed_work(session, PARENT)
    await _seed_work(session, CHILD)
    rel, warnings = await declare_relation(session, CHILD, PARENT, RelationKind.SEQUEL)
    assert warnings == []
    assert rel.kind is RelationKind.SEQUEL
    again, _ = await declare_relation(session, CHILD, PARENT, RelationKind.SEQUEL)
    assert again.id == rel.id
    rows = (await session.execute(select(WorkRelationRow))).scalars().all()
    assert len(rows) == 1


async def test_validate_relation_rejects_self_link(session: AsyncSession) -> None:
    await _seed_work(session, CHILD)
    try:
        await validate_relation(session, CHILD, CHILD, RelationKind.SEQUEL)
    except RelationError as exc:
        assert "elle-même" in str(exc)
    else:
        raise AssertionError("auto-lien accepté")


async def test_validate_relation_rejects_target_language_mismatch(session: AsyncSession) -> None:
    await _seed_work(session, PARENT, target="fr")
    await _seed_work(session, CHILD, target="en")
    try:
        await validate_relation(session, CHILD, PARENT, RelationKind.SEQUEL)
    except RelationError as exc:
        assert "langue cible" in str(exc)
    else:
        raise AssertionError("langue cible divergente acceptée")


async def test_validate_relation_warns_on_source_language_mismatch(session: AsyncSession) -> None:
    await _seed_work(session, PARENT, source="zh-s")
    await _seed_work(session, CHILD, source="ja")
    warnings = await validate_relation(session, CHILD, PARENT, RelationKind.SEQUEL)
    assert warnings and "langue source" in warnings[0]


async def test_validate_relation_rejects_cycle(session: AsyncSession) -> None:
    await _seed_work(session, PARENT)
    await _seed_work(session, CHILD)
    await declare_relation(session, CHILD, PARENT, RelationKind.SEQUEL)
    # Then saying that the child *precedes* its parent contradicts the reading
    # chain (sequel as prequel): refused.
    try:
        await validate_relation(session, CHILD, PARENT, RelationKind.PREQUEL)
    except RelationError as exc:
        assert "cycle" in str(exc)
    else:
        raise AssertionError("contradiction acceptée (prequel)")


async def test_validate_relation_allows_identical_relation_replay(session: AsyncSession) -> None:
    """Re-ingestion: the same declaration is replayed - never refused by the
    "single `sequel` predecessor" rule with itself."""
    await _seed_work(session, PARENT)
    await _seed_work(session, CHILD)
    await declare_relation(session, CHILD, PARENT, RelationKind.SEQUEL)
    assert await validate_relation(session, CHILD, PARENT, RelationKind.SEQUEL) == []
    assert (
        await validate_relation(
            session, CHILD, PARENT, RelationKind.SEQUEL, child_languages=("zh-s", "fr")
        )
        == []
    )


async def test_validate_relation_same_universe_ignores_reading_order(session: AsyncSession) -> None:
    """`same_universe` expresses no reading order: the chain
    PARENT -> w2 -> CHILD does not forbid a universe link to volume 1."""
    await _seed_work(session, PARENT)
    await _seed_work(session, CHILD)
    await _seed_work(session, "w2")
    await declare_relation(session, "w2", PARENT, RelationKind.SEQUEL)
    await declare_relation(session, CHILD, "w2", RelationKind.SEQUEL)
    warnings = await validate_relation(session, CHILD, PARENT, RelationKind.SAME_UNIVERSE)
    assert warnings == []


async def test_validate_relation_rejects_second_sequel_predecessor(session: AsyncSession) -> None:
    await _seed_work(session, PARENT)
    await _seed_work(session, CHILD)
    await _seed_work(session, "w2")
    await declare_relation(session, CHILD, PARENT, RelationKind.SEQUEL)
    try:
        await validate_relation(session, CHILD, "w2", RelationKind.SEQUEL)
    except RelationError as exc:
        assert "prédécesseur" in str(exc)
    else:
        raise AssertionError("double prédécesseur sequel accepté")


async def test_validate_relation_requires_existing_reference(session: AsyncSession) -> None:
    await _seed_work(session, CHILD)
    try:
        await validate_relation(session, CHILD, "w999", RelationKind.SAME_UNIVERSE)
    except RelationError as exc:
        assert "inconnue" in str(exc)
    else:
        raise AssertionError("œuvre de référence inconnue acceptée")


async def test_validate_relation_rejects_archived_reference(session: AsyncSession) -> None:
    await _seed_work(session, PARENT, archived=True)
    await _seed_work(session, CHILD)
    try:
        await validate_relation(session, CHILD, PARENT, RelationKind.SEQUEL)
    except RelationError as exc:
        assert "archivée" in str(exc)
    else:
        raise AssertionError("œuvre de référence archivée acceptée")


# --- Lexicon inheritance (copy) ----------------------------------------------


async def test_inherit_sequel_copies_lexicon(session: AsyncSession) -> None:
    await _seed_work(session, PARENT)
    await _seed_parent_bible(session)
    await _seed_child_work(session)
    relation, _ = await declare_relation(session, CHILD, PARENT, RelationKind.SEQUEL)
    report = await inherit_bible(session, relation)

    child_entity_id = entity_id(CHILD, "林黛玉")
    assert report.entities == 2
    assert report.aliases == 2
    assert report.decisions == 1
    assert report.facts == 1
    assert report.relations == 1
    assert report.address_rules == 1
    assert report.style_versions == 1
    assert report.summary_ref == PARENT and report.summary_version == 1

    entity = await session.get(EntityRow, child_entity_id)
    assert entity is not None
    assert entity.origin_work_id == PARENT
    assert entity.origin_ref_id == f"{PARENT}.e1"
    # Convention D4: already revealed before this work.
    assert entity.revealed_at_chapter == 0

    alias = (
        (await session.execute(select(AliasRow).where(AliasRow.entity_id == child_entity_id)))
        .scalars()
        .one()
    )
    assert alias.auteur == "inherited"
    assert alias.origin_ref_id is not None

    decision = (
        (
            await session.execute(
                select(TermDecisionRow).where(TermDecisionRow.entity_id == child_entity_id)
            )
        )
        .scalars()
        .one()
    )
    assert decision.target_form == "Lin Daiyu"
    assert decision.auteur == "inherited"

    fact = (
        (
            await session.execute(
                select(CharacterFactRow).where(CharacterFactRow.entity_id == child_entity_id)
            )
        )
        .scalars()
        .one()
    )
    assert fact.revealed_at_chapter == 0

    style = (
        (await session.execute(select(StyleGuideRow).where(StyleGuideRow.work_id == CHILD)))
        .scalars()
        .one()
    )
    assert style.auteur == "inherited"
    assert style.origin_ref_id == f"{PARENT}:v1"
    assert style.content == {"voice": "3e personne"}

    # The summary is never copied: it is read through by `load_bible`.
    child_summaries = (
        (await session.execute(select(SummaryRow).where(SummaryRow.work_id == CHILD)))
        .scalars()
        .all()
    )
    assert child_summaries == []


async def test_inherit_copies_declared_confidence(session: AsyncSession) -> None:
    """N5 (migration 0020): the declared confidence of the namer travels with the copy
    - the inherited one is never re-decided, its provenance stays complete (invariant 9)."""
    await _seed_work(session, PARENT)
    await _seed_parent_bible(session)
    await _seed_child_work(session)
    # The parent bible carries a namer decision with declared confidence.
    parent_row = (await session.execute(select(TermDecisionRow))).scalars().one()
    parent_row.auteur = "namer"
    parent_row.strategie = "namer : keep"
    parent_row.confidence = 0.7
    await session.flush()

    relation, _ = await declare_relation(session, CHILD, PARENT, RelationKind.SEQUEL)
    await inherit_bible(session, relation)

    decision = (
        (
            await session.execute(
                select(TermDecisionRow).where(
                    TermDecisionRow.entity_id == entity_id(CHILD, "林黛玉")
                )
            )
        )
        .scalars()
        .one()
    )
    assert decision.auteur == "inherited"
    assert decision.confidence == 0.7, "la confiance déclarée est copiée avec la décision"


async def test_inherit_is_idempotent(session: AsyncSession) -> None:
    await _seed_work(session, PARENT)
    await _seed_parent_bible(session)
    await _seed_child_work(session)
    relation, _ = await declare_relation(session, CHILD, PARENT, RelationKind.SEQUEL)
    await inherit_bible(session, relation)

    async def _counts() -> dict[str, int]:
        return {
            name: int((await session.execute(select(func.count(row_type.id)))).scalar_one())
            for name, row_type in (
                ("alias", AliasRow),
                ("decision", TermDecisionRow),
                ("fact", CharacterFactRow),
                ("style", StyleGuideRow),
            )
        }

    before = await _counts()
    second = await inherit_bible(session, relation)
    assert second.entities == 0 and second.decisions == 0 and second.facts == 0
    assert second.skipped > 0
    assert await _counts() == before


async def test_inherit_style_idempotent_after_local_derivation(session: AsyncSession) -> None:
    """The style guide copy survives a local derivation stacked on top
    (no re-copy of the parent, no regression of the active guide)."""
    await _seed_work(session, PARENT)
    await _seed_parent_bible(session)
    await _seed_child_work(session)
    relation, _ = await declare_relation(session, CHILD, PARENT, RelationKind.SEQUEL)
    await inherit_bible(session, relation)
    session.add(
        StyleGuideRow(work_id=CHILD, version=2, content={"voice": "dérivé local"}, auteur="prepass")
    )
    await session.flush()

    report = await inherit_bible(session, relation)
    assert report.style_versions == 0
    rows = (
        (await session.execute(select(StyleGuideRow).where(StyleGuideRow.work_id == CHILD)))
        .scalars()
        .all()
    )
    assert len(rows) == 2
    assert max(rows, key=lambda r: r.version).auteur == "prepass"


async def test_inherit_style_refs_are_parent_qualified(session: AsyncSession) -> None:
    """Two parents carrying the same version number do not mask each other."""
    await _seed_work(session, PARENT)
    await _seed_parent_bible(session)
    await _seed_work(session, "w2")
    session.add(EntityRow(id="w2.e1", work_id="w2", type="character", canonical_form="贾宝玉"))
    session.add(StyleGuideRow(work_id="w2", version=1, content={"voice": "autre voix"}))
    await session.flush()
    await _seed_child_work(session)
    await declare_relation(session, CHILD, PARENT, RelationKind.SEQUEL)
    await declare_relation(session, CHILD, "w2", RelationKind.SAME_UNIVERSE)

    reports = (await refresh_inheritance(session, CHILD)).reports
    assert sum(r.style_versions for r in reports) == 2
    rows = (
        (await session.execute(select(StyleGuideRow).where(StyleGuideRow.work_id == CHILD)))
        .scalars()
        .all()
    )
    refs = sorted(r.origin_ref_id for r in rows if r.auteur == "inherited")
    assert refs == sorted([f"{PARENT}:v1", "w2:v1"])


async def test_inherit_respects_human_divergence(session: AsyncSession) -> None:
    await _seed_work(session, PARENT)
    await _seed_parent_bible(session)
    await _seed_child_work(session)
    relation, _ = await declare_relation(session, CHILD, PARENT, RelationKind.SEQUEL)
    await inherit_bible(session, relation)

    child_entity_id = entity_id(CHILD, "林黛玉")
    session.add(
        TermDecisionRow(
            entity_id=child_entity_id,
            target_form="Lin Daiyu (divergence locale)",
            strategie="human",
            justification="choix éditorial du tome 2",
            version=2,
            auteur="human",
        )
    )
    await session.flush()

    report = await inherit_bible(session, relation)
    assert report.diverged == 1
    assert report.decisions == 0
    latest = (
        (
            await session.execute(
                select(TermDecisionRow)
                .where(TermDecisionRow.entity_id == child_entity_id)
                .order_by(TermDecisionRow.version.desc())
            )
        )
        .scalars()
        .first()
    )
    assert latest is not None and latest.auteur == "human"


async def test_inherit_prequel_skips_facts_relations_and_summary(session: AsyncSession) -> None:
    await _seed_work(session, PARENT)
    await _seed_parent_bible(session)
    await _seed_child_work(session)
    relation, _ = await declare_relation(session, CHILD, PARENT, RelationKind.PREQUEL)
    report = await inherit_bible(session, relation)

    assert report.decisions == 1
    assert report.facts == 0
    assert report.relations == 0
    assert report.summary_ref is None

    bible = await persist.load_bible(session, CHILD)
    assert bible is not None
    assert bible.prior_summary is None
    assert bible.prior_kind is None


async def test_inherit_same_universe_filters_absent_entities(session: AsyncSession) -> None:
    await _seed_work(session, PARENT)
    await _seed_parent_bible(session)
    # The child mentions only the entity `e2` (洛阳城), not `黛玉`.
    await _seed_child_work(session, texts=["他走进了洛阳城。"])
    relation, _ = await declare_relation(session, CHILD, PARENT, RelationKind.SAME_UNIVERSE)
    report = await inherit_bible(session, relation)

    assert report.entities == 1
    child_rows = (
        (await session.execute(select(EntityRow).where(EntityRow.work_id == CHILD))).scalars().all()
    )
    assert [e.origin_ref_id for e in child_rows] == [f"{PARENT}.e2"]
    # Facts not inherited by default (anti-spoiler) for `same_universe`.
    assert report.facts == 0


# --- Read-through of the parent summary --------------------------------------


async def test_load_bible_prior_summary_prefers_sequel(session: AsyncSession) -> None:
    await _seed_work(session, PARENT)
    await _seed_parent_bible(session)
    await _seed_work(session, "w2")
    session.add(
        SummaryRow(work_id="w2", scope="work", ref_id="w2", text="Résumé spin-off", version=1)
    )
    await _seed_child_work(session)
    await declare_relation(session, CHILD, "w2", RelationKind.SAME_UNIVERSE)
    await declare_relation(session, CHILD, PARENT, RelationKind.SEQUEL)

    bible = await persist.load_bible(session, CHILD)
    assert bible is not None
    assert bible.prior_summary is not None
    assert bible.prior_summary.ref_id == PARENT
    assert bible.prior_summary.text == "Résumé du tome 1"
    assert bible.prior_kind is RelationKind.SEQUEL


# --- Context: blocks, judge and fingerprints ---------------------------------


def _assembled(bible, *, translator_model: str = "m/j", chapter_index: int = 1):
    seg = Segment(
        id=f"{CHILD}.c{chapter_index:04d}.p00001",
        chapter_index=chapter_index,
        index=1,
        source_text=CHILD_TEXT,
        source_hash=source_hash(CHILD_TEXT),
        char_count=len(CHILD_TEXT),
        type=SegmentType.NARRATION,
    )
    window = Window(work_id=CHILD, chapter_index=chapter_index, segments=(seg,))
    index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
    return assemble_context(
        window=window,
        bible=bible,
        alias_index=index,
        arc=Arc(index=0, chapter_start=1, chapter_end=1),
        arc_summary=ArcSummary(),
        continuity=Continuity(),
        translator_model=translator_model,
        prompt_version="v4",
    )


def _bible_with_prior(version: int = 1, kind: RelationKind = RelationKind.SEQUEL):
    from factory.models.bible import Alias, Entity, StyleGuide, Summary, TermDecision

    return Bible(
        work_id=CHILD,
        version=1,
        entities=[
            Entity(
                id=f"{CHILD}.e1",
                work_id=CHILD,
                type=EntityType.CHARACTER,
                canonical_form="林黛玉",
                origin_work_id=PARENT,
                origin_ref_id=f"{PARENT}.e1",
            )
        ],
        aliases=[Alias(entity_id=f"{CHILD}.e1", alias_form="黛玉", auteur="inherited")],
        decisions=[
            TermDecision(
                id="1",
                entity_id=f"{CHILD}.e1",
                target_form="Lin Daiyu",
                version=1,
                auteur="inherited",
            )
        ],
        style_guide=StyleGuide(work_id=CHILD, version=1, content={"voice": "3e personne"}),
        summaries=[],
        prior_summary=Summary(
            work_id=PARENT,
            scope="work",
            ref_id=PARENT,
            text="Résumé du tome 1",
            version=version,
        ),
        prior_kind=kind,
    )


def test_context_injects_prior_summary_in_prefix_and_continuity() -> None:
    context = _assembled(_bible_with_prior())
    assert "PREVIOUS WORK SUMMARY" in context.blocks[0]
    assert "Résumé du tome 1" in context.blocks[0]
    assert "Previous work summary: Résumé du tome 1" in context.blocks[3]
    assert "Résumé du tome 1" in context.scene_prefix
    assert "Résumé du tome 1" in context.prior_work_summary


def test_context_prior_label_follows_relation_kind() -> None:
    context = _assembled(_bible_with_prior(kind=RelationKind.SAME_UNIVERSE))
    assert "SAME-UNIVERSE CONTEXT" in context.blocks[0]


def test_judge_receives_prior_summary() -> None:
    context = _assembled(_bible_with_prior())
    messages = build_judge_messages(
        context,
        {f"{CHILD}.c0001.p00001": "traduction"},
        "prompt juge",
        target_language="fr",
    )
    assert "SERIES (PREVIOUS WORK)" in messages[1]["content"]
    assert "Résumé du tome 1" in messages[1]["content"]


def test_context_hash_tracks_prior_summary_version() -> None:
    base = _assembled(_bible_with_prior(version=1))
    other = _assembled(_bible_with_prior(version=2))
    assert base.context_hash != other.context_hash
    assert base.scene_hash != other.scene_hash

    bare = _bible_with_prior()
    bare.prior_summary = None
    bare.prior_kind = None
    none_prior = _assembled(bare)
    assert base.context_hash != none_prior.context_hash
    assert base.scene_hash != none_prior.scene_hash


#: Reference fingerprints of a work **without a series summary** (bible of
#: `_bible_with_prior` emptied of its prior, prompt v4, model m/j): the
#: `PRIOR_MIN_CHARS` floor must change nothing outside a series (invariant 6).
_NO_PRIOR_CONTEXT_HASH = "802a5e2fb02e20d63ff456fb9eadedae876f8de1ba75a9d799a8f153a1d1dc52"
_NO_PRIOR_SCENE_HASH = "266ab80dae939e4177e9e4f661953b478737f50f2c349a382302b751b2c48e9b"


def test_non_series_hashes_unchanged_by_prior_floor() -> None:
    """A work outside a series keeps exactly its historical fingerprints."""
    bible = _bible_with_prior()
    bible.prior_summary = None
    bible.prior_kind = None
    ctx = _assembled(bible)
    assert ctx.context_hash == _NO_PRIOR_CONTEXT_HASH
    assert ctx.scene_hash == _NO_PRIOR_SCENE_HASH


def test_prequel_without_prior_is_unaffected() -> None:
    """A prequel has no series summary: same fingerprints as outside a series."""
    prequel = _bible_with_prior()
    prequel.prior_summary = None
    prequel.prior_kind = RelationKind.PREQUEL
    ctx = _assembled(prequel)
    assert ctx.context_hash == _NO_PRIOR_CONTEXT_HASH
    assert ctx.scene_hash == _NO_PRIOR_SCENE_HASH


def test_non_series_hashes_do_not_depend_on_prior_floor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Structural proof: the series floor does not enter the fingerprints
    of a work without a series summary (no `prior_work` key)."""
    bible = _bible_with_prior()
    bible.prior_summary = None
    bible.prior_kind = None
    monkeypatch.setattr(assembler, "PRIOR_MIN_CHARS", 0)
    zero = _assembled(bible)
    monkeypatch.setattr(assembler, "PRIOR_MIN_CHARS", 10_000)
    high = _assembled(bible)
    assert zero.context_hash == high.context_hash == _NO_PRIOR_CONTEXT_HASH
    assert zero.scene_hash == high.scene_hash == _NO_PRIOR_SCENE_HASH


def test_same_inputs_give_same_hashes() -> None:
    assert _assembled(_bible_with_prior()).context_hash == _assembled(_bible_with_prior()).context_hash


async def test_recompute_hash_parity_with_prior(session: AsyncSession) -> None:
    """`invalidation.rebuild_window_context` and `assemble_context` must agree (risk 1)."""
    from factory.audit.invalidation import rebuild_window_context

    await _seed_work(session, PARENT)
    await _seed_parent_bible(session)
    await _seed_child_work(session)
    relation, _ = await declare_relation(session, CHILD, PARENT, RelationKind.SEQUEL)
    await inherit_bible(session, relation)

    work = await persist.load_work(session, CHILD)
    assert work is not None
    bible = await persist.load_bible(session, CHILD)
    assert bible is not None and bible.prior_summary is not None
    index = AliasIndex([(a.alias_form, a.entity_id) for a in bible.aliases])
    translator_cfg = default_models().get("translator")
    chapter = work.chapters[0]
    rebuilt, _eff_cfg, _effort = await rebuild_window_context(
        session, work, bible, index, chapter, chapter.segments, translator_cfg, "v4"
    )
    recomputed = rebuilt.context_hash
    seg = Segment(
        id=f"{CHILD}.c0001.p00001",
        chapter_index=1,
        index=1,
        source_text=CHILD_TEXT,
        source_hash=source_hash(CHILD_TEXT),
        char_count=len(CHILD_TEXT),
        type=SegmentType.NARRATION,
    )
    window = Window(work_id=CHILD, chapter_index=1, segments=(seg,))
    eff_cfg, _effort = effective_translator(translator_cfg, window, bible)
    direct = assemble_context(
        window=window,
        bible=bible,
        alias_index=index,
        arc=Arc(index=0, chapter_start=1, chapter_end=1),
        arc_summary=ArcSummary(),
        continuity=Continuity(),
        translator_model=eff_cfg.spec,
        prompt_version="v4",
    )
    assert recomputed == direct.context_hash


# --- Purge guards and dependencies --------------------------------------------


async def test_work_dependents_reports_children(session: AsyncSession) -> None:
    await _seed_work(session, PARENT)
    await _seed_work(session, CHILD)
    await declare_relation(session, CHILD, PARENT, RelationKind.SEQUEL)
    dependents = await persist.work_dependents(session, PARENT)
    assert [d.work_id for d in dependents] == [CHILD]
    assert await persist.work_dependents(session, CHILD) == []


async def test_purge_work_removes_relations(session: AsyncSession) -> None:
    await _seed_work(session, PARENT)
    await _seed_work(session, CHILD)
    await declare_relation(session, CHILD, PARENT, RelationKind.SEQUEL)
    deleted = await persist.purge_work(session, CHILD)
    assert deleted["work_relations"] == 1
    rows = (await session.execute(select(WorkRelationRow))).scalars().all()
    assert rows == []


# --- Reduction: the inherited lexicon survives the re-derivation --------------


async def test_reduce_preserves_inherited_entities(session: AsyncSession) -> None:
    await _seed_work(session, PARENT)
    await _seed_parent_bible(session)
    await _seed_child_work(session)
    relation, _ = await declare_relation(session, CHILD, PARENT, RelationKind.SEQUEL)
    await inherit_bible(session, relation)

    # Local re-derivation that mentions only a **new** entity:
    # the inherited entity is not in the derived set, it must not be pruned.
    work = await persist.load_work(session, CHILD)
    assert work is not None
    await reduce_mod.persist_entities(
        session,
        work,
        [
            ResolvedEntity(
                canonical_form="贾宝玉",
                type=EntityType.CHARACTER,
                first_chapter=1,
                revealed_at_chapter=1,
                frequency=3,
                aliases={"贾宝玉": [1]},
            )
        ],
    )
    await session.flush()

    inherited = (
        (await session.execute(select(EntityRow).where(EntityRow.origin_work_id == PARENT)))
        .scalars()
        .all()
    )
    assert len(inherited) == 2
    decision = (
        (
            await session.execute(
                select(TermDecisionRow).where(TermDecisionRow.entity_id == entity_id(CHILD, "林黛玉"))
            )
        )
        .scalars()
        .one()
    )
    assert decision.target_form == "Lin Daiyu"
    alias = (
        (
            await session.execute(
                select(AliasRow).where(AliasRow.entity_id == entity_id(CHILD, "林黛玉"))
            )
        )
        .scalars()
        .all()
    )
    assert [a.auteur for a in alias] == ["inherited"]


async def test_reduce_does_not_readd_inherited_alias_forms(session: AsyncSession) -> None:
    await _seed_work(session, PARENT)
    await _seed_parent_bible(session)
    await _seed_child_work(session)
    relation, _ = await declare_relation(session, CHILD, PARENT, RelationKind.SEQUEL)
    await inherit_bible(session, relation)

    work = await persist.load_work(session, CHILD)
    assert work is not None
    # Re-derivation that rediscovers the same entity with a **new** variant:
    # the inherited form is not duplicated, the local variant is added.
    await reduce_mod.persist_entities(
        session,
        work,
        [
            ResolvedEntity(
                canonical_form="林黛玉",
                type=EntityType.CHARACTER,
                first_chapter=1,
                revealed_at_chapter=1,
                frequency=2,
                aliases={"黛玉": [1], "林姑娘": [1]},
            )
        ],
    )
    await session.flush()
    rows = (
        (
            await session.execute(
                select(AliasRow).where(AliasRow.entity_id == entity_id(CHILD, "林黛玉"))
            )
        )
        .scalars()
        .all()
    )
    assert sorted((a.alias_form, a.auteur) for a in rows) == sorted(
        [("黛玉", "inherited"), ("林姑娘", "prepass")]
    )
