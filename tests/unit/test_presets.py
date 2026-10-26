"""Registre de presets de backends (D-M30).

L'écran « Backends » propose les backends connus du SDK LiteLLM : chaque
preset porte sa clé de registre, son endpoint et son protocole. Un seul
preset (« OpenAI Compatible ») ouvre la configuration custom.
"""

from __future__ import annotations

import litellm

from factory.llm.presets import CUSTOM_PRESET_ID, PROVIDER_PRESETS, preset_for_id

_REGISTRY_KEYS = {
    provider.value if hasattr(provider, "value") else str(provider)
    for provider in litellm.provider_list
}


def test_preset_ids_are_unique() -> None:
    ids = [preset.id for preset in PROVIDER_PRESETS]
    assert len(ids) == len(set(ids))


def test_preset_providers_are_known_to_litellm() -> None:
    for preset in PROVIDER_PRESETS:
        if preset.id == CUSTOM_PRESET_ID:
            continue
        assert preset.provider in _REGISTRY_KEYS, preset.provider


def test_exactly_one_custom_preset() -> None:
    customs = [preset for preset in PROVIDER_PRESETS if preset.kind == "custom"]
    assert len(customs) == 1
    assert customs[0].id == CUSTOM_PRESET_ID
    assert customs[0].endpoint_editable is True
    assert customs[0].base_url == ""


def test_non_custom_presets_carry_their_connection() -> None:
    for preset in PROVIDER_PRESETS:
        if preset.id == CUSTOM_PRESET_ID:
            continue
        assert preset.base_url, preset.id
        assert preset.protocols, preset.id
        assert preset.protocol in ("openai_chat", "openai_responses")


def test_only_self_hosted_and_custom_edit_the_endpoint() -> None:
    for preset in PROVIDER_PRESETS:
        if preset.id == CUSTOM_PRESET_ID:
            continue
        if preset.kind == "self_hosted":
            assert preset.endpoint_editable is True
            assert preset.key_required is False
        else:
            assert preset.endpoint_editable is False
            assert preset.key_required is True


def test_preset_for_id() -> None:
    assert preset_for_id("openrouter") is not None
    assert preset_for_id(CUSTOM_PRESET_ID) is not None
    assert preset_for_id("nope") is None
