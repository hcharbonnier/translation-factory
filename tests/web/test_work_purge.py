"""W6.4 : suppression définitive d'une œuvre archivée — purge complète en base.

Contrat : `DELETE /api/works/{id}/purge` est refusé hors archivage (409) ; sur
une œuvre archivée, toute sa hiérarchie est supprimée (IR, bible, jobs) et les
journaux partagés (`audit_log`, `llm_calls`, `runs`) sont conservés.
"""

from __future__ import annotations

from typing import Any

import httpx
from sqlalchemy import func, select

from factory.db.orm import Alias, AuditFindingRow, AuditLog, Entity, LlmCall
from factory.db.orm import Arc as ArcRow
from factory.db.orm import Chapter as ChapterRow
from factory.db.orm import Job as JobRow
from factory.db.orm import Segment as SegmentRow
from factory.db.orm import Work as WorkRow
from tests.web.conftest import login, make_user
from tests.web.test_ingest import WORK_TXT, ingest_and_wait


async def test_purge_archived_work_cleans_database(client: httpx.AsyncClient, app: Any) -> None:
    headers = await login(client, "admin", "admin")
    job = await ingest_and_wait(
        app, client, headers, WORK_TXT, source_lang="zh-s", target_lang="fr"
    )
    assert job["status"] == "done", job["error"]
    work_id = job["work_id"]

    async with app.state.session_factory() as session:
        session.add(
            Entity(id="e1", work_id=work_id, type="character", canonical_form="林", first_chapter=1)
        )
        session.add(Alias(entity_id="e1", alias_form="小林"))
        session.add(
            AuditFindingRow(
                work_id=work_id,
                round=0,
                kind="term_variant",
                severity="blocking",
                details="test",
                status="repaired",
            )
        )
        session.add(LlmCall(run_id=f"prepass-{work_id}", role="extracteur", model="m"))
        await session.commit()

    archived = await client.delete(f"/api/works/{work_id}", headers=headers)
    assert archived.status_code == 200, archived.text

    purged = await client.delete(f"/api/works/{work_id}/purge", headers=headers)
    assert purged.status_code == 200, purged.text
    body = purged.json()
    assert body["purged"] is True
    assert body["deleted"]["works"] == 1
    assert body["deleted"]["chapters"] == 2
    assert body["deleted"]["segments"] >= 2
    assert body["deleted"]["entities"] == 1
    assert body["deleted"]["aliases"] == 1
    assert body["deleted"]["audit_findings"] == 1
    assert body["kept"] == ["audit_log", "llm_calls", "runs"]

    # Hiérarchie entièrement purgée, journaux partagés intacts.
    async with app.state.session_factory() as session:
        for model in (
            WorkRow,
            ChapterRow,
            SegmentRow,
            ArcRow,
            Entity,
            Alias,
            JobRow,
            AuditFindingRow,
        ):
            count = (await session.execute(select(func.count()).select_from(model))).scalar_one()
            assert int(count) == 0, f"{model.__tablename__} : {count} ligne(s) restante(s)"
        llm_calls = (await session.execute(select(func.count()).select_from(LlmCall))).scalar_one()
        assert int(llm_calls) == 1  # journal de coût conservé (budgetstate)
        purge_audit = (
            await session.execute(select(AuditLog).where(AuditLog.action == "work.purge"))
        ).scalars().all()
        assert len(purge_audit) == 1
        assert purge_audit[0].entity_id == work_id

    works = (await client.get("/api/works")).json()
    assert works == []
    gone = await client.get(f"/api/works/{work_id}")
    assert gone.status_code == 404


async def test_purge_requires_archived_work(client: httpx.AsyncClient, app: Any) -> None:
    headers = await login(client, "admin", "admin")
    job = await ingest_and_wait(
        app, client, headers, WORK_TXT, source_lang="zh-s", target_lang="fr"
    )
    assert job["status"] == "done", job["error"]
    work_id = job["work_id"]

    refused = await client.delete(f"/api/works/{work_id}/purge", headers=headers)
    assert refused.status_code == 409, refused.text
    assert "archiver" in refused.json()["detail"]

    # L'œuvre est toujours là (la purge n'a rien supprimé).
    works = (await client.get("/api/works")).json()
    assert [w["id"] for w in works] == [work_id]


async def test_purge_unknown_work_is_404(client: httpx.AsyncClient) -> None:
    headers = await login(client, "admin", "admin")
    response = await client.delete("/api/works/w999/purge", headers=headers)
    assert response.status_code == 404


async def test_purge_requires_editor_role(make_client, app) -> None:
    await make_user(app, "lecteur", "motdepasse1", "reader")
    client = await make_client()
    headers = await login(client, "lecteur", "motdepasse1")
    response = await client.delete("/api/works/w1/purge", headers=headers)
    assert response.status_code == 403
