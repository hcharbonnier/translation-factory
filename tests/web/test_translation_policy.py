"""Politique de traduction des noms : API, defaut ``auto``, heritage de serie."""

from __future__ import annotations

from datetime import datetime

import httpx
from sqlalchemy import select

from factory.bible.inherit import declare_relation
from factory.db.orm import AuditLog
from factory.db.orm import Work as WorkRow
from factory.models.relations import RelationKind
from factory.translation_policy import (
    default_measurements,
    name_policy_fingerprint,
    normalize_policy,
    policy_fingerprint,
)
from tests.web.conftest import login, make_user


def _policy(**overrides: str) -> dict[str, str]:
    return normalize_policy(overrides)


async def _seed_work(app, work_id: str, *, policy=None, origin=None) -> None:
    async with app.state.session_factory() as session:
        session.add(
            WorkRow(
                id=work_id,
                title=f"Oeuvre {work_id}",
                source_language="zh-s",
                target_language="fr",
                translation_policy=policy,
                translation_policy_origin=origin,
            )
        )
        await session.commit()


async def test_policy_default_is_auto_and_visible_in_work_detail(app_lifespan) -> None:
    await _seed_work(app_lifespan, "w1")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_lifespan), base_url="http://testserver"
    ) as client:
        await login(client, "admin", "admin")
        response = await client.get("/api/works/w1/translation-policy")
        assert response.status_code == 200
        assert response.json() == {
            "characters": "auto",
            "organizations": "auto",
            "places": "auto",
            "measurements": {
                "distance": "original",
                "weight": "original",
                "volume": "original",
                "area": "original",
                "speed": "original",
                "temperature": "original",
            },
            "times": "auto",
            "origin": None,
            "origin_title": None,
            "confirmed_at": None,
        }
        detail = await client.get("/api/works/w1")
        assert detail.status_code == 200
        assert detail.json()["translation_policy"]["places"] == "auto"
        assert detail.json()["translation_policy"]["measurements"]["distance"] == "original"
        assert detail.json()["translation_policy"]["times"] == "auto"
        assert detail.json()["translation_policy"]["confirmed_at"] is None
        assert (await client.get("/api/works/absente/translation-policy")).status_code == 404


async def test_policy_put_round_trip_validation_audit_and_archived_guard(app_lifespan) -> None:
    await _seed_work(app_lifespan, "w1", policy=_policy(characters="keep"), origin="w0")
    await make_user(app_lifespan, "editor", "editor", "editor")
    await make_user(app_lifespan, "reader", "reader", "reader")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_lifespan), base_url="http://testserver"
    ) as client:
        editor_headers = await login(client, "editor", "editor")
        put = await client.put(
            "/api/works/w1/translation-policy",
            headers=editor_headers,
            json={
                "characters": "meaningful",
                "organizations": "translate",
                "places": "keep",
                "measurements": {
                    "distance": "metric",
                    "weight": "imperial",
                    "volume": "original",
                    "area": "original",
                    "speed": "original",
                    "temperature": "celsius",
                },
                "times": "24h",
            },
        )
        assert put.status_code == 200, put.text
        body = put.json()
        assert {k: body[k] for k in ("characters", "organizations", "places")} == {
            "characters": "meaningful",
            "organizations": "translate",
            "places": "keep",
        }
        assert body["measurements"] == {
            "distance": "metric",
            "weight": "imperial",
            "volume": "original",
            "area": "original",
            "speed": "original",
            "temperature": "celsius",
        }
        assert body["times"] == "24h"
        assert body["origin"] is None
        assert body["origin_title"] is None
        confirmed_at = body["confirmed_at"]
        assert isinstance(confirmed_at, str), "le PUT explicite confirme la politique"
        parsed = datetime.fromisoformat(confirmed_at.replace("Z", "+00:00"))
        again = await client.get("/api/works/w1/translation-policy")
        assert again.json()["organizations"] == "translate"
        assert again.json()["measurements"]["distance"] == "metric"
        assert again.json()["measurements"]["temperature"] == "celsius"
        assert again.json()["times"] == "24h"
        returned = datetime.fromisoformat(
            again.json()["confirmed_at"].replace("Z", "+00:00")
        )
        assert returned.replace(tzinfo=None) == parsed.replace(tzinfo=None), (
            "GET renvoie la confirmation (SQLite perd la timezone au stockage)"
        )

        invalid = await client.put(
            "/api/works/w1/translation-policy",
            headers=editor_headers,
            json={"characters": "pinyin", "organizations": "auto", "places": "auto"},
        )
        assert invalid.status_code == 422

        invalid_measurement = await client.put(
            "/api/works/w1/translation-policy",
            headers=editor_headers,
            json={
                "characters": "auto",
                "organizations": "auto",
                "places": "auto",
                "measurements": {"temperature": "metric"},
            },
        )
        assert invalid_measurement.status_code == 422

        invalid_times = await client.put(
            "/api/works/w1/translation-policy",
            headers=editor_headers,
            json={"times": "clock"},
        )
        assert invalid_times.status_code == 422

        async with app_lifespan.state.session_factory() as session:
            actions = (
                (await session.execute(select(AuditLog.action))).scalars().all()
            )
            assert "work.translation_policy.update" in actions

        reader_headers = await login(client, "reader", "reader")
        forbidden = await client.put(
            "/api/works/w1/translation-policy",
            headers=reader_headers,
            json={"characters": "auto", "organizations": "auto", "places": "auto"},
        )
        assert forbidden.status_code == 403

    async with app_lifespan.state.session_factory() as session:
        work = await session.get(WorkRow, "w1")
        assert work is not None
        work.archived_at = work.ingested_at
        await session.commit()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_lifespan), base_url="http://testserver"
    ) as client:
        headers = await login(client, "admin", "admin")
        archived = await client.put(
            "/api/works/w1/translation-policy",
            headers=headers,
            json={"characters": "keep", "organizations": "auto", "places": "auto"},
        )
        assert archived.status_code == 409


