"""Tests du chargement des rôles LLM (models.yaml) et de la gestion du raisonnement."""

import pytest

from factory.llm.roles import (
    DEFAULT_EFFORT_LADDER,
    REASONING_EFFORTS,
    ModelsConfig,
    RoleConfig,
    RoleConfigError,
    escalate_effort,
    family_conflict,
    family_conflicts,
    load_models,
)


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


def test_load_reasoning_fields(tmp_path) -> None:
    p = tmp_path / "models.yaml"
    p.write_text(
        "roles:\n"
        "  translator:\n"
        "    model: unsloth/qwen3.8-27b\n"
        "    thinking: true\n"
        "    reasoning_effort: mid\n"
        "  extractor:\n"
        "    model: unsloth/qwen3.8-27b\n"
        "    thinking: false\n"
        "  council:\n"
        "    model: unsloth/qwen3.8-27b\n",
        encoding="utf-8",
    )
    cfg = load_models(p)
    assert cfg.get("translator").thinking is True
    assert cfg.get("translator").reasoning_effort == "mid"
    assert cfg.get("extractor").thinking is False
    assert cfg.get("extractor").reasoning_effort is None
    assert cfg.get("council").thinking is None
    assert cfg.get("council").reasoning_effort is None


def test_effort_implies_thinking(tmp_path) -> None:
    """`reasoning_effort` posé sans `thinking` active la pensée (aucune contradiction)."""
    p = tmp_path / "models.yaml"
    p.write_text(
        "roles:\n"
        "  translator:\n"
        "    model: m/x\n"
        "    reasoning_effort: xhigh\n",
        encoding="utf-8",
    )
    rc = load_models(p).get("translator")
    assert rc.thinking is None
    assert rc.spec == "m/x|thinking:on|effort:xhigh"


def test_invalid_effort_rejected(tmp_path) -> None:
    p = tmp_path / "models.yaml"
    p.write_text(
        "roles:\n"
        "  translator:\n"
        "    model: m/x\n"
        "    thinking: true\n"
        "    reasoning_effort: extreme\n",
        encoding="utf-8",
    )
    with pytest.raises(RoleConfigError, match="reasoning_effort"):
        load_models(p)


def test_old_level_key_rejected(tmp_path) -> None:
    """L'ancienne clé `level` est refusée explicitement (renommée, pas ignorée)."""
    p = tmp_path / "models.yaml"
    p.write_text(
        "roles:\n"
        "  translator:\n"
        "    model: m/x\n"
        "    thinking: true\n"
        "    level: mid\n",
        encoding="utf-8",
    )
    with pytest.raises(RoleConfigError, match="renommée"):
        load_models(p)


def test_thinking_false_with_effort_rejected(tmp_path) -> None:
    p = tmp_path / "models.yaml"
    p.write_text(
        "roles:\n"
        "  translator:\n"
        "    model: m/x\n"
        "    thinking: false\n"
        "    reasoning_effort: low\n",
        encoding="utf-8",
    )
    with pytest.raises(RoleConfigError, match="thinking"):
        load_models(p)


def test_thinking_must_be_bool(tmp_path) -> None:
    p = tmp_path / "models.yaml"
    p.write_text(
        "roles:\n"
        "  translator:\n"
        "    model: m/x\n"
        "    thinking: peut-etre\n",
        encoding="utf-8",
    )
    with pytest.raises(RoleConfigError, match="booléen"):
        load_models(p)


def test_max_token_loaded_or_omitted(tmp_path) -> None:
    """`max_token` : chargé quand posé, aucun plafond dans les requêtes sinon."""
    p = tmp_path / "models.yaml"
    p.write_text(
        "roles:\n"
        "  translator:\n"
        "    model: m/t\n"
        "    max_token: 4096\n"
        "  judge:\n"
        "    model: m/j\n",
        encoding="utf-8",
    )
    cfg = load_models(p)
    assert cfg.get("translator").max_token == 4096
    assert cfg.get("judge").max_token is None
    # Un rôle `max_token` seul n'envoie aucun levier de raisonnement : le spec
    # ne doit pas en inventer un.
    assert cfg.get("translator").spec == "m/t|max_token:4096"
    assert cfg.get("judge").spec == "m/j"


