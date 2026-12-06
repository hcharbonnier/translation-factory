"""Leviers de raisonnement d'une proposition hors pipeline (D-J35, C2.2).

Une proposition (texte alternatif d'un segment, variantes d'un nom) substitue
**en mémoire** le modèle du rôle pour un seul appel : la configuration stockée du
rôle n'est jamais modifiée (D-M1/D-M12). Ce module isole la règle de
compatibilité entre les leviers du rôle et le profil publié du modèle choisi,
partagée par la relecture (`review.py`) et l'assistant synonymes multi-modèles.

`proposal_reasoning` est pure (aucune I/O) ; `build_proposal_config` lit les
limites publiées du modèle choisi et applique le raisonnement effectif
(`resolve_effective_reasoning`) avant le calcul du `spec` — provenance et clé
d'idempotence portent donc ce qui part réellement (invariant 6).
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from factory.llm.config_store import resolve_model_window_limits
from factory.llm.roles import RoleConfig, resolve_effective_reasoning


def proposal_reasoning(
    options: dict[str, Any] | None, base: RoleConfig
) -> tuple[bool | None, str | None, int | None, bool, str | None, bool]:
    """Leviers de raisonnement compatibles avec le profil publie du modele choisi.

    Retourne ``(thinking, effort, budget, fallback, note, allow_escalation)``.
    Le role stocke garde ses parametres : l'override vit seulement pour l'appel
    de proposition. Si un levier configure n'est pas supporte par le profil
    (`toggle`, `effort`, `budget_tokens`), on ne l'envoie jamais : la proposition
    part **sans raisonnement** et `fallback` le dit dans la reponse.
    `allow_escalation` reste faux hors profil `effort`/libre, pour ne pas
    reintroduire un `reasoning_effort` par l'escalade de fenetre (C2.2).
    """
    if base.thinking is False:
        return False, None, None, False, None, False
    has_levers = (
        base.thinking is not None
        or base.reasoning_effort is not None
        or base.reasoning_budget is not None
    )
    if not isinstance(options, dict) or options.get("type") is None:
        return (
            False,
            None,
            None,
            has_levers,
            (
                "profil de raisonnement non publie, proposition sans raisonnement"
                if has_levers
                else None
            ),
            False,
        )
    profile_type = options.get("type")
    if profile_type == "toggle":
        if base.reasoning_effort is not None or base.reasoning_budget is not None:
            return (
                False,
                None,
                None,
                True,
                "profil toggle : effort/budget incompatibles, proposition sans raisonnement",
                False,
            )
        return base.thinking, None, None, False, None, False
    if profile_type == "effort":
        if base.reasoning_budget is not None:
            return (
                False,
                None,
                None,
                True,
                "profil effort : budget incompatible, proposition sans raisonnement",
                False,
            )
        values = options.get("values")
        if (
            base.reasoning_effort is not None
            and isinstance(values, list)
            and values
            and base.reasoning_effort not in values
        ):
            return (
                False,
                None,
                None,
                True,
                "palier hors profil publie, proposition sans raisonnement",
                False,
            )
        return base.thinking, base.reasoning_effort, None, False, None, True
    if profile_type == "budget_tokens":
        if base.reasoning_effort is not None:
            return (
                False,
                None,
                None,
                True,
                "profil budget_tokens : effort incompatible, proposition sans raisonnement",
                False,
            )
        low = options.get("min")
        high = options.get("max")
        budget = base.reasoning_budget
        if budget is not None and (
            (isinstance(low, int) and budget < low)
            or (isinstance(high, int) and budget > high)
        ):
            return (
                False,
                None,
                None,
                True,
                "budget hors bornes publiees, proposition sans raisonnement",
                False,
            )
        return base.thinking, None, budget, False, None, False
    return (
        False,
        None,
        None,
        has_levers,
        (
            "profil de raisonnement inconnu, proposition sans raisonnement"
            if has_levers
            else None
        ),
        False,
    )


async def build_proposal_config(
    session: AsyncSession,
    base: RoleConfig,
    *,
    model: str,
    backend_id: str | None,
    reasoning_options: dict[str, Any] | None,
) -> tuple[RoleConfig, bool, str | None]:
    """Config effective d'une proposition pour un modèle choisi.

    Le modèle et le backend sont substitués **en mémoire** ; les leviers sont
    filtrés par `proposal_reasoning` puis complétés par les défauts publiés
    (`resolve_effective_reasoning`). Le transport de sortie structurée reste
    celui du rôle de base : `supports_structured_output` est une information de
    catalogue, jamais un filtre — un modèle qui ne peut pas servir le transport
    échoue **pour son propre appel** et l'appelant le rapporte.
    """
    thinking, effort, budget, fallback, note, allow_escalation = proposal_reasoning(
        reasoning_options, base
    )
    cfg = replace(
        base,
        model=model,
        backend_id=backend_id,
        thinking=thinking,
        reasoning_effort=effort,
        reasoning_budget=budget,
        effort_ladder=base.effort_ladder if allow_escalation else (),
    )
    limits = await resolve_model_window_limits(session, cfg)
    cfg = resolve_effective_reasoning(cfg, limits, reasoning_options)
    return cfg, fallback, note
