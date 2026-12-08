"""S12.3: grouped, read-only series bible view."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.db.orm import Chapter as ChapterRow
from factory.db.orm import Entity as EntityRow
from factory.db.orm import Segment as SegmentRow
from factory.db.orm import TermDecision as TermDecisionRow
from factory.db.orm import Translation as TranslationRow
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
            SegmentRow(
                id="w2.s1",
                chapter_id="w2.c1",
                index=1,
                source_text="source",
                source_hash="a" * 64,
                char_count=6,
            )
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
        session.add(
            TranslationRow(
                segment_id="w2.s1",
                attempt=1,
                texte="target",
                context_hash="context-hash",
                idempotency_key="idem-1",
                bible_version=1,
            )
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
        assert body["total_entries"] == 5
        assert body["limit"] == 500
        assert body["offset"] == 0
        assert body["truncated"] is False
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

        again = await client.get("/api/works/w2/bible/series")
        assert again.status_code == 200
        again_body = again.json()
        assert [work["id"] for work in again_body["works"]] == [
            work["id"] for work in body["works"]
        ]
        assert [(entry["work_id"], entry["entity_id"]) for entry in again_body["entries"]] == [
            (entry["work_id"], entry["entity_id"]) for entry in body["entries"]
        ]

        post = await client.post("/api/works/w2/bible/series")
        assert post.status_code == 405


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
    translation_query = select(
        TranslationRow.id,
        TranslationRow.context_hash,
        TranslationRow.bible_version,
        TranslationRow.texte,
    ).order_by(TranslationRow.id)
    async with factory() as session:
        before = {
            "entities": (await session.execute(select(func.count(EntityRow.id)))).scalar_one(),
            "decisions": (await session.execute(select(func.count(TermDecisionRow.id)))).scalar_one(),
            "relations": (await session.execute(select(func.count(WorkRelationRow.id)))).scalar_one(),
            "decision_rows": (await session.execute(decision_query)).all(),
            "translation_rows": (await session.execute(translation_query)).all(),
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
            "translation_rows": (await session.execute(translation_query)).all(),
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


async def test_series_bible_requires_auth(client) -> None:
    async with client:
        response = await client.get("/api/works/w1/bible/series")
    assert response.status_code == 401


async def test_series_bible_handles_multi_parent_and_cycle(engine, client) -> None:
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        session.add_all(
            [
                WorkRow(id="a", title="A", source_language="zh-s", target_language="fr"),
                WorkRow(id="b", title="B", source_language="zh-s", target_language="fr"),
                WorkRow(id="c", title="C", source_language="zh-s", target_language="fr"),
            ]
        )
        await session.flush()
        session.add_all(
            [
                WorkRelationRow(work_id="b", related_work_id="a", kind="sequel"),
                WorkRelationRow(work_id="c", related_work_id="b", kind="sequel"),
                WorkRelationRow(work_id="c", related_work_id="a", kind="same_universe"),
                WorkRelationRow(work_id="a", related_work_id="c", kind="sequel"),
            ]
        )
        await session.commit()

    async with client:
        await login(client, "admin", "admin")
        response = await client.get("/api/works/b/bible/series")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["series_key"] == "a"
        assert [work["id"] for work in body["works"]] == ["a", "b", "c"]
        assert len(body["relations"]) == 4


async def test_series_bible_shows_origin_outside_component(engine, client) -> None:
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        session.add_all(
            [
                WorkRow(id="w1", title="Current", source_language="zh-s", target_language="fr"),
                WorkRow(id="w2", title="Next", source_language="zh-s", target_language="fr"),
                WorkRow(id="origin", title="Origin work", source_language="zh-s", target_language="fr"),
            ]
        )
        await session.flush()
        session.add(WorkRelationRow(work_id="w2", related_work_id="w1", kind="sequel"))
        session.add(
            EntityRow(
                id="e2",
                work_id="w2",
                type="character",
                canonical_form="Hero",
                first_chapter=1,
                origin_work_id="origin",
                origin_ref_id="old-entity",
            )
        )
        await session.flush()
        session.add(
            TermDecisionRow(
                entity_id="e2",
                target_form="Heros",
                version=1,
                auteur="inherited",
                origin_work_id="origin",
                origin_ref_id="old-decision",
            )
        )
        await session.commit()

    async with client:
        await login(client, "admin", "admin")
        response = await client.get("/api/works/w2/bible/series")
        assert response.status_code == 200, response.text
        body = response.json()
        assert [work["id"] for work in body["works"]] == ["w1", "w2"]
        assert "origin" not in {work["id"] for work in body["works"]}
        entry = body["entries"][0]
        assert entry["inherited"] is True
        assert entry["origin_work_id"] == "origin"
        assert entry["origin_ref_id"] == "old-decision"
        assert entry["origin_work_title"] == "Origin work"


async def test_series_bible_limit_bounds_large_series(engine, client) -> None:
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        session.add_all(
            [
                WorkRow(id=f"w{index:02d}", title=f"T{index}", source_language="zh-s", target_language="fr")
                for index in range(12)
            ]
        )
        await session.flush()
        session.add_all(
            [
                WorkRelationRow(
                    work_id=f"w{index:02d}",
                    related_work_id=f"w{index - 1:02d}",
                    kind="sequel",
                )
                for index in range(1, 12)
            ]
        )
        session.add_all(
            [
                EntityRow(
                    id=f"e{index:02d}",
                    work_id=f"w{index:02d}",
                    type="character",
                    canonical_form=f"E{index:02d}",
                    first_chapter=1,
                )
                for index in range(12)
            ]
        )
        await session.flush()
        session.add_all(
            [
                TermDecisionRow(
                    entity_id=f"e{index:02d}",
                    target_form=f"T{index:02d}",
                    version=1,
                    auteur="human",
                )
                for index in range(12)
            ]
        )
        await session.commit()

    async with client:
        await login(client, "admin", "admin")
        first = await client.get("/api/works/w05/bible/series?limit=5")
        assert first.status_code == 200, first.text
        body = first.json()
        assert len(body["works"]) == 12
        assert body["total_entries"] == 12
        assert body["limit"] == 5
        assert body["offset"] == 0
        assert body["truncated"] is True
        assert [entry["work_id"] for entry in body["entries"]] == [
            "w00",
            "w01",
            "w02",
            "w03",
            "w04",
        ]

        last = await client.get("/api/works/w05/bible/series?limit=5&offset=10")
        assert last.status_code == 200, last.text
        last_body = last.json()
        assert last_body["offset"] == 10
        assert last_body["truncated"] is False
        assert [entry["work_id"] for entry in last_body["entries"]] == ["w10", "w11"]

        invalid = await client.get("/api/works/w05/bible/series?limit=0")
        assert invalid.status_code == 422