@pytest.mark.parametrize("bad", ["0", "-5", "beaucoup", "true", "40.5"])
def test_max_token_validation(tmp_path, bad: str) -> None:
    """`max_token` doit être un entier > 0 (bool exclu : sous-type d'int)."""
    p = tmp_path / "models.yaml"
    p.write_text(
        "roles:\n"
        "  translator:\n"
        "    model: m/t\n"
        f"    max_token: {bad}\n",
        encoding="utf-8",
    )
    with pytest.raises(RoleConfigError, match="max_token"):
        load_models(p)


def test_spec_embeds_reasoning() -> None:
    """Invariant 6 : l'identifiant effectif (clés d'idempotence, provenance)
    change avec les réglages de raisonnement — sans réglage il vaut `model`."""
    assert RoleConfig(model="m/x").spec == "m/x"
    assert RoleConfig(model="m/x", thinking=False).spec == "m/x|thinking:off"
    assert RoleConfig(model="m/x", thinking=True).spec == "m/x|thinking:on"
    eff = RoleConfig(model="m/x", thinking=True, reasoning_effort="high")
    assert eff.spec == "m/x|thinking:on|effort:high"
    specs = {
        RoleConfig(model="m/x", thinking=True, reasoning_effort=e).spec for e in REASONING_EFFORTS
    }
    assert len(specs) == len(REASONING_EFFORTS)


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


def test_escalate_effort_scale() -> None:
    """C2.2 : échelle d'escalade None/low/mid → high, high → xhigh, xhigh inchangé."""
    for current in (None, "low", "mid"):
        cfg = RoleConfig(model="m/x", thinking=True, reasoning_effort=current)
        escalated, effort = escalate_effort(cfg)
        assert effort == "high"
        assert escalated.reasoning_effort == "high"
        assert escalated.model == "m/x" and escalated.max_token == cfg.max_token
    escalated, effort = escalate_effort(RoleConfig(model="m/x", reasoning_effort="high"))
    assert effort == "xhigh"
    assert escalated.spec == "m/x|thinking:on|effort:xhigh"
    at_top = RoleConfig(model="m/x", thinking=True, reasoning_effort="xhigh")
    assert escalate_effort(at_top) == (at_top, None), "xhigh est le plafond"


def test_escalate_effort_changes_spec() -> None:
    """Invariant 6 : le spec escaladé diffère de la passe basse → clé différente."""
    base = RoleConfig(model="m/x")
    escalated, effort = escalate_effort(base)
    assert effort == "high"
    assert escalated.spec != base.spec
    assert escalated.spec == "m/x|thinking:on|effort:high"


def test_escalate_effort_respects_thinking_kill_switch() -> None:
    """`thinking: false` explicite : kill-switch opérateur, jamais outrepassé."""
    off = RoleConfig(model="m/x", thinking=False)
    assert escalate_effort(off) == (off, None)
    assert escalate_effort(off)[0].spec == "m/x|thinking:off"


def test_effort_ladder_default_and_loaded(tmp_path) -> None:
    """`effort_ladder` : défaut `[low, mid, high, xhigh]`, chargé depuis models.yaml."""
    p = tmp_path / "models.yaml"
    p.write_text(
        "roles:\n"
        "  translator:\n"
        "    model: m/t\n"
        "  judge:\n"
        "    model: unsloth/qwen3.8-27b\n"
        "    thinking: true\n"
        "    reasoning_effort: mid\n"
        "    effort_ladder: [low, mid, xhigh]\n",
        encoding="utf-8",
    )
    cfg = load_models(p)
    assert cfg.get("translator").effort_ladder == DEFAULT_EFFORT_LADDER
    assert cfg.get("judge").effort_ladder == ("low", "mid", "xhigh")


