"""Model catalog: published metadata, registry cross-check (D-M6).

The catalog is **best-effort**: what is not published stays `None` (free
entry tolerated, §7.2) and displaying a published price never changes
billing (D-M22, SDK map only).
"""

from __future__ import annotations

from factory.llm import catalog


def test_listing_details_extracts_published_metadata() -> None:
    item = {
        "id": "z-ai/glm-5.3",
        "context_length": 1048576,
        "supported_parameters": ["reasoning_effort", "reasoning", "structured_outputs"],
        "pricing": {"prompt": "0.000000079", "completion": "0.0000014"},
        "top_provider": {"max_completion_tokens": 943718},
    }
    details = catalog.listing_details(item)
    assert details["context_length"] == 1048576
    assert "reasoning_effort" in details["supported_parameters"]
    assert details["pricing"]["prompt"] == "0.000000079"
    assert details["max_completion_tokens"] == 943718


def test_listing_details_of_bare_openai_listing_is_empty() -> None:
    """A classic OpenAI listing publishes only the identifier: nothing else."""
    assert catalog.listing_details({"id": "gpt-4o"}) == {}


def test_derive_reasoning_options_from_published_params() -> None:
    effort = {"supported_parameters": ["reasoning_effort", "reasoning"]}
    toggle = {"supported_parameters": ["reasoning", "include_reasoning"]}
    none = {"supported_parameters": ["temperature"]}
    assert catalog.derive_reasoning_options(effort) == {"type": "effort"}
    assert catalog.derive_reasoning_options(toggle) == {"type": "toggle"}
    assert catalog.derive_reasoning_options(none) is None
    assert catalog.derive_reasoning_options(None) is None


def test_listing_carries_mandatory_reasoning() -> None:
    """OpenRouter `reasoning.mandatory`: the toggle profile is marked forced."""
    item = {
        "id": "z-ai/glm-5.3",
        "supported_parameters": ["reasoning"],
        "reasoning": {"mandatory": True},
    }
    details = catalog.listing_details(item)
    assert details["reasoning"] == {"mandatory": True}
    assert catalog.derive_reasoning_options(details) == {
        "type": "toggle",
        "mandatory": True,
    }
    # Mandatory without a published parameter: the profile stays detected (forced).
    assert catalog.derive_reasoning_options(
        catalog.listing_details({"id": "m", "reasoning": {"mandatory": True}})
    ) == {"type": "toggle", "mandatory": True}
    # Mandatory false does not change the profile.
    assert catalog.derive_reasoning_options(
        catalog.listing_details(
            {"supported_parameters": ["reasoning"], "reasoning": {"mandatory": False}}
        )
    ) == {"type": "toggle"}
    # Refusal variants of disabling, even without `mandatory`.
    for flag in ("can_disable", "disable"):
        details = catalog.listing_details(
            {"supported_parameters": ["reasoning"], "reasoning": {flag: False}}
        )
        assert details["reasoning"] == {flag: False}
        assert catalog.derive_reasoning_options(details) == {
            "type": "toggle",
            flag: False,
        }
    # Contradictory fields: the published risk wins, never a false compatible.
    contradictory = catalog.listing_details(
        {
            "supported_parameters": ["reasoning"],
            "reasoning": {"mandatory": True, "can_disable": True},
        }
    )
    assert contradictory["reasoning"] == {"mandatory": True}
    assert catalog.derive_reasoning_options(contradictory) == {
        "type": "toggle",
        "mandatory": True,
    }
    both_refusals = catalog.listing_details(
        {
            "supported_parameters": ["reasoning"],
            "reasoning": {"mandatory": False, "can_disable": False, "disable": False},
        }
    )
    assert catalog.derive_reasoning_options(both_refusals) == {
        "type": "toggle",
        "can_disable": False,
        "disable": False,
    }


def test_dev_reasoning_options_keeps_the_most_expressive_profile() -> None:
    """models.dev publishes a list; the column carries only one (D-M16)."""
    dev = {
        "reasoning_options": [
            {"type": "toggle"},
            {"type": "effort", "values": ["low", "high", "max"]},
        ]
    }
    assert catalog.dev_reasoning_options(dev) == {
        "type": "effort",
        "values": ["low", "high", "max"],
    }
    assert catalog.dev_reasoning_options({"reasoning_options": [{"type": "toggle"}]}) == {
        "type": "toggle"
    }
    assert catalog.dev_reasoning_options({}) is None


