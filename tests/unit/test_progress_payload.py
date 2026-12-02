"""Structured progress payloads (W6 detail) : helper compatibility tests."""

from __future__ import annotations

from factory.orchestration.progress import counter, enrich, progress_event


def test_counter_keeps_optional_fields() -> None:
    assert counter(2, 4, "segments", "prepass") == {
        "current": 2,
        "total": 4,
        "unit": "segments",
        "label": "prepass",
    }
    assert counter(0, 0) == {"current": 0, "total": 0}


def test_progress_event_preserves_legacy_shape() -> None:
    payload = progress_event(
        "map",
        1,
        2,
        "chapitre 1",
        overall=counter(1, 2, "chapters", "prepass"),
        task=counter(1, 2, "chapters", "map"),
    )
    assert payload["phase"] == "map"
    assert payload["current"] == 1
    assert payload["total"] == 2
    assert payload["message"] == "chapitre 1"
    assert payload["overall"]["unit"] == "chapters"
    assert payload["task"]["label"] == "map"


def test_progress_event_without_structured_counters_stays_legacy() -> None:
    payload = progress_event("gel", 1, 1)
    assert payload == {"phase": "gel", "current": 1, "total": 1}


def test_enrich_never_overwrites_existing_counters() -> None:
    event = {"phase": "réduction", "current": 1, "total": 3}
    enriched = enrich(
        event,
        overall=counter(5, 10, "chapters", "prepass"),
    )
    assert enriched["overall"]["current"] == 5
    assert event.get("overall") is None
    preserved = enrich(
        {"overall": {"current": 9, "total": 9}},
        overall=counter(0, 1, "steps", "prepass"),
    )
    assert preserved["overall"] == {"current": 9, "total": 9}
