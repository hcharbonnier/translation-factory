"""Marqueurs de personne et genre réduit (C-2, D-Q1) : vote pondéré, append-only."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db import persist
from factory.db.orm import Entity as EntityRow
from factory.db.orm import PersonMarker as PersonMarkerRow
from factory.models.bible import (
    EntityType,
    PersonMarker,
    gender_at_date,
    genders_at_date,
)
from factory.models.ir import Work
from factory.models.prepass import (
    ChapterExtraction,
    ExtractedAddress,
    ExtractedEntity,
    ExtractedSelfRef,
    RegisterInfo,
)
from factory.prepass import reduce as reduce_mod
from tests.helpers import build_stub_gateway, never_called


def _ext(
    entities: list[ExtractedEntity] | None = None,
    *,
    self_refs: list[ExtractedSelfRef] | None = None,
    addresses: list[ExtractedAddress] | None = None,
) -> ChapterExtraction:
    return ChapterExtraction(
        entities=entities or [],
        self_refs=self_refs or [],
        address_forms=addresses or [],
        register_info=RegisterInfo(dominant="martial"),
        summary="Résumé.",
    )


def _char(form: str, **kwargs: object) -> ExtractedEntity:
    return ExtractedEntity(
        form=form, type=EntityType.CHARACTER, role="protagonist", **kwargs
    )


# --- reduce_gender : vote majoritaire pondéré par les preuves ---------------


def test_reduce_gender_weighted_by_evidence() -> None:
    """La preuve source double le poids : un vote nu ne l'emporte pas sur une preuve."""
    votes = [
        (1, "masculine", 1),
        (1, "feminine", 2),
    ]
    assert reduce_mod.reduce_gender(votes) == ("feminine", 1)


def test_reduce_gender_transition_wins_at_date() -> None:
    """Une transition explicite l'emporte à date : le dernier régime fait foi."""
    votes = [
        (1, "masculine", 2),
        (2, "masculine", 1),
        (50, "feminine", 2),
        (51, "feminine", 1),
    ]
    gender, from_chapter = reduce_mod.reduce_gender(votes)
    assert gender == "feminine"
    assert from_chapter == 50


def test_reduce_gender_tie_is_unknown_then_reported() -> None:
    """Égalité de poids sur un chapitre : `unknown`, jamais un pile-ou-face."""
    assert reduce_mod.reduce_gender([(1, "masculine", 1), (1, "feminine", 1)]) == (None, None)
    # Le régime suivant reprend : l'`unknown` n'est pas un régime.
    votes = [(1, "masculine", 1), (1, "feminine", 1), (2, "masculine", 2)]
    assert reduce_mod.reduce_gender(votes) == ("masculine", 2)


def test_reduce_gender_no_votes_is_undecided() -> None:
    """Rien observé = rien décidé (jamais deviné, invariant 2)."""
    assert reduce_mod.reduce_gender([]) == (None, None)
    assert reduce_mod.reduce_gender([(1, "unknown", 1)]) == (None, None)


# --- gender_at_date : régime à date, décision humaine -----------------------


def test_gender_at_date_human_erase_is_a_decision() -> None:
    """C-5 : `gender=None` humain efface le régime — les votes ne reviennent pas."""
    markers = [
        PersonMarker(
            id=1,
            entity_id="w1.e1",
            kind="gender",
            form="Han",
            gender="masculine",
            chapter=1,
            version=1,
            auteur="prepass",
        ),
        PersonMarker(
            id=2,
            entity_id="w1.e1",
            kind="gender",
            form="genre (webui)",
            gender=None,
            chapter=2,
            version=2,
            auteur="human",
        ),
    ]
    # Anti-spoiler : avant l'effacement, l'observation reste en vigueur.
    assert gender_at_date(markers, "w1.e1", 1) == "masculine"
    # À date, l'effacement est une décision : jamais re-tranchée par les votes.
    assert gender_at_date(markers, "w1.e1", 2) == "unknown"
    assert genders_at_date(markers, 2) == {"w1.e1": "unknown"}


