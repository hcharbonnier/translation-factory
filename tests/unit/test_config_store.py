"""`llm/config_store.py` — configuration LLM en base (D-M1, M1 socle).

Couvre : schéma typé `SETTING_SCHEMAS` (D-M26), CRUD backends/modèles/rôles,
`spec` avec `backend:<id>` (D-M8), journal de versions (D-M4/D-M12), secrets
jamais en clair (D-M3/D-M11).
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import AppSetting
from factory.llm import config_store as cs
from factory.llm import secrets as sec
from factory.llm.roles import DEFAULT_EFFORT_LADDER, RoleConfig

MASTER = "master-secret-test-1234567890abcd"


@pytest.fixture(autouse=True)
def _master_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sec, "_from_env", lambda: MASTER)


# ---------------------------------------------------------------------------
# SETTING_SCHEMAS (D-M26)
# ---------------------------------------------------------------------------


def test_setting_schemas_inventory() -> None:
    """Le registre porte l'inventaire complet de l'ex-`.env` (§6.3)."""
    expected = {
        "budget_usd",
        "budget_token_cap",
        "llm_data_collection",
        "llm_zdr",
        "llm_debug_payloads",
        "llm_timeout_s",
        "llm_max_concurrency",
        "llm_rate_limit_per_second",
        "llm_max_attempts",
        "llm_retry_base_delay_s",
        "llm_retry_max_delay_s",
        "llm_phase_concurrency",
        "arc_concurrency",
        "review_max_decisions",
        "mqm_weight_critical",
        "mqm_weight_major",
        "mqm_weight_minor",
        "mqm_weight_cosmetic",
        "mqm_fail_threshold",
        "confidence_threshold",
        "minor_issue_threshold",
        "second_chance_enabled",
        "second_chance_min_gain",
        "naming_confidence_threshold",
        "audit_max_rounds",
        "style_drift_z",
        "style_drift_min_arcs",
        "style_audit_enabled",
        "style_audit_max_pairs",
        "style_audit_segments",
        "style_audit_min_chars",
        "judge_passes",
        "judge_passes_reinforced",
        "judge_disagreement_rejudge",
        "judge_kappa_min",
        "thresholds_fixed_at",
        "generic_copy_of_source_ratio",
        "generic_ngram_min_repeats",
            "generic_lingua_enabled",
            "generic_lingua_min_confidence",
            "paratext_repeat_ratio",
            "artifacts_dir",
        "prompts_dir",
        "archive_dir",
        "locales_dir",
        "log_level",
        "default_target_language",
        "temporal_address",
        "web_cookie_secure",
        "web_session_ttl_hours",
        "dev_override_model",
    }
    assert set(cs.SETTING_SCHEMAS) == expected


def test_setting_labels_and_help_exist_in_en() -> None:
    """Chaque reglage du registre a un libelle et une aide dans le bundle anglais."""
    bundle = json.loads(Path("locales", "en.json").read_text(encoding="utf-8"))
    strings = bundle["strings"]
    for key in cs.SETTING_SCHEMAS:
        for suffix in ("label", "help"):
            full = f"settings.{key}.{suffix}"
            assert full in strings, f"en : {full} manquant"
            assert strings[full]["text"].strip(), f"en : {full} vide"
    assert "llm_debug_payloads" in cs.SETTING_SCHEMAS


def test_setting_defaults_are_typed() -> None:
    assert cs.validate_setting("budget_usd", 100.0) == 100.0
    assert cs.validate_setting("judge_passes", 3) == 3
    assert cs.validate_setting("second_chance_enabled", False) is False
    assert cs.validate_setting("audit_max_rounds", 2) == 2
    assert cs.validate_setting("style_audit_enabled", False) is False
    assert cs.validate_setting("review_max_decisions", None) is None
    assert cs.validate_setting("review_max_decisions", 200) == 200
    assert cs.validate_setting("budget_token_cap", None) is None
    assert cs.validate_setting("budget_token_cap", 50000) == 50000
    assert cs.validate_setting("llm_data_collection", None) is None
    assert cs.validate_setting("llm_data_collection", "") is None
    assert cs.validate_setting("llm_data_collection", "deny") == "deny"
    assert cs.validate_setting("llm_data_collection", "allow") == "allow"
    assert cs.SETTING_SCHEMAS["llm_data_collection"].kind == "str|null"
    assert cs.SETTING_SCHEMAS["llm_data_collection"].order == 12
    assert cs.SETTING_SCHEMAS["llm_data_collection"].default == "deny"
    assert cs.SETTING_SCHEMAS["llm_zdr"].kind == "bool"
    assert cs.SETTING_SCHEMAS["llm_zdr"].order == 13
    assert cs.SETTING_SCHEMAS["llm_zdr"].default is True
    assert cs.validate_setting("llm_zdr", True) is True
    assert cs.validate_setting("llm_zdr", False) is False
    assert cs.SETTING_SCHEMAS["llm_debug_payloads"].kind == "bool"
    assert cs.SETTING_SCHEMAS["llm_debug_payloads"].order == 14
    assert cs.SETTING_SCHEMAS["llm_debug_payloads"].default is False
    assert cs.validate_setting("llm_debug_payloads", True) is True
    assert cs.validate_setting("llm_debug_payloads", False) is False
    assert cs.SETTING_SCHEMAS["llm_rate_limit_per_second"].kind == "float"
    assert cs.SETTING_SCHEMAS["llm_rate_limit_per_second"].default == 1.0
    assert cs.validate_setting("llm_rate_limit_per_second", 0) == 0.0
    assert cs.validate_setting("llm_rate_limit_per_second", 2.5) == 2.5
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(cs.SettingValidationError, match="nombre fini"):
            cs.validate_setting("llm_rate_limit_per_second", bad)
    assert cs.SETTING_SCHEMAS["llm_max_attempts"].kind == "int"
    assert cs.SETTING_SCHEMAS["llm_max_attempts"].default == 3
    assert cs.validate_setting("llm_max_attempts", 1) == 1
    assert cs.validate_setting("llm_max_attempts", 15) == 15
    for bad in (0, 16, True):
        with pytest.raises(cs.SettingValidationError):
            cs.validate_setting("llm_max_attempts", bad)
    assert cs.SETTING_SCHEMAS["llm_retry_base_delay_s"].kind == "float"
    assert cs.SETTING_SCHEMAS["llm_retry_base_delay_s"].default == 1.0
    assert cs.validate_setting("llm_retry_base_delay_s", 0) == 0.0
    assert cs.validate_setting("llm_retry_base_delay_s", 2.5) == 2.5
    assert cs.SETTING_SCHEMAS["llm_retry_max_delay_s"].kind == "float"
    assert cs.SETTING_SCHEMAS["llm_retry_max_delay_s"].default == 30.0
    assert cs.validate_setting("llm_retry_max_delay_s", 0) == 0.0
    for key in ("llm_retry_base_delay_s", "llm_retry_max_delay_s"):
        for bad in (float("nan"), float("inf"), float("-inf"), -0.1):
            with pytest.raises(cs.SettingValidationError):
                cs.validate_setting(key, bad)
    assert cs.validate_setting("artifacts_dir", "artifacts").as_posix() == "artifacts"
    assert cs.validate_setting("log_level", "INFO") == "INFO"
    assert cs.validate_setting("dev_override_model", None) is None
    for key, spec in cs.SETTING_SCHEMAS.items():
        assert cs.validate_setting(key, spec.default) == spec.validate(spec.default)


def test_setting_routing_defaults_match_preregistered_values() -> None:
    assert cs.SETTING_SCHEMAS["mqm_weight_critical"].default == 25.0
    assert cs.SETTING_SCHEMAS["mqm_weight_major"].default == 5.0
    assert cs.SETTING_SCHEMAS["mqm_weight_minor"].default == 1.0
    assert cs.SETTING_SCHEMAS["mqm_weight_cosmetic"].default == 0.0
    assert cs.SETTING_SCHEMAS["mqm_fail_threshold"].default == 10.0
    assert cs.SETTING_SCHEMAS["confidence_threshold"].default == 0.6
    assert cs.SETTING_SCHEMAS["minor_issue_threshold"].default == 3
    assert cs.validate_setting("mqm_weight_major", 7) == 7.0
    assert cs.validate_setting("minor_issue_threshold", 4) == 4
    with pytest.raises(cs.SettingValidationError, match="minimum"):
        cs.validate_setting("mqm_fail_threshold", 0.0)
    with pytest.raises(cs.SettingValidationError, match="maximum"):
        cs.validate_setting("confidence_threshold", 1.1)
    with pytest.raises(cs.SettingValidationError, match="minimum"):
        cs.validate_setting("minor_issue_threshold", -1)
    with pytest.raises(cs.SettingValidationError, match="entier attendu"):
        cs.validate_setting("minor_issue_threshold", 3.5)


def test_setting_orders_are_unique() -> None:
    orders = [spec.order for spec in cs.SETTING_SCHEMAS.values()]
    assert len(orders) == len(set(orders))


def test_setting_unknown_key_refused() -> None:
    with pytest.raises(cs.SettingValidationError, match="inconnu"):
        cs.validate_setting("nope", 1)


def test_setting_strict_types() -> None:
    with pytest.raises(cs.SettingValidationError, match="entier attendu"):
        cs.validate_setting("judge_passes", "3")
    with pytest.raises(cs.SettingValidationError, match="entier attendu"):
        cs.validate_setting("judge_passes", True)
    with pytest.raises(cs.SettingValidationError, match="booléen attendu"):
        cs.validate_setting("second_chance_enabled", 0)
    with pytest.raises(cs.SettingValidationError, match="chaîne attendue"):
        cs.validate_setting("default_target_language", 12)
    assert cs.validate_setting("llm_timeout_s", 600) == 600.0


def test_setting_phase_concurrency_accepts_zero() -> None:
    """0 = illimité : le réglage admin l'accepte, les négatifs restent refusés."""
    spec = cs.SETTING_SCHEMAS["llm_phase_concurrency"]
    assert spec.minimum == 0
    assert spec.default == 4
    assert cs.validate_setting("llm_phase_concurrency", 0) == 0
    assert cs.validate_setting("llm_phase_concurrency", 6) == 6
    with pytest.raises(cs.SettingValidationError, match="minimum"):
        cs.validate_setting("llm_phase_concurrency", -1)


