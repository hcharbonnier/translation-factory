"""Webui : éditeur de bible — entités, décisions versionnées, impact, synonymes (W3)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.bible import edit as edit_mod
from factory.bible import synonyms as synonyms_mod
from factory.bible.edit import EntityNotFound, VersionConflict, alias_index_of
from factory.context.alias_index import AliasIndex
from factory.db import persist
from factory.db.orm import Alias as AliasRow
from factory.llm.roles import RoleConfig, load_models
from factory.models.bible import Bible
from factory.web import audit
from factory.web.deps import AuthContext, get_auth, get_session, require_csrf, require_role
from factory.web.schemas import (
    AliasOut,
    BibleOut,
    DecisionDiffOut,
    DecisionEditOut,
    DecisionEditRequest,
    DecisionVersionOut,
    EntityDetailOut,
    EntityOut,
    ImpactOut,
    Role,
    SynonymCandidateOut,
    SynonymRequest,
    SynonymsOut,
)

router = APIRouter(prefix="/api", tags=["bible"])

Viewer = Annotated[AuthContext, Depends(get_auth)]
EditorUser = Annotated[AuthContext, Depends(require_role(Role.EDITOR))]
DbSession = Annotated[AsyncSession, Depends(get_session)]


def _settings_of(request: Request) -> Any:
    return request.app.state.orchestrator.settings


async def _bible_inputs(
    session: AsyncSession, work_id: str, settings: Any
) -> tuple[Bible, AliasIndex, RoleConfig, str]:
    bible = await persist.load_bible(session, work_id)
    if bible is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="œuvre introuvable")
    translator_cfg = load_models(settings.models_file).get("translator")
    return bible, alias_index_of(bible), translator_cfg, settings.prompts_version


def _decision_out(row: Any) -> DecisionVersionOut:
    return DecisionVersionOut.model_validate(row)


def _entity_out(bible: Bible, entity: Any) -> EntityOut:
    aliases = [a for a in bible.aliases if a.entity_id == entity.id]
    current = next((d for d in bible.decisions if d.entity_id == entity.id), None)
    current_out = (
        DecisionVersionOut(
            version=current.version,
            target_form=current.target_form,
            strategie=current.strategie,
            justification=current.justification,
            valid_from_chapter=current.valid_from_chapter,
            valid_to_chapter=current.valid_to_chapter,
            auteur=current.auteur,
        )
        if current is not None
        else None
    )
    return EntityOut(
        id=entity.id,
        type=str(entity.type),
        canonical_form=entity.canonical_form,
        first_chapter=entity.first_chapter,
        revealed_at_chapter=entity.revealed_at_chapter,
        frequency=max((a.frequency for a in aliases), default=0),
        aliases=[AliasOut.model_validate(a) for a in aliases],
        current_decision=current_out,
    )


def _impact_out(impact: edit_mod.Impact | None) -> ImpactOut | None:
    if impact is None:
        return None
    return ImpactOut(
        stale_chapters=impact.stale_chapters,
        chapter_count=impact.chapter_count,
        segment_count=impact.segment_count,
    )


@router.get("/works/{work_id}/bible", response_model=BibleOut)
async def get_bible(
    work_id: str, request: Request, auth: Viewer, session: DbSession
) -> BibleOut:
    del auth
    bible, _, _, _ = await _bible_inputs(session, work_id, _settings_of(request))
    entities = sorted(
        bible.entities,
        key=lambda e: (
            -max((a.frequency for a in bible.aliases if a.entity_id == e.id), default=0),
            e.canonical_form,
        ),
    )
    return BibleOut(
        work_id=bible.work_id,
        version=bible.version,
        entities=[_entity_out(bible, e) for e in entities],
        style_guide=bible.style_guide.content if bible.style_guide else None,
        style_version=bible.style_guide.version if bible.style_guide else None,
    )


@router.get("/works/{work_id}/bible/entities/{entity_id}", response_model=EntityDetailOut)
async def get_entity(
    work_id: str,
    entity_id: str,
    request: Request,
    auth: Viewer,
    session: DbSession,
) -> EntityDetailOut:
    del auth
    bible, _, _, _ = await _bible_inputs(session, work_id, _settings_of(request))
    try:
        await edit_mod.entity_or_404(session, work_id, entity_id)
    except EntityNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    history = await edit_mod.decision_history(session, entity_id)
    diffs = [
        DecisionDiffOut(
            from_version=history[i - 1].version,
            to_version=history[i].version,
            changes=edit_mod.decision_diff(history[i - 1], history[i]),
        )
        for i in range(1, len(history))
    ]
    base = _entity_out(bible, next(e for e in bible.entities if e.id == entity_id))
    facts = [f.fact for f in bible.facts if f.entity_id == entity_id]
    address_rules = [
        {"entity_a": r.entity_a, "entity_b": r.entity_b, "form": r.form, "version": r.version}
        for r in bible.address_rules
        if entity_id in (r.entity_a, r.entity_b)
    ]
    return EntityDetailOut(
        **base.model_dump(),
        decision_history=[_decision_out(row) for row in history],
        diffs=diffs,
        facts=facts,
        address_rules=address_rules,
    )


def _fields_from(payload: DecisionEditRequest) -> dict[str, Any]:
    return {
        "target_form": payload.target_form,
        "strategie": payload.strategie,
        "justification": payload.justification,
        "valid_from_chapter": payload.valid_from_chapter,
        "valid_to_chapter": payload.valid_to_chapter,
    }


@router.post(
    "/works/{work_id}/bible/entities/{entity_id}/impact",
    response_model=ImpactOut,
    dependencies=[Depends(require_csrf)],
)
async def preview_impact(
    work_id: str,
    entity_id: str,
    payload: DecisionEditRequest,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> ImpactOut:
    del auth
    bible, index, translator_cfg, prompt_version = await _bible_inputs(
        session, work_id, _settings_of(request)
    )
    try:
        await edit_mod.entity_or_404(session, work_id, entity_id)
    except EntityNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    impact = await edit_mod.impact_preview(
        session,
        work_id,
        bible,
        index,
        translator_cfg,
        prompt_version,
        entity_id,
        _fields_from(payload),
    )
    return ImpactOut(
        stale_chapters=impact.stale_chapters,
        chapter_count=impact.chapter_count,
        segment_count=impact.segment_count,
    )


@router.patch(
    "/works/{work_id}/bible/entities/{entity_id}",
    response_model=DecisionEditOut,
    dependencies=[Depends(require_csrf)],
)
async def patch_decision(
    work_id: str,
    entity_id: str,
    payload: DecisionEditRequest,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> DecisionEditOut:
    bible, index, translator_cfg, prompt_version = await _bible_inputs(
        session, work_id, _settings_of(request)
    )
    try:
        await edit_mod.entity_or_404(session, work_id, entity_id)
        row, impact = await edit_mod.edit_decision(
            session,
            work_id,
            bible,
            index,
            translator_cfg,
            prompt_version,
            entity_id,
            _fields_from(payload),
            expected_version=payload.expected_version,
            invalidate=payload.invalidate,
        )
    except EntityNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except VersionConflict as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    audit.record(
        session,
        action="bible.decision_edit",
        user_id=auth.user.id,
        entity_type="term_decision",
        entity_id=entity_id,
        detail={
            "version": row.version,
            "work_id": work_id,
            "invalidate": payload.invalidate,
            "reason": payload.reason,
        },
    )
    return DecisionEditOut(decision=_decision_out(row), impact=_impact_out(impact))


@router.post(
    "/works/{work_id}/bible/entities/{entity_id}/synonyms",
    response_model=SynonymsOut,
    dependencies=[Depends(require_csrf)],
)
async def propose_synonyms(
    work_id: str,
    entity_id: str,
    payload: SynonymRequest,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> SynonymsOut:
    settings = _settings_of(request)
    bible, _, _, prompt_version = await _bible_inputs(session, work_id, settings)
    try:
        entity = await edit_mod.entity_or_404(session, work_id, entity_id)
    except EntityNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    decision = await edit_mod.latest_decision(session, entity_id)
    aliases = (
        (
            await session.execute(select(AliasRow).where(AliasRow.entity_id == entity_id))
        )
        .scalars()
        .all()
    )
    gateway = request.app.state.orchestrator.gateway(f"synonyms-{work_id}")
    try:
        suggestions, call = await synonyms_mod.suggest_synonyms(
            session,
            gateway,
            entity_id=entity_id,
            canonical_form=entity.canonical_form,
            entity_type=entity.type,
            aliases=[a.alias_form for a in aliases],
            target_form=decision.target_form if decision else entity.canonical_form,
            strategie=decision.strategie if decision else None,
            decision_version=decision.version if decision else 0,
            context=payload.context,
            prompts_dir=settings.prompts_dir,
            prompt_version=prompt_version,
            bible_version=bible.version,
        )
    except Exception as exc:  # noqa: BLE001 — toute erreur LLM est visible, jamais muette
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"assistant synonymes indisponible : {exc}",
        ) from exc
    audit.record(
        session,
        action="bible.synonyms",
        user_id=auth.user.id,
        entity_type="entity",
        entity_id=entity_id,
        detail={"llm_call_id": call.id, "model": call.model},
    )
    return SynonymsOut(
        candidates=[
            SynonymCandidateOut(form=c.form, justification=c.justification)
            for c in suggestions.candidates
        ],
        model=call.model,
    )