async def test_series_inheritance_copies_only_when_unset_and_keeps_local_choice(
    session,
) -> None:
    parent_policy = _policy(characters="keep", organizations="translate")
    session.add(
        WorkRow(
            id="parent",
            title="Parent",
            source_language="zh-s",
            target_language="fr",
            translation_policy=parent_policy,
        )
    )
    session.add(
        WorkRow(id="child", title="Child", source_language="zh-s", target_language="fr")
    )
    session.add(
        WorkRow(
            id="local",
            title="Local",
            source_language="zh-s",
            target_language="fr",
            translation_policy=_policy(places="translate"),
        )
    )
    await session.commit()

    await declare_relation(session, "child", "parent", RelationKind.SEQUEL)
    await declare_relation(session, "local", "parent", RelationKind.SEQUEL)
    await session.commit()

    child = await session.get(WorkRow, "child")
    assert child is not None
    assert normalize_policy(child.translation_policy) == parent_policy
    assert child.translation_policy_origin == "parent"

    local = await session.get(WorkRow, "local")
    assert local is not None
    assert normalize_policy(local.translation_policy) == _policy(places="translate")
    assert local.translation_policy_origin is None, "un choix local n'est jamais ecrase"

    # Idempotent : re-declarer ne change rien.
    await declare_relation(session, "child", "parent", RelationKind.SEQUEL)
    await session.commit()
    child = await session.get(WorkRow, "child")
    assert child is not None
    assert child.translation_policy_origin == "parent"


