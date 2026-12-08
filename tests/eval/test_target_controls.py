"""Tests for the read-only target output control measurement (no LLM)."""

from __future__ import annotations

import json
import subprocess
import sys
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from factory.evaluation import target_controls
from factory.evaluation.target_controls import (
    combine_reports,
    measure_target_controls,
    wilson_interval,
)
from factory.models.qa import CheckSeverity, DeterministicCheck
from factory.qa import generic

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "eval" / "measure_target_controls.py"


def _zh_source(index: int) -> str:
    return (
        f"他走进第{index}座展厅，看到了一件古老的青铜器，心中感慨不已，"
        "停下了脚步仔细端详那斑驳的纹路。"
    )


def _en_target(index: int) -> str:
    return (
        f"He stepped into exhibit hall {index} and paused before an ancient bronze "
        "vessel, struck by its age, studying its mottled patterns carefully."
    )


def _zh_en_records(n: int) -> list[tuple[str, str, str]]:
    return [(f"seg.{i:04d}", _zh_source(i), _en_target(i)) for i in range(n)]


@pytest.fixture
def no_lingua(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Force the optional detector absent, whatever the environment installs."""
    monkeypatch.setattr(generic, "_lingua_detector", lambda: (None, None))
    generic._lingua_built.cache_clear()
    yield
    generic._lingua_built.cache_clear()


class _FakeLanguage:
    FRENCH = types.SimpleNamespace(name="FRENCH")
    ENGLISH = types.SimpleNamespace(name="ENGLISH")
    GERMAN = types.SimpleNamespace(name="GERMAN")
    CHINESE = types.SimpleNamespace(name="CHINESE")
    CATALAN = types.SimpleNamespace(name="CATALAN")


class _FakeConfidence:
    def __init__(self, language: types.SimpleNamespace, value: float) -> None:
        self.language = language
        self.value = value


class _FakeDetector:
    def compute_language_confidence_values(self, text: str) -> list[_FakeConfidence]:
        if "Aie" in text or "Aïe" in text:
            return [_FakeConfidence(_FakeLanguage.CATALAN, 0.99)]
        if any("\u4e00" <= char <= "\u9fff" for char in text):
            return [_FakeConfidence(_FakeLanguage.CHINESE, 0.99)]
        if text.startswith("French"):
            return [_FakeConfidence(_FakeLanguage.FRENCH, 0.99)]
        if text.startswith("English"):
            return [_FakeConfidence(_FakeLanguage.ENGLISH, 0.99)]
        if text.startswith("Chinese"):
            return [_FakeConfidence(_FakeLanguage.CHINESE, 0.99)]
        if text.startswith("German"):
            return [_FakeConfidence(_FakeLanguage.GERMAN, 0.99)]
        return [_FakeConfidence(_FakeLanguage.GERMAN, 0.3)]


class _FakeBuilder:
    @classmethod
    def from_all_languages(cls) -> _FakeBuilder:
        return cls()

    def build(self) -> _FakeDetector:
        return _FakeDetector()


def _inject_fake_lingua(monkeypatch: pytest.MonkeyPatch) -> None:
    module = types.ModuleType("lingua")
    module.Language = _FakeLanguage
    module.LanguageDetectorBuilder = _FakeBuilder
    monkeypatch.setitem(sys.modules, "lingua", module)
    generic._lingua_built.cache_clear()


@pytest.fixture
def fake_lingua(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Inject a stub lingua module so CI never needs the optional package."""
    _inject_fake_lingua(monkeypatch)
    yield
    generic._lingua_built.cache_clear()


def test_wilson_interval_known_values() -> None:
    low, high = wilson_interval(0, 10)
    assert low == 0.0
    assert high == pytest.approx(0.2775, abs=1e-3)

    low, high = wilson_interval(5, 10)
    assert low == pytest.approx(0.2366, abs=1e-3)
    assert high == pytest.approx(0.7634, abs=1e-3)

    _low, high = wilson_interval(1, 990)
    assert high == pytest.approx(0.00567, abs=1e-4)

    assert wilson_interval(0, 0) == (0.0, 1.0)


def test_clean_zh_en_corpus_promotes_target_script(no_lingua: None) -> None:
    report = measure_target_controls(
        _zh_en_records(80), target_language="en", source_language="zh"
    )
    script = report.controls["target_script"]
    assert script.active is True
    assert script.severity == "blocking"
    assert script.negatives == 80
    assert script.fp == 0
    assert script.positives == 80
    assert script.fn == 0
    assert script.fp_rate == 0.0
    assert script.fn_rate == 0.0
    assert script.fp_ci_high is not None and script.fp_ci_high <= 0.10
    assert script.recommendation == "promote_blocking"
    assert report.controls["target_language_id"].active is False
    assert (
        report.controls["target_language_id"].recommendation == "needs_more_data"
    )


def test_wrong_script_target_is_a_false_positive(no_lingua: None) -> None:
    records = _zh_en_records(20)
    records[0] = (records[0][0], records[0][1], _zh_source(99))
    records[1] = (records[1][0], records[1][1], _zh_source(98))
    report = measure_target_controls(
        records, target_language="en", source_language="zh"
    )
    script = report.controls["target_script"]
    assert script.fp == 2
    assert script.fp_rate == pytest.approx(0.10)
    assert script.recommendation == "keep_warning"


def test_missed_copy_keeps_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    def always_pass(*_args: Any, **_kwargs: Any) -> DeterministicCheck:
        return DeterministicCheck(
            name="stub", passed=True, severity=CheckSeverity.BLOCKING
        )

    monkeypatch.setattr(target_controls, "_run", always_pass)
    report = measure_target_controls(
        _zh_en_records(20), target_language="en", source_language="zh"
    )
    script = report.controls["target_script"]
    assert script.fp == 0
    assert script.fn == 20
    assert script.recommendation == "keep_warning"


def test_small_sample_needs_more_data(no_lingua: None) -> None:
    report = measure_target_controls(
        _zh_en_records(5), target_language="en", source_language="zh"
    )
    script = report.controls["target_script"]
    assert script.recommendation == "needs_more_data"
    assert "negatives" in script.reason


def test_latin_pair_cannot_measure_target_script_fn(no_lingua: None) -> None:
    """fr->en copies stay in the target script: target_script has no positive."""
    records = [
        (
            f"seg.{i:04d}",
            f"Le voyageur traversa la vallee sombre et froide numero {i}.",
            f"The traveler crossed the dark and cold valley number {i}.",
        )
        for i in range(40)
    ]
    report = measure_target_controls(
        records, target_language="en", source_language="fr"
    )
    script = report.controls["target_script"]
    assert script.fp == 0
    assert script.positives == 0
    assert script.recommendation == "needs_more_data"


def test_target_language_id_promotes_with_fake_lingua(fake_lingua: None) -> None:
    records = [
        (
            f"seg.{i:04d}",
            f"Chinese source segment number {i} long enough to detect.",
            f"French target segment number {i} long enough to detect.",
        )
        for i in range(80)
    ]
    report = measure_target_controls(
        records, target_language="fr", source_language="zh"
    )
    language = report.controls["target_language_id"]
    assert language.active is True
    assert language.severity == "blocking"
    assert language.negatives == 80
    assert language.fp == 0
    assert language.positives == 80
    assert language.fn == 0
    assert language.recommendation == "promote_blocking"


def test_target_language_id_wrong_language_is_fp(fake_lingua: None) -> None:
    records = [
        (
            f"seg.{i:04d}",
            f"Chinese source segment number {i} long enough to detect.",
            f"French target segment number {i} long enough to detect.",
        )
        for i in range(40)
    ]
    for index in range(3):
        records[index] = (
            records[index][0],
            records[index][1],
            f"German target segment number {index} long enough to detect.",
        )
    report = measure_target_controls(
        records, target_language="fr", source_language="zh"
    )
    language = report.controls["target_language_id"]
    assert language.fp == 3
    assert language.fp_rate == pytest.approx(0.075)
    assert language.recommendation == "keep_warning"


def test_combine_reports_pools_counts(no_lingua: None) -> None:
    first = measure_target_controls(
        _zh_en_records(40), target_language="en", source_language="zh"
    )
    second = measure_target_controls(
        _zh_en_records(40), target_language="en", source_language="zh"
    )
    combined = combine_reports([first, second])
    assert combined.target_language == "combined"
    assert combined.records == 80
    script = combined.controls["target_script"]
    assert script.negatives == 80
    assert script.positives == 80
    assert script.fp == 0
    assert script.fn == 0
    assert script.recommendation == "promote_blocking"


def test_missing_witness_needs_more_data(fake_lingua: None) -> None:
    """No pinned witness means the short proper-noun case is unexercised: never
    a vacuous promotion."""
    records = [
        (
            f"seg.{i:04d}",
            _zh_source(i),
            f"German target segment number {i} long enough to detect.",
        )
        for i in range(80)
    ]
    report = measure_target_controls(
        records, target_language="de", source_language="zh"
    )
    assert report.witness_ok is False
    assert "no witness" in report.witness_note
    assert report.controls["target_script"].recommendation == "needs_more_data"
    assert (
        report.controls["target_language_id"].recommendation == "needs_more_data"
    )


def test_interjection_false_positive_is_surfaced(fake_lingua: None) -> None:
    """The known wpilot.c0012.p00001 interjection FP stays visible in the sample;
    it does not hide the promotion (1/80 is far under the 5 % point bound)."""
    records = [
        (
            f"seg.{i:04d}",
            f"Chinese source segment number {i} long enough to detect.",
            f"French target segment number {i} long enough to detect.",
        )
        for i in range(80)
    ]
    records[12] = (
        "wpilot.c0012.p00001",
        records[12][1],
        "« Aïe, aïe, aïe, aïe, aïe ! »",
    )
    report = measure_target_controls(
        records, target_language="fr", source_language="zh"
    )
    language = report.controls["target_language_id"]
    assert language.fp == 1
    assert language.fp_sample == ("wpilot.c0012.p00001",)
    assert language.severity == "blocking"
    assert language.recommendation == "promote_blocking"


def test_target_script_unaffected_by_lingua_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The target_script measurement and severity do not depend on lingua."""
    records = _zh_en_records(80)
    monkeypatch.setitem(sys.modules, "lingua", None)
    generic._lingua_built.cache_clear()
    inactive = measure_target_controls(
        records, target_language="en", source_language="zh"
    )
    _inject_fake_lingua(monkeypatch)
    active = measure_target_controls(
        records, target_language="en", source_language="zh"
    )
    assert (
        inactive.controls["target_script"].to_dict()
        == active.controls["target_script"].to_dict()
    )
    assert active.controls["target_script"].severity == "blocking"
    generic._lingua_built.cache_clear()


def test_cli_jsonl_end_to_end(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus.jsonl"
    with corpus.open("w", encoding="utf-8") as handle:
        for record_id, source, target in _zh_en_records(80):
            handle.write(
                json.dumps(
                    {"id": record_id, "source": source, "target": target},
                    ensure_ascii=False,
                )
                + "\n"
            )
    out = tmp_path / "report.json"
    markdown = tmp_path / "report.md"
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--jsonl",
            str(corpus),
            "--source-language",
            "zh",
            "--target-language",
            "en",
            "--json-out",
            str(out),
            "--markdown-out",
            str(markdown),
            "--title",
            "unit test",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["records"] == 80
    assert payload["controls"]["target_script"]["fp"] == 0
    assert payload["controls"]["target_script"]["fn"] == 0
    assert (
        payload["controls"]["target_script"]["recommendation"]
        == "promote_blocking"
    )
    text = markdown.read_text(encoding="utf-8")
    assert "target_script" in text
    assert "promote_blocking" in text


def test_cli_rejects_mixed_target_language(tmp_path: Path) -> None:
    corpus = tmp_path / "mixed.jsonl"
    corpus.write_text(
        json.dumps(
            {
                "id": "seg.1",
                "source": _zh_source(1),
                "target": _en_target(1),
                "target_language": "fr",
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--jsonl",
            str(corpus),
            "--source-language",
            "zh",
            "--target-language",
            "en",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode != 0
    assert "target_language" in result.stderr

