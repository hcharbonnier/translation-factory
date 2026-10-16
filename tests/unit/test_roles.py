"""Tests du chargement des rôles LLM (models.yaml)."""

import pytest

from factory.llm.roles import RoleConfigError, family_conflict, load_models


def test_load_valid_models(tmp_path) -> None:
    p = tmp_path / "models.yaml"
    p.write_text(
        "version: 1\n"
        "roles:\n"
        "  translator:\n"
        "    model: anthropic/claude-opus-4-1\n"
        "    fallback: openai/gpt-5\n"
        "  judge:\n"
        "    model: openai/gpt-5\n",
        encoding="utf-8",
    )
    cfg = load_models(p)
    assert cfg.version == 1
    assert cfg.get("translator").model == "anthropic/claude-opus-4-1"
    assert cfg.get("translator").fallback == "openai/gpt-5"
    assert cfg.get("judge").fallback is None


def test_judge_same_family_not_rejected(tmp_path) -> None:
    """Même famille pour juge/traducteur : non bloquant, mais signalé (invariant 5)."""
    p = tmp_path / "models.yaml"
    p.write_text(
        "roles:\n"
        "  translator:\n"
        "    model: anthropic/claude-opus-4-1\n"
        "  judge:\n"
        "    model: anthropic/claude-sonnet-4-5\n",
        encoding="utf-8",
    )
    cfg = load_models(p)
    assert cfg.get("translator").model == "anthropic/claude-opus-4-1"
    assert cfg.get("judge").model == "anthropic/claude-sonnet-4-5"
    conflict = family_conflict(cfg)
    assert conflict is not None
    assert "famille" in conflict


def test_judge_different_family_no_conflict(tmp_path) -> None:
    p = tmp_path / "models.yaml"
    p.write_text(
        "roles:\n"
        "  translator:\n"
        "    model: anthropic/claude-opus-4-1\n"
        "  judge:\n"
        "    model: openai/gpt-5\n",
        encoding="utf-8",
    )
    cfg = load_models(p)
    assert family_conflict(cfg) is None


def test_missing_roles_key(tmp_path) -> None:
    p = tmp_path / "models.yaml"
    p.write_text("version: 1\n", encoding="utf-8")
    with pytest.raises(RoleConfigError):
        load_models(p)


def test_get_unknown_role(tmp_path) -> None:
    p = tmp_path / "models.yaml"
    p.write_text("roles:\n  judge:\n    model: openai/gpt-5\n", encoding="utf-8")
    cfg = load_models(p)
    with pytest.raises(RoleConfigError):
        cfg.get("translator")
