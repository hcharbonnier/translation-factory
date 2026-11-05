"""Fold de fiches de faits (D-5) : plafond, contradictions, dates, idempotence."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db import persist
from factory.db.orm import CharacterFact as CharacterFactRow
from factory.models.bible import FACT_CARD_LIMIT, EntityType
from factory.models.ir import Work
from factory.models.prepass import (
    ChapterExtraction,
    CondensedFact,
    ExtractedEntity,
    ExtractedFact,
    FactFold,
    RegisterInfo,
    SupersedeLink,
)
from factory.prepass import reduce as reduce_mod
from tests.helpers import build_stub_gateway, make_transport, never_called


def _ext(entities: list[ExtractedEntity], facts: list[ExtractedFact]) -> ChapterExtraction:
    return ChapterExtraction(
        entities=entities,
        facts=facts,
        register_info=RegisterInfo(dominant="martial"),
        summary="Résumé.",
    )


def _char(form: str) -> ExtractedEntity:
    return ExtractedEntity(form=form, type=EntityType.CHARACTER, role="protagonist")


def _fact(entity: str, text: str, **kwargs: str) -> ExtractedFact:
    return ExtractedFact(entity=entity, fact=text, **kwargs)


async def _persist_facts(
    session: AsyncSession,
    work: Work,
    extractions: dict[int, ChapterExtraction],
    artifacts_dir: Path,
) -> list[reduce_mod.ResolvedEntity]:
    gateway = build_stub_gateway(session, never_called(), artifacts_dir)
    resolved = await reduce_mod.resolve_entities(
        gateway, session, work, extractions, prompt_version="v1", model="m"
    )
    await reduce_mod.persist_entities(session, work, resolved)
    await reduce_mod.persist_facts(session, work, extractions, resolved)
    await session.commit()
    return resolved


def test_apply_fact_fold_condensed_supersedes_batch() -> None:
    """Le condensé remplace le lot replié, daté du plus grand chapitre replié."""

    class _StubSession:
        def __init__(self) -> None:
            self.added: list[CharacterFactRow] = []

        def add(self, row: CharacterFactRow) -> None:
            self.added.append(row)

    facts = [
        CharacterFactRow(id=1, entity_id="e1", fact="a", revealed_at_chapter=1, version=1),
        CharacterFactRow(id=2, entity_id="e1", fact="b", revealed_at_chapter=5, version=2),
        CharacterFactRow(id=3, entity_id="e1", fact="c", revealed_at_chapter=9, version=3),
    ]
    fold = FactFold(condensed=[CondensedFact(fact="condensé", revealed_at_chapter=9)])
    stub = _StubSession()
    written = reduce_mod._apply_fact_fold(stub, "e1", facts, fold, facts)  # type: ignore[arg-type]
    assert written == 1
    row = stub.added[0]
    assert row.fact == "condensé"
    assert row.supersedes_ids == [1, 2, 3]
    assert row.revealed_at_chapter == 9, "jamais antérieur aux sources (invariant 3)"


def test_apply_fact_fold_condensed_date_clamped_to_sources() -> None:
    """Invariant 3 : une date de condensé trop ancienne est bornée aux sources.

    La borne « jamais antérieur au plus grand chapitre replié » est appliquée
    par le code, jamais confiée au seul prompt du fold.
    """

    class _StubSession:
        def __init__(self) -> None:
            self.added: list[CharacterFactRow] = []

        def add(self, row: CharacterFactRow) -> None:
            self.added.append(row)

    facts = [
        CharacterFactRow(id=1, entity_id="e1", fact="a", revealed_at_chapter=1, version=1),
        CharacterFactRow(id=2, entity_id="e1", fact="b", revealed_at_chapter=9, version=2),
    ]
    fold = FactFold(condensed=[CondensedFact(fact="condensé", revealed_at_chapter=1)])
    stub = _StubSession()
    reduce_mod._apply_fact_fold(stub, "e1", facts, fold, facts)  # type: ignore[arg-type]
    assert stub.added[0].revealed_at_chapter == 9, "le modèle ne peut pas dater le condensé avant ses sources"


def test_apply_fact_fold_empty_is_noop() -> None:
    """Un fold vide (ni condensé, ni contradiction) n'écrit rien."""

    class _StubSession:
        def add(self, row: object) -> None:  # pragma: no cover
            raise AssertionError("aucune écriture attendue")

    facts = [
        CharacterFactRow(id=1, entity_id="e1", fact="a", revealed_at_chapter=1, version=1),
    ]
    fold = FactFold()
    assert reduce_mod._apply_fact_fold(_StubSession(), "e1", facts, fold, facts) == 0  # type: ignore[arg-type]


