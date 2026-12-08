"""Gestionnaire de jobs (D-W3) : lancement, pause, reprise, arrêt, relance.

- Pause coopérative (exécuteur local) : le drapeau persisté sur la ligne `jobs`
  est consulté entre deux unités de travail — jamais en plein milieu d'une unité ;
- Reprise : l'étape reprend à l'unité suivante non finalisée, les clés
  d'idempotence des pipelines garantissant zéro doublon ;
- Relance : nouvelle ligne `jobs` (append-only, invariant 9) sur la même étape ;
- Traduction durable : signaux du BookWorkflow via `TemporalBridge`.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import and_, func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.config import Settings, get_settings
from factory.db.orm import Chapter, Job, Segment, Translation, Work, utcnow
from factory.llm.affinity import Limiter, ModelAffinityGate
from factory.llm.client import LlmGateway
from factory.llm.config_store import effective_models, effective_settings
from factory.llm.factory import build_gateway
from factory.llm.model_switches import collect_model_switches
from factory.llm.rate_limit import RateLimitRegistry
from factory.orchestration import guards
from factory.orchestration.errors import JobCanceled
from factory.orchestration.events import EventBus
from factory.orchestration.progress import counter, progress_event
from factory.orchestration.stages import (
    REGISTRY,
    GatewayFactory,
    StageContext,
    StageRunner,
    pipeline_plan,
    pipeline_stage_skip_reason,
)
from factory.orchestration.temporal import TemporalBridge

ACTIVE_STATUSES = ("pending", "running", "paused", "stopping")
FINAL_STATUSES = ("done", "failed", "canceled")
STAGES = tuple(REGISTRY.keys())

logger = logging.getLogger(__name__)

# Dépendances entre étapes (BF-05) : fermeture symétrique des **incompatibilités**.
# Tout ce qui n'est pas déclaré compatible est incompatible — deux exécutions
# concurrentes sur une même œuvre sont donc refusées par défaut (doubles
# exécutions, bible en cours de modification pendant une traduction, export d'un
# état partiellement traduit). Depuis G-1, `audit` n'est plus une lecture seule
# (sa boucle fermée invalide et re-traduit des segments) : il est verrouillé
# comme les autres étapes de production. Une étape inconnue est traitée comme
# incompatible avec tout.
#
# Matrice **dérivée d'un seul ensemble** : pas de copie littérale par étape —
# une édition partielle des copies créerait un verrou asymétrique (une direction
# acceptée, l'inverse refusé). Une future paire réellement sûre se déclare comme
# exception littérale, **dans les deux sens** (le verrou est lu depuis l'entrée
# de l'étape lancée seulement).
_ALL_STAGES: frozenset[str] = frozenset(STAGES)
STAGE_CONFLICTS: dict[str, frozenset[str]] = {stage: _ALL_STAGES for stage in STAGES}

# Arrêt **demandé** d'un job exécuté par un autre processus : le drapeau est
# persisté, l'exécutant s'y soumet à son prochain point de contrôle. L'état
# reste actif (le verrou est conservé) jusqu'à cette prise d'effet — sinon un
# lancement suivant s'exécuterait en parallèle de l'ancien processus. Un second
# `stop(force=True)` ferme la ligne (processus exécutant mort).
STOPPING_STATUS = "stopping"

# Origine d'un job exécuté **hors** de ce processus (la CLI). Un job lancé par la
# CLI vit dans le processus CLI et peut être en cours : `recover()` ne le réclame
# pas — le marquer en échec ferait croire à un arrêt et rouvrirait le verrou
# « étape déjà en cours » (double exécution). Un job CLI mort reste visible et
# **arrêtable** depuis la webui (`/jobs/{id}/stop`, drapeau persisté pris en
# compte au prochain checkpoint du processus CLI).
CLI_TRIGGERED_BY = "cli"

# Coordinateur de séquence : la ligne `pipeline` reste un job ordinaire visible,
# mais elle n'exécute plus les étapes en processus — elle les crée une à une
# comme des jobs ordinaires (mêmes lignes `jobs`, même progression, même SSE).
# Le marqueur dans `jobs.params` distingue un coordinateur d'un ancien job
# `pipeline` (avant la séquence) sans nouvelle colonne ni migration.
SEQUENCE_STAGE = "pipeline"
SEQUENCE_MARKER = "__sequence__"


class JobError(Exception):
    pass


class UnknownStage(JobError):
    pass


class InvalidJobState(JobError):
    pass


def _is_workflow_cancelled(exc: BaseException) -> bool:
    """Le workflow Temporal a été annulé (arrêt opérateur) — pas une erreur.

    `temporalio.exceptions.CancelledError` est levée par `WorkflowHandle.result()`
    quand le workflow a été annulé ; l'import est local pour ne pas charger le
    SDK Temporal dans les chemins qui ne l'utilisent pas.
    """
    from temporalio.exceptions import CancelledError as TemporalCancelledError

    return isinstance(exc, TemporalCancelledError)


# `JobCanceled` est importée depuis `factory.orchestration.errors` (re-exportée
# ici pour compatibilité) : les pipelines de phases la reconnaissent sans cycle
# d'imports — une annulation n'est jamais un échec de chapitre.


class JobManager:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        settings: Settings | None = None,
        runners: dict[str, StageRunner] | None = None,
        temporal: TemporalBridge | None = None,
        bus: EventBus | None = None,
        gateway_factory: GatewayFactory | None = None,
        poll_interval: float = 0.25,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings or get_settings()
        self._runners = dict(REGISTRY if runners is None else runners)
        self._temporal = temporal
        self._bus = bus if bus is not None else EventBus()
        self._poll_interval = poll_interval
        self._tasks: dict[int, asyncio.Task[None]] = {}
        self._gateway_factory: GatewayFactory | None = gateway_factory
        # Plafond LLM **partagé** par toutes les passerelles du processus
        # (`llm_max_concurrency` des réglages **effectifs** — base avant `.env`,
        # 0 = illimité) : un sémaphore dérivé par passerelle laisserait chaque
        # job doubler le plafond (parité avec le `llm_limiter` partagé du worker
        # Temporal). Dérivé à la première construction de passerelle puis
        # épinglé pour le processus — la valeur admin est prise en compte, elle
        # ne crée pas un plafond par passerelle. Porte d'affinité (O2) : même
        # plafond, les requêtes d'un même modèle se suivent.
        self._llm_limiter: Limiter | None = None
        self._llm_limiter_ready = False
        # Debit d'emissions LLM (appels/s, par backend) : un seul registre pour
        # toutes les passerelles du processus, comme `_llm_limiter`. Portee
        # **processus-local** (aucun limiteur distribue) ; le worker Temporal a
        # son propre registre, partage entre ses activites.
        self._rate_limiters = RateLimitRegistry()
        # Enfant courant d'une séquence (coordinateur id → job id) : borne le
        # proxy pause/arrêt et évite d'attendre un job qui n'est pas le sien.
        self._sequence_children: dict[int, int] = {}

    @staticmethod
    def _is_sequence_job(job: Job) -> bool:
        """Coordinateur de séquence (`pipeline` créé par `start_sequence`)."""
        return job.stage == SEQUENCE_STAGE and bool(
            (job.params or {}).get(SEQUENCE_MARKER)
        )

    @property
    def bus(self) -> EventBus:
        return self._bus

    @property
    def llm_limiter(self) -> Limiter | None:
        """Borne partagée du plafond LLM (None = illimité, ou pas encore dérivée)."""
        return self._llm_limiter

    @property
    def rate_limiters(self) -> RateLimitRegistry:
        """Registre de débit partagé par les passerelles du processus."""
        return self._rate_limiters

    @property
    def settings(self) -> Settings:
        return self._settings

    @property
    def temporal(self) -> TemporalBridge | None:
        """Pont Temporal configuré (None = exécution locale) — santé système."""
        return self._temporal

    # ------------------------------------------------------------------ état

    async def get(self, job_id: int) -> Job:
        async with self._session_factory() as session:
            job = await session.get(Job, job_id)
            # Commit explicite même en lecture : une fermeture sans commit ferait
            # un rollback implicite — destructeur quand les sessions partagent une
            # connexion (SQLite StaticPool des tests) et qu'une autre requête a des
            # écritures en cours.
            await session.commit()
        if job is None:
            raise JobError(f"job introuvable : {job_id}")
        return job

    async def list_jobs(self, work_id: str) -> list[Job]:
        async with self._session_factory() as session:
            rows = (
                (await session.execute(select(Job).where(Job.work_id == work_id).order_by(Job.id)))
                .scalars()
                .all()
            )
            await session.commit()
        return list(rows)

    async def latest_by_stage(self, work_id: str) -> dict[str, Job]:
        return {job.stage: job for job in await self.list_jobs(work_id)}

    # ------------------------------------------------------------- cycle de vie

    def _lock_conflicts(
        self, stage: str, active: list[Job], *, ignore_job_id: int | None = None
    ) -> list[Job]:
        """Jobs actifs qui verrouillent le lancement de `stage` (BF-05).

        Matrice de dépendances `STAGE_CONFLICTS` : une étape incompatible avec
        `stage` (ou inconnue) la verrouille. Depuis G-1, `audit` n'est plus une
        lecture seule : il écrit des traductions (boucle fermée), donc il est
        verrouillé comme `translate`.

        `ignore_job_id` est **exactement** le coordinateur de séquence qui crée
        son propre enfant : ce seul job est ignoré, jamais une étape ni un autre
        job. Un lancement manuel n'ignore rien et reste donc refusé pendant une
        séquence ; un second coordinateur reste refusé (conflit `pipeline`).
        """
        conflicts: list[Job] = []
        for job in active:
            if ignore_job_id is not None and job.id == ignore_job_id:
                continue
            incompatible = STAGE_CONFLICTS.get(stage)
            if incompatible is None or job.stage not in STAGE_CONFLICTS:
                # Étape inconnue de part ou d'autre : par défaut, conflit.
                conflicts.append(job)
            elif job.stage in incompatible:
                conflicts.append(job)
        return conflicts

    async def lock_conflicts_for(self, work_id: str, stage: str) -> list[Job]:
        """Tous les jobs actifs qui verrouillent le lancement de `stage`.

        Source de vérité unique du verrou : l'interface prépare ses dialogues
        ici (et non par des listes dupliquées côté client).
        """
        if stage not in self._runners:
            raise UnknownStage(f"étape inconnue : {stage}")
        active = [job for job in await self.list_jobs(work_id) if job.status in ACTIVE_STATUSES]
        return self._lock_conflicts(stage, active)

    def is_hard_stoppable(self, job_id: int) -> bool:
        """Un job de ce processus est arrêté en dur ; un job externe, coopératif."""
        return job_id in self._tasks

    def _raise_locked(self, stage: str, conflicts: list[Job]) -> None:
        for job in conflicts:
            if job.stage == stage:
                raise InvalidJobState(f"étape `{stage}` déjà en cours (job {job.id})")
        job = conflicts[0]
        raise InvalidJobState(
            f"étape `{job.stage}` déjà en cours (job {job.id}) : "
            f"elle est incompatible avec `{stage}` sur cette œuvre — attendre sa fin "
            "ou l'arrêter"
        )

    async def ensure_launch_allowed(
        self,
        session: AsyncSession,
        work_id: str,
        stage: str,
        *,
        ignore_job_id: int | None = None,
    ) -> None:
        """Garde d'exécution centralisée (BF-06) : archivage, budget, jobs actifs.

        Appliquée par `start()` **et** par tout point d'entrée qui écrit des
        traductions hors d'un job (relecture, exports directs) : les mêmes
        règles quel que soit le bouton utilisé dans l'UI. `ignore_job_id` sert
        uniquement au coordinateur de séquence pour laisser passer son enfant.
        """
        work_row = await session.get(Work, work_id)
        if work_row is None:
            raise JobError(f"œuvre introuvable : {work_id}")
        if work_row.archived_at is not None:
            raise InvalidJobState(
                f"œuvre archivée : aucune étape sur `{work_id}` (ré-importer pour relancer)"
            )
        if stage in guards.LLM_STAGES:
            budget_state, _ = await guards.operator_state(session)
            if budget_state != "running":
                raise InvalidJobState(
                    f"budget en état `{budget_state}` : reprendre le budget avant de lancer"
                )
        active_rows = (
            (
                await session.execute(
                    select(Job).where(
                        Job.work_id == work_id, Job.status.in_(ACTIVE_STATUSES)
                    )
                )
            )
            .scalars()
            .all()
        )
        conflicts = self._lock_conflicts(stage, list(active_rows), ignore_job_id=ignore_job_id)
        if conflicts:
            self._raise_locked(stage, conflicts)

    async def _create_job_locked(
        self,
        work_id: str,
        stage: str,
        params: dict[str, Any] | None,
        triggered_by: str | None,
        *,
        parent_job_id: int | None = None,
    ) -> int:
        """Crée le job dans la section critique atomique (BF-05).

        Le verrou de ligne sur `works` (`job_lock_seq` incrémenté) est pris
        **avant** toute lecture des jobs actifs, dans la même transaction que
        l'insertion : deux processus qui créent un job pour la même œuvre sont
        sérialisés par la base, le second voit le job du premier et se voit
        refuser le sien — jamais deux exécutions concurrentes, même entre
        managers ou processus distincts partageant la base.

        `parent_job_id` (séquence) est le **seul** job ignoré dans le contrôle
        des conflits : son propre coordinateur. Tout autre job actif — et tout
        lancement manuel — conserve les règles normales.
        """
        async with self._session_factory() as session:
            locked = cast(
                "CursorResult[Any]",
                await session.execute(
                    update(Work)
                    .where(Work.id == work_id)
                    .values(job_lock_seq=Work.job_lock_seq + 1)
                ),
            )
            if locked.rowcount:
                work_row = await session.get(Work, work_id)
                if work_row is not None and work_row.archived_at is not None:
                    raise InvalidJobState(
                        f"œuvre archivée : aucune étape sur `{work_id}` "
                        "(ré-importer pour relancer)"
                    )
                if stage in guards.LLM_STAGES:
                    budget_state, _ = await guards.operator_state(session)
                    if budget_state != "running":
                        raise InvalidJobState(
                            f"budget en état `{budget_state}` : "
                            "reprendre le budget avant de lancer"
                        )
            # Œuvre absente : rien à verrouiller — le job est quand même créé
            # pour que l'échec soit tracé par le job lui-même (comportement CLI).
            # Les conflits, eux, restent contrôlés avant insertion (BF-05).
            active = (
                (await session.execute(
                    select(Job).where(Job.work_id == work_id, Job.status.in_(ACTIVE_STATUSES))
                ))
                .scalars()
                .all()
            )
            # L'id parent est **interne** : il doit désigner le coordinateur de
            # séquence de cette œuvre. Un appelant ne peut pas s'en servir pour
            # contourner un conflit avec un autre job.
            if parent_job_id is not None:
                parent = await session.get(Job, parent_job_id)
                if (
                    parent is None
                    or parent.work_id != work_id
                    or parent.stage != SEQUENCE_STAGE
                    or not self._is_sequence_job(parent)
                ):
                    raise InvalidJobState(
                        "parent_job_id doit désigner le coordinateur de séquence "
                        f"de l'œuvre `{work_id}`"
                    )
            conflicts = self._lock_conflicts(stage, list(active), ignore_job_id=parent_job_id)
            if conflicts:
                self._raise_locked(stage, conflicts)
            job = Job(
                work_id=work_id,
                stage=stage,
                status="pending",
                params=dict(params or {}),
                triggered_by=triggered_by,
            )
            session.add(job)
            await session.commit()
            await session.refresh(job)
            return job.id

    async def _stop_active_conflicts(
        self,
        work_id: str,
        stage: str,
        stop_job_ids: list[int] | None,
    ) -> None:
        """Arrête les jobs conflictuels **confirmés** avant un lancement (BF-05).

        La prise de contrôle se joue hors verrou (elle arrête des jobs —
        plusieurs transactions) ; la création recontrôle ensuite les conflits
        dans sa propre section critique.
        """
        active = [job for job in await self.list_jobs(work_id) if job.status in ACTIVE_STATUSES]
        conflicts = self._lock_conflicts(stage, active)
        if not conflicts:
            return
        confirmed = set(stop_job_ids or ())
        if not confirmed:
            raise InvalidJobState(
                "stop_job_ids requis avec stop_active : confirmez les jobs à arrêter"
            )
        unconfirmed = [job for job in conflicts if job.id not in confirmed]
        if unconfirmed:
            listed = ", ".join(f"{job.id} ({job.stage})" for job in unconfirmed)
            raise InvalidJobState(
                f"job(s) conflictuel(s) non confirmé(s) : {listed} — "
                "revalidez l'arrêt et le lancement"
            )
        for job in conflicts:
            if not self.is_hard_stoppable(job.id):
                raise InvalidJobState(
                    f"job {job.id} ({job.stage}) exécuté par un autre processus : "
                    "son arrêt est coopératif — arrêtez-le et attendez son "
                    "point de contrôle avant de relancer"
                )
        for job in conflicts:
            try:
                await self.stop(job.id)
            except InvalidJobState:
                # Terminé entre l'instantané et son arrêt : rien à arrêter.
                # On continue — jamais d'arrêt partiel suivi d'un échec.
                continue

    async def start(
        self,
        work_id: str,
        stage: str,
        *,
        params: dict[str, Any] | None = None,
        triggered_by: str | None = None,
        stop_active: bool = False,
        stop_job_ids: list[int] | None = None,
        parent_job_id: int | None = None,
    ) -> Job:
        """Lance une étape ; `stop_active` arrête d'abord les jobs conflictuels.

        Le stage `pipeline` est **le coordinateur de séquence** : il route vers
        `start_sequence` (aucune exécution en processus, l'API et la CLI
        partagent le même comportement). Les étapes ordinaires restent des jobs
        ordinaires.

        `stop_active` (opt-in, confirmé par l'interface) : les jobs actifs qui
        verrouillent le lancement sont **arrêtés** (arrêt dur, comme `stop()`) et
        l'étape démarre ensuite — le travail déjà fait et payé est conservé et
        repris (idempotence, invariant 6), seul l'appel LLM en vol est perdu.

        L'arrêt n'est autorisé que sur les jobs **confirmés** (`stop_job_ids`,
        l'ensemble exact des conflits vus par l'opérateur) : un job conflictuel
        apparu entre-temps n'est jamais arrêté sans confirmation — refus explicite
        **avant** tout arrêt, rien n'est arrêté ni lancé. Un job exécuté par un
        autre processus (la CLI) ne peut pas être arrêté en dur : son arrêt est
        coopératif (prochain point de contrôle) et il garde le verrou — même
        refus sans effet de bord.

        `parent_job_id` est réservé au coordinateur de séquence qui crée son
        propre enfant : ce seul job est ignoré dans le contrôle des conflits.
        Un lancement manuel n'ignore rien.

        La création du job passe par `_create_job_locked` : contrôle des gardes
        (archivage, budget) et des conflits **dans la même transaction** que
        l'insertion (BF-05/BF-06).
        """
        if stage == SEQUENCE_STAGE:
            return await self.start_sequence(
                work_id,
                params=params,
                triggered_by=triggered_by,
                stop_active=stop_active,
                stop_job_ids=stop_job_ids,
            )
        if stage not in self._runners:
            raise UnknownStage(f"étape inconnue : {stage}")
        if stop_active:
            await self._stop_active_conflicts(work_id, stage, stop_job_ids)
        job_id = await self._create_job_locked(
            work_id, stage, params, triggered_by, parent_job_id=parent_job_id
        )
        job = await self.get(job_id)
        self._launch(job)
        await self._emit(work_id, {"kind": "job.created", "job_id": job_id, "stage": stage})
        return await self.get(job_id)

    async def start_sequence(
        self,
        work_id: str,
        *,
        params: dict[str, Any] | None = None,
        triggered_by: str | None = None,
        stop_active: bool = False,
        stop_job_ids: list[int] | None = None,
    ) -> Job:
        """Lance le pipeline comme une **séquence de jobs ordinaires**.

        Le coordinateur (`jobs.stage = 'pipeline'`, marqueur de séquence) est
        créé atomiquement : au plus une séquence active par œuvre (le conflit
        `pipeline` s'applique). Il crée ensuite, **une étape à la fois**, un job
        ordinaire via `start(..., parent_job_id=coordinateur)` avec les
        paramètres imbriqués de cette étape. Chaque enfant est visible et
        progresse comme un lancement manuel ; la séquence attend son état final
        (`done`/`failed`/`canceled`) avant l'étape suivante. Elle ne lance
        jamais deux étapes en parallèle.

        Les sauts sont **identiques** à l'ancien `run_pipeline_stage` : plan
        recalculé depuis la base et `pipeline_stage_skip_reason` évalué juste
        avant chaque étape. Un échec/arrêt d'un enfant arrête la séquence et
        marque le coordinateur `failed`/`canceled` avec l'étape fautive.

        `translate` est un job ordinaire : `temporal` y est **accepté** (le
        coordinateur attend simplement sa ligne `jobs` finale), au lieu du
        refus de l'ancien enchaînement en processus.
        """
        if stop_active:
            await self._stop_active_conflicts(work_id, SEQUENCE_STAGE, stop_job_ids)
        coordinator_params = dict(params or {})
        coordinator_params[SEQUENCE_MARKER] = True
        job_id = await self._create_job_locked(
            work_id, SEQUENCE_STAGE, coordinator_params, triggered_by
        )
        task = asyncio.create_task(self._run_sequence(job_id))
        self._tasks[job_id] = task
        await self._emit(
            work_id, {"kind": "job.created", "job_id": job_id, "stage": SEQUENCE_STAGE}
        )
        return await self.get(job_id)

    async def pause(self, job_id: int) -> Job:
        job = await self.get(job_id)
        if self._is_sequence_job(job):
            # Le coordinateur ne travaille pas : la pause est portée par l'état
            # du coordinateur (aucune étape suivante ne démarre) et relayée à
            # l'enfant courant, qui s'arrête à son prochain point de contrôle.
            await self._transition_status(job_id, "paused", expected=("running",))
            child_id = await self._sequence_current_child(job_id)
            if child_id is not None:
                await self._pause_sequence_child(child_id)
                # Une reprise concurrente peut avoir remis le coordinateur
                # `running` entre-temps : ne laisse pas l'enfant en pause
                # derrière un coordinateur actif.
                if (await self.get(job_id)).status == "running":
                    with contextlib.suppress(InvalidJobState):
                        await self.resume(child_id)
            await self._emit(
                job.work_id, {"kind": "job.paused", "job_id": job_id, "stage": job.stage}
            )
            return await self.get(job_id)
        # Transition conditionnelle : si `done` a été commité entre la lecture et
        # cette requête, la pause échoue au lieu de réouvrir un job terminé. Dans
        # l'autre sens, `_finish_done` ne peut plus écraser ce `paused` (BF-07).
        # `pending` est accepté : une pause demandée avant le démarrage de
        # l'exécuteur empêche ce démarrage (voir `_mark_running`).
        job = await self._transition_status(job_id, "paused", expected=("pending", "running"))
        if (
            self._uses_temporal(job.stage, job.params)
            and self._temporal is not None
            and job.workflow_id is not None
        ):
            await self._temporal.pause(self._workflow_id(job))
        # Sinon le workflow n'a jamais été lancé : la pause bloque son départ.
        await self._emit(job.work_id, {"kind": "job.paused", "job_id": job_id, "stage": job.stage})
        return await self.get(job_id)

    async def resume(self, job_id: int) -> Job:
        job = await self.get(job_id)
        if self._is_sequence_job(job):
            # Une séquence en pause garde sa tâche vivante (elle attend entre
            # deux étapes ou sur l'enfant courant) : la reprise relance d'abord
            # l'enfant, puis le coordinateur poursuit.
            if job_id not in self._tasks:
                raise InvalidJobState(
                    "séquence interrompue (aucune tâche active) : relancer le pipeline"
                )
            await self._transition_status(job_id, "running", expected=("paused",))
            child_id = await self._sequence_current_child(job_id)
            if child_id is not None:
                with contextlib.suppress(InvalidJobState):
                    await self.resume(child_id)
                # Une pause concurrente peut avoir remis le coordinateur
                # `paused` : l'enfant doit suivre, pas courir seul.
                if (await self.get(job_id)).status == "paused":
                    await self._pause_sequence_child(child_id)
            await self._emit(
                job.work_id, {"kind": "job.resumed", "job_id": job_id, "stage": job.stage}
            )
            return await self.get(job_id)
        # Un seul repreneur peut franchir `paused → running` : deux requêtes
        # concurrentes ne doivent jamais lancer deux tâches locales.
        job = await self._transition_status(job_id, "running", expected=("paused",))
        if self._uses_temporal(job.stage, job.params) and self._temporal is not None:
            stashed = await self._clear_completed_result(job_id)
            if stashed is not None:
                # Workflow terminé pendant la pause : poser `done` sans le
                # relancer (un `start` sur le même workflow échouerait).
                finished = await self._finish_done(job_id, stashed)
                if finished is None:
                    # Une pause/annulation concurrente a gagné : remettre le
                    # bilan pour la prochaine reprise.
                    await self._stash_completed_result(job_id, stashed)
                    return await self.get(job_id)
                await self._emit(
                    job.work_id,
                    {
                        "kind": "job.done",
                        "job_id": job_id,
                        "stage": job.stage,
                        "result": stashed,
                    },
                )
                return await self.get(job_id)
            if job.workflow_id is None:
                # Workflow jamais lancé (pause avant `start`) : relancer la
                # veille s'il n'en reste aucune. Une veille encore vivante
                # observera l'état `running` par son propre retry.
                if job_id not in self._tasks:
                    task = asyncio.create_task(self._run_temporal(job_id))
                    self._tasks[job_id] = task
            elif job_id in self._tasks:
                await self._temporal.resume(self._workflow_id(job))
            else:
                # Workflow lancé mais veille absente : attendre son résultat
                # sans relancer un workflow déjà démarré.
                task = asyncio.create_task(
                    self._run_temporal(job_id, start_workflow=False)
                )
                self._tasks[job_id] = task
        elif job_id not in self._tasks:
            # L'étape s'est terminée pendant la pause (fin de la dernière unité,
            # BF-07) : la reprise relance l'étape — idempotente, elle ne refait
            # aucune unité déjà finalisée et pose `done`.
            self._launch_local(job_id)
        await self._emit(job.work_id, {"kind": "job.resumed", "job_id": job_id, "stage": job.stage})
        return await self.get(job_id)

    async def stop(self, job_id: int, *, force: bool = False) -> Job:
        """Arrêt **dur** d'une étape : le travail en cours est interrompu.

        La pause est coopérative (aucune unité de travail n'est coupée en plein
        milieu) ; l'arrêt, lui, doit couper le travail : les requêtes LLM en vol
        sont abandonnées et aucune nouvelle n'est lancée.

        - exécuteur local : la tâche d'exécution est annulée (`asyncio`) — la
          coroutine de l'étape, ses unités parallèles et leurs requêtes HTTP en
          vol sont interrompues ;
        - mode durable : le workflow Temporal est annulé — Temporal annule les
          activités en cours, donc leurs requêtes LLM ;
        - job lancé par un autre processus : **arrêt demandé** (`stopping`) —
          l'exécutant s'y soumet à son prochain point de contrôle et pose
          l'état final. Le verrou est conservé jusqu'à cette prise d'effet :
          un lancement suivant s'exécute sinon en parallèle de l'ancien
          processus (écritures concurrentes). Un second arrêt avec `force`
          ferme la ligne immédiatement (processus exécutant mort).

        Le travail déjà validé (chapitres finalisés) est conservé : la reprise
        repart de la première unité non finalisée (idempotence, invariant 6).
        """
        job = await self.get(job_id)
        if self._is_sequence_job(job):
            return await self._stop_sequence(job, force=force)
        if job.status == STOPPING_STATUS:
            if not force:
                raise InvalidJobState(
                    f"arrêt déjà demandé (job {job_id}) : effectif à son prochain "
                    "point de contrôle — `force` pour fermer la ligne sans attendre"
                )
            await self._update(job_id, status="canceled", finished=True)
            await self._emit(job.work_id, {"kind": "job.stopped", "job_id": job_id, "stage": job.stage})
            return await self.get(job_id)
        if job.status not in ACTIVE_STATUSES:
            raise InvalidJobState(f"job {job_id} déjà terminé ({job.status})")
        if self._uses_temporal(job.stage, job.params) and self._temporal is not None:
            await self._update(job_id, status="canceled")
            # Annuler aussi la tâche de veille locale : elle empêche un
            # `temporal.start` encore en attente de ressusciter la ligne.
            task = self._tasks.get(job_id)
            if task is not None and not task.done():
                task.cancel()
            await self._temporal.stop(self._workflow_id(job))
        else:
            task = self._tasks.get(job_id)
            if task is not None:
                await self._update(job_id, status="canceled")
                task.cancel()
                # La tâche pose elle-même l'état final (`canceled` + `finished_at`)
                # — sauf si elle n'a jamais démarré : on ferme alors la ligne.
                await asyncio.sleep(0)
                if task.done():
                    await self._update(job_id, status="canceled", finished=True)
            else:
                if job.triggered_by != CLI_TRIGGERED_BY:
                    # Pas de tâche locale pour un job de ce processus : l'étape est
                    # déjà hors exécution (pause en fin d'étape, BF-07) — fermeture
                    # directe, personne ne prendrait le relais pour confirmer.
                    await self._update(job_id, status="canceled", finished=True)
                else:
                    # Exécution dans un autre processus (CLI) : seul l'exécutant
                    # peut confirmer la fin — le verrou reste posé.
                    await self._update(job_id, status=STOPPING_STATUS)
        await self._emit(job.work_id, {"kind": "job.stopped", "job_id": job_id, "stage": job.stage})
        return await self.get(job_id)

    # -------------------------------------------------------- séquence pipeline

    async def _sequence_current_child(self, coordinator_id: int) -> int | None:
        """Enfant courant de la séquence (mémoire, puis repli persisté)."""
        child = self._sequence_children.get(coordinator_id)
        if child is not None:
            return child
        job = await self.get(coordinator_id)
        seq = (job.progress or {}).get("sequence") or {}
        raw = seq.get("current_child")
        if raw is None:
            return None
        try:
            return int(raw)
        except (TypeError, ValueError):
            return None

    async def _pause_sequence_child(self, child_id: int) -> None:
        """Pause l'enfant courant, y compris s'il n'a pas encore démarré.

        `pause` accepte `pending` : l'exécuteur ne démarre pas (ou ne lance pas
        son workflow) tant que la ligne reste `paused`. Une course avec une
        reprise concurrente est rattrapée par les contrôles d'état de
        `_run_local`/`_run_temporal`.
        """
        with contextlib.suppress(InvalidJobState):
            await self.pause(child_id)

    async def _stop_sequence(self, job: Job, *, force: bool) -> Job:
        """Arrêt d'une séquence : arrête l'enfant courant, interdit le suivant.

        La tâche du coordinateur n'est **pas** annulée : elle observe l'état
        `canceled` à son prochain point d'attente et s'arrête. Un `start()` en
        cours d'exécution achète ainsi son enfant puis vérifie l'état du
        coordinateur et l'arrête immédiatement — jamais d'enfant orphelin.
        """
        coordinator_id = job.id
        if job.status == STOPPING_STATUS:
            if not force:
                raise InvalidJobState(
                    f"arrêt déjà demandé (job {coordinator_id}) : effectif à son prochain "
                    "point de contrôle — `force` pour fermer la ligne sans attendre"
                )
            await self._update(coordinator_id, status="canceled", finished=True)
            await self._emit(
                job.work_id,
                {"kind": "job.stopped", "job_id": coordinator_id, "stage": SEQUENCE_STAGE},
            )
            return await self.get(coordinator_id)
        if job.status not in ACTIVE_STATUSES:
            raise InvalidJobState(f"job {coordinator_id} déjà terminé ({job.status})")
        # 1) Fermer le coordinateur **d'abord**, conditionnellement : la tâche
        #    de séquence ne peut plus démarrer l'étape suivante et un `done`
        #    concurrent n'est jamais écrasé en `canceled`.
        canceled = await self._cancel_sequence(coordinator_id)
        if not canceled:
            current = await self.get(coordinator_id)
            if current.status in FINAL_STATUSES:
                raise InvalidJobState(
                    f"job {coordinator_id} déjà terminé ({current.status})"
                )
        # 2) Arrêter l'enfant courant au mieux : un échec d'arrêt ne doit pas
        #    empêcher le coordinateur d'être fermé, mais l'enfant ne doit pas
        #    rester actif (fermeture de secours + annulation de la tâche locale).
        child_id = await self._sequence_current_child(coordinator_id)
        if child_id is not None:
            await self._stop_sequence_child(coordinator_id, child_id, force=force)
        await self._emit(
            job.work_id,
            {"kind": "job.stopped", "job_id": coordinator_id, "stage": SEQUENCE_STAGE},
        )
        return await self.get(coordinator_id)

    async def _cancel_sequence(self, coordinator_id: int) -> bool:
        """Ferme un coordinateur actif en `canceled` (transition atomique)."""
        async with self._session_factory() as session:
            changed = cast(
                "CursorResult[Any]",
                await session.execute(
                    update(Job)
                    .where(
                        Job.id == coordinator_id,
                        Job.status.in_(ACTIVE_STATUSES),
                    )
                    .values(status="canceled", finished_at=utcnow())
                ),
            )
            await session.commit()
        return changed.rowcount == 1

    async def _stop_sequence_child(
        self, coordinator_id: int, child_id: int, *, force: bool
    ) -> None:
        """Arrêt au mieux de l'enfant courant, sans bloquer la fermeture."""
        try:
            await self.stop(child_id, force=force)
            return
        except InvalidJobState:
            return
        except Exception as exc:  # noqa: BLE001 — l'arrêt ne doit pas masquer l'état
            logger.warning(
                "séquence %s : arrêt de l'enfant %s impossible : %s: %s",
                coordinator_id,
                child_id,
                type(exc).__name__,
                str(exc)[:200],
            )
        # Fermeture de secours : la ligne enfant ne doit pas rester active.
        with contextlib.suppress(Exception):
            current = await self.get(child_id)
            if current.status in ACTIVE_STATUSES:
                await self._update(child_id, status="canceled", finished=True)
        task = self._tasks.get(child_id)
        if task is not None and not task.done():
            task.cancel()

    async def _begin_sequence(self, coordinator_id: int) -> bool:
        """Passe le coordinateur `pending → running` (transition atomique)."""
        return await self._mark_running(coordinator_id, allowed=("pending",))

    async def _mark_running(
        self, job_id: int, *, allowed: tuple[str, ...] = ("pending", "running")
    ) -> bool:
        """Passe un job à `running` seulement s'il est encore dans `allowed`.

        La course avec `pause`/`stop` est tranchée par la base : un job déjà
        `paused`/`canceled`/`stopping` ne peut pas être « ressuscité » par le
        démarrage de son exécuteur (ni par un `_run_temporal` qui allait lancer
        un workflow). `started_at` est posé une seule fois (reprise incluse).
        """
        async with self._session_factory() as session:
            changed = cast(
                "CursorResult[Any]",
                await session.execute(
                    update(Job)
                    .where(Job.id == job_id, Job.status.in_(allowed))
                    .values(
                        status="running",
                        started_at=func.coalesce(Job.started_at, utcnow()),
                    )
                ),
            )
            await session.commit()
        return changed.rowcount == 1

    async def _await_sequence_running(self, coordinator_id: int) -> str:
        """Attend la fin d'une pause ; rend l'état courant (`running` = continuer)."""
        while True:
            job = await self.get(coordinator_id)
            if job.status == "paused":
                await asyncio.sleep(self._poll_interval)
                continue
            return job.status

    async def _sequence_settings(self) -> Settings:
        async with self._session_factory() as session:
            settings = cast(Settings, await effective_settings(session, self._settings))
            await session.commit()
        return settings

    async def _write_sequence_progress(
        self,
        coordinator_id: int,
        *,
        stages: list[str],
        index: int,
        completed: list[str],
        skipped: list[str],
        children: dict[str, int],
        current_stage: str | None = None,
        current_child: int | None = None,
        message: str = "",
    ) -> None:
        """Persiste l'avancement de la séquence (survit au rechargement).

        La persistance est **au mieux** : un indicateur de progression ne doit
        jamais faire échouer la séquence (même contrat que `_Gate.progress`).
        """
        try:
            async with self._session_factory() as session:
                job = await session.get(Job, coordinator_id)
                if job is None:
                    return
                progress = dict(job.progress or {})
                progress["sequence"] = {
                    "stages": list(stages),
                    "index": index,
                    "total": len(stages),
                    "current_stage": current_stage,
                    "current_child": current_child,
                    "completed": list(completed),
                    "skipped": list(skipped),
                    "children": dict(children),
                }
                progress["phase"] = "sequence"
                progress["current"] = index
                progress["total"] = len(stages)
                if message:
                    progress["message"] = message
                job.progress = progress
                await session.commit()
        except Exception as exc:  # noqa: BLE001 — progression non bloquante
            logger.warning(
                "séquence %s : écriture de progression échouée : %s: %s",
                coordinator_id,
                type(exc).__name__,
                str(exc)[:200],
            )

    async def _wait_child_final(self, child_id: int) -> Job:
        """Attend l'état final de l'enfant (tâche locale ou durable)."""
        missing_polls = 0
        while True:
            job = await self.get(child_id)
            if job.status in FINAL_STATUSES:
                return job
            if child_id in self._tasks:
                missing_polls = 0
                await self.wait(child_id)
                continue
            # Pas de tâche locale : un enfant en pause attend une reprise (on
            # patiente sans consommer de CPU) ; un enfant `running` sans tâche
            # est une exécution perdue — inutile de bloquer la séquence.
            if job.status == "paused":
                await asyncio.sleep(self._poll_interval)
                continue
            missing_polls += 1
            if missing_polls >= 20:
                raise RuntimeError(
                    f"tâche de l'enfant {child_id} perdue (état {job.status})"
                )
            await asyncio.sleep(self._poll_interval)

    async def _run_sequence(self, coordinator_id: int) -> None:
        """Exécute la séquence : un job ordinaire par étape, strictement en série.

        Le plan des étapes candidates est figé au départ (l'ingestion n'est
        incluse que pour une œuvre vide), mais la **raison de saut** de chaque
        étape est recalculée depuis la base juste avant son lancement — les
        entrées d'audit/export dépendent de la traduction qui vient de tourner.
        """
        job = await self.get(coordinator_id)
        work_id = job.work_id
        triggered_by = job.triggered_by
        params = dict(job.params or {})
        params.pop(SEQUENCE_MARKER, None)
        stages: list[str] = []
        executed: list[str] = []
        skipped: list[str] = []
        children: dict[str, int] = {}
        results: dict[str, dict[str, Any]] = {}
        model_switches = 0
        model_drift: list[Any] = []
        effective_model_switches = 0
        effective_metric_seen = False
        model_switch_events: list[Any] = []
        model_switch_by_phase: dict[str, int] = {}
        index = 0
        try:
            plan = await pipeline_plan(self._session_factory, work_id, params)
            stages = list(plan.stages)
            skipped = list(plan.skipped)
            total = len(stages)
            if not await self._begin_sequence(coordinator_id):
                return
            await self._emit(
                work_id,
                {
                    "kind": "job.started",
                    "job_id": coordinator_id,
                    "stage": SEQUENCE_STAGE,
                },
            )
            missing = [stage for stage in stages if stage not in self._runners]
            if missing:
                raise ValueError(
                    f"étape(s) indisponible(s) dans le pipeline : {', '.join(missing)}"
                )
            settings = await self._sequence_settings()
            await self._write_sequence_progress(
                coordinator_id,
                stages=stages,
                index=index,
                completed=executed,
                skipped=skipped,
                children=children,
            )
            while index < total:
                status = await self._await_sequence_running(coordinator_id)
                if status != "running":
                    return
                stage = stages[index]
                # Plan recalculé **à l'étape** : chapitres, manifeste de gel,
                # traduction en attente/couture, empreintes audit/export.
                fresh = await pipeline_plan(self._session_factory, work_id, params)
                reason = await pipeline_stage_skip_reason(
                    fresh, self._session_factory, stage, settings=settings
                )
                if reason is not None:
                    skipped.append(stage)
                    index += 1
                    await self._write_sequence_progress(
                        coordinator_id,
                        stages=stages,
                        index=index,
                        completed=executed,
                        skipped=skipped,
                        children=children,
                        message=f"{stage} sautée — {reason}",
                    )
                    await self._emit(
                        work_id,
                        {
                            "kind": "job.progress",
                            "job_id": coordinator_id,
                            "stage": SEQUENCE_STAGE,
                            "message": f"{stage} sautée — {reason}",
                        },
                    )
                    continue
                child = await self.start(
                    work_id,
                    stage,
                    params=fresh.stage_params(stage),
                    triggered_by=triggered_by,
                    parent_job_id=coordinator_id,
                )
                self._sequence_children[coordinator_id] = child.id
                await self._write_sequence_progress(
                    coordinator_id,
                    stages=stages,
                    index=index,
                    completed=executed,
                    skipped=skipped,
                    children=children,
                    current_stage=stage,
                    current_child=child.id,
                    message=f"{stage} en cours",
                )
                # Course pause/arrêt avec la création de l'enfant : l'état du
                # coordinateur peut avoir changé pendant `start()`. On arrête ou
                # met en pause **l'enfant qui vient d'être créé**.
                coordinator = await self.get(coordinator_id)
                if coordinator.status in ("canceled", STOPPING_STATUS):
                    await self._stop_sequence_child(coordinator_id, child.id, force=True)
                    return
                if coordinator.status == "paused":
                    await self._pause_sequence_child(child.id)
                    # Une reprise concurrente peut avoir remis le coordinateur
                    # `running` : l'enfant ne doit pas rester en pause.
                    if (await self.get(coordinator_id)).status == "running":
                        with contextlib.suppress(InvalidJobState):
                            await self.resume(child.id)
                final_child = await self._wait_child_final(child.id)
                self._sequence_children.pop(coordinator_id, None)
                if final_child.status == "done":
                    executed.append(stage)
                    children[stage] = final_child.id
                    results[stage] = {"job_id": final_child.id, "status": "done"}
                    child_result = final_child.result or {}
                    with contextlib.suppress(TypeError, ValueError):
                        model_switches += int(
                            child_result.get("model_switches") or 0
                        )
                    drift = child_result.get("model_drift")
                    if isinstance(drift, list):
                        model_drift.extend(drift)
                    if "effective_model_switches" in child_result:
                        effective_metric_seen = True
                        with contextlib.suppress(TypeError, ValueError):
                            effective_model_switches += int(
                                child_result.get("effective_model_switches") or 0
                            )
                    child_events = child_result.get("model_switch_events")
                    if isinstance(child_events, list):
                        model_switch_events.extend(child_events)
                    child_phases = child_result.get("model_switch_by_phase")
                    if isinstance(child_phases, dict):
                        for phase, count in child_phases.items():
                            with contextlib.suppress(TypeError, ValueError):
                                model_switch_by_phase[str(phase)] = (
                                    model_switch_by_phase.get(str(phase), 0)
                                    + int(count)
                                )
                    index += 1
                    await self._write_sequence_progress(
                        coordinator_id,
                        stages=stages,
                        index=index,
                        completed=executed,
                        skipped=skipped,
                        children=children,
                        message=f"{stage} terminée",
                    )
                    continue
                current = await self.get(coordinator_id)
                if current.status in ("canceled", STOPPING_STATUS):
                    return
                if final_child.status == "failed":
                    message = f"pipeline interrompu à l'étape `{stage}` : " + (
                        final_child.error or "échec inconnu"
                    )
                    await self._finish(coordinator_id, "failed", error=message)
                    await self._emit(
                        work_id,
                        {
                            "kind": "job.failed",
                            "job_id": coordinator_id,
                            "stage": SEQUENCE_STAGE,
                            "error": message,
                        },
                    )
                else:
                    await self._finish(coordinator_id, "canceled")
                    await self._emit(
                        work_id,
                        {
                            "kind": "job.canceled",
                            "job_id": coordinator_id,
                            "stage": SEQUENCE_STAGE,
                        },
                    )
                return
            summary: dict[str, Any] = {
                "work_id": work_id,
                "steps": len(executed),
                "sequence": True,
                "results": results,
                "children": dict(children),
                "model_switches": model_switches,
            }
            if model_drift:
                summary["model_drift"] = model_drift
            if effective_metric_seen:
                summary["effective_model_switches"] = effective_model_switches
            if model_switch_events:
                summary["model_switch_events"] = model_switch_events
            if model_switch_by_phase:
                summary["model_switch_by_phase"] = model_switch_by_phase
            if executed:
                summary["completed"] = " → ".join(executed)
            if skipped:
                summary["skipped"] = ", ".join(skipped)
            # La pause/annulation demandée pendant la dernière étape fait foi.
            while True:
                status = await self._await_sequence_running(coordinator_id)
                if status != "running":
                    return
                finished = await self._finish_done(coordinator_id, summary)
                if finished is not None:
                    await self._emit(
                        work_id,
                        {
                            "kind": "job.done",
                            "job_id": coordinator_id,
                            "stage": SEQUENCE_STAGE,
                            "result": summary,
                        },
                    )
                    return
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — une séquence en échec est tracée
            current = await self.get(coordinator_id)
            # Une erreur pendant l'attente ne doit pas laisser l'enfant actif
            # derrière un coordinateur fermé (œuvre verrouillée).
            with contextlib.suppress(Exception):
                active_child = await self._sequence_current_child(coordinator_id)
                if active_child is not None:
                    await self._stop_sequence_child(
                        coordinator_id, active_child, force=True
                    )
                else:
                    # `start()` a pu créer l'enfant puis échouer avant de le
                    # rendre : tout job actif postérieur au coordinateur est un
                    # enfant de cette séquence (les lancements manuels sont
                    # refusés pendant la séquence).
                    for row in await self.list_jobs(work_id):
                        if (
                            row.id > coordinator_id
                            and row.status in ACTIVE_STATUSES
                        ):
                            await self._stop_sequence_child(
                                coordinator_id, row.id, force=True
                            )
            if current.status in ("canceled", STOPPING_STATUS):
                return
            message = str(exc) or exc.__class__.__name__
            await self._finish(coordinator_id, "failed", error=f"séquence interrompue : {message}")
            await self._emit(
                work_id,
                {
                    "kind": "job.failed",
                    "job_id": coordinator_id,
                    "stage": SEQUENCE_STAGE,
                    "error": message,
                },
            )
        finally:
            if self._tasks.get(coordinator_id) is asyncio.current_task():
                self._tasks.pop(coordinator_id, None)
            self._sequence_children.pop(coordinator_id, None)

    async def rerun(
        self,
        job_id: int,
        *,
        force: bool = False,
        triggered_by: str | None = None,
        stop_active: bool = False,
        stop_job_ids: list[int] | None = None,
    ) -> Job:
        job = await self.get(job_id)
        if job.status in ACTIVE_STATUSES:
            raise InvalidJobState(f"job {job_id} encore en cours ({job.status})")
        params = dict(job.params or {})
        if force:
            params["force"] = True
        return await self.start(
            job.work_id,
            job.stage,
            params=params,
            triggered_by=triggered_by,
            stop_active=stop_active,
            stop_job_ids=stop_job_ids,
        )

    async def wait(self, job_id: int) -> None:
        """Attend la fin de l'exécution en cours (tests, CLI).

        Un job arrêté (`stop`) se termine par l'annulation de sa tâche : ce n'est
        pas une erreur d'attente, la fonction revient normalement.
        """
        task = self._tasks.get(job_id)
        if task is not None:
            try:
                await task
            except asyncio.CancelledError:
                # La tâche a été annulée (arrêt) : fin attendue. Si c'est
                # l'appelant qui a été annulé, on propage.
                if not task.cancelled():
                    raise

    async def recover(self) -> list[int]:
        """Redémarrage : les jobs orphelins **de ce processus** sont marqués en échec.

        Un job dont l'exécution vit dans un autre processus n'est pas orphelin :
        les jobs lancés par la CLI (`CLI_TRIGGERED_BY`) sont ignorés — ils peuvent
        être en cours. Un job actif dont plus personne ne s'occupe (exécuteur
        local mort sans `stop`) reste visible et arrêtable depuis la webui.

        Un job **durable** (Temporal) est un cas à part : sa tâche locale a
        disparu avec le processus, mais le workflow continue de tourner dans le
        serveur Temporal. Le marquer en échec sans l'annuler laisserait une
        exécution active écrire après le redémarrage et bloquer la reprise ;
        chaque workflow orphelin est donc **annulé** avant la fermeture des
        lignes (les échecs d'annulation sont journalisés, jamais ignorés, et la
        ligne est tout de même fermée pour ne pas bloquer l'œuvre).

        Une séquence interrompue est marquée en échec avec son étape courante et
        ses enfants actifs sont **aussi** fermés (ils sont dans la même liste) :
        aucun enfant orphelin ne reste actif, et l'œuvre est immédiatement
        re-lançable (les étapes déjà terminées restent sautées par le plan).
        """
        # 1) Instantané des lignes actives dont ce processus n'a pas la tâche.
        #    Les jobs CLI restent hors périmètre (un autre processus peut vivre).
        pending: list[tuple[int, str | None, bool, str | None]] = []
        async with self._session_factory() as session:
            rows = (
                (await session.execute(select(Job).where(Job.status.in_(ACTIVE_STATUSES))))
                .scalars()
                .all()
            )
            for row in rows:
                if row.id in self._tasks or row.triggered_by == CLI_TRIGGERED_BY:
                    continue
                seq = (row.progress or {}).get("sequence") or {}
                pending.append(
                    (row.id, row.workflow_id, self._is_sequence_job(row), seq.get("current_stage"))
                )

        # 2) Annulation des workflows durables **hors transaction** (appel réseau).
        if self._temporal is not None:
            for job_id, workflow_id, _is_sequence, _stage in pending:
                if not workflow_id:
                    continue
                try:
                    await self._temporal.stop(str(workflow_id))
                except Exception as exc:  # noqa: BLE001 — la reprise ne doit pas échouer
                    logger.warning(
                        "recover: annulation du workflow %s (job %s) impossible : %s: %s",
                        workflow_id,
                        job_id,
                        type(exc).__name__,
                        str(exc)[:200],
                    )

        # 3) Fermeture des lignes (relecture : l'état a pu bouger entre-temps).
        recovered: list[int] = []
        async with self._session_factory() as session:
            for job_id, _workflow_id, is_sequence, stage in pending:
                fresh = await session.get(Job, job_id)
                if (
                    fresh is None
                    or fresh.status not in ACTIVE_STATUSES
                    or fresh.id in self._tasks
                ):
                    continue
                if fresh.triggered_by == CLI_TRIGGERED_BY:
                    continue
                fresh.status = "failed"
                if is_sequence:
                    suffix = f" à l'étape `{stage}`" if stage else ""
                    fresh.error = (
                        f"séquence interrompue{suffix} (redémarrage de l'application)"
                    )
                else:
                    fresh.error = "interrompu (redémarrage de l'application)"
                fresh.finished_at = utcnow()
                recovered.append(fresh.id)
            await session.commit()
        return recovered

    # ------------------------------------------------------------- exécution

    def _uses_temporal(self, stage: str, params: dict[str, Any] | None) -> bool:
        return stage == "translate" and bool((params or {}).get("temporal"))

    def _workflow_id(self, job: Job) -> str:
        return str(job.workflow_id or f"book-{job.work_id}")

    def _launch(self, job: Job) -> None:
        """Démarre la tâche d'exécution (locale ou durable) du job créé."""
        if self._uses_temporal(job.stage, job.params):
            task = asyncio.create_task(self._run_temporal(job.id))
        else:
            task = asyncio.create_task(self._run_local(job.id))
        self._tasks[job.id] = task

    def _launch_local(self, job_id: int) -> None:
        """Relance l'exécution locale d'un job (reprise après pause, BF-07)."""
        task = asyncio.create_task(self._run_local(job_id))
        self._tasks[job_id] = task

    async def gateway(self, run_id: str) -> LlmGateway:
        """Passerelle du run : config de rôles **résolue à la construction**.

        La config est relue à chaque construction (fin d'activité, §12) : un
        changement d'admin entre deux jobs est pris sans redémarrage ; le run
        garde ensuite sa copie (épinglage de fait, D-M12). Les réglages
        d'application viennent aussi de la base (D-M23 : `app_settings` prime
        sur `.env`).
        """
        if self._gateway_factory is not None:
            return await self._gateway_factory(run_id)
        async with self._session_factory() as session:
            models = await effective_models(session)
            settings = await effective_settings(session, self._settings)
        if not self._llm_limiter_ready:
            # Plafond dérivé des réglages effectifs (base avant `.env`) : la
            # valeur admin s'applique AU plafond partagé, pas par passerelle.
            self._llm_limiter_ready = True
            if settings.llm_max_concurrency > 0:
                self._llm_limiter = ModelAffinityGate(settings.llm_max_concurrency)
        return build_gateway(
            settings,
            models,
            self._session_factory,
            run_id=run_id,
            limiter=self._llm_limiter,
            rate_limiters=self._rate_limiters,
        )

    async def _run_local(self, job_id: int) -> None:
        job = await self.get(job_id)
        stage = job.stage
        work_id = job.work_id
        params = dict(job.params or {})
        try:
            started = await self._mark_running(job_id)
            if not started and (await self.get(job_id)).status == "running":
                # Une reprise a pu courir entre l'échec et maintenant : réessayer.
                started = await self._mark_running(job_id)
            if not started:
                # Arrêt/pause commité avant le démarrage : l'exécuteur ne
                # ressuscite pas la ligne (BF-07).
                return
            await self._emit(
                work_id, {"kind": "job.started", "job_id": job_id, "stage": stage}
            )
            gate = _Gate(
                self._session_factory,
                job_id,
                work_id,
                self._emit,
                poll_interval=self._poll_interval,
            )
            async with self._session_factory() as session:
                job_settings = await effective_settings(session, self._settings)
                run_models = await effective_models(session)
                await session.commit()
            model_guard = guards.ModelDriftGuard(guards.role_specs(run_models))
            ctx = StageContext(
                work_id=work_id,
                params=params,
                session_factory=self._session_factory,
                settings=job_settings,
                gateway_factory=self.gateway,
                checkpoint=gate.wait,
                progress=gate.progress,
                job_id=job_id,
                runners=self._runners,
                model_guard=model_guard,
            )
            summary = await self._runners[stage](ctx)
            await model_guard.check(self._session_factory)
            if model_guard.divergences:
                summary = {**summary, "model_drift": model_guard.divergences}
            summary = {**summary, "model_switches": model_guard.model_switches}
            # Metric of effective model changes observed in `llm_calls` for
            # this job. Fail-open: an unreadable provenance journal must never
            # fail a run that already succeeded.
            try:
                async with self._session_factory() as switch_session:
                    switch_report = await collect_model_switches(
                        switch_session, job_id=job_id
                    )
            except Exception:
                logger.warning(
                    "effective model switch metric skipped: llm_calls unreadable",
                    exc_info=True,
                )
            else:
                summary = {**summary, **switch_report.result_fields()}
            # Finalisation (BF-07) : l'état demandé pendant la dernière unité fait
            # foi — jamais un `done` qui écraserait un arrêt ou une pause en cours.
            current = (await self.get(job_id)).status
            if current in ("canceled", STOPPING_STATUS):
                await self._finish(job_id, "canceled")
                await self._emit(
                    work_id, {"kind": "job.canceled", "job_id": job_id, "stage": stage}
                )
                return
            if current == "paused":
                # La pause est arrivée alors que la dernière unité se terminait :
                # le job reste `paused` — `resume()` relancera l'étape (idempotente,
                # rien n'est refait) qui posera `done`.
                return
            finished = await self._finish_done(job_id, summary)
            if finished is None:
                # Une pause/annulation a gagné la transition atomique : son état
                # et ses événements restent inchangés, aucun `job.done` n'est émis.
                return
            await self._emit(
                work_id,
                {"kind": "job.done", "job_id": job_id, "stage": stage, "result": summary},
            )
        except JobCanceled:
            await self._finish(job_id, "canceled")
            await self._emit(work_id, {"kind": "job.canceled", "job_id": job_id, "stage": stage})
        except asyncio.CancelledError:
            # Arrêt dur (`stop`) : la tâche a été annulée — les requêtes LLM en
            # vol sont abandonnées et l'étape ne repart pas. L'état final est
            # `canceled` (pas `failed` : ce n'est pas une erreur).
            await self._finish(job_id, "canceled")
            await self._emit(work_id, {"kind": "job.canceled", "job_id": job_id, "stage": stage})
            raise
        except Exception as exc:  # noqa: BLE001 — toute erreur d'étape est tracée sur le job
            message = str(exc) or exc.__class__.__name__
            await self._finish(job_id, "failed", error=message)
            await self._emit(
                work_id,
                {"kind": "job.failed", "job_id": job_id, "stage": stage, "error": message},
            )
        finally:
            if self._tasks.get(job_id) is asyncio.current_task():
                self._tasks.pop(job_id, None)

    async def _run_temporal(self, job_id: int, *, start_workflow: bool = True) -> None:
        job = await self.get(job_id)
        work_id = job.work_id
        stage = job.stage
        if self._temporal is None:
            await self._finish(job_id, "failed", error="pont Temporal non configuré")
            return
        workflow_id = self._workflow_id(job)
        try:
            if start_workflow:
                # La course avec pause/arrêt est tranchée avant de lancer le
                # workflow : une ligne déjà `paused`/`canceled` ne doit jamais
                # démarrer (ni ressusciter) un workflow Temporal.
                started = await self._mark_running(job_id)
                if not started and (await self.get(job_id)).status == "running":
                    started = await self._mark_running(job_id)
                if not started:
                    return
                if not await self._set_workflow_id(job_id, workflow_id):
                    return
                await self._emit(
                    work_id,
                    {
                        "kind": "job.started",
                        "job_id": job_id,
                        "stage": stage,
                        "workflow_id": workflow_id,
                    },
                )
                # Dernier contrôle avant l'effet irréversible.
                if (await self.get(job_id)).status != "running":
                    return
                await self._temporal.start(workflow_id, work_id, dict(job.params or {}))
            elif (await self.get(job_id)).status != "running":
                # Reprise d'un workflow déjà lancé : seule une ligne running
                # peut attendre son résultat.
                return
            # Progression du mode durable (W6 fine) : le workflow n'émet pas
            # d'événements `progress` — la boucle relit l'avancement en base et
            # le persiste sur le job (comme la voie locale).
            gate = _Gate(
                self._session_factory,
                job_id,
                work_id,
                self._emit,
                poll_interval=self._poll_interval,
            )
            watcher = asyncio.create_task(self._watch_temporal_progress(gate, work_id))
            try:
                summary = await self._temporal.result(workflow_id)
            finally:
                watcher.cancel()
            finished = await self._finish_done(job_id, summary)
            if finished is None:
                # Pause arrivée alors que la dernière unité se terminait : le
                # résultat est conservé pour que `resume` pose `done` sans
                # relancer un workflow déjà terminé.
                if (await self.get(job_id)).status == "paused":
                    await self._stash_completed_result(job_id, summary)
                return
            await self._emit(
                work_id,
                {"kind": "job.done", "job_id": job_id, "stage": stage, "result": summary},
            )
        except Exception as exc:  # noqa: BLE001
            if _is_workflow_cancelled(exc):
                # Arrêt dur : le workflow a été annulé (Temporal annule les
                # activités en cours, donc leurs requêtes LLM).
                await self._finish(job_id, "canceled")
                await self._emit(
                    work_id, {"kind": "job.canceled", "job_id": job_id, "stage": stage}
                )
                return
            message = str(exc) or exc.__class__.__name__
            await self._finish(job_id, "failed", error=message)
            await self._emit(
                work_id,
                {"kind": "job.failed", "job_id": job_id, "stage": stage, "error": message},
            )
        finally:
            if self._tasks.get(job_id) is asyncio.current_task():
                self._tasks.pop(job_id, None)

    async def _translated_chapters(self, work_id: str) -> tuple[int, int]:
        """(chapitres finalisés, chapitres total) — relecture de la source de vérité.

        Un chapitre est finalisé quand tous ses segments ont une traduction
        finale (`accepted`/`flagged`) ; échelle de la progression durable.
        """
        async with self._session_factory() as session:
            rows = (
                (
                    await session.execute(
                        select(
                            Chapter.id,
                            func.count(Segment.id),
                            func.count(func.distinct(Translation.segment_id)),
                        )
                        .join(Segment, Segment.chapter_id == Chapter.id)
                        .outerjoin(
                            Translation,
                            and_(
                                Translation.segment_id == Segment.id,
                                Translation.status.in_(("accepted", "flagged")),
                            ),
                        )
                        .where(Chapter.work_id == work_id)
                        .group_by(Chapter.id)
                    )
                )
                .all()
            )
        done = sum(1 for _cid, n, m in rows if int(n) > 0 and int(m) >= int(n))
        return done, len(rows)

    async def _watch_temporal_progress(self, gate: _Gate, work_id: str) -> None:
        """Diffuse la progression de la traduction durable jusqu'à la fin du workflow."""
        try:
            while True:
                await asyncio.sleep(max(self._poll_interval, 0.5))
                done, total = await self._translated_chapters(work_id)
                await gate.progress(
                    progress_event(
                        "traduction",
                        done,
                        total,
                        "via Temporal",
                        overall=counter(done, total, "chapters", "translate"),
                        task=counter(done, total, "chapters", "translation"),
                    )
                )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — la progression ne doit jamais faire échouer le job
            return

    # --------------------------------------------------------------- persistance

    async def _transition_status(self, job_id: int, status: str, *, expected: tuple[str, ...]) -> Job:
        """Transition SQL conditionnelle, sans lecture/écriture concurrente.

        Le filtre sur l'état source est appliqué dans le `UPDATE` lui-même :
        deux contrôleurs ne peuvent donc pas valider la même transition sur la
        base d'un état déjà périmé (BF-07/BF-12).
        """
        async with self._session_factory() as session:
            changed = cast(
                "CursorResult[Any]",
                await session.execute(
                    update(Job)
                    .where(Job.id == job_id, Job.status.in_(expected))
                    .values(status=status)
                ),
            )
            await session.commit()
            if changed.rowcount != 1:
                current = await session.get(Job, job_id)
                if current is None:
                    raise JobError(f"job introuvable : {job_id}")
                raise InvalidJobState(
                    f"transition {expected} → {status} refusée pour job {job_id} "
                    f"(état courant : {current.status})"
                )
        return await self.get(job_id)

    async def _finish_done(self, job_id: int, result: dict[str, Any]) -> Job | None:
        """Passe à `done` uniquement si le job est toujours `running`.

        Une pause ou un arrêt commité après la dernière unité fait donc foi ;
        aucun bilan de succès n'est écrit sur cet état demandé (BF-07).
        """
        async with self._session_factory() as session:
            changed = cast(
                "CursorResult[Any]",
                await session.execute(
                    update(Job)
                    .where(Job.id == job_id, Job.status == "running")
                    .values(
                        status="done",
                        result=result,
                        error=None,
                        finished_at=utcnow(),
                    )
                ),
            )
            await session.commit()
            if changed.rowcount != 1:
                return None
        return await self.get(job_id)

    async def _set_workflow_id(self, job_id: int, workflow_id: str) -> bool:
        """Enregistre l'identifiant du workflow seulement si la ligne est `running`."""
        async with self._session_factory() as session:
            changed = cast(
                "CursorResult[Any]",
                await session.execute(
                    update(Job)
                    .where(Job.id == job_id, Job.status == "running")
                    .values(workflow_id=workflow_id)
                ),
            )
            await session.commit()
        return changed.rowcount == 1

    async def _stash_completed_result(
        self, job_id: int, result: dict[str, Any]
    ) -> None:
        """Conserve le bilan d'un workflow terminé pendant une pause."""
        async with self._session_factory() as session:
            job = await session.get(Job, job_id)
            if job is None:
                return
            progress = dict(job.progress or {})
            progress["completed_result"] = result
            job.progress = progress
            await session.commit()

    async def _clear_completed_result(self, job_id: int) -> dict[str, Any] | None:
        """Retire et rend le bilan conservé (reprise d'un workflow déjà terminé)."""
        async with self._session_factory() as session:
            job = await session.get(Job, job_id)
            if job is None:
                return None
            progress = dict(job.progress or {})
            if "completed_result" not in progress:
                return None
            result = progress.pop("completed_result")
            job.progress = progress
            await session.commit()
        return result if isinstance(result, dict) else None

    async def _update(
        self,
        job_id: int,
        *,
        status: str,
        started: bool = False,
        finished: bool = False,
        workflow_id: str | None = None,
    ) -> None:
        async with self._session_factory() as session:
            job = await session.get(Job, job_id)
            if job is None:
                return
            job.status = status
            if started:
                job.started_at = utcnow()
            if finished:
                job.finished_at = utcnow()
            if workflow_id is not None:
                job.workflow_id = workflow_id
            await session.commit()

    async def _finish(
        self,
        job_id: int,
        status: str,
        *,
        result: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        async with self._session_factory() as session:
            job = await session.get(Job, job_id)
            if job is None:
                return
            job.status = status
            job.result = result
            job.error = error
            job.finished_at = utcnow()
            await session.commit()

    async def _emit(self, work_id: str, event: dict[str, Any]) -> None:
        event = dict(event)
        event.setdefault("at", datetime.now(UTC).isoformat())
        await self._bus.publish(work_id, event)


def _progress_current(value: Any) -> int | None:
    """Entier de progression tolere (int, float entier, chaine numerique)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _monotone_progress(stored: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """Clampe une progression pour que la jauge globale ne recule jamais.

    Compare uniquement des evenements du meme job/stage (le job est deja
    identifie par l'appel ; les labels `overall` differents ne sont pas
    comparables). Les changements de phase/tache restent autorises : seule la
    valeur du compteur est clampee. Valeur egale ou superieure : ecriture
    inchangee (dernier ecrit gagne, comportement historique).
    """
    if not isinstance(stored, dict):
        return payload
    stored_overall = stored.get("overall")
    if not isinstance(stored_overall, dict):
        stored_overall = None
    new_overall = payload.get("overall")
    if not isinstance(new_overall, dict):
        new_overall = None
    stored_stage = stored_overall.get("label") if stored_overall is not None else None
    new_stage = new_overall.get("label") if new_overall is not None else None
    if stored_stage is not None and new_stage is not None and stored_stage != new_stage:
        return payload

    if new_overall is not None:
        new_current = _progress_current(new_overall.get("current"))
        stored_current = _progress_current(
            stored_overall.get("current") if stored_overall is not None else stored.get("current")
        )
        if (
            new_current is not None
            and stored_current is not None
            and new_current < stored_current
        ):
            payload = dict(payload)
            payload["overall"] = {**new_overall, "current": stored_current}
        return payload

    # Evenement legacy sans `overall` : la comparaison porte sur les `current`
    # legacy (memes unites) et seulement pour la meme phase. Un changement de
    # phase (sous-etape) reinitialise legitimement son propre compteur.
    if stored.get("phase") != payload.get("phase"):
        return payload
    new_current = _progress_current(payload.get("current"))
    stored_current = _progress_current(stored.get("current"))
    if (
        new_current is not None
        and stored_current is not None
        and new_current < stored_current
    ):
        payload = dict(payload)
        payload["current"] = stored_current
    return payload


class _Gate:
    """Pause coopérative : consulté entre deux unités de travail (D-W3)."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        job_id: int,
        work_id: str,
        emit: Any,
        *,
        poll_interval: float,
    ) -> None:
        self._session_factory = session_factory
        self._job_id = job_id
        self._work_id = work_id
        self._emit = emit
        self._poll_interval = poll_interval
        self.units = 0
        self._progress_warning_logged = False

    async def _status(self) -> str:
        async with self._session_factory() as session:
            job = await session.get(Job, self._job_id)
            await session.commit()
        return job.status if job is not None else "canceled"

    async def wait(self) -> None:
        while True:
            status = await self._status()
            # `stopping` : arrêt demandé par un autre processus — l'exécutant s'y
            # soumet ici, à son point de contrôle, et pose l'état final.
            if status in ("canceled", STOPPING_STATUS):
                raise JobCanceled()
            if status != "paused":
                self.units += 1
                await self._emit(
                    self._work_id,
                    {
                        "kind": "job.progress",
                        "job_id": self._job_id,
                        "unit": self.units,
                    },
                )
                return
            await asyncio.sleep(self._poll_interval)

    async def progress(self, event: dict[str, Any]) -> None:
        """Progression d'une étape : persistée sur le job + diffusée en SSE.

        La colonne `jobs.progress` survit au rechargement de la page (les
        événements SSE sont éphémères) — payload standard :
        `{phase, current, total, message}`.

        La persistance est **au mieux** : une transaction d'ecriture ouverte
        sur une autre connexion (SQLite serialise les ecritures) ne doit jamais
        faire echouer le job pour un indicateur de progression - meme contrat
        que `_watch_temporal_progress`. Le premier echec est journalise en
        `warning` (une seule fois par porte, pas de spam) pour rendre la
        contention de verrou visible ; les suivants restent silencieux.
        """
        payload = dict(event)
        payload.setdefault("kind", "job.progress")
        payload["job_id"] = self._job_id
        try:
            async with self._session_factory() as session:
                job = await session.get(Job, self._job_id)
                if job is not None:
                    # F4 : la jauge globale ne recule jamais sous des ecritures
                    # concurrentes ; les changements de phase/tache passent.
                    payload = _monotone_progress(job.progress, payload)
                    job.progress = {
                        key: payload[key]
                        for key in ("phase", "current", "total", "message", "overall", "task")
                        if key in payload
                    }
                    await session.commit()
        except Exception as exc:  # noqa: BLE001 - la progression ne doit jamais faire echouer le job
            if not self._progress_warning_logged:
                self._progress_warning_logged = True
                logger.warning(
                    "job %s: progress write failed (further failures suppressed): %s: %s",
                    self._job_id,
                    type(exc).__name__,
                    str(exc)[:200],
                )
        await self._emit(self._work_id, payload)
