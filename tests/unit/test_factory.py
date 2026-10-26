"""Tests de `build_gateway` : mode JSON et surcharge dev/test (D-M13).

La surcharge dev/test (un seul modèle pour tous les rôles) est appliquée à la
résolution de config (`config_store.dev_override_model`, base avant env) ;
`build_gateway` n'en déduit que le mode JSON. Le modèle de dev/test est un
modèle de raisonnement qui, en `response_format: json_object`, répond en
laissant `content` vide — d'où `json_mode=False` quand la surcharge est active.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from factory.config import Settings
from factory.llm.factory import build_gateway
from factory.llm.roles import ModelsConfig, RoleConfig
from tests.helpers import default_models


@pytest.fixture
def no_dotenv(monkeypatch: pytest.MonkeyPatch) -> None:
    """Neutralise `load_dotenv` pour que l'environnement soit entièrement contrôlé."""
    monkeypatch.setattr("factory.llm.factory.load_dotenv", lambda **kw: None)
    monkeypatch.delenv("OPENAI_URL", raising=False)
    monkeypatch.delenv("OPENAI_APIKEY", raising=False)
    monkeypatch.delenv("OPENAI_MODEL", raising=False)


def test_build_gateway_dev_override_disables_json_mode(no_dotenv: None) -> None:
    """D-M13 : surcharge active → `response_format: json_object` désactivé."""
    models = ModelsConfig(
        version=1,
        roles={"extractor": RoleConfig(model="unsloth/qwen3.8-27b")},
        dev_override=True,
    )
    gw = build_gateway(Settings(), models, object())
    assert gw.json_mode is False
    assert gw.models.get("extractor").model == "unsloth/qwen3.8-27b"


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
    """FACTORY_LLM_TIMEOUT : borne transport de la passerelle (batch supprimé, annexe 1e)."""
    monkeypatch.setenv("FACTORY_LLM_TIMEOUT", "123")
    gw = build_gateway(Settings(_env_file=None), default_models(), object())
    assert gw.timeout == 123.0
    assert not hasattr(gw, "batch"), "le client batch maison est supprimé (annexe 1e)"


def test_settings_rejects_non_positive_timeout(no_dotenv: None) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_timeout=0)
