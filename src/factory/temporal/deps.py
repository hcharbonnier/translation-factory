"""Conteneur de dépendances du worker Temporal (M3).

Les activités Temporal sont sans état : elles obtiennent leurs dépendances
(fabrique de sessions, configuration, modèles, passerelle LLM) via ce conteneur,
initialisé une fois au démarrage du worker (`app.run_worker`) ou injecté par les
tests (passerelle stub + base en mémoire). La passerelle est créée par run :
elle reçoit la session de l'activité à chaque appel (journalisation `llm_calls`).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.config import Settings
from factory.llm.gateway import LlmGateway
from factory.llm.roles import ModelsConfig

GatewayFactory = Callable[[str], LlmGateway]


@dataclass
class Deps:
    settings: Settings
    models: ModelsConfig
    sessions: async_sessionmaker[AsyncSession]
    gateway_factory: GatewayFactory


_deps: Deps | None = None


def init_deps(deps: Deps) -> None:
    global _deps
    _deps = deps


def get_deps() -> Deps:
    if _deps is None:
        raise RuntimeError("dépendances Temporal non initialisées (appeler init_deps)")
    return _deps