async def test_policy_put_preserves_sections_not_provided(app_lifespan) -> None:
    """Un PUT partiel ne remet jamais l'autre section a zero (compatibilite)."""
    initial = normalize_policy(
        {
            "characters": "keep",
            "measurements": {"distance": "metric", "temperature": "celsius"},
            "times": "12h",
        }
    )
    await _seed_work(app_lifespan, "w1", policy=initial, origin="w0")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_lifespan), base_url="http://testserver"
    ) as client:
        headers = await login(client, "admin", "admin")
        names_only = await client.put(
            "/api/works/w1/translation-policy",
            headers=headers,
            json={"characters": "translate", "organizations": "auto", "places": "auto"},
        )
        assert names_only.status_code == 200, names_only.text
        body = names_only.json()
        assert body["characters"] == "translate"
        assert body["measurements"]["distance"] == "metric"
        assert body["measurements"]["temperature"] == "celsius"
        assert body["times"] == "12h", "un client legacy ne remet pas les heures a auto"
        assert body["origin"] is None

        measurements_only = await client.put(
            "/api/works/w1/translation-policy",
            headers=headers,
            json={"measurements": {"weight": "imperial"}},
        )
        assert measurements_only.status_code == 200, measurements_only.text
        merged = measurements_only.json()
        assert merged["characters"] == "translate"
        assert merged["organizations"] == "auto"
        assert merged["places"] == "auto"
        assert merged["measurements"]["weight"] == "imperial"
        assert merged["measurements"]["distance"] == "metric"
        assert merged["measurements"]["temperature"] == "celsius"
        assert merged["times"] == "12h"

        times_only = await client.put(
            "/api/works/w1/translation-policy",
            headers=headers,
            json={"times": "24h"},
        )
        assert times_only.status_code == 200, times_only.text
        hours = times_only.json()
        assert hours["times"] == "24h"
        assert hours["characters"] == "translate"
        assert hours["measurements"]["weight"] == "imperial"


async def test_inheritance_skips_parent_without_explicit_policy(session) -> None:
    session.add(
        WorkRow(id="parent", title="Parent", source_language="zh-s", target_language="fr")
    )
    session.add(
        WorkRow(id="child", title="Child", source_language="zh-s", target_language="fr")
    )
    await session.commit()
    await declare_relation(session, "child", "parent", RelationKind.SAME_UNIVERSE)
    await session.commit()
    child = await session.get(WorkRow, "child")
    assert child is not None
    assert child.translation_policy is None
    assert child.translation_policy_origin is None


async def test_reader_can_get_policy(app_lifespan) -> None:
    await _seed_work(app_lifespan, "w1")
    await make_user(app_lifespan, "reader", "reader", "reader")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_lifespan), base_url="http://testserver"
    ) as client:
        await login(client, "reader", "reader")
        assert (await client.get("/api/works/w1/translation-policy")).status_code == 200


async def test_legacy_policy_without_measurements_normalizes_safely(app_lifespan) -> None:
    await _seed_work(app_lifespan, "w1", policy={"characters": "keep"})
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_lifespan), base_url="http://testserver"
    ) as client:
        await login(client, "admin", "admin")
        response = await client.get("/api/works/w1/translation-policy")
        assert response.status_code == 200
        body = response.json()
        assert body["characters"] == "keep"
        assert body["measurements"] == default_measurements()
        assert body["times"] == "auto"


async def test_legacy_policy_with_unknown_times_normalizes_to_auto(app_lifespan) -> None:
    """Une valeur stockee inconnue est lue comme ``auto`` (degradation sure)."""
    await _seed_work(app_lifespan, "w1", policy={"characters": "keep", "times": "clock"})
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_lifespan), base_url="http://testserver"
    ) as client:
        headers = await login(client, "admin", "admin")
        response = await client.get("/api/works/w1/translation-policy")
        assert response.status_code == 200
        assert response.json()["times"] == "auto"
        detail = await client.get("/api/works/w1")
        assert detail.json()["translation_policy"]["times"] == "auto"
        names_only = await client.put(
            "/api/works/w1/translation-policy",
            headers=headers,
            json={"characters": "auto", "organizations": "auto", "places": "auto"},
        )
        assert names_only.status_code == 200
        assert names_only.json()["times"] == "auto"


async def test_series_inheritance_copies_measurements_and_keeps_local_choice(
    session,
) -> None:
    parent_policy = normalize_policy(
        {
            "characters": "keep",
            "measurements": {"distance": "metric", "temperature": "celsius"},
        }
    )
    session.add(
        WorkRow(
            id="parent",
            title="Parent",
            source_language="zh-s",
            target_language="fr",
            translation_policy=parent_policy,
        )
    )
    session.add(
        WorkRow(id="child", title="Child", source_language="zh-s", target_language="fr")
    )
    session.add(
        WorkRow(
            id="local",
            title="Local",
            source_language="zh-s",
            target_language="fr",
            translation_policy=normalize_policy(
                {"measurements": {"weight": "imperial"}}
            ),
        )
    )
    await session.commit()

    await declare_relation(session, "child", "parent", RelationKind.SEQUEL)
    await declare_relation(session, "local", "parent", RelationKind.SEQUEL)
    await session.commit()

    child = await session.get(WorkRow, "child")
    assert child is not None
    assert normalize_policy(child.translation_policy) == parent_policy
    assert child.translation_policy_origin == "parent"

    local = await session.get(WorkRow, "local")
    assert local is not None
    normalized_local = normalize_policy(local.translation_policy)
    assert normalized_local["measurements"]["weight"] == "imperial"
    assert normalized_local["measurements"]["distance"] == "original"
    assert normalized_local["characters"] == "auto", "un choix de mesure n'ecrase pas les noms"
    assert local.translation_policy_origin is None, "un choix local n'est jamais ecrase"

