"""HUD temps reel : forme et bornes de `GET /api/live`.

Le registre LLM est mocke (aucun appel reseau) ; les jobs viennent de vraies
lignes SQLite. On verifie les totaux, l'ordre (plus recents d'abord), les
jointures d'oeuvre et le plafond des listes sans plafonner les compteurs.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.config import Settings
from factory.db.orm import Job, LlmCall, Work
from factory.llm import inflight
from factory.orchestration.manager import JobManager
from factory.web.app import create_app
from factory.web.payload_view import MAX_PAYLOAD_BYTES
from tests.web.conftest import login


class Harness:
    def __init__(self, app: Any, session_factory: Any, artifacts_dir: Path) -> None:
        self.app = app
        self.session_factory = session_factory
        self.artifacts_dir = artifacts_dir

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://testserver"
        )


@pytest_asyncio.fixture
async def harness(engine, tmp_path: Path) -> Harness:
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    settings = Settings(artifacts_dir=tmp_path / "artifacts")
    manager = JobManager(session_factory, settings=settings, poll_interval=0.05)
    app = create_app(session_factory, cookie_secure=False, orchestrator=manager)
    inflight.clear()
    async with app.router.lifespan_context(app):
        async with session_factory() as session:
            session.add(Work(id="w1", title="Alpha", source_language="zh-s", target_language="fr"))
            session.add(Work(id="w2", title="Beta", source_language="zh-s", target_language="fr"))
            await session.commit()
        async with session_factory() as session:
            session.add(
                Job(
                    work_id="w1",
                    stage="translate",
                    status="running",
                    triggered_by="tester",
                    params={},
                    progress={"phase": "map", "current": 1, "total": 2},
                )
            )
            session.add(
                Job(
                    work_id="w2",
                    stage="prepass",
                    status="paused",
                    triggered_by="tester",
                    params={},
                )
            )
            session.add(
                Job(
                    work_id="w1",
                    stage="export",
                    status="done",
                    triggered_by="tester",
                    params={},
                )
            )
            await session.commit()
        yield Harness(app, session_factory, settings.artifacts_dir)
    inflight.clear()


def _call(index: int) -> dict[str, Any]:
    return {
        "id": f"call-{index}",
        "role": "translator",
        "model": f"m/{index}",
        "run_id": f"run-{index}",
        "backend_id": "backend-1",
        "started_at": datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC).isoformat(),
        "elapsed_ms": index * 10,
        "thinking": bool(index % 2),
        "status": "running",
        "llm_call_id": index,
    }


def _write_locale_state(harness: Harness, code: str, **overrides: Any) -> None:
    state: dict[str, Any] = {
        "code": code,
        "label": "Español",
        "status": "running",
        "done": 3,
        "total": 10,
        "error": "",
        "model": "",
        "cost_usd": 0.0,
        "strings": 120,
        "started_at": "2026-01-01T12:00:00+00:00",
        "finished_at": "",
    }
    state.update(overrides)
    directory = harness.artifacts_dir / "i18n"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{code}.state.json").write_text(
        json.dumps(state, ensure_ascii=False), encoding="utf-8"
    )


async def test_live_includes_running_locale_translations(
    harness: Harness, monkeypatch
) -> None:
    """Une traduction de langue active est projetee depuis son fichier d'etat."""
    _write_locale_state(harness, "es")
    monkeypatch.setattr(
        "factory.web.routers.locales.running_translation_codes", lambda: {"es"}
    )

    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        response = await client.get("/api/live", headers=headers)

    assert response.status_code == 200, response.text
    body = response.json()
    [job] = body["locale_jobs"]
    assert job["code"] == "es"
    assert job["label"] == "Español"
    assert job["status"] == "running"
    assert job["done"] == 3
    assert job["total"] == 10
    assert job["model"] == ""
    assert job["cost_usd"] == 0.0
    assert job["started_at"].startswith("2026-01-01T12:00:00")


async def test_live_ignores_inactive_and_finished_locale_states(
    harness: Harness, monkeypatch
) -> None:
    """Un etat orphelin (processus precedent) ou termine n'est pas liste."""
    _write_locale_state(harness, "es")
    _write_locale_state(harness, "de")
    _write_locale_state(harness, "fr", status="done")
    _write_locale_state(harness, "it", status="error")
    monkeypatch.setattr(
        "factory.web.routers.locales.running_translation_codes",
        lambda: {"es", "fr", "it"},
    )

    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        body = (await client.get("/api/live", headers=headers)).json()

    assert [job["code"] for job in body["locale_jobs"]] == ["es"]


