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
from factory.llm.rate_limit import RateLimitRegistry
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


def test_settings_phase_concurrency_accepts_zero_as_unlimited(no_dotenv: None) -> None:
    assert Settings(_env_file=None).llm_phase_concurrency == 4
    assert Settings(_env_file=None, llm_phase_concurrency=0).llm_phase_concurrency == 0
    assert Settings(_env_file=None, llm_phase_concurrency=7).llm_phase_concurrency == 7


def test_settings_phase_concurrency_rejects_negative(no_dotenv: None) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_phase_concurrency=-1)


def test_build_gateway_rate_limit_defaults_to_one_per_second(
    no_dotenv: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defaut global : 1 appel/s par backend, registre propre a la passerelle."""
    monkeypatch.delenv("FACTORY_LLM_RATE_LIMIT_PER_SECOND", raising=False)
    gw = build_gateway(Settings(_env_file=None), default_models(), object())
    assert gw.rate_limit_per_second == 1.0
    assert isinstance(gw.rate_limiters, RateLimitRegistry)


def test_build_gateway_rate_limit_from_env(
    no_dotenv: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FACTORY_LLM_RATE_LIMIT_PER_SECOND", "0")
    gw = build_gateway(Settings(_env_file=None), default_models(), object())
    assert gw.rate_limit_per_second == 0.0


def test_build_gateway_shares_injected_rate_limit_registry(no_dotenv: None) -> None:
    """Le registre injecte (worker Temporal, gestionnaire) est partage tel quel."""
    registry = RateLimitRegistry()
    gw = build_gateway(
        Settings(_env_file=None), default_models(), object(), rate_limiters=registry
    )
    assert gw.rate_limiters is registry


def test_build_gateway_without_injection_gets_a_per_gateway_registry(
    no_dotenv: None,
) -> None:
    """CLI/autres appelants : un registre par passerelle, jamais partage a l'aveugle."""
    first = build_gateway(Settings(_env_file=None), default_models(), object())
    second = build_gateway(Settings(_env_file=None), default_models(), object())
    assert first.rate_limiters is not second.rate_limiters


def test_settings_rejects_negative_rate_limit(no_dotenv: None) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_rate_limit_per_second=-0.5)
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, llm_rate_limit_per_second=bad)


def test_build_gateway_retry_defaults(no_dotenv: None) -> None:
    """Retries applicatifs : 3 tentatives, base 1 s, plafond 30 s (D-M25 revise)."""
    gw = build_gateway(Settings(_env_file=None), default_models(), object())
    assert gw._default_max_attempts == 3
    assert gw._retry_base_delay_s == 1.0
    assert gw._retry_max_delay_s == 30.0


def test_build_gateway_retry_settings_from_env(no_dotenv: None) -> None:
    gw = build_gateway(
        Settings(
            _env_file=None,
            llm_max_attempts=5,
            llm_retry_base_delay_s=0.5,
            llm_retry_max_delay_s=12.0,
        ),
        default_models(),
        object(),
    )
    assert gw._default_max_attempts == 5
    assert gw._retry_base_delay_s == 0.5
    assert gw._retry_max_delay_s == 12.0


def test_settings_rejects_out_of_range_retry_values(no_dotenv: None) -> None:
    for bad in (0, 16):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, llm_max_attempts=bad)
    for key in ("llm_retry_base_delay_s", "llm_retry_max_delay_s"):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, **{key: -0.1})
        for bad in (float("nan"), float("inf"), float("-inf")):
            with pytest.raises(ValidationError):
                Settings(_env_file=None, **{key: bad})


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