@pytest.mark.parametrize(
    "ladder",
    ["high", "[high]", "[low]", "[low, low]", "[xhigh, low]", "[low, extreme]", "[low, 3]"],
    ids=["scalar", "too-short", "one-item", "duplicate", "descending", "bad-effort", "not-str"],
)
def test_effort_ladder_validation(tmp_path, ladder: str) -> None:
    """`effort_ladder` : liste d'au moins 2 paliers de REASONING_EFFORTS,
    strictement croissante (sinon l'escalade deviendrait incohérente)."""
    p = tmp_path / "models.yaml"
    p.write_text(
        "roles:\n  translator:\n    model: m/t\n" f"    effort_ladder: {ladder}\n",
        encoding="utf-8",
    )
    with pytest.raises(RoleConfigError, match="effort_ladder"):
        load_models(p)


def test_escalate_effort_qwen_ladder_skips_high() -> None:
    """Ladder Qwen3 `[low, mid, xhigh]` : « high » (parfois refusé par les chat
    templates) n'est jamais ciblé — chaîne low → mid → xhigh."""
    ladder = ("low", "mid", "xhigh")
    expectations: dict[str | None, str | None] = {
        None: "mid",
        "low": "mid",
        "mid": "xhigh",
        "high": "xhigh",
        "xhigh": None,
    }
    for current, target in expectations.items():
        cfg = RoleConfig(model="m/x", thinking=True, reasoning_effort=current, effort_ladder=ladder)
        escalated, effort = escalate_effort(cfg)
        assert effort == target, f"effort {current!r} → {effort!r}"
        assert effort != "high", "« high » est exclu du ladder Qwen"
        if target is None:
            assert escalated == cfg, "au sommet : config inchangée"
        else:
            assert escalated.reasoning_effort == target


def test_effort_ladder_default_ladder_targets_high() -> None:
    """Ladder par défaut : fenêtre difficile → `high`, puis `xhigh` (échelle
    historique préservée)."""
    expectations: dict[str | None, str | None] = {
        None: "high",
        "low": "high",
        "mid": "high",
        "high": "xhigh",
        "xhigh": None,
    }
    for current, target in expectations.items():
        cfg = RoleConfig(model="m/x", thinking=True, reasoning_effort=current)
        assert escalate_effort(cfg)[1] == target, f"effort {current!r} → {target!r}"


def test_output_mode_loaded_or_default(tmp_path) -> None:
    """`output_mode` : chargé depuis models.yaml, défaut `tool_call` (historique)."""
    path = tmp_path / "models.yaml"
    path.write_text(
        """
version: 1
roles:
  judge:
    model: m/j
    output_mode: json_schema
  translator:
    model: m/t
""",
        encoding="utf-8",
    )
    cfg = load_models(path)
    assert cfg.get("judge").output_mode == "json_schema"
    assert cfg.get("translator").output_mode == "tool_call"


@pytest.mark.parametrize("mode", ["tool_call", "json_schema", "auto"])
def test_output_mode_validated(tmp_path, mode: str) -> None:
    path = tmp_path / "models.yaml"
    path.write_text(
        f"""
version: 1
roles:
  judge:
    model: m/j
    output_mode: {mode}
""",
        encoding="utf-8",
    )
    assert load_models(path).get("judge").output_mode == mode


def test_invalid_output_mode_rejected(tmp_path) -> None:
    path = tmp_path / "models.yaml"
    path.write_text(
        """
version: 1
roles:
  judge:
    model: m/j
    output_mode: jsonobject
""",
        encoding="utf-8",
    )
    with pytest.raises(RoleConfigError, match="output_mode"):
        load_models(path)


def test_output_mode_in_spec() -> None:
    """Invariant 6 : changer le transport de sortie change le spec -> clé différente."""
    assert RoleConfig(model="m/x").spec == "m/x"
    assert RoleConfig(model="m/x", output_mode="tool_call").spec == "m/x"
    assert RoleConfig(model="m/x", output_mode="json_schema").spec == "m/x|output:json_schema"
    assert RoleConfig(model="m/x", output_mode="auto").spec == "m/x|output:auto"