def test_models_dev_card_prefers_the_backend_bucket() -> None:
    data = {
        "anthropic": {"models": {"m/1": {"cost": {"input": 9}}}},
        "openrouter": {"models": {"m/1": {"cost": {"input": 1}}}},
    }
    card = catalog.models_dev_card(data, "m/1", bucket="openrouter")
    assert card is not None and card["cost"]["input"] == 1
    # Fallback: bucket absent -> sweep in alphabetical order of the buckets.
    fallback = catalog.models_dev_card(data, "m/1", bucket="nowhere")
    assert fallback is not None and fallback["cost"]["input"] == 9
    assert catalog.models_dev_card(data, "m/2") is None


def test_enrich_fields_prefers_registry_over_listing() -> None:
    dev = {
        "reasoning_options": [{"type": "effort", "values": ["low", "high"]}],
        "limit": {"context": 200000, "output": 8192},
        "cost": {"input": 0.5, "output": 2.5},
        "structured_output": True,
    }
    fields = catalog.enrich_fields(
        details={"context_length": 100000, "supported_parameters": ["reasoning"]},
        dev=dev,
    )
    # models.dev publishes the values; the listing would only guess the type.
    assert fields["reasoning_options"] == {"type": "effort", "values": ["low", "high"]}
    assert fields["context_window"] == 100000
    assert fields["supports_structured_output"] is True
    assert fields["raw"]["listing"]["context_length"] == 100000


def test_enrich_fields_without_any_source_stays_empty() -> None:
    fields = catalog.enrich_fields(details=None, dev=None)
    assert fields["context_window"] is None
    assert fields["reasoning_options"] is None
    assert fields["raw"] is None


def test_apply_effort_values_publishes_the_sdk_levels() -> None:
    """When the SDK knows the tiers, they become the published list (D-M16)."""
    assert catalog.apply_effort_values(None, ["low", "high", "max"]) == {
        "type": "effort",
        "values": ["low", "high", "max"],
    }
    assert catalog.apply_effort_values({"type": "effort"}, ["low", "high"]) == {
        "type": "effort",
        "values": ["low", "high"],
    }
    # Profiles without an effort tier: unchanged (no effort lever).
    assert catalog.apply_effort_values({"type": "toggle"}, ["low"]) == {"type": "toggle"}
    # Without a known tier: the profile stays as is.
    assert catalog.apply_effort_values({"type": "effort", "values": ["a"]}, []) == {
        "type": "effort",
        "values": ["a"],
    }


def test_enrich_fields_folds_the_sdk_effort_levels() -> None:
    sdk = {
        "reasoning_effort_levels": ["low", "high", "max"],
        "supports_response_schema": True,
    }
    fields = catalog.enrich_fields(details=None, dev=None, sdk=sdk)
    assert fields["reasoning_options"] == {"type": "effort", "values": ["low", "high", "max"]}
    assert fields["supports_structured_output"] is True
    assert fields["raw"]["sdk"]["reasoning_effort_levels"] == ["low", "high", "max"]
    # The SDK prevails over the values published by models.dev: it is the exact
    # list of tiers it will accept.
    dev = {"reasoning_options": [{"type": "effort", "values": ["low", "medium"]}]}
    assert catalog.enrich_fields(details=None, dev=dev, sdk=sdk)["reasoning_options"] == {
        "type": "effort",
        "values": ["low", "high", "max"],
    }
    assert catalog.sdk_structured_support(sdk) is True
    assert catalog.sdk_structured_support({"supports_response_schema": False}) is None
    assert catalog.sdk_structured_support(None) is None


def test_published_card_converts_prices_to_per_token() -> None:
    """Prices displayed from the published sources - info, not billing (D-M22)."""
    raw = {
        "listing": {"pricing": {"prompt": "0.000000079", "completion": "0.0000014"}},
        "models_dev": {"cost": {"input": 0.5, "output": 2.5}},
    }
    card = catalog.published_card(raw)
    assert card is not None
    # The listing prevails; its value is already per token.
    assert card["input_cost_per_mtok"] == 0.000000079
    assert card["output_cost_per_mtok"] == 0.0000014
    # models.dev fallback: $/Mtok -> per token.
    dev_only = catalog.published_card({"models_dev": {"cost": {"input": 0.5, "output": 2.5}}})
    assert dev_only is not None
    assert dev_only["input_cost_per_mtok"] == 0.0000005
    assert catalog.published_card(None) is None
    assert catalog.published_card({}) is None


def test_model_card_falls_back_to_the_unprefixed_name() -> None:
    """OpenRouter ids carry a prefix absent from the SDK card."""
    assert catalog.model_card("definitely/not-in-any-card-xyz") is None
    # `google/gemini-2.5-pro`: absent under this form, present without prefix.
    card = catalog.model_card("google/gemini-2.5-pro")
    assert card is not None and card["context_window"] is not None
