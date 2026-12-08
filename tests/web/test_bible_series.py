"""S12.3: grouped, read-only series bible view."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.db.orm import Chapter as ChapterRow
from factory.db.orm import Entity as EntityRow
from factory.db.orm import TermDecision as TermDecisionRow
from factory.db.orm import Work as WorkRow
from factory.db.orm import WorkRelation as WorkRelationRow
from tests.web.conftest import login


async def _seed_series(engine: Any) -> int:
    """Seed a component (w1, w2, w3), an unrelated work (w9), and provenance."""
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        session.add_all(
            [
                WorkRow(id="w1", title="Tome 1", source_language="zh-s", target_language="fr"),
                WorkRow(id="w2", title="Tome 2", source_language="zh-s", target_language="fr"),
                WorkRow(id="w3", title="Spin-off", source_language="zh-s", target_language="fr"),
                WorkRow(id="w9", title="Autre", source_language="zh-s", target_language="fr"),
            ]
        )
        await session.flush()
        session.add_all(
            [
                WorkRelationRow(work_id="w2", related_work_id="w1", kind="sequel"),
                WorkRelationRow(work_id="w3", related_work_id="w1", kind="same_universe"),
            ]
        )
        session.add_all(
            [
                ChapterRow(id="w1.c1", work_id="w1", index=1, status="translated"),
                ChapterRow(id="w2.c1", work_id="w2", index=1, status="translated"),
                ChapterRow(id="w2.c2", work_id="w2", index=2, status="flagged"),
                ChapterRow(id="w3.c1", work_id="w3", index=1, status="ingested"),
                ChapterRow(id="w9.c1", work_id="w9", index=1, status="ingested"),
            ]
        )
        session.add(
            EntityRow(
                id="e1",
                work_id="w1",
                type="character",
                canonical_form="Hero",
                first_chapter=1,
            )
        )
        await session.flush()
        parent_decision = TermDecisionRow(
            entity_id="e1",
            target_form="Heros",
            strategie="transcription",
            version=1,
            auteur="nomenclature",
        )
        session.add(parent_decision)
        await session.flush()
        session.add_all(
            [
                EntityRow(
                    id="e2",
                    work_id="w2",
                    type="character",
                    canonical_form="Hero",
                    first_chapter=0,
                    origin_work_id="w1",
                    origin_ref_id="e1",
                ),
                EntityRow(
                    id="e3",
                    work_id="w2",
                    type="place",
                    canonical_form="Ville",
                    first_chapter=1,
                ),
                EntityRow(
                    id="e6",
                    work_id="w2",
                    type="item",
                    canonical_form="Relique",
                    first_chapter=1,
                ),
                EntityRow(
                    id="e4",
                    work_id="w3",
                    type="character",
                    canonical_form="Hero",
                    first_chapter=0,
                    origin_work_id="w1",
                    origin_ref_id="e1",
                ),
                EntityRow(
                    id="e5",
                    work_id="w9",
                    type="character",
                    canonical_form="Other",
                    first_chapter=1,
                ),
            ]
        )
        session.add_all(
            [
                TermDecisionRow(
                    entity_id="e2",
                    target_form="Heros",
                    strategie="transcription",
                    version=1,
                    auteur="inherited",
                    origin_work_id="w1",
                    origin_ref_id=str(parent_decision.id),
                ),
                TermDecisionRow(
                    entity_id="e3",
                    target_form="La Ville",
                    strategie="translation",
                    version=1,
                    auteur="human",
                ),
                TermDecisionRow(
                    entity_id="e4",
                    target_form="Heros",
                    strategie="transcription",
                    version=1,
                    auteur="inherited",
                    origin_work_id="w1",
                    origin_ref_id=str(parent_decision.id),
                ),
                TermDecisionRow(
                    entity_id="e5",
                    target_form="Autre",
                    strategie="translation",
                    version=1,
                    auteur="human",
                ),
            ]
        )
        await session.commit()
        return int(parent_decision.id)


async def test_series_bible_groups_relations_and_provenance(engine, client) -> None:
    parent_decision_id = await _seed_series(engine)
    async with client:
        await login(client, "admin", "admin")
        response = await client.get("/api/works/w2/bible/series")
        assert response.status_code == 200, response.text
        body = response.json()

        assert body["series_key"] == "w1"
        assert body["focus_work_id"] == "w2"
        assert [work["id"] for work in body["works"]] == ["w1", "w2", "w3"]
        assert "w9" not in {work["id"] for work in body["works"]}

        relations = {
            (relation["work_id"], relation["related_work_id"], relation["kind"])
            for relation in body["relations"]
        }
        assert ("w2", "w1", "sequel") in relations
        assert ("w3", "w1", "same_universe") in relations

        entries = {
            (entry["work_id"], entry["entity_id"]): entry for entry in body["entries"]
        }
        inherited = entries[("w2", "e2")]
        assert inherited["inherited"] is True
        assert inherited["auteur"] == "inherited"
        assert inherited["origin_work_id"] == "w1"
        assert inherited["origin_ref_id"] == str(parent_decision_id)
        assert inherited["origin_work_title"] == "Tome 1"
        assert inherited["target_form"] == "Heros"

        local = entries[("w2", "e3")]
        assert local["inherited"] is False
        assert local["auteur"] == "human"
        assert local["origin_work_id"] is None
        assert local["origin_ref_id"] is None

        undecided = entries[("w2", "e6")]
        assert undecided["target_form"] is None
        assert undecided["auteur"] is None
        assert undecided["inherited"] is False

        work_two = next(work for work in body["works"] if work["id"] == "w2")
        assert work_two["chapter_count"] == 2
        assert work_two["chapter_status"] == {"translated": 1, "flagged": 1}
        assert work_two["inherited_decisions"] == 1
        assert work_two["local_decisions"] == 1
        assert work_two["undecided_entities"] == 1
        assert work_two["bible_version"] == 1

        from_third = await client.get("/api/works/w3/bible/series")
        assert from_third.status_code == 200
        assert from_third.json()["series_key"] == "w1"
        assert from_third.json()["focus_work_id"] == "w3"


async def test_series_bible_is_read_only(engine, client) -> None:
    await _seed_series(engine)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    decision_query = (
        select(
            TermDecisionRow.entity_id,
            TermDecisionRow.version,
            TermDecisionRow.auteur,
            TermDecisionRow.target_form,
            TermDecisionRow.origin_ref_id,
        )
        .order_by(TermDecisionRow.entity_id, TermDecisionRow.version)
    )
    async with factory() as session:
        before = {
            "entities": (await session.execute(select(func.count(EntityRow.id)))).scalar_one(),
            "decisions": (await session.execute(select(func.count(TermDecisionRow.id)))).scalar_one(),
            "relations": (await session.execute(select(func.count(WorkRelationRow.id)))).scalar_one(),
            "decision_rows": (await session.execute(decision_query)).all(),
        }

    async with client:
        await login(client, "admin", "admin")
        response = await client.get("/api/works/w2/bible/series")
        assert response.status_code == 200

    async with factory() as session:
        after = {
            "entities": (await session.execute(select(func.count(EntityRow.id)))).scalar_one(),
            "decisions": (await session.execute(select(func.count(TermDecisionRow.id)))).scalar_one(),
            "relations": (await session.execute(select(func.count(WorkRelationRow.id)))).scalar_one(),
            "decision_rows": (await session.execute(decision_query)).all(),
        }
    assert after == before


async def test_series_bible_single_work_without_relations(engine, client) -> None:
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        session.add(WorkRow(id="solo", title="Solo", source_language="zh-s", target_language="fr"))
        await session.commit()

    async with client:
        await login(client, "admin", "admin")
        response = await client.get("/api/works/solo/bible/series")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["series_key"] == "solo"
        assert [work["id"] for work in body["works"]] == ["solo"]
        assert body["relations"] == []
        assert body["entries"] == []


async def test_series_bible_unknown_work(client) -> None:
    async with client:
        await login(client, "admin", "admin")
        response = await client.get("/api/works/absent/bible/series")
        assert response.status_code == 404
