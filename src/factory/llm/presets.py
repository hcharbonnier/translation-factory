"""Backend presets offered by the UI (D-M30).

The list is **curated** from LiteLLM registry keys: the admin picks
a known backend whose connection is pre-configured (provider, endpoint,
protocol); the custom entry (free address, protocol, headers, provider
key) is only open on the "OpenAI Compatible" type.

Self-hosted presets (Ollama, vLLM, LM Studio) expose their **service
address**: it is a deployment parameter just like the API key,
not a custom backend configuration.
"""

from __future__ import annotations

from dataclasses import dataclass

#: The only entry opening the free configuration (D-M30).
CUSTOM_PRESET_ID: str = "openai_compatible"


@dataclass(frozen=True)
class ProviderPreset:
    """A known backend, offered as is on the "Models" screen."""

    id: str
    label: str
    #: `hosted` (locked connection) . `self_hosted` (editable address) . `custom`.
    kind: str
    #: LiteLLM registry key (`litellm_provider`) - used for routing by model prefix.
    provider: str
    base_url: str = ""
    #: Protocols published by this backend; the first is the default.
    protocols: tuple[str, ...] = ("openai_chat",)
    key_required: bool = True
    endpoint_editable: bool = False

    @property
    def protocol(self) -> str:
        """Default protocol (first of the published list)."""
        return self.protocols[0]


PROVIDER_PRESETS: tuple[ProviderPreset, ...] = (
    # ---------------------------------------------------------- hosted
    ProviderPreset(
        "openrouter", "OpenRouter", "hosted", "openrouter", "https://openrouter.ai/api/v1"
    ),
    ProviderPreset(
        "openai",
        "OpenAI",
        "hosted",
        "openai",
        "https://api.openai.com/v1",
        protocols=("openai_chat", "openai_responses"),
    ),
    ProviderPreset("anthropic", "Anthropic", "hosted", "anthropic", "https://api.anthropic.com"),
    ProviderPreset(
        "gemini",
        "Google Gemini",
        "hosted",
        "gemini",
        "https://generativelanguage.googleapis.com/v1beta",
    ),
    ProviderPreset("deepseek", "DeepSeek", "hosted", "deepseek", "https://api.deepseek.com/v1"),
    ProviderPreset("mistral", "Mistral AI", "hosted", "mistral", "https://api.mistral.ai/v1"),
    ProviderPreset("groq", "Groq", "hosted", "groq", "https://api.groq.com/openai/v1"),
    ProviderPreset("xai", "xAI", "hosted", "xai", "https://api.x.ai/v1"),
    ProviderPreset("together_ai", "Together AI", "hosted", "together_ai", "https://api.together.ai/v1"),
    ProviderPreset("perplexity", "Perplexity", "hosted", "perplexity", "https://api.perplexity.ai"),
    ProviderPreset("cerebras", "Cerebras", "hosted", "cerebras", "https://api.cerebras.ai/v1"),
    ProviderPreset(
        "fireworks_ai",
        "Fireworks AI",
        "hosted",
        "fireworks_ai",
        "https://api.fireworks.ai/inference/v1",
    ),
    ProviderPreset(
        "nvidia_nim",
        "NVIDIA NIM",
        "hosted",
        "nvidia_nim",
        "https://integrate.api.nvidia.com/v1",
    ),
    ProviderPreset("moonshot", "Moonshot", "hosted", "moonshot", "https://api.moonshot.ai/v1"),
    ProviderPreset("zai", "Z.ai", "hosted", "zai", "https://api.z.ai/api/paas/v4"),
    ProviderPreset(
        "dashscope",
        "Qwen (DashScope)",
        "hosted",
        "dashscope",
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
    ),
    ProviderPreset("sambanova", "SambaNova", "hosted", "sambanova", "https://api.sambanova.ai/v1"),
    # ------------------------------------------------------ self-hosted
    ProviderPreset(
        "ollama",
        "Ollama",
        "self_hosted",
        "ollama",
        "http://localhost:11434",
        key_required=False,
        endpoint_editable=True,
    ),
    ProviderPreset(
        "hosted_vllm",
        "vLLM",
        "self_hosted",
        "hosted_vllm",
        "http://localhost:8000/v1",
        key_required=False,
        endpoint_editable=True,
    ),
    ProviderPreset(
        "lm_studio",
        "LM Studio",
        "self_hosted",
        "lm_studio",
        "http://localhost:1234/v1",
        key_required=False,
        endpoint_editable=True,
    ),
    # ---------------------------------------------------------- custom
    ProviderPreset(
        CUSTOM_PRESET_ID,
        "OpenAI Compatible",
        "custom",
        CUSTOM_PRESET_ID,
        "",
        protocols=("openai_chat", "openai_responses"),
        key_required=False,
        endpoint_editable=True,
    ),
)


def preset_for_id(preset_id: str) -> ProviderPreset | None:
    """The preset for the given `id`, or `None` if unknown."""
    for preset in PROVIDER_PRESETS:
        if preset.id == preset_id:
            return preset
    return None
