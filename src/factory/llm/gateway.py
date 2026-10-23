"""Passerelle LLM : client OpenAI-compatible (`/v1/chat/completions`).

Invariants :
- tout appel est journalisé dans `llm_calls` (rôle, modèle, version de prompt,
  tokens, latence, coût, idempotency_key, payload archivé) ;
- les clés d'idempotence sont calculées sur les IDs et versions, jamais sur du
  texte brut (invariant 1) ;
- robustesse : réponse vide / tronquée / non conforme au schéma → nouvelle
  tentative bornée, puis repli sur le fallback du rôle ;
- une **sortie inexploitable** (troncature, réponse sans JSON, schéma non
  conforme) est un échec déterministe : elle n'est pas rejouée à l'identique (le
  backend rendrait la même sortie), elle remonte typée (`LlmResponseError`,
  `LlmTruncatedError`) pour que l'appelant la **répare** par un appel différent —
  `complete_resilient` enchaîne les plans de repli, chacun avec sa propre clé
  d'idempotence (invariant 6) ;
- les échecs gardent leur preuve : usage réel et sortie brute sont archivés avec
  la ligne `error` (invariant 9).

La session est passée par appel : la passerelle est sans état et peut servir
plusieurs sessions concurrentes (pré-passe parallèle, une session par chapitre).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import time
import warnings
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, TypeVar, cast

import httpx
from pydantic import BaseModel, ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import LlmCall
from factory.llm.adapter import (
    NoJsonError,
    extract_json,
    message_candidates,
    message_content,
    select_json_content,
)
from factory.llm.affinity import Limiter, ModelAffinityGate
from factory.llm.artifacts import ArtifactStore
from factory.llm.budget import Budget
from factory.llm.roles import REASONING_EFFORTS, ModelPrice, ModelsConfig, RoleConfig
from factory.llm.structured import build_json_schema_response, build_tool

if TYPE_CHECKING:
    from factory.llm.batch import BatchClient

T = TypeVar("T", bound=BaseModel)


class LlmError(RuntimeError):
    """Échec définitif d'un appel LLM (tous les modèles ont échoué)."""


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


# Transport injectable : (modèle, corps de requête) -> (contenu, usage, latence_ms).
# Permet de stubber la passerelle dans les tests sans réseau.
Transport = Callable[[str, dict[str, Any]], Awaitable[tuple[str, Usage, int]]]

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


def _relax_reasoning(body: dict[str, Any]) -> dict[str, Any] | None:
    """Requête dont le levier de raisonnement est relâché (le backend l'exige).

    Retire la **coupure** de la pensée (`reasoning.enabled: false`) et l'aligne
    sur le vocabulaire de l'inférence locale (`metadata.enable_thinking`), que
    tous les backends d'inférence comprennent. L'effort demandé est conservé :
    seul le veto « pas de pensée » est levé.

    `None` si la requête ne demandait pas de couper la pensée : le refus du
    backend ne serait alors pas imputable à ce levier (le cas est remonté tel
    quel).
    """
    reasoning = body.get("reasoning")
    if not isinstance(reasoning, dict) or reasoning.get("enabled") is not False:
        return None
    relaxed = dict(body)
    relaxed_reasoning = {k: v for k, v in reasoning.items() if k != "enabled"}
    if relaxed_reasoning:
        relaxed["reasoning"] = relaxed_reasoning
    else:
        relaxed.pop("reasoning", None)
    metadata = body.get("metadata")
    relaxed["metadata"] = (
        {**metadata, "enable_thinking": "true"} if isinstance(metadata, dict) else metadata
    )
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


# « mid » est le libellé de models.yaml normalisé vers la valeur du chat template.
_WIRE_EFFORTS = {"low": "low", "mid": "medium", "high": "high", "xhigh": "xhigh"}

#: Vocabulaire OpenRouter de l'effort de raisonnement (`reasoning.effort`).
#: `mid` → `medium` (le backend ne connaît pas « mid ») ; `xhigh` passe tel quel
#: (valeur native des chat templates Qwen3 **et** d'OpenRouter).
_WIRE_EFFORTS_OPENROUTER = dict(_WIRE_EFFORTS)


