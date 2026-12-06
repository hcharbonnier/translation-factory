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
    assert roles["translator"] == ("translator",)
    assert roles["judge"] == ("judge", "reviewer", "council")
    assert roles["naming"] == ("namer",)
    assert roles["utility"] == (
        "extractor",
        "summarizer",
        "analyst",
        "chapter_rule_generator",
    )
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
    assert second.fallback_slot == "translator"


def test_targets_fall_back_to_the_translator_slot_for_second_chance() -> None:
    selection = mp.PlanSelection(backend_id="bk_1", model="qwen/qwen3-max")
    plan = mp.ModelPlan(slots={"translator": selection}, overrides={})
    targets = {target.role: target for target in mp.resolve_targets(plan)}
    second = targets["second_chance_translator"]
    assert second.slot_id == "second_chance"
    assert second.source_slot_id == "translator"
    assert second.selection == selection
    assert targets["translator"].source_slot_id == "translator"


def test_targets_mark_overrides_and_unselected_slots() -> None:
    judge = mp.PlanSelection(backend_id="bk_1", model="deepseek/deepseek-chat")
    plan = mp.ModelPlan(slots={"judge": judge}, overrides={"council": True})
    targets = {target.role: target for target in mp.resolve_targets(plan)}
    assert targets["judge"].selection == judge
    assert targets["judge"].overridden is False
    assert targets["council"].overridden is True
    assert targets["reviewer"].overridden is False
    # Slot sans selection et sans repli : aucune cible planifiee.
    assert targets["translator"].selection is None
    assert targets["translator"].source_slot_id is None
