"""Tests du rapport d'anomalies : trous, doublons, tronqués, arrêt du pipeline."""

import pytest

from factory.ingestion.report import IngestionError, build_report, raise_on_fatal
from factory.models.ir import Chapter


def _chapters(*indexes: int) -> list[Chapter]:
    return [Chapter(index=i, char_count=100, segments=[]) for i in indexes]


def test_clean_report() -> None:
    rep = build_report("w001", _chapters(1, 2, 3))
    assert not rep.fatal
    assert rep.holes == []
    assert rep.duplicates == []
    assert rep.chapter_count == 3


def test_hole_detected() -> None:
    rep = build_report("w001", _chapters(1, 2, 4, 5))
    assert rep.holes == [3]
    assert rep.fatal


def test_multiple_holes() -> None:
    rep = build_report("w001", _chapters(1, 5, 9))
    assert rep.holes == [2, 3, 4, 6, 7, 8]


def test_duplicate_detected() -> None:
    rep = build_report("w001", _chapters(1, 2, 2, 3))
    assert rep.duplicates == [2]
    assert rep.fatal


def test_truncated_warning() -> None:
    rep = build_report("w001", [Chapter(index=1, char_count=10, segments=[])])
    assert rep.truncated == [1]
    assert not rep.fatal


def test_empty_work_is_fatal() -> None:
    # Plan ingestion TXT (D-T4) : une œuvre sans texte est un échec explicite,
    # jamais un succès à zéros silencieux.
    rep = build_report("w001", [Chapter(index=1, char_count=0, segments=[])])
    assert rep.empty == [1]
    assert rep.empty_work
    assert rep.fatal


def test_no_chapter_work_is_fatal() -> None:
    rep = build_report("w001", [])
    assert rep.empty_work
    assert rep.fatal


def test_raise_on_fatal_empty_work() -> None:
    rep = build_report("w001", [])
    with pytest.raises(IngestionError) as excinfo:
        raise_on_fatal(rep)
    assert "aucun texte extrait" in str(excinfo.value)


def test_provenance_fields() -> None:
    rep = build_report(
        "w001",
        _chapters(1, 2),
        encoding="gb18030",
        fallback="heuristic-headings",
        renumbered=True,
        chapter_regex=r"^Chapitre ([0-9]+)",
        warnings=["avertissement"],
    )
    assert rep.encoding == "gb18030"
    assert rep.fallback == "heuristic-headings"
    assert rep.renumbered is True
    assert rep.chapter_regex == r"^Chapitre ([0-9]+)"
    assert rep.warnings == ["avertissement"]
    summary = rep.summary()
    assert "encodage : gb18030" in summary
    assert "heuristic-headings" in summary
    assert "AVERTISSEMENT" in summary


def test_raise_on_fatal_hole() -> None:
    rep = build_report("w001", _chapters(1, 3))
    with pytest.raises(IngestionError):
        raise_on_fatal(rep)


def test_no_raise_when_clean() -> None:
    rep = build_report("w001", _chapters(1, 2, 3))
    raise_on_fatal(rep)  # ne doit pas lever
