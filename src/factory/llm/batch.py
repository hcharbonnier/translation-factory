"""Appel LLM par lot (Batch API OpenAI-compatible) : `files` → `batches` → sortie.

Le Batch API traite les requêtes hors-ligne (fenêtre de complétion, coût réduit) au
lieu de l'appel synchrone `chat/completions`. Chaque requête du lot est identifiée par
sa clé d'idempotence (invariant 1 : IDs/versions, jamais de texte brut) ; les requêtes
déjà traitées avec succès (ligne `llm_calls` en `status=ok`) sont exclues du lot, ce qui
rend la soumission idempotente. Chaque réponse est journalisée dans `llm_calls` — succès
(`status=ok`, payload archivé) comme tentatives échouées (`status="error"`, jamais un
cache) — pour la provenance complète (invariant 9).

Un lot ne doit jamais produire un résultat partiel silencieux : les requêtes en échec
sont remontées à l'appelant (qui lève `BatchError`) ; un échec du cycle de vie du lot
(upload → soumission → polling → téléchargement) journalise chaque requête encore en
vol (`status="error"`, invariant 9) et lève `BatchError`. Comme seules les clés `ok`
sont consolidées, la reprise re-soumet uniquement les échecs, les succès étant déjà
persistés.

Le transport est injectable (`list[requête JSONL] -> list[sortie JSONL]`) : il porte
l'aller-retour complet (upload, batch, polling, téléchargement) et permet de tester la
construction du JSONL, le saut d'idempotence, le parsing et la journalisation sans réseau.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import LlmCall
from factory.llm.adapter import message_candidates, message_content, select_json_content
from factory.llm.artifacts import ArtifactStore
from factory.llm.budget import Budget
from factory.llm.gateway import (
    LlmError,
    Usage,
    estimate_cost,
    find_llm_call,
    json_schema_for,
    log_llm_call,
    parse_content,
    parse_usage,
    reasoning_params,
    tool_for,
)
from factory.llm.roles import ModelsConfig


class BatchError(LlmError):
    """Échec d'au moins une requête du lot (les succès sont déjà persistés)."""


@dataclass(frozen=True)
class BatchRequest:
    """Une requête du lot, adressée par clé d'idempotence (invariant 1)."""

    idempotency_key: str
    messages: list[dict[str, str]]
    schema: type[BaseModel] | None
    prompt_version: str | None = None
    temperature: float = 0.0
    max_tokens: int | None = None
    # Version de bible effective (invariant 2/9), journalisée dans `llm_calls` ;
    # None pour les appels hors bible (pré-passe amont, calibrage).
    bible_version: int | None = None


# Transport injectable : lignes de requête JSONL -> lignes de sortie JSONL.
BatchTransport = Callable[[list[dict[str, Any]]], Awaitable[list[dict[str, Any]]]]

# Statuts « en vol » du Batch API : `finalizing` n'est pas un statut terminal,
# le téléchargement n'est possible qu'à `completed`.
_IN_FLIGHT_STATUSES = ("validating", "in_progress", "finalizing")


def _request_line(
    model: str,
    req: BatchRequest,
    *,
    tool: dict[str, Any] | None = None,
    response_format: dict[str, Any] | None = None,
    json_mode: bool,
    reasoning: dict[str, Any] | None = None,
    max_tokens: int | None = None,
) -> dict[str, Any]:
    """Une ligne d'entrée du JSONL du lot (`custom_id` = clé d'idempotence).

    Même construction de corps que la voie synchrone (`_call_model`) : le
    transport de la sortie structurée est celui du rôle (`output_mode`) —
    `response_format: json_schema` (même schéma strict, aucun *tool call*
    requis) ou function calling (`tools` + `tool_choice`, indépendant de
    `json_mode`) ; sans schéma, `response_format: json_object` si actif.
    `max_tokens` : valeur explicite de la requête, sinon réglage `max_token` du
    rôle ; `None` → aucun plafond.

    Le lot est hors-ligne : pas de repli de transport en cours de route (un
    backend qui refuse `response_format` fait échouer la requête du lot, que
    l'appelant reprend par la voie synchrone).
    """
    body: dict[str, Any] = {
        "model": model,
        "messages": req.messages,
        "temperature": req.temperature,
    }
    if max_tokens is not None:
        body["max_tokens"] = max_tokens
    if response_format is not None:
        body["response_format"] = response_format
    elif tool is not None:
        body["tools"] = [tool]
        body["tool_choice"] = {
            "type": "function",
            "function": {"name": tool["function"]["name"]},
        }
    elif json_mode:
        body["response_format"] = {"type": "json_object"}
    # Mêmes leviers de raisonnement que la voie synchrone (invariant 9).
    body.update(reasoning or {})
    return {
        "custom_id": req.idempotency_key,
        "method": "POST",
        "url": "/chat/completions",
        "body": body,
    }


