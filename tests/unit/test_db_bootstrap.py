"""Bootstrap des reglages effectifs : le pool reel suit `app_settings` (D-M23).

`make_engine` dimensionne son pool depuis `llm_phase_concurrency` /
`arc_concurrency`. Les valeurs administratives vivent en base ; le helper
d'amorcage doit les lire avant que le moteur long de `web` / worker / jobs CLI
ne soit cree, sinon le pool reste dimensionne sur le seul `.env` (regression
`capacity=30` alors que la base demande 50).
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from factory.config import Settings
from factory.db import bootstrap as bootstrap_mod
from factory.db import engine as db_engine
from factory.db.bootstrap import resolve_effective_settings
from factory.db.engine import ensure_schema, make_engine, make_session_factory, session_scope
from factory.llm.config_store import set_setting


def _env_settings(tmp_path: Path) -> Settings:
    """Reglages d'environnement : phase 4, arc 2 (soit une pointe historique 10)."""
    return Settings(
        _env_file=None,
        db_url=f"sqlite+aiosqlite:///{tmp_path / 'bootstrap.db'}",
        llm_phase_concurrency=4,
        arc_concurrency=2,
    )


async def _seed(tmp_path: Path, *, phase: int, arc: int) -> Settings:
    """Ecrit des lignes `app_settings` (schema prepare) et rend la base `.env`."""
    base = _env_settings(tmp_path)
    engine = make_engine(base)
    try:
        await ensure_schema(engine)
        sessions = make_session_factory(engine)
        async with session_scope(sessions) as session:
            await set_setting(session, "llm_phase_concurrency", phase)
            await set_setting(session, "arc_concurrency", arc)
    finally:
        await engine.dispose()
    return base


def _capacity(engine: AsyncEngine) -> int:
    return engine.pool.size() + engine.pool._max_overflow  # type: ignore[attr-defined]


def _pool_timeout(engine: AsyncEngine) -> float:
    return engine.pool._timeout  # type: ignore[attr-defined]


async def test_empty_app_settings_returns_env_defaults(tmp_path: Path) -> None:
    """Base neuve sans `app_settings` : les valeurs `.env` sont rendues telles quelles."""
    base = _env_settings(tmp_path)
    resolved = await resolve_effective_settings(base)
    assert resolved.llm_phase_concurrency == 4
    assert resolved.arc_concurrency == 2
    assert resolved.db_url == base.db_url


async def test_app_settings_primes_phase_and_arc(tmp_path: Path) -> None:
    """`app_settings` (phase 50, arc 2) prime sur `.env` (phase 4, arc 2)."""
    base = await _seed(tmp_path, phase=50, arc=2)
    resolved = await resolve_effective_settings(base)
    assert resolved.llm_phase_concurrency == 50
    assert resolved.arc_concurrency == 2

    engine = make_engine(resolved)
    try:
        # Pointe 2 * (1 + 50) = 102 : pool_size plafonne a 100, overflow 20.
        # Capacite 120 couvre la pointe ; 150 n'est atteint qu'a phase 0
        # (plafond backend complet, voir le test suivant).
        peak = 2 * (1 + 50)
        assert engine.pool.size() == 100
        assert engine.pool._max_overflow == 20  # type: ignore[attr-defined]
        assert _capacity(engine) == 120
        assert _capacity(engine) >= peak
        assert _pool_timeout(engine) == 120.0
    finally:
        await engine.dispose()


async def test_regression_env_only_pool_is_30_while_effective_is_larger(tmp_path: Path) -> None:
    """Regression du chemin prefixe : `make_engine(get_settings())` donne 30,
    le helper resout 50 en base et le moteur reel depasse 30."""
    base = _env_settings(tmp_path)
    env_engine = make_engine(base)
    try:
        assert _capacity(env_engine) == 30
        assert _pool_timeout(env_engine) == 120.0
    finally:
        await env_engine.dispose()

    # Meme fichier SQLite : la ligne administrative est ecrite apres coup.
    base = await _seed(tmp_path, phase=50, arc=2)
    resolved = await resolve_effective_settings(base)
    assert resolved.llm_phase_concurrency == 50

    fixed_engine = make_engine(resolved)
    try:
        assert _capacity(fixed_engine) >= 102
        assert _capacity(fixed_engine) > _capacity(env_engine)
        assert _pool_timeout(fixed_engine) == 120.0
    finally:
        await fixed_engine.dispose()


