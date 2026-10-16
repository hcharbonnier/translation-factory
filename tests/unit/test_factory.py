"""Tests de `build_gateway` : surcharge du modèle dev/test (fichier .env) et mode JSON.

En dev/test, la variable `OPENAI_MODEL` (fichier .env) est le seul modèle
fonctionnel : elle sert tous les rôles et désactive `response_format: json_object`
(certains modèles de raisonnement y répondent en laissant `content` vide).
"""

from __future__ import annotations

import pytest

from factory.config import Settings
from factory.llm.factory import _override_all_roles, build_gateway
from tests.helpers import default_models


@pytest.fixture
def no_dotenv(monkeypatch: pytest.MonkeyPatch) -> None:
    """Neutralise `load_dotenv` pour que l'environnement soit entièrement contrôlé."""
    monkeypatch.setattr("factory.llm.factory.load_dotenv", lambda **kw: None)
    monkeypatch.delenv("OPENAI_URL", raising=False)
    monkeypatch.delenv("OPENAI_APIKEY", raising=False)
    monkeypatch.delenv("OPENAI_MODEL", raising=False)


def test_override_all_roles() -> None:
    m = _override_all_roles(default_models(), "unsloth/qwen3.8-27b")
    assert set(m.roles) == set(default_models().roles)
    assert all(rc.model == "unsloth/qwen3.8-27b" for rc in m.roles.values())
    assert all(rc.fallback is None for rc in m.roles.values())
    assert m.version == default_models().version


def test_build_gateway_dev_model_overrides_roles(no_dotenv: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_MODEL", "unsloth/qwen3.8-27b")
    gw = build_gateway(Settings(), default_models(), object())
    assert all(rc.model == "unsloth/qwen3.8-27b" for rc in gw.models.roles.values())
    assert all(rc.fallback is None for rc in gw.models.roles.values())
    assert gw.json_mode is False


def test_build_gateway_without_dev_model_keeps_roles(no_dotenv: None) -> None:
    gw = build_gateway(Settings(), default_models(), object())
    assert gw.models.get("extractor").model == "anthropic/claude-sonnet-4-5"
    assert gw.models.get("judge").model == "openai/gpt-5"
    assert gw.json_mode is True