async def test_live_tolerates_malformed_locale_states(
    harness: Harness, monkeypatch
) -> None:
    """Fichiers invalides, champs manquants et doublons ne cassent pas /api/live."""
    directory = harness.artifacts_dir / "i18n"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "bad.state.json").write_text("{not json", encoding="utf-8")
    (directory / "list.state.json").write_text("[1, 2, 3]", encoding="utf-8")
    _write_locale_state(
        harness,
        "es",
        label=None,
        done="oops",
        total=None,
        model=None,
        cost_usd="x",
        started_at="not-a-date",
    )
    (directory / "z-duplicate.state.json").write_text(
        json.dumps({"code": "es", "status": "running", "done": 99, "total": 100}),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "factory.web.routers.locales.running_translation_codes", lambda: {"es"}
    )

    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        response = await client.get("/api/live", headers=headers)

    assert response.status_code == 200, response.text
    [job] = response.json()["locale_jobs"]
    assert job["code"] == "es"
    assert job["label"] == "es", "repli sur le code quand le libelle manque"
    assert job["done"] == 0
    assert job["total"] == 0
    assert job["model"] == ""
    assert job["cost_usd"] == 0.0
    assert job["started_at"] is None


async def test_live_shape_counts_and_join(
    harness: Harness, monkeypatch
) -> None:
    monkeypatch.setattr(inflight, "snapshot", lambda: [_call(index) for index in range(3)])

    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        response = await client.get("/api/live", headers=headers)

    assert response.status_code == 200, response.text
    body = response.json()

    assert body["llm"]["count"] == 3
    assert len(body["llm"]["calls"]) == 3
    assert body["llm"]["calls"][0]["role"] == "translator"
    assert body["llm"]["calls"][0]["model"] == "m/0"
    assert body["llm"]["calls"][0]["status"] == "running"
    assert body["llm"]["calls"][0]["llm_call_id"] == 0

    assert body["jobs"]["count"] == 2, "les jobs termines ne comptent pas"
    jobs = body["jobs"]["jobs"]
    assert [job["work_id"] for job in jobs] == ["w2", "w1"], "plus recents d'abord"
    assert {job["work_title"] for job in jobs} == {"Alpha", "Beta"}
    assert jobs[1]["stage"] == "translate"
    assert jobs[1]["status"] == "running"
    assert jobs[1]["progress"] == {"phase": "map", "current": 1, "total": 2}
    # Aucun repertoire `artifacts/i18n` : aucune traduction de langue listee.
    assert body["locale_jobs"] == []


async def test_live_caps_lists_but_not_counts(
    harness: Harness, monkeypatch
) -> None:
    monkeypatch.setattr(
        inflight, "snapshot", lambda: [_call(index) for index in range(60)]
    )
    async with harness.session_factory() as session:
        for index in range(55):
            session.add(
                Job(
                    work_id="w1",
                    stage="translate",
                    status="running",
                    triggered_by="tester",
                    params={"index": index},
                )
            )
        await session.commit()

    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        body = (await client.get("/api/live", headers=headers)).json()

    assert body["llm"]["count"] == 60
    assert len(body["llm"]["calls"]) == 50
    assert body["jobs"]["count"] == 57
    assert len(body["jobs"]["jobs"]) == 50


async def test_live_requires_authentication(harness: Harness) -> None:
    async with harness.client() as client:
        response = await client.get("/api/live")

    assert response.status_code == 401

async def test_live_llm_detail_from_live_registry(harness: Harness) -> None:
    token = inflight.begin(
        "translator",
        "m/one",
        run_id="run-1",
        backend_id="backend-1",
        thinking=True,
        debug_payloads=True,
    )
    inflight.set_request(
        token,
        {
            "model": "m/one",
            "messages": [{"role": "user", "content": "bonjour"}],
            "api_key": "should-never-leak",
            "headers": {"Authorization": "Bearer should-never-leak"},
        },
    )
    inflight.set_phase(token, "running")

    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        response = await client.get(f"/api/live/llm/{token}", headers=headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] == token
    assert body["role"] == "translator"
    assert body["model"] == "m/one"
    assert body["status"] == "running"
    assert body["available"] is True
    assert body["request_payload"]["messages"][0]["content"] == "bonjour"
    assert body["request_bytes"] > 0
    assert "should-never-leak" not in response.text
    assert "Authorization" not in response.text
    inflight.end(token)


