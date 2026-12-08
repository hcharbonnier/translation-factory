"""Tests for the QE-1 backends (no model download)."""

from __future__ import annotations

import pytest

from eval.qe1 import backends
from eval.qe1.backends import (
    BackendUnavailable,
    FixedBackend,
    HeuristicBackend,
    MetricXBackend,
    backend_info,
)


def test_heuristic_scores_are_bounded_and_directionally_sane() -> None:
    backend = HeuristicBackend()
    scores = backend.score(
        [
            ("source chinois", "Une traduction francaise correcte."),
            ("source chinois", "source chinois"),
            ("source chinois", ""),
            ("source chinois", "\u5b8c\u5168\u4e2d\u6587"),
        ]
    )
    assert all(0.0 <= score <= 25.0 for score in scores)
    assert scores[1] == 25.0
    assert scores[2] == 25.0
    assert scores[3] > 0.0


def test_fixed_backend_checks_length() -> None:
    backend = FixedBackend(values=(1.0, 2.0))
    assert backend.score([("a", "b"), ("c", "d")]) == [1.0, 2.0]
    with pytest.raises(ValueError):
        backend.score([("a", "b")])


def test_metricx_metadata_is_license_compatible() -> None:
    backend = MetricXBackend()
    assert backend.license == "Apache-2.0"
    assert backend.model_id.startswith("google/metricx-24-hybrid-large")
    assert backend_info(backend)["license"] == "Apache-2.0"


def test_metricx_reports_missing_dependency(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(name: str) -> object:
        raise ImportError(name)

    monkeypatch.setattr(backends.importlib, "import_module", missing)
    backend = MetricXBackend()
    with pytest.raises(BackendUnavailable, match="requirements-metricx"):
        backend.score([("a", "b")])


def test_metricx_rejects_invalid_sizes() -> None:
    with pytest.raises(ValueError, match="max_input_length"):
        MetricXBackend(max_input_length=8)
    with pytest.raises(ValueError, match="batch_size"):
        MetricXBackend(batch_size=0)


def test_metricx_empty_pairs_does_not_load() -> None:
    assert MetricXBackend().score([]) == []


def test_backend_info_heuristic() -> None:
    info = backend_info(HeuristicBackend())
    assert info["backend"] == "heuristic"
    assert info["license"] == "project-internal"
