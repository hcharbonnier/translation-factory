"""W6.2 : familles de bible éditables — alias, faits, matrice, relations, style, genre.

Régime versionné partagé (invariants 2/6/9) : append-only (`auteur="human"`),
verrou optimiste (`expected_version`), invalidation (`invalidate_stale`).
C-5 : le genre est une **décision** humaine (marqueur de personne `human`),
jamais re-tranchée par le pré-passe.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.db import persist
from factory.db.orm import Alias as AliasRow
from factory.db.orm import CharacterFact as CharacterFactRow
from factory.db.orm import Entity as EntityRow
from factory.db.orm import PersonMarker as PersonMarkerRow
from factory.db.orm import Translation
from factory.models.ir import Arc, Chapter, Segment, SegmentType, Work, source_hash
from factory.orchestration.manager import JobManager
from factory.web.app import create_app
from tests.web.conftest import login, make_user, seed_llm_config


def _make_work() -> Work:
    def seg(sid: str, chapter: int, text: str) -> Segment:
        return Segment(
            id=sid,
            chapter_index=chapter,
            index=0,
            source_text=text,
            source_hash=source_hash(text),
            char_count=len(text),
            type=SegmentType.NARRATION,
        )

    return Work(
        id="w1",
        title="Test",
        chapters=[
            Chapter(index=1, segments=[seg("w1.c0001.p00001", 1, "林黛玉醒来。")]),
            Chapter(index=2, segments=[seg("w1.c0002.p00001", 2, "他来到洛阳城。")]),
        ],
        arcs=[Arc(index=0, chapter_start=1, chapter_end=2)],
    )


class Harness:
    def __init__(self, app: Any, session_factory: Any) -> None:
        self.app = app
        self.session_factory = session_factory

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://testserver"
        )


@pytest_asyncio.fixture
async def harness(engine) -> Harness:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    manager = JobManager(session_factory, poll_interval=0.05)
    app = create_app(session_factory, cookie_secure=False, orchestrator=manager)
    await seed_llm_config(session_factory)
    async with app.router.lifespan_context(app):
        async with session_factory() as session:
            await persist.save_work(session, _make_work())
            session.add(
                EntityRow(
                    id="e1", work_id="w1", type="character", canonical_form="林黛玉", first_chapter=1
                )
            )
            session.add(
                EntityRow(
                    id="e2", work_id="w1", type="place", canonical_form="洛阳城", first_chapter=2
                )
            )
            session.add(AliasRow(entity_id="e1", alias_form="林黛玉", frequency=5))
            for i, seg_id in enumerate(["w1.c0001.p00001", "w1.c0002.p00001"]):
                session.add(
                    Translation(
                        segment_id=seg_id,
                        attempt=1,
                        texte="traduction",
                        context_hash="hash-obsolette",
                        idempotency_key=f"tr-{i}",
                        model="m",
                        prompt_version="v3",
                        bible_version=1,
                        status="accepted",
                    )
                )
            await session.commit()
        yield Harness(app, session_factory)


async def _aliases(harness: Harness, entity_id: str) -> list[dict[str, Any]]:
    async with harness.client() as client:
        await login(client, "admin", "admin")
        body = (await client.get(f"/api/works/w1/bible/entities/{entity_id}")).json()
    return body["aliases"]


async def test_add_alias_and_edit_bounds(harness: Harness) -> None:
    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        created = await client.post(
            "/api/works/w1/bible/aliases",
            headers=headers,
            json={"entity_id": "e1", "alias_form": "黛玉", "from_chapter": 1},
        )
        assert created.status_code == 201, created.text
        row = created.json()["row"]
        assert row["version"] == 1
        assert row["auteur"] == "human"
        alias_id = row["id"]

        edited = await client.patch(
            f"/api/works/w1/bible/aliases/{alias_id}",
            headers=headers,
            json={"expected_version": 1, "to_chapter": 2},
        )
        assert edited.status_code == 200, edited.text
        assert edited.json()["row"]["version"] == 2

        conflict = await client.patch(
            f"/api/works/w1/bible/aliases/{alias_id}",
            headers=headers,
            json={"expected_version": 1, "to_chapter": 3},
        )
        assert conflict.status_code == 409

    forms = {a["alias_form"]: a for a in await _aliases(harness, "e1")}
    assert forms["黛玉"]["to_chapter"] == 2
    assert forms["黛玉"]["version"] == 2
    assert forms["黛玉"]["auteur"] == "human"


async def test_alias_form_is_immutable(harness: Harness) -> None:
    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        rows = await _aliases(harness, "e1")
        alias_id = rows[0]["id"]
        response = await client.patch(
            f"/api/works/w1/bible/aliases/{alias_id}",
            headers=headers,
            json={"expected_version": rows[0]["version"], "alias_form": "autre"},
        )
        assert response.status_code == 400
        assert "immuable" in response.json()["detail"]


async def test_fact_edit_supersedes_previous_row(harness: Harness) -> None:
    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        created = await client.post(
            "/api/works/w1/bible/facts",
            headers=headers,
            json={"entity_id": "e1", "fact": "fait initial", "revealed_at_chapter": 1},
        )
        assert created.status_code == 201, created.text
        first = created.json()["row"]
        assert first["version"] == 1

        edited = await client.patch(
            f"/api/works/w1/bible/facts/{first['id']}",
            headers=headers,
            json={"expected_version": 1, "fact": "fait corrigé"},
        )
        assert edited.status_code == 200, edited.text
        second = edited.json()["row"]
        assert second["version"] == 2

        detail = (
            await client.get("/api/works/w1/bible/entities/e1")
        ).json()
        facts = detail["facts"]
        assert [f["fact"] for f in facts] == ["fait corrigé"]
        assert facts[0]["version"] == 2

    # Append-only : les deux lignes restent en base (provenance, invariant 9).
    async with harness.session_factory() as session:
        rows = (await session.execute(select(CharacterFactRow))).scalars().all()
    by_id = {r.id: r for r in rows}
    assert by_id[second["id"]].supersedes_id == first["id"]
    assert by_id[first["id"]].fact == "fait initial"


async def test_gender_edit_is_a_human_decision(harness: Harness) -> None:
    """C-5 : le genre s'édite (`auteur="human"`), append-only, jamais deviné."""
    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        edited = await client.patch(
            "/api/works/w1/bible/entities/e1/gender",
            headers=headers,
            json={"gender": "feminine", "from_chapter": 1},
        )
        assert edited.status_code == 200, edited.text
        body = edited.json()
        assert body["family"] == "gender"
        assert body["row"]["auteur"] == "human"

        overview = (await client.get("/api/works/w1/bible")).json()
        genders = {e["id"]: e["gender"] for e in overview["entities"]}
        assert genders == {"e1": "feminine", "e2": None}
        assert overview["unknown_gender_count"] == 1

        # `gender=None` efface le régime : décision tracée, jamais devinée.
        erased = await client.patch(
            "/api/works/w1/bible/entities/e1/gender",
            headers=headers,
            json={"gender": None},
        )
        assert erased.status_code == 200, erased.text
        assert erased.json()["row"]["auteur"] == "human"
        assert erased.json()["row"]["version"] == 2
        overview = (await client.get("/api/works/w1/bible")).json()
        genders = {e["id"]: e["gender"] for e in overview["entities"]}
        assert genders == {"e1": None, "e2": None}
        assert overview["unknown_gender_count"] == 2

    # Append-only : les marqueurs humains persistent (décision, invariant 2/9).
    async with harness.session_factory() as session:
        markers = (
            (await session.execute(select(PersonMarkerRow).order_by(PersonMarkerRow.id)))
            .scalars()
            .all()
        )
    assert [m.auteur for m in markers] == ["human", "human"]
    assert markers[0].gender == "feminine"
    assert markers[1].gender is None