def test_apply_fact_fold_contradiction_keeps_survivor() -> None:
    """Une contradiction : le survivant est conservé (daté comme au départ)."""

    class _StubSession:
        def __init__(self) -> None:
            self.added: list[CharacterFactRow] = []

        def add(self, row: CharacterFactRow) -> None:
            self.added.append(row)

    facts = [
        CharacterFactRow(id=1, entity_id="e1", fact="X est vivant", revealed_at_chapter=2, version=1),
        CharacterFactRow(id=2, entity_id="e1", fact="X est mort", revealed_at_chapter=20, version=2),
    ]
    fold = FactFold(superseded=[SupersedeLink(superseded="X est vivant", replacement="X est mort")])
    stub = _StubSession()
    written = reduce_mod._apply_fact_fold(stub, "e1", facts, fold, facts)  # type: ignore[arg-type]
    assert written == 1
    row = stub.added[0]
    assert row.fact == "X est mort", "le survivant est ré-écrit tel quel"
    assert row.revealed_at_chapter == 20
    assert row.supersedes_ids == [1, 2]


async def test_fold_facts_triggers_above_card_limit(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Au-delà de `FACT_CARD_LIMIT` faits courants : fold ; sinon rien."""

    def handler(model: str, body: dict) -> str:
        user = body["messages"][1]["content"]
        assert "Condense" in user
        return (
            '{"condensed": [{"fact": "condensé", "revealed_at_chapter": 9}], "superseded": []}'
        )

    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
    facts = [
        _fact("Han", f"fait {i} en langage soutenu", statut="vivant" if i == 0 else "")
        for i in range(FACT_CARD_LIMIT + 1)
    ]
    extractions = {i + 1: _ext([_char("Han")], [f]) for i, f in enumerate(facts)}
    resolved = await _persist_facts(session, work, extractions, tmp_path)

    gateway = build_stub_gateway(session, make_transport(handler), tmp_path)
    written = await reduce_mod.fold_facts(
        gateway, session, work, resolved, prompt_version="v1", model="m"
    )
    await session.commit()
    assert written == 1

    rows = (await session.execute(select(CharacterFactRow))).scalars().all()
    superseded_ids: set[int] = set()
    for f in rows:
        superseded_ids.update(f.supersedes_ids or ())
        if f.supersedes_id is not None:
            superseded_ids.add(f.supersedes_id)
    current = [f for f in rows if f.id not in superseded_ids]
    assert len(current) == 1
    assert current[0].fact == "condensé"

    # Re-pli (clé d'idempotence) : aucune écriture nouvelle.
    gateway2 = build_stub_gateway(session, make_transport(handler), tmp_path)
    written_again = await reduce_mod.fold_facts(
        gateway2, session, work, resolved, prompt_version="v1", model="m"
    )
    assert written_again == 0, "le lot déjà replié n'est pas re-condensé"


async def test_fold_facts_not_triggered_under_limit(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Sous le plafond : aucun appel, les faits restent tels quels."""
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
    extractions = {
        1: _ext([_char("Han")], [_fact("Han", "ami de Lei")]),
    }
    resolved = await _persist_facts(session, work, extractions, tmp_path)
    gateway = build_stub_gateway(session, never_called(), tmp_path)
    written = await reduce_mod.fold_facts(
        gateway, session, work, resolved, prompt_version="v1", model="m"
    )
    assert written == 0


async def test_persist_facts_statut_and_camp(
    session: AsyncSession, tmp_path: Path
) -> None:
    """D-5 : les facettes `statut`/`camp` sont portées par le fait persisté."""
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
    extractions = {
        1: _ext(
            [_char("Han")],
            [_fact("Han", "a rejoint l'Empire", statut="vivant", camp="Empire")],
        ),
    }
    await _persist_facts(session, work, extractions, tmp_path)
    rows = (await session.execute(select(CharacterFactRow))).scalars().all()
    assert rows[0].statut == "vivant"
    assert rows[0].camp == "Empire"