def test_setting_bounds_and_enum() -> None:
    with pytest.raises(cs.SettingValidationError, match="minimum"):
        cs.validate_setting("judge_passes", 0)
    with pytest.raises(cs.SettingValidationError, match="maximum"):
        cs.validate_setting("judge_passes_reinforced", 21)
    with pytest.raises(cs.SettingValidationError, match="maximum"):
        cs.validate_setting("judge_disagreement_rejudge", 0.6)
    with pytest.raises(cs.SettingValidationError, match="hors liste"):
        cs.validate_setting("log_level", "VERBOSE")
    with pytest.raises(cs.SettingValidationError, match="hors liste"):
        cs.validate_setting("llm_data_collection", "sometimes")
    with pytest.raises(cs.SettingValidationError, match="minimum"):
        cs.validate_setting("budget_usd", -1.0)
    with pytest.raises(cs.SettingValidationError, match="minimum"):
        cs.validate_setting("review_max_decisions", 0)
    with pytest.raises(cs.SettingValidationError, match="minimum"):
        cs.validate_setting("budget_token_cap", 0)
    with pytest.raises(cs.SettingValidationError, match="entier attendu"):
        cs.validate_setting("budget_token_cap", "50000")
    with pytest.raises(cs.SettingValidationError, match="entier attendu"):
        cs.validate_setting("review_max_decisions", "200")


def test_setting_date_is_iso() -> None:
    assert cs.validate_setting("thresholds_fixed_at", "2026-10-27") == "2026-10-27"
    with pytest.raises(cs.SettingValidationError, match="date ISO"):
        cs.validate_setting("thresholds_fixed_at", "27/10/2026")
    with pytest.raises(cs.SettingValidationError, match="date ISO"):
        cs.validate_setting("thresholds_fixed_at", "2026-13-01")
    with pytest.raises(cs.SettingValidationError, match="chaîne attendue"):
        cs.validate_setting("thresholds_fixed_at", 20261027)


def test_setting_path_is_relative_and_bounded() -> None:
    spec = cs.SettingSpec("nested", "path", "nested")
    with pytest.raises(cs.SettingValidationError, match="relatif"):
        spec.validate("/etc/passwd")
    with pytest.raises(cs.SettingValidationError, match="relatif"):
        cs.validate_setting("artifacts_dir", "../escape")
    assert cs.validate_setting("artifacts_dir", "a/b").as_posix() == "a/b"


ROOT_DIR_KEYS = ("artifacts_dir", "prompts_dir", "archive_dir", "locales_dir")


def test_setting_root_dirs_accept_absolute_but_refuse_traversal(tmp_path) -> None:
    """Deployment roots: absolute accepted (Docker `/data/artifacts`), `..` refused."""
    absolute = tmp_path / "data" / "artifacts"
    for key in ROOT_DIR_KEYS:
        assert cs.validate_setting(key, str(absolute)) == absolute
        assert cs.validate_setting(key, "/data/artifacts") == Path("/data/artifacts")
        if os.name == "nt":
            assert cs.validate_setting(key, "C:/data/artifacts") == Path("C:/data/artifacts")
        else:
            # No cross-platform normalization: a drive path has no POSIX anchor.
            assert cs.validate_setting(key, "C:/data/artifacts").as_posix() == "C:/data/artifacts"
        assert cs.validate_setting(key, "out/art").as_posix() == "out/art"
        with pytest.raises(cs.SettingValidationError, match="périmètre"):
            cs.validate_setting(key, "../escape")
        with pytest.raises(cs.SettingValidationError, match="périmètre"):
            cs.validate_setting(key, str(absolute / ".." / "escape"))
        with pytest.raises(cs.SettingValidationError, match="relatif"):
            cs.validate_setting(key, "")
        with pytest.raises(cs.SettingValidationError, match="chemin attendu"):
            cs.validate_setting(key, 3)
        with pytest.raises(cs.SettingValidationError, match="chemin attendu"):
            cs.validate_setting(key, None)


def test_non_root_path_setting_still_refuses_absolute() -> None:
    """`allow_absolute` is opt-in: a plain `path` setting stays relative."""
    spec = cs.SettingSpec("nested", "path", "nested")
    assert spec.allow_absolute is False
    with pytest.raises(cs.SettingValidationError, match="relatif"):
        spec.validate("/etc/passwd")


