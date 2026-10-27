"""Logique des sondes M sur corpus synthétique contrôlé (V-5)."""

from __future__ import annotations

import pytest

from factory.context.assembler import Window
from factory.evaluation import probes
from factory.models.bible import Bible, EntityType, SegmentRisk
from factory.models.ir import Segment, SegmentType
from factory.prepass import reduce


def _mention(form: str) -> reduce._Mention:
    return reduce._Mention(form=form, type=EntityType.CHARACTER, chapter=1, role="mention")


def _window(chapter: int, segment_type: SegmentType = SegmentType.NARRATION) -> Window:
    segment = Segment(
        id=f"s{chapter}",
        chapter_index=chapter,
        index=1,
        source_text="texte",
        source_hash="h" * 64,
        char_count=5,
        type=segment_type,
    )
    return Window(work_id="w1", chapter_index=chapter, segments=(segment,))


def test_variant_cap_exact_drop_and_frequency_order(monkeypatch: pytest.MonkeyPatch) -> None:
    groups = {
        "Han": [_mention("Han")] * 5,
        "Hannah": [_mention("Hannah")] * 3,
        "Han Solo": [_mention("Han Solo")],
    }
    candidates = reduce.variant_candidates(groups)
    monkeypatch.setattr(reduce, "_MAX_VARIANT_VALIDATIONS", 1)

    result = probes.probe_variant_cap(groups)

    dropped = candidates[1:]
    assert result.verdict == "alert"
    assert result.value == 0.5
    assert result.detail["dropped_pairs"] == [
        {"short": short, "long": long} for short, long in dropped
    ]
    assert result.detail["max_freq_dropped"] == 1
    assert probes.probe_variant_cap(groups).to_dict() == result.to_dict()


def test_variant_cap_without_loss(monkeypatch: pytest.MonkeyPatch) -> None:
    groups = {"Han": [_mention("Han")], "Hannah": [_mention("Hannah")]}
    monkeypatch.setattr(reduce, "_MAX_VARIANT_VALIDATIONS", 100)

    result = probes.probe_variant_cap(groups)

    assert result.value == 0.0
    assert result.verdict == "ok"


def test_hard_window_rate_and_causes() -> None:
    bible = Bible(
        work_id="w1",
        version=1,
        risks=[SegmentRisk(segment_id="s3", note="risque", chapter_index=3)],
    )
    windows = [
        _window(1),
        _window(2, SegmentType.POEM),
        _window(3, SegmentType.SYSTEM),
        _window(4),
    ]

    result = probes.probe_hard_window_rate(windows, bible)

    assert result.value == 0.5
    assert result.verdict == "ok"
    assert result.detail["causes"] == {"type": 1, "risk_note": 0, "both": 1}


def test_hard_window_rate_alerts_above_threshold_and_skips_empty_input() -> None:
    result = probes.probe_hard_window_rate([_window(1, SegmentType.POEM)], Bible(work_id="w1", version=1))
    assert result.verdict == "alert"

    empty = probes.probe_hard_window_rate([], Bible(work_id="w1", version=1))
    assert empty.verdict == "skipped"
    assert empty.value is None


def test_typography_delta_counts_real_changes_and_skips_empty_input() -> None:
    result = probes.probe_typography_delta(
        [
            ("s1", "Quoi?", "Quoi\u202f?"),
            ("s2", "Quoi?", "Quoi?"),
        ],
        "fr",
    )

    assert result.value == 0.5
    assert result.detail["changed"] == ["s2"]
    assert probes.probe_typography_delta([], "fr").verdict == "skipped"