async def test_live_llm_detail_reports_rate_limited_phase(harness: Harness) -> None:
    """Une entree en attente de creneau expose `rate_limited` et la raison dediee."""
    token = inflight.begin("translator", "m/wait", debug_payloads=True)
    inflight.set_phase(token, "rate_limited")

    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        response = await client.get(f"/api/live/llm/{token}", headers=headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "rate_limited"
    assert body["available"] is False
    assert body["reason"] == "request not captured yet"
    inflight.end(token)


async def test_live_llm_detail_falls_back_to_persisted_call(harness: Harness) -> None:
    async with harness.session_factory() as session:
        row = LlmCall(
            run_id="run-db",
            role="judge",
            model="m/db",
            backend_id="backend-db",
            prompt_version="v1",
            input_tokens=10,
            output_tokens=4,
            cached_tokens=2,
            reasoning_tokens=3,
            latency_ms=120,
            cost_usd=0.0042,
            idempotency_key="key-db",
            status="ok",
            request_payload={"model": "m/db", "messages": [{"role": "user", "content": "x"}]},
            response_payload='{"ok": true}',
            request_bytes=42,
            response_bytes=15,
            thinking={"thinking": {"type": "disabled"}, "reasoning_effort": None},
            created_at=datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC),
        )
        session.add(row)
        await session.flush()
        call_id = row.id
        await session.commit()

    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        response = await client.get(f"/api/live/llm/{call_id}", headers=headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] == str(call_id)
    assert body["role"] == "judge"
    assert body["model"] == "m/db"
    assert body["status"] == "ok"
    assert body["available"] is True
    assert body["request_payload"]["messages"][0]["content"] == "x"
    assert body["response_payload"] == '{"ok": true}'
    assert body["request_bytes"] == 42
    assert body["response_bytes"] == 15
    assert body["cost_usd"] == 0.0042
    assert body["thinking"] is False


