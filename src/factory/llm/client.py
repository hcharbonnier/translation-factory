"""Passerelle LLM : enveloppe du SDK LiteLLM (`acompletion` / `responses`).

Le transport est le **SDK LiteLLM** (D-M5) : retries, timeouts, mapping
d'erreurs, usage et coût (`model_cost`) sont délégués au SDK ; cette enveloppe
ne garde que ce que le SDK ignore (D-M5, §5.2) : config des rôles, `spec` /
clés d'idempotence, enrichissement `llm_calls`, plafond de budget, enveloppe
`output_mode`, artefacts, limiteur de concurrence.

Invariants :
- tout appel est journalisé dans `llm_calls` (rôle, modèle, backend, version de
  prompt, tokens, latence, coût, idempotency_key, payload archivé) ;
- les clés d'idempotence sont calculées sur les IDs et versions, jamais sur du
  texte brut (invariant 1) ;
- une **sortie inexploitable** (troncature, réponse sans JSON, schéma non
  conforme) est un échec déterministe : elle n'est pas rejouée à l'identique,
  elle remonte typée (`LlmResponseError`, `LlmTruncatedError`) pour que
  l'appelant la **répare** par un appel différent — `complete_resilient`
  enchaîne les plans de repli, chacun avec sa propre clé d'idempotence
  (invariant 6) ;
- les échecs gardent leur preuve : usage réel et sortie brute sont archivés avec
  la ligne `error` (invariant 9) ;
- **une seule couche de retry, applicative** (D-M25 revise, 05/12/2026) : le
  SDK est emis avec `num_retries=0` ; la passerelle rejoue les pannes
  transitoires, chaque tentative franchissant la porte de debit. Un echec
  epuise remonte en `LlmTransportError` (jamais en `LlmResponseError`) ; jamais
  de bascule de modele (annexe 1a, D-M17).

La session est passée par appel : la passerelle est sans état et peut servir
plusieurs sessions concurrentes (pré-passe parallèle, une session par chapitre).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import random
import time
import warnings
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC
from email.utils import parsedate_to_datetime
from typing import Any, Literal, TypeVar, cast
from urllib.parse import urlsplit

import litellm
from pydantic import BaseModel, ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import LlmCall
from factory.llm import inflight
from factory.llm.adapter import (
    NoJsonError,
    extract_json,
    message_candidates,
    message_content,
    select_json_content,
)
from factory.llm.affinity import Limiter, ModelAffinityGate
from factory.llm.artifacts import ArtifactStore
from factory.llm.budget import Budget, BudgetExceeded
from factory.llm.rate_limit import Clock, RateLimitRegistry, Sleep
from factory.llm.roles import ModelsConfig, RoleConfig
from factory.llm.structured import build_json_schema_response, build_tool

T = TypeVar("T", bound=BaseModel)


def litellm_version() -> str:
    """Version du SDK épinglée dans le manifeste de run (§5.5, garde-fou 3)."""
    import importlib.metadata as _md

    try:
        return _md.version("litellm")
    except Exception:  # noqa: BLE001 — version inconnue = manifeste « n/a »
        return "n/a"


def sdk_model_card(model_name: str) -> dict[str, Any] | None:
    """Carte du SDK pour un modèle (`model_cost`) : contexte, coûts, paliers — ou `None`.

    Hors carte (modèle local, récent…) : `None`, et le coût est compté à **0 $**
    (D-M22). `reasoning_effort_levels` reprend les paliers d'effort que le SDK
    connaît pour le modèle (liste de chaînes, D-M16) — source des choix
    proposés à l'écran et du domaine validé. C'est la seule lecture du registre
    — `litellm` n'est importé que par ce module (garde-fou §5.5-1).
    """
    entry = litellm.model_cost.get(model_name)
    if not isinstance(entry, dict):
        return None
    levels = entry.get("reasoning_effort_levels")
    return {
        "context_window": entry.get("max_input_tokens") or entry.get("max_tokens"),
        "max_output_tokens": entry.get("max_output_tokens"),
        "input_cost_per_mtok": entry.get("input_cost_per_token"),
        "output_cost_per_mtok": entry.get("output_cost_per_token"),
        "litellm_provider": entry.get("litellm_provider"),
        "reasoning_effort_levels": (
            [str(item) for item in levels] if isinstance(levels, list) and levels else None
        ),
        "default_reasoning_effort": entry.get("default_reasoning_effort"),
        "supports_response_schema": entry.get("supports_response_schema"),
        "supports_native_structured_output": entry.get("supports_native_structured_output"),
    }


class LlmError(RuntimeError):
    """Échec définitif d'un appel LLM (tous les modèles ont échoué)."""


class LlmTransportError(LlmError):
    """Echec transitoire epuise apres toutes les tentatives applicatives.

    Deliberement **hors** de la famille `LlmResponseError` : une panne de
    transport (408/409/425/429/5xx, connexion, timeout) n'est pas une sortie
    inexploitable. `complete_resilient` ne doit donc pas la traiter comme un
    rejet de schema et lancer un replay de reparation : l'echec remonte tel
    quel. Le message conserve le format `SDK : ...` et porte le nombre de
    tentatives pour le diagnostic.
    """


class LlmResponseError(LlmError):
    """Réponse vide, tronquée ou non conforme au schéma (tentative bornée)."""


class LlmTruncatedError(LlmResponseError):
    """Sortie structurée **tronquée** : le plafond `max_tokens` a été atteint.

    La réponse est incomplète : la « sauver » (extraction du premier objet JSON
    équilibré) produirait un verdict faux, silencieusement accepté — elle est donc
    refusée (invariant 4 : la sortie structurée doit être fiable).

    L'échec est **déterministe** : à requête et température identiques, le backend
    rend la même sortie tronquée. Rejouer la requête à l'identique est donc du
    temps perdu (mesuré : 90 s par tentative sur le rôle `analyst`, pré-passe
    w009, 21/10) ; le remède est de **changer la requête** (couper la trace de
    raisonnement, resserrer la demande) — à la charge de l'appelant, qui porte
    la clé d'idempotence du repli (`complete_resilient`).

    L'erreur porte l'usage, la latence et la sortie brute de la tentative : sans
    eux, l'échec reste inexpliqué (0 token journalisé) — invariant 9 (provenance
    complète).
    """

    def __init__(
        self,
        message: str,
        *,
        usage: Usage | None = None,
        raw: str | None = None,
        latency_ms: int = 0,
    ) -> None:
        super().__init__(message)
        self.usage = usage
        self.raw = raw
        self.latency_ms = latency_ms


class LlmSchemaError(LlmResponseError):
    """Sortie structurée **dégradée** : JSON absent ou non conforme au schéma.

    Symptôme de longueur sur les longues listes imbriquées (D-J15/D-J16 :
    `issues` stringifyé, listes tronquées/malformées sur les lots de 25 avec
    des modèles flash) — un lot plus court rend souvent une sortie exploitable.
    Contrairement aux pannes d'infrastructure normalisées en `LlmResponseError`
    (auth/crédits, `SDK : …`, réponse vide) ou aux refus structurels
    (`JsonSchemaUnsupported`, `ReasoningMandatory`), elle est donc **éligible
    à la division de lot** côté juge (`judge_window`) ; un singleton qui la
    reproduit lève telle quelle (défaillance réelle du modèle, jamais masquée).
    """


class JsonSchemaUnsupported(LlmResponseError):
    """Le backend refuse le champ `response_format: json_schema`.

    Dégradation de **livraison**, pas de contrat : la passerelle repasse alors sur
    le transport function calling (`tools` + `tool_choice`) pour le reste du run.
    Un backend qui ne connaît pas `response_format` n'est pas un backend cassé —
    mais un modèle qui ne sait pas émettre de *tool call* l'est (il écrit l'appel
    en texte, boucle sans s'arrêter et sature le contexte).
    """


class ReasoningMandatory(LlmResponseError):
    """Le backend **exige** le raisonnement et refuse qu'on le coupe.

    Certains endpoints l'imposent (mesuré sur OpenRouter : `minimax/minimax-m3.1-flash`,
    `z-ai/glm-5.3` → 400 « Reasoning is mandatory for this endpoint and cannot be
    disabled »). Un rôle configuré en `thinking: false` (le repli « sans trace » de
    l'`analyst`, le `judge`…) ne peut donc pas être servi sur ces modèles.

    Le refus est **structurel** : rejouer la requête à l'identique échouerait de
    même. La passeuse relâche alors le levier — elle renvoie la requête **avec**
    le raisonnement, plutôt que de faire échouer l'appel — et le signale
    (invariant 9 : la ligne journalisée porte la trace de la dégradation).
    """


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    reasoning_tokens: int = 0


@dataclass(frozen=True)
class CallContext:
    """Provenance optionnelle et immuable d'un appel LLM (invariant 9).

    Porte l'unite de travail (`job_id`, `chapter_id`, `window_id`) et, pour une
    passe de juge, `pass_index`, `judge_passes`, `batch_index` ainsi que la
    raison du mode renforce (`hard_window_reason`). Tous les champs sont
    nullables : un appel hors pipeline laisse la provenance absente plutot que
    d'inventer une valeur. Aucun texte brut, aucun secret.

    Le contexte est fige ; le juge en derive un contexte par passe avec
    `dataclasses.replace` au lieu de muter un etat partage.
    """

    job_id: int | None = None
    chapter_id: str | None = None
    window_id: str | None = None
    pass_index: int | None = None
    judge_passes: int | None = None
    batch_index: int | None = None
    hard_window_reason: str | None = None

    def as_fields(self) -> dict[str, Any]:
        """Champs de colonne `llm_calls` correspondants (toujours complets)."""
        return {
            "job_id": self.job_id,
            "chapter_id": self.chapter_id,
            "window_id": self.window_id,
            "pass_index": self.pass_index,
            "judge_passes": self.judge_passes,
            "batch_index": self.batch_index,
            "hard_window_reason": self.hard_window_reason,
        }


def _debug_serialize(value: Any) -> str:
    """Serialisation JSON compacte et stable utilisee pour les tailles UTF-8.

    Les tailles stockees sont les longueurs d'octets de **cette** serialisation,
    pour les requetes (objet JSON) comme pour les reponses (texte deja stocke).
    """
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _debug_bytes(text: str) -> int:
    return len(text.encode("utf-8"))


@dataclass
class DebugCapture:
    """Capture opt-in d'un appel LLM (`llm_debug_payloads`).

    Mutable et propre a un appel : le corps effectivement envoye peut changer
    lors d'un repli de transport (`json_schema` -> `tool_calls`, raisonnement
    obligatoire), la derniere requete emise est celle qui est conservee.
    Aucun secret : le corps ne porte ni cle API ni en-tete d'authentification.
    """

    request_payload: dict[str, Any] | None = None
    request_bytes: int | None = None
    response_payload: str | None = None
    response_bytes: int | None = None
    thinking: dict[str, Any] | None = None

    def record_request(self, body: dict[str, Any]) -> None:
        self.request_payload = body
        self.request_bytes = _debug_bytes(_debug_serialize(body))
        self.thinking = {
            key: body[key] for key in ("thinking", "reasoning_effort") if key in body
        }

    def record_response(self, text: str) -> None:
        self.response_payload = text
        self.response_bytes = _debug_bytes(text)


