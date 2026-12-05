"""Webui : langues de l'interface (W7) — bundle JSON par langue.

- `GET /api/locales` : langues disponibles (bundles d'origine + traductions) ;
- `GET /api/locales/{code}` : le bundle d'une langue (JSON) ;
- `POST /api/locales` : **ajoute le support d'une autre langue** — le bundle
  source (anglais) est traduit par le modèle configuré (rôle `translator`),
  par lots, puis écrit dans `locales/<code>.json` ;
- `GET /api/locales/{code}/progress` : avancement de la traduction en cours ;
- `DELETE /api/locales/{code}` : retire une langue générée (administrateur).

La traduction est **asynchrone** (une invite de LLM par lot, plusieurs minutes) :
le client suit l'avancement. Chaque appel est tracé (journal `llm_calls`) et la
clé d'idempotence est calculée sur la source, la cible et le lot — relancer
rejoue les appels déjà payés.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import utcnow
from factory.llm.client import LlmError
from factory.llm.config_store import effective_settings
from factory.locales import bundle as bundle_mod
from factory.locales import translate as translate_mod
from factory.locales.state import read_state, state_path
from factory.web import audit
from factory.web.deps import AuthContext, get_auth, get_session, require_csrf, require_role
from factory.web.schemas import Role

router = APIRouter(prefix="/api/locales", tags=["locales"])

Viewer = Annotated[AuthContext, Depends(get_auth)]
EditorUser = Annotated[AuthContext, Depends(require_role(Role.EDITOR))]
AdminUser = Annotated[AuthContext, Depends(require_role(Role.ADMIN))]
DbSession = Annotated[AsyncSession, Depends(get_session)]

#: Traductions en cours (code → tâche) : évite deux traductions simultanées.
_TASKS: dict[str, asyncio.Task[None]] = {}


# ------------------------------------------------------------------ schémas


class LocaleInfoOut(BaseModel):
    """Langue disponible dans l'interface."""

    code: str
    label: str
    origin: str = "source"
    generated_at: str = ""
    model: str = ""
    strings: int = 0


class LocalesListOut(BaseModel):
    """Liste des langues + langue par défaut."""

    locales: list[LocaleInfoOut] = Field(default_factory=list)
    default_locale: str = bundle_mod.SOURCE_LOCALE


class LocaleTranslateRequest(BaseModel):
    """Demande d'ajout du support d'une langue."""

    code: str = Field(min_length=2, max_length=12)
    label: str = Field(default="", max_length=64)


class LocaleProgressOut(BaseModel):
    """Avancement de la traduction d'une langue."""

    code: str
    status: str = "idle"
    done: int = 0
    total: int = 0
    error: str = ""
    model: str = ""
    cost_usd: float = 0.0
    strings: int = 0
    started_at: str = ""
    finished_at: str = ""


# ------------------------------------------------------------------ helpers


async def _settings_of(request: Request) -> Any:
    return await _effective_settings(request.app)


async def _effective_settings(app: Any) -> Any:
    """Réglages effectifs (base prime sur `.env`, D-M23) — chemins et prompts.

    Même ordre de résolution que les jobs (`run_pipeline_stage`) : un réglage
    admin (écran « Réglages ») s'applique aussi aux tâches webui, sinon la
    traduction d'un bundle lirait des chemins/prompts différents de ceux
    affichés.
    """
    base = app.state.orchestrator.settings
    async with app.state.session_factory() as session:
        return await effective_settings(session, base)


def _write_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def running_translation_codes() -> set[str]:
    """Codes des traductions actives dans ce processus web.

    Le registre est process-local : apres un redemarrage, un fichier d'etat
    encore `running` est considere comme interrompu par l'endpoint d'avancement
    et n'apparait donc plus dans le bandeau temps reel.
    """
    return {code for code, task in _TASKS.items() if not task.done()}


def _list_locales(settings: Any) -> list[LocaleInfoOut]:
    """Langues disponibles : un fichier JSON par langue dans `locales_dir`."""
    directory = Path(settings.locales_dir)
    found: list[LocaleInfoOut] = []
    if not directory.is_dir():
        return found
    for path in sorted(directory.glob("*.json")):
        try:
            bundle = bundle_mod.load_bundle(path)
        except bundle_mod.BundleError:
            continue
        found.append(
            LocaleInfoOut(
                code=bundle.locale or path.stem,
                label=bundle.label or bundle.locale or path.stem,
                origin="source" if bundle.generator == "source" or not bundle.generator else "llm",
                generated_at=bundle.generated_at,
                model=bundle.generator.removeprefix("llm:") if bundle.generator.startswith("llm:") else "",
                strings=len(bundle.strings),
            )
        )
    return found


# ------------------------------------------------------------------ routes


@router.get("", response_model=LocalesListOut)
async def list_locales(request: Request) -> LocalesListOut:
    """Langues disponibles + langue par défaut (anglais).

    Public : la liste des langues de l'interface ne contient aucune donnée
    sensible et l'écran de connexion doit pouvoir choisir sa langue avant
    toute authentification.
    """
    settings = await _settings_of(request)
    return LocalesListOut(
        locales=_list_locales(settings),
        default_locale=bundle_mod.SOURCE_LOCALE,
    )


@router.get("/{code}", response_model=bundle_mod.Bundle)
async def get_locale(code: str, request: Request) -> bundle_mod.Bundle:
    """Bundle d'une langue (JSON) — public, comme la liste."""
    settings = await _settings_of(request)
    try:
        return bundle_mod.load_bundle(bundle_mod.bundle_path(settings.locales_dir, code))
    except bundle_mod.BundleError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/{code}/progress", response_model=LocaleProgressOut)
