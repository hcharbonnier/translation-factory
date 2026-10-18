"""Appel LLM par lot (Batch API OpenAI-compatible) : `files` → `batches` → sortie.

Le Batch API traite les requêtes hors-ligne (fenêtre de complétion, coût réduit) au
lieu de l'appel synchrone `chat/completions`. Chaque requête du lot est identifiée par
sa clé d'idempotence (invariant 1 : IDs/versions, jamais de texte brut) ; les requêtes
déjà traitées avec succès (ligne `llm_calls` en `status=ok`) sont exclues du lot, ce qui
rend la soumission idempotente. Chaque réponse est journalisée dans `llm_calls` — succès
(`status=ok`, payload archivé) comme tentatives échouées (`status="error"`, jamais un
cache) — pour la provenance complète (invariant 9).

Un lot ne doit jamais produire un résultat partiel silencieux : les requêtes en échec
sont remontées à l'appelant (qui lève `BatchError`) ; comme seules les clés `ok` sont
consolidées, la reprise re-soumet uniquement les échecs, les succès étant déjà persistés.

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
from factory.llm.adapter import message_content
from factory.llm.artifacts import ArtifactStore
from factory.llm.budget import Budget
from factory.llm.gateway import (
    LlmError,
    Usage,
    estimate_cost,
    find_llm_call,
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


# Transport injectable : lignes de requête JSONL -> lignes de sortie JSONL.
BatchTransport = Callable[[list[dict[str, Any]]], Awaitable[list[dict[str, Any]]]]


def _request_line(
    model: str,
    req: BatchRequest,
    *,
    tool: dict[str, Any] | None = None,
    json_mode: bool,
    reasoning: dict[str, Any] | None = None,
    max_tokens: int | None = None,
) -> dict[str, Any]:
    """Une ligne d'entrée du JSONL du lot (`custom_id` = clé d'idempotence).

    Même construction de corps que la voie synchrone (`_call_model`) : un schéma
    implique le function calling (`tools` + `tool_choice`, indépendant de
    `json_mode`), sans schéma `response_format: json_object` si actif. `max_tokens` :
    valeur explicite de la requête, sinon réglage `max_token` du rôle ; `None` →
    aucun plafond.
    """
    body: dict[str, Any] = {
        "model": model,
        "messages": req.messages,
        "temperature": req.temperature,
    }
    if max_tokens is not None:
        body["max_tokens"] = max_tokens
    if tool is not None:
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
                    # Plafond de sortie : valeur explicite de la requête prioritaire, puis
                    # réglage `max_token` du rôle ; sinon aucun `max_tokens` dans la requête
                    # (même résolution que la voie synchrone, invariant 9).
                    lines = [
                        _request_line(
                            model,
                            req,
                            tool=tool_for(req.schema, role) if req.schema is not None else None,
                            json_mode=self.json_mode,
                            reasoning=reasoning,
                            max_tokens=(
                                req.max_tokens if req.max_tokens is not None else role_cfg.max_token
                            ),
                        )
                        for req in pending
                    ]
                    responses = await self._dispatch(lines)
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
        re-soumet la clé (idempotence préservée).
        """
        if line is None:
            return await self._log_failure(
                session, role, model, req, "absente du résultat du lot"
            )
        response = line.get("response") or {}
        status_code = int(response.get("status_code", 0) or 0)
        body = response.get("body") or {}
        if status_code != 200:
            err = body.get("error") or response.get("error") or line.get("error")
            return await self._log_failure(
                session, role, model, req, _format_error(err, f"HTTP {status_code}")
            )
        try:
            message = body["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as exc:
            return await self._log_failure(
                session, role, model, req, f"structure de réponse inattendue : {exc}"
            )
        raw = message_content(message)
        if not raw or not raw.strip():
            return await self._log_failure(session, role, model, req, "réponse vide")
        try:
            parsed = parse_content(raw, req.schema)
        except (LlmError, ValueError) as exc:
            return await self._log_failure(
                session, role, model, req, f"réponse non conforme : {exc}"
            )
        stored = parsed.model_dump(mode="json") if isinstance(parsed, BaseModel) else parsed
        payload_ref = self.artifacts.store({"parsed": stored, "raw": raw})
        usage = parse_usage(body.get("usage"))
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
        )
        return parsed, call, None

    async def _log_failure(
        self,
        session: AsyncSession,
        role: str,
        model: str,
        req: BatchRequest,
        message: str,
    ) -> tuple[None, None, str]:
        """Journalise une tentative échouée du lot (`status="error"`, invariant 9)."""
        await log_llm_call(
            session=session,
            run_id=self.run_id,
            role=role,
            model=model,
            prompt_version=req.prompt_version,
            usage=Usage(),
            cost=estimate_cost(model, Usage(), batch=True, price=self.models.price(model)),
            idempotency_key=req.idempotency_key,
            payload_ref=None,
            latency_ms=0,
            status="error",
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
        """
        payload = "\n".join(json.dumps(line, ensure_ascii=False) for line in lines)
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
            info = (await client.get(f"/batches/{batch_id}")).json()
            while info["status"] in ("validating", "in_progress"):
                if time.monotonic() >= deadline:
                    raise LlmError(f"batch `{batch_id}` : délai max ({self.max_wait:.0f}s) dépassé")
                await asyncio.sleep(self.poll_interval)
                info = (await client.get(f"/batches/{batch_id}")).json()
            if info["status"] != "completed":
                raise BatchError(f"batch `{batch_id}` terminé en `{info['status']}`")

            out = await client.get(f"/files/{info['output_file_id']}/content")
            out.raise_for_status()
            return [json.loads(line) for line in out.text.splitlines() if line.strip()]
