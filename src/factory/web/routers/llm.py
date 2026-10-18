"""Webui : configuration LLM — consultation et test (aucun hébergement dans le projet).

La conf est **déclarative** (`.env` + `models.yaml`, versionnés au déploiement) :
l'UI la montre et permet de la **tester** (appel minimal tracé via la passerelle,
rôle demandé, journal `llm_calls`), elle ne la modifie pas à l'exécution.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from factory.llm.roles import load_models
from factory.web import audit
from factory.web.deps import AuthContext, get_session, require_csrf, require_role
from factory.web.schemas import (
    LlmConfigOut,
    LlmTestOut,
    LlmTestRequest,
    Role,
    RoleConfigOut,
)

router = APIRouter(prefix="/api/llm", tags=["llm"])

EditorUser = Annotated[AuthContext, Depends(require_role(Role.EDITOR))]
DbSession = Annotated[AsyncSession, Depends(get_session)]


@router.get("/config", response_model=LlmConfigOut)
async def get_llm_config(request: Request, auth: EditorUser) -> LlmConfigOut:
    del auth
    settings = request.app.state.orchestrator.settings
    models = load_models(settings.models_file)
    roles = [
        RoleConfigOut(
            role=name,
            model=cfg.model,
            spec=cfg.spec,
            fallback=cfg.fallback,
            thinking=cfg.thinking,
            reasoning_effort=cfg.reasoning_effort,
            max_token=cfg.max_token,
        )
        for name, cfg in sorted(models.roles.items())
    ]
    return LlmConfigOut(
        # Jamais la clé API : seule l'adresse est montrée (elle est opérationnelle).
        base_url=str(settings.llm_base_url),
        timeout_s=float(settings.llm_timeout),
        max_concurrency=int(settings.llm_max_concurrency),
        batch_enabled=bool(settings.batch_enabled),
        prompts_version=settings.prompts_version,
        models_version=str(models.version) if models.version is not None else None,
        roles=roles,
    )


@router.post("/test", response_model=LlmTestOut, dependencies=[Depends(require_csrf)])
async def test_llm_role(
    payload: LlmTestRequest,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> LlmTestOut:
    """Teste la conf : un appel minimal vers le modèle du rôle, tracé (`llm_calls`)."""
    settings = request.app.state.orchestrator.settings
    models = load_models(settings.models_file)
    if payload.role not in models.roles:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"rôle inconnu : {payload.role}",
        )
    trace = uuid.uuid4().hex[:12]
    gateway = request.app.state.orchestrator.gateway(f"llm-test-{trace}")
    try:
        text, call = await gateway.complete_text(
            session=session,
            role=payload.role,
            messages=[{"role": "user", "content": "Réponds uniquement par : ok"}],
            idempotency_key=f"llm-test:{trace}",
            prompt_version=settings.prompts_version,
        )
    except Exception as exc:  # noqa: BLE001 — toute erreur de conf/réseau est affichée telle quelle
        audit.record(
            session,
            action="llm.test_failed",
            user_id=auth.user.id,
            entity_type="llm_role",
            entity_id=payload.role,
            detail={"error": str(exc)[:500]},
        )
        await session.commit()
        return LlmTestOut(
            ok=False,
            role=payload.role,
            model=models.get(payload.role).model,
            error=str(exc)[:500],
        )
    audit.record(
        session,
        action="llm.test",
        user_id=auth.user.id,
        entity_type="llm_role",
        entity_id=payload.role,
        detail={"llm_call_id": call.id, "model": call.model},
    )
    return LlmTestOut(
        ok=True,
        role=payload.role,
        model=call.model,
        latency_ms=call.latency_ms,
        cost_usd=call.cost_usd,
        response=text[:80],
    )