async def test_live_llm_detail_unavailable_when_debug_is_off(harness: Harness) -> None:
    token = inflight.begin("translator", "m/off", debug_payloads=False)

    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        response = await client.get(f"/api/live/llm/{token}", headers=headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["available"] is False
    assert body["request_payload"] is None
    assert body["response_payload"] is None
    assert "debug" in (body["reason"] or "").lower()
    inflight.end(token)


async def test_live_llm_detail_unknown_id_and_authentication(harness: Harness) -> None:
    async with harness.client() as client:
        response = await client.get("/api/live/llm/inconnu")
        assert response.status_code == 401

        headers = await login(client, "admin", "admin")
        missing = await client.get("/api/live/llm/inconnu", headers=headers)
        assert missing.status_code == 404

        missing_numeric = await client.get("/api/live/llm/999999", headers=headers)
        assert missing_numeric.status_code == 404


async def test_live_llm_detail_caps_payload_and_reports_truncation(
    harness: Harness,
) -> None:
    """Un corps de plus de 1 MiB est tronque et signale, sans perdre sa taille."""
    token = inflight.begin("translator", "m/big", debug_payloads=True)
    body = {
        "model": "m/big",
        "messages": [{"role": "user", "content": "x" * (MAX_PAYLOAD_BYTES + 512)}],
    }
    inflight.set_request(token, body)

    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        response = await client.get(f"/api/live/llm/{token}", headers=headers)

    assert response.status_code == 200, response.text
    detail = response.json()
    assert detail["available"] is True
    assert detail["truncated"] is True
    assert isinstance(detail["request_payload"], str)
    assert len(detail["request_payload"].encode("utf-8")) <= MAX_PAYLOAD_BYTES
    expected = len(
        json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
    assert detail["request_bytes"] == expected
    inflight.end(token)


async def test_live_llm_detail_reports_utf8_byte_sizes(harness: Harness) -> None:
    """Les tailles annoncees sont des octets UTF-8, pas des caracteres."""
    token = inflight.begin("translator", "m/utf", debug_payloads=True)
    body = {
        "model": "m/utf",
        "messages": [{"role": "user", "content": "h\u00e9llo \u4e16\u754c \U0001F600"}],
    }
    inflight.set_request(token, body)

    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        response = await client.get(f"/api/live/llm/{token}", headers=headers)

    assert response.status_code == 200, response.text
    detail = response.json()
    assert detail["request_payload"] == body
    expected = len(
        json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
    assert detail["request_bytes"] == expected
    inflight.end(token)


async def test_live_llm_detail_sanitizes_persisted_payload(harness: Harness) -> None:
    """Le repli base re-assainit : aucun en-tete ni cle ne fuit d'une ligne."""
    async with harness.session_factory() as session:
        row = LlmCall(
            run_id="run-secret",
            role="judge",
            model="m/secret",
            backend_id="backend-secret",
            prompt_version="v1",
            input_tokens=1,
            output_tokens=1,
            cached_tokens=0,
            reasoning_tokens=0,
            latency_ms=10,
            cost_usd=0.0,
            idempotency_key="key-secret",
            status="error",
            request_payload={
                "model": "m/secret",
                "messages": [{"role": "user", "content": "bonjour"}],
                "api_key": "should-never-leak",
                "headers": {
                    "Authorization": "Bearer should-never-leak",
                    "x-api-key": "should-never-leak",
                },
            },
            request_bytes=99,
            created_at=datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC),
        )
        session.add(row)
        await session.flush()
        call_id = row.id
        await session.commit()

    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        response = await client.get(f"/api/live/llm/{call_id}", headers=headers)

    assert response.status_code == 200, response.text
    assert "should-never-leak" not in response.text
    assert "Authorization" not in response.text
    detail = response.json()
    assert detail["request_payload"] == {
        "model": "m/secret",
        "messages": [{"role": "user", "content": "bonjour"}],
        "headers": {},
    }


async def test_live_llm_detail_persisted_without_capture_keeps_legacy_reason(
    harness: Harness,
) -> None:
    """A persisted row without a body keeps the historical reason string."""
    async with harness.session_factory() as session:
        row = LlmCall(
            run_id="run-empty",
            role="judge",
            model="m/empty",
            backend_id="backend-empty",
            prompt_version="v1",
            input_tokens=1,
            output_tokens=1,
            latency_ms=10,
            cost_usd=0.0,
            idempotency_key="key-empty",
            status="ok",
            request_payload=None,
            response_payload=None,
            created_at=datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC),
        )
        session.add(row)
        await session.flush()
        call_id = row.id
        await session.commit()

    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        response = await client.get(f"/api/live/llm/{call_id}", headers=headers)

    assert response.status_code == 200, response.text
    detail = response.json()
    assert detail["available"] is False
    assert detail["reason"] == "debug payloads disabled (llm_debug_payloads off)"
    assert detail["request_payload"] is None
    assert detail["response_payload"] is None
    assert detail["truncated"] is False


async def test_live_includes_completed_but_counts_only_inflight(harness: Harness) -> None:
    """`completed` liste les termines recents sans les compter dans `count`."""
    running = inflight.begin("translator", "m/live", run_id="run-live")
    inflight.set_phase(running, "running")
    finished = inflight.begin("judge", "m/done", run_id="run-done")
    inflight.set_phase(finished, "running")
    inflight.set_call(finished, 52, "ok")
    inflight.end(finished)

    async with harness.client() as client:
        headers = await login(client, "admin", "admin")
        response = await client.get("/api/live", headers=headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["llm"]["count"] == 1, "seuls les appels en vol sont comptes"
    assert [call["id"] for call in body["llm"]["calls"]] == [running]

    completed = body["llm"]["completed"]
    assert len(completed) == 1
    assert completed[0]["id"] == finished
    assert completed[0]["status"] == "ok"
    assert completed[0]["role"] == "judge"
    assert completed[0]["elapsed_ms"] >= 0
    assert completed[0]["llm_call_id"] == 52
    assert "request_payload" not in completed[0]
    assert "request_bytes" not in completed[0]

    # Un appel encore en vol n'a pas forcement de ligne persistee : le champ
    # reste present et vaut None, jamais absent.
    assert body["llm"]["calls"][0]["llm_call_id"] is None

    inflight.end(running)