async def test_unlimited_phase_effective_reaches_full_sqlite_ceiling(tmp_path: Path) -> None:
    """Phase 0 en base (aucune limite de phase) : le moteur effectif atteint le
    plafond backend complet 100 + 50 = 150, timeout 120 s."""
    base = await _seed(tmp_path, phase=0, arc=2)
    resolved = await resolve_effective_settings(base)
    assert resolved.llm_phase_concurrency == 0

    engine = make_engine(resolved)
    try:
        assert engine.pool.size() == 100
        assert engine.pool._max_overflow == 50  # type: ignore[attr-defined]
        assert _capacity(engine) == 150
        assert _pool_timeout(engine) == 120.0
    finally:
        await engine.dispose()


def _track_bootstrap_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[dict[str, AsyncEngine], list[AsyncEngine]]:
    """Capture le moteur d'amorcage et les appels a `dispose`."""
    created: dict[str, AsyncEngine] = {}
    disposed: list[AsyncEngine] = []
    real_make = db_engine.make_engine

    def tracking_make(
        settings: Settings | None = None,
        url: str | None = None,
        *,
        log_pool_config: bool = True,
    ) -> AsyncEngine:
        engine = real_make(settings, url, log_pool_config=log_pool_config)
        created["engine"] = engine
        return engine

    monkeypatch.setattr(bootstrap_mod, "make_engine", tracking_make)
    original_dispose = AsyncEngine.dispose

    async def tracking_dispose(self: AsyncEngine) -> None:
        disposed.append(self)
        await original_dispose(self)

    monkeypatch.setattr(AsyncEngine, "dispose", tracking_dispose)
    return created, disposed


async def test_bootstrap_engine_is_disposed(tmp_path: Path, monkeypatch) -> None:
    """Le moteur d'amorcage est toujours libere : aucune connexion ne reste ouverte."""
    base = _env_settings(tmp_path)
    created, disposed = _track_bootstrap_engine(monkeypatch)

    await resolve_effective_settings(base)

    assert "engine" in created
    assert created["engine"] in disposed
    assert created["engine"].pool.checkedout() == 0


async def test_bootstrap_engine_disposed_when_schema_preparation_fails(
    tmp_path: Path, monkeypatch
) -> None:
    """Une exception pendant la preparation libere quand meme le moteur."""
    base = _env_settings(tmp_path)
    created, disposed = _track_bootstrap_engine(monkeypatch)

    async def failing_prepare(engine: AsyncEngine, settings: Settings) -> None:
        raise RuntimeError("schema failed")

    monkeypatch.setattr(bootstrap_mod, "prepare_schema", failing_prepare)

    with pytest.raises(RuntimeError, match="schema failed"):
        await resolve_effective_settings(base)

    assert "engine" in created
    assert created["engine"] in disposed
    assert created["engine"].pool.checkedout() == 0


async def test_bootstrap_does_not_log_and_real_engine_logs_effective_capacity(
    tmp_path: Path, monkeypatch, caplog
) -> None:
    """Seul le moteur reel journalise, avec la capacite effective (phase 50)."""
    base = await _seed(tmp_path, phase=50, arc=2)
    caplog.clear()
    monkeypatch.setattr(db_engine, "_logged_pool_configs", set())

    with caplog.at_level(logging.INFO, logger="factory.db.engine"):
        resolved = await resolve_effective_settings(base)
    bootstrap_lines = [r for r in caplog.records if r.name == "factory.db.engine"]
    assert bootstrap_lines == [], "le pool d'amorcage ne doit pas etre journalise"

    with caplog.at_level(logging.INFO, logger="factory.db.engine"):
        engine = make_engine(resolved)
    try:
        lines = [r.getMessage() for r in caplog.records if r.name == "factory.db.engine"]
        assert len(lines) == 1
        assert "backend=sqlite" in lines[0]
        assert "capacity=120" in lines[0]
        assert "bootstrap.db" not in lines[0], "le log ne doit pas exposer le chemin/URL"
    finally:
        await engine.dispose()
