"""Unit checks for the naming-set generator helpers (no DB, no LLM call)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

from factory.config import Settings


def _load_script() -> Any:
    path = Path(__file__).resolve().parents[2] / "scripts" / "build_naming_set.py"
    spec = importlib.util.spec_from_file_location("build_naming_set", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_canonical_alias_pairs_is_order_independent() -> None:
    module = _load_script()
    rows = [
        ("A", "e2", 5, 1, 1),
        ("A", "e1", 5, 1, 2),
        ("A", "e1", 9, 1, 3),
        ("B", "e3", 1, 1, 4),
        ("C", "e2", 5, 1, 5),
        ("C", "e1", 5, 1, 6),
    ]
    expected = [("A", "e1"), ("B", "e3"), ("C", "e1")]
    assert module._canonical_alias_pairs(rows) == expected
    assert module._canonical_alias_pairs(reversed(rows)) == expected


def test_canonical_alias_pairs_resolves_duplicate_form_by_frequency() -> None:
    module = _load_script()
    rows = [
        ("Same", "e1", 1, 1, 1),
        ("Same", "e2", 7, 1, 2),
    ]
    assert module._canonical_alias_pairs(rows) == [("Same", "e2")]


def test_refuse_pilot_db_name_is_case_insensitive(tmp_path: Path) -> None:
    module = _load_script()
    target = tmp_path / "PILOT.DB"
    settings = Settings(db_url=f"sqlite+aiosqlite:///{target}")
    with pytest.raises(SystemExit):
        module._refuse_repository_pilot(settings)


def test_refuse_symlink_to_repository_pilot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_script()
    original = tmp_path / "pilot.db"
    original.write_bytes(b"")
    copy = tmp_path / "copy.db"
    try:
        copy.symlink_to(original)
    except OSError:
        pytest.skip("symlinks unavailable")
    monkeypatch.setattr(module, "_repository_pilot_paths", lambda: (original,))
    settings = Settings(db_url=f"sqlite+aiosqlite:///{copy}")
    with pytest.raises(SystemExit):
        module._refuse_repository_pilot(settings)


def test_refuse_allows_a_renamed_copy() -> None:
    module = _load_script()
    settings = Settings(db_url="sqlite+aiosqlite:///./pilot-run.db")
    module._refuse_repository_pilot(settings)


def test_rationale_strips_metadata_marker() -> None:
    module = _load_script()
    annotation = module.NamingAnnotation(
        category="other",
        verdict="ambiguous",
        rationale="defensible either way |||ok",
    )
    assert annotation.rationale == "defensible either way"
