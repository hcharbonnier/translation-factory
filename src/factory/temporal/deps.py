"""Conteneur de dépendances du worker Temporal (M3).

Les activités Temporal sont sans état : elles obtiennent leurs dépendances
(fabrique de sessions, configuration, passerelle LLM) via ce conteneur,
initialisé une fois au démarrage du worker (`app.run_worker`) ou injecté par les
tests (passerelle stub + base en mémoire). La passerelle est créée par run :
elle reçoit la session de l'activité à chaque appel (journalisation `llm_calls`).

La **config de rôles** n'est pas portée par ce conteneur : elle est résolue en
début d'activité (base, D-M1/D-M29) et portée par la passerelle
(`gateway.models`) — jamais de copie périmée au redémarrage du worker (§12).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.config import Settings
from factory.llm.client import LlmGateway

GatewayFactory = Callable[[str], Awaitable[LlmGateway]]


@dataclass
class Deps:
    settings: Settings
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