def debug_fields(capture: DebugCapture | None) -> dict[str, Any]:
    """Champs de debug a passer a `log_llm_call` (vides si desactive)."""
    if capture is None:
        return {}
    return {
        "request_payload": capture.request_payload,
        "response_payload": capture.response_payload,
        "request_bytes": capture.request_bytes,
        "response_bytes": capture.response_bytes,
        "thinking": capture.thinking,
    }


# Transport injectable : (modèle, params SDK) -> (contenu, usage, latence, coût).
# Permet de stubber la passerelle dans les tests sans réseau ; le chemin réel
# passe par `litellm.acompletion` / `litellm.aresponses` (D-M5). Le coût du stub
# est fourni tel quel (le chemin réel calcule le coût comme ci-dessous) ;
# `None` signifie « coût inconnu » — jamais un 0 silencieux.
Transport = Callable[[str, dict[str, Any]], Awaitable[tuple[str, Usage, int, float | None]]]

# Cache de spéc de tool par (schéma, rôle) : la génération du schéma strict est
# pure et dépend seulement du modèle pydantic ; elle est coûteuse, à ne pas refaire
# à chaque appel.
_TOOL_CACHE: dict[tuple[type[BaseModel], str], dict[str, Any]] = {}

# Cache de `response_format` (json_schema) par (schéma, rôle) — même clé, même
# raisonnement : la génération du schéma strict est pure.
_JSON_SCHEMA_CACHE: dict[tuple[type[BaseModel], str], dict[str, Any]] = {}


def tool_for(schema: type[BaseModel], role: str) -> dict[str, Any]:
    key = (schema, role)
    tool = _TOOL_CACHE.get(key)
    if tool is None:
        tool = build_tool(schema, role)
        _TOOL_CACHE[key] = tool
    return tool


def json_schema_for(schema: type[BaseModel], role: str) -> dict[str, Any]:
    """Champ `response_format` (json_schema) d'un rôle — même schéma strict que le tool."""
    key = (schema, role)
    response = _JSON_SCHEMA_CACHE.get(key)
    if response is None:
        response = build_json_schema_response(schema, role)
        _JSON_SCHEMA_CACHE[key] = response
    return response


def idempotency_key(*parts: str) -> str:
    """Clé d'idempotence stable calculée sur des IDs et versions (jamais de texte brut)."""
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def prompt_fingerprint(*texts: str) -> str:
    """Empreinte de **contenu** d'un prompt effectif — digest, jamais le texte brut.

    Entre dans les clés d'idempotence des étapes à prompt fichier : un fichier de
    `prompts/{version}/` peut être édité en place sous la même étiquette de
    version, et une réponse issue de l'ancien prompt ne doit pas être rejouée
    (invariant 6). Patron du digest de `chapter_rule_idempotency_key` et de
    `_seeds_digest` (amorces du juge) : la convention « pas d'édition
    silencieuse » d'une version livrée redevient mécaniquement vérifiable.
    """
    payload = json.dumps(list(texts), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


#: Longueur maximale du détail de rejet reporté dans un repli : assez pour citer
#: le champ fautif et la valeur refusée, jamais la réponse entière.
_REJECTION_DETAIL_CHARS = 600


#: Gabarit de la mention de rejet : constante versionnée par son empreinte, qui
#: entre dans la clé d'idempotence des replis (toute édition re-joue l'étape).
_REJECTION_TEMPLATE = (
    "\n\nTa réponse précédente a été rejetée à la validation : {detail}\n"
    "Corrige ce point précisément : la nouvelle réponse doit être conforme au schéma, "
    "chaque champ d'énumération prenant la valeur littérale exacte du schéma."
)


def _rejection_note(exc: LlmResponseError) -> tuple[str, str]:
    """Mention du rejet réel et empreinte (gabarit + détail) pour la clé du repli."""
    detail = str(exc).strip()[:_REJECTION_DETAIL_CHARS]
    note = _REJECTION_TEMPLATE.format(detail=detail)
    return note, prompt_fingerprint(_REJECTION_TEMPLATE, detail)


def _append_rejection(
    messages: list[dict[str, str]], note: str
) -> list[dict[str, str]]:
    """Copie les messages du plan en ajoutant `note` au dernier — jamais de mutation du plan.

    Les `CallPlan` sont partagés entre tentatives (le même plan de réparation
    peut être rejoué) : le message enrichi est une copie.
    """
    if not messages:
        return [{"role": "user", "content": note.lstrip()}]
    enriched = [dict(message) for message in messages]
    enriched[-1]["content"] = enriched[-1].get("content", "") + note
    return enriched


def _is_unsupported_json_schema(status: int, text: str) -> bool:
    """Le backend refuse-t-il le champ `response_format: json_schema` ?

    Réponse 4xx **et** corps mentionnant le champ (`response_format`) ou le type
    de réponse (`json_schema`). Un 5xx n'est jamais un refus de champ : il signale
    une panne du backend — ou un débordement de contexte (« context size has been
    exceeded ») — pas une dégradation de transport.
    """
    if status not in (400, 404, 405, 415, 422):
        return False
    lowered = text.lower()
    return "response_format" in lowered or "json_schema" in lowered


def _is_mandatory_reasoning(status: int, text: str) -> bool:
    """Le backend refuse-t-il de **couper** le raisonnement demandé ?

    Certains endpoints l'exigent (mesuré sur OpenRouter : `minimax/minimax-m3.1-flash`,
    `z-ai/glm-5.3` → 400 « Reasoning is mandatory for this endpoint and cannot be
    disabled »). Un rôle en `thinking: false` (le repli « sans trace » de
    l'`analyst`, le `judge`…) ne peut donc pas être servi sur ces modèles : le
    refus est **structurel**, pas transitoire — rejouer la même requête échouerait
    à l'identique.

    Le signal est le refus explicite du backend (« reasoning is mandatory »,
    « cannot be disabled »), pas le seul code HTTP : un 400 est aussi le refus
    d'un schéma JSON ou d'un champ inconnu.
    """
    if status not in (400, 409, 422):
        return False
    lowered = text.lower()
    return "reasoning is mandatory" in lowered or "cannot be disabled" in lowered


#: Statuts HTTP transitoires qui meritent une nouvelle tentative applicative.
_RETRYABLE_STATUSES = frozenset({408, 409, 425, 429, 500, 502, 503, 504, 529})

#: Indices de message de transport : un echec de connexion ou de timeout est
#: transitoire meme sans code HTTP.
_CONNECTION_TOKENS = ("connection", "timeout", "timed out")


def _exception_status(exc: BaseException) -> int | None:
    """Code HTTP porte par une exception SDK, ou `None`."""
    status = getattr(exc, "status_code", None)
    if isinstance(status, bool):
        return None
    if isinstance(status, int):
        return status
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if isinstance(status, bool):
        return None
    return status if isinstance(status, int) else None


def _is_connection_or_timeout(exc: BaseException) -> bool:
    """L'exception designe-t-elle une panne de connexion ou un timeout ?"""
    name = type(exc).__name__.lower()
    text = str(exc).lower()
    return any(token in name or token in text for token in _CONNECTION_TOKENS)


def _is_retryable_transport_error(exc: BaseException) -> bool:
    """Seules les pannes transitoires sont rejouees (D-M25 revise).

    Ne sont **jamais** rejouees : les sorties inexploitables et refus
    structurels (`LlmResponseError` et ses sous-classes), les erreurs
    d'authentification, un depassement de budget et une annulation.
    """
    if isinstance(exc, (LlmResponseError, BudgetExceeded, asyncio.CancelledError)):
        return False
    if _is_auth_failure(exc):
        return False
    status = _exception_status(exc)
    if status is not None:
        # Un code HTTP tranche : seuls les statuts transitoires listes sont
        # rejoues. Un 400/401/403/404/422 n'est jamais rejoue, meme si son
        # message contient par accident "timeout" ou "connection".
        return status in _RETRYABLE_STATUSES
    return _is_connection_or_timeout(exc)


def _exception_headers(exc: BaseException) -> Mapping[str, Any] | None:
    """En-tetes HTTP portes par une exception SDK (formes courantes), ou `None`."""
    response = getattr(exc, "response", None)
    candidates = (
        getattr(response, "headers", None),
        getattr(exc, "headers", None),
        getattr(exc, "litellm_response_headers", None),
    )
    for headers in candidates:
        if headers is not None and hasattr(headers, "items"):
            return cast(Mapping[str, Any], headers)
    return None


def _retry_after_seconds(exc: BaseException, *, now: float) -> float | None:
    """`Retry-After` (secondes ou date HTTP) d'une exception, ou `None`.

    La date HTTP est convertie relativement a `now` (horloge epoch injectable).
    Une valeur negative ou illisible est ignoree.
    """
    headers = _exception_headers(exc)
    if headers is None:
        return None
    raw: Any = None
    for key, value in headers.items():
        if str(key).strip().lower() == "retry-after":
            raw = value
            break
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, when.timestamp() - now)


def _relax_reasoning(body: dict[str, Any]) -> dict[str, Any] | None:
    """Requête dont le levier de raisonnement est relâché (le backend l'exige).
    Retire le **kill-switch** `thinking: {"type": "disabled"}` : le backend
    refuse qu'on coupe la pensée, la requête est donc servie **avec** la pensée
    (dégradation de livraison assumée, `ReasoningMandatory`). L'effort et le
    budget demandés sont conservés : seul le veto « pas de pensée » est levé.

    `None` si la requête ne demandait pas de couper la pensée : le refus du
    backend ne serait alors pas imputable à ce levier (le cas est remonté tel
    quel).
    """
    thinking = body.get("thinking")
    if not isinstance(thinking, dict) or thinking.get("type") != "disabled":
        return None
    relaxed = dict(body)
    relaxed.pop("thinking", None)
    return relaxed


def _schema_present(body: dict[str, Any]) -> bool:
    """Le corps porte-t-il une sortie **contrainte par un schéma** ?

    `tools` (function calling) ou `response_format: json_schema` : le décodeur est
    contraint, la sortie doit être un JSON conforme. Le mode `json_object` (chemin
    texte) n'est pas contraint : le JSON y est libre.
    """
    if "tools" in body:
        return True
    response_format = body.get("response_format")
    return isinstance(response_format, dict) and response_format.get("type") == "json_schema"


def _response_content(message: dict[str, Any], *, structured: bool) -> str:
    """Contenu exploitable d'un message assistant (voie HTTP).

    Sortie structurée : on retient le premier champ *exploitable* (arguments du
    *tool call*, `content`, `reasoning`) — pas le premier présent. Sortie texte :
    le premier champ non vide.
    """
    if structured:
        return select_json_content(message_candidates(message))
    return message_content(message)