def test_effort_ladder_not_in_spec() -> None:
    """Le ladder ne change pas la requête : absent du spec (invariant 6)."""
    plain = RoleConfig(model="m/x", thinking=True, reasoning_effort="mid")
    qwen = RoleConfig(
        model="m/x", thinking=True, reasoning_effort="mid", effort_ladder=("low", "mid", "xhigh")
    )
    assert plain.spec == qwen.spec == "m/x|thinking:on|effort:mid"


def test_family_conflict_covers_provider_prefix(tmp_path) -> None:
    # « qwen3.6-35b-a3b » et « unsloth/qwen3.8-27b » sont la même famille :
    # un simple split sur « / » ne les départageait pas (invariant 5).
    p = tmp_path / "models.yaml"
    p.write_text(
        "roles:\n"
        "  translator:\n"
        "    model: qwen3.6-35b-a3b\n"
        "  judge:\n"
        "    model: unsloth/qwen3.8-27b\n",
        encoding="utf-8",
    )
    cfg = load_models(p)
    conflict = family_conflict(cfg)
    assert conflict is not None
    assert "famille" in conflict


def test_family_conflict_covers_derived_family(tmp_path) -> None:
    """Un dérivé Gemma (`translategemma`) et Gemma sont la même famille.

    Sans normalisation, le garde-fou verrait deux familles distinctes et
    laisserait passer un écrivain Gemma avec un juge Gemma (invariant 5).
    """
    p = tmp_path / "models.yaml"
    p.write_text(
        "roles:\n"
        "  translator:\n"
        "    model: gemma-4-26b-a4b-it\n"
        "  judge:\n"
        "    model: translategemma-4b-it.Q4_K_M\n",
        encoding="utf-8",
    )
    cfg = load_models(p)
    conflict = family_conflict(cfg)
    assert conflict is not None, "translategemma et gemma sont la même famille"
    assert "famille" in conflict


def test_family_conflict_distinct_families(tmp_path) -> None:
    """Écrivain et juge de familles distinctes : aucun avertissement."""
    p = tmp_path / "models.yaml"
    p.write_text(
        "roles:\n"
        "  translator:\n"
        "    model: NVIDIA-Nemotron-3.5-Lightning-30B-A3B-UD-Q4_K_XL\n"
        "  judge:\n"
        "    model: translategemma-4b-it.Q4_K_M\n",
        encoding="utf-8",
    )
    cfg = load_models(p)
    assert family_conflict(cfg) is None


def test_family_conflict_covers_any_derived_family(tmp_path) -> None:
    """La règle de famille est générale, pas une table de dérivés connus.

    `chatglm` est un dérivé `glm` : le garde-fou doit le voir sans qu'une
    table de correspondance soit maintenue à la main.
    """
    p = tmp_path / "models.yaml"
    p.write_text(
        "roles:\n"
        "  translator:\n"
        "    model: zai-org/GLM-4-9B-Chat\n"
        "  judge:\n"
        "    model: THUDM/chatglm3-6b\n",
        encoding="utf-8",
    )
    cfg = load_models(p)
    conflict = family_conflict(cfg)
    assert conflict is not None, "chatglm et glm sont la même famille"


def test_family_conflict_ignores_short_family_prefix(tmp_path) -> None:
    """Pas de faux positif sur les familles d'un ou deux caractères.

    La famille de « o3-mini » est « o » : la règle de suffixe ne doit pas
    confondre « o » avec « code ».
    """
    p = tmp_path / "models.yaml"
    p.write_text(
        "roles:\n"
        "  translator:\n"
        "    model: code-model-v1\n"
        "  judge:\n"
        "    model: o3-mini\n",
        encoding="utf-8",
    )
    cfg = load_models(p)
    assert family_conflict(cfg) is None


