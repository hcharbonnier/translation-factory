"""Presets de backends proposés par l'UI (D-M30).

La liste est **curée** à partir des clés de registre LiteLLM : l'admin choisit
un backend connu dont la connexion est pré-configurée (provider, endpoint,
protocole) ; la saisie custom (adresse libre, protocole, en-têtes, clé
provider) n'est ouverte que sur le type « OpenAI Compatible ».

Les presets auto-hébergés (Ollama, vLLM, LM Studio) exposent leur **adresse de
service** : c'est un paramètre de déploiement au même titre que la clé API,
pas une configuration custom du backend.
"""

from __future__ import annotations

from dataclasses import dataclass

#: Seule entrée ouvrant la configuration libre (D-M30).
CUSTOM_PRESET_ID: str = "openai_compatible"


@dataclass(frozen=True)
class ProviderPreset:
    """Un backend connu, proposé tel quel à l'écran « Modèles »."""

    id: str
    label: str
    #: `hosted` (connexion verrouillée) · `self_hosted` (adresse éditable) · `custom`.
    kind: str
    #: Clé de registre LiteLLM (`litellm_provider`) — sert au routage par préfixe de modèle.
    provider: str
    base_url: str = ""
    #: Protocoles publiés par ce backend ; le premier est le défaut.
    protocols: tuple[str, ...] = ("openai_chat",)
    key_required: bool = True
    endpoint_editable: bool = False

    @property
    def protocol(self) -> str:
        """Protocole par défaut (premier de la liste publiée)."""
        return self.protocols[0]


PROVIDER_PRESETS: tuple[ProviderPreset, ...] = (
    # ---------------------------------------------------------- hébergés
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
    # ------------------------------------------------------ auto-hébergés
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
    """Le preset d'`id` donné, ou `None` si inconnu."""
    for preset in PROVIDER_PRESETS:
        if preset.id == preset_id:
            return preset
    return None
