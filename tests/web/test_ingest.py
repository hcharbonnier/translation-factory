"""W6.1 : import d'une œuvre depuis la webui — upload, rapport, contrôles."""

from __future__ import annotations

import httpx

from factory.db.orm import Work as WorkRow
from tests.web.conftest import login, make_user

WORK_TXT = (
    "第一章 醒来\n"
    "他睁开眼睛。\n"
    "\"你醒了。\"她说。\n"
    "第二章 离开\n"
    "他走了出去。\n"
)


def upload(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    content: bytes | str,
    *,
    filename: str = "roman.txt",
    **form: str,
) -> httpx.Request:
    body = content.encode("utf-8") if isinstance(content, str) else content
    return client.build_request(
        "POST",
        "/api/works/ingest",
        headers=headers,
        files={"file": (filename, body, "application/octet-stream")},
        data=form,
    )


async def test_ingest_upload_creates_work_and_report(client: httpx.AsyncClient) -> None:
    headers = await login(client, "admin", "admin")
    request = upload(client, headers, WORK_TXT, source_lang="zh-s", target_lang="fr")
    response = await client.send(request)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["work_id"] == "w001"
    assert body["chapters"] == 2
    report = body["report"]
    assert report["chapter_count"] == 2
    assert report["segment_count"] >= 2
    assert report["fatal"] is False
    assert report["holes"] == []

    works = (await client.get("/api/works")).json()
    assert works[0]["id"] == "w001"
    assert works[0]["source_language"] == "zh-s"

    detail = await client.get("/api/works/w001/ingestion-report")
    assert detail.status_code == 200
    assert detail.json()["chapter_count"] == 2


async def test_ingest_explicit_work_id(client: httpx.AsyncClient) -> None:
    headers = await login(client, "admin", "admin")
    request = upload(
        client, headers, WORK_TXT, work_id="mon-roman", source_lang="zh-s", target_lang="fr"
    )
    response = await client.send(request)
    assert response.status_code == 201, response.text
    assert response.json()["work_id"] == "mon-roman"

    bad = upload(client, headers, WORK_TXT, work_id="id invalide!")
    assert (await client.send(bad)).status_code == 400


async def test_ingest_rejects_unknown_suffix(client: httpx.AsyncClient) -> None:
    headers = await login(client, "admin", "admin")
    request = upload(client, headers, b"MZ...", filename="roman.exe")
    response = await client.send(request)
    assert response.status_code == 400
    assert "TXT ou EPUB" in response.json()["detail"]


async def test_ingest_rejects_numbering_holes(client: httpx.AsyncClient) -> None:
    headers = await login(client, "admin", "admin")
    content = "第一章 醒来\n他睁开眼睛。\n第三章 夜谈\n夜色渐深。\n"
    request = upload(client, headers, content)
    response = await client.send(request)
    assert response.status_code == 422
    assert "interrompue" in response.json()["detail"]


async def test_ingest_requires_editor_role(make_client, app) -> None:
    await make_user(app, "lecteur", "motdepasse1", "reader")
    client = await make_client()
    headers = await login(client, "lecteur", "motdepasse1")
    request = upload(client, headers, WORK_TXT)
    assert (await client.send(request)).status_code == 403


async def test_ingest_requires_csrf(client: httpx.AsyncClient) -> None:
    await login(client, "admin", "admin")
    request = upload(client, {}, WORK_TXT)
    assert (await client.send(request)).status_code == 403


async def test_reingest_job_uses_recorded_source(make_client, app) -> None:
    """Lancer « Ingestion » depuis la timeline : défaut sur `works.source_file`."""
    client = await make_client()
    headers = await login(client, "admin", "admin")
    created = await client.send(
        upload(client, headers, WORK_TXT, source_lang="zh-s", target_lang="fr")
    )
    assert created.status_code == 201, created.text
    work_id = created.json()["work_id"]

    job = await client.post(
        f"/api/works/{work_id}/jobs", headers=headers, json={"stage": "ingest", "params": {}}
    )
    assert job.status_code == 201, job.text
    await app.state.orchestrator.wait(job.json()["id"])

    detail = (await client.get(f"/api/works/{work_id}")).json()
    assert detail["jobs"][0]["status"] == "done", detail["jobs"][0]["error"]
    assert detail["id"] == work_id  # pas de nouvelle œuvre auto-assignée
    assert detail["chapter_count"] == 2
    assert detail["source_language"] == "zh-s"
    assert detail["target_language"] == "fr"


