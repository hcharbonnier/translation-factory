"""Webui : compteurs temps reel du bandeau (`GET /api/live`).

Lecture seule, reservee aux comptes `reader`+. Deux sources :

- **Requetes LLM en vol** : registre process-local `factory.llm.inflight`. Le
  processus web ne voit que les appels qu'il emet lui-meme ; les appels d'un
  worker Temporal (autre processus) ne sont pas visibles - aucune agregation
  inter-processus n'est inventee ici.
- **Jobs actifs** : table `jobs`, statuts actifs du gestionnaire
  (`ACTIVE_STATUSES`), jointure sur `works` pour le titre. Liste plafonnee a 50,
  les plus recents d'abord ; `count` reste le total.

Aucun secret, aucun prompt : uniquement les metadonnees de suivi.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import Job, Work
from factory.llm import inflight
from factory.orchestration.manager import ACTIVE_STATUSES
from factory.web.deps import AuthContext, get_session, require_role
from factory.web.schemas import (
    LiveJobOut,
    LiveJobsOut,
    LiveLlmCallOut,
    LiveLlmOut,
    LiveOut,
    Role,
)

router = APIRouter(prefix="/api", tags=["live"])

Viewer = Annotated[AuthContext, Depends(require_role(Role.READER))]
DbSession = Annotated[AsyncSession, Depends(get_session)]

#: Borne des listes de detail : les compteurs restent les totaux.
LIVE_LIMIT = 50


@router.get("/live", response_model=LiveOut)
async def get_live(auth: Viewer, session: DbSession) -> LiveOut:
    del auth

    calls = inflight.snapshot()
    llm = LiveLlmOut(
        count=len(calls),
        calls=[LiveLlmCallOut(**call) for call in calls[:LIVE_LIMIT]],
    )

    total_jobs = (
        await session.execute(
            select(func.count(Job.id)).where(Job.status.in_(ACTIVE_STATUSES))
        )
    ).scalar_one()
    rows = (
        (
            await session.execute(
                select(Job, Work.title)
                .join(Work, Work.id == Job.work_id)
                .where(Job.status.in_(ACTIVE_STATUSES))
                .order_by(Job.id.desc())
                .limit(LIVE_LIMIT)
            )
        )
        .all()
    )
    # Commit explicite meme en lecture : evite un rollback implicite qui
    # destructurerait les ecritures d'une autre session (SQLite StaticPool).
    await session.commit()

    jobs = LiveJobsOut(
        count=total_jobs,
        jobs=[
            LiveJobOut(
                id=job.id,
                work_id=job.work_id,
                work_title=title,
                stage=job.stage,
                status=job.status,
                started_at=job.started_at,
                progress=job.progress,
            )
            for job, title in rows
        ],
    )

    return LiveOut(llm=llm, jobs=jobs)
