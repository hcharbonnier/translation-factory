"""Catalogue de modèles : listing fournisseur, cache, saisie manuelle (D-M6).

Trois sources pour l'écran « Modèles » (plan §5.1) :

1. **le listing du fournisseur** — `GET {base_url}/models` (API OpenAI
   compatible) : ce que le backend expose réellement ;
2. **les métadonnées du registre** (LiteLLM / `models.dev`) — enrichies au
   jalon SDK (M5) : contexte, coûts, paramètres de thinking publiés ;
3. **la saisie libre** (`source="manual"`) : un identifiant hors catalogue est
   utilisable immédiatement, métadonnées inconnues tolérées (§7.2).

Croisement `models.dev` (§14.1-4) : ses entrées portent les options de thinking
dans la forme exacte `reasoning_options` (D-M16) — c'est la source des valeurs
publiées ; le listing fournisseur complète quand il publie lui-même ses
paramètres (`supported_parameters`, OpenRouter). L'enrichissement est
**best-effort** : une source absente ne bloque jamais un listing ni une saisie.

Ce module ne touche jamais au secret : la clé est résolue depuis la base par
`llm.secrets` et n'apparaît dans aucune requête journalisée.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any

import httpx

from factory.db.orm import LlmBackend


class CatalogError(RuntimeError):
    """Listing fournisseur injoignable ou illisible."""


@dataclass(frozen=True)
class BackendHealth:
    """Joignabilité d'un backend (sonde HTTP) : jamais de secret ni de corps."""

    backend_id: str
    name: str
    ok: bool
    status_code: int | None = None
    latency_ms: int | None = None
    detail: str | None = None


def _short_error(exc: BaseException) -> str:
    """Type et message courts ; toute URL (donc tout credential d'URL) est masquée."""
    message = " ".join(str(exc).split())
    message = re.sub(r"\w[\w+.-]*://\S+", "<url>", message)
    return f"{type(exc).__name__}: {message}"[:200] if message else type(exc).__name__


