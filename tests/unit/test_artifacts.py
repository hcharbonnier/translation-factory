"""Tests du stockage d'artefacts content-addressed (SHA-256)."""

from __future__ import annotations

from pathlib import Path

from factory.llm.artifacts import ArtifactStore


def test_store_load_roundtrip(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path)
    sha = store.store({"a": 1, "b": "x"})
    assert store.exists(sha)
    assert store.load(sha) == {"a": 1, "b": "x"}


def test_content_addressed_deterministic(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path)
    s1 = store.store({"x": 1})
    s2 = store.store({"x": 1})
    assert s1 == s2
    assert store.store({"x": 2}) != s1


def test_uses_subdirectories(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path)
    sha = store.store({"x": 1})
    assert (tmp_path / sha[:2] / f"{sha}.json").exists()