def test_gender_at_date_last_human_decision_wins() -> None:
    """Le dernier marqueur humain l'emporte, y compris pour effacer un choix antérieur."""
    markers = [
        PersonMarker(
            id=1,
            entity_id="w1.e1",
            kind="gender",
            form="Han",
            gender="feminine",
            chapter=2,
            version=1,
            auteur="human",
        ),
        PersonMarker(
            id=2,
            entity_id="w1.e1",
            kind="gender",
            form="genre (webui)",
            gender=None,
            chapter=5,
            version=2,
            auteur="human",
        ),
    ]
    assert gender_at_date(markers, "w1.e1", 4) == "feminine"
    assert gender_at_date(markers, "w1.e1", 5) == "unknown"


# --- persistance : marqueurs append-only + genre sur l'entité ---------------


async def test_person_markers_persisted_and_gender_reduced(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Genre observé → marqueurs append-only (votes) + `entities.gender` réduit."""
    gateway = build_stub_gateway(session, never_called(), tmp_path)
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
    extractions = {
        1: _ext([_char("Han", gender="masculine", gender_evidence="他 entra.")]),
        2: _ext([_char("Han", gender="masculine")]),
    }
    resolved = await reduce_mod.resolve_entities(
        gateway, session, work, extractions, prompt_version="v1", model="m"
    )
    assert resolved[0].gender == "masculine"
    assert resolved[0].gender_from_chapter == 1
    await reduce_mod.persist_entities(session, work, resolved)
    written = await reduce_mod.persist_person_markers(session, work, extractions, resolved)
    await session.commit()

    assert written == 2
    rows = (await session.execute(select(PersonMarkerRow))).scalars().all()
    assert [(m.kind, m.form, m.gender, m.chapter) for m in rows] == [
        ("gender", "Han", "masculine", 1),
        ("gender", "Han", "masculine", 2),
    ]
    assert rows[0].evidence == "他 entra."
    entity = (await session.execute(select(EntityRow))).scalars().one()
    assert entity.gender == "masculine"
    assert entity.gender_from_chapter == 1

    # Re-jeu : append-only, aucune écriture nouvelle.
    written_again = await reduce_mod.persist_person_markers(
        session, work, extractions, resolved
    )
    assert written_again == 0


async def test_person_markers_self_ref_and_honorific(
    session: AsyncSession, tmp_path: Path
) -> None:
    """Auto-désignation (registre) et honorifique (locuteur) sont datés."""
    gateway = build_stub_gateway(session, never_called(), tmp_path)
    work = Work(id="w1", title="T")
    await persist.save_work(session, work)
    extractions = {
        1: _ext(
            [_char("Han"), _char("Lei")],
            self_refs=[ExtractedSelfRef(entity="Han", form="俺", register="familier")],
            addresses=[
                ExtractedAddress(
                    subject="Han", object="Lei", form="vous", evidence="", honorific="様"
                )
            ],
        )
    }
    resolved = await reduce_mod.resolve_entities(
        gateway, session, work, extractions, prompt_version="v1", model="m"
    )
    await reduce_mod.persist_entities(session, work, resolved)
    written = await reduce_mod.persist_person_markers(session, work, extractions, resolved)
    await session.commit()
    assert written == 2

    rows = (await session.execute(select(PersonMarkerRow))).scalars().all()
    by_kind = {m.kind: m for m in rows}
    self_ref = by_kind["self_ref"]
    assert self_ref.form == "俺"
    assert self_ref.register == "familier"
    honorific = by_kind["honorific"]
    assert honorific.form == "様"
    assert honorific.peer_entity_id == reduce_mod.entity_id("w1", "Han")
    assert honorific.entity_id == reduce_mod.entity_id("w1", "Lei")