def _format_error(err: Any, fallback: str) -> str:
    if isinstance(err, str) and err.strip():
        return err
    if isinstance(err, dict):
        return str(err.get("message") or err)
    return fallback if err is None else str(err)


def _read_response(
    line: dict[str, Any] | None, req: BatchRequest
) -> tuple[object | None, str, Usage, str | None]:
    """Parses brut d'une ligne de sortie du lot.

    Retourne `(objet parsé, contenu brut, usage, message d'erreur)` — le dernier
    élément est `None` si et seulement si le parsing réussit. Toute structure
    inattendue (status_code non numérique, `choices` absent, tool call malformé,
    usage à `null`) est normalisée en message d'erreur ou dégradée sûrement :
    aucune exception de parsing ne doit échapper à la journalisation.
    """
    if line is None:
        return None, "", Usage(), "absente du résultat du lot"
    response = line.get("response") or {}
    status_code = int(response.get("status_code", 0) or 0)
    body = response.get("body") or {}
    usage = parse_usage(body.get("usage")) if isinstance(body, dict) else Usage()
    if status_code != 200:
        err = body.get("error") or response.get("error") or line.get("error")
        return None, "", usage, _format_error(err, f"HTTP {status_code}")
    message = body["choices"][0]["message"]
    # Même extraction que la voie synchrone (symétrie, invariant 9) : en sortie
    # structurée, on retient le premier champ *exploitable* parmi les arguments du
    # *tool call*, `content` et `reasoning`.
    if req.schema is not None:
        raw = select_json_content(message_candidates(message))
    else:
        raw = message_content(message)
    if not raw or not raw.strip():
        return None, "", usage, "réponse vide"
    try:
        parsed = parse_content(raw, req.schema)
    except (LlmError, ValueError) as exc:
        return None, "", usage, f"réponse non conforme : {exc}"
    return parsed, raw, usage, None


