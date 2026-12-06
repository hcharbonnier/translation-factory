"""`llm/model_plan.py` — plan guide par slots (backend, sans UI).

Couvre les parties pures : familles derivees du prefixe fournisseur, mapping
statique slots -> roles, repli de la seconde chance et surcharges.
"""

from __future__ import annotations

from factory.llm import model_plan as mp


def test_model_family_uses_the_vendor_prefix_only() -> None:
    assert mp.model_family("qwen/qwen3-max") == "qwen"
    assert mp.model_family("Deepseek/DeepSeek-Chat") == "deepseek"
    assert mp.model_family("z-ai/glm-4.6") == "z-ai"
    assert mp.model_family("xiaomi/mimo") == "xiaomi"
    # Sans prefixe fournisseur : famille inconnue, jamais devinee.
    assert mp.model_family("deepseek-chat") is None
    assert mp.model_family("") is None


def test_slot_definitions_map_the_operator_role_sets() -> None:
    roles = {slot.id: slot.roles for slot in mp.SLOT_DEFINITIONS}
    assert roles["main"] == (
        "translator",
        "extractor",
        "summarizer",
        "analyst",
        "chapter_rule_generator",
        "namer",
        "reviewer",
        "council",
    )
    assert roles["judge"] == ("judge",)
    assert roles["second_chance"] == ("second_chance_translator",)
    assert set(mp.PLAN_ROLES) == {
        "translator",
        "judge",
        "reviewer",
        "council",
        "namer",
        "extractor",
        "summarizer",
        "analyst",
        "chapter_rule_generator",
        "second_chance_translator",
    }
    second = mp.SLOT_BY_ID["second_chance"]
    assert second.optional is True
    assert second.fallback_slot == "main"


def test_targets_fall_back_to_the_main_slot_for_second_chance() -> None:
    selection = mp.PlanSelection(backend_id="bk_1", model="qwen/qwen3-max")
    plan = mp.ModelPlan(slots={"main": selection}, overrides={})
    targets = {target.role: target for target in mp.resolve_targets(plan)}
    second = targets["second_chance_translator"]
    assert second.slot_id == "second_chance"
    assert second.source_slot_id == "main"
    assert second.selection == selection
    assert targets["translator"].source_slot_id == "main"


def test_targets_mark_overrides_and_unselected_slots() -> None:
    judge = mp.PlanSelection(backend_id="bk_1", model="deepseek/deepseek-chat")
    plan = mp.ModelPlan(slots={"judge": judge}, overrides={"council": True})
    targets = {target.role: target for target in mp.resolve_targets(plan)}
    assert targets["judge"].selection == judge
    assert targets["judge"].overridden is False
    assert targets["judge"].slot_id == "judge"
    # `council` now belongs to the `main` slot, which is unselected.
    assert targets["council"].overridden is True
    assert targets["council"].selection is None
    assert targets["reviewer"].overridden is False
    # Slot sans selection et sans repli : aucune cible planifiee.
    assert targets["translator"].selection is None
    assert targets["translator"].source_slot_id is None


def _row(**values: object) -> object:
    from types import SimpleNamespace

    defaults = {
        "thinking": None,
        "reasoning_effort": None,
        "reasoning_budget": None,
    }
    defaults.update(values)
    return SimpleNamespace(**defaults)


def test_plan_selection_thinking_defaults_to_inherit() -> None:
    selection = mp.PlanSelection(backend_id="bk_1", model="qwen/qwen3-max")
    assert selection.thinking is None


def test_projected_reasoning_inherit_keeps_the_stored_thinking() -> None:
    selection = mp.PlanSelection(backend_id="bk_1", model="m/x")
    row = _row(thinking=True, reasoning_budget=4096)
    assert mp.projected_reasoning(selection, row) == (True, None, 4096)


def test_projected_reasoning_off_clears_effort_and_budget() -> None:
    selection = mp.PlanSelection(backend_id="bk_1", model="m/x", thinking=False)
    row = _row(thinking=True, reasoning_effort="low", reasoning_budget=4096)
    assert mp.projected_reasoning(selection, row) == (False, None, None)


def test_projected_reasoning_on_sets_explicit_true() -> None:
    selection = mp.PlanSelection(backend_id="bk_1", model="m/x", thinking=True)
    row = _row(thinking=False)
    assert mp.projected_reasoning(selection, row) == (True, None, None)


def test_independence_warning_is_removed_while_family_warnings_remain() -> None:
    """Le mode equilibre ne produit plus d'avertissement d'independance.

    `main` sert aussi `namer`/`reviewer`/`council` : compromis assume, sans
    avertissement. Les avertissements de famille restent, eux, inchanges.
    """
    selection = mp.PlanSelection(backend_id="bk_1", model="qwen/qwen3-max")
    plan = mp.ModelPlan(
        slots={"main": selection, "judge": selection, "second_chance": selection},
        overrides={},
    )
    codes = [warning["code"] for warning in mp._family_warnings(plan, {})]
    assert "judge_family_matches_main" in codes
    assert "second_chance_matches_main" in codes
    assert not hasattr(mp, "WARNING_MAIN_SHARED_INDEPENDENCE")
    assert not hasattr(mp, "_independence_warnings")
