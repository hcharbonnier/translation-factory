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

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import AuditLog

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