async def test_series_inheritance_does_not_copy_time_format(session) -> None:
    """La convention horaire est locale a l'oeuvre : jamais heritee de la serie."""
    parent_policy = normalize_policy({"characters": "keep", "times": "12h"})
    session.add(
        WorkRow(
            id="parent",
            title="Parent",
            source_language="zh-s",
            target_language="fr",
            translation_policy=parent_policy,
        )
    )
    session.add(
        WorkRow(id="child", title="Child", source_language="zh-s", target_language="fr")
    )
    await session.commit()

    await declare_relation(session, "child", "parent", RelationKind.SEQUEL)
    await session.commit()

    child = await session.get(WorkRow, "child")
    assert child is not None
    assert normalize_policy(child.translation_policy)["characters"] == "keep"
    assert normalize_policy(child.translation_policy)["times"] == "auto"
    assert child.translation_policy_origin == "parent"


async def test_local_time_choice_blocks_series_inheritance(session) -> None:
    """Un choix horaire local est explicite et n'est jamais ecrase."""
    parent_policy = normalize_policy({"characters": "keep"})
    session.add(
        WorkRow(
            id="parent",
            title="Parent",
            source_language="zh-s",
            target_language="fr",
            translation_policy=parent_policy,
        )
    )
    session.add(
        WorkRow(
            id="child",
            title="Child",
            source_language="zh-s",
            target_language="fr",
            translation_policy=normalize_policy({"times": "12h"}),
        )
    )
    await session.commit()

    await declare_relation(session, "child", "parent", RelationKind.SEQUEL)
    await session.commit()

    child = await session.get(WorkRow, "child")
    assert child is not None
    normalized = normalize_policy(child.translation_policy)
    assert normalized["times"] == "12h"
    assert normalized["characters"] == "auto"
    assert child.translation_policy_origin is None


async def test_series_inheritance_skips_parent_with_time_only_choice(session) -> None:
    """Un parent dont le seul choix est horaire ne transmet rien (origin honnete)."""
    session.add(
        WorkRow(
            id="parent",
            title="Parent",
            source_language="zh-s",
            target_language="fr",
            translation_policy=normalize_policy({"times": "12h"}),
        )
    )
    session.add(
        WorkRow(id="child", title="Child", source_language="zh-s", target_language="fr")
    )
    await session.commit()

    await declare_relation(session, "child", "parent", RelationKind.SEQUEL)
    await session.commit()

    child = await session.get(WorkRow, "child")
    assert child is not None
    assert child.translation_policy is None
    assert child.translation_policy_origin is None


async def test_put_default_policy_confirms_without_changing_values(app_lifespan) -> None:
    """Enregistrer les valeurs par defaut est une validation explicite."""
    await _seed_work(app_lifespan, "w1")
    before_policy = policy_fingerprint(None)
    before_names = name_policy_fingerprint(None)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_lifespan), base_url="http://testserver"
    ) as client:
        headers = await login(client, "admin", "admin")
        put = await client.put(
            "/api/works/w1/translation-policy", headers=headers, json={}
        )
        assert put.status_code == 200, put.text
        body = put.json()
        assert body["characters"] == "auto"
        assert body["measurements"] == default_measurements()
        assert body["confirmed_at"] is not None, (
            "une politique par defaut enregistree est confirmee"
        )
    async with app_lifespan.state.session_factory() as session:
        work = await session.get(WorkRow, "w1")
        assert work is not None
        assert policy_fingerprint(work.translation_policy) == before_policy
        assert name_policy_fingerprint(work.translation_policy) == before_names