def parse_completion(
    data: dict[str, Any], *, structured: bool, latency_ms: int, cost: float | None
) -> tuple[str, Usage, int, float | None]:
    """Normalise une réponse backend (chat ou Responses) → contenu, usage, latence, coût.

    Tout défaut (sans choices, message illisible, réponse vide) est normalisé en
    `LlmResponseError`. Une sortie **structurée** tronquée (`finish_reason:
    length`) est refusée (`LlmTruncatedError`) : la « sauver » produirait un
    verdict faux, silencieusement accepté — échec déterministe, jamais rejoué à
    l'identique. En sortie texte, la troncature est légitime : le texte est rendu
    tel quel. Les compteurs d'usage à `null` dégradent à 0 (jamais d'exception).
    """
    choices = data.get("choices")
    if isinstance(choices, list) and choices:
        first = choices[0]
        message = first.get("message") if isinstance(first, dict) else None
        if not isinstance(message, dict):
            raise LlmResponseError(f"réponse sans message : {str(data)[:300]}")
        if structured and first.get("finish_reason") == "length":
            raise LlmTruncatedError(
                "réponse structurée tronquée (plafond max_tokens atteint) : "
                "la sortie n'est pas une instance complète du schéma",
                usage=parse_usage(data.get("usage")),
                raw=_response_content(message, structured=structured),
                latency_ms=latency_ms,
            )
        content = _response_content(message, structured=structured)
    else:
        # Réponse API Responses (`output` : items) : premier texte exploitable.
        content = _responses_output_text(data, structured=structured)
    if not content or not content.strip():
        raise LlmResponseError(f"réponse vide : {str(data)[:300]}")
    return content, parse_usage(data.get("usage")), latency_ms, cost


def _is_openrouter(conn: BackendConn) -> bool:
    """Le backend est-il OpenRouter ? (mapping transport du kill-switch, sonde 01/11).

    Le test porte sur le **hote** exact (`openrouter.ai` ou un sous-domaine
    `*.openrouter.ai`), pas sur une sous-chaine : un hote trompeur comme
    `openrouter.ai.evil.example` ne doit jamais recevoir la politique de
    collecte ni les leviers specifiques OpenRouter.
    """
    host = urlsplit(conn.base_url or "").hostname or ""
    return host == "openrouter.ai" or host.endswith(".openrouter.ai")


def _uses_responses_api(conn: BackendConn) -> bool:
    """Le backend parle-t-il le protocole OpenAI **Responses** (§0.6) ?

    Le `protocol` stocké est la source de vérité ; l'heuristique
    provider/base_url ne s'applique qu'aux connexions historiques sans
    protocole déclaré.
    """
    if conn.protocol:
        return conn.protocol == "openai_responses"
    return "responses" in (conn.provider or "") or conn.base_url.endswith("/responses")


def _wire_model(model: str) -> str:
    """Identifiant côté SDK : forcer la voie OpenAI-compatible (`openai/…`).

    Nos backends sont des passerelles OpenAI-compatible (`base_url`, D-M5) :
    l'identifiant enregistré doit partir **tel quel** vers cet endpoint. Sans
    préfixe, le SDK tente d'en déduire le provider depuis le nom — un modèle
    qu'il ne connaît pas (`xiaomi/mimo-v2.6-flash`) lève « LLM Provider NOT
    provided » **avant** d'appeler, et un nom à préfixe connu
    (`anthropic/claude-…`) partirait vers le provider natif au lieu de notre
    passerelle. Le SDK retire exactement le préfixe `openai/` avant l'envoi :
    l'identifiant reste intact, segment initial compris (un id `openai/gpt-4o`
    sur un backend maison reste `openai/gpt-4o` sur le fil).
    """
    return f"openai/{model}"


def _card_has_positive_cost(card: dict[str, Any]) -> bool:
    """La carte du SDK porte-t-elle un cout strictement positif (entree ou sortie) ?"""
    for key in ("input_cost_per_mtok", "output_cost_per_mtok"):
        value = card.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            return True
    return False


def unpriced_role_models(models: ModelsConfig) -> tuple[tuple[str, str], ...]:
    """Roles dont le modele a un cout inconnu ou nul dans la carte du SDK.

    Un modele absent de `model_cost` (local, recent) est compte a 0 $ (D-M22) :
    le plafond USD ne peut alors jamais se declencher. Cette lecture sert au
    seul avertissement du garde budget, jamais a arreter un run.
    """
    unpriced: list[tuple[str, str]] = []
    for role in sorted(models.roles):
        model = models.roles[role].model
        card = sdk_model_card(model)
        if card is None or not _card_has_positive_cost(card):
            unpriced.append((role, model))
    return tuple(unpriced)


def _is_auth_failure(exc: BaseException) -> bool:
    """Échec d'authentification : refus de credentials ou 401 côté endpoint."""
    name = type(exc).__name__
    text = str(exc)
    return (
        "Authentication" in name
        or "Missing Authentication" in text
        or "invalid api key" in text.lower()
        or "invalid_api_key" in text.lower()
        or "unauthorized" in text.lower()
    )


def _auth_report(target: BackendConn) -> str:
    """Dit **exactement** quel matériel d'authentification a été envoyé.

    Empreinte seule, jamais la clé (D-M11). Un en-tête personnalisé
    `Authorization` **remplace** la clé API calculée par le SDK — le signaler
    évite de chercher la panne côté endpoint (« Missing Authentication header »
    avec une clé pourtant configurée).
    """
    from factory.llm import secrets as _sec

    if target.api_key:
        sent = f"clé API du backend envoyée (empreinte {_sec.hint(target.api_key)})"
    else:
        sent = "aucune clé API configurée sur le backend"
    auth_headers = sorted(
        key for key in (target.extra_headers or {}) if key.strip().lower() == "authorization"
    )
    if auth_headers:
        sent += f" ; en-tête personnalisé « {auth_headers[0]} » envoyé (il remplace la clé API)"
    who = f" « {target.name} »" if target.name else ""
    return f"{sent} — backend{who}, vérifiez la clé et le format attendu sur l'écran Backends"


def _responses_output_text(data: dict[str, Any], *, structured: bool) -> str:
    """Contenu exploitable d'une réponse API Responses (`output` : items).

    Même logique que la voie chat : premier champ *exploitable*. Surface SDK
    exacte encore à valider sur un fournisseur réel (§14.1) : le parsing reste
    conservateur (`LlmResponseError` si rien n'est exploitable).
    """
    output = data.get("output")
    if not isinstance(output, list):
        output_text = data.get("output_text")
        return output_text if isinstance(output_text, str) else ""
    parts: list[str] = []
    for item in output:
        if not isinstance(item, dict):
            continue
        item_type = item.get("type")
        if item_type == "message":
            content = item.get("content")
            if isinstance(content, list):
                for piece in content:
                    if isinstance(piece, dict) and isinstance(piece.get("text"), str):
                        parts.append(piece["text"])
        elif isinstance(item.get("text"), str):
            parts.append(item["text"])
        elif item_type in ("function_call", "custom_tool_call") and isinstance(
            item.get("arguments"), str
        ):
            parts.append(item["arguments"])
    if structured:
        return select_json_content(parts)
    return message_content({"content": "\n".join(parts)})


def _request_temperature(
    model: str, temperature: float, thinking: dict[str, Any] | None
) -> float:
    """Température réellement émissible : contrainte des modèles raisonnants GPT-5+.

    Vérifié fournisseur réel (30/10, D-J1) : `openai/gpt-6.1-sol` — comme toute
    la famille GPT-5/o-series mappée par le SDK — n'accepte `temperature` qu'à
    **1** tant que le raisonnement est actif (`UnsupportedParamsError` sinon) ;
    `reasoning_effort="none"` explicite ou le kill-switch `thinking: false`
    lèvent la contrainte. Le régime natif de ces modèles est `temperature=1` :
    la variation entre passes est celle que l'agrégation C2.1 attend. Hors
    famille, la température demandée part telle quelle. Prédicat emprunté au
    SDK (le routeur de mapping lui-même) : la signature est surveillée, un
    changement SDK casse visiblement ici et nulle part ailleurs.
    """
    if temperature == 1.0:
        return temperature
    if thinking and thinking.get("thinking") == {"type": "disabled"}:
        return temperature
    if thinking and thinking.get("reasoning_effort") == "none":
        return temperature
    try:
        from litellm.llms.openai.chat.gpt_5_transformation import OpenAIGPT5Config
    except Exception:  # pragma: no cover — signature SDK : la requête part telle quelle
        return temperature
    try:
        if OpenAIGPT5Config.is_model_gpt_5_model(model=model):
            return 1.0
    except Exception:  # pragma: no cover — idem
        pass
    return temperature


def thinking_params(role: RoleConfig) -> dict[str, Any]:
    """Leviers de raisonnement **natifs** du SDK, par requête (D-M21, annexe 1c).

    Plus de dialecte maison (`metadata.enable_thinking`, objet `reasoning`) :
    le SDK mappe les leviers OpenAI vers chaque provider — `thinking` (objet,
    bascule / budget de tokens) et `reasoning_effort` (palier). Les valeurs
    partent **telles quelles** (annexe 3) : pas de traduction de vocabulaire.

    - `thinking: false` → `{"type": "disabled"}` (kill-switch opérateur) ;
    - `reasoning_budget` → `{"type": "enabled", "budget_tokens": n}` (profil
      `budget_tokens`, D-M16) ;
    - `reasoning_effort` → `reasoning_effort=<palier>` (profil `effort`) ;
    - `thinking: true` seul → aucun levier : le provider garde son défaut.

    Un rôle sans réglage n'envoie aucun paramètre. Pour un modèle local qui
    attend un en-tête ou un paramètre spécifique, l'admin utilise
    `extra_headers` du backend (D-M21) : la config propre à chaque modèle est
    sa responsabilité.
    """
    params: dict[str, Any] = {}
    if role.reasoning_budget is not None:
        params["thinking"] = {"type": "enabled", "budget_tokens": role.reasoning_budget}
    elif role.thinking is False:
        params["thinking"] = {"type": "disabled"}
    if role.reasoning_effort is not None:
        params["reasoning_effort"] = role.reasoning_effort
    return params