def reasoning_params(role: RoleConfig) -> dict[str, Any]:
    """Paramètres de requête OpenAI-compatible gérant le raisonnement du rôle.

    Les leviers sont émis dans **deux vocabulaires**, car les backends ne parlent
    pas la même langue (mesuré sur le backend courant et sur l'inférence locale) :

    - `metadata.enable_thinking` ("true"/"false") — convention de l'inférence
      locale (vLLM/SGLang/llama.cpp via le chat template du modèle) ;
    - `reasoning` (objet unifié OpenRouter) — `{"enabled": bool}` pour la
      bascule, `{"effort": "low|medium|high|xhigh"}` pour le niveau.

    Le **même** couple est envoyé dans les deux cas : un backend qui ignore un
    champ inconnu (vLLM, SGLang, llama.cpp, OpenRouter sur `metadata`) ne perd
    rien, et celui qui ne connaît qu'un des deux vocabulages obtient le levier
    voulu. Sans ce doublage, `thinking: false` était **sans effet** sur
    OpenRouter : `metadata.enable_thinking` y est ignoré et le modèle garde son
    raisonnement par défaut (`qwen/qwen3.8-flash` : `default_enabled: true`),
    d'où des tokens de pensée non budgétés sur le rôle `judge` (mesuré : 122
    tokens de raisonnement pour 11 tokens de contenu sur un appel de juge).

    - `thinking` → bascule prioritaire des deux côtés ;
    - `reasoning_effort` → envoyé UNIQUEMENT s'il est posé dans models.yaml ;
      sinon le champ est absent de la requête et le backend choisit seul son
      niveau (valeur par défaut du modèle quand la pensée est activée).

    Un rôle sans réglage n'envoie aucun paramètre (comportement inchangé).
    """
    if role.thinking is None and role.reasoning_effort is None:
        return {}
    state = "false" if role.thinking is False else "true"
    reasoning: dict[str, Any] = {"enabled": state == "true"}
    params: dict[str, Any] = {
        "metadata": {"enable_thinking": state},
        "reasoning": reasoning,
    }
    if role.reasoning_effort is not None:
        effort = _WIRE_EFFORTS[role.reasoning_effort]
        params["reasoning_effort"] = effort
        reasoning["effort"] = _WIRE_EFFORTS_OPENROUTER[role.reasoning_effort]
    return params


