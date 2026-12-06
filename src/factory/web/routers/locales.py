"""Webui : langues de l'interface (W7) — bundle JSON par langue.

- `GET /api/locales` : langues disponibles (bundles d'origine + traductions) ;
- `GET /api/locales/coverage` : couverture par langue (cles traduites, cles
  manquantes, source perimee) ;
- `GET /api/locales/{code}` : le bundle d'une langue (JSON) ;
- `POST /api/locales` : **ajoute le support d'une autre langue** — le bundle
  source (anglais) est traduit par le modèle configuré (rôle `translator`),
  par lots, puis écrit dans `locales/<code>.json`. Pour une langue existante,
  l'appel **met à jour** : seules les clés manquantes sont traduites si la
  source n'a pas changé, sinon le bundle complet est re-traduit ;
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
from factory.locales import coverage as coverage_mod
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

#: Codes dont le démarrage est réservé, entre le contrôle de concurrence et
#: l'enregistrement de la tâche. Sans cette réservation, deux requêtes
#: simultanées pouvaient franchir le contrôle pendant l'audit (point d'attente)
#: et lancer deux tâches pour le même code ; la seconde écrasait la première
#: dans `_TASKS`.
_RESERVED: set[str] = set()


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


class LocaleCoverageOut(BaseModel):
    """Couverture d'une langue par rapport au bundle source."""

    code: str
    label: str
    origin: str = "source"
    total: int = 0
    translated: int = 0
    missing: int = 0
    missing_keys: list[str] = Field(default_factory=list)
    source_changed: bool = False
    up_to_date: bool = False


class LocalesCoverageOut(BaseModel):
    """Couverture de toutes les langues + besoin de mise à jour agrégé."""

    locales: list[LocaleCoverageOut] = Field(default_factory=list)
    default_locale: str = bundle_mod.SOURCE_LOCALE
    source_total: int = 0
    needs_update: int = 0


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
    et n'apparait donc plus dans le bandeau temps reel. Les codes reserves
    (demarrage en cours) comptent comme actifs : leur fichier d'etat est deja
    ecrit, et les ignorer les ferait passer pour interrompus.
    """
    active = {code for code, task in _TASKS.items() if not task.done()}
    return active | _RESERVED


def _origin_of(bundle: bundle_mod.Bundle) -> str:
    """Origine d'un bundle : source livre ou traduction par le modele."""
    return "source" if bundle.generator == "source" or not bundle.generator else "llm"


def _bundles(settings: Any) -> list[tuple[str, bundle_mod.Bundle]]:
    """Bundles lisibles du repertoire, tries par code (best-effort).

    Le code vient du **nom de fichier** (valide), pas du champ `locale` du
    bundle : un fichier corrompu ne peut donc pas injecter un chemin dans
    `state_path`. Un fichier au nom invalide ou au JSON illisible est ignore.
    """
    directory = Path(settings.locales_dir)
    found: list[tuple[str, bundle_mod.Bundle]] = []
    if not directory.is_dir():
        return found
    for path in sorted(directory.glob("*.json")):
        try:
            code = bundle_mod.validate_locale_code(path.stem)
            bundle = bundle_mod.load_bundle(path)
        except bundle_mod.BundleError:
            continue
        found.append((code, bundle))
    return found


def _list_locales(settings: Any) -> list[LocaleInfoOut]:
    """Langues disponibles : un fichier JSON par langue dans `locales_dir`."""
    return [
        LocaleInfoOut(
            code=code,
            label=bundle.label or code,
            origin=_origin_of(bundle),
            generated_at=bundle.generated_at,
            model=bundle.generator.removeprefix("llm:") if bundle.generator.startswith("llm:") else "",
            strings=len(bundle.strings),
        )
        for code, bundle in _bundles(settings)
    ]


def _load_target(settings: Any, code: str) -> bundle_mod.Bundle | None:
    """Bundle cible existant, ou `None` si la langue n'est pas encore traduite."""
    path = bundle_mod.bundle_path(settings.locales_dir, code)
    if not path.is_file():
        return None
    try:
        return bundle_mod.load_bundle(path)
    except bundle_mod.BundleError:
        return None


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


