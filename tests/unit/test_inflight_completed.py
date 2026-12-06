"""Instantane des appels LLM recemment termines (HUD du bandeau).

Le registre en vol n'est pas modifie : `snapshot()` continue de ne rendre que
les appels en vol, et `completed_snapshot()` expose le cache borne des termines
avec un statut final et une duree figee, sans payload.
"""

from __future__ import annotations

import pytest

from factory.llm import inflight

EXPECTED_KEYS = {
    "id",
    "role",
    "model",
    "run_id",
    "backend_id",
    "thinking",
    "status",
    "started_at",
    "elapsed_ms",
    "llm_call_id",
}


@pytest.fixture(autouse=True)
def _clean_registry():
    inflight.clear()
    yield
    inflight.clear()


def test_completed_snapshot_terminal_status_and_frozen_elapsed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = {"now": 1000.0}
    monkeypatch.setattr(inflight.time, "monotonic", lambda: clock["now"])

    token = inflight.begin(
        "translator",
        "m/one",
        run_id="run-1",
        backend_id="b1",
        thinking=True,
    )
    clock["now"] += 1.25
    inflight.set_call(token, 42, "ok")
    inflight.end(token)

    rows = inflight.completed_snapshot()
    assert len(rows) == 1
    row = rows[0]
    assert row["id"] == token
    assert row["role"] == "translator"
    assert row["model"] == "m/one"
    assert row["run_id"] == "run-1"
    assert row["backend_id"] == "b1"
    assert row["thinking"] is True
    assert row["status"] == "ok"
    assert row["elapsed_ms"] == 1250
    assert row["llm_call_id"] == 42
    assert set(row) == EXPECTED_KEYS

    # La duree est figee : une lecture plus tardive ne la fait pas grandir.
    clock["now"] += 10.0
    assert inflight.completed_snapshot()[0]["elapsed_ms"] == 1250
    assert inflight.snapshot() == [], "les termines ne sont pas des appels en vol"


def test_completed_snapshot_preserves_error_and_canceled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = {"now": 1000.0}
    monkeypatch.setattr(inflight.time, "monotonic", lambda: clock["now"])

    tokens = {}
    for status in ("error", "canceled"):
        clock["now"] += 1.0
        token = inflight.begin("judge", f"m/{status}")
        clock["now"] += 0.25
        inflight.set_call(token, None, status)
        inflight.end(token)
        tokens[status] = token

    rows = {row["id"]: row for row in inflight.completed_snapshot()}
    assert rows[tokens["error"]]["status"] == "error"
    assert rows[tokens["canceled"]]["status"] == "canceled"
    assert rows[tokens["error"]]["elapsed_ms"] == 250
    assert rows[tokens["error"]]["llm_call_id"] is None
    assert rows[tokens["canceled"]]["llm_call_id"] is None


def test_completed_snapshot_is_bounded_and_most_recent_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = {"now": 1000.0}
    monkeypatch.setattr(inflight.time, "monotonic", lambda: clock["now"])

    tokens = []
    for index in range(25):
        clock["now"] += 1.0
        token = inflight.begin("translator", f"m/{index}")
        tokens.append(token)
        clock["now"] += 0.1
        inflight.end(token)

    rows = inflight.completed_snapshot()
    assert len(rows) == 20, "le cache des termines reste borne"
    assert [row["id"] for row in rows] == list(reversed(tokens[-20:]))


def test_completed_snapshot_has_no_payload_or_secret() -> None:
    token = inflight.begin("translator", "m/secret", debug_payloads=True)
    inflight.set_request(
        token,
        {
            "model": "m/secret",
            "messages": [{"role": "user", "content": "bonjour"}],
            "api_key": "should-never-leak",
        },
    )
    inflight.set_call(token, 7, "ok")
    inflight.end(token)

    rows = inflight.completed_snapshot()
    assert len(rows) == 1
    assert set(rows[0]) == EXPECTED_KEYS
    assert rows[0]["llm_call_id"] == 7
    assert "request_payload" not in rows[0]
    assert "request_bytes" not in rows[0]
    assert "should-never-leak" not in str(rows[0])
    assert "bonjour" not in str(rows[0])
