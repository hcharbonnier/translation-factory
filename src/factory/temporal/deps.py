"""Dependency container of the Temporal worker (M3).

Temporal activities are stateless: they obtain their dependencies
(session factory, configuration, LLM gateway) through this container,
initialized once at worker startup (`app.run_worker`) or injected by the
tests (stub gateway + in-memory database). The gateway is created per run:
it receives the activity session on each call (`llm_calls` logging).

The **role config** is not carried by this container: it is resolved at the
start of the activity (DB, D-M1/D-M29) and carried by the gateway
(`gateway.models`) -- never a stale copy on worker restart (section 12).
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
