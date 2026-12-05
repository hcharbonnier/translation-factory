"""Engine asynchrone SQLAlchemy (psycopg en production, aiosqlite en tests)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from logging import INFO, getLogger
from typing import Any

from sqlalchemy import event, make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from factory.config import Settings, get_settings
from factory.db.orm import Base

log = getLogger(__name__)

# Pool sizing. Each parallel LLM phase unit opens its own DB session, so the
# translation fan-out peak is `arc_concurrency * (1 + llm_phase_concurrency)`
# (one window session plus its judge-pass sessions per arc). The pool must
# cover that peak; beyond the effective ceiling sessions queue on the pool and
# wait up to `pool_timeout` instead of failing with `QueuePool limit reached`.
#
# The historical defaults (phase 4, arc 2 -> peak 10) are preserved exactly:
# pool_size 10, max_overflow 20. When the peak grows, `pool_size` grows up to a
# backend cap and `max_overflow` absorbs the remainder up to its own cap. The
# caps are never exceeded silently: effective ceilings are 150 connections on
# SQLite (100 + 50) and 40 on PostgreSQL (20 + 20), and a phase concurrency
# above them queues on the pool rather than failing. SQLite (dev/pilote) is
# local and tolerates a larger pool; PostgreSQL stays modest because the
# server's `max_connections` is shared across clients.
#
# `llm_phase_concurrency = 0` means no phase limit, not unlimited DB
# connections: the pool is still finite and uses the full backend ceiling
# (150 on SQLite, 40 on PostgreSQL). Excess units wait up to `pool_timeout`
# (120 s / 60 s) and may then fail with the normal QueuePool timeout.
#
# The settings used here must be the **effective** ones (DB `app_settings`
# over `.env`, D-M23), not `get_settings()` alone: long-lived services resolve
# them first through `factory.db.bootstrap.resolve_effective_settings` (which
# prepares the schema with a short-lived bootstrap engine), then build their
# real engine from the result. The startup line below therefore reflects the
# administrative configuration. The bootstrap engine itself is created with
# `log_pool_config=False` so its temporary default pool is never logged. The
# pool is fixed at engine creation: a later increase of the DB phase setting
# changes concurrency but does not resize the pool until the process restarts.
_DEFAULT_POOL_SIZE = 10
_DEFAULT_MAX_OVERFLOW = 20
_DEFAULT_POOL_TIMEOUT = 30.0

_SQLITE_POOL_SIZE_CAP = 100
_SQLITE_MAX_OVERFLOW_CAP = 50
_SQLITE_POOL_TIMEOUT = 120.0

_POSTGRES_POOL_SIZE_CAP = 20
_POSTGRES_MAX_OVERFLOW_CAP = 20
_POSTGRES_POOL_TIMEOUT = 60.0


def _pool_dimensions(peak: int, pool_cap: int, overflow_cap: int) -> tuple[int, int]:
    """Split a desired session peak into (pool_size, max_overflow).

    `pool_size` is capped by the backend connection budget; `max_overflow`
    covers the remainder and never drops below the historical default, so the
    default configuration (10/20) is unchanged.
    """
    pool_size = min(peak, pool_cap)
    overflow = min(overflow_cap, max(_DEFAULT_MAX_OVERFLOW, peak - pool_size))
    return pool_size, overflow


# Effective configurations already logged in this process (startup visibility
# without repeating the line for every engine built by the CLI).
_logged_pool_configs: set[tuple[str, int, int, float]] = set()


def _log_pool_config(backend: str, pool_size: int, max_overflow: int, pool_timeout: float) -> None:
    if not log.isEnabledFor(INFO):
        # Do not mark a configuration as logged when no handler would show it:
        # a later call after `configure_logging` must still emit the line.
        return
    key = (backend, pool_size, max_overflow, pool_timeout)
    if key in _logged_pool_configs:
        return
    _logged_pool_configs.add(key)
    log.info(
        "DB pool: backend=%s pool_size=%d max_overflow=%d capacity=%d "
        "pool_timeout=%.0fs; sessions beyond capacity queue on the pool",
        backend,
        pool_size,
        max_overflow,
        pool_size + max_overflow,
        pool_timeout,
    )


def make_engine(
    settings: Settings | None = None,
    url: str | None = None,
    *,
    log_pool_config: bool = True,
) -> AsyncEngine:
    if url is None:
        settings = settings or get_settings()
        resolved_url = settings.db_url
    else:
        resolved_url = url
    backend = make_url(resolved_url).get_backend_name()
    is_sqlite = backend == "sqlite"
    if is_sqlite:
        pool_cap = _SQLITE_POOL_SIZE_CAP
        overflow_cap = _SQLITE_MAX_OVERFLOW_CAP
        pool_timeout = _SQLITE_POOL_TIMEOUT
    else:
        pool_cap = _POSTGRES_POOL_SIZE_CAP
        overflow_cap = _POSTGRES_MAX_OVERFLOW_CAP
        pool_timeout = _POSTGRES_POOL_TIMEOUT
    if settings is None:
        # Explicit URL without settings (tests, tooling): safe historical
        # defaults, independent of the process environment.
        pool_size = _DEFAULT_POOL_SIZE
        max_overflow = _DEFAULT_MAX_OVERFLOW
        pool_timeout = _DEFAULT_POOL_TIMEOUT
    else:
        phase = settings.llm_phase_concurrency
        if phase == 0:
            # No phase limit: use the full backend ceiling. The pool remains a
            # finite bound; excess units queue, then may time out.
            pool_size = pool_cap
            max_overflow = overflow_cap
        else:
            arc = max(1, settings.arc_concurrency)
            peak = arc * (1 + phase)
            pool_size, max_overflow = _pool_dimensions(peak, pool_cap, overflow_cap)
    if log_pool_config:
        _log_pool_config(backend, pool_size, max_overflow, pool_timeout)

    kwargs: dict[str, Any] = {
        "future": True,
        "pool_size": pool_size,
        "max_overflow": max_overflow,
        "pool_timeout": pool_timeout,
    }
    if is_sqlite:
        # SQLite (dev/pilote) serialises writes: a high lock timeout makes
        # concurrent writes (`llm_calls` during a fan-out, `jobs.progress`)
        # wait instead of raising `database is locked`.
        kwargs["connect_args"] = {"timeout": 30.0}
    engine = create_async_engine(resolved_url, **kwargs)
    if is_sqlite:
        # WAL : les lecteurs (statuts, progression) ne bloquent plus la fin
        # d'une transaction d'écriture ; le mode est persistant dans le fichier.
        @event.listens_for(engine.sync_engine, "connect")
        def _sqlite_pragmas(dbapi_connection: Any, _record: Any) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.close()

    return engine


def make_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


#: Colonnes ajoutées par les migrations Alembic, rejouées en dev SQLite
#: (`create_all` ne modifie pas les tables déjà présentes : une base dev en
#: retard casserait chaque requête, cf. incident `works.archived_at`).
#: Une migration qui ajoute une colonne doit être rejouée ici —
#: (table, colonne, DDL, correctifs de données) ; idempotent.
SQLITE_COLUMN_PATCHES: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    # `0011` : la colonne est antérieure au mécanisme de rejeu (créé après
    # l'incident `works.archived_at`) — une base dev SQLite créée avant
    # `0011` (ex. `pilot.db`, cf. bascule D-J11 : `translate` → JobManager
    # → « no such column: jobs.progress ») doit la rattraper comme les autres.
    ("jobs", "progress", "ALTER TABLE jobs ADD COLUMN progress JSON", ()),
    (
        "llm_models",
        "active",
        "ALTER TABLE llm_models ADD COLUMN active BOOLEAN NOT NULL DEFAULT 0",
        # Meme contrat que la migration `0018` : seules les saisies manuelles
        # etaient des choix explicites de l'admin.
        ("UPDATE llm_models SET active = 1 WHERE source = 'manual'",),
    ),
    (
        "works",
        "job_lock_seq",
        "ALTER TABLE works ADD COLUMN job_lock_seq INTEGER NOT NULL DEFAULT 0",
        (),
    ),
    (
        "runs",
        "coverage",
        "ALTER TABLE runs ADD COLUMN coverage JSON",
        (),
    ),
    (
        "term_decisions",
        "confidence",
        "ALTER TABLE term_decisions ADD COLUMN confidence REAL",
        (),
    ),
    (
        "qa_results",
        "score_version",
        "ALTER TABLE qa_results ADD COLUMN score_version VARCHAR(32)",
        (),
    ),
    (
        "qa_results",
        "threshold_set",
        "ALTER TABLE qa_results ADD COLUMN threshold_set VARCHAR(64)",
        (),
    ),
    # `0024` (J4) : empreinte de prompt sur les traductions — colonne ajoutée
    # sans rejeu déclaré, rattrapée ici (doctrine : toute colonne de migration
    # figure dans les correctifs SQLite).
    (
        "translations",
        "prompt_fingerprint",
        "ALTER TABLE translations ADD COLUMN prompt_fingerprint VARCHAR(64)",
        (),
    ),
    # `0025` (J5, pré-passe v2) : genre, homonymes, lien d'alias daté, faits
    # bornés (la table `person_markers` est créée par `create_all`).
    (
        "entities",
        "gender",
        "ALTER TABLE entities ADD COLUMN gender VARCHAR(16)",
        (),
    ),
    (
        "entities",
        "gender_from_chapter",
        "ALTER TABLE entities ADD COLUMN gender_from_chapter INTEGER",
        (),
    ),
    (
        "entities",
        "disambiguator",
        "ALTER TABLE entities ADD COLUMN disambiguator VARCHAR(128)",
        (),
    ),
    (
        "entities",
        "alias_of",
        "ALTER TABLE entities ADD COLUMN alias_of VARCHAR(40)",
        (),
    ),
    (
        "entities",
        "alias_of_from_chapter",
        "ALTER TABLE entities ADD COLUMN alias_of_from_chapter INTEGER",
        (),
    ),
    (
        "character_facts",
        "supersedes_ids",
        "ALTER TABLE character_facts ADD COLUMN supersedes_ids JSON",
        (),
    ),
    (
        "character_facts",
        "statut",
        "ALTER TABLE character_facts ADD COLUMN statut VARCHAR(64)",
        (),
    ),
    (
        "character_facts",
        "camp",
        "ALTER TABLE character_facts ADD COLUMN camp VARCHAR(128)",
        (),
    ),
    # `0026` (J6) : niveau d'appel dirigé (P9), rôle narratif du noyau (D-8).
    (
        "address_matrix",
        "niveau",
        "ALTER TABLE address_matrix ADD COLUMN niveau VARCHAR(16)",
        (),
    ),
    (
        "entities",
        "role",
        "ALTER TABLE entities ADD COLUMN role VARCHAR(16)",
        (),
    ),
    # `0027` (F-9, T11) : temperature par role LLM, nullable sans backfill.
    (
        "llm_roles",
        "temperature",
        "ALTER TABLE llm_roles ADD COLUMN temperature FLOAT",
        (),
    ),
    # `0030` : thinking / effort / budget portes par le role. Backfill unique
    # depuis le modele affecte (meme contrat que la migration), colonne par
    # colonne pour rester valable si le rejeu est partiel.
    (
        "llm_roles",
        "thinking",
        "ALTER TABLE llm_roles ADD COLUMN thinking BOOLEAN",
        (
            "UPDATE llm_roles SET thinking = ("
            " SELECT m.thinking FROM llm_models m"
            " WHERE m.backend_id = llm_roles.backend_id"
            " AND m.model_name = llm_roles.model"
            ") WHERE thinking IS NULL",
        ),
    ),
    (
        "llm_roles",
        "reasoning_effort",
        "ALTER TABLE llm_roles ADD COLUMN reasoning_effort VARCHAR(16)",
        (
            "UPDATE llm_roles SET reasoning_effort = ("
            " SELECT m.reasoning_effort FROM llm_models m"
            " WHERE m.backend_id = llm_roles.backend_id"
            " AND m.model_name = llm_roles.model"
            ") WHERE reasoning_effort IS NULL",
        ),
    ),
    (
        "llm_roles",
        "reasoning_budget",
        "ALTER TABLE llm_roles ADD COLUMN reasoning_budget INTEGER",
        (
            "UPDATE llm_roles SET reasoning_budget = ("
            " SELECT m.reasoning_budget FROM llm_models m"
            " WHERE m.backend_id = llm_roles.backend_id"
            " AND m.model_name = llm_roles.model"
            ") WHERE reasoning_budget IS NULL",
        ),
    ),
    # `0031` : payloads de debug opt-in sur le journal LLM. Nullables, aucun
    # backfill ; rejouees en dev SQLite comme les autres colonnes de migration.
    ("llm_calls", "request_payload", "ALTER TABLE llm_calls ADD COLUMN request_payload JSON", ()),
    ("llm_calls", "response_payload", "ALTER TABLE llm_calls ADD COLUMN response_payload TEXT", ()),
    ("llm_calls", "request_bytes", "ALTER TABLE llm_calls ADD COLUMN request_bytes INTEGER", ()),
    ("llm_calls", "response_bytes", "ALTER TABLE llm_calls ADD COLUMN response_bytes INTEGER", ()),
    ("llm_calls", "thinking", "ALTER TABLE llm_calls ADD COLUMN thinking JSON", ()),
    # `0032` : politique de traduction des noms propres, additive et nullable
    # (NULL = `auto` sur les trois categories : aucune oeuvre existante ne
    # change de comportement, aucun backfill).
    (
        "works",
        "translation_policy",
        "ALTER TABLE works ADD COLUMN translation_policy JSON",
        (),
    ),
    (
        "works",
        "translation_policy_origin",
        "ALTER TABLE works ADD COLUMN translation_policy_origin VARCHAR(64)",
        (),
    ),
    # `0033` : provenance des appels (unite de travail et passe de juge).
    # Nullables, aucun backfill ; rejouees en dev SQLite comme les autres.
    ("llm_calls", "job_id", "ALTER TABLE llm_calls ADD COLUMN job_id INTEGER", ()),
    ("llm_calls", "chapter_id", "ALTER TABLE llm_calls ADD COLUMN chapter_id VARCHAR(40)", ()),
    ("llm_calls", "window_id", "ALTER TABLE llm_calls ADD COLUMN window_id VARCHAR(64)", ()),
    ("llm_calls", "pass_index", "ALTER TABLE llm_calls ADD COLUMN pass_index INTEGER", ()),
    ("llm_calls", "judge_passes", "ALTER TABLE llm_calls ADD COLUMN judge_passes INTEGER", ()),
    ("llm_calls", "batch_index", "ALTER TABLE llm_calls ADD COLUMN batch_index INTEGER", ()),
    (
        "llm_calls",
        "hard_window_reason",
        "ALTER TABLE llm_calls ADD COLUMN hard_window_reason VARCHAR(64)",
        (),
    ),
    # `0034` : debit LLM par backend, nullable sans backfill (NULL herite du
    # reglage global `llm_rate_limit_per_second`) ; rejouee en dev SQLite.
    (
        "llm_backends",
        "rate_limit_per_second",
        "ALTER TABLE llm_backends ADD COLUMN rate_limit_per_second FLOAT",
        (),
    ),
    # `0035` : confirmation explicite de la politique de traduction, nullable
    # sans backfill (les oeuvres existantes restent non confirmees) ; rejouee
    # en dev SQLite comme les autres colonnes de migration.
    (
        "works",
        "translation_policy_confirmed_at",
        "ALTER TABLE works ADD COLUMN translation_policy_confirmed_at DATETIME",
        (),
    ),
)


#: Index ajoutes par les migrations Alembic, rejoues en dev SQLite (un
#: `create_all` sur une table existante ne cree pas ses index : une base dev
#: anterieure a la migration ne les recoit jamais). Une migration qui ajoute
#: un index doit etre rejouee ici - (index, DDL) ; idempotent.
SQLITE_INDEX_PATCHES: tuple[tuple[str, str], ...] = (
    # `0029` (historique d'audit) : filtre par oeuvre + tri `round DESC, id`.
    (
        "ix_audit_findings_work_round",
        "CREATE INDEX ix_audit_findings_work_round "
        "ON audit_findings (work_id, round, id)",
    ),
)


async def ensure_schema(engine: AsyncEngine) -> None:
    """Crée le schéma s'il est absent (convenance dev SQLite).

    En production (PostgreSQL), le schéma est géré par Alembic (`alembic upgrade head`).
    """
    if engine.url.get_backend_name() != "sqlite":
        return
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        for table, column, ddl, fixes in SQLITE_COLUMN_PATCHES:
            result = await conn.exec_driver_sql(f'PRAGMA table_info("{table}")')
            existing = {row["name"] for row in result.mappings()}
            if column in existing:
                continue
            await conn.exec_driver_sql(ddl)
            for fix in fixes:
                await conn.exec_driver_sql(fix)
        for index, ddl in SQLITE_INDEX_PATCHES:
            exists = (
                await conn.exec_driver_sql(
                    "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?",
                    (index,),
                )
            ).first()
            if exists is not None:
                continue
            await conn.exec_driver_sql(ddl)


@asynccontextmanager
async def session_scope(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    async with session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
