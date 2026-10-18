"""Webui : application FastAPI (D-W1/D-W2) — authentification, rôles, audit."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

from fastapi import FastAPI, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.staticfiles import StaticFiles

from factory.db.orm import User as UserRow
from factory.orchestration.manager import JobManager
from factory.web import audit
from factory.web.routers import auth as auth_router
from factory.web.routers import bible as bible_router
from factory.web.routers import llm as llm_router
from factory.web.routers import pipeline as pipeline_router
from factory.web.routers import review as review_router
from factory.web.routers import users as users_router
from factory.web.security import hash_password

SEED_USERNAME = "admin"
SEED_PASSWORD = "admin"

# Corps de requête API : au-delà, refus 413 (§7 — validation des entrées côté
# application ; le reverse proxy reste le second rideau).
MAX_API_BODY_BYTES = 64 * 1024

# CSP pour la SPA (assets même origine uniquement) ; `style-src 'unsafe-inline'`
# couvre les attributs `style` de React/Tailwind.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; "
    "base-uri 'self'; form-action 'self'"
)


async def seed_admin(session_factory: async_sessionmaker[AsyncSession], password: str) -> None:
    """Seed au premier démarrage : `admin`/`admin` (mot de passe à changer)."""
    async with session_factory() as session:
        count = (await session.execute(select(func.count(UserRow.id)))).scalar_one()
        if count:
            return
        session.add(
            UserRow(
                username=SEED_USERNAME,
                password_hash=hash_password(password),
                role="admin",
                is_active=True,
                must_change_password=True,
            )
        )
        audit.record(
            session,
            action="user.seed",
            user_id=None,
            entity_type="user",
            entity_id=SEED_USERNAME,
        )
        await session.commit()


def create_app(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    cookie_secure: bool = True,
    session_ttl_hours: int = 168,
    seed: bool = True,
    seed_password: str = SEED_PASSWORD,
    static_dir: Path | None = None,
    orchestrator: JobManager | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if app.state.seed:
            await seed_admin(app.state.session_factory, app.state.seed_password)
        recovered = await app.state.orchestrator.recover()
        if recovered:
            app.state.logger_jobs_recovered = recovered
        yield

    app = FastAPI(title="translation-factory", lifespan=lifespan)
    app.state.session_factory = session_factory
    app.state.cookie_secure = cookie_secure
    app.state.session_ttl = timedelta(hours=session_ttl_hours)
    app.state.seed = seed
    app.state.seed_password = seed_password
    app.state.orchestrator = orchestrator or JobManager(session_factory)

    @app.middleware("http")
    async def security_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if (
            request.url.path.startswith("/api/")
            and request.method in ("POST", "PUT", "PATCH")
        ):
            content_length = request.headers.get("content-length")
            if content_length is None or not content_length.isdigit():
                return Response(
                    content='{"detail":"content-length requis"}',
                    status_code=status.HTTP_411_LENGTH_REQUIRED,
                    media_type="application/json",
                )
            if int(content_length) > MAX_API_BODY_BYTES:
                return Response(
                    content='{"detail":"corps de requête trop volumineux"}',
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    media_type="application/json",
                )
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(auth_router.router)
    app.include_router(users_router.router)
    app.include_router(pipeline_router.router)
    app.include_router(bible_router.router)
    app.include_router(review_router.router)
    app.include_router(llm_router.router)

    if static_dir is not None and static_dir.is_dir():
        app.mount("/", StaticFiles(directory=static_dir, html=True), name="webui")
    return app
