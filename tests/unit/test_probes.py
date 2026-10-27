"""Logique des sondes M sur corpus synthétique contrôlé (V-5)."""

from __future__ import annotations

import json
import math
from pathlib import Path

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


# ---------------------------------------------------------------------------
# ratio_calibration (V-7, H5) : loi connue, bornes réelles, faux positifs.
# ---------------------------------------------------------------------------


def _pair_records(ratios: list[float], source_language: str = "zh-s", target_language: str = "en"):
    """Enregistrements (source_chars, target_chars, src, tgt) de ratios exacts."""
    return [
        (100, max(1, round(100 * ratio)), source_language, target_language)
        for ratio in ratios
    ]


def test_ratio_calibration_known_law_quantiles() -> None:
    """Loi connue : ratios en suite arithmétique — les quantiles 1 %/99 % sont
    ceux de l'interpolation linéaire, pas d'une approximation silencieuse."""
    ratios = [1.0 + 0.1 * i for i in range(100)]  # 1.00, 1.01, …, 10.90
    result = probes.probe_ratio_calibration(_pair_records(ratios))

    family = result.detail["families"]["cjk"]
    assert family["n"] == 100
    assert math.isclose(family["q01"], 1.0 + 0.99 * 0.1, abs_tol=1e-6)
    assert math.isclose(family["q99"], 1.0 + 98.01 * 0.1, abs_tol=1e-6)


def test_ratio_calibration_human_translations_all_in_bounds() -> None:
    """Corpus humain dans les bornes actuelles : aucun faux positif, verdict ok."""
    result = probes.probe_ratio_calibration(_pair_records([2.0] * 20))

    assert result.verdict == "ok"
    assert result.value == 0.0
    assert result.detail["flagged_current"] == 0
    assert result.n == 20


def test_ratio_calibration_flags_are_false_positives_and_alerts() -> None:
    """Toute traduction humaine signalée est un faux positif : > 5 % ⇒ alert,
    la sonde propose les quantiles sans jamais muter les bornes."""
    result = probes.probe_ratio_calibration(
        _pair_records([2.0] * 10 + [0.2, 6.0])
    )

    assert result.verdict == "alert"
    assert math.isclose(result.value, 2 / 12, abs_tol=1e-9)
    assert result.detail["flagged_current"] == 2
    assert set(result.detail["proposed_bounds"]) == {"cjk"}
    assert result.detail["false_positive_rate_proposed"] >= 0.0


def test_ratio_calibration_uses_the_real_check_ratio_bounds() -> None:
    """La sonde réutilise le contrôle réel : un ratio 3,5 est dans les bornes
    calibrées zh-s→fr (0.5, 4.0) mais hors bornes par défaut (0.5, 3.0) —
    la paire du corpus décide, pas une copie des règles."""
    in_fr = probes.probe_ratio_calibration([(100, 350, "zh-s", "fr")])
    assert in_fr.detail["flagged_current"] == 0

    uncalibrated = probes.probe_ratio_calibration([(100, 350, "zh-s", "en")])
    assert uncalibrated.detail["flagged_current"] == 1


def test_ratio_calibration_skipped_without_data() -> None:
    """Règle anti-faux-vert : sans corpus, la sonde ne valide rien."""
    result = probes.probe_ratio_calibration([])
    assert result.verdict == "skipped"
    assert result.value is None


def test_ratio_calibration_groups_by_script_family() -> None:
    """Les quantiles sont groupés par famille de scripts, jamais globaux."""
    result = probes.probe_ratio_calibration(
        _pair_records([2.0] * 5) + _pair_records([0.8] * 5, "en", "fr")
    )
    assert set(result.detail["families"]) == {"cjk", "latin"}
    assert result.detail["families"]["cjk"]["q01"] == 2.0
    assert result.detail["families"]["latin"]["q99"] == 0.8


def test_ratio_records_from_jsonl_roundtrip(tmp_path: Path) -> None:
    """La sonde consomme le JSONL de V-11 tel quel — seul pont documenté."""
    path = tmp_path / "parallel.jsonl"
    rows = [
        {
            "chapter": 1,
            "source_chars": 200,
            "target_chars": 400,
            "source_paragraphs": 4,
            "target_paragraphs": 6,
            "source_language": "zh-s",
            "target_language": "en",
        },
        {
            "chapter": 2,
            "source_chars": 100,
            "target_chars": 250,
            "source_paragraphs": 2,
            "target_paragraphs": 3,
            "source_language": "zh-s",
            "target_language": "en",
        },
    ]
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    records = probes.ratio_records_from_jsonl(path)
    assert records == [
        (200, 400, "zh-s", "en"),
        (100, 250, "zh-s", "en"),
    ]
    assert probes.probe_ratio_calibration(records).n == 2