async def test_confirmation_is_not_copied_to_child_work(session) -> None:
    """L'heritage de serie copie la politique, jamais la confirmation."""
    parent_policy = _policy(characters="keep")
    session.add(
        WorkRow(
            id="parent",
            title="Parent",
            source_language="zh-s",
            target_language="fr",
            translation_policy=parent_policy,
            translation_policy_confirmed_at=datetime(2026, 12, 5, 12, 0),
        )
    )
    session.add(
        WorkRow(id="child", title="Child", source_language="zh-s", target_language="fr")
    )
    await session.commit()

    await declare_relation(session, "child", "parent", RelationKind.SEQUEL)
    await session.commit()

    child = await session.get(WorkRow, "child")
    assert child is not None
    assert normalize_policy(child.translation_policy) == parent_policy
    assert child.translation_policy_origin == "parent"
    assert child.translation_policy_confirmed_at is None, (
        "un tome enfant demarre non confirme : il doit etre relu et valide"
    )


async def test_confirmation_metadata_does_not_change_fingerprints(app_lifespan) -> None:
    """La confirmation ne touche ni la politique stockee ni les empreintes."""
    policy = normalize_policy(
        {"characters": "keep", "measurements": {"distance": "metric"}}
    )
    await _seed_work(app_lifespan, "w1", policy=policy)
    before_policy = policy_fingerprint(policy)
    before_names = name_policy_fingerprint(policy)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_lifespan), base_url="http://testserver"
    ) as client:
        headers = await login(client, "admin", "admin")
        put = await client.put(
            "/api/works/w1/translation-policy",
            headers=headers,
            json={
                "characters": "keep",
                "organizations": "auto",
                "places": "auto",
                "measurements": {"distance": "metric"},
            },
        )
        assert put.status_code == 200, put.text
        assert put.json()["confirmed_at"] is not None

    async with app_lifespan.state.session_factory() as session:
        work = await session.get(WorkRow, "w1")
        assert work is not None
        assert work.translation_policy == policy, "la confirmation n'entre pas dans le JSON"
        assert policy_fingerprint(work.translation_policy) == before_policy
        assert name_policy_fingerprint(work.translation_policy) == before_names

async def test_inheritance_keeps_existing_child_confirmation(session) -> None:
    """Un heritage ne remet pas a zero une confirmation deja posee sur l'enfant."""
    confirmed_at = datetime(2026, 12, 5, 12, 0)
    parent_policy = _policy(characters="keep")
    session.add(
        WorkRow(
            id="parent",
            title="Parent",
            source_language="zh-s",
            target_language="fr",
            translation_policy=parent_policy,
            translation_policy_confirmed_at=datetime(2026, 12, 5, 11, 0),
        )
    )
    session.add(
        WorkRow(
            id="child",
            title="Child",
            source_language="zh-s",
            target_language="fr",
            translation_policy_confirmed_at=confirmed_at,
        )
    )
    await session.commit()

    await declare_relation(session, "child", "parent", RelationKind.SEQUEL)
    await session.commit()

    child = await session.get(WorkRow, "child")
    assert child is not None
    assert normalize_policy(child.translation_policy) == parent_policy
    assert child.translation_policy_origin == "parent"
    assert child.translation_policy_confirmed_at == confirmed_at, (
        "une confirmation enfant deja posee n'est jamais effacee"
    )

async def test_put_ignores_client_supplied_confirmation(app_lifespan) -> None:
    """`TranslationPolicyIn` n'accepte pas la confirmation : le serveur l'ecrit."""
    await _seed_work(app_lifespan, "w1")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_lifespan), base_url="http://testserver"
    ) as client:
        headers = await login(client, "admin", "admin")
        put = await client.put(
            "/api/works/w1/translation-policy",
            headers=headers,
            json={
                "characters": "keep",
                "confirmed_at": "2000-01-01T00:00:00Z",
                "origin": "forged",
            },
        )
        assert put.status_code == 200, put.text
        body = put.json()
        assert body["characters"] == "keep"
        assert body["origin"] is None, "la provenance n'est pas pilotable par le client"
        assert body["confirmed_at"] is not None
        assert not body["confirmed_at"].startswith("2000-01-01"), (
            "l'horodatage vient du serveur, pas du corps de requete"
        )