def test_prepass_self_review_detected(tmp_path) -> None:
    """Le garde-fou voit l'auto-relecture de la bible (`reviewer` vs `analyst`).

    La relecture de la nomenclature relit les décisions produites par l'analyste :
    même famille = le modèle juge ses propres propositions. Le regroupement O7
    l'assume, mais la limite doit rester visible.
    """
    p = tmp_path / "models.yaml"
    p.write_text(
        "roles:\n"
        "  analyst:\n"
        "    model: NVIDIA-Nemotron-3.5-Lightning-30B-A3B-UD-Q4_K_XL\n"
        "  translator:\n"
        "    model: NVIDIA-Nemotron-3.5-Lightning-30B-A3B-UD-Q4_K_XL\n"
        "  judge:\n"
        "    model: translategemma-4b-it.Q4_K_M\n"
        "  reviewer:\n"
        "    model: NVIDIA-Nemotron-3.5-Lightning-30B-A3B-UD-Q4_K_XL\n",
        encoding="utf-8",
    )
    cfg = load_models(p)
    conflicts = family_conflicts(cfg)
    assert [c.kind for c in conflicts] == ["reviewer-analyst"], conflicts
    assert "relecteur" in conflicts[0].message


def test_prepass_review_distinct_family_no_conflict(tmp_path) -> None:
    """Relecteur d'une autre famille que l'analyste : aucun avertissement."""
    p = tmp_path / "models.yaml"
    p.write_text(
        "roles:\n"
        "  analyst:\n"
        "    model: NVIDIA-Nemotron-3.5-Lightning-30B-A3B-UD-Q4_K_XL\n"
        "  translator:\n"
        "    model: NVIDIA-Nemotron-3.5-Lightning-30B-A3B-UD-Q4_K_XL\n"
        "  judge:\n"
        "    model: translategemma-4b-it.Q4_K_M\n"
        "  reviewer:\n"
        "    model: unsloth/qwen3.8-27b\n",
        encoding="utf-8",
    )
    cfg = load_models(p)
    assert family_conflicts(cfg) == []


def test_invariant5_conflict_comes_first(tmp_path) -> None:
    """L'invariant 5 (juge vs traducteur) passe en tête des conflits."""
    p = tmp_path / "models.yaml"
    p.write_text(
        "roles:\n"
        "  analyst:\n"
        "    model: gemma-4-26b-a4b-it\n"
        "  translator:\n"
        "    model: gemma-4-26b-a4b-it\n"
        "  judge:\n"
        "    model: translategemma-4b-it.Q4_K_M\n"
        "  reviewer:\n"
        "    model: gemma-4-26b-a4b-it\n",
        encoding="utf-8",
    )
    cfg = load_models(p)
    conflicts = family_conflicts(cfg)
    assert [c.kind for c in conflicts] == ["judge-translator", "reviewer-analyst"], conflicts


# ---------------------------------------------------------------------------
# Rôle de seconde chance (`second_chance_translator`) : contraintes validées au
# chargement (config versionnée) — modèle ≠ traducteur, ≠ repli du traducteur,
# famille ≠ juge et ≠ traducteur (invariant 5, décision de conception §6).
# ---------------------------------------------------------------------------

_SECOND_CHANGE_BASE = (
    "roles:\n"
    "  translator:\n"
    "    model: NVIDIA-Nemotron-3.5-Lightning-30B-A3B-UD-Q4_K_XL\n"
    "  judge:\n"
    "    model: lfm2.5-8b-a1b\n"
)


def test_second_chance_valid_third_family_loads(tmp_path) -> None:
    """Famille tiers (qwen ≠ Nemotron écrivain ≠ lfm juge) : chargée sans erreur."""
    p = tmp_path / "models.yaml"
    p.write_text(
        _SECOND_CHANGE_BASE + "  second_chance_translator:\n" "    model: unsloth/qwen3.8-27b\n",
        encoding="utf-8",
    )
    cfg = load_models(p)
    assert cfg.get("second_chance_translator").model == "unsloth/qwen3.8-27b"
    assert family_conflicts(cfg) == []


