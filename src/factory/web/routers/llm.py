"""Webui: LLM configuration - admin area (section 6 of the migration plan).

The LLM configuration lives **in the database** (D-M1): this API is its only
editor. Write reserved for `admin` (D-M10), tests for `editor`+, read for
`reader` (section 9). Secrets **never** leave (D-M11): `key_set` + hint,
never the key - neither in a response, nor in a log, nor in `audit_log`.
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

#: Optional roles and their fallback (`cs.REQUIRED_ROLES` outside `namer`, D-N6):
#: exposed to the UI to display "analyst fallback" instead of the alert badge.
_OPTIONAL_ROLE_FALLBACKS: dict[str, str] = {"namer": "analyst"}


def _http_error(exc: cs.ConfigError) -> HTTPException:
    """Translate configuration errors into an explicit HTTP status."""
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
        # Hints only (`...abcd`): header values are credentials,
        # never returned (D-M11) - same regime as the API key.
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
    """Fill the **missing** metadata from the published sources (D-M6).

    Only fills the fields not provided by the request **and** empty in the database:
    an already known value is never overwritten (D-M7). Best effort - registry
    unreachable -> `{}`.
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
    # `reasoning_options` carries the published profile: only the admin's choice on
    # this profile is respected - the reasoning levers live on the role.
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
    """Backend key for an outgoing call - never returned, never logged.

    An unreadable key (master key missing or rotated) propagates `SecretError`
    (same contract as `LlmGateway.connection_for`): never a silently
    unauthenticated request. The endpoints translate the failure into
    409 "unreadable key" (re-entry / rotation).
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
        # Never the API key: only the address is shown (it is operational).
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
    """Known backends offered to the "Backends" screen (D-M30).

    Locked presets (provider, endpoint, protocol) + "OpenAI Compatible"
    that alone opens the custom configuration. Read open to `reader`.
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
    """Deletion - refused (409) while **models** are recorded on it.

    Orphan assignments (model never recorded) are removed with
    the backend and traced in the log.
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
    """Connectivity test + listing (logged) - never the key or the headers."""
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


# ------------------------------------------------------------------ models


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
    """Add **or configure** a model (section 0.2) - free entry always possible.

    Fields absent from the request keep their current value. The
    reasoning levers are no longer model settings: they live on
    the role (migration `0030`).
    """
    try:
        existing = await cs.get_model(session, backend_id, payload.model_name)
        # Partial update delegated to `upsert_model` (`_UNSET` contract):
        # transmit only the fields **present** in the request. A merge
        # here would duplicate the rule and silently regress the fields
        # of a concurrent update not transmitted (read before write).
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
    """Deletion - **allowed even when assigned to roles** (warning).

    The assignments of the affected roles are removed with the model;
    `unassigned_roles` lists them (role to reassign, never a ghost
    assignment).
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
    """Provider catalog listing: records **candidates**, not additions.

    Unknown models are stored inactive (`active=False`, catalog cache) - they feed
    the "Models" screen without joining the role selection until the admin
    has added them (explicit choice, section 7.2).
    """
    listing = await catalog_mod.fetch_provider_models(
        row, api_key=_decrypt_key(row), timeout_s=min(row.timeout_s, 30.0)
    )
    # Cross with the registry (section 14.1-4): best effort - an unreachable registry
    # leaves the listing metadata alone, the refresh never blocks.
    dev_data = await catalog_mod.fetch_models_dev()
    bucket = catalog_mod.provider_of(row.base_url)
    details = listing.get("details") or {}
    # **Bulk** diff listing: a single read of the existing then a single
    # flush - a listing easily returns 300+, an upsert per model
    # would cost several requests each in the same transaction.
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
                # Candidate: discovered at listing, not yet added to the instance.
                active=False,
                fetched_at=utcnow(),
                **enriched,
            )
        )
    # Complement of already recorded models: a previous refresh could
    # have ignored the metadata (registry absent). Only fill the **empty**
    # slots - never the admin's choices (D-M7) nor a known value.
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
        # The published profile bounds the role's levers: complete it when it
        # is missing. The old thinking choices of the model (legacy columns)
        # no longer enter the condition: they are no longer read by the
        # role resolution (migration `0030`).
        if model.reasoning_options is None:
            if enriched.get("reasoning_options") is not None:
                model.reasoning_options = enriched["reasoning_options"]
                options_backfilled = True
                changed = True
        else:
            # `effort` profile without values: complete with the tiers that
            # the SDK knows (D-M16) - empty slot only, never a
            # known value nor an admin choice.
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
    # Discovered candidates do not change the configuration in force
    # (no role touches them); only a backfill of `reasoning_options` does -
    # it changes the role resolution (escalation, D-M20) and therefore
    # counts as a configuration change (D-M4).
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
    """Backend catalog listing - candidates recorded **inactive**.

    Nothing is added to the instance here: the addition is an explicit choice of
    the admin ("Models" screen), the only path to role selection.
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


# -------------------------------------------------------------------- roles


@router.get("/roles", response_model=list[RoleAssignmentOut])
async def list_roles(auth: Viewer, session: DbSession) -> list[RoleAssignmentOut]:
    """Roles + assignment + `spec` + guide card (appendix 2); `assigned` says
    whether the database already carries the role (D-M29: the database is the only source).

    `fallback`: fallback of an **optional** unassigned role (`namer` ->
    `analyst`, D-N6) - the UI displays it instead of the "unassigned" badge.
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
    """Assignment of a model to a role - **structural** validation (D-M9).

    Refused while the database has **no backend** (D-M29): a backend must first
    be created ("Backends" screen) to which the role is attached.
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
    """Invalidation radius of the projected change (section 7.4, D-M24): identical `spec`
    -> "no effect"; different -> volume of re-processed segments, as in a
    build. For `translator`, the impact is global -> explicit confirmation.
    Absent parameters = kept values; the `clear_*` flags project
    the removal of the setting (like saving with the value absent from the body).
    The reasoning levers of the role (`thinking` / `reasoning_effort` /
    `reasoning_budget`) follow the same contract."""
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
    """Minimal logged call (section 7.3): ok/ko, model, latency, cost, snippet."""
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
    except Exception as exc:  # noqa: BLE001 - any conf/network error is displayed as is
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
    """Test the config (historical form, body `{role}`) - same as `/roles/{role}/test`."""
    return await _test_role(request, session, payload.role, auth)


# ---------------------------------------------------------------- model plan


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
    """Slot guide plan - **empty** as long as the operator has chosen nothing.

    Exposes the slots (served roles, qualities), the current selection, the state of
    each role, the overrides and the recomputed warnings (family,
    second chance, `toggle`, reasoning guard). Read-only: no role
    is written.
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
    """**Non-persistent** preview of the projected plan (same body as the PUT).

    Recomputes exactly the save view (family, second chance,
    `toggle`, projected reasoning guard) **without writing** `app_settings`,
    any role, or `config_version` - and without an audit entry. It is the source of
    truth for the "live" warnings of the UI: the browser can consult it
    on each selection change before any Save.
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
    """Record the selections **without writing any role** (inert).

    Each selection is validated (known backend, model added to the instance);
    no `config_version` is bumped, so no translation invalidated. The
    body replaces the whole plan (absent slot = cleared, overrides lifted).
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
    """Write the roles of the selected slots, respecting the overrides.

    Atomic pre-validation: a reasoning guard (D-J35) or an
    incompatible profile on a non-overridden role cancels the application (no partial
    write). The thinking of the slot is written as is (`null` = keep the
    stored thinking; `false` clears the reasoning levers); the other
    parameters of the role are kept. Returns the applied roles, skipped
    (overrides), the invalidation radius and the recomputed warnings.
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


# ---------------------------------------------------------------- settings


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


# ------------------------------------------------ catalog, export, secrets


@router.get("/catalog", response_model=CatalogOut)
async def get_catalog(auth: Viewer, session: DbSession) -> CatalogOut:
    """Models **added** to the instance, all backends - feeds the selector
    of the Roles page. A model never added (simple catalog candidate)
    does not appear there: the selection only chooses among the admin's choices.

    `supports_structured_output` carries the **effective** availability of
    structured output: published by the listing / the registry, otherwise the SDK
    card (D-M16) - the Roles page depends on it for its `json_schema` default.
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
    """Refresh the listing of each active backend (catalog cache)."""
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
        # Commit per backend: the listing of the next backend is a network call
        # (HTTP). The upserts of the current backend are already flushed; keeping them
        # uncommitted would hold the SQLite write lock during that
        # second listing (other writers wait then fail with
        # `database is locked`). The network listing precedes all the writes
        # of a backend: a failing backend commits nothing, the previous
        # backends stay committed (partial progress, idempotent listing).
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
    """Configuration history - read only, **no restore** (D-M19)."""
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
    """Re-encrypt the keys with the current master key (section 4.4) - without changing
    the `config_version` (D-M4): no translation invalidated."""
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