def _cost_number(value: Any) -> float | None:
    """Nombre de coût exploitable, ou `None` (booléens et chaînes illisibles exclus)."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _usage_cost(usage: Any) -> float | None:
    """Coût explicite porté par un `usage` (objet SDK ou dict brut).

    OpenRouter expose le montant réellement facturé dans `usage.cost` ; le
    détail `usage.cost_details` sert de repli quand le total direct manque.
    """
    if usage is None:
        return None
    if isinstance(usage, dict):
        for key in ("cost", "provider_reported_cost_usd"):
            number = _cost_number(usage.get(key))
            if number is not None:
                return number
        details = usage.get("cost_details")
    else:
        for key in ("cost", "provider_reported_cost_usd"):
            number = _cost_number(getattr(usage, key, None))
            if number is not None:
                return number
        details = getattr(usage, "cost_details", None)
    if isinstance(details, dict):
        for key in ("total", "total_cost", "cost", "upstream_inference_cost"):
            number = _cost_number(details.get(key))
            if number is not None:
                return number
    return None


def _hidden_params_costs(response: Any) -> float | None:
    """Coût rangé par le SDK dans les paramètres cachés de la réponse.

    Les transformations OpenRouter écrivent le coût du provider dans
    `_hidden_params["additional_headers"]["llm_provider-x-litellm-response-cost"]`
    (chat et Responses) — c'est la source que `completion_cost` consulte avant
    sa carte de tarifs.
    """
    for attribute in ("_hidden_params", "hidden_params"):
        hidden = getattr(response, attribute, None)
        if not isinstance(hidden, dict):
            continue
        direct = _cost_number(hidden.get("response_cost"))
        if direct is not None:
            return direct
        headers = hidden.get("additional_headers")
        if isinstance(headers, dict):
            number = _cost_number(headers.get("llm_provider-x-litellm-response-cost"))
            if number is not None:
                return number
    return None


def provider_reported_cost(response: Any) -> float | None:
    """Coût explicite du provider (OpenRouter `usage.cost` / paramètres cachés), ou `None`."""
    number = _usage_cost(getattr(response, "usage", None))
    if number is not None:
        return number
    if isinstance(response, dict):
        number = _usage_cost(response.get("usage"))
        if number is not None:
            return number
    else:
        dump = getattr(response, "model_dump", None)
        if callable(dump):
            try:
                data = dump(mode="json")
            except Exception:  # noqa: BLE001 — forme inattendue : on passe aux paramètres cachés
                data = None
            if isinstance(data, dict):
                number = _usage_cost(data.get("usage"))
                if number is not None:
                    return number
    return _hidden_params_costs(response)


def sdk_cost(model: str, response: Any) -> float | None:
    """Coût (USD) d'une réponse, ou `None` quand il est **inconnu**.

    Ordre de résolution :
    1. coût explicite du provider (`usage.cost` / `cost_details` / paramètres
       cachés) — c'est le montant réellement facturé ;
    2. carte de tarifs du SDK (`litellm.completion_cost`) interrogée avec
       l'identifiant **d'origine** du provider (pas le `openai/…` forcé sur le
       fil), pour que l'entrée de catalogue soit trouvée ;
    3. `None` : coût inconnu, jamais un 0 silencieux (le budget USD ne peut
       alors pas compter cet appel, ce qui est signalé une fois par run).

    Le coût n'entre dans aucune clé d'idempotence (invariant 6).
    """
    explicit = provider_reported_cost(response)
    if explicit is not None:
        return explicit
    try:
        return float(litellm.completion_cost(completion_response=response, model=model))
    except Exception:  # noqa: BLE001 — hors carte ou usage absent : coût inconnu
        return None



def parse_content(content: str | dict[str, Any], schema: type[BaseModel] | None) -> object:
    """Valide la sortie LLM contre `schema` (objet JSON strict), ou la renvoie telle quelle.

    Partagé par la passerelle synchrone et le client batch (invariant 9 : même
    parsing, même journalisation, quelle que soit la voie d'appel).
    """
    if schema is None:
        if isinstance(content, dict):
            raise LlmResponseError("payload dict sans schéma")
        return content
    if isinstance(content, dict):
        data = content
    else:
        try:
            data = extract_json(content)
        except NoJsonError as exc:
            raise LlmSchemaError(f"aucun JSON exploitable : {exc}") from exc
    if not isinstance(data, dict):
        raise LlmSchemaError(f"schéma non conforme : objet JSON attendu, obtenu {type(data).__name__}")
    try:
        return schema.model_validate(data)
    except ValidationError as exc:
        raise LlmSchemaError(f"schéma non conforme : {exc}") from exc


def _token_count(value: Any) -> int:
    """Compteur de tokens tolérant : `null` / non numérique / négatif → 0.

    Les backends exposent parfois des champs `*_tokens` à `null` (usage partiel) :
    un compteur manquant ne doit jamais faire échouer le parsing d'une réponse
    valide ni faire fuir une exception hors de la boucle de retry.
    """
    if isinstance(value, bool):
        return 0
    try:
        count = int(value)
    except (TypeError, ValueError):
        return 0
    return max(count, 0)


def parse_usage(data: Any) -> Usage:
    """Usage d'une réponse backend : champs absents ou à `null` dégradés à 0.

    Jamais d'exception (les détails `*_tokens_details` non objets sont ignorés) :
    le parsing de l'usage ne doit jamais tuer un appel par ailleurs valide.
    """
    if not isinstance(data, dict):
        return Usage()
    prompt_details = data.get("prompt_tokens_details")
    completion_details = data.get("completion_tokens_details")
    if not isinstance(prompt_details, dict):
        prompt_details = {}
    if not isinstance(completion_details, dict):
        completion_details = {}
    return Usage(
        input_tokens=_token_count(data.get("prompt_tokens")),
        output_tokens=_token_count(data.get("completion_tokens")),
        cached_tokens=_token_count(prompt_details.get("cached_tokens")),
        reasoning_tokens=_token_count(completion_details.get("reasoning_tokens")),
    )


async def log_llm_call(
    *,
    session: AsyncSession,
    run_id: str | None,
    role: str,
    model: str,
    prompt_version: str | None,
    usage: Usage,
    cost: float | None,
    idempotency_key: str,
    payload_ref: str | None,
    latency_ms: int,
    status: str,
    bible_version: int | None = None,
    backend_id: str | None = None,
    request_payload: dict[str, Any] | None = None,
    response_payload: str | None = None,
    request_bytes: int | None = None,
    response_bytes: int | None = None,
    thinking: dict[str, Any] | None = None,
    call_context: CallContext | None = None,
) -> LlmCall:
    """Journalise un appel LLM (invariant 9) : partagé synchrone / batch.

    `bible_version` (invariant 2/9) : version de bible effective au moment de
    l'appel ; `None` pour les appels hors bible (pré-passe amont, calibrage).
    `backend_id` : quel backend a servi (provenance multi-backend, D-M1).
    `cost=None` (coût inconnu) est stocké à 0 — l'avertissement une fois par run
    est émis par le garde budget, jamais un 0 silencieux.
    `request_payload`/`response_payload`/... : debug opt-in uniquement
    (`llm_debug_payloads`) ; tous `None` quand le réglage est désactivé.
    `call_context` : provenance optionnelle (job, chapitre, fenetre, passe de
    juge) ; absente = colonnes `NULL`, jamais une valeur inventee.
    """
    provenance = call_context.as_fields() if call_context is not None else {}
    call = LlmCall(
        run_id=run_id,
        role=role,
        model=model,
        backend_id=backend_id,
        prompt_version=prompt_version,
        bible_version=bible_version,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cached_tokens=usage.cached_tokens,
        reasoning_tokens=usage.reasoning_tokens,
        latency_ms=latency_ms,
        cost_usd=0.0 if cost is None else cost,
        idempotency_key=idempotency_key,
        payload_ref=payload_ref,
        status=status,
        request_payload=request_payload,
        response_payload=response_payload,
        request_bytes=request_bytes,
        response_bytes=response_bytes,
        thinking=thinking,
        **provenance,
    )
    session.add(call)
    await session.flush()
    return call


async def find_llm_call(session: AsyncSession, idempotency_key: str) -> LlmCall | None:
    """Recherche une ligne `llm_calls` par clé d'idempotence.

    Partagé par la passerelle synchrone et le client batch : une seule définition de la
    sémantique de reprise (toute évolution ne peut pas diverger entre les deux voies
    d'appel). Les tentatives échouées sont journalisées `status="error"` (invariant 9) ;
    la préférence va à la ligne `ok` : un échec antérieur n'est jamais un cache, il est
    retenté ; un succès antérieur est repris même si une ligne d'erreur partage la clé.
    """
    result = await session.execute(
        select(LlmCall)
        .where(LlmCall.idempotency_key == idempotency_key)
        .order_by((LlmCall.status == "ok").desc(), LlmCall.id)
        .limit(1)
    )
    return result.scalars().one_or_none()


async def find_llm_call_errors(
    session: AsyncSession, idempotency_key: str, *, max_rows: int = 20
) -> list[LlmCall]:
    """Erreurs récentes avec artefact, de la plus récente à la plus ancienne.

    Utilisé par les reprises déterministes : une ancienne panne ou un artefact
    historique sans type ne doit pas masquer une troncature journalisée ensuite.
    La sonde reste bornée même si la clé accumule les échecs au fil des reprises.
    """
    result = await session.execute(
        select(LlmCall)
        .where(
            LlmCall.idempotency_key == idempotency_key,
            LlmCall.status == "error",
            LlmCall.payload_ref.is_not(None),
        )
        .order_by(LlmCall.id.desc())
        .limit(max_rows)
    )
    return list(result.scalars().all())


async def role_usage(
    session: AsyncSession, *, run_id: str | Sequence[str], role: str
) -> tuple[int, float]:
    """Appels distincts et coût (USD) d'un rôle dans un ou plusieurs runs — lecture `llm_calls`.

    Compteur d'ablation (seconde chance, décision de conception `docs/rapport.md`
    §6) : le nombre d'appels est compté sur les clés d'idempotence **distinctes**
    (une tentative = une clé, les retries et le repli de disponibilité partagent
    la clé), le coût somme toutes les lignes du rôle — invariant 9 : chaque appel
    est journalisé avec son rôle et son coût.

    `run_id` accepte une séquence de runs : un même travail journalise ses
    appels de seconde chance sous `translate-{work_id}` (passe arc) **et**
    `seam-{work_id}` (couture M4) — les trois compteurs d'ablation doivent
    couvrir la même population.
    """
    run_clause = (
        LlmCall.run_id == run_id if isinstance(run_id, str) else LlmCall.run_id.in_(run_id)
    )
    row = (
        await session.execute(
            select(
                func.count(func.distinct(LlmCall.idempotency_key)),
                func.coalesce(func.sum(LlmCall.cost_usd), 0.0),
            ).where(run_clause, LlmCall.role == role)
        )
    ).one()
    return int(row[0]), float(row[1])


class AttemptJournal:
    """Journalisation des tentatives d'un appel (§5.2, invariant 9).

    Les retries sont **applicatifs** (D-M25 revise) : chaque tentative
    echouee est journalisee par le callback d'echec branche ci-dessous - la
    ligne `error` porte l'usage et la sortie brute quand l'appel les a
    produits. Le token `factory_attempt` porte par les `metadata` du SDK relie
    la callback a son appel ; la `session` (objets jamais serialises par le
    SDK) vit dans le registre, pas dans les metadonnees.

    Chemin stub (tests, `transport` injecte) : aucun callback ne se declenche -
    le client journalise alors lui-meme l'issue (`log_failure`).
    """

    registry: dict[str, AttemptJournal] = {}

    def __init__(
        self,
        *,
        session: AsyncSession,
        run_id: str | None,
        role: str,
        model: str,
        prompt_version: str | None,
        idempotency_key: str,
        bible_version: int | None,
        backend_id: str | None,
        call_context: CallContext | None = None,
    ) -> None:
        self.id = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()[:16]
        self._session = session
        fields: dict[str, Any] = {
            "run_id": run_id,
            "role": role,
            "model": model,
            "prompt_version": prompt_version,
            "idempotency_key": idempotency_key,
            "bible_version": bible_version,
            "backend_id": backend_id,
        }
        if call_context is not None:
            fields.update(call_context.as_fields())
        self._fields = fields
        self.logged_attempts = 0
        # Capture de debug partagee avec `_complete` : un echec SDK journalise
        # par la callback reste une ligne `error` (invariant 9), elle doit donc
        # porter la requete et le texte d'erreur comme la ligne d'issue.
        self.capture: DebugCapture | None = None
        self._last_call: LlmCall | None = None
        AttemptJournal.registry[self.id] = self

    def log_attempt(self, exc: Exception) -> None:
        """Une tentative SDK échouée (callback) → une ligne `error` (non flushée)."""
        usage = getattr(exc, "usage", None) or Usage()
        if self.capture is not None:
            # Le texte de la tentative la plus recente est le plus utile ; la
            # requete a deja ete enregistree par `_send_request`.
            self.capture.record_response(str(exc))
        call = LlmCall(
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cached_tokens=usage.cached_tokens,
            reasoning_tokens=usage.reasoning_tokens,
            latency_ms=int(getattr(exc, "latency_ms", 0) or 0),
            cost_usd=0.0,
            payload_ref=None,
            status="error",
            **debug_fields(self.capture),
            **self._fields,
        )
        self._session.add(call)
        self._last_call = call
        self.logged_attempts += 1

    def log_failure(
        self,
        exc: Exception,
        *,
        usage: Usage,
        latency_ms: int,
        payload_ref: str | None,
        request_payload: dict[str, Any] | None = None,
        response_payload: str | None = None,
        request_bytes: int | None = None,
        response_bytes: int | None = None,
        thinking: dict[str, Any] | None = None,
    ) -> LlmCall | None:
        """Issue d'échec : journalisée ici **seulement** sans callback (stub)."""
        if self.logged_attempts:
            # La ligne a deja ete creee par la callback SDK ; l'issue finale
            # (texte d'erreur complet) l'enrichit plutot que d'en dupliquer une.
            if self._last_call is not None and self.capture is not None:
                self._last_call.request_payload = self.capture.request_payload
                self._last_call.response_payload = self.capture.response_payload
                self._last_call.request_bytes = self.capture.request_bytes
                self._last_call.response_bytes = self.capture.response_bytes
                self._last_call.thinking = self.capture.thinking
            return self._last_call
        call = LlmCall(
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cached_tokens=usage.cached_tokens,
            reasoning_tokens=usage.reasoning_tokens,
            latency_ms=latency_ms,
            cost_usd=0.0,
            payload_ref=payload_ref,
            status="error",
            request_payload=request_payload,
            response_payload=response_payload,
            request_bytes=request_bytes,
            response_bytes=response_bytes,
            thinking=thinking,
            **self._fields,
        )
        self._session.add(call)
        self.logged_attempts += 1
        return call

    def close(self) -> None:
        AttemptJournal.registry.pop(self.id, None)


def _sdk_failure_callback(*args: Any, **kwargs: Any) -> None:
    """Callback LiteLLM : chaque tentative échouée → ligne `error` (§5.2)."""
    payload = args[0] if args else kwargs
    if not isinstance(payload, dict):
        return
    litellm_params = payload.get("litellm_params")
    metadata = (
        litellm_params.get("metadata")
        if isinstance(litellm_params, dict)
        else payload.get("metadata")
    )
    if not isinstance(metadata, dict):
        return
    journal = AttemptJournal.registry.get(str(metadata.get("factory_attempt", "")))
    if journal is None:
        return
    exc = payload.get("exception")
    journal.log_attempt(exc if isinstance(exc, Exception) else LlmError(str(exc)))


if _sdk_failure_callback not in litellm.failure_callback:
    litellm.failure_callback.append(_sdk_failure_callback)


@dataclass(frozen=True)
class BackendConn:
    """Connexion d'un backend LLM (multi-backend, D-M5) — **jamais** journalisée."""

    provider: str = "openai_compatible"
    base_url: str = ""
    api_key: str = ""
    extra_headers: dict[str, str] | None = None
    timeout_s: float = 600.0
    # Protocole stocké (`llm_backends.protocol`, `openai_chat`/`openai_responses`) :
    # source de vérité du routage chat-vs-Responses. Vide = appel sans backend
    # rattaché (tests, chemins directs) : l'heuristique provider/base_url
    # s'applique alors.
    protocol: str = ""
    # Nom du backend (diagnostics d'erreur uniquement, jamais la clé).
    name: str = ""
    # Seau du limiteur de débit : l'id stable du backend, ou `default:<url>`
    # pour la connexion par défaut. Deux backends distincts ne partagent jamais
    # un seau, même s'ils servent le même modèle.
    bucket_key: str = ""
    # Débit de ce backend (appels/s) : `None` = hérite du défaut de la passerelle,
    # 0 = illimité, > 0 = intervalle minimal strict entre deux émissions.
    rate_limit_per_second: float | None = None


class LlmGateway:
    def __init__(
        self,
        *,
        models: ModelsConfig,
        artifacts: ArtifactStore,
        budget: Budget,
        base_url: str,
        api_key: str = "",
        run_id: str | None = None,
        transport: Transport | None = None,
        json_mode: bool = True,
        limiter: Limiter | None = None,
        rate_limiters: RateLimitRegistry | None = None,
        rate_limit_per_second: float = 0.0,
        timeout: float = 600.0,
        max_attempts: int = 3,
        retry_base_delay_s: float = 1.0,
        retry_max_delay_s: float = 30.0,
        sleep: Sleep | None = None,
        clock: Clock | None = None,
        extra_headers: dict[str, str] | None = None,
        data_collection: Literal["deny", "allow"] | None = None,
        zdr: bool = True,
        debug_payloads: bool = False,
    ) -> None:
        self.models = models
        self.artifacts = artifacts
        self.budget = budget
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.run_id = run_id
        self._transport = transport
        # Debug opt-in du journal (`llm_debug_payloads`) : lu a la construction
        # de la passerelle, donc au prochain job/activite sans redemarrage.
        self.debug_payloads = debug_payloads
        # Politique OpenRouter par requete (decision operateur du 02/12/2026) :
        # `deny` part dans `provider.data_collection`, `zdr=True` dans
        # `provider.zdr`, uniquement sur un backend OpenRouter (`_send_request`).
        self._data_collection = data_collection
        self._zdr = zdr
        # Connexion par défaut : un rôle sans `backend_id` l'utilise ; les rôles
        # de la base portent leur propre connexion (D-M5 : chaque appel son
        # provider, son `api_base`, sa clé).
        self._default_conn = BackendConn(
            base_url=self.base_url,
            api_key=api_key,
            extra_headers=extra_headers,
            timeout_s=timeout,
            bucket_key=f"default:{self.base_url}",
        )
        # Cache par backend : comme le timeout, la surcharge de debit est figee
        # pour la duree de la passerelle. Un changement admin s'applique a la
        # prochaine passerelle (activite/job), jamais a un vol deja engage.
        self._conn_cache: dict[str, BackendConn] = {}
        # `response_format: json_object` est un mode standard OpenAI, mais certains
        # modèles de raisonnement (backend dev/test) y répondent en plaçant le JSON
        # dans le champ `reasoning` et en laissant `content` vide. `json_mode=False`
        # désactive ce mode : la sortie JSON est alors contrainte par le prompt seul.
        self.json_mode = json_mode
        # Plafond des requêtes concurrentes vers le backend (limiteur partagé, voir
        # `build_gateway`) : les appels en excès patientent dans une file avant
        # d'être envoyés. `None` = illimité. La latence journalisée mesure la requête
        # seule — l'attente en file est exclue (chronomètre dans `_send_request`).
        # `ModelAffinityGate` : même plafond, mais les requêtes d'un même modèle sont
        # servies d'abord (O2 — moins de bascules de modèle côté backend local),
        # avec une borne d'équité (l'autre modèle n'attend jamais plus de `batch`
        # requêtes) : pas de blocage en tête de file.
        self._limiter = limiter
        # Debit d'emissions (appels/s), porte **processus-local** : le registre
        # est partage par toutes les passerelles quand il est injecte (worker
        # Temporal, gestionnaire de jobs). `None` = registre propre a cette
        # passerelle ; la construction directe (tests) reste illimitee par
        # defaut (`rate_limit_per_second=0`). Chaque tentative applicative
        # franchit cette porte (D-M25 revise) : le SDK ne rejoue plus.
        self._rate_limiters = rate_limiters if rate_limiters is not None else RateLimitRegistry()
        self._rate_limit_per_second = rate_limit_per_second
        # Retries applicatifs (D-M25 revise) : le SDK est emis avec
        # `num_retries=0` ; cette passerelle porte l'unique couche de retry,
        # avec backoff exponentiel borne, jitter borne et `Retry-After` honore.
        self._default_max_attempts = max(1, int(max_attempts))
        self._retry_base_delay_s = max(0.0, float(retry_base_delay_s))
        self._retry_max_delay_s = max(0.0, float(retry_max_delay_s))
        # Sommeil et horloge injectables (tests deterministes) : l'horloge est
        # une horloge epoch, utilisee pour convertir une date `Retry-After`.
        self._sleep: Sleep = sleep if sleep is not None else asyncio.sleep
        self._clock: Clock = clock if clock is not None else time.time
        # Timeout transport (secondes) : borne des appels au backend. Contrairement
        # aux réglages sémantiques (modèle, raisonnement), sa modification
        # n'invalide aucune clé d'idempotence (invariant 6).
        self.timeout = timeout
        # Transport de la sortie structurée : `json_schema` par défaut, `tool_call` après
        # un refus du backend (dégradation de livraison mémorisée pour le run).
        self._json_schema_supported: bool | None = None
        # Le repli automatique (`auto` → `tool_call`) est armé par `_complete` avant
        # chaque appel : il ne concerne que les rôles en mode `auto`.
        self._auto_tool_fallback = False
        # Modèles dont le backend **exige** le raisonnement (« Reasoning is
        # mandatory ») : le kill-switch n'y est plus envoyé, la requête est servie
        # avec le raisonnement (dégradation de livraison assumée). Mémorisé par
        # modèle pour ne pas re-tester à chaque appel.
        self._reasoning_mandatory: set[str] = set()

    @property
    def limiter(self) -> Limiter | None:
        """Borne des requêtes concurrentes au backend (None = illimité)."""
        return self._limiter

    @property
    def rate_limiters(self) -> RateLimitRegistry:
        """Registre de débit processus-local (partagé si injecté)."""
        return self._rate_limiters

    @property
    def rate_limit_per_second(self) -> float:
        """Débit global de la passerelle (appels/s ; 0 = illimité)."""
        return self._rate_limit_per_second

    async def __aenter__(self) -> LlmGateway:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def connection_for(
        self, session: AsyncSession, role_cfg: RoleConfig
    ) -> BackendConn:
        """Connexion du rôle : le backend de la base (`backend_id`) ou le défaut.

        Chaque appel porte son provider, son `api_base` et sa clé (D-M5) ; la
        clé est déchiffrée à la volée (`llm.secrets`) et **jamais** journalisée
        (D-M11) — ni dans `llm_calls`, ni dans les artefacts. Une clé
        illisible (clé maîtresse absente ou rotée) propage `SecretError` :
        jamais de requête silencieusement non authentifiée ni d'en-tête
        scellé perdu au vol.
        """
        backend_id = role_cfg.backend_id
        if not backend_id:
            return self._default_conn
        cached = self._conn_cache.get(backend_id)
        if cached is not None:
            return cached
        from factory.db.orm import LlmBackend
        from factory.llm import secrets as _sec

        row = await session.get(LlmBackend, backend_id)
        if row is None:
            return self._default_conn
        try:
            api_key = (
                _sec.decrypt(row.api_key_enc, key_cipher_id=row.key_cipher_id)
                if row.api_key_enc
                else ""
            )
            extra_headers: dict[str, str] | None = None
            if row.extra_headers:
                # En-têtes scellés (D-M3) : déchiffrés à la volée, jamais journalisés.
                extra_headers = _sec.open_headers(row.extra_headers) or None
        except _sec.SecretError as exc:
            raise _sec.SecretError(f"backend `{row.name}` : {exc}") from exc
        conn = BackendConn(
            provider=row.provider,
            protocol=row.protocol or "",
            base_url=row.base_url.rstrip("/"),
            api_key=api_key,
            extra_headers=extra_headers,
            timeout_s=row.timeout_s,
            name=row.name,
            bucket_key=backend_id,
            rate_limit_per_second=row.rate_limit_per_second,
        )
        self._conn_cache[backend_id] = conn
        return conn

    async def complete(
        self,
        *,
        session: AsyncSession,
        role: str,
        messages: list[dict[str, str]],
        schema: type[T],
        idempotency_key: str,
        prompt_version: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        max_attempts: int | None = None,
        reasoning_effort: str | None = None,
        thinking: bool | None = None,
        bible_version: int | None = None,
        call_context: CallContext | None = None,
    ) -> tuple[T, LlmCall]:
        """Appel LLM structuré, journalisé et idempotent.

        `temperature=None` (défaut) applique la température du rôle (F-9, T11) :
        valeur réglée en base, sinon défaut du rôle (`translator` 0,2), sinon
        0,0. Une valeur explicite reste un override d'appel (outils
        d'évaluation), qu'il appartient à l'appelant de refléter dans sa clé.
        `call_context` porte la provenance optionnelle de l'appel (job,
        chapitre, fenetre, passe de juge) - jamais de texte brut.
        """
        parsed, call = await self._complete(
            session=session,
            role=role,
            messages=messages,
            schema=schema,
            idempotency_key=idempotency_key,
            prompt_version=prompt_version,
            temperature=temperature,
            max_tokens=max_tokens,
            max_attempts=max_attempts if max_attempts is not None else self._default_max_attempts,
            reasoning_effort=reasoning_effort,
            thinking=thinking,
            bible_version=bible_version,
            call_context=call_context,
        )
        assert isinstance(parsed, BaseModel)
        return cast(T, parsed), call

    async def complete_text(
        self,
        *,
        session: AsyncSession,
        role: str,
        messages: list[dict[str, str]],
        idempotency_key: str,
        prompt_version: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        max_attempts: int | None = None,
        reasoning_effort: str | None = None,
        thinking: bool | None = None,
        bible_version: int | None = None,
        call_context: CallContext | None = None,
    ) -> tuple[str, LlmCall]:
        parsed, call = await self._complete(
            session=session,
            role=role,
            messages=messages,
            schema=None,
            idempotency_key=idempotency_key,
            prompt_version=prompt_version,
            temperature=temperature,
            max_tokens=max_tokens,
            max_attempts=max_attempts if max_attempts is not None else self._default_max_attempts,
            reasoning_effort=reasoning_effort,
            thinking=thinking,
            bible_version=bible_version,
            call_context=call_context,
        )
        assert isinstance(parsed, str)
        return parsed, call

    async def complete_resilient(
        self,
        *,
        session: AsyncSession,
        plan: CallPlan,
        schema: type[T],
        prompt_version: str | None = None,
        replays: Sequence[CallPlan] = (),
        temperature: float | None = None,
        bible_version: int | None = None,
        call_context: CallContext | None = None,
    ) -> tuple[T, LlmCall]:
        """Appel LLM avec repli **nommé** sur sortie inexploitable.

        Une troncature ou une réponse sans JSON exploitable est un échec
        **déterministe** : la rejouer à l'identique est du temps perdu (le
        backend rend la même sortie). Chaque repli est donc un appel
        **différent**, avec **sa propre clé d'idempotence** : le résultat est
        rattaché à la façon dont il a été obtenu (invariant 6).

        Chaque repli porte en plus la **mention du rejet réel** (message
        d'erreur de la tentative précédente, borné) : une correction générique
        (« JSON mal formé ») ne décrit pas un rejet de schéma et le modèle
        reproduit alors sa réponse ; le détail du rejet (champ fautif, valeur
        refusée) est ce qui rend la réparation ciblée. La clé du repli
        incorpore l'empreinte du gabarit et du détail du rejet (digest, jamais
        le texte brut).

        Les autres échecs (transport) sont déjà retraités par la passerelle :
        ils remontent tels quels.
        """
        last: LlmResponseError | None = None
        for candidate in (plan, *replays):
            messages = candidate.messages
            key = candidate.key
            if last is not None:
                note, note_fp = _rejection_note(last)
                messages = _append_rejection(candidate.messages, note)
                # Le message diffère du plan : la clé le reflète (invariant 6),
                # par empreinte, jamais par texte brut.
                key = idempotency_key(candidate.key, "rejection", note_fp)
            try:
                return await self.complete(
                    session=session,
                    role=candidate.role,
                    messages=messages,
                    schema=schema,
                    idempotency_key=key,
                    prompt_version=prompt_version,
                    temperature=temperature,
                    reasoning_effort=candidate.reasoning_effort,
                    thinking=candidate.thinking,
                    bible_version=bible_version,
                    call_context=call_context,
                )
            except LlmResponseError as exc:
                last = exc
                continue
        assert last is not None, "aucun plan à tenter"
        raise last

    async def _complete(
        self,
        *,
        session: AsyncSession,
        role: str,
        messages: list[dict[str, str]],
        schema: type[BaseModel] | None,
        idempotency_key: str,
        prompt_version: str | None,
        temperature: float | None,
        max_tokens: int | None,
        max_attempts: int,
        reasoning_effort: str | None = None,
        thinking: bool | None = None,
        bible_version: int | None = None,
        call_context: CallContext | None = None,
    ) -> tuple[object, LlmCall]:
        existing = await find_llm_call(session, idempotency_key)
        if existing is not None and existing.status == "ok" and existing.payload_ref:
            payload = self.artifacts.load(existing.payload_ref)
            return parse_content(payload["parsed"], schema), existing

        await self.budget.check(session)

        role_cfg = self.models.get(role)
        # F-9 (T11) : température **par rôle** — un appel sans valeur explicite
        # prend celle du rôle (réglée en base ou défaut du rôle), puis 0,0 pour
        # les rôles sans réglage (comportement historique).
        if temperature is None:
            temperature = role_cfg.temperature if role_cfg.temperature is not None else 0.0
        # Override d'effort par appel (C2.2) : appliqué sur la config résolue du
        # rôle, avant `thinking_params` — le gateway est le seul à résoudre le
        # rôle en interne. La clé d'idempotence reflète le spec effectif calculé
        # en amont (invariant 6) : l'override doit y être cohérent. Les valeurs
        # sont celles du profil du modèle (D-M16), passées telles quelles au SDK
        # (annexe 3) — seul le kill-switch `thinking: false` est intangible.
        if reasoning_effort is not None:
            if role_cfg.thinking is False:
                raise ValueError(
                    f"rôle `{role}` : reasoning_effort={reasoning_effort!r} impossible, "
                    "`thinking: false` est un kill-switch opérateur (combinaison "
                    "refusée au chargement de la configuration)"
                )
            if not isinstance(reasoning_effort, str) or not reasoning_effort.strip():
                raise ValueError(
                    f"rôle `{role}` : reasoning_effort={reasoning_effort!r} invalide "
                    "(chaîne non vide attendue)"
                )
            role_cfg = replace(role_cfg, reasoning_effort=reasoning_effort)
        # Bascule de la pensée **par appel** (levier de requête, comme le timeout) :
        # le remède d'un appel qui boucle dans sa trace de raisonnement (mesuré :
        # rôle `analyst`, pliage de résumé de w009 — 80 840 caractères de trace en
        # répétition, sortie tronquée). Couper la pensée coupe aussi l'effort et le
        # budget : la combinaison `thinking: false` + levier est refusée au
        # chargement, elle ne peut pas être introduite par un repli. La clé
        # d'idempotence reste la responsabilité de l'appelant : il doit y refléter
        # la variante (invariant 6).
        if thinking is not None and thinking != role_cfg.thinking:
            role_cfg = (
                replace(role_cfg, thinking=False, reasoning_effort=None, reasoning_budget=None)
                if not thinking
                else replace(role_cfg, thinking=True)
            )
        # Modèle unique du rôle : **jamais** de bascule de modèle (annexe 1a —
        # D-M17, la provenance dit toujours exactement quel modèle a produit quoi).
        # Raisonnement porté par le rôle (leviers natifs du SDK, D-M21).
        # Plafond de sortie (`max_token` par rôle) : valeur explicite de l'appel prioritaire,
        # puis réglage du rôle ; absent des deux → aucun `max_tokens` dans la requête.
        if max_tokens is None:
            max_tokens = role_cfg.max_token

        # Sortie structurée : le transport est un réglage du rôle (`output_mode`).
        # - `tool_call` : function calling (`tools` + `tool_choice`) — l'instance
        #   valide revient dans `tool_calls[0].function.arguments` ;
        # - `json_schema` : réponse JSON contrainte (`response_format: json_schema`) —
        #   même schéma strict, mais aucun *tool call` requis (invariant 4) ;
        # - `auto` : `json_schema` d'abord, repli sur `tool_call` si le backend
        #   refuse le champ (dégradation de livraison, pas de contrat).
        tool = tool_for(schema, role) if schema is not None else None
        response_format = self._structured_response_format(schema, role, role_cfg)
        self._auto_tool_fallback = role_cfg.output_mode == "auto"
        model = role_cfg.model
        # Une entree de journal par appel logique ; les retries applicatifs
        # (D-M25 revise) sont journalises tentative par tentative via les
        # callbacks du SDK (§5.2) ; jamais de bascule de modele (annexe 1a -
        # D-M17), la provenance dit toujours exactement quel modele a produit quoi.
        journal = AttemptJournal(
            session=session,
            run_id=self.run_id,
            role=role,
            model=model,
            prompt_version=prompt_version,
            idempotency_key=idempotency_key,
            bible_version=bible_version,
            backend_id=role_cfg.backend_id,
            call_context=call_context,
        )
        capture = DebugCapture() if self.debug_payloads else None
        journal.capture = capture
        usage = Usage()
        latency_ms = 0
        cost: float | None = None
        conn = await self.connection_for(session, role_cfg)
        # HUD : une entree par appel logique, retiree en `finally` quel que soit
        # le sort (succes, erreur, annulation). Le registre est process-local
        # (les appels d'un worker Temporal, autre processus, ne sont pas visibles).
        inflight_token = inflight.begin(
            role,
            model,
            run_id=self.run_id,
            backend_id=role_cfg.backend_id,
            thinking=role_cfg.thinking,
            debug_payloads=capture is not None,
        )
        try:
            try:
                content, usage, latency_ms, cost = await self._call_model(
                    model,
                    messages,
                    tool=tool,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    thinking=thinking_params(role_cfg),
                    response_format=response_format,
                    max_attempts=max_attempts,
                    attempt_id=journal.id,
                    conn=conn,
                    capture=capture,
                    token=inflight_token,
                )
                parsed = parse_content(content, schema)
            except asyncio.CancelledError:
                # Arrêt opérateur (job annulé) : la requête en vol est abandonnée et
                # l'annulation est propagée — pas de relance. La tentative est
                # journalisée (invariant 9) ; son coût réel est inconnu → 0.
                with contextlib.suppress(Exception):
                    call = await log_llm_call(
                        session=session,
                        run_id=self.run_id,
                        role=role,
                        model=model,
                        prompt_version=prompt_version,
                        usage=usage,
                        cost=0.0,
                        idempotency_key=idempotency_key,
                        payload_ref=None,
                        latency_ms=latency_ms,
                        status="canceled",
                        bible_version=bible_version,
                        backend_id=role_cfg.backend_id,
                        call_context=call_context,
                        **debug_fields(capture),
                    )
                    await session.commit()
                    inflight.set_call(inflight_token, call.id, "canceled")
                raise
            except Exception as exc:
                # Filet large (invariant : tout appel échoué laisse une trace) : les
                # chemins de parsing sont normalisés en `LlmResponseError`, mais aucune
                # exception — parsing, transport ou backend — n'échappe sans journal.
                # Provenance de l'échec : usage réel et sortie brute conservés
                # (troncature : 16 384 tokens de sortie pour 0 exploitable).
                failure_usage = getattr(exc, "usage", None)
                if failure_usage is None:
                    failure_usage = usage
                failure_raw = getattr(exc, "raw", None)
                failure_latency = getattr(exc, "latency_ms", 0) or latency_ms
                if capture is not None and (
                    capture.response_payload is None or not capture.response_payload.strip()
                ):
                    # La reponse brute (ou le message d'erreur) est la meilleure
                    # preuve disponible quand le transport n'a rien capture, ou
                    # quand la reponse etait vide : l'echec doit rester explicable.
                    capture.record_response(
                        failure_raw if failure_raw is not None else str(exc)
                    )
                logged = journal.log_failure(
                    exc,
                    usage=failure_usage,
                    latency_ms=failure_latency,
                    # Une défaillance de longueur (troncature ou sortie dégradée,
                    # `LlmSchemaError`) porte toujours un artefact, même sans
                    # contenu : son type permet de pré-diviser le lot à la reprise
                    # (`_known_truncation`) sans re-appel facturé, et évite de
                    # rejouer un parent déjà connu comme incompressible lors d'une
                    # reprise de fenêtrage adaptatif.
                    payload_ref=(
                        self.artifacts.store(
                            {
                                "error": str(exc),
                                "error_type": type(exc).__name__,
                                "raw": failure_raw,
                            }
                        )
                        if failure_raw or isinstance(exc, (LlmTruncatedError, LlmSchemaError))
                        else None
                    ),
                    **debug_fields(capture),
                )
                # Invariant 9 : la ligne `error` survit au rollback de la phase si
                # l'échec se propage.
                await session.commit()
                inflight.set_call(
                    inflight_token,
                    None if logged is None else logged.id,
                    "error",
                )
                if isinstance(exc, (LlmTruncatedError, LlmResponseError, LlmTransportError)):
                    # Sortie inexploitable (troncature, sans JSON, non conforme) :
                    # echec **deterministe**, jamais rejoue a l'identique - il remonte
                    # type pour que l'appelant repare par un appel different
                    # (`complete_resilient`, cle d'idempotence distincte).
                    # `LlmTransportError` (pannes transitoires epuisees) remonte
                    # aussi telle quelle : ce n'est pas une sortie inexploitable,
                    # donc aucun replay de reparation ne doit etre lance.
                    raise
                raise LlmError(
                    f"rôle `{role}` : le modèle `{model}` a échoué "
                    f"({type(exc).__name__}: {exc})"
                ) from exc
            if cost is None:
                # Ni le provider ni la carte SDK ne donnent de montant : l'appel est
                # stocké à 0 USD, mais l'ignorance est signalée (une fois par run et
                # par modèle) — le plafond USD sous-compte, il n'échoue jamais.
                self.budget.warn_unknown_cost(model)
            stored = (
                parsed.model_dump(mode="json") if isinstance(parsed, BaseModel) else parsed
            )
            payload_ref = self.artifacts.store({"parsed": stored, "raw": content})
            call = await log_llm_call(
                session=session,
                run_id=self.run_id,
                role=role,
                model=model,
                prompt_version=prompt_version,
                usage=usage,
                cost=cost,
                idempotency_key=idempotency_key,
                payload_ref=payload_ref,
                latency_ms=latency_ms,
                status="ok",
                bible_version=bible_version,
                backend_id=role_cfg.backend_id,
                call_context=call_context,
                **debug_fields(capture),
            )
            inflight.set_call(inflight_token, call.id, "ok")
            return parsed, call
        finally:
            # Le detail d'un appel doit encore pouvoir lire le corps de requete
            # apres la journalisation : `end` passe le relais au cache borne.
            inflight.end(inflight_token)
            journal.close()

    async def _call_model(
        self,
        model: str,
        messages: list[dict[str, str]],
        *,
        tool: dict[str, Any] | None,
        temperature: float,
        max_tokens: int | None,
        thinking: dict[str, Any] | None = None,
        response_format: dict[str, Any] | None = None,
        max_attempts: int = 3,
        attempt_id: str = "",
        conn: BackendConn | None = None,
        capture: DebugCapture | None = None,
        token: str = "",
    ) -> tuple[str, Usage, int, float | None]:
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": _request_temperature(model, temperature, thinking),
        }
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        if response_format is not None:
            # Sortie structurée par réponse JSON contrainte : le backend contraint le
            # décodeur au même schéma strict et rend le JSON dans `content`. N'exige
            # aucun *tool call* — un modèle qui ne sait pas en émettre écrit l'appel
            # en texte, boucle sans s'arrêter et sature le contexte du backend.
            body["response_format"] = response_format
        elif tool is not None:
            # Sortie structurée par function calling : l'instance valide revient dans
            # `tool_calls[0].function.arguments`.
            body["tools"] = [tool]
            body["tool_choice"] = {
                "type": "function",
                "function": {"name": tool["function"]["name"]},
            }
        elif self.json_mode:
            # Chemin texte sans schéma : JSON libre si le mode est actif.
            body["response_format"] = {"type": "json_object"}
        # Raisonnement du rôle : leviers **natifs** du SDK (D-M21), pas de dialecte.
        body.update(thinking or {})
        if attempt_id:
            body["metadata"] = {"factory_attempt": attempt_id}
        if model in self._reasoning_mandatory:
            # Modèle connu comme exigeant le raisonnement : on n'insiste plus avec
            # le kill-switch (le backend le refuse), la requête est servie telle
            # quelle, avec la pensée.
            relaxed = _relax_reasoning(body)
            if relaxed is not None:
                body = relaxed

        structured = _schema_present(body)
        target_conn = conn or self._default_conn
        # La place de concurrence est acquise **par tentative** dans
        # `_send_request` : le backoff d'un retry ne retient pas un slot (voir
        # `_concurrency_slot`). Chaque tentative passe donc bien par la file,
        # et une panne transitoire ne peut pas affamer les autres appels.
        return await self._dispatch(
            model, body, tool=tool, structured=structured, conn=target_conn,
            max_attempts=max_attempts, capture=capture, token=token,
        )

    @contextlib.asynccontextmanager
    async def _concurrency_slot(self, model: str, token: str) -> AsyncIterator[None]:
        """Place de concurrence d'une seule tentative d'emission.

        Le contexte est ouvert dans la boucle de retry, donc la place est
        liberee avant le backoff et reste libre pendant l'attente entre deux
        tentatives. Le HUD affiche `queued` uniquement pendant l'attente de
        cette place.
        """
        if self._limiter is None:
            yield
            return
        inflight.set_phase(token, "queued")
        if isinstance(self._limiter, ModelAffinityGate):
            async with self._limiter.slot(model):
                yield
        else:
            async with self._limiter:
                yield

    async def _dispatch(
        self,
        model: str,
        body: dict[str, Any],
        *,
        tool: dict[str, Any] | None,
        structured: bool,
        conn: BackendConn | None = None,
        max_attempts: int = 3,
        capture: DebugCapture | None = None,
        token: str = "",
    ) -> tuple[str, Usage, int, float | None]:
        """Envoie la requête, avec repli de transport si le backend refuse le champ.

        Repli `auto` : un backend qui ne connaît pas `response_format: json_schema`
        le signale ; on repasse alors sur le function calling (`tools` +
        `tool_choice`) pour le reste du run. Dégradation de **livraison** : le
        contrat (schéma strict, requête) ne change pas, seule la façon dont le
        backend la rend change. Le repli est mémorisé (`_json_schema_supported`)
        pour ne pas re-tester un backend qui a déjà refusé.

        Repli « raisonnement obligatoire » : certains endpoints **exigent** le
        raisonnement et refusent qu'on le coupe. La requête est alors rejouée
        **avec** le raisonnement : le contenu rendu est conforme au schéma, mais
        la trace de pensée réapparaît (tokens supplémentaires, coût). C'est une
        dégradation de livraison assumée — l'alternative (échec de l'appel)
        condamnerait le rôle sur ce modèle. Le refus est mémorisé pour le modèle
        (`_reasoning_mandatory`) : les requêtes suivantes n'insistent plus.
        """
        try:
            return await self._send_request(
                model, body, structured=structured, conn=conn, max_attempts=max_attempts,
                capture=capture, token=token,
            )
        except JsonSchemaUnsupported:
            if tool is None or "response_format" not in body or not self._auto_tool_fallback:
                raise
            self._json_schema_supported = False
            fallback_body = dict(body)
            fallback_body.pop("response_format", None)
            fallback_body["tools"] = [tool]
            fallback_body["tool_choice"] = {
                "type": "function",
                "function": {"name": tool["function"]["name"]},
            }
            return await self._send_request(
                model, fallback_body, structured=structured, conn=conn,
                max_attempts=max_attempts, capture=capture, token=token,
            )
        except ReasoningMandatory:
            relaxed = _relax_reasoning(body)
            if relaxed is None:
                raise
            self._reasoning_mandatory.add(model)
            warnings.warn(
                f"modèle `{model}` : le raisonnement est obligatoire (le backend refuse "
                "qu'on le coupe) — la requête est servie avec le raisonnement, "
                "la trace de pensée revient donc dans l'usage",
                stacklevel=2,
            )
            return await self._send_request(
                model, relaxed, structured=structured, conn=conn, max_attempts=max_attempts,
                capture=capture, token=token,
            )

    def _structured_response_format(
        self, schema: type[BaseModel] | None, role: str, role_cfg: RoleConfig
    ) -> dict[str, Any] | None:
        """Champ `response_format` du rôle, ou `None` si le transport est le function calling.

        `output_mode` décide du transport de la sortie structurée (invariant 4) :
        `json_schema` porte le schéma strict par `response_format`, `tool_call` par
        `tools`, `auto` tente `json_schema` et se replie sur `tool_call`. Un backend
        qui a déjà refusé le champ (`_json_schema_supported is False`) n'est plus
        re-testé.
        """
        if schema is None or role_cfg.output_mode == "tool_call":
            return None
        if role_cfg.output_mode == "auto" and self._json_schema_supported is False:
            return None
        return json_schema_for(schema, role)

    async def _send_request(
        self,
        model: str,
        body: dict[str, Any],
        *,
        structured: bool = False,
        conn: BackendConn | None = None,
        max_attempts: int = 3,
        capture: DebugCapture | None = None,
        token: str = "",
    ) -> tuple[str, Usage, int, float | None]:
        """Emission d'une requete (stub injecte ou SDK LiteLLM) et parsing.

        Unique couche de retry (D-M25 revise) : chaque tentative franchit la
        porte de debit juste avant son emission, y compris le transport injecte
        (tests) et les replis de transport. Le SDK est emis avec
        `num_retries=0` ; seules les pannes transitoires sont rejouees, avec
        backoff exponentiel borne et `Retry-After` honore. Apres epuisement,
        l'echec remonte en `LlmTransportError`, jamais en `LlmResponseError`
        (aucun replay de reparation).

        Point de capture commun aux deux transports (`llm_debug_payloads`) : le
        corps semantique effectivement envoye (modele, messages, temperature,
        `max_tokens`, `tools`/`response_format`, leviers de raisonnement) et le
        texte de reponse brut (ou le texte d'erreur). Le corps ne porte jamais
        de cle API ni d'en-tete d'authentification : ceux-ci vivent dans
        `params`/`BackendConn`, jamais dans `body`.
        """
        target = conn or self._default_conn
        effective_rate = (
            target.rate_limit_per_second
            if target.rate_limit_per_second is not None
            else self._rate_limit_per_second
        )
        params: dict[str, Any] | None = None
        if self._transport is None:
            params = self._sdk_params(model, body, target)
        attempts = max(1, int(max_attempts))
        last_error: Exception | None = None
        for attempt in range(1, attempts + 1):
            if attempt > 1:
                # Le backoff est une attente : le HUD reste `rate_limited`,
                # puis la prochaine emission repasse `running`.
                inflight.set_phase(token, "rate_limited")
                await self._sleep(self._retry_delay(attempt - 1, last_error))
            if capture is not None:
                capture.record_request(body)
                # Point de capture commun : le corps **reellement** emis, une
                # mise a jour par tentative (repli de transport inclus, la
                # derniere requete emise gagne). Debug desactive : jamais
                # attache, aucun cout.
                inflight.set_request(token, body)
            # La place de concurrence est acquise par tentative : elle est
            # relachee avant le backoff. La porte de debit est franchie juste
            # avant l'emission, sous cette place ; son attente reste bornee par
            # 1/rate, alors que le backoff (jusqu'a 30 s) est hors du slot.
            async with self._concurrency_slot(model, token):
                if effective_rate > 0:
                    inflight.set_phase(token, "rate_limited")
                else:
                    inflight.set_phase(token, "running")
                await self._rate_limiters.acquire(target.bucket_key, effective_rate)
                inflight.set_phase(token, "running")
                try:
                    if self._transport is not None:
                        content, usage, latency_ms, cost = await self._transport(model, body)
                        if capture is not None:
                            capture.record_response(content)
                        return content, usage, latency_ms, cost
                    assert params is not None
                    return await self._emit_sdk(model, params, target, structured, capture)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - classe ci-dessous
                    last_error = exc
                    if capture is not None and (
                        capture.response_payload is None
                        or not capture.response_payload.strip()
                    ):
                        capture.record_response(str(exc))
                    if not _is_retryable_transport_error(exc):
                        raise self._normalized_error(exc, target) from exc
                    if attempt >= attempts:
                        raise self._transport_exhausted(exc, attempt) from exc
        # Inatteignable : la boucle retourne ou leve a chaque iteration.
        raise self._transport_exhausted(
            last_error if last_error is not None else RuntimeError("echec inconnu"),
            attempts,
        )

    def _sdk_params(
        self, model: str, body: dict[str, Any], target: BackendConn
    ) -> dict[str, Any]:
        """Params LiteLLM d'une emission reelle (`num_retries=0`)."""
        params: dict[str, Any] = {
            # Routage force OpenAI-compatible : l'identifiant enregistre part
            # tel quel vers `base_url` (`_wire_model`).
            "model": _wire_model(model),
            "messages": body.get("messages", []),
            "temperature": body.get("temperature", 0.0),
            # Retries applicatifs uniquement (D-M25 revise) : LiteLLM mappe
            # `num_retries` sur `max_retries` puis sur `client.max_retries` du
            # client OpenAI ; 0 desactive donc aussi la couche SDK interne.
            "num_retries": 0,
            "timeout": target.timeout_s,
        }
        if target.base_url:
            params["api_base"] = target.base_url
        if target.api_key:
            params["api_key"] = target.api_key
        if target.extra_headers:
            params["extra_headers"] = dict(target.extra_headers)
        # Le SDK importe son pont MCP des qu'il voit des `tools` (dependance
        # `mcp` optionnelle, absente d'ici) : nous n'utilisons jamais d'outils
        # MCP - le pont est desactive pour ne pas faire echouer tout appel en
        # `output_mode: tool_call`.
        params["_skip_mcp_handler"] = True
        metadata = body.get("metadata")
        if metadata is not None:
            params["metadata"] = metadata
        for key in (
            "max_tokens",
            "response_format",
            "tools",
            "tool_choice",
            "reasoning_effort",
        ):
            if key in body:
                params[key] = body[key]
        if body.get("thinking") is not None:
            # `thinking` (kill-switch / budget, D-M21) n'est pas un parametre
            # supporte du provider openai : le SDK refuserait la requete
            # (UnsupportedParamsError) alors que nos passerelles l'attendent
            # dans le corps. `extra_body` le porte tel quel (annexe 1c).
            params.setdefault("extra_body", {})["thinking"] = body["thinking"]
            if body["thinking"] == {"type": "disabled"} and _is_openrouter(target):
                # Kill-switch OpenRouter (sonde du 01/11/2026) : `thinking:
                # disabled` y est ignore - la pensee tourne et le raisonnement
                # est facture. Le levier natif du endpoint est
                # `reasoning: {"enabled": false}` (0 token mesure). Mapping
                # transport du kill-switch SDK vers le fil du provider,
                # perimetre D-M21.
                params["extra_body"]["reasoning"] = {"enabled": False}
        provider: dict[str, Any] = {}
        if self._data_collection is not None:
            provider["data_collection"] = self._data_collection
        if self._zdr:
            provider["zdr"] = True
        # Politique OpenRouter par requete : le bloc `provider` est construit
        # depuis les reglages actifs et n'est jamais envoye a un backend non
        # OpenRouter. Les deux reglages desactives (`None` + `False`) laissent
        # la requete inchangee.
        if provider and _is_openrouter(target):
            params.setdefault("extra_body", {})["provider"] = provider
        if _uses_responses_api(target):
            params["input"] = params.pop("messages", [])
        return params

    async def _emit_sdk(
        self,
        model: str,
        params: dict[str, Any],
        target: BackendConn,
        structured: bool,
        capture: DebugCapture | None,
    ) -> tuple[str, Usage, int, float | None]:
        """Emission SDK unique (chat ou Responses) et parsing de la reponse."""
        start = time.perf_counter()
        if _uses_responses_api(target):
            response = await litellm.aresponses(**params)
        else:
            response = await litellm.acompletion(**params)
        latency_ms = int((time.perf_counter() - start) * 1000)
        data = response.model_dump(mode="json") if hasattr(response, "model_dump") else (
            dict(response) if isinstance(response, dict) else {}
        )
        if capture is not None:
            capture.record_response(_debug_serialize(data))
        return parse_completion(
            data, structured=structured, latency_ms=latency_ms, cost=sdk_cost(model, response)
        )

    def _retry_delay(self, retry_index: int, exc: Exception | None) -> float:
        """Delai avant la tentative suivante (secondes).

        `Retry-After` (secondes ou date HTTP) prime sur le backoff exponentiel ;
        les deux sont plafonnes par `retry_max_delay_s`. Le jitter est borne a
        10 % du delai exponentiel.
        """
        cap: float = self._retry_max_delay_s
        if exc is not None:
            retry_after = _retry_after_seconds(exc, now=self._clock())
            if retry_after is not None:
                return float(min(cap, retry_after))
        base: float = self._retry_base_delay_s
        if base <= 0:
            return 0.0
        exponential: float = base * float(2 ** (retry_index - 1))
        jitter: float = exponential * random.uniform(0.0, 0.1)
        return float(min(cap, exponential + jitter))

    def _transport_exhausted(self, exc: Exception, attempts: int) -> LlmTransportError:
        """Erreur dediee apres epuisement des tentatives transitoires."""
        text = str(exc)[:500]
        return LlmTransportError(f"SDK : {text} (tentatives: {attempts})")

    def _normalized_error(self, exc: Exception, target: BackendConn) -> Exception:
        """Erreur typee d'une exception non rejouee."""
        if isinstance(exc, LlmError):
            return exc
        if _is_auth_failure(exc):
            return LlmResponseError(
                f"SDK : authentification refusee par le endpoint - {_auth_report(target)}"
            )
        return self._sdk_error(exc, latency_ms=0)

    def _sdk_error(self, exc: Exception, *, latency_ms: int) -> Exception:
        """Normalise une exception SDK en erreurs typees de la passerelle.

        Refus de champ (`response_format`) et refus de couper le raisonnement
        sont reconnus sur le message du backend (les deux sont structurels).
        Les pannes transitoires deviennent `LlmTransportError` (jamais
        `LlmResponseError`) ; les autres pannes de transport restent typees.
        """
        del latency_ms
        text = str(exc)
        status = _exception_status(exc)
        if _is_unsupported_json_schema(status or 400, text):
            return JsonSchemaUnsupported(text[:500])
        if _is_mandatory_reasoning(status or 400, text):
            return ReasoningMandatory(text[:500])
        if _is_auth_failure(exc):
            return LlmResponseError(f"SDK : {text[:500]}")
        if _is_retryable_transport_error(exc):
            return LlmTransportError(f"SDK : {text[:500]}")
        return LlmResponseError(f"SDK : {text[:500]}")