def test_second_chance_same_model_as_translator_rejected(tmp_path) -> None:
    """`model` = modèle du traducteur → rejeté (ce serait un rejeu, pas une seconde chance)."""
    p = tmp_path / "models.yaml"
    p.write_text(
        _SECOND_CHANGE_BASE
        + "  second_chance_translator:\n"
        "    model: NVIDIA-Nemotron-3.5-Lightning-30B-A3B-UD-Q4_K_XL\n",
        encoding="utf-8",
    )
    with pytest.raises(RoleConfigError, match="second_chance_translator"):
        load_models(p)


def test_second_chance_translator_fallback_rejected(tmp_path) -> None:
    """`model` = repli de disponibilité du traducteur → rejeté (jamais un vote de qualité)."""
    p = tmp_path / "models.yaml"
    p.write_text(
        "roles:\n"
        "  translator:\n"
        "    model: NVIDIA-Nemotron-3.5-Lightning-30B-A3B-UD-Q4_K_XL\n"
        "    fallback: unsloth/qwen3.8-27b\n"
        "  judge:\n"
        "    model: lfm2.5-8b-a1b\n"
        "  second_chance_translator:\n"
        "    model: unsloth/qwen3.8-27b\n",
        encoding="utf-8",
    )
    with pytest.raises(RoleConfigError, match="repli de disponibilité"):
        load_models(p)


def test_second_chance_fallback_as_translator_model_rejected(tmp_path) -> None:
    """`fallback` du rôle = modèle du traducteur → rejeté (le repli retomberait
    sur le traducteur : plus une seconde chance, provenance ambiguë)."""
    p = tmp_path / "models.yaml"
    p.write_text(
        _SECOND_CHANGE_BASE
        + "  second_chance_translator:\n"
        "    model: unsloth/qwen3.8-27b\n"
        "    fallback: NVIDIA-Nemotron-3.5-Lightning-30B-A3B-UD-Q4_K_XL\n",
        encoding="utf-8",
    )
    with pytest.raises(RoleConfigError, match="retombe sur le traducteur"):
        load_models(p)


def test_second_chance_fallback_as_translator_fallback_rejected(tmp_path) -> None:
    """`fallback` du rôle = repli de disponibilité du traducteur → rejeté (jamais
    un vote de qualité, et racines de spec non disjointes pour la provenance)."""
    p = tmp_path / "models.yaml"
    p.write_text(
        "roles:\n"
        "  translator:\n"
        "    model: NVIDIA-Nemotron-3.5-Lightning-30B-A3B-UD-Q4_K_XL\n"
        "    fallback: openai/gpt-5\n"
        "  judge:\n"
        "    model: lfm2.5-8b-a1b\n"
        "  second_chance_translator:\n"
        "    model: unsloth/qwen3.8-27b\n"
        "    fallback: openai/gpt-5\n",
        encoding="utf-8",
    )
    with pytest.raises(RoleConfigError, match="repli de disponibilité"):
        load_models(p)


def test_second_chance_judge_family_rejected(tmp_path) -> None:
    """Famille(`model`) = famille du juge → rejeté (biais d'auto-préférence, invariant 5)."""
    p = tmp_path / "models.yaml"
    p.write_text(
        "roles:\n"
        "  translator:\n"
        "    model: NVIDIA-Nemotron-3.5-Lightning-30B-A3B-UD-Q4_K_XL\n"
        "  judge:\n"
        "    model: lfm2.5-8b-a1b\n"
        "  second_chance_translator:\n"
        "    model: lfm2.5-24b-a2b\n",
        encoding="utf-8",
    )
    with pytest.raises(RoleConfigError, match="famille du juge"):
        load_models(p)