async def locale_progress(code: str, request: Request, auth: Viewer) -> LocaleProgressOut:
    """Avancement de la traduction d'une langue."""
    del auth
    settings = await _settings_of(request)
    try:
        normalized = bundle_mod.validate_locale_code(code)
    except bundle_mod.BundleError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    state = read_state(state_path(settings, normalized))
    if not state:
        return LocaleProgressOut(code=normalized, status="idle")
    if state.get("status") == "running" and normalized not in _TASKS:
        # La tâche a disparu (redémarrage du service) : la traduction est
        # interrompue, l'utilisateur peut la relancer.
        state = {**state, "status": "interrupted"}
    return LocaleProgressOut(
        code=normalized,
        status=str(state.get("status", "idle")),
        done=int(state.get("done", 0)),
        total=int(state.get("total", 0)),
        error=str(state.get("error", "")),
        model=str(state.get("model", "")),
        cost_usd=float(state.get("cost_usd", 0.0)),
        strings=int(state.get("strings", 0)),
        started_at=str(state.get("started_at", "")),
        finished_at=str(state.get("finished_at", "")),
    )


@router.post(
    "",
    response_model=LocaleProgressOut,
    dependencies=[Depends(require_csrf)],
)
async def start_locale_translation(
    payload: LocaleTranslateRequest,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> LocaleProgressOut:
    """Lance la traduction du bundle source vers une nouvelle langue."""
    settings = await _settings_of(request)
    try:
        code = bundle_mod.validate_locale_code(payload.code)
    except bundle_mod.BundleError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if code == bundle_mod.SOURCE_LOCALE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="la langue source est déjà disponible",
        )
    if code in _TASKS and not _TASKS[code].done():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"traduction de « {code} » déjà en cours",
        )
    try:
        source = bundle_mod.load_bundle(
            bundle_mod.bundle_path(settings.locales_dir, bundle_mod.SOURCE_LOCALE)
        )
    except bundle_mod.BundleError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"bundle source illisible : {exc}",
        ) from exc

    total = len(bundle_mod.chunk_items(bundle_mod.bundle_items(source)))
    path = state_path(settings, code)
    state = {
        "code": code,
        "label": payload.label.strip(),
        "status": "running",
        "done": 0,
        "total": total,
        "error": "",
        "model": "",
        "cost_usd": 0.0,
        "strings": len(source.strings),
        "started_at": utcnow().isoformat(),
        "finished_at": "",
    }
    _write_state(path, state)
    audit.record(
        session,
        action="locales.translate",
        user_id=auth.user.id,
        entity_type="locale",
        entity_id=code,
        detail={"strings": len(source.strings), "chunks": total},
    )
    await session.flush()

    task = asyncio.create_task(
        _run_translation(request.app, code, payload.label.strip(), path),
        name=f"i18n-{code}",
    )
    _TASKS[code] = task

    def _forget(_done: asyncio.Task[None]) -> None:
        _TASKS.pop(code, None)

    task.add_done_callback(_forget)
    return LocaleProgressOut(
        code=code,
        status="running",
        total=total,
        strings=len(source.strings),
        started_at=str(state["started_at"]),
    )


@router.delete(
    "/{code}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf)],
)
async def delete_locale(code: str, request: Request, auth: AdminUser, session: DbSession) -> None:
    """Retire une langue générée (la langue source est protégée)."""
    settings = await _settings_of(request)
    try:
        normalized = bundle_mod.validate_locale_code(code)
    except bundle_mod.BundleError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if normalized == bundle_mod.SOURCE_LOCALE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="la langue source ne peut pas être supprimée",
        )
    path = bundle_mod.bundle_path(settings.locales_dir, normalized)
    if not path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"langue inconnue : {normalized}",
        )
    path.unlink()
    state_path(settings, normalized).unlink(missing_ok=True)
    audit.record(
        session,
        action="locales.delete",
        user_id=auth.user.id,
        entity_type="locale",
        entity_id=normalized,
    )
    await session.flush()


# ------------------------------------------------------------------ tâche


async def _run_translation(
    app: Any, code: str, label: str, path: Path
) -> None:
    """Traduit le bundle source et écrit `locales/<code>.json` (tâche de fond)."""
    settings = await _effective_settings(app)
    session_factory = app.state.session_factory
    gateway = await app.state.orchestrator.gateway(f"i18n-{code}-{uuid.uuid4().hex[:8]}")
    state = read_state(path)
    try:
        source = bundle_mod.load_bundle(
            bundle_mod.bundle_path(settings.locales_dir, bundle_mod.SOURCE_LOCALE)
        )
        target_language = label or code
        async with session_factory() as session:

            def on_progress(done: int, total: int) -> None:
                state.update({"done": done, "total": total})
                _write_state(path, state)

            bundle, calls = await translate_mod.translate_bundle(
                session,
                gateway,
                source=source,
                target_locale=code,
                target_language=target_language,
                prompts_dir=settings.prompts_dir,
                prompt_version=settings.prompts_version,
                on_progress=on_progress,
                session_factory=session_factory,
                concurrency=settings.llm_phase_concurrency,
            )
            await session.commit()
        bundle.generated_at = utcnow().isoformat()
        bundle_mod.save_bundle(bundle_mod.bundle_path(settings.locales_dir, code), bundle)
        state.update(
            {
                "status": "done",
                "done": int(state.get("total", 0)),
                "model": calls[0].model if calls else "",
                "cost_usd": sum(call.cost_usd for call in calls),
                "strings": len(bundle.strings),
                "finished_at": utcnow().isoformat(),
            }
        )
    except (LlmError, Exception) as exc:  # noqa: BLE001 — l'échec doit être visible
        state.update(
            {
                "status": "error",
                "error": str(exc)[:500],
                "finished_at": utcnow().isoformat(),
            }
        )
    _write_state(path, state)