async def test_address_rule_edit_appends_new_version(harness: Harness) -> None:
    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        created = await client.post(
            "/api/works/w1/bible/address-rules",
            headers=headers,
            json={"entity_a": "e1", "entity_b": "e2", "form": "tu", "from_chapter": 1},
        )
        assert created.status_code == 201, created.text
        first = created.json()["row"]

        edited = await client.patch(
            f"/api/works/w1/bible/address-rules/{first['id']}",
            headers=headers,
            json={"expected_version": first["version"], "form": "vous"},
        )
        assert edited.status_code == 200, edited.text
        assert edited.json()["row"]["version"] == first["version"] + 1

        bad = await client.post(
            "/api/works/w1/bible/address-rules",
            headers=headers,
            json={"entity_a": "e1", "entity_b": "e2", "form": "tutoiement"},
        )
        assert bad.status_code == 422

    bible = None
    async with harness.client() as client:
        await login(client, "admin", "admin")
        bible = (await client.get("/api/works/w1/bible")).json()
    rules = [r for r in bible["address_rules"] if r["entity_a"] == "e1"]
    assert {r["form"] for r in rules} == {"tu", "vous"}
    assert all(r["auteur"] == "human" for r in rules)


async def test_relation_revision_and_label_immutable(harness: Harness) -> None:
    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        created = await client.post(
            "/api/works/w1/bible/relations",
            headers=headers,
            json={
                "subject_id": "e1",
                "object_id": "e2",
                "relation": "allié",
                "evidence": [{"chapter": 1, "quote": "ils firent alliance"}],
                "from_chapter": 1,
            },
        )
        assert created.status_code == 201, created.text
        first = created.json()["row"]

        revised = await client.patch(
            f"/api/works/w1/bible/relations/{first['id']}",
            headers=headers,
            json={
                "expected_version": first["version"],
                "evidence": [
                    {"chapter": 1, "quote": "ils firent alliance"},
                    {"chapter": 2, "quote": "preuve ajoutée"},
                ],
            },
        )
        assert revised.status_code == 200, revised.text
        assert revised.json()["row"]["version"] == 2

        stale = await client.patch(
            f"/api/works/w1/bible/relations/{first['id']}",
            headers=headers,
            json={"expected_version": 1, "from_chapter": 3},
        )
        assert stale.status_code == 409

        relabel = await client.patch(
            f"/api/works/w1/bible/relations/{revised.json()['row']['id']}",
            headers=headers,
            json={"expected_version": 2, "relation": "ennemi"},
        )
        assert relabel.status_code == 400
        assert "évolution" in relabel.json()["detail"]

        bible = (await client.get("/api/works/w1/bible")).json()
    relations = [r for r in bible["relations"] if r["relation"] == "allié"]
    assert len(relations) == 2  # append-only : v1 + v2
    assert relations[-1]["evidence"] == [
        {"chapter": 1, "quote": "ils firent alliance"},
        {"chapter": 2, "quote": "preuve ajoutée"},
    ]