def test_second_chance_translator_family_rejected(tmp_path) -> None:
    """Famille(`model`) = famille du traducteur → rejeté (la seconde chance ne « seconde » rien)."""
    p = tmp_path / "models.yaml"
    p.write_text(
        _SECOND_CHANGE_BASE + "  second_chance_translator:\n" "    model: nvidia-nemotron-y\n",
        encoding="utf-8",
    )
    with pytest.raises(RoleConfigError, match="famille du traducteur"):
        load_models(p)


def test_second_chance_role_absent_no_checks(tmp_path) -> None:
    """Rôle absent : aucune vérification — le mécanisme est un gate, jamais un défaut."""
    p = tmp_path / "models.yaml"
    p.write_text(_SECOND_CHANGE_BASE, encoding="utf-8")
    assert "second_chance_translator" not in load_models(p).roles


def test_second_chance_conflicts_reported_in_memory() -> None:
    """Configs en mémoire (dev/test) : les mêmes contraintes sont **rapportées**
    par `family_conflicts` (régime avertissement — la surcharge `.env` peut
    regrouper tous les rôles sur un seul modèle sans être bloquée)."""
    cfg = ModelsConfig(
        version=1,
        roles={
            "translator": RoleConfig(model="a/writer", fallback="b/backup"),
            "judge": RoleConfig(model="c/judge"),
            "second_chance_translator": RoleConfig(model="a/writer"),
        },
    )
    kinds = [c.kind for c in family_conflicts(cfg)]
    assert "second-change-translator" in kinds
    assert "second-change-translator-family" in kinds

    cfg = ModelsConfig(
        version=1,
        roles={
            "translator": RoleConfig(model="a/writer", fallback="b/backup"),
            "judge": RoleConfig(model="c/judge"),
            "second_chance_translator": RoleConfig(model="b/backup"),
        },
    )
    kinds = [c.kind for c in family_conflicts(cfg)]
    assert "second-change-fallback" in kinds

    cfg = ModelsConfig(
        version=1,
        roles={
            "translator": RoleConfig(model="a/writer"),
            "judge": RoleConfig(model="c/judge"),
            "second_chance_translator": RoleConfig(model="c/judge2"),
        },
    )
    kinds = [c.kind for c in family_conflicts(cfg)]
    assert "second-change-judge" in kinds


def test_second_chance_same_model_bare_spelling_rejected(tmp_path) -> None:
    """Le même modèle orthographié sans préfixe de marque (`nemotron-…` au lieu de
    `NVIDIA-Nemotron-…`) est rejeté comme rejeu du traducteur : la racine
    normalisée départage les orthographes de backend."""
    p = tmp_path / "models.yaml"
    p.write_text(
        _SECOND_CHANGE_BASE
        + "  second_chance_translator:\n"
        "    model: nemotron-3.5-lightning-30b-a3b-ud-q4_k_xl\n",
        encoding="utf-8",
    )
    with pytest.raises(RoleConfigError, match="modèle du traducteur"):
        load_models(p)


def test_second_chance_family_bare_spelling_rejected(tmp_path) -> None:
    """Famille du traducteur sous une orthographe sans préfixe de marque : rejetée
    (`nemotron-…` et `NVIDIA-Nemotron-…` partagent la famille `nemotron`)."""
    p = tmp_path / "models.yaml"
    p.write_text(
        _SECOND_CHANGE_BASE + "  second_chance_translator:\n" "    model: nemotron-3.5-other-7b\n",
        encoding="utf-8",
    )
    with pytest.raises(RoleConfigError, match="famille du traducteur"):
        load_models(p)


def test_second_chance_conflicts_normalized_names() -> None:
    """Configs en mémoire : les orthographes normalisées déclenchent les mêmes signaux."""
    cfg = ModelsConfig(
        version=1,
        roles={
            "translator": RoleConfig(model="NVIDIA-Nemotron-x"),
            "judge": RoleConfig(model="c/judge"),
            "second_chance_translator": RoleConfig(model="nemotron-x"),
        },
    )
    kinds = [c.kind for c in family_conflicts(cfg)]
    assert "second-change-translator" in kinds
    assert "second-change-translator-family" in kinds