async def probe_backend(
    backend: LlmBackend,
    *,
    timeout_s: float = 3.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> BackendHealth:
    """Sonde l'API d'un backend : toute réponse HTTP prouve la joignabilité.

    On n'appelle ni le listing ni un modèle (et on n'envoie aucun secret) :
    une réponse 401/403/404/405 suffit. Seuls DNS/TCP/TLS/timeout/transport
    sont « hors service ». Le corps de la réponse n'est jamais lu ni renvoyé.
    """
    url = (backend.base_url or "").rstrip("/")
    if not url:
        return BackendHealth(
            backend_id=backend.id,
            name=backend.name,
            ok=False,
            detail="adresse vide",
        )
    started = time.perf_counter()
    try:
        async with (
            httpx.AsyncClient(
                timeout=httpx.Timeout(timeout_s),
                follow_redirects=False,
                transport=transport,
            ) as client,
            client.stream("GET", url) as response,
        ):
            status_code = response.status_code
    except Exception as exc:  # noqa: BLE001 - l'échec est rapporté sans secret
        latency_ms = int((time.perf_counter() - started) * 1000)
        return BackendHealth(
            backend_id=backend.id,
            name=backend.name,
            ok=False,
            latency_ms=latency_ms,
            detail=_short_error(exc),
        )
    latency_ms = int((time.perf_counter() - started) * 1000)
    return BackendHealth(
        backend_id=backend.id,
        name=backend.name,
        ok=True,
        status_code=status_code,
        latency_ms=latency_ms,
    )


#: Registre communautaire de métadonnées (`models.dev`) — croisement des
#: options de thinking publiées (§14.1-4) et des prix, pour les modèles que la
#: carte du SDK ne couvre pas. Cache processus, TTL 24 h (§14.1-6) ; best-effort :
#: injoignable → `{}`, jamais un échec de listing ou de saisie.
_MODELS_DEV_URL = "https://models.dev/api.json"
_MODELS_DEV_TTL_S = 24 * 3600
_models_dev_cache: tuple[float, dict[str, Any]] | None = None


def model_card(model_name: str) -> dict[str, Any] | None:
    """Carte du modèle dans le registre du SDK (contexte, coûts) — lecture seule.

    D-M6 : les métadonnées viennent du registre LiteLLM (`model_cost`) ; hors
    carte (local, récent…) : `None` et le coût est compté à 0 $ (D-M22). Repli
    sur le nom sans préfixe fournisseur (`google/gemini-2.5-pro` →
    `gemini-2.5-pro`) : les identifiants OpenRouter portent un préfixe que la
    carte ne connaît pas, sans changer le modèle qu'elle décrit.
    """
    from factory.llm.client import sdk_model_card

    card = sdk_model_card(model_name)
    if card is not None:
        return card
    base = model_name.split("/", 1)[1] if "/" in model_name else None
    return sdk_model_card(base) if base else None


#: Métadonnées **publiées** d'une entrée de listing fournisseur — ce que le
#: backend expose réellement (OpenRouter publie beaucoup, un listing OpenAI
#: classique seulement les identifiants). Ce sous-ensemble est conservé dans
#: `llm_models.raw` (provenance, invariant 9) et alimente l'affichage.
def listing_details(item: dict[str, Any]) -> dict[str, Any]:
    """Extrait les métadonnées publiées d'une entrée de listing (best effort)."""
    details: dict[str, Any] = {}
    if isinstance(item.get("context_length"), int):
        details["context_length"] = item["context_length"]
    params = item.get("supported_parameters")
    if isinstance(params, list):
        details["supported_parameters"] = [str(entry) for entry in params]
    pricing = item.get("pricing")
    if isinstance(pricing, dict):
        details["pricing"] = {
            str(key): value for key, value in pricing.items() if isinstance(value, str)
        }
    top = item.get("top_provider")
    if isinstance(top, dict) and isinstance(top.get("max_completion_tokens"), int):
        details["max_completion_tokens"] = top["max_completion_tokens"]
    # OpenRouter publie `reasoning.mandatory` : le raisonnement ne peut pas y
    # etre desactive. `can_disable`/`disable` sont acceptes comme variantes et
    # conserves seulement s'ils refusent la desactivation.
    flags = _reasoning_risk_flags(item.get("reasoning"))
    if flags:
        details["reasoning"] = flags
    return details


def _reasoning_risk_flags(reasoning: Any) -> dict[str, Any]:
    """Drapeaux de listing qui interdisent de borner le raisonnement.

    Seuls les drapeaux **risquants** sont conserves (raisonnement impose ou
    desactivation refusee), pour eviter tout faux `compatible` : `mandatory`
    est lu par verite (bool, 1, chaine non vide), `can_disable`/`disable` ne
    comptent que s'ils valent explicitement `false`. Les champs absents ou
    contradictoires ne peuvent donc jamais retirer un risque publie.
    """
    if not isinstance(reasoning, dict):
        return {}
    flags: dict[str, Any] = {}
    if bool(reasoning.get("mandatory")):
        flags["mandatory"] = True
    if reasoning.get("can_disable") is False:
        flags["can_disable"] = False
    if reasoning.get("disable") is False:
        flags["disable"] = False
    return flags


def derive_reasoning_options(details: dict[str, Any] | None) -> dict[str, Any] | None:
    """Profil de thinking publié (D-M16) déduit des paramètres du listing.

    `reasoning_effort` publié → profil `effort` (valeurs non énumérées par le
    listing : la saisie reste envoyée telle quelle, §7.2) ; `reasoning` /
    `thinking` publiés → profil `toggle` (pensée on/off) ; sinon `None` —
    métadonnées inconnues, tolérées. Un raisonnement **imposé** ou une
    désactivation refusée (`reasoning.mandatory`, `can_disable: false`,
    `disable: false`) est conservé dans le profil : la garde le marque
    incompatible.
    """
    details = details or {}
    params = details.get("supported_parameters") or []
    flags = _reasoning_risk_flags(details.get("reasoning"))
    if "reasoning_effort" in params:
        return {"type": "effort", **flags}
    if "reasoning" in params or "thinking" in params:
        return {"type": "toggle", **flags}
    if flags:
        return {"type": "toggle", **flags}
    return None


def derive_structured_output(details: dict[str, Any] | None) -> bool | None:
    """Sortie structurée publiée : `True` si le listing la propose, sinon inconnu."""
    params = (details or {}).get("supported_parameters") or []
    return True if "structured_outputs" in params or "response_format" in params else None


#: `models.dev` publie la **liste** des profils supportés par un modèle ; la
#: colonne `reasoning_options` n'en porte qu'un seul (D-M16) : on garde le plus
#: expressif — effort (leviers + escalade, D-M20) puis budget puis toggle.
_DEV_PROFILE_PRIORITY: tuple[str, ...] = ("effort", "budget_tokens", "toggle")


def dev_reasoning_options(dev: dict[str, Any]) -> dict[str, Any] | None:
    """Profil `reasoning_options` depuis une entrée `models.dev` (valeurs incluses)."""
    published = dev.get("reasoning_options")
    if not isinstance(published, list):
        return None
    by_type = {
        item.get("type"): item for item in published if isinstance(item, dict) and item.get("type")
    }
    for kind in _DEV_PROFILE_PRIORITY:
        candidate = by_type.get(kind)
        if isinstance(candidate, dict):
            return dict(candidate)
    return None


def _dict_at(container: dict[str, Any], key: str) -> dict[str, Any]:
    value = container.get(key)
    return value if isinstance(value, dict) else {}


def effort_levels(sdk: dict[str, Any] | None) -> list[str]:
    """Paliers d'effort que le SDK connaît pour le modèle (carte `model_cost`).

    `reasoning_effort_levels` est la liste exacte des valeurs acceptées par le
    SDK : c'est elle qui alimente le choix à l'écran (D-M16). Vide = inconnu.
    """
    values = (sdk or {}).get("reasoning_effort_levels")
    if not isinstance(values, list):
        return []
    return [str(item) for item in values]


def apply_effort_values(
    reasoning_options: dict[str, Any] | None, levels: list[str]
) -> dict[str, Any] | None:
    """Publie les valeurs d'effort **connues du SDK** dans le profil (D-M16).

    Quand le SDK connaît les paliers, ils deviennent la liste de valeurs du
    profil `effort` (choix possibles à l'écran + domaine validé) ; un profil
    `toggle` / `budget_tokens` est laissé tel quel — ces modèles n'ont pas de
    palier d'effort. Sans palier connu, le profil reste inchangé.
    """
    if not levels:
        return reasoning_options
    if reasoning_options is None:
        return {"type": "effort", "values": list(levels)}
    if reasoning_options.get("type") == "effort":
        merged = dict(reasoning_options)
        merged["values"] = list(levels)
        return merged
    return reasoning_options


def sdk_structured_support(sdk: dict[str, Any] | None) -> bool | None:
    """Sortie structurée : `True` si le SDK la sait supportée, sinon inconnu."""
    if sdk and (sdk.get("supports_response_schema") or sdk.get("supports_native_structured_output")):
        return True
    return None


def models_dev_card(
    data: dict[str, Any], model_name: str, *, bucket: str | None = None
) -> dict[str, Any] | None:
    """Entrée `models.dev` d'un modèle — bucket provider en tête, sinon balayage.

    `models.dev` indexe par bucket fournisseur (`{bucket: {models: {id: …}}}`) ;
    un même identifiant peut exister dans plusieurs buckets (prix différents) :
    le bucket du backend (`provider_of`) est préféré, le reste sert de repli.
    """
    names = [name for name in ([bucket] if bucket else []) if name in data]
    names.extend(name for name in sorted(data) if name != bucket)
    for name in names:
        bucket_data = data.get(name)
        models = bucket_data.get("models") if isinstance(bucket_data, dict) else None
        entry = models.get(model_name) if isinstance(models, dict) else None
        if isinstance(entry, dict):
            return entry
    return None


async def fetch_models_dev(*, timeout_s: float = 15.0) -> dict[str, Any]:
    """Charge `models.dev` (cache processus, TTL 24 h) — `{}` si injoignable.

    Registre optionnel (§14.1-4) : enrichir ne doit jamais bloquer un refresh
    ni une saisie ; un échec est silencieux et mémorisé pour le TTL.
    """
    global _models_dev_cache
    now = time.time()
    if _models_dev_cache is not None and now - _models_dev_cache[0] < _MODELS_DEV_TTL_S:
        return _models_dev_cache[1]
    try:
        async with httpx.AsyncClient(timeout=timeout_s) as client:
            response = await client.get(_MODELS_DEV_URL)
            response.raise_for_status()
            payload = response.json()
    except Exception:  # noqa: BLE001 — registre optionnel, jamais bloquant
        return _models_dev_cache[1] if _models_dev_cache is not None else {}
    data = payload if isinstance(payload, dict) else {}
    _models_dev_cache = (now, data)
    return data


def enrich_fields(
    *,
    details: dict[str, Any] | None,
    dev: dict[str, Any] | None,
    sdk: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Colonnes de `llm_models` dérivées des métadonnées publiées (best effort).

    Priorité : `models.dev` (profils complets avec valeurs, prix, contexte) puis
    listing fournisseur (paramètres publiés) ; les **valeurs d'effort** connues
    du SDK (`reasoning_effort_levels`, D-M16) priment sur toute autre source —
    c'est la liste exacte des paliers qu'il acceptera. Ce qui n'est pas publié
    reste `None` — jamais deviné. `raw` conserve les sources telles quelles
    (provenance, invariant 9).
    """
    listing = details or {}
    dev = dev or {}
    dev_limit = _dict_at(dev, "limit")
    levels = effort_levels(sdk)

    options = apply_effort_values(
        dev_reasoning_options(dev) or derive_reasoning_options(listing), levels
    )
    context = listing.get("context_length") or dev_limit.get("context")
    structured = dev.get("structured_output")
    if not isinstance(structured, bool):
        structured = derive_structured_output(listing)
    if not isinstance(structured, bool):
        structured = sdk_structured_support(sdk)

    raw: dict[str, Any] = {}
    if listing:
        raw["listing"] = listing
    if dev:
        raw["models_dev"] = {
            key: dev.get(key)
            for key in ("reasoning_options", "limit", "cost", "structured_output")
        }
    if levels:
        raw["sdk"] = {"reasoning_effort_levels": levels}
    return {
        "context_window": context if isinstance(context, int) and context > 0 else None,
        "supports_structured_output": structured,
        "reasoning_options": options,
        "raw": raw or None,
    }


def published_card(raw: Any) -> dict[str, Any] | None:
    """Carte d'information depuis `llm_models.raw` (métadonnées publiées).

    Même forme que `sdk_card` — y compris ses clés `*_per_mtok` historiques qui
    portent en fait une valeur **par token** (l'UI multiplie par 10^6). Prix
    affiché ≠ coût compté : le budget reste sur la carte du SDK (D-M22), c'est
    de l'information, pas de la facturation.
    """
    if not isinstance(raw, dict):
        return None
    listing = _dict_at(raw, "listing")
    dev = _dict_at(raw, "models_dev")
    dev_limit = _dict_at(dev, "limit")
    dev_cost = _dict_at(dev, "cost")
    pricing = _dict_at(listing, "pricing")

    def per_token(value: Any, *, per_mtok: bool = False) -> float | None:
        try:
            parsed = float(value)
        except (TypeError, ValueError):
            return None
        return parsed / 1_000_000 if per_mtok else parsed

    prompt = pricing.get("prompt")
    completion = pricing.get("completion")
    card = {
        "context_window": listing.get("context_length") or dev_limit.get("context"),
        "max_output_tokens": listing.get("max_completion_tokens") or dev_limit.get("output"),
        "input_cost_per_mtok": per_token(prompt)
        if prompt is not None
        else per_token(dev_cost.get("input"), per_mtok=True),
        "output_cost_per_mtok": per_token(completion)
        if completion is not None
        else per_token(dev_cost.get("output"), per_mtok=True),
    }
    return card if any(value is not None for value in card.values()) else None


def provider_of(base_url: str) -> str:
    """Déduit la clé provider du registre LiteLLM depuis l'adresse (§8.1)."""
    url = base_url.lower()
    if "openrouter.ai" in url:
        return "openrouter"
    if "api.openai.com" in url:
        return "openai"
    if "generativelanguage.googleapis.com" in url:
        return "gemini"
    if "anthropic.com" in url:
        return "anthropic"
    if ":11434" in url or "ollama" in url:
        return "ollama"
    if "localhost" in url or "127.0.0.1" in url:
        return "openai_compatible"
    return "openai_compatible"


async def fetch_provider_models(
    backend: LlmBackend, *, api_key: str | None = None, timeout_s: float = 30.0
) -> dict[str, Any]:
    """Interroge le listing de modèles du backend → `{models, details, latency_ms}`.

    `GET {base_url}/models` (format OpenAI) ; les identifiants sont renvoyés
    tels quels (jamais de normalisation — l'id fournisseur est la vérité).
    `details` regroupe les métadonnées **publiées** par modèle (contexte,
    paramètres, prix) quand le listing en porte — vide sinon, sans erreur.
    """
    url = backend.base_url.rstrip("/") + "/models"
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=timeout_s) as client:
            response = await client.get(url, headers=headers)
            response.raise_for_status()
            payload = response.json()
    except Exception as exc:  # noqa: BLE001 — l'erreur est reportée telle quelle (D-M11 : sans secret)
        raise CatalogError(f"listing injoignable ({type(exc).__name__}: {exc})") from exc
    latency_ms = int((time.perf_counter() - started) * 1000)
    items = payload.get("data") if isinstance(payload, dict) else payload
    models: list[str] = []
    details: dict[str, dict[str, Any]] = {}
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                name = item["id"]
                models.append(name)
                published = listing_details(item)
                if published:
                    details[name] = published
            elif isinstance(item, str):
                models.append(item)
    return {"models": models, "details": details, "latency_ms": latency_ms}
