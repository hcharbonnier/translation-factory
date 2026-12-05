"""Tests du controle de discipline des seuils pre-enregistres.

Le controle est deterministe : il compare les constantes lues par AST au
registre `config/thresholds.json` et exige, pour toute modification, une mise a
jour du registre **et** un artefact de pre-enregistrement existant.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _ROOT / "scripts" / "check_thresholds.py"


def _load_checker() -> Any:
    spec = importlib.util.spec_from_file_location("check_thresholds", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


checker = _load_checker()


def _setup(
    tmp_path: Path,
    *,
    source_value: str = "0.5",
    registry_value: float = 0.5,
    baseline_value: float | None = None,
    digest_baseline_value: float | None = None,
    changes: list[dict[str, Any]] | None = None,
    with_preregistration: bool = False,
) -> tuple[Path, Path]:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "sample.py").write_text(
        f"SAMPLE_THRESHOLD = {source_value}\n", encoding="utf-8"
    )
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "plan.md").write_text("plan\n", encoding="utf-8")
    if with_preregistration:
        (tmp_path / "docs" / "preregistration-test.md").write_text(
            "pre-registration\n", encoding="utf-8"
        )
    effective_baseline = (
        registry_value if baseline_value is None else baseline_value
    )
    digested_baseline = (
        effective_baseline
        if digest_baseline_value is None
        else digest_baseline_value
    )
    registry = {
        "schema_version": 1,
        "baseline_digest": checker.compute_baseline_digest(
            {"sample.threshold": digested_baseline}
        ),
        "thresholds": [
            {
                "id": "sample.threshold",
                "group": "sample_threshold",
                "kind": "warning",
                "source": "src/sample.py",
                "symbol": "SAMPLE_THRESHOLD",
                "value": registry_value,
                "baseline_value": effective_baseline,
                "provenance": {"decision": "T-1", "artifact": "docs/plan.md"},
            }
        ],
        "changes": changes or [],
    }
    registry_path = tmp_path / "config" / "thresholds.json"
    registry_path.parent.mkdir()
    registry_path.write_text(json.dumps(registry), encoding="utf-8")
    return registry_path, tmp_path


def _change(
    *,
    previous_value: float = 0.5,
    value: float = 0.75,
    preregistration: str = "docs/preregistration-test.md",
) -> dict[str, Any]:
    return {
        "group": "sample_threshold",
        "previous_value": previous_value,
        "value": value,
        "decision": "T-2",
        "preregistration": preregistration,
    }


def test_unchanged_registry_passes(tmp_path: Path) -> None:
    registry_path, root = _setup(tmp_path)
    assert checker.check_registry(registry_path, root) == []


def test_unregistered_threshold_change_fails(tmp_path: Path) -> None:
    registry_path, root = _setup(tmp_path, source_value="0.6", registry_value=0.5)
    errors = checker.check_registry(registry_path, root)
    assert errors
    assert any("SAMPLE_THRESHOLD" in error and "registre" in error for error in errors)


def test_registered_change_with_preregistration_passes(tmp_path: Path) -> None:
    registry_path, root = _setup(
        tmp_path,
        source_value="0.75",
        registry_value=0.75,
        baseline_value=0.5,
        changes=[_change()],
        with_preregistration=True,
    )
    assert checker.check_registry(registry_path, root) == []


def test_missing_preregistration_artifact_fails(tmp_path: Path) -> None:
    registry_path, root = _setup(
        tmp_path,
        source_value="0.75",
        registry_value=0.75,
        baseline_value=0.5,
        changes=[_change()],
        with_preregistration=False,
    )
    errors = checker.check_registry(registry_path, root)
    assert errors
    assert any("pre-enregistrement absent" in error for error in errors)


def test_registry_update_without_change_record_fails(tmp_path: Path) -> None:
    registry_path, root = _setup(
        tmp_path, source_value="0.75", registry_value=0.75, baseline_value=0.5
    )
    errors = checker.check_registry(registry_path, root)
    assert errors
    assert any("aucun changement" in error or "changement" in error for error in errors)


def test_change_record_without_registry_update_fails(tmp_path: Path) -> None:
    registry_path, root = _setup(
        tmp_path,
        source_value="0.5",
        registry_value=0.5,
        baseline_value=0.5,
        changes=[_change()],
        with_preregistration=True,
    )
    errors = checker.check_registry(registry_path, root)
    assert errors
    assert any("dernier changement" in error for error in errors)


def test_baseline_edit_without_digest_update_fails(tmp_path: Path) -> None:
    registry_path, root = _setup(
        tmp_path,
        source_value="0.5",
        registry_value=0.5,
        baseline_value=0.75,
        digest_baseline_value=0.5,
    )
    errors = checker.check_registry(registry_path, root)
    assert errors
    assert any("baseline_digest" in error for error in errors)


def test_source_path_traversal_fails(tmp_path: Path) -> None:
    registry_path, root = _setup(tmp_path)
    data = json.loads(registry_path.read_text(encoding="utf-8"))
    data["thresholds"][0]["source"] = "../outside.py"
    registry_path.write_text(json.dumps(data), encoding="utf-8")
    errors = checker.check_registry(registry_path, root)
    assert errors
    assert any("hors du depot" in error or "absolu" in error for error in errors)


def test_preregistration_path_traversal_fails(tmp_path: Path) -> None:
    registry_path, root = _setup(
        tmp_path,
        source_value="0.75",
        registry_value=0.75,
        baseline_value=0.5,
        changes=[_change(preregistration="../outside.md")],
    )
    errors = checker.check_registry(registry_path, root)
    assert errors
    assert any("hors du depot" in error or "absolu" in error for error in errors)


def test_malformed_registry_exits_nonzero(tmp_path: Path, capsys: Any) -> None:
    registry_path = tmp_path / "bad.json"
    registry_path.write_text("{", encoding="utf-8")
    assert checker.main(["--registry", str(registry_path), "--root", str(tmp_path)]) == 1
    assert "ERREUR" in capsys.readouterr().err


def test_repository_registry_is_current() -> None:
    errors = checker.check_registry(_ROOT / "config" / "thresholds.json", _ROOT)
    assert errors == []