class BatchClient:
    def __init__(
        self,
        *,
        models: ModelsConfig,
        artifacts: ArtifactStore,
        budget: Budget,
        base_url: str,
        api_key: str = "",
        run_id: str | None = None,
        json_mode: bool = True,
        transport: BatchTransport | None = None,
        completion_window: str = "24h",
        poll_interval: float = 5.0,
        max_wait: float = 86400.0,
        timeout: float = 600.0,
    ) -> None:
        self.models = models
        self.artifacts = artifacts
        self.budget = budget
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.run_id = run_id
        self.json_mode = json_mode
        self._transport = transport
        self.completion_window = completion_window
        self.poll_interval = poll_interval
        self.max_wait = max_wait
        # Même borne transport que la voie synchrone (invariant 9) : l'upload d'un
        # lot JSONL massif et le polling partagent le timeout par appel du rôle.
        self.timeout = timeout

    async def run(
        self,
        *,
        session: AsyncSession,
        role: str,
        requests: list[BatchRequest],
        max_attempts: int = 2,
    ) -> tuple[dict[str, tuple[object, LlmCall]], dict[str, str]]:
        """Soumet `requests` (rôle `role`) au lot et journalise les succès.

        Retourne `(résultats, échecs)` : `résultats` est `{clé: (objet parsé, ligne
        llm_calls)}` pour les requêtes réussies (nouvelles ou reprises par idempotence),
        `échecs` est `{clé: message}` pour celles en échec après les replis. Le lot est
        idempotent : les clés déjà `ok` en `llm_calls` ne sont pas re-soumises.

        Symétrie avec la voie synchrone (invariant 9) : chaîne principal → repli,
        `max_attempts` tours par modèle, seules les clés en échec sont re-soumises.
        """
        results: dict[str, tuple[object, LlmCall]] = {}
        pending: list[BatchRequest] = []
        for req in requests:
            existing = await find_llm_call(session, req.idempotency_key)
            if existing is not None and existing.status == "ok" and existing.payload_ref:
                payload = self.artifacts.load(existing.payload_ref)
                results[req.idempotency_key] = (parse_content(payload["parsed"], req.schema), existing)
            else:
                pending.append(req)

        failures: dict[str, str] = {}
        if pending:
            await self.budget.check(session)
            role_cfg = self.models.get(role)
            # Même chaîne de modèles que la voie synchrone : principal puis repli,
            # `max_attempts` tours par modèle (retries équivalents, invariant 9).
            models_to_try = [role_cfg.model]
            if role_cfg.fallback:
                models_to_try.append(role_cfg.fallback)
            for model in models_to_try:
                for _attempt in range(max_attempts):
                    if not pending:
                        break
                    reasoning = reasoning_params(role_cfg)
                    # Transport de la sortie structurée : même réglage de rôle que la
                    # voie synchrone (`output_mode`), même schéma strict.
                    use_json_schema = (
                        req.schema is not None
                        and role_cfg.output_mode in ("json_schema", "auto")
                    )
                    # Plafond de sortie : valeur explicite de la requête prioritaire, puis
                    # réglage `max_token` du rôle ; sinon aucun `max_tokens` dans la requête
                    # (même résolution que la voie synchrone, invariant 9).
                    lines = [
                        _request_line(
                            model,
                            req,
                            tool=tool_for(req.schema, role) if req.schema is not None else None,
                            response_format=(
                                json_schema_for(req.schema, role)
                                if use_json_schema and req.schema is not None
                                else None
                            ),
                            json_mode=self.json_mode,
                            reasoning=reasoning,
                            max_tokens=(
                                req.max_tokens if req.max_tokens is not None else role_cfg.max_token
                            ),
                        )
                        for req in pending
                    ]
                    try:
                        responses = await self._dispatch(lines)
                    except Exception as exc:
                        # Échec terminal du cycle de vie du lot (upload, soumission,
                        # polling, téléchargement, statut autre que `completed`) :
                        # chaque requête encore en vol est journalisée `status="error"`
                        # (invariant 9 : la provenance du lot payé n'est jamais
                        # perdue) puis l'échec est remonté en `BatchError` — jamais
                        # une exception httpx brute (docstring de la classe).
                        message = _format_error(exc, "échec du dispatch du lot")
                        for req in pending:
                            await self._log_failure(
                                session, role, model, req, f"dispatch du lot : {message}"
                            )
                        raise BatchError(f"dispatch du lot (modèle `{model}`) : {message}") from exc
                    by_id = {line.get("custom_id"): line for line in responses}
                    still_failing: list[BatchRequest] = []
                    for req in pending:
                        parsed, call, err = await self._record_response(
                            session, role, model, req, by_id.get(req.idempotency_key)
                        )
                        if err is None and parsed is not None and call is not None:
                            results[req.idempotency_key] = (parsed, call)
                            failures.pop(req.idempotency_key, None)
                        else:
                            still_failing.append(req)
                            failures[req.idempotency_key] = err or "échec inconnu"
                    pending = still_failing
        return results, failures

    async def _record_response(
        self,
        session: AsyncSession,
        role: str,
        model: str,
        req: BatchRequest,
        line: dict[str, Any] | None,
    ) -> tuple[object | None, LlmCall | None, str | None]:
        """Parses une ligne de sortie du lot.

        Retourne `(objet, ligne llm_calls, None)` si succès (et journalise la ligne,
        invariant 9), sinon `(None, None, message d'erreur)`. Les échecs sont
        journalisés `status="error"` (invariant 9 : provenance complète) ; ils ne sont
        jamais un cache — seules les clés `ok` sont reprises — donc la reprise
        re-soumet la clé (idempotence préservée). Parité avec la voie synchrone :
        aucune exception de parsing (`choices` absent, tool call malformé, usage à
        `null`, status_code non numérique) n'échappe sans être journalisée.
        """
        try:
            parsed, raw, usage, err = _read_response(line, req)
        except Exception as exc:
            parsed, raw, usage, err = None, "", Usage(), f"structure de réponse inattendue : {exc}"
        if err is not None or parsed is None:
            return await self._log_failure(
                session, role, model, req, err or "échec inconnu", usage=usage
            )
        stored = parsed.model_dump(mode="json") if isinstance(parsed, BaseModel) else parsed
        payload_ref = self.artifacts.store({"parsed": stored, "raw": raw})
        call = await log_llm_call(
            session=session,
            run_id=self.run_id,
            role=role,
            model=model,
            prompt_version=req.prompt_version,
            usage=usage,
            cost=estimate_cost(model, usage, batch=True, price=self.models.price(model)),
            idempotency_key=req.idempotency_key,
            payload_ref=payload_ref,
            latency_ms=0,
            status="ok",
            bible_version=req.bible_version,
        )
        return parsed, call, None

    async def _log_failure(
        self,
        session: AsyncSession,
        role: str,
        model: str,
        req: BatchRequest,
        message: str,
        *,
        usage: Usage | None = None,
    ) -> tuple[None, None, str]:
        """Journalise une tentative échouée du lot (`status="error"`, invariant 9).

        `usage` : tokens réellement consommés quand la réponse les porte (HTTP 200
        en échec de parsing, parité avec la voie synchrone) — le coût journalisé
        reste celui de la tentative.
        """
        used = usage if usage is not None else Usage()
        await log_llm_call(
            session=session,
            run_id=self.run_id,
            role=role,
            model=model,
            prompt_version=req.prompt_version,
            usage=used,
            cost=estimate_cost(model, used, batch=True, price=self.models.price(model)),
            idempotency_key=req.idempotency_key,
            payload_ref=None,
            latency_ms=0,
            status="error",
            bible_version=req.bible_version,
        )
        return None, None, message

    async def _dispatch(self, lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if self._transport is not None:
            return await self._transport(lines)
        return await self._http_dispatch(lines)

    async def _http_dispatch(self, lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Aller-retour réel : upload du JSONL → batch → polling → téléchargement.

        Le client HTTP est borné à la soumission (`async with`) : aucune connexion
        n'est laissée ouverte au-delà de l'appel (pas de client partagé à fermer).
        Tout échec du cycle de vie (upload, soumission, polling, téléchargement,
        statut terminal autre que `completed`) lève `BatchError` — jamais une
        exception httpx brute (docstring de la classe).
        """
        payload = "\n".join(json.dumps(line, ensure_ascii=False) for line in lines)
        try:
            async with httpx.AsyncClient(
                base_url=self.base_url,
                headers={"Authorization": f"Bearer {self.api_key}"},
                timeout=httpx.Timeout(self.timeout, connect=10.0),
            ) as client:
                up = await client.post(
                    "/files",
                    files={"file": ("requests.jsonl", payload.encode("utf-8"), "application/jsonl")},
                    data={"purpose": "batch"},
                )
                up.raise_for_status()
                file_id = up.json()["id"]

                batch = await client.post(
                    "/batches",
                    json={
                        "input_file_id": file_id,
                        "endpoint": "/chat/completions",
                        "completion_window": self.completion_window,
                        "metadata": {"run_id": self.run_id or "", "source": "translation-factory"},
                    },
                )
                batch.raise_for_status()
                batch_id = batch.json()["id"]

                deadline = time.monotonic() + self.max_wait
                info = await self._batch_info(client, batch_id)
                # `finalizing` est encore en vol : le lot n'est terminé qu'à
                # `completed` (ou à un statut terminal d'échec).
                while info.get("status") in _IN_FLIGHT_STATUSES:
                    if time.monotonic() >= deadline:
                        raise BatchError(f"batch `{batch_id}` : délai max ({self.max_wait:.0f}s) dépassé")
                    await asyncio.sleep(self.poll_interval)
                    info = await self._batch_info(client, batch_id)
                if info.get("status") != "completed":
                    raise BatchError(f"batch `{batch_id}` terminé en `{info.get('status')}`")

                out = await client.get(f"/files/{info['output_file_id']}/content")
                out.raise_for_status()
                return [json.loads(line) for line in out.text.splitlines() if line.strip()]
        except BatchError:
            raise
        except Exception as exc:
            # Normalisation : httpx, JSON invalide, clés de réponse absentes… →
            # `BatchError` (le run() journalise alors les requêtes en vol).
            raise BatchError(f"dispatch du lot impossible : {exc}") from exc

    async def _batch_info(self, client: httpx.AsyncClient, batch_id: str) -> dict[str, Any]:
        """État courant du lot ; toute réponse illisible est un `BatchError`."""
        info = (await client.get(f"/batches/{batch_id}")).json()
        if not isinstance(info, dict):
            raise BatchError(f"batch `{batch_id}` : état illisible {str(info)[:200]}")
        return info
