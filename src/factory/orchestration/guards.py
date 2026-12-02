"""Gardes d'exécution partagées (BF-05/BF-06) — état budget et règles de lancement.

Deux préoccupations centralisées ici pour être appliquées **de la même façon** par
tous les points d'entrée (Webui, API directe, CLI, Temporal, relecture) :

- l'état **opérateur** du budget (`pause` / `resume` / `stop` journalisés dans
  `audit_log`) et la liste des étapes qui consomment du LLM ;
- la règle de lancement : une œuvre archivée, un budget hors `running` ou un job
  actif bloquent l'exécution — sans dépendre du bouton utilisé dans l'UI.

`factory.web.budgetstate` ré-exporte ces primitives pour les écrans système.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.db.orm import AuditLog
from factory.llm.config_store import effective_models

BUDGET_ACTIONS: dict[str, str] = {
    "budget.pause": "paused",
    "budget.resume": "running",
    "budget.stop": "stopped",
}
# Étapes refusées hors budget `running` : `pipeline` (enchaînement complet) est
# inclus car il déclenche des étapes consommatrices de LLM (pré-passe, traduction) ;
# `rename` (re-nommage N7) consomme le namer, le relecteur et le conseil.
LLM_STAGES = frozenset({"prepass", "rename", "translate", "bench", "pipeline"})


async def operator_state(session: AsyncSession) -> tuple[str, datetime | None]:
    """État opérateur du budget : dernière commande journalisée (`running` par défaut)."""
    row = (
        (
            await session.execute(
                select(AuditLog)
                .where(AuditLog.action.in_(tuple(BUDGET_ACTIONS)))
                .order_by(AuditLog.id.desc())
            )
        )
        .scalars()
        .first()
    )
    if row is None:
        return "running", None
    return BUDGET_ACTIONS.get(row.action, "running"), row.created_at


logger = logging.getLogger(__name__)

# Roles dont une commutation de spec est comptee au niveau du run : ce sont les
# seuls roles dont le changement invalide le corpus traduit (invariant 6).
MODEL_SWITCH_ROLES = frozenset({"translator", "judge"})


def role_specs(models: Any) -> dict[str, str]:
    """Spec effectif de chaque role configure (modele + reglages de requete)."""
    return {role: cfg.spec for role, cfg in models.roles.items()}


async def snapshot_role_specs(session_factory: async_sessionmaker[AsyncSession]) -> dict[str, str]:
    """Snapshot des specs de roles actifs, lu depuis la config en base."""
    async with session_factory() as session:
        models = await effective_models(session)
        await session.commit()
    return role_specs(models)


class ModelDriftGuard:
    """Compare les specs actifs au snapshot du run, avertit sans jamais arreter.

    Un changement de modele en cours de run coute deja une invalidation
    (invariant 6) : il est signale une fois par role et par divergence, jamais
    transforme en echec. La deduplication porte sur `(role, attendu, courant)`,
    si bien qu'un retour a une valeur deja signalee ne re-avertit pas et qu'une
    nouvelle valeur signale une nouvelle divergence.
    """

    def __init__(self, snapshot: Mapping[str, str]) -> None:
        self._snapshot = dict(snapshot)
        self._warned: set[tuple[str, str, str]] = set()
        self._divergences: list[dict[str, str | None]] = []
        # Derniere spec observee par role de commutation, amorcee sur le snapshot
        # du run : la premiere observation divergente compte deja une commutation.
        self._last_specs: dict[str, str | None] = {
            role: self._snapshot.get(role) for role in MODEL_SWITCH_ROLES
        }
        self._switch_count = 0

    @property
    def snapshot(self) -> dict[str, str]:
        return dict(self._snapshot)

    @property
    def divergences(self) -> list[dict[str, str | None]]:
        return [dict(entry) for entry in self._divergences]

    @property
    def model_switches(self) -> int:
        """Nombre de commutations translator/judge observees depuis le snapshot."""
        return self._switch_count

    def _observe_switches(self, current: Mapping[str, str]) -> None:
        for role in sorted(MODEL_SWITCH_ROLES):
            actual = current.get(role)
            if self._last_specs.get(role) == actual:
                continue
            self._last_specs[role] = actual
            self._switch_count += 1

    def observe(self, current: Mapping[str, str]) -> list[dict[str, str | None]]:
        """Enregistre les divergences nouvelles, journalise, retourne ces dernieres."""
        self._observe_switches(current)
        fresh: list[dict[str, str | None]] = []
        for role in sorted(set(self._snapshot) | set(current)):
            expected = self._snapshot.get(role)
            actual = current.get(role)
            if expected == actual:
                continue
            key = (role, expected or "", actual or "")
            if key in self._warned:
                continue
            self._warned.add(key)
            entry: dict[str, str | None] = {
                "role": role,
                "expected": expected,
                "current": actual,
            }
            self._divergences.append(entry)
            fresh.append(entry)
            logger.warning(
                "model drift during run: role=%s expected=%s current=%s",
                role,
                expected,
                actual,
            )
        return fresh

    async def check(self, session_factory: async_sessionmaker[AsyncSession]) -> list[dict[str, str | None]]:
        """Frontiere de run : compare la config active au snapshot initial.

        Fail-open : une lecture de configuration impossible ne doit jamais
        interrompre le run (la garde est un avertissement, pas une condition
        d'execution).
        """
        try:
            current = await snapshot_role_specs(session_factory)
        except Exception:
            logger.warning("model drift check skipped: role config unreadable", exc_info=True)
            return []
        return self.observe(current)