@router.get("/coverage", response_model=LocalesCoverageOut)
async def locales_coverage(request: Request) -> LocalesCoverageOut:
    """Couverture des langues : cles traduites, manquantes et source perimee.

    Public comme la liste : aucune donnee sensible, seulement des codes et des
    comptes de cles (jamais de texte). La langue source est toujours complete ;
    `needs_update` compte les langues traduites incompletes ou perimees.
    """
    settings = await _settings_of(request)
    bundles = _bundles(settings)
    source = next(
        (bundle for code, bundle in bundles if code == bundle_mod.SOURCE_LOCALE), None
    )
    if source is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="bundle source illisible",
        )
    locales: list[LocaleCoverageOut] = []
    needs_update = 0
    for code, bundle in bundles:
        is_source = code == bundle_mod.SOURCE_LOCALE
        state = None if is_source else read_state(state_path(settings, code))
        coverage = coverage_mod.compute_coverage(
            source,
            source if is_source else bundle,
            code=code,
            label=bundle.label or code,
            # La couverture distingue la langue source (toujours complete) des
            # cibles traduites, independamment du champ `generator` du fichier.
            origin="source" if is_source else "llm",
            state=state,
        )
        if not is_source and not coverage.up_to_date:
            needs_update += 1
        locales.append(
            LocaleCoverageOut(
                code=coverage.code,
                label=coverage.label,
                origin=coverage.origin,
                total=coverage.total,
                translated=coverage.translated,
                missing=coverage.missing,
                missing_keys=coverage.missing_keys,
                source_changed=coverage.source_changed,
                up_to_date=coverage.up_to_date,
            )
        )
    return LocalesCoverageOut(
        locales=locales,
        default_locale=bundle_mod.SOURCE_LOCALE,
        source_total=coverage_mod.total_keys(source),
        needs_update=needs_update,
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
    task = _TASKS.get(normalized)
    active = normalized in _RESERVED or (task is not None and not task.done())
    if state.get("status") == "running" and not active:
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
    """Lance (ou met à jour) la traduction du bundle source vers une langue.

    Nouvelle langue : le bundle complet est traduit. Langue existante : si la
    source n'a pas changé depuis la baseline du fichier d'état, seules les clés
    manquantes sont traduites (reprise incrémentale, coût minimal) ; si la
    source a changé, le bundle complet est re-traduit car on ne sait pas quelles
    valeurs existantes ont changé (coût complet, annoncé dans l'interface).
    """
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
    if (code in _TASKS and not _TASKS[code].done()) or code in _RESERVED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"traduction de « {code} » déjà en cours",
        )
    # Réservation synchrone avant le premier point d'attente : deux requêtes
    # simultanées ne peuvent pas franchir le contrôle puis lancer chacune une
    # tâche pour le même code (l'audit ci-dessous cède la main).
    _RESERVED.add(code)
    try:
        try:
            source = bundle_mod.load_bundle(
                bundle_mod.bundle_path(settings.locales_dir, bundle_mod.SOURCE_LOCALE)
            )
        except bundle_mod.BundleError as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"bundle source illisible : {exc}",
            ) from exc

        target = _load_target(settings, code)
        digest = translate_mod.bundle_digest(source)
        previous_state = read_state(state_path(settings, code))
        stored_digest = previous_state.get("source_digest")
        source_changed = (
            isinstance(stored_digest, str)
            and bool(stored_digest)
            and stored_digest != digest
        )
        missing_total = coverage_mod.total_keys(source)
        if target is None:
            mode = "full"
            plan = source
        elif source_changed:
            mode = "full"
            plan = source
            missing_total = coverage_mod.missing_count(
                coverage_mod.missing_keys(source, target)
            )
        else:
            missing = coverage_mod.missing_keys(source, target)
            missing_total = coverage_mod.missing_count(missing)
            if missing_total == 0:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"« {code} » est déjà à jour",
                )
            mode = "incremental"
            plan, _ = coverage_mod.incremental_source(source, target)

        total = len(bundle_mod.chunk_items(bundle_mod.bundle_items(plan)))
        target_language = (
            payload.label.strip() or (target.label if target is not None else "") or code
        )
        path = state_path(settings, code)
        state = {
            "code": code,
            "label": target_language,
            "status": "running",
            "done": 0,
            "total": total,
            "error": "",
            "model": "",
            "cost_usd": 0.0,
            "strings": len(source.strings),
            "source_digest": digest,
            "mode": mode,
            "missing": missing_total if mode == "incremental" else 0,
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
            detail={
                "strings": len(source.strings),
                "chunks": total,
                "mode": mode,
                "missing": state["missing"],
            },
        )
        await session.flush()

        task = asyncio.create_task(
            _run_translation(request.app, code, target_language, path, mode),
            name=f"i18n-{code}",
        )
        _TASKS[code] = task

        def _forget(done: asyncio.Task[None]) -> None:
            # Ne retirer que la tâche enregistrée : une tâche plus récente pour
            # le même code ne doit pas être oubliée par l'ancien callback.
            if _TASKS.get(code) is done:
                _TASKS.pop(code, None)

        task.add_done_callback(_forget)
    finally:
        _RESERVED.discard(code)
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
    app: Any, code: str, label: str, path: Path, mode: str
) -> None:
    """Traduit (ou met à jour) le bundle et écrit `locales/<code>.json`.

    `mode="incremental"` ne traduit que les clés manquantes et les fusionne dans
    la cible existante ; `mode="full"` re-traduit le bundle source complet
    (nouvelle langue, ou source changée). Le mode est décidé au lancement et
    conservé dans l'état.
    """
    settings = await _effective_settings(app)
    session_factory = app.state.session_factory
    gateway = await app.state.orchestrator.gateway(f"i18n-{code}-{uuid.uuid4().hex[:8]}")
    state = read_state(path)
    try:
        source = bundle_mod.load_bundle(
            bundle_mod.bundle_path(settings.locales_dir, bundle_mod.SOURCE_LOCALE)
        )
        target_language = label or code

        def on_progress(done: int, total: int) -> None:
            state.update({"done": done, "total": total})
            _write_state(path, state)

        async def _translate(
            bundle_source: bundle_mod.Bundle,
        ) -> tuple[bundle_mod.Bundle, list[Any]]:
            async with session_factory() as session:
                translated, calls = await translate_mod.translate_bundle(
                    session,
                    gateway,
                    source=bundle_source,
                    target_locale=code,
                    target_language=target_language,
                    prompts_dir=settings.prompts_dir,
                    prompt_version=settings.prompts_version,
                    on_progress=on_progress,
                    session_factory=session_factory,
                    concurrency=settings.llm_phase_concurrency,
                )
                await session.commit()
            return translated, calls

        bundle: bundle_mod.Bundle
        calls: list[Any] = []
        if mode == "incremental":
            target = _load_target(settings, code)
            if target is not None:
                missing = coverage_mod.missing_keys(source, target)
                if coverage_mod.missing_count(missing) == 0:
                    # Source changée pendant la tâche : la cible est déjà
                    # complète, rien à traduire.
                    bundle = target
                    state["missing"] = 0
                else:
                    subset, missing = coverage_mod.incremental_source(source, target)
                    translated, calls = await _translate(subset)
                    bundle = coverage_mod.merge_missing(
                        target, translated, missing, source=source
                    )
            else:
                # La cible a disparu entre le lancement et la tâche : on
                # retombe sur une traduction complète, et l'état le reflète.
                state["mode"] = "full"
                state["missing"] = 0
                bundle, calls = await _translate(source)
        else:
            bundle, calls = await _translate(source)

        bundle.generated_at = utcnow().isoformat()
        bundle_mod.save_bundle(bundle_mod.bundle_path(settings.locales_dir, code), bundle)
        state.update(
            {
                "status": "done",
                "done": int(state.get("total", 0)),
                "model": calls[0].model if calls else str(state.get("model", "")),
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