async def test_reingest_without_source_fails_with_clear_error(make_client, app) -> None:
    async with app.state.session_factory() as session:
        session.add(
            WorkRow(id="wsrc", title="T", source_language="zh-s", target_language="fr")
        )
        await session.commit()
    client = await make_client()
    headers = await login(client, "admin", "admin")
    job = await client.post(
        "/api/works/wsrc/jobs", headers=headers, json={"stage": "ingest", "params": {}}
    )
    assert job.status_code == 201
    await app.state.orchestrator.wait(job.json()["id"])

    detail = (await client.get("/api/works/wsrc")).json()
    failed = detail["jobs"][0]
    assert failed["status"] == "failed"
    assert "aucun fichier source enregistré" in failed["error"]

async def test_ingest_gb18030_txt_detects_chapters(client: httpx.AsyncClient) -> None:
    # E1 : un TXT chinois encodé GB18030 (fréquent en dumps web-novels) est
    # décodé correctement — avant le correctif, mojibake -> 0 chapitre.
    headers = await login(client, "admin", "admin")
    content = "第一章 醒来\n他睁开眼睛。\n第二章 离开\n他走了出去。\n".encode("gb18030")
    request = upload(client, headers, content, filename="gb.txt", source_lang="zh-s")
    response = await client.send(request)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["chapters"] == 2
    report = body["report"]
    assert report["chapter_count"] == 2
    assert report["segment_count"] >= 2
    assert report["encoding"] == "gb18030"


async def test_ingest_txt_without_markers_single_chapter(client: httpx.AsyncClient) -> None:
    # E2 : un TXT sans aucun marqueur de chapitre produit un chapitre unique de
    # repli — jamais « 0 chapitres, 0 segments, 0 caractères ».
    headers = await login(client, "admin", "admin")
    content = "Il était une fois un conte sans marqueurs.\nUne seule histoire, sans chapitre."
    request = upload(client, headers, content, filename="oneshot.txt", source_lang="fr")
    response = await client.send(request)
    assert response.status_code == 201, response.text
    report = response.json()["report"]
    assert report["chapter_count"] == 1
    assert report["segment_count"] >= 2
    assert report["total_chars"] > 0
    assert report["fallback"] == "single-chapter"


async def test_ingest_undecodable_bytes_rejected(client: httpx.AsyncClient) -> None:
    # D-T4 : des octets indéchiffrables -> erreur explicite (422), jamais un
    # succès à texte de déchets.
    headers = await login(client, "admin", "admin")
    request = upload(client, headers, bytes(range(256)) * 4, filename="junk.txt")
    response = await client.send(request)
    assert response.status_code == 422
    assert "indéchiffrable" in response.json()["detail"]


async def test_ingest_chapter_regex_override(client: httpx.AsyncClient) -> None:
    # E3.5 : règle de titres fournie par l'utilisateur, reportée en provenance.
    headers = await login(client, "admin", "admin")
    content = "Sezione 1 - Inizio\ntesto qui abbastanza lungo.\nSezione 2 - Fine\ntesto la lungo."
    request = upload(
        client,
        headers,
        content,
        filename="it.txt",
        source_lang="other",
        chapter_regex=r"^Sezione ([0-9]+) - (.*)$",
    )
    response = await client.send(request)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["chapters"] == 2
    assert body["report"]["chapter_regex"] == r"^Sezione ([0-9]+) - (.*)$"

    bad = upload(client, headers, content, filename="it2.txt", chapter_regex="(")
    assert (await client.send(bad)).status_code == 400