def test_setting_null_model_empty_string() -> None:
    assert cs.validate_setting("dev_override_model", "") is None
    assert cs.validate_setting("dev_override_model", "m/dev") == "m/dev"


async def test_get_set_setting_roundtrip(session: AsyncSession) -> None:
    assert await cs.get_setting(session, "judge_passes") == 3
    assert await cs.set_setting(session, "judge_passes", 5, user_id=7) == 5
    assert await cs.get_setting(session, "judge_passes") == 5
    row = await session.get(AppSetting, "judge_passes")
    assert row is not None and row.updated_by == 7


async def test_set_setting_rejects_invalid_value(session: AsyncSession) -> None:
    with pytest.raises(cs.SettingValidationError):
        await cs.set_setting(session, "judge_passes", 0)
    assert await session.get(AppSetting, "judge_passes") is None


async def test_all_settings_fills_defaults(session: AsyncSession) -> None:
    settings = await cs.all_settings(session)
    assert settings["budget_usd"] == 100.0
    assert settings["artifacts_dir"].as_posix() == "artifacts"
    assert settings["dev_override_model"] is None


async def test_all_settings_accepts_absolute_env_default(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Docker env default (`FACTORY_ARTIFACTS_DIR=/data/artifacts`) is accepted."""
    from factory.config import Settings

    monkeypatch.setattr(
        "factory.config.get_settings",
        lambda: Settings(_env_file=None, artifacts_dir=Path("/data/artifacts")),
    )
    values = await cs.all_settings(session)
    assert values["artifacts_dir"] == Path("/data/artifacts")


async def test_seed_default_settings_idempotent(session: AsyncSession) -> None:
    assert await cs.seed_default_settings(session) == len(cs.SETTING_SCHEMAS)
    assert await cs.seed_default_settings(session) == 0


# ---------------------------------------------------------------------------
# Backends (D-M3/D-M11/D-M19)
# ---------------------------------------------------------------------------


async def test_create_backend_seals_the_key(session: AsyncSession) -> None:
    backend = await cs.create_backend(
        session,
        name="openrouter",
        provider="openrouter",
        base_url="https://openrouter.ai/api/v1",
        api_key="sk-live-abcdefgh1234",
        created_by=1,
    )
    assert re.fullmatch(r"bk_[0-9a-f]{12}", backend.id)
    assert backend.api_key_enc is not None and "sk-live" not in backend.api_key_enc
    assert backend.key_hint == "…1234"
    assert backend.key_cipher_id == sec.cipher_id(MASTER)
    assert sec.decrypt(backend.api_key_enc, MASTER, key_cipher_id=backend.key_cipher_id) == (
        "sk-live-abcdefgh1234"
    )


async def test_create_backend_with_absolute_artifacts_dir_row(session: AsyncSession) -> None:
    """Docker regression: an absolute root row no longer blocks admin writes.

    `create_backend` bumps the config, which re-reads every setting
    (`config_snapshot` -> `all_settings`): a rejected `artifacts_dir=/data/artifacts`
    row made backend creation fail with HTTP 400.
    """
    session.add(AppSetting(key="artifacts_dir", value="/data/artifacts"))
    await session.flush()
    backend = await cs.create_backend(
        session, name="docker", provider="openai", base_url="http://localhost:4000/v1"
    )
    assert backend.name == "docker"
    effective = await cs.effective_settings(session)
    assert effective.artifacts_dir == Path("/data/artifacts")
    values = await cs.all_settings(session)
    assert values["artifacts_dir"].as_posix() == "/data/artifacts"
    assert values["judge_passes"] == 3


async def test_create_backend_without_master_key_refuses_secret(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sec, "_from_env", lambda: "")
    with pytest.raises(cs.ConfigError, match="clé maîtresse absente"):
        await cs.create_backend(
            session, name="x", provider="openai", base_url="http://localhost:4000/v1", api_key="sk-1"
        )
    # Sans authentification (inférence locale) : toujours possible.
    backend = await cs.create_backend(
        session, name="local", provider="ollama", base_url="http://localhost:11434/v1"
    )
    assert backend.api_key_enc is None and backend.key_hint is None


async def test_backend_extra_headers_sealed_and_redacted(session: AsyncSession) -> None:
    """En-têtes = credentials : chiffrés au repos, indices seuls en sortie (D-M3/D-M11)."""
    backend = await cs.create_backend(
        session,
        name="hdr",
        provider="p",
        base_url="u",
        extra_headers={"Authorization": "Bearer sk-hdr-secret"},
    )
    assert "sk-hdr-secret" not in str(backend.extra_headers)
    assert sec.open_headers(backend.extra_headers) == {"Authorization": "Bearer sk-hdr-secret"}
    snapshot = await cs.config_snapshot(session)
    assert "sk-hdr-secret" not in str(snapshot)
    assert snapshot["backends"][0]["extra_headers"] == {"Authorization": "…cret"}
    updated = await cs.update_backend(session, backend.id, extra_headers={})
    assert updated.extra_headers is None


async def test_backend_headers_refuse_empty_values(session: AsyncSession) -> None:
    """Un en-tête sans valeur écraserait silencieusement la valeur calculée :
    `Authorization: ` vide remplace la clé API et l'appel part non authentifié
    (le endpoint répond alors « Missing Authentication header »)."""
    with pytest.raises(cs.ConfigError, match="écrase la clé API"):
        await cs.create_backend(
            session,
            name="hdr-empty",
            provider="p",
            base_url="u",
            extra_headers={"Authorization": ""},
        )
    with pytest.raises(cs.ConfigError, match="sans valeur"):
        await cs.create_backend(
            session, name="hdr-blank", provider="p", base_url="u", extra_headers={"X-A": " "}
        )


async def test_backend_headers_without_master_key_refused(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sec, "_from_env", lambda: "")
    with pytest.raises(cs.ConfigError, match="clé maîtresse absente"):
        await cs.create_backend(
            session, name="x", provider="p", base_url="u", extra_headers={"X-A": "b"}
        )


async def test_backend_name_unique(session: AsyncSession) -> None:
    await cs.create_backend(session, name="a", provider="p", base_url="u")
    with pytest.raises(cs.ConflictError, match="déjà utilisé"):
        await cs.create_backend(session, name="a", provider="p", base_url="u2")


async def test_backend_contract(session: AsyncSession) -> None:
    with pytest.raises(cs.ConfigError, match="protocole"):
        await cs.create_backend(
            session, name="a", provider="p", base_url="u", protocol="grpc"
        )
    with pytest.raises(cs.ConfigError, match="timeout_s"):
        await cs.create_backend(session, name="b", provider="p", base_url="u", timeout_s=0)
    with pytest.raises(cs.ConfigError, match="max_concurrency"):
        await cs.create_backend(session, name="c", provider="p", base_url="u", max_concurrency=-1)
    with pytest.raises(cs.ConfigError, match="rate_limit_per_second"):
        await cs.create_backend(
            session, name="d", provider="p", base_url="u", rate_limit_per_second=-1
        )
    with pytest.raises(cs.ConfigError, match="rate_limit_per_second"):
        await cs.create_backend(
            session, name="e", provider="p", base_url="u", rate_limit_per_second=True
        )


async def test_backend_rate_limit_override_and_snapshot(session: AsyncSession) -> None:
    """Surcharge nullable : valeur stockee, heritee par NULL, effacee par clear."""
    backend = await cs.create_backend(
        session, name="rate", provider="p", base_url="u", rate_limit_per_second=2.5
    )
    assert backend.rate_limit_per_second == 2.5
    snapshot = await cs.config_snapshot(session)
    stored = next(row for row in snapshot["backends"] if row["id"] == backend.id)
    assert stored["rate_limit_per_second"] == 2.5

    updated = await cs.update_backend(session, backend.id, rate_limit_per_second=0.0)
    assert updated.rate_limit_per_second == 0.0
    with pytest.raises(cs.ConfigError, match="rate_limit_per_second"):
        await cs.update_backend(session, backend.id, rate_limit_per_second=-0.5)
    for bad in (float("nan"), float("inf")):
        with pytest.raises(cs.ConfigError, match="rate_limit_per_second"):
            await cs.update_backend(session, backend.id, rate_limit_per_second=bad)
    cleared = await cs.update_backend(session, backend.id, clear_rate_limit=True)
    assert cleared.rate_limit_per_second is None


async def test_update_backend_rename_and_key(session: AsyncSession) -> None:
    backend = await cs.create_backend(
        session, name="old", provider="p", base_url="u", api_key="sk-111122223333"
    )
    updated = await cs.update_backend(
        session, backend.id, name="new", api_key="sk-999988887777", user_id=2
    )
    assert updated.name == "new"
    assert updated.key_hint == "…7777"
    cleared = await cs.update_backend(session, backend.id, clear_api_key=True)
    assert cleared.api_key_enc is None and cleared.key_hint is None


async def test_delete_backend_refused_while_models_remain(session: AsyncSession) -> None:
    """La garde porte sur les modèles **ajoutés** du backend, pas sur les rôles."""
    backend = await cs.create_backend(session, name="b", provider="p", base_url="u")
    await cs.upsert_model(session, backend.id, model_name="m/1")
    with pytest.raises(cs.ConflictError, match="ajouté"):
        await cs.delete_backend(session, backend.id)
    assert await cs.get_backend(session, backend.id) is not None


async def test_delete_backend_purges_catalog_candidates(session: AsyncSession) -> None:
    """Seuls les modèles **ajoutés** bloquent : les candidats de catalogue
    (relevé fournisseur, jamais ajoutés) ne sont qu'un cache et partent avec
    le backend."""
    backend = await cs.create_backend(session, name="b", provider="p", base_url="u")
    await cs.upsert_model(session, backend.id, model_name="m/candidat", active=False)
    await cs.upsert_model(session, backend.id, model_name="m/autre", active=False)
    assert await cs.delete_backend(session, backend.id) == []
    assert await cs.list_models(session, backend.id) == [], "les candidats meurent avec le backend"


async def test_delete_backend_clears_orphan_role_assignments(session: AsyncSession) -> None:
    """Sans modèle enregistré, le backend part ; les affectations orphelines
    (modèle jamais enregistré) sont retirées avec lui, jamais laissées fantômes."""
    backend = await cs.create_backend(session, name="b", provider="p", base_url="u")
    await cs.save_role(session, "translator", backend_id=backend.id, model="m/jamais-enregistré")
    unassigned = await cs.delete_backend(session, backend.id)
    assert unassigned == ["translator"]
    assert "translator" not in await cs.load_roles(session)
    with pytest.raises(cs.NotFoundError):
        await cs.get_backend(session, backend.id)


async def test_delete_backend_ok(session: AsyncSession) -> None:
    backend = await cs.create_backend(session, name="b", provider="p", base_url="u")
    assert await cs.delete_backend(session, backend.id) == []
    with pytest.raises(cs.NotFoundError):
        await cs.get_backend(session, backend.id)


# ---------------------------------------------------------------------------
# Raisonnement : leviers portes par le ROLE, bornes par le profil du modele
# ---------------------------------------------------------------------------


async def _backend(session: AsyncSession):
    return await cs.create_backend(session, name="b", provider="p", base_url="u")


async def test_role_effort_profile_validation(session: AsyncSession) -> None:
    backend = await _backend(session)
    options = {"type": "effort", "values": ["low", "medium", "high", "xhigh"]}
    await cs.upsert_model(session, backend.id, model_name="m/1", reasoning_options=options)
    row = await cs.save_role(
        session,
        "translator",
        backend_id=backend.id,
        model="m/1",
        thinking=True,
        reasoning_effort="high",
    )
    assert row.reasoning_effort == "high"
    with pytest.raises(cs.ConfigError, match="hors options publiées"):
        await cs.save_role(
            session,
            "translator",
            backend_id=backend.id,
            model="m/1",
            reasoning_effort="ultra",
        )
    with pytest.raises(cs.ConfigError, match="non applicable"):
        await cs.save_role(
            session,
            "translator",
            backend_id=backend.id,
            model="m/1",
            reasoning_budget=8192,
        )


async def test_role_toggle_profile_validation(session: AsyncSession) -> None:
    backend = await _backend(session)
    await cs.upsert_model(
        session, backend.id, model_name="m/toggle", reasoning_options={"type": "toggle"}
    )
    with pytest.raises(cs.ConfigError, match="toggle"):
        await cs.save_role(
            session,
            "translator",
            backend_id=backend.id,
            model="m/toggle",
            thinking=True,
            reasoning_effort="high",
        )
    row = await cs.save_role(
        session, "translator", backend_id=backend.id, model="m/toggle", thinking=False
    )
    assert row.thinking is False


async def test_role_budget_profile_validation(session: AsyncSession) -> None:
    backend = await _backend(session)
    options = {"type": "budget_tokens", "min": 1024, "max": 32768}
    await cs.upsert_model(session, backend.id, model_name="m/budget", reasoning_options=options)
    row = await cs.save_role(
        session,
        "analyst",
        backend_id=backend.id,
        model="m/budget",
        thinking=True,
        reasoning_budget=8192,
    )
    assert row.reasoning_budget == 8192
    with pytest.raises(cs.ConfigError, match="maximum publié"):
        await cs.save_role(
            session,
            "analyst",
            backend_id=backend.id,
            model="m/budget",
            reasoning_budget=65536,
        )
    with pytest.raises(cs.ConfigError, match="minimum publié"):
        await cs.save_role(
            session,
            "analyst",
            backend_id=backend.id,
            model="m/budget",
            reasoning_budget=512,
        )


async def test_role_thinking_false_with_effort_refused(session: AsyncSession) -> None:
    backend = await _backend(session)
    with pytest.raises(cs.ConfigError, match="refusée"):
        await cs.save_role(
            session,
            "judge",
            backend_id=backend.id,
            model="m/1",
            thinking=False,
            reasoning_effort="low",
        )


async def test_model_manual_without_metadata_guardrail(session: AsyncSession) -> None:
    """Profil inconnu : raisonnement demande refuse, raisonnement coupe autorise."""
    backend = await _backend(session)
    row = await cs.upsert_model(session, backend.id, model_name="m/custom", source="manual")
    assert row.source == "manual" and row.reasoning_options is None
    with pytest.raises(cs.ReasoningCompatibilityError, match="aucun profil"):
        await cs.save_role(
            session,
            "judge",
            backend_id=backend.id,
            model="m/custom",
            thinking=True,
            reasoning_effort="whatever",
        )
    # Le kill-switch reste autorise : le role ne demande plus de raisonnement.
    role = await cs.save_role(
        session,
        "judge",
        backend_id=backend.id,
        model="m/custom",
        thinking=False,
    )
    assert role.thinking is False


async def test_reasoning_guard_classification_and_save(session: AsyncSession) -> None:
    """Garde de borne : budget dur, effort indicatif, toggle, impose, inconnu."""
    backend = await _backend(session)
    budget = await cs.upsert_model(
        session,
        backend.id,
        model_name="m/budget",
        reasoning_options={"type": "budget_tokens", "min": 1024, "max": 16384},
    )
    effort = await cs.upsert_model(
        session,
        backend.id,
        model_name="m/effort",
        reasoning_options={"type": "effort", "values": ["low", "high"]},
    )
    toggle = await cs.upsert_model(
        session, backend.id, model_name="m/toggle", reasoning_options={"type": "toggle"}
    )
    mandatory = await cs.upsert_model(
        session,
        backend.id,
        model_name="m/mandatory",
        reasoning_options={"type": "toggle", "mandatory": True},
    )
    unknown = await cs.upsert_model(session, backend.id, model_name="m/unknown")

    from factory.llm.roles import reasoning_compatibility

    assert reasoning_compatibility(budget.reasoning_options).status == "compatible"
    assert reasoning_compatibility(effort.reasoning_options).status == "indicative"
    assert reasoning_compatibility(toggle.reasoning_options).status == "compatible"
    assert reasoning_compatibility(mandatory.reasoning_options).status == "incompatible"
    assert reasoning_compatibility(unknown.reasoning_options).status == "incompatible"

    # Bornes dures et indicatives : autorisees avec raisonnement.
    await cs.save_role(
        session,
        "analyst",
        backend_id=backend.id,
        model="m/budget",
        thinking=True,
        reasoning_budget=8192,
    )
    await cs.save_role(
        session,
        "judge",
        backend_id=backend.id,
        model="m/effort",
        thinking=True,
        reasoning_effort="high",
    )
    await cs.save_role(
        session,
        "translator",
        backend_id=backend.id,
        model="m/toggle",
        thinking=True,
    )

    # Raisonnement impose : refuse meme avec thinking false (kill-switch ignore).
    for thinking in (None, True, False):
        with pytest.raises(cs.ReasoningCompatibilityError, match="impose le raisonnement"):
            await cs.save_role(
                session,
                "reviewer",
                backend_id=backend.id,
                model="m/mandatory",
                thinking=thinking,
            )

    # Profil inconnu : refuse si le role demande du raisonnement, autorise sinon.
    with pytest.raises(cs.ReasoningCompatibilityError, match="aucun profil"):
        await cs.save_role(
            session, "reviewer", backend_id=backend.id, model="m/unknown", thinking=True
        )
    await cs.save_role(
        session, "reviewer", backend_id=backend.id, model="m/unknown", thinking=False
    )


async def test_reasoning_guard_applies_to_impact_preview(session: AsyncSession) -> None:
    """L'apercu d'impact refuse la meme projection non bornable que `save_role`."""
    backend = await _backend(session)
    await cs.upsert_model(session, backend.id, model_name="m/unknown")
    await cs.save_role(
        session, "judge", backend_id=backend.id, model="m/unknown", thinking=False
    )
    with pytest.raises(cs.ReasoningCompatibilityError, match="aucun profil"):
        await cs.role_impact(session, "judge", thinking=True)
    # La projection qui coupe la pensee reste valide.
    impact = await cs.role_impact(session, "judge", thinking=False)
    assert "thinking:off" in impact["new_spec"]


async def test_delete_model_allowed_when_assigned(session: AsyncSession) -> None:
    """Un modèle assigné reste supprimable — avec avertissement (rôles retournés).

    Les affectations meurent **avec** le modèle : le rôle redevient « à
    assigner » (jamais une assignation fantôme) et la suppression n'est jamais
    refusée, elle est signalée.
    """
    backend = await _backend(session)
    await cs.upsert_model(session, backend.id, model_name="m/1")
    await cs.save_role(session, "judge", backend_id=backend.id, model="m/1")
    unassigned = await cs.delete_model(session, backend.id, "m/1")
    assert unassigned == ["judge"], "l'avertissement porte les rôles désassignés"
    assert await cs.get_model(session, backend.id, "m/1") is None
    assert "judge" not in await cs.load_roles(session), "l'affectation meurt avec le modèle"
    assert not await cs.config_ready(session)
    # Sans affectation : liste vide.
    await cs.upsert_model(session, backend.id, model_name="m/2")
    assert await cs.delete_model(session, backend.id, "m/2") == []


# ---------------------------------------------------------------------------
# Rôles (D-M9 : validation structurelle, D-M8 : spec avec backend)
# ---------------------------------------------------------------------------


async def test_save_role_contract(session: AsyncSession) -> None:
    backend = await _backend(session)
    with pytest.raises(cs.ConfigError, match="rôle inconnu"):
        await cs.save_role(session, "nope", backend_id=backend.id, model="m/x")
    with pytest.raises(cs.ConfigError, match="max_token"):
        await cs.save_role(session, "judge", backend_id=backend.id, model="m/x", max_token=0)
    with pytest.raises(cs.ConfigError, match="output_mode"):
        await cs.save_role(
            session, "judge", backend_id=backend.id, model="m/x", output_mode="yaml"
        )
    with pytest.raises(cs.NotFoundError, match="backend inconnu"):
        await cs.save_role(session, "judge", backend_id="bk_000000000000", model="m/x")


async def test_effort_ladder_contract(session: AsyncSession) -> None:
    backend = await _backend(session)
    await cs.upsert_model(
        session,
        backend.id,
        model_name="m/effort",
        reasoning_options={"type": "effort", "values": ["low", "medium", "high", "xhigh"]},
    )
    with pytest.raises(cs.ConfigError, match="au moins 2 paliers"):
        await cs.save_role(
            session, "translator", backend_id=backend.id, model="m/effort", effort_ladder=["low"]
        )
    with pytest.raises(cs.ConfigError, match="hors options publiées"):
        await cs.save_role(
            session,
            "translator",
            backend_id=backend.id,
            model="m/effort",
            effort_ladder=["low", "mid"],
        )
    with pytest.raises(cs.ConfigError, match="strictement croissant"):
        await cs.save_role(
            session,
            "translator",
            backend_id=backend.id,
            model="m/effort",
            effort_ladder=["high", "low"],
        )
    row = await cs.save_role(
        session,
        "translator",
        backend_id=backend.id,
        model="m/effort",
        effort_ladder=["low", "medium", "high"],
    )
    assert row.effort_ladder == ["low", "medium", "high"]


async def test_effort_ladder_refused_on_non_effort_profiles(session: AsyncSession) -> None:
    backend = await _backend(session)
    await cs.upsert_model(
        session, backend.id, model_name="m/toggle", reasoning_options={"type": "toggle"}
    )
    with pytest.raises(cs.ConfigError, match="pas d'escalade"):
        await cs.save_role(
            session,
            "translator",
            backend_id=backend.id,
            model="m/toggle",
            effort_ladder=["low", "high"],
        )


async def test_spec_carries_backend_id(session: AsyncSession) -> None:
    """D-M8 : le `spec` porte l'id stable du backend, jamais le nom affiché."""
    backend = await cs.create_backend(
        session, name="affiché", provider="p", base_url="u", api_key="sk-1234567890ab"
    )
    await cs.upsert_model(
        session,
        backend.id,
        model_name="m/t",
        reasoning_options={"type": "effort", "values": ["low", "high"]},
    )
    await cs.save_role(
        session,
        "translator",
        backend_id=backend.id,
        model="m/t",
        max_token=4096,
        thinking=True,
        reasoning_effort="high",
    )
    config = await cs.load_models_config(session)
    cfg = config.get("translator")
    assert cfg.backend_id == backend.id
    assert cfg.spec == f"{backend.id}:m/t|thinking:on|effort:high|max_token:4096|temp:0.2"
    assert "affiché" not in cfg.spec
    # Renommer le backend (D-M19) : le `spec` ne bouge pas.
    await cs.update_backend(session, backend.id, name="autre")
    assert (await cs.load_models_config(session)).get("translator").spec == cfg.spec


async def test_spec_with_reasoning_budget(session: AsyncSession) -> None:
    backend = await _backend(session)
    await cs.upsert_model(
        session,
        backend.id,
        model_name="m/b",
        reasoning_options={"type": "budget_tokens", "min": 1024, "max": 16384},
    )
    await cs.save_role(
        session,
        "analyst",
        backend_id=backend.id,
        model="m/b",
        thinking=True,
        reasoning_budget=8192,
    )
    cfg = (await cs.load_models_config(session)).get("analyst")
    assert cfg.spec == f"{backend.id}:m/b|thinking:on|budget:8192"


async def test_reasoning_comes_from_role_not_model(session: AsyncSession) -> None:
    """Decision operateur : deux roles partageant le modele pensent differemment.

    Les colonnes legacy du modele ne sont plus lues, meme si elles portent une
    valeur : seule la ligne de role decide.
    """
    backend = await _backend(session)
    model = await cs.upsert_model(
        session,
        backend.id,
        model_name="m/shared",
        reasoning_options={"type": "effort", "values": ["low", "high"]},
    )
    # Valeurs legacy simulees (comme une base migree avant edition des roles).
    model.thinking = True
    model.reasoning_effort = "low"
    await session.flush()
    await cs.save_role(
        session,
        "translator",
        backend_id=backend.id,
        model="m/shared",
        thinking=False,
    )
    await cs.save_role(
        session,
        "judge",
        backend_id=backend.id,
        model="m/shared",
        thinking=True,
        reasoning_effort="high",
    )
    config = await cs.load_models_config(session)
    assert config.get("translator").thinking is False
    assert config.get("translator").reasoning_effort is None
    assert config.get("judge").thinking is True
    assert config.get("judge").reasoning_effort == "high"
    assert "thinking:off" in config.get("translator").spec
    assert "effort:low" not in config.get("translator").spec


async def test_role_temperature_default_override_and_clear(session: AsyncSession) -> None:
    """F-9/T11 : température par rôle — défaut, override explicite, retrait, bornes."""
    backend = await _backend(session)
    await cs.upsert_model(session, backend.id, model_name="m/t")
    await cs.save_role(session, "translator", backend_id=backend.id, model="m/t")
    cfg = (await cs.load_models_config(session)).get("translator")
    assert cfg.temperature == 0.2, "défaut du rôle traducteur"
    assert cfg.spec.endswith("|temp:0.2")

    await cs.save_role(
        session, "translator", backend_id=backend.id, model="m/t", temperature=0.7
    )
    cfg = (await cs.load_models_config(session)).get("translator")
    assert cfg.temperature == 0.7
    assert cfg.spec.endswith("|temp:0.7")

    # Retrait : le défaut du rôle reprend (jamais une valeur inventée persistée).
    await cs.save_role(session, "translator", backend_id=backend.id, model="m/t")
    assert (await cs.load_models_config(session)).get("translator").temperature == 0.2

    await cs.save_role(session, "judge", backend_id=backend.id, model="m/t")
    judge = (await cs.load_models_config(session)).get("judge")
    assert judge.temperature is None and "temp:" not in judge.spec

    for bad in (-0.1, 2.5, True):
        with pytest.raises(cs.ConfigError, match="temperature"):
            await cs.save_role(
                session, "judge", backend_id=backend.id, model="m/t", temperature=bad
            )


async def test_role_impact_projects_temperature(session: AsyncSession) -> None:
    """F-9 : l'aperçu d'impact projette la température comme `save_role`."""
    backend = await _backend(session)
    await cs.upsert_model(session, backend.id, model_name="m/t")
    await cs.save_role(session, "translator", backend_id=backend.id, model="m/t")

    impact = await cs.role_impact(session, "translator", temperature=0.9)
    assert impact["changed"] is True
    assert impact["new_spec"].endswith("|temp:0.9")

    unchanged = await cs.role_impact(session, "translator", temperature=0.2)
    assert unchanged["changed"] is False, "0,2 est déjà le défaut du rôle"
    assert await cs.role_impact(session, "translator", clear_temperature=True) == unchanged

    with pytest.raises(cs.ConfigError, match="exclusifs"):
        await cs.role_impact(
            session, "translator", temperature=0.5, clear_temperature=True
        )


async def test_role_impact_projects_reasoning(session: AsyncSession) -> None:
    """L'aperçu d'impact projette thinking/effort/budget comme `save_role`."""
    backend = await _backend(session)
    await cs.upsert_model(
        session,
        backend.id,
        model_name="m/effort",
        reasoning_options={"type": "effort", "values": ["low", "high"]},
    )
    await cs.save_role(session, "judge", backend_id=backend.id, model="m/effort")

    impact = await cs.role_impact(
        session, "judge", thinking=True, reasoning_effort="high"
    )
    assert impact["changed"] is True
    assert "thinking:on" in impact["new_spec"] and "effort:high" in impact["new_spec"]

    unchanged = await cs.role_impact(session, "judge")
    assert unchanged["changed"] is False
    assert await cs.role_impact(session, "judge", clear_thinking=True) == unchanged

    with pytest.raises(cs.ConfigError, match="exclusifs"):
        await cs.role_impact(session, "judge", thinking=False, clear_thinking=True)
    with pytest.raises(cs.ConfigError, match="hors options publiées"):
        await cs.role_impact(session, "judge", reasoning_effort="ultra")


async def test_ladder_filtered_on_published_values(session: AsyncSession) -> None:
    """D-M20 : échelle filtrée sur les paliers publiés ; toggle/budget sans escalade."""
    backend = await _backend(session)
    await cs.upsert_model(
        session,
        backend.id,
        model_name="m/1",
        reasoning_options={"type": "effort", "values": ["low", "high", "xhigh"]},
    )
    await cs.save_role(
        session,
        "translator",
        backend_id=backend.id,
        model="m/1",
        effort_ladder=["low", "xhigh"],
    )
    config = await cs.load_models_config(session)
    assert config.get("translator").effort_ladder == ("low", "xhigh")
    await cs.upsert_model(
        session, backend.id, model_name="m/2", reasoning_options={"type": "toggle"}
    )
    await cs.save_role(session, "judge", backend_id=backend.id, model="m/2")
    assert (await cs.load_models_config(session)).get("judge").effort_ladder == ()
    # Sans profil publié, le défaut est conservé.
    await cs.upsert_model(session, backend.id, model_name="m/3")
    await cs.save_role(session, "reviewer", backend_id=backend.id, model="m/3")
    assert (await cs.load_models_config(session)).get("reviewer").effort_ladder == (
        DEFAULT_EFFORT_LADDER
    )


async def test_effective_models_dev_override(session: AsyncSession) -> None:
    """D-M13 : `dev_override_model` force un seul modèle pour tous les rôles."""
    backend = await _backend(session)
    await cs.upsert_model(session, backend.id, model_name="m/t")
    await cs.save_role(session, "translator", backend_id=backend.id, model="m/t")
    await cs.set_setting(session, "dev_override_model", "m/dev")
    config = await cs.effective_models(session)
    assert config.get("translator").model == "m/dev"
    assert config.get("translator").spec.startswith(f"{backend.id}:m/dev")
    assert (await cs.load_models_config(session)).get("translator").model == "m/t"


# ---------------------------------------------------------------------------
# Journal de versions (D-M4/D-M12) et instantané sans secret (D-M11)
# ---------------------------------------------------------------------------


async def test_version_bump_and_snapshot_without_secret(session: AsyncSession) -> None:
    backend = await cs.create_backend(
        session, name="b", provider="p", base_url="u", api_key="sk-1234567890ab"
    )
    await cs.save_role(session, "translator", backend_id=backend.id, model="m/t")
    await cs.set_setting(session, "budget_usd", 42.0, user_id=3)
    assert await cs.current_config_version(session) == 3
    snapshot = await cs.config_snapshot(session)
    assert "sk-1234567890ab" not in str(snapshot)
    assert snapshot["backends"][0]["key_set"] is True
    assert snapshot["settings"]["budget_usd"] == 42.0
    assert snapshot["roles"]["translator"]["spec"].endswith("m/t|temp:0.2")
    assert snapshot["roles"]["translator"]["temperature"] == 0.2
    versions = await cs.list_config_versions(session)
    assert [v.version for v in versions] == [3, 2, 1]
    assert versions[0].changed_by == 3
    assert versions[0].reason == "setting:budget_usd"


async def test_config_version_is_applicative(session: AsyncSession) -> None:
    """D-M4 : compteur applicatif — jamais dérivé du chiffrement."""
    assert await cs.current_config_version(session) == 0
    await cs.set_setting(session, "arc_concurrency", 4)
    await cs.set_setting(session, "arc_concurrency", 5)
    assert await cs.current_config_version(session) == 2


async def test_setting_change_without_value_change_still_journals(
    session: AsyncSession,
) -> None:
    await cs.set_setting(session, "log_level", "DEBUG")
    row = await session.get(AppSetting, "log_level")
    assert row is not None and row.value == "DEBUG"


async def test_effective_settings_base_primes_over_env(session: AsyncSession) -> None:
    """D-M23 : la base prime sur `.env` — valeur absente = valeur de base."""
    from factory.config import Settings

    base = Settings(_env_file=None, budget_usd=42.0, llm_timeout=11.0)
    unchanged = await cs.effective_settings(session, base)
    assert unchanged.budget_usd == 42.0, "sans ligne en base, la valeur de base reste"

    await cs.set_setting(session, "budget_usd", 7.5)
    await cs.set_setting(session, "llm_timeout_s", 33.0)
    await cs.set_setting(session, "artifacts_dir", "out/art")
    effective = await cs.effective_settings(session, base)
    assert effective.budget_usd == 7.5
    assert effective.llm_timeout == 33.0
    assert effective.artifacts_dir.as_posix() == "out/art"


async def test_upsert_model_preserves_provenance_on_partial_update(session: AsyncSession) -> None:
    """Contrat §0.2 : champ absent = valeur conservée, y compris provenance (invariant 9)."""
    from datetime import UTC, datetime

    backend = await _backend(session)
    row = await cs.upsert_model(
        session,
        backend.id,
        model_name="m/1",
        source="provider",
        context_window=200000,
        supports_structured_output=True,
        reasoning_options={"type": "toggle"},
        raw={"id": "m/1"},
        fetched_at=datetime.now(UTC),
    )
    raw_before, fetched_before = row.raw, row.fetched_at
    row = await cs.upsert_model(session, backend.id, model_name="m/1", active=False)
    assert row.source == "provider"
    assert row.context_window == 200000
    assert row.supports_structured_output is True
    assert row.reasoning_options == {"type": "toggle"}
    assert row.raw == raw_before and row.fetched_at == fetched_before
    assert row.active is False
    # `None` explicite efface, contrairement au champ absent.
    row = await cs.upsert_model(session, backend.id, model_name="m/1", reasoning_options=None)
    assert row.reasoning_options is None
    assert row.raw == raw_before, "la provenance reste, même après effacement d'un réglage"


async def test_model_active_marks_instance_membership(session: AsyncSession) -> None:
    """`active` distingue le modèle ajouté à l'instance du candidat de catalogue :
    seul un modèle actif alimente le sélecteur de la page Rôles."""
    backend = await _backend(session)
    row = await cs.upsert_model(session, backend.id, model_name="m/added")
    assert row.active is True, "un ajout via l'API rejoint l'instance"
    await cs.upsert_model(session, backend.id, model_name="m/candidate", active=False)
    assert {m.model_name for m in await cs.list_models(session, active=True)} == {"m/added"}
    assert {m.model_name for m in await cs.list_models(session, active=False)} == {"m/candidate"}
    assert len(await cs.list_models(session)) == 2
    # Retiré de l'instance sans effacer la ligne (métadonnées conservées).
    row = await cs.upsert_model(session, backend.id, model_name="m/added", active=False)
    assert row.active is False


async def test_effort_ladder_ordering_shared_with_yaml(session: AsyncSession) -> None:
    """Règle d'ordre unique (D-M21) : accepté ici = valide pour l'escalade et le ré-import."""
    backend = await _backend(session)
    await cs.upsert_model(session, backend.id, model_name="m/free")
    with pytest.raises(cs.ConfigError, match="strictement croissant"):
        await cs.save_role(
            session,
            "translator",
            backend_id=backend.id,
            model="m/free",
            effort_ladder=["high", "low"],
        )


async def test_dev_override_env_fallback_preserves_reasoning(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-M13 : repli `OPENAI_MODEL` (pré-import) ; réglages de raisonnement conservés."""
    backend = await _backend(session)
    await cs.upsert_model(
        session,
        backend.id,
        model_name="m/t",
        reasoning_options={"type": "effort", "values": ["low", "xhigh"]},
        context_window=128_000,
    )
    await cs.save_role(
        session,
        "translator",
        backend_id=backend.id,
        model="m/t",
        max_token=2000,
        thinking=True,
        reasoning_effort="xhigh",
    )
    monkeypatch.setenv("OPENAI_MODEL", "m/dev")
    config = await cs.effective_models(session)
    t = config.get("translator")
    assert t.model == "m/dev"
    assert t.thinking is True and t.reasoning_effort == "xhigh" and t.max_token == 2000
    assert config.dev_override is True
    assert config.window_limits["translator"].context_window is None, (
        "les limites du modèle remplacé ne fuient pas sur la surcharge"
    )
    assert (await cs.load_models_config(session)).get("translator").model == "m/t", (
        "la surcharge ne bouge pas la config stockée"
    )


async def test_resolve_model_window_limits_prefers_stored_model_metadata(
    session: AsyncSession,
) -> None:
    backend = await _backend(session)
    await cs.upsert_model(
        session,
        backend.id,
        model_name="m/limits",
        context_window=64_000,
        raw={"models_dev": {"limit": {"context": 128_000, "output": 12_000}}},
    )
    role = RoleConfig(model="m/limits", backend_id=backend.id)
    limits = await cs.resolve_model_window_limits(session, role)
    assert limits.context_window == 64_000, "la valeur éditable en base prime"
    assert limits.max_output_tokens == 12_000, "le plafond publié reste dans la carte brute"
    await cs.save_role(session, "judge", backend_id=backend.id, model="m/limits")
    config = await cs.load_models_config(session)
    assert config.window_limits["judge"] == limits, "les limites sont épinglées avec les rôles"
    snapshot = await cs.config_snapshot(session)
    assert snapshot["roles"]["judge"]["window_limits"] == limits.to_dict()


async def test_resolve_model_window_limits_uses_sdk_card_without_db_row(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "factory.llm.catalog.model_card",
        lambda name: {
            "context_window": 100_000,
            "max_output_tokens": 8192,
            "default_reasoning_effort": "low",
        },
    )
    limits = await cs.resolve_model_window_limits(session, RoleConfig(model="m/sdk"))
    assert limits == cs.ModelWindowLimits(
        context_window=100_000,
        max_output_tokens=8192,
        default_reasoning_effort="low",
    )

# ---------------------------------------------------------------------------
# Raisonnement effectif (resolveur) dans le `spec` et l'apercu d'impact
# ---------------------------------------------------------------------------


async def test_effective_reasoning_budget_default_enters_spec(
    session: AsyncSession,
) -> None:
    """Profil `budget_tokens` sans borne : le defaut 20 % est dans le `spec`."""
    backend = await _backend(session)
    await cs.upsert_model(
        session,
        backend.id,
        model_name="m/b",
        reasoning_options={"type": "budget_tokens", "min": 1024, "max": 16384},
    )
    await cs.save_role(
        session, "judge", backend_id=backend.id, model="m/b", max_token=10_000
    )
    cfg = (await cs.load_models_config(session)).get("judge")
    assert cfg.reasoning_budget == 2_000
    assert cfg.spec == f"{backend.id}:m/b|thinking:on|budget:2000|max_token:10000"


async def test_effective_reasoning_effort_default_enters_spec(
    session: AsyncSession,
) -> None:
    """Profil `effort` sans borne : le plus bas palier publie est dans le `spec`."""
    backend = await _backend(session)
    await cs.upsert_model(
        session,
        backend.id,
        model_name="m/e",
        reasoning_options={"type": "effort", "values": ["low", "high"]},
    )
    await cs.save_role(session, "judge", backend_id=backend.id, model="m/e")
    cfg = (await cs.load_models_config(session)).get("judge")
    assert cfg.reasoning_effort == "low"
    assert cfg.spec == f"{backend.id}:m/e|thinking:on|effort:low"


async def test_explicit_reasoning_values_are_not_defaulted(
    session: AsyncSession,
) -> None:
    backend = await _backend(session)
    await cs.upsert_model(
        session,
        backend.id,
        model_name="m/b",
        reasoning_options={"type": "budget_tokens", "min": 1024, "max": 16384},
    )
    await cs.save_role(
        session,
        "judge",
        backend_id=backend.id,
        model="m/b",
        reasoning_budget=8_192,
    )
    cfg = (await cs.load_models_config(session)).get("judge")
    assert cfg.reasoning_budget == 8_192
    assert "budget:8192" in cfg.spec


async def test_role_impact_projects_effective_reasoning(
    session: AsyncSession,
) -> None:
    """L'apercu affiche le meme raisonnement effectif que la config active."""
    backend = await _backend(session)
    await cs.upsert_model(
        session,
        backend.id,
        model_name="m/b",
        reasoning_options={"type": "budget_tokens", "min": 1024, "max": 16384},
    )
    await cs.save_role(
        session, "judge", backend_id=backend.id, model="m/b", max_token=10_000
    )
    unchanged = await cs.role_impact(session, "judge")
    assert unchanged["changed"] is False
    assert "budget:2000" in unchanged["new_spec"]

    bigger = await cs.role_impact(session, "judge", max_token=20_000)
    assert bigger["changed"] is True
    assert "budget:4000" in bigger["new_spec"]


async def test_dev_override_recomputes_effective_reasoning(
    session: AsyncSession,
) -> None:
    """La surcharge dev recalcule le defaut contre les limites du modele dev."""
    backend = await _backend(session)
    await cs.upsert_model(
        session,
        backend.id,
        model_name="m/orig",
        reasoning_options={"type": "budget_tokens", "min": 1024, "max": 16384},
    )
    await cs.save_role(
        session, "judge", backend_id=backend.id, model="m/orig", max_token=10_000
    )
    # Modele de surcharge : plafond de sortie publie plus petit, minimum bas.
    await cs.upsert_model(
        session,
        backend.id,
        model_name="m/dev",
        reasoning_options={"type": "budget_tokens", "min": 256, "max": 16384},
        raw={"models_dev": {"limit": {"context": 128_000, "output": 3_000}}},
    )
    await cs.set_setting(session, "dev_override_model", "m/dev")
    cfg = (await cs.effective_models(session)).get("judge")
    assert cfg.model == "m/dev"
    # Plafond effectif = min(3000 publie, 10000 du role) = 3000 -> 600.
    assert cfg.reasoning_budget == 600
    assert "budget:600" in cfg.spec
    # La config stockee reste resolue contre le modele d'origine.
    stored = (await cs.load_models_config(session)).get("judge")
    assert stored.model == "m/orig"
    assert stored.reasoning_budget == 2_000


async def test_dev_override_drops_defaults_from_original_model(
    session: AsyncSession,
) -> None:
    """Aucun defaut derive de l'ancien modele ne fuit sur la surcharge."""
    backend = await _backend(session)
    await cs.upsert_model(
        session,
        backend.id,
        model_name="m/orig",
        reasoning_options={"type": "budget_tokens", "min": 256, "max": 16384},
    )
    await cs.save_role(
        session, "judge", backend_id=backend.id, model="m/orig", max_token=10_000
    )
    base = (await cs.load_models_config(session)).get("judge")
    assert base.reasoning_budget == 2_000, "le modele d'origine resout un defaut"

    # Modele de surcharge sans profil publie : aucun defaut ne doit le suivre.
    await cs.upsert_model(session, backend.id, model_name="m/plain", reasoning_options=None)
    await cs.set_setting(session, "dev_override_model", "m/plain")
    cfg = (await cs.effective_models(session)).get("judge")
    assert cfg.model == "m/plain"
    assert cfg.reasoning_budget is None
    assert "budget:" not in cfg.spec