def estimate_cost(
    model: str,
    usage: Usage,
    *,
    batch: bool = False,
    price: ModelPrice | None = None,
) -> float:
    """Coût (USD) d'un appel à partir du tarif du modèle et des tokens.

    Tarif issu de la section `pricing` de `models.yaml` (USD par million de tokens,
    entrées / sorties) ; `batch=True` applique la remise du Batch API (×0.5).
    Modèle non tarifé → coût 0.0 et avertissement (dev/test : le suivi se fait alors
    sur les tokens). Le tarif est un levier de coût : il n'entre dans aucune clé
    d'idempotence ni dans le `context_hash` (invariant 6) — changer un tarif ne
    re-traduit rien.
    """
    if price is None:
        warnings.warn(
            f"aucun tarif configuré pour le modèle `{model}` : coût 0.0 "
            "(section `pricing` de models.yaml)",
            stacklevel=2,
        )
        return 0.0
    cost = (
        usage.input_tokens * price.input_per_mtok + usage.output_tokens * price.output_per_mtok
    ) / 1_000_000.0
    return cost * 0.5 if batch else cost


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
            raise LlmResponseError(f"aucun JSON exploitable : {exc}") from exc
    if not isinstance(data, dict):
        raise LlmResponseError(f"schéma non conforme : objet JSON attendu, obtenu {type(data).__name__}")
    try:
        return schema.model_validate(data)
    except ValidationError as exc:
        raise LlmResponseError(f"schéma non conforme : {exc}") from exc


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
    cost: float,
    idempotency_key: str,
    payload_ref: str | None,
    latency_ms: int,
    status: str,
    bible_version: int | None = None,
) -> LlmCall:
    """Journalise un appel LLM (invariant 9) : partagé synchrone / batch.

    `bible_version` (invariant 2/9) : version de bible effective au moment de
    l'appel ; `None` pour les appels hors bible (pré-passe amont, calibrage).
    """
    call = LlmCall(
        run_id=run_id,
        role=role,
        model=model,
        prompt_version=prompt_version,
        bible_version=bible_version,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cached_tokens=usage.cached_tokens,
        reasoning_tokens=usage.reasoning_tokens,
        latency_ms=latency_ms,
        cost_usd=cost,
        idempotency_key=idempotency_key,
        payload_ref=payload_ref,
        status=status,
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
        select(LlmCall).where(LlmCall.idempotency_key == idempotency_key).order_by(LlmCall.id)
    )
    rows = list(result.scalars().all())
    for row in rows:
        if row.status == "ok":
            return row
    return rows[0] if rows else None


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
        client: httpx.AsyncClient | None = None,
        json_mode: bool = True,
        limiter: Limiter | None = None,
        timeout: float = 600.0,
        max_attempts: int = 2,
        retry_backoff: float = 0.0,
    ) -> None:
        self.models = models
        self.artifacts = artifacts
        self.budget = budget
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.run_id = run_id
        self._transport = transport
        self._client = client
        self._owns_client = client is None
        # Verrou de création du client httpx partagé (finding 7) : deux appelants
        # concurrents ne peuvent pas créer chacun leur client — un seul pool est
        # possédé et fermé par `__aexit__`.
        self._client_lock = asyncio.Lock()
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
        # Profondeur de retry par défaut par modèle (tentatives d'un même appel
        # avant passage au modèle de repli) : réglage `FACTORY_LLM_MAX_ATTEMPTS`,
        # surchargeable par appel (`complete(max_attempts=...)`).
        self._default_max_attempts = max_attempts
        # Temporisation entre deux tentatives (secondes, double à chaque essai) :
        # absorbe les erreurs transitoires du backend au lieu de brûler les
        # tentatives en une seconde. `0` = retry immédiat (tests, stubs).
        self._retry_backoff = retry_backoff
        # Timeout transport (secondes) : borne read/write/pool des appels au backend,
        # connexion bornée à part (10 s). Contrairement aux réglages sémantiques
        # (modèle, raisonnement), sa modification n'invalide aucune clé
        # d'idempotence (invariant 6) — c'est un levier de livraison, pas de build.
        self.timeout = timeout
        # Client batch optionnel (rattaché par `build_gateway` quand `batch_enabled`) :
        # même set de dépendances (modèles, artefacts, budget, base_url, run_id, json_mode).
        self.batch: BatchClient | None = None
        # Transport de la sortie structurée : `json_schema` par défaut, `tool_call` après
        # un refus du backend (dégradation de livraison mémorisée pour le run).
        self._json_schema_supported: bool | None = None
        # Le repli automatique (`auto` → `tool_call`) est armé par `_complete` avant
        # chaque appel : il ne concerne que les rôles en mode `auto`.
        self._auto_tool_fallback = False
        # Modèles dont le backend **exige** le raisonnement (400 « Reasoning is
        # mandatory ») : le levier « coupe la pensée » n'y est plus envoyé, la
        # requête est servie avec le raisonnement (dégradation de livraison
        # assumée). Mémorisé par modèle pour ne pas re-tester à chaque appel.
        self._reasoning_mandatory: set[str] = set()

    @property
    def limiter(self) -> Limiter | None:
        """Borne des requêtes concurrentes au backend (None = illimité)."""
        return self._limiter

    @property
    def max_attempts(self) -> int:
        """Profondeur de retry par défaut par modèle (repli après épuisement)."""
        return self._default_max_attempts

    async def __aenter__(self) -> LlmGateway:
        # Création éager du client partagé (mode httpx uniquement) : pas de fenêtre
        # de création paresseuse concurrente ; en mode transport stub, aucun client
        # n'est nécessaire. Un client injecté est laissé à son propriétaire.
        if self._transport is None:
            await self._get_client()
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()

    def _build_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base_url,
            headers={"Authorization": f"Bearer {self.api_key}"},
            # Non-streaming : la réponse n'arrive qu'une fois la génération
            # complète — le read timeout (`self.timeout`) doit couvrir la
            # fenêtre la plus lente, pas seulement l'établissement du service.
            timeout=httpx.Timeout(self.timeout, connect=10.0),
        )

    async def _get_client(self) -> httpx.AsyncClient:
        """Client httpx partagé, créé exactement une fois (double-checked locking).

        La création paresseuse reste possible pour les appels hors context manager ;
        `asyncio.Lock` : deux coroutines concurrentes ne peuvent pas voir `None`
        et construire chacune leur client (le dernier écrasé serait fuyé, `__aexit__`
        ne fermant que le client courant).
        """
        if self._client is not None:
            return self._client
        async with self._client_lock:
            if self._client is None:
                self._client = self._build_client()
                self._owns_client = True
        return self._client

    async def complete(
        self,
        *,
        session: AsyncSession,
        role: str,
        messages: list[dict[str, str]],
        schema: type[T],
        idempotency_key: str,
        prompt_version: str | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        max_attempts: int | None = None,
        reasoning_effort: str | None = None,
        thinking: bool | None = None,
        bible_version: int | None = None,
    ) -> tuple[T, LlmCall]:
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
        temperature: float = 0.0,
        max_tokens: int | None = None,
        max_attempts: int | None = None,
        reasoning_effort: str | None = None,
        thinking: bool | None = None,
        bible_version: int | None = None,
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
        temperature: float = 0.0,
        bible_version: int | None = None,
    ) -> tuple[T, LlmCall]:
        """Appel LLM avec repli **nommé** sur sortie inexploitable.

        Une troncature ou une réponse sans JSON exploitable est un échec
        **déterministe** : la rejouer à l'identique est du temps perdu (le
        backend rend la même sortie). Chaque repli est donc un appel
        **différent**, avec **sa propre clé d'idempotence** : le résultat est
        rattaché à la façon dont il a été obtenu (invariant 6).

        Les autres échecs (transport) sont déjà retraités par la passerelle :
        ils remontent tels quels.
        """
        last: LlmResponseError | None = None
        for candidate in (plan, *replays):
            try:
                return await self.complete(
                    session=session,
                    role=candidate.role,
                    messages=candidate.messages,
                    schema=schema,
                    idempotency_key=candidate.key,
                    prompt_version=prompt_version,
                    temperature=temperature,
                    thinking=candidate.thinking,
                    bible_version=bible_version,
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
        temperature: float,
        max_tokens: int | None,
        max_attempts: int,
        reasoning_effort: str | None = None,
        thinking: bool | None = None,
        bible_version: int | None = None,
    ) -> tuple[object, LlmCall]:
        existing = await find_llm_call(session, idempotency_key)
        if existing is not None and existing.status == "ok" and existing.payload_ref:
            payload = self.artifacts.load(existing.payload_ref)
            return parse_content(payload["parsed"], schema), existing

        await self.budget.check(session)

        role_cfg = self.models.get(role)
        # Override d'effort par appel (C2.2) : appliqué sur la config résolue du
        # rôle, avant `reasoning_params` — le gateway est le seul à résoudre le
        # rôle en interne. La clé d'idempotence reflète le spec effectif calculé
        # en amont (invariant 6) : l'override doit y être cohérent. Les combos que
        # `_load_role` refuse au chargement sont aussi refusés ici (valeur hors
        # échelle, ou `thinking: false` — kill-switch opérateur jamais outrepassé).
        if reasoning_effort is not None:
            if role_cfg.thinking is False:
                raise ValueError(
                    f"rôle `{role}` : reasoning_effort={reasoning_effort!r} impossible, "
                    "`thinking: false` est un kill-switch opérateur (combinaison "
                    "refusée au chargement de models.yaml)"
                )
            if reasoning_effort not in REASONING_EFFORTS:
                raise ValueError(
                    f"rôle `{role}` : reasoning_effort={reasoning_effort!r} invalide "
                    f"(attendu : {', '.join(REASONING_EFFORTS)})"
                )
            role_cfg = replace(role_cfg, reasoning_effort=reasoning_effort)
        # Bascule de la pensée **par appel** (levier de requête, comme le timeout) :
        # le remède d'un appel qui boucle dans sa trace de raisonnement (mesuré :
        # rôle `analyst`, pliage de résumé de w009 — 80 840 caractères de trace en
        # répétition, sortie tronquée). Couper la pensée coupe aussi l'effort : la
        # combinaison `thinking: false` + `reasoning_effort` est refusée au
        # chargement de models.yaml, elle ne peut pas être introduite par un
        # repli. La clé d'idempotence reste la responsabilité de l'appelant : il
        # doit y refléter la variante (invariant 6).
        if thinking is not None and thinking != role_cfg.thinking:
            role_cfg = (
                replace(role_cfg, thinking=False, reasoning_effort=None)
                if not thinking
                else replace(role_cfg, thinking=True)
            )
        models_to_try = [role_cfg.model]
        if role_cfg.fallback:
            models_to_try.append(role_cfg.fallback)
        # Raisonnement porté par le rôle (s'applique au modèle principal et au repli).
        reasoning = reasoning_params(role_cfg)
        # Plafond de sortie (`max_token` par rôle) : valeur explicite de l'appel prioritaire,
        # puis réglage du rôle ; absent des deux → aucun `max_tokens` dans la requête.
        if max_tokens is None:
            max_tokens = role_cfg.max_token

        last_error: Exception | None = None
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
        total_attempts = len(models_to_try) * max_attempts
        attempt_index = 0
        for model in models_to_try:
            for _attempt in range(max_attempts):
                attempt_index += 1
                usage = Usage()
                latency_ms = 0
                try:
                    content, usage, latency_ms = await self._call_model(
                        model, messages, tool=tool, temperature=temperature, max_tokens=max_tokens,
                        reasoning=reasoning, response_format=response_format,
                    )
                    parsed = parse_content(content, schema)
                except asyncio.CancelledError:
                    # Arrêt opérateur (job annulé) : la requête en vol est
                    # abandonnée et l'annulation est propagée — pas de relance,
                    # pas de tentative suivante, donc aucune nouvelle requête.
                    # La tentative est journalisée (invariant 9 : un appel
                    # interrompu reste visible) ; son coût réel est inconnu
                    # (requête abortée en cours de génération) → 0.
                    with contextlib.suppress(Exception):
                        await log_llm_call(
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
                        )
                        await session.commit()
                    raise
                except Exception as exc:
                    # Filet large (invariant : tout appel échoué passe par le retry
                    # et la chaîne de replis) : les chemins de parsing sont
                    # normalisés en `LlmResponseError`, mais aucune exception —
                    # parsing, transport ou backend — ne doit échapper sans trace.
                    last_error = exc
                    # Provenance de l'échec : l'usage réel et la sortie brute sont
                    # conservés quand l'appel les a produits (troncature : 16 384
                    # tokens de sortie pour 0 exploitable) — sans eux, l'échec
                    # reste inexpliqué (0 token journalisé, invariant 9).
                    failure_usage = getattr(exc, "usage", None)
                    if failure_usage is None:
                        failure_usage = usage
                    failure_raw = getattr(exc, "raw", None)
                    failure_latency = getattr(exc, "latency_ms", 0) or latency_ms
                    # Chaque tentative échouée est journalisée `status="error"`
                    # (invariant 9 : provenance complète, y compris retries et replis).
                    # La ligne n'est jamais un cache : seules les clés `ok` sont reprises.
                    await log_llm_call(
                        session=session,
                        run_id=self.run_id,
                        role=role,
                        model=model,
                        prompt_version=prompt_version,
                        usage=failure_usage,
                        cost=estimate_cost(
                            model, failure_usage, price=self.models.price(model)
                        ),
                        idempotency_key=idempotency_key,
                        payload_ref=(
                            self.artifacts.store({"error": str(exc), "raw": failure_raw})
                            if failure_raw
                            else None
                        ),
                        latency_ms=failure_latency,
                        status="error",
                        bible_version=bible_version,
                    )
                    # Invariant 9 : les lignes `error` survivent au rollback de la
                    # phase si l'échec se propage (sinon plus aucune trace : les
                    # tentatives échouées n'étaient journalisées nulle part).
                    await session.commit()
                    # Troncature = échec **déterministe** : à requête et température
                    # identiques, le backend rend la même sortie tronquée. La
                    # rejouer à l'identique est donc du temps perdu (90 s mesurés
                    # par tentative) : on passe directement au modèle de repli du
                    # rôle ; à défaut de repli, l'erreur remonte typée
                    # (`LlmTruncatedError`) pour que l'appelant puisse la
                    # **réparer** par un appel différent (clé d'idempotence
                    # différente — `complete_resilient`). À température non nulle,
                    # la génération n'est plus déterministe : le retry classique
                    # s'applique.
                    if isinstance(exc, LlmTruncatedError) and temperature == 0.0:
                        break
                    # Temporisation avant la tentative suivante : une erreur
                    # transitoire (backend saturé, 502, changement de poids) ne
                    # doit pas être rejouée à la milliseconde — sans cela, les
                    # `max_attempts` sont brûlés en une seconde et le chapitre
                    # échoue pour une panne de quelques secondes. Même effet que
                    # le backoff d'activité Temporal (`RETRY_POLICY`), mais
                    # dans l'exécuteur local. Annulable : un arrêt pendant la
                    # temporisation reste instantané.
                    if attempt_index < total_attempts and self._retry_backoff > 0:
                        await asyncio.sleep(self._retry_backoff * (2 ** (attempt_index - 1)))
                    continue
                cost = estimate_cost(model, usage, price=self.models.price(model))
                stored = parsed.model_dump(mode="json") if isinstance(parsed, BaseModel) else parsed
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
                )
                return parsed, call
        if isinstance(last_error, LlmTruncatedError):
            # Troncature : l'échec est déterministe, il n'a pas été rejoué à
            # l'identique. Elle remonte **typée** pour que l'appelant puisse la
            # réparer par un appel différent (requête resserrée, pensée coupée) —
            # avec sa propre clé d'idempotence (invariant 6).
            raise LlmTruncatedError(
                f"rôle `{role}` : sortie structurée tronquée sur tous les modèles "
                f"({last_error})",
                usage=getattr(last_error, "usage", None),
                raw=getattr(last_error, "raw", None),
            ) from last_error
        if isinstance(last_error, LlmResponseError):
            # Sortie inexploitable (vide, sans JSON exploitable, non conforme au
            # schéma) : même classe d'échec qu'une troncature — la requête a été
            # servie, mais la réponse ne vaut rien. Le **type** est conservé pour
            # que l'appelant puisse réparer par un appel différent
            # (`complete_resilient`) ; le message garde le contexte (rôle, modèles
            # tentés) pour l'opérateur.
            raise LlmResponseError(
                f"rôle `{role}` : tous les modèles ont échoué ({last_error})"
            ) from last_error
        raise LlmError(
            f"rôle `{role}` : tous les modèles ont échoué "
            f"({type(last_error).__name__}: {last_error})"
        )

    async def _call_model(
        self,
        model: str,
        messages: list[dict[str, str]],
        *,
        tool: dict[str, Any] | None,
        temperature: float,
        max_tokens: int | None,
        reasoning: dict[str, Any] | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> tuple[str, Usage, int]:
        body: dict[str, Any] = {"model": model, "messages": messages, "temperature": temperature}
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
        # Gestion du raisonnement du rôle (thinking/reasoning_effort) : leviers par requête.
        body.update(reasoning or {})
        if model in self._reasoning_mandatory:
            # Modèle connu comme exigeant le raisonnement : on n'insiste plus avec
            # le levier « coupe la pensée » (le backend le refuse), la requête est
            # servie telle quelle, avec la pensée.
            relaxed = _relax_reasoning(body)
            if relaxed is not None:
                body = relaxed

        structured = _schema_present(body)
        if self._limiter is None:
            return await self._dispatch(model, body, tool=tool, structured=structured)
        # File d'attente : au plus N requêtes en vol vers le backend, les autres
        # patientent ici ; chaque tentative (repli inclus) passe par la file.
        # Porte d'affinité : la place est demandée **pour ce modèle** — les
        # requêtes d'un même modèle se suivent (O2), avec une borne d'équité
        # (l'autre modèle n'attend jamais plus que `batch` requêtes).
        if isinstance(self._limiter, ModelAffinityGate):
            async with self._limiter.slot(model):
                return await self._dispatch(model, body, tool=tool, structured=structured)
        async with self._limiter:
            return await self._dispatch(model, body, tool=tool, structured=structured)

    async def _dispatch(
        self,
        model: str,
        body: dict[str, Any],
        *,
        tool: dict[str, Any] | None,
        structured: bool,
    ) -> tuple[str, Usage, int]:
        """Envoie la requête, avec repli de transport si le backend refuse le champ.

        Repli `auto` : un backend qui ne connaît pas `response_format: json_schema`
        le signale en 4xx ; on repasse alors sur le function calling (`tools` +
        `tool_choice`) pour le reste du run. Dégradation de **livraison** : le
        contrat (schéma strict, requête) ne change pas, seule la façon dont le
        backend la rend change. Le repli est mémorisé (`_json_schema_supported`)
        pour ne pas re-tester un backend qui a déjà refusé.

        Repli « raisonnement obligatoire » : certains endpoints **exigent** le
        raisonnement et refusent qu'on le coupe (400 « Reasoning is mandatory »).
        La requête est alors rejouée **avec** le raisonnement : le contenu rendu
        est conforme au schéma, mais la trace de pensée réapparaît (tokens
        supplémentaires, coût). C'est une dégradation de livraison assumée —
        l'alternative (échec de l'appel) condamnerait le rôle sur ce modèle. Le
        refus est mémorisé pour le modèle (`_reasoning_mandatory`) : les
        requêtes suivantes n'insistent plus.
        """
        try:
            return await self._send_request(model, body, structured=structured)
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
            return await self._send_request(model, fallback_body, structured=structured)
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
            return await self._send_request(model, relaxed, structured=structured)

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
        self, model: str, body: dict[str, Any], *, structured: bool = False
    ) -> tuple[str, Usage, int]:
        """Émission d'une requête (transport injectable ou httpx) et parsing.

        Appelée sous le limiteur de concurrence éventuel : le chronomètre démarre
        ici, la latence journalisée exclut donc l'attente en file. Tout défaut de
        corps de réponse (200 non JSON, `choices` vide/absent, message illisible,
        usage à `null`) est normalisé en `LlmResponseError` — ou dégradé sûrement
        pour l'usage — afin que la tentative échouée soit journalisée puis
        retentée par la boucle de `_complete`, jamais tuée par une exception brute.
        """
        if self._transport is not None:
            return await self._transport(model, body)

        client = await self._get_client()
        start = time.perf_counter()
        resp = await client.post("/chat/completions", json=body)
        latency_ms = int((time.perf_counter() - start) * 1000)
        if resp.status_code >= 400:
            if _is_unsupported_json_schema(resp.status_code, resp.text):
                raise JsonSchemaUnsupported(f"HTTP {resp.status_code} : {resp.text[:500]}")
            if _is_mandatory_reasoning(resp.status_code, resp.text):
                raise ReasoningMandatory(f"HTTP {resp.status_code} : {resp.text[:500]}")
            raise LlmResponseError(f"HTTP {resp.status_code} : {resp.text[:500]}")
        try:
            data = resp.json()
        except ValueError as exc:
            raise LlmResponseError(f"réponse non JSON : {resp.text[:300]}") from exc
        if not isinstance(data, dict):
            raise LlmResponseError(f"réponse non JSON : {str(data)[:300]}")
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LlmResponseError(f"réponse sans choices : {str(data)[:300]}")
        first = choices[0]
        message = first.get("message") if isinstance(first, dict) else None
        if not isinstance(message, dict):
            raise LlmResponseError(f"réponse sans message : {str(data)[:300]}")
        # Sortie **tronquée** : le plafond `max_tokens` a été atteint au milieu de
        # la génération. En sortie structurée, la réponse est alors incomplète :
        # la « sauver » (extraction du premier objet JSON équilibré) produirait un
        # verdict faux, silencieusement accepté. Elle est donc refusée : la
        # tentative est journalisée (usage + sortie brute conservés) puis
        # rejouée sur un **appel différent** — rejouer la même requête ne
        # donnerait pas un autre résultat (échec déterministe).
        if structured and first.get("finish_reason") == "length":
            raise LlmTruncatedError(
                "réponse structurée tronquée (plafond max_tokens atteint) : "
                "la sortie n'est pas une instance complète du schéma",
                usage=parse_usage(data.get("usage")),
                raw=_response_content(message, structured=structured),
                latency_ms=latency_ms,
            )
        # Extracteur partagé (adapter) : tool_calls, content, reasoning — même
        # parsing que la voie batch (symétrie, invariant 9). En sortie structurée,
        # on retient le premier champ *exploitable*, pas le premier présent.
        content = _response_content(message, structured=structured)
        if not content or not content.strip():
            raise LlmResponseError("réponse vide")
        return content, parse_usage(data.get("usage")), latency_ms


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
