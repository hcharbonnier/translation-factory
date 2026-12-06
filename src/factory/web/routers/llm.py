"""Webui : configuration LLM — espace admin (§6 du plan de migration).

La configuration LLM vit **en base** (D-M1) : cette API en est l'unique
éditeur. Écriture réservée à `admin` (D-M10), tests à `editor`+, lecture à
`reader` (§9). Les secrets ne sortent **jamais** (D-M11) : `key_set` + indice,
jamais la clé — ni dans une réponse, ni dans un log, ni dans `audit_log`.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import LlmModel, utcnow
from factory.llm import catalog as catalog_mod
from factory.llm import config_store as cs
from factory.llm import model_plan as model_plan_mod
from factory.llm import presets as presets_mod
from factory.llm import secrets as sec
from factory.llm.config_store import effective_models
from factory.llm.roles import reasoning_compatibility
from factory.web import audit
from factory.web.deps import AuthContext, get_session, require_csrf, require_role
from factory.web.schemas import (
    BackendCreateRequest,
    BackendOut,
    BackendTestOut,
    BackendUpdateRequest,
    CatalogModelOut,
    CatalogOut,
    ConfigExportOut,
    ConfigVersionOut,
    ConfigVersionsOut,
    LlmConfigOut,
    LlmTestOut,
    LlmTestRequest,
    ModelDeleteOut,
    ModelOut,
    ModelPlanApplyOut,
    ModelPlanOut,
    ModelPlanSaveRequest,
    ModelsRefreshOut,
    ModelUpsertRequest,
    ProviderPresetOut,
    ReasoningCompatibilityOut,
    Role,
    RoleAssignmentOut,
    RoleConfigOut,
    RoleImpactOut,
    RoleSaveRequest,
    SecretsRotateOut,
    SecretsStatusOut,
    SettingSaveRequest,
    SettingSchemaOut,
    SettingsOut,
)

router = APIRouter(prefix="/api/llm", tags=["llm"])

Viewer = Annotated[AuthContext, Depends(require_role(Role.READER))]
EditorUser = Annotated[AuthContext, Depends(require_role(Role.EDITOR))]
AdminUser = Annotated[AuthContext, Depends(require_role(Role.ADMIN))]
DbSession = Annotated[AsyncSession, Depends(get_session)]

#: Rôles optionnels et leur repli (`cs.REQUIRED_ROLES` hors `namer`, D-N6) :
#: exposés à l'UI pour afficher « repli analyst » au lieu du badge d'alerte.
_OPTIONAL_ROLE_FALLBACKS: dict[str, str] = {"namer": "analyst"}


def _http_error(exc: cs.ConfigError) -> HTTPException:
    """Traduit les erreurs de configuration en statut HTTP explicite."""
    if isinstance(exc, cs.NotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, cs.ConflictError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


def _backend_out(row: Any) -> BackendOut:
    return BackendOut(
        id=row.id,
        name=row.name,
        provider=row.provider,
        protocol=row.protocol,
        base_url=row.base_url,
        key_set=row.api_key_enc is not None,
        key_hint=row.key_hint,
        # Indices seuls (`…abcd`) : les valeurs d'en-têtes sont des credentials,
        # jamais rendues (D-M11) — même régime que la clé API.
        extra_headers=sec.header_hints(row.extra_headers),
        timeout_s=row.timeout_s,
        max_concurrency=row.max_concurrency,
        rate_limit_per_second=row.rate_limit_per_second,
        enabled=row.enabled,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def _enrich_missing(
    *,
    backend_row: Any,
    model_name: str,
    existing: Any,
    provided: set[str],
) -> dict[str, Any]:
    """Complète les métadonnées **absentes** depuis les sources publiées (D-M6).

    Ne remplit que les champs non fournis par la requête **et** vides en base :
    une valeur déjà connue n'est jamais écrasée (D-M7). Best effort — registre
    injoignable → `{}`.
    """
    def missing(field: str) -> bool:
        return field not in provided and getattr(existing, field, None) is None

    if not any(
        missing(field)
        for field in ("context_window", "supports_structured_output", "reasoning_options", "raw")
    ):
        return {}
    dev_data = await catalog_mod.fetch_models_dev()
    enriched = catalog_mod.enrich_fields(
        details=None,
        dev=catalog_mod.models_dev_card(
            dev_data, model_name, bucket=catalog_mod.provider_of(backend_row.base_url)
        ),
        sdk=catalog_mod.model_card(model_name),
    )
    updates: dict[str, Any] = {}
    for field in ("context_window", "supports_structured_output", "raw"):
        if missing(field) and enriched.get(field) is not None:
            updates[field] = enriched[field]
    # `reasoning_options` porte le profil publié : seul le choix de l'admin sur
    # ce profil est respecté — les leviers de raisonnement vivent sur le rôle.
    if missing("reasoning_options") and enriched.get("reasoning_options") is not None:
        updates["reasoning_options"] = enriched["reasoning_options"]
    return updates


def _model_out(row: Any) -> ModelOut:
    return ModelOut(
        backend_id=row.backend_id,
        model_name=row.model_name,
        source=row.source,
        active=row.active,
        context_window=row.context_window,
        supports_structured_output=row.supports_structured_output,
        reasoning_options=row.reasoning_options,
        reasoning_compatibility=ReasoningCompatibilityOut(
            **reasoning_compatibility(row.reasoning_options).as_dict()
        ),
        fetched_at=row.fetched_at,
        sdk_card=catalog_mod.model_card(row.model_name),
        published_card=catalog_mod.published_card(row.raw),
    )


def _decrypt_key(row: Any) -> str | None:
    """Clé du backend pour un appel sortant — jamais retournée, jamais loggée.

    Une clé illisible (clé maîtresse absente ou rotée) propage `SecretError`
    (même contrat que `LlmGateway.connection_for`) : jamais de requête
    silencieusement non authentifiée. Les endpoints traduisent l'échec en
    409 « clé illisible » (ressaisie / rotation).
    """
    if row.api_key_enc is None:
        return None
    return sec.decrypt(row.api_key_enc, key_cipher_id=row.key_cipher_id)


# ------------------------------------------------------------------ config


@router.get("/config", response_model=LlmConfigOut)
async def get_llm_config(request: Request, auth: Viewer, session: DbSession) -> LlmConfigOut:
    del auth
    settings = request.app.state.orchestrator.settings
    models = await effective_models(session)
    roles = [
        RoleConfigOut(
            role=name,
            model=cfg.model,
            spec=cfg.spec,
            thinking=cfg.thinking,
            reasoning_effort=cfg.reasoning_effort,
            reasoning_budget=cfg.reasoning_budget,
            max_token=cfg.max_token,
            temperature=cfg.temperature,
        )
        for name, cfg in sorted(models.roles.items())
    ]
    return LlmConfigOut(
        # Jamais la clé API : seule l'adresse est montrée (elle est opérationnelle).
        base_url=str(settings.llm_base_url),
        timeout_s=float(settings.llm_timeout),
        max_concurrency=int(settings.llm_max_concurrency),
        prompts_version=settings.prompts_version,
        models_version=str(models.version) if models.version is not None else None,
        config_ready=await cs.config_ready(session),
        dev_mode=bool(await cs.dev_override_model(session)),
        roles=roles,
    )


# ---------------------------------------------------------------- backends


@router.get("/provider-presets", response_model=list[ProviderPresetOut])
async def list_provider_presets(auth: Viewer) -> list[ProviderPresetOut]:
    """Backends connus proposés à l'écran « Backends » (D-M30).

    Presets verrouillés (provider, endpoint, protocole) + « OpenAI Compatible »
    qui ouvre seule la configuration custom. Lecture ouverte à `reader`.
    """
    del auth
    return [
        ProviderPresetOut(
            id=preset.id,
            label=preset.label,
            kind=preset.kind,
            provider=preset.provider,
            base_url=preset.base_url,
            protocols=list(preset.protocols),
            key_required=preset.key_required,
            endpoint_editable=preset.endpoint_editable,
        )
        for preset in presets_mod.PROVIDER_PRESETS
    ]


@router.get("/backends", response_model=list[BackendOut])
async def list_backends(auth: Viewer, session: DbSession) -> list[BackendOut]:
    del auth
    return [_backend_out(row) for row in await cs.list_backends(session)]


@router.post(
    "/backends",
    response_model=BackendOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def create_backend(
    payload: BackendCreateRequest, auth: AdminUser, session: DbSession
) -> BackendOut:
    try:
        row = await cs.create_backend(
            session,
            name=payload.name,
            provider=payload.provider,
            base_url=payload.base_url,
            protocol=payload.protocol,
            api_key=payload.api_key,
            extra_headers=payload.extra_headers,
            timeout_s=payload.timeout_s,
            max_concurrency=payload.max_concurrency,
            rate_limit_per_second=payload.rate_limit_per_second,
            enabled=payload.enabled,
            created_by=auth.user.id,
        )
    except cs.ConfigError as exc:
        raise _http_error(exc) from exc
    audit.record(
        session,
        action="llm.backend.created",
        user_id=auth.user.id,
        entity_type="llm_backend",
        entity_id=row.id,
        detail={
            "name": row.name,
            "provider": row.provider,
            "base_url": row.base_url,
            "rate_limit_per_second": row.rate_limit_per_second,
        },
    )
    return _backend_out(row)


@router.patch(
    "/backends/{backend_id}",
    response_model=BackendOut,
    dependencies=[Depends(require_csrf)],
)
async def update_backend(
    backend_id: str, payload: BackendUpdateRequest, auth: AdminUser, session: DbSession
) -> BackendOut:
    try:
        row = await cs.update_backend(
            session,
            backend_id,
            user_id=auth.user.id,
            name=payload.name,
            provider=payload.provider,
            base_url=payload.base_url,
            protocol=payload.protocol,
            api_key=payload.api_key,
            clear_api_key=payload.clear_api_key,
            extra_headers=payload.extra_headers,
            timeout_s=payload.timeout_s,
            max_concurrency=payload.max_concurrency,
            rate_limit_per_second=payload.rate_limit_per_second,
            clear_rate_limit=payload.clear_rate_limit,
            enabled=payload.enabled,
        )
    except cs.ConfigError as exc:
        raise _http_error(exc) from exc
    audit.record(
        session,
        action="llm.backend.updated",
        user_id=auth.user.id,
        entity_type="llm_backend",
        entity_id=row.id,
        detail={
            "name": row.name,
            "rate_limit_per_second": row.rate_limit_per_second,
        },
    )
    return _backend_out(row)


@router.delete(
    "/backends/{backend_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf)],
)
async def delete_backend(backend_id: str, auth: AdminUser, session: DbSession) -> None:
    """Suppression — refusée (409) tant que des **modèles** y sont enregistrés.

    Les affectations orphelines (modèle jamais enregistré) sont retirées avec
    le backend et tracées au journal.
    """
    try:
        row = await cs.get_backend(session, backend_id)
        unassigned = await cs.delete_backend(session, backend_id, user_id=auth.user.id)
    except cs.ConfigError as exc:
        raise _http_error(exc) from exc
    audit.record(
        session,
        action="llm.backend.deleted",
        user_id=auth.user.id,
        entity_type="llm_backend",
        entity_id=backend_id,
        detail={"name": row.name, "unassigned_roles": unassigned},
    )


@router.post(
    "/backends/{backend_id}/test",
    response_model=BackendTestOut,
    dependencies=[Depends(require_csrf)],
)
async def test_backend(
    backend_id: str, auth: EditorUser, session: DbSession
) -> BackendTestOut:
    """Test de connectivité + listing (journalisé) — jamais la clé ni les en-têtes."""
    try:
        row = await cs.get_backend(session, backend_id)
    except cs.ConfigError as exc:
        raise _http_error(exc) from exc
    try:
        listing = await catalog_mod.fetch_provider_models(
            row, api_key=_decrypt_key(row), timeout_s=min(row.timeout_s, 30.0)
        )
    except sec.SecretError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"{exc} — ressaisir la clé du backend",
        ) from exc
    except catalog_mod.CatalogError as exc:
        audit.record(
            session,
            action="llm.backend.tested",
            user_id=auth.user.id,
            entity_type="llm_backend",
            entity_id=backend_id,
            detail={"ok": False, "error": str(exc)[:500]},
        )
        return BackendTestOut(ok=False, error=str(exc)[:500])
    audit.record(
        session,
        action="llm.backend.tested",
        user_id=auth.user.id,
        entity_type="llm_backend",
        entity_id=backend_id,
        detail={"ok": True, "models_listed": len(listing["models"])},
    )
    return BackendTestOut(
        ok=True,
        latency_ms=listing["latency_ms"],
        models_listed=len(listing["models"]),
    )


# ------------------------------------------------------------------ modèles


@router.get("/backends/{backend_id}/models", response_model=list[ModelOut])
async def list_backend_models(
    backend_id: str, auth: Viewer, session: DbSession
) -> list[ModelOut]:
    del auth
    try:
        await cs.get_backend(session, backend_id)
    except cs.ConfigError as exc:
        raise _http_error(exc) from exc
    return [_model_out(row) for row in await cs.list_models(session, backend_id)]


@router.post(
    "/backends/{backend_id}/models",
    response_model=ModelOut,
    dependencies=[Depends(require_csrf)],
)
async def upsert_model(
    backend_id: str, payload: ModelUpsertRequest, auth: AdminUser, session: DbSession
) -> ModelOut:
    """Ajoute **ou configure** un modèle (§0.2) — saisie libre toujours possible.

    Les champs absents de la requête conservent leur valeur courante. Les
    leviers de raisonnement ne sont plus des réglages du modèle : ils vivent sur
    le rôle (migration `0030`).
    """
    try:
        existing = await cs.get_model(session, backend_id, payload.model_name)
        # Mise à jour partielle déléguée à `upsert_model` (contrat `_UNSET`) :
        # ne transmettre que les champs **présents** dans la requête. Un merge
        # ici dupliquerait la règle et régresserait silencieusement les champs
        # d'une mise à jour concurrente non transmise (relecture avant écriture).
        provided = payload.model_fields_set
        updates: dict[str, Any] = {
            field: getattr(payload, field)
            for field in (
                "source",
                "active",
                "context_window",
                "supports_structured_output",
                "reasoning_options",
            )
            if field in provided
        }
        updates.update(
            await _enrich_missing(
                backend_row=await cs.get_backend(session, backend_id),
                model_name=payload.model_name,
                existing=existing,
                provided=provided,
            )
        )
        row = await cs.upsert_model(
            session,
            backend_id,
            model_name=payload.model_name,
            **updates,
            user_id=auth.user.id,
            reason=f"model:{backend_id}:{payload.model_name}",
        )
    except cs.ConfigError as exc:
        raise _http_error(exc) from exc
    audit.record(
        session,
        action="llm.model.updated" if existing is not None else "llm.model.added",
        user_id=auth.user.id,
        entity_type="llm_model",
        entity_id=f"{backend_id}:{payload.model_name}",
        detail={"source": row.source},
    )
    return _model_out(row)


@router.delete(
    "/backends/{backend_id}/models/{model_name:path}",
    response_model=ModelDeleteOut,
    dependencies=[Depends(require_csrf)],
)
async def delete_model(
    backend_id: str, model_name: str, auth: AdminUser, session: DbSession
) -> ModelDeleteOut:
    """Suppression — **autorisée même assignée à des rôles** (avertissement).

    Les affectations des rôles concernés sont retirées avec le modèle ;
    `unassigned_roles` les liste (rôle à re-assigner, jamais une assignation
    fantôme).
    """
    try:
        unassigned = await cs.delete_model(session, backend_id, model_name, user_id=auth.user.id)
    except cs.ConfigError as exc:
        raise _http_error(exc) from exc
    audit.record(
        session,
        action="llm.model.deleted",
        user_id=auth.user.id,
        entity_type="llm_model",
        entity_id=f"{backend_id}:{model_name}",
        detail={"unassigned_roles": unassigned},
    )
    return ModelDeleteOut(model_name=model_name, unassigned_roles=unassigned)


async def _refresh_models(session: AsyncSession, row: Any, user_id: int) -> ModelsRefreshOut:
    """Relevé du catalogue fournisseur : enregistre des **candidats**, pas des ajouts.

    Les modèles inconnus sont mémorisés inactifs (`active=False`, cache de
    catalogue) — ils nourrissent l'écran « Modèles » sans rejoindre la sélection
    des rôles tant que l'admin ne les a pas ajoutés (choix explicite, §7.2).
    """
    listing = await catalog_mod.fetch_provider_models(
        row, api_key=_decrypt_key(row), timeout_s=min(row.timeout_s, 30.0)
    )
    # Croisement registre (§14.1-4) : best effort — un registre injoignable
    # laisse les métadonnées du listing seules, le refresh ne bloque jamais.
    dev_data = await catalog_mod.fetch_models_dev()
    bucket = catalog_mod.provider_of(row.base_url)
    details = listing.get("details") or {}
    # Relevé diff **en masse** : une seule lecture de l'existant puis un seul
    # flush — un listing en retourne facilement 300+, un upsert par modèle
    # coûterait plusieurs requêtes chacun dans la même transaction.
    known = {
        model.model_name: model
        for model in await cs.list_models(session, row.id)
    }
    added_names = [name for name in listing["models"] if name not in known]
    for name in added_names:
        enriched = catalog_mod.enrich_fields(
            details=details.get(name),
            dev=catalog_mod.models_dev_card(dev_data, name, bucket=bucket),
            sdk=catalog_mod.model_card(name),
        )
        session.add(
            LlmModel(
                backend_id=row.id,
                model_name=name,
                source="provider",
                # Candidat : découvert au relevé, pas encore ajouté à l'instance.
                active=False,
                fetched_at=utcnow(),
                **enriched,
            )
        )
    # Complément des modèles déjà enregistrés : un refresh antérieur pouvait
    # avoir ignoré les métadonnées (registre absent). Ne remplir que les cases
    # **vides** — jamais les choix de l'admin (D-M7) ni une valeur connue.
    options_backfilled = False
    for name, model in known.items():
        enriched = catalog_mod.enrich_fields(
            details=details.get(name),
            dev=catalog_mod.models_dev_card(dev_data, name, bucket=bucket),
        )
        changed = False
        for field in ("context_window", "supports_structured_output", "raw"):
            if getattr(model, field) is None and enriched.get(field) is not None:
                setattr(model, field, enriched[field])
                changed = True
        # Le profil publie borne les leviers du role : le completer quand il
        # manque. Les anciens choix de thinking du modele (colonnes legacy)
        # n'entrent plus dans la condition : ils ne sont plus lus par la
        # resolution des roles (migration `0030`).
        if model.reasoning_options is None:
            if enriched.get("reasoning_options") is not None:
                model.reasoning_options = enriched["reasoning_options"]
                options_backfilled = True
                changed = True
        else:
            # Profil `effort` sans valeurs : compléter par les paliers que
            # le SDK connaît (D-M16) — case vide seulement, jamais une
            # valeur connue ni un choix de l'admin.
            options = model.reasoning_options
            if (
                isinstance(options, dict)
                and options.get("type") == "effort"
                and not options.get("values")
            ):
                merged = catalog_mod.apply_effort_values(
                    options, catalog_mod.effort_levels(catalog_mod.model_card(name))
                )
                if merged != options:
                    model.reasoning_options = merged
                    options_backfilled = True
                    changed = True
        if changed:
            model.fetched_at = utcnow()
    await session.flush()
    discovered = len(added_names)
    # Des candidats découverts ne changent pas la configuration en vigueur
    # (aucun rôle n'y touche) ; seul un remplissage de `reasoning_options` le
    # fait — il change la résolution des rôles (escalade, D-M20) et compte
    # donc comme un changement de configuration (D-M4).
    if options_backfilled:
        await cs.bump_config_version(
            session, changed_by=user_id, reason=f"catalog:refreshed:{row.id}"
        )
    return ModelsRefreshOut(
        backend_id=row.id,
        models=listing["models"],
        discovered=discovered,
        latency_ms=listing["latency_ms"],
    )


@router.post(
    "/backends/{backend_id}/models/refresh",
    response_model=ModelsRefreshOut,
    dependencies=[Depends(require_csrf)],
)
async def refresh_backend_models(
    backend_id: str, auth: AdminUser, session: DbSession
) -> ModelsRefreshOut:
    """Relevé du catalogue du backend — candidats enregistrés **inactifs**.

    Rien n'est ajouté à l'instance ici : l'ajout est un choix explicite de
    l'admin (écran « Modèles »), seul chemin vers la sélection des rôles.
    """
    try:
        row = await cs.get_backend(session, backend_id)
        return await _refresh_models(session, row, auth.user.id)
    except cs.ConfigError as exc:
        raise _http_error(exc) from exc
    except sec.SecretError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"{exc} — ressaisir la clé du backend",
        ) from exc
    except catalog_mod.CatalogError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


# -------------------------------------------------------------------- rôles


@router.get("/roles", response_model=list[RoleAssignmentOut])
async def list_roles(auth: Viewer, session: DbSession) -> list[RoleAssignmentOut]:
    """Rôles + affectation + `spec` + carte-guide (annexe 2) ; `assigned` dit
    si la base porte déjà le rôle (D-M29 : la base est la seule source).

    `fallback` : repli d'un rôle **optionnel** non affecté (`namer` →
    `analyst`, D-N6) — l'UI l'affiche au lieu du badge « non affecté ».
    """
    del auth
    resolved = await effective_models(session)
    rows = await cs.load_roles(session)
    out: list[RoleAssignmentOut] = []
    for role in cs.KNOWN_ROLES:
        cfg = resolved.roles.get(role)
        row = rows.get(role)
        out.append(
            RoleAssignmentOut(
                role=role,
                backend_id=row.backend_id if row is not None else None,
                model=row.model if row is not None else None,
                spec=cfg.spec if cfg is not None else None,
                thinking=cfg.thinking if cfg is not None else None,
                reasoning_effort=cfg.reasoning_effort if cfg is not None else None,
                reasoning_budget=cfg.reasoning_budget if cfg is not None else None,
                max_token=row.max_token if row is not None else None,
                temperature=cfg.temperature if cfg is not None else None,
                effort_ladder=list(row.effort_ladder) if row is not None and row.effort_ladder else [],
                output_mode=row.output_mode if row is not None else "tool_call",
                guide_key=f"models.guide.{role}",
                assigned=row is not None,
                fallback=_OPTIONAL_ROLE_FALLBACKS.get(role),
            )
        )
    return out


@router.put(
    "/roles/{role}",
    response_model=RoleAssignmentOut,
    dependencies=[Depends(require_csrf)],
)
async def save_role(
    role: str, payload: RoleSaveRequest, auth: AdminUser, session: DbSession
) -> RoleAssignmentOut:
    """Affectation d'un modèle à un rôle — validation **structurelle** (D-M9).

    Refusée tant que la base n'a **aucun backend** (D-M29) : il faut d'abord
    créer un backend (écran « Backends ») auquel rattacher le rôle.
    """
    backends = await cs.list_backends(session)
    if not backends:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "aucun backend configuré — créez d'abord un backend "
                "(écran Backends) pour affecter un modèle à un rôle"
            ),
        )
    before = (await effective_models(session)).roles.get(role)
    try:
        row = await cs.save_role(
            session,
            role,
            backend_id=payload.backend_id,
            model=payload.model,
            max_token=payload.max_token,
            temperature=payload.temperature,
            thinking=payload.thinking,
            reasoning_effort=payload.reasoning_effort,
            reasoning_budget=payload.reasoning_budget,
            effort_ladder=payload.effort_ladder,
            output_mode=payload.output_mode,
            updated_by=auth.user.id,
            reason=payload.reason,
        )
    except cs.ConfigError as exc:
        raise _http_error(exc) from exc
    after = (await cs.load_models_config(session)).roles.get(role)
    audit.record(
        session,
        action="llm.role.updated",
        user_id=auth.user.id,
        entity_type="llm_role",
        entity_id=role,
        detail={
            "old_spec": before.spec if before is not None else None,
            "new_spec": after.spec if after is not None else None,
        },
    )
    return RoleAssignmentOut(
        role=role,
        backend_id=row.backend_id,
        model=row.model,
        spec=after.spec if after is not None else None,
        thinking=after.thinking if after is not None else None,
        reasoning_effort=after.reasoning_effort if after is not None else None,
        reasoning_budget=after.reasoning_budget if after is not None else None,
        max_token=row.max_token,
        temperature=after.temperature if after is not None else None,
        effort_ladder=list(row.effort_ladder) if row.effort_ladder else [],
        output_mode=row.output_mode,
        guide_key=f"models.guide.{role}",
        assigned=True,
        fallback=_OPTIONAL_ROLE_FALLBACKS.get(role),
    )


@router.get("/roles/{role}/impact", response_model=RoleImpactOut)
async def role_impact(
    role: str,
    auth: Viewer,
    session: DbSession,
    backend_id: str | None = Query(default=None),
    model: str | None = Query(default=None),
    max_token: int | None = Query(default=None),
    clear_max_token: bool = Query(default=False),
    temperature: float | None = Query(default=None),
    clear_temperature: bool = Query(default=False),
    thinking: bool | None = Query(default=None),
    clear_thinking: bool = Query(default=False),
    reasoning_effort: str | None = Query(default=None),
    clear_reasoning_effort: bool = Query(default=False),
    reasoning_budget: int | None = Query(default=None),
    clear_reasoning_budget: bool = Query(default=False),
    output_mode: str | None = Query(default=None),
    effort_ladder: str | None = Query(default=None),
) -> RoleImpactOut:
    """Rayon d'invalidation du changement projeté (§7.4, D-M24) : `spec` identique
    → « aucun effet » ; différent → volume de segments re-traités, comme dans un
    build. Pour `translator`, l'impact est global → confirmation explicite.
    Paramètres absents = valeurs conservées ; les drapeaux `clear_*` projettent
    le retrait du réglage (comme la sauvegarde avec la valeur absente du corps).
    Les leviers de raisonnement du rôle (`thinking` / `reasoning_effort` /
    `reasoning_budget`) suivent le même contrat."""
    del auth
    try:
        result = await cs.role_impact(
            session,
            role,
            backend_id=backend_id,
            model=model,
            max_token=max_token,
            clear_max_token=clear_max_token,
            temperature=temperature,
            clear_temperature=clear_temperature,
            thinking=thinking,
            clear_thinking=clear_thinking,
            reasoning_effort=reasoning_effort,
            clear_reasoning_effort=clear_reasoning_effort,
            reasoning_budget=reasoning_budget,
            clear_reasoning_budget=clear_reasoning_budget,
            output_mode=output_mode,
            effort_ladder=(
                [item.strip() for item in effort_ladder.split(",") if item.strip()]
                if effort_ladder
                else None
            ),
        )
    except cs.ConfigError as exc:
        raise _http_error(exc) from exc
    return RoleImpactOut(**result)


async def _test_role(request: Request, session: AsyncSession, role: str, auth: AuthContext) -> LlmTestOut:
    """Appel minimal journalisé (§7.3) : ok/ko, modèle, latence, coût, extrait."""
    settings = request.app.state.orchestrator.settings
    models = await effective_models(session)
    if role not in models.roles:
        detail = (
            f"rôle non configuré : {role} — assignez un modèle dans la webui (écran Modèles)"
            if role in cs.KNOWN_ROLES
            else f"rôle inconnu : {role}"
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=detail,
        )
    trace = uuid.uuid4().hex[:12]
    gateway = await request.app.state.orchestrator.gateway(f"llm-test-{trace}")
    try:
        text, call = await gateway.complete_text(
            session=session,
            role=role,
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
            entity_id=role,
            detail={"error": str(exc)[:500]},
        )
        await session.commit()
        return LlmTestOut(
            ok=False,
            role=role,
            model=models.get(role).model,
            error=str(exc)[:500],
        )
    audit.record(
        session,
        action="llm.test",
        user_id=auth.user.id,
        entity_type="llm_role",
        entity_id=role,
        detail={"llm_call_id": call.id, "model": call.model},
    )
    return LlmTestOut(
        ok=True,
        role=role,
        model=call.model,
        latency_ms=call.latency_ms,
        cost_usd=call.cost_usd,
        response=text[:80],
    )


@router.post("/roles/{role}/test", response_model=LlmTestOut, dependencies=[Depends(require_csrf)])
async def test_role(
    role: str, request: Request, auth: EditorUser, session: DbSession
) -> LlmTestOut:
    return await _test_role(request, session, role, auth)


@router.post("/test", response_model=LlmTestOut, dependencies=[Depends(require_csrf)])
async def test_llm_role(
    payload: LlmTestRequest,
    request: Request,
    auth: EditorUser,
    session: DbSession,
) -> LlmTestOut:
    """Teste la conf (forme historique, corps `{role}`) — idem `/roles/{role}/test`."""
    return await _test_role(request, session, payload.role, auth)


# ---------------------------------------------------------------- plan modeles


async def _plan_out(session: AsyncSession) -> ModelPlanOut:
    return ModelPlanOut(**(await model_plan_mod.plan_view(session)))


def _plan_selections(
    payload: ModelPlanSaveRequest,
) -> dict[str, model_plan_mod.PlanSelection | None]:
    return {
        slot_id: (
            model_plan_mod.PlanSelection(
                backend_id=selection.backend_id,
                model=selection.model,
                thinking=selection.thinking,
            )
            if selection is not None
            else None
        )
        for slot_id, selection in payload.slots.items()
    }


@router.get("/model-plan", response_model=ModelPlanOut)
async def get_model_plan(auth: Viewer, session: DbSession) -> ModelPlanOut:
    """Plan guide par slots — **vide** tant que l'operateur n'a rien choisi.

    Expose les slots (roles servis, qualites), la selection courante, l'etat de
    chaque role, les surcharges et les avertissements recalcules (famille,
    seconde chance, `toggle`, garde de raisonnement). Lecture seule : aucun role
    n'est ecrit.
    """
    del auth
    return await _plan_out(session)


@router.post(
    "/model-plan/preview",
    response_model=ModelPlanOut,
    dependencies=[Depends(require_csrf)],
)
async def preview_model_plan(
    payload: ModelPlanSaveRequest, auth: AdminUser, session: DbSession
) -> ModelPlanOut:
    """Apercu **non persistant** du plan projete (meme corps que le PUT).

    Recalcule exactement la vue de sauvegarde (famille, seconde chance,
    `toggle`, garde de raisonnement projetee) **sans ecrire** `app_settings`,
    aucun role, ni `config_version` — et sans entree d'audit. C'est la source de
    verite des avertissements « live » de l'UI : le navigateur peut la consulter
    a chaque changement de selection avant tout Enregistrer.
    """
    del auth
    try:
        view = await model_plan_mod.preview_plan_view(
            session,
            selections=_plan_selections(payload),
            overrides=payload.overrides,
        )
    except cs.ConfigError as exc:
        raise _http_error(exc) from exc
    return ModelPlanOut(**view)


@router.put("/model-plan", response_model=ModelPlanOut, dependencies=[Depends(require_csrf)])
async def save_model_plan(
    payload: ModelPlanSaveRequest, auth: AdminUser, session: DbSession
) -> ModelPlanOut:
    """Enregistre les selections **sans ecrire aucun role** (inerte).

    Chaque selection est validee (backend connu, modele ajoute a l'instance) ;
    aucun `config_version` n'est bumpe, donc aucune traduction invalidee. Le
    corps remplace le plan entier (slot absent = efface, surcharges levees).
    """
    selections = _plan_selections(payload)
    try:
        await model_plan_mod.save_plan(
            session,
            selections=selections,
            overrides=payload.overrides,
            user_id=auth.user.id,
        )
    except cs.ConfigError as exc:
        raise _http_error(exc) from exc
    audit.record(
        session,
        action="llm.model_plan.saved",
        user_id=auth.user.id,
        entity_type="app_setting",
        entity_id=model_plan_mod.MODEL_PLAN_SETTING_KEY,
        detail={
            "slots": sorted(slot_id for slot_id, sel in selections.items() if sel is not None),
            "overrides": sorted(role for role, value in payload.overrides.items() if value),
        },
    )
    return await _plan_out(session)


@router.post(
    "/model-plan/apply",
    response_model=ModelPlanApplyOut,
    dependencies=[Depends(require_csrf)],
)
async def apply_model_plan(auth: AdminUser, session: DbSession) -> ModelPlanApplyOut:
    """Ecrit les roles des slots selectionnes, en respectant les surcharges.

    Pre-validation atomique : une garde de raisonnement (D-J35) ou un profil
    incompatible sur un role non surcharge annule l'application (aucune ecriture
    partielle). Le thinking du slot est ecrit tel quel (`null` = conserver le
    thinking stocke ; `false` efface les leviers de raisonnement) ; les autres
    parametres du role sont conserves. Retourne les roles appliques, ignores
    (surcharges), le rayon d'invalidation et les avertissements recalcules.
    """
    try:
        result = await model_plan_mod.apply_plan(session, user_id=auth.user.id)
    except cs.ConfigError as exc:
        raise _http_error(exc) from exc
    audit.record(
        session,
        action="llm.model_plan.applied",
        user_id=auth.user.id,
        entity_type="app_setting",
        entity_id=model_plan_mod.MODEL_PLAN_SETTING_KEY,
        detail={
            "applied_roles": result["applied_roles"],
            "skipped_roles": result["skipped_roles"],
        },
    )
    return ModelPlanApplyOut(**result)


# ---------------------------------------------------------------- réglages


@router.get("/settings", response_model=SettingsOut)
async def get_settings(auth: AdminUser, session: DbSession) -> SettingsOut:
    del auth
    values = await cs.all_settings(session)
    specs = sorted(cs.SETTING_SCHEMAS.values(), key=lambda spec: spec.order)
    return SettingsOut(
        settings=[
            SettingSchemaOut(
                key=spec.key,
                kind=spec.kind,
                default=spec.default,
                value=values[spec.key],
                minimum=spec.minimum,
                maximum=spec.maximum,
                choices=list(spec.choices),
                order=spec.order,
                restart=spec.restart,
                label_key=spec.label_key,
                help_key=spec.help_key,
            )
            for spec in specs
        ],
    )


@router.put(
    "/settings/{key}",
    response_model=SettingSchemaOut,
    dependencies=[Depends(require_csrf)],
)
async def save_setting(
    key: str, payload: SettingSaveRequest, auth: AdminUser, session: DbSession
) -> SettingSchemaOut:
    try:
        value = await cs.set_setting(session, key, payload.value, user_id=auth.user.id)
    except cs.ConfigError as exc:
        raise _http_error(exc) from exc
    audit.record(
        session,
        action="llm.setting.updated",
        user_id=auth.user.id,
        entity_type="app_setting",
        entity_id=key,
    )
    spec = cs.SETTING_SCHEMAS[key]
    return SettingSchemaOut(
        key=spec.key,
        kind=spec.kind,
        default=spec.default,
        value=value,
        minimum=spec.minimum,
        maximum=spec.maximum,
        choices=list(spec.choices),
        order=spec.order,
        restart=spec.restart,
        label_key=spec.label_key,
        help_key=spec.help_key,
    )


# ------------------------------------------------ catalogue, export, secrets


@router.get("/catalog", response_model=CatalogOut)
async def get_catalog(auth: Viewer, session: DbSession) -> CatalogOut:
    """Modèles **ajoutés** à l'instance, tous backends — alimente le sélecteur
    de la page Rôles. Un modèle jamais ajouté (simple candidat de catalogue)
    n'y figure pas : la sélection ne choisit que parmi des choix de l'admin.

    `supports_structured_output` porte la disponibilité **effective** de la
    sortie structurée : publiée par le listing / le registre, sinon carte du
    SDK (D-M16) — la page Rôles en dépend pour son défaut `json_schema`.
    """
    del auth
    rows = await cs.list_models(session, active=True)
    out: list[CatalogModelOut] = []
    for row in rows:
        supported = row.supports_structured_output
        if supported is None:
            supported = catalog_mod.sdk_structured_support(catalog_mod.model_card(row.model_name))
        out.append(
            CatalogModelOut(
                id=row.id,
                model_name=row.model_name,
                source=row.source,
                backend_id=row.backend_id,
                known=True,
                supports_structured_output=supported,
                reasoning_options=row.reasoning_options,
                reasoning_compatibility=ReasoningCompatibilityOut(
                    **reasoning_compatibility(row.reasoning_options).as_dict()
                ),
            )
        )
    return CatalogOut(models=out)


@router.post(
    "/catalog/refresh",
    response_model=list[ModelsRefreshOut],
    dependencies=[Depends(require_csrf)],
)
async def refresh_catalog(auth: AdminUser, session: DbSession) -> list[ModelsRefreshOut]:
    """Rafraîchit le listing de chaque backend actif (cache de catalogue)."""
    results: list[ModelsRefreshOut] = []
    for row in await cs.list_backends(session):
        if not row.enabled:
            continue
        try:
            results.append(await _refresh_models(session, row, auth.user.id))
        except catalog_mod.CatalogError:
            continue
        except sec.SecretError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"{exc} — ressaisir la clé du backend",
            ) from exc
        # Commit par backend : le releve du backend suivant est un appel reseau
        # (HTTP). Les upserts du backend courant sont deja flushes ; les garder
        # non committes ferait tenir le verrou d'ecriture SQLite pendant ce
        # second releve (les autres ecrivains attendent puis echouent en
        # `database is locked`). Le releve reseau precede toutes les ecritures
        # d'un backend : un backend en echec ne committe rien, les backends
        # precedents restent committes (progression partielle, releve idempotent).
        await session.commit()
    audit.record(
        session,
        action="llm.catalog.refreshed",
        user_id=auth.user.id,
        detail={"backends": len(results)},
    )
    return results


@router.get("/export", response_model=ConfigExportOut)
async def export_config(auth: AdminUser, session: DbSession) -> ConfigExportOut:
    del auth
    return ConfigExportOut(**(await cs.export_config(session)))


@router.get("/versions", response_model=ConfigVersionsOut)
async def list_versions(auth: Viewer, session: DbSession) -> ConfigVersionsOut:
    """Historique de configuration — consultation seule, **pas de restore** (D-M19)."""
    del auth
    rows = await cs.list_config_versions(session)
    return ConfigVersionsOut(
        current_version=await cs.current_config_version(session),
        versions=[
            ConfigVersionOut(
                version=row.version,
                changed_by=row.changed_by,
                reason=row.reason,
                created_at=row.created_at,
            )
            for row in rows
        ],
    )


@router.get("/secrets/status", response_model=SecretsStatusOut)
async def secrets_status(auth: AdminUser) -> SecretsStatusOut:
    del auth
    state = sec.master_key_state()
    return SecretsStatusOut(
        master_key_set=state == sec.MASTER_KEY_OK,
        master_key_state=state,
        master_key_min_len=sec.MIN_MASTER_KEY_LEN,
        cipher_id=sec.current_cipher_id(),
    )


@router.post(
    "/secrets/rotate",
    response_model=SecretsRotateOut,
    dependencies=[Depends(require_csrf)],
)
async def rotate_secrets(auth: AdminUser, session: DbSession) -> SecretsRotateOut:
    """Rechiffre les clés avec la clé maîtresse courante (§4.4) — sans changer la
    `config_version` (D-M4) : aucune traduction invalidée."""
    state = sec.master_key_state()
    if state != sec.MASTER_KEY_OK:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=sec.master_key_problem(state, refused="rotation impossible"),
        )
    result = await cs.rotate_stored_secrets(session, user_id=auth.user.id)
    audit.record(
        session,
        action="llm.secrets.rotated",
        user_id=auth.user.id,
        detail={"rotated": len(result["rotated"]), "needs_reentry": result["needs_reentry"]},
    )
    return SecretsRotateOut(**result)
