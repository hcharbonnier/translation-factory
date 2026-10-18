"""Tests de `build_gateway` : surcharge du modèle dev/test (fichier .env) et mode JSON.

En dev/test, la variable `OPENAI_MODEL` (fichier .env) est le seul modèle
fonctionnel : elle sert tous les rôles et désactive `response_format: json_object`
(certains modèles de raisonnement y répondent en laissant `content` vide).
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from factory.config import Settings
from factory.llm.factory import _override_all_roles, build_gateway
from factory.llm.roles import ModelsConfig, RoleConfig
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


def test_override_all_roles_preserves_reasoning() -> None:
    """La surcharge dev/test ne porte que sur le modèle joignable : les réglages
    de raisonnement (`thinking`/`reasoning_effort`) de chaque rôle sont conservés."""
    models = ModelsConfig(
        version=1,
        roles={
            "translator": RoleConfig(
                model="m/t", fallback="m/f", thinking=True, reasoning_effort="xhigh",
                max_token=2000,
            ),
            "extractor": RoleConfig(model="m/e", thinking=False),
        },
    )
    m = _override_all_roles(models, "unsloth/qwen3.8-27b")
    t = m.get("translator")
    assert t.model == "unsloth/qwen3.8-27b" and t.fallback is None
    assert t.thinking is True and t.reasoning_effort == "xhigh"
    assert t.max_token == 2000
    assert m.get("extractor").thinking is False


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


def test_build_gateway_unlimited_concurrency_by_default(
    no_dotenv: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("FACTORY_LLM_MAX_CONCURRENCY", raising=False)
    # `_env_file=None` : hermétique au `.env` local du développeur (la variable
    # peut y être posée — c'est le cas en dev — sans faire partie du test).
    gw = build_gateway(Settings(_env_file=None), default_models(), object())
    assert gw.limiter is None, "0 = illimité : aucune file de concurrence"


def test_build_gateway_max_concurrency_from_env(
    no_dotenv: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FACTORY_LLM_MAX_CONCURRENCY : la passerelle borne ses requêtes en vol."""
    monkeypatch.setenv("FACTORY_LLM_MAX_CONCURRENCY", "3")
    gw = build_gateway(Settings(_env_file=None), default_models(), object())
    assert gw.limiter is not None


def test_settings_rejects_negative_concurrency(no_dotenv: None) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_max_concurrency=-1)


def test_build_gateway_llm_timeout_default(no_dotenv: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """Sans FACTORY_LLM_TIMEOUT : borne transport par défaut (600 s, conf serveur LLM)."""
    monkeypatch.delenv("FACTORY_LLM_TIMEOUT", raising=False)
    gw = build_gateway(Settings(_env_file=None), default_models(), object())
    assert gw.timeout == 600.0


def test_build_gateway_llm_timeout_from_env(no_dotenv: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """FACTORY_LLM_TIMEOUT : borne transport de la passerelle et du client batch."""
    monkeypatch.setenv("FACTORY_LLM_TIMEOUT", "123")
    monkeypatch.setenv("FACTORY_BATCH", "1")
    gw = build_gateway(Settings(_env_file=None), default_models(), object())
    assert gw.timeout == 123.0
    assert gw.batch is not None and gw.batch.timeout == 123.0


def test_settings_rejects_non_positive_timeout(no_dotenv: None) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_timeout=0)