@dataclass(frozen=True)
class CallPlan:
    """Une façon de poser un appel : rôle, messages, clé d'idempotence, pensée.

    Un repli de troncature est un **appel différent** (requête resserrée, pensée
    coupée, rôle différent) : il porte donc sa propre clé d'idempotence — le
    résultat est rattaché à la façon dont il a été obtenu (invariant 6), et le
    rejeu du même plan ne refait pas l'appel.
    """

    role: str
    messages: list[dict[str, str]]
    key: str
    #: Bascule de la pensée **pour cet appel** (`None` = réglage du rôle).
    thinking: bool | None = None
    #: Escalade d'effort **pour cet appel** (C2.2, `None` = réglage du rôle).
    reasoning_effort: str | None = None


def thinking_replay(plan: CallPlan) -> CallPlan:
    """Repli « pensée coupée » : remède d'un appel qui boucle dans sa trace de
    raisonnement (sortie tronquée au plafond de pensée).

    Même demande, pensée coupée — un **appel différent**, donc une clé
    d'idempotence dérivée (invariant 6). Le kill-switch `thinking: false` est
    intangible côté requête ; un modèle à raisonnement obligatoire refuse ce
    repli et `complete_resilient` remonte alors l'échec d'origine.
    """
    return replace(plan, thinking=False, key=idempotency_key(plan.key, "sans-pensée"))