async def test_style_edit_versions_and_conflict(harness: Harness) -> None:
    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        first = await client.patch(
            "/api/works/w1/bible/style",
            headers=headers,
            json={"expected_version": 0, "content": {"tone": "soutenu"}},
        )
        assert first.status_code == 200, first.text
        assert first.json()["row"]["version"] == 1

        conflict = await client.patch(
            "/api/works/w1/bible/style",
            headers=headers,
            json={"expected_version": 0, "content": {"tone": "neutre"}},
        )
        assert conflict.status_code == 409

        second = await client.patch(
            "/api/works/w1/bible/style",
            headers=headers,
            json={"expected_version": 1, "content": {"tone": "neutre"}},
        )
        assert second.status_code == 200
        assert second.json()["row"]["version"] == 2

        bible = (await client.get("/api/works/w1/bible")).json()
    assert bible["style_version"] == 2
    assert bible["style_guide"] == {"tone": "neutre"}
    assert bible["style_auteur"] == "human"


async def test_family_edits_invalidate_stale_translations(harness: Harness) -> None:
    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        response = await client.post(
            "/api/works/w1/bible/facts",
            headers=headers,
            json={"entity_id": "e1", "fact": "nouveau fait", "revealed_at_chapter": 1},
        )
        assert response.status_code == 201
        impact = response.json()["impact"]
        assert impact is not None
        assert impact["segment_count"] >= 1

    async with harness.session_factory() as session:
        rows = (await session.execute(select(Translation))).scalars().all()
    assert sorted(r.status for r in rows) == ["stale", "stale"]


async def test_reader_cannot_edit_families(make_client, app) -> None:
    await make_user(app, "lecteur", "motdepasse1", "reader")
    client = await make_client()
    headers = await login(client, "lecteur", "motdepasse1")
    for method, path, payload in (
        ("POST", "/api/works/w1/bible/aliases", {"entity_id": "e1", "alias_form": "x"}),
        ("PATCH", "/api/works/w1/bible/style", {"expected_version": 0, "content": {}}),
    ):
        response = await client.request(method, path, headers=headers, json=payload)
        assert response.status_code == 403
