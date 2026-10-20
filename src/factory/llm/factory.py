"""Construction de la passerelle LLM depuis la configuration + .env (dev/test).

Les variables `OPENAI_URL` / `OPENAI_APIKEY` (fichier `.env`, hors dépôt) donnent
l'accès à un modèle fonctionnel pendant le développement ; elles ne sont pas la
configuration de l'application (celle-ci reste portée par `FACTORY_*` et `models.yaml`).
"""

from __future__ import annotations

import os
import warnings
from dataclasses import replace

from dotenv import load_dotenv
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.config import Settings
from factory.llm.affinity import Limiter, ModelAffinityGate
from factory.llm.artifacts import ArtifactStore
from factory.llm.batch import BatchClient
from factory.llm.budget import Budget
from factory.llm.gateway import LlmGateway
from factory.llm.roles import ModelsConfig, family_conflicts


def build_gateway(
    settings: Settings,
    models: ModelsConfig,
    session_factory: async_sessionmaker[AsyncSession],
    *,
    run_id: str | None = None,
    limiter: Limiter | None = None,
) -> LlmGateway:
    # Plafond de requêtes concurrentes vers le backend (`llm_max_concurrency`,
    # 0 = illimité) : file d'attente dans la passerelle. Un limiteur partagé
    # peut être injecté (`limiter`) pour borner globalement des passerelles
    # distinctes — nécessaire au worker Temporal, qui construit une passerelle
    # par activité ; sinon il est dérivé des réglages (cas CLI).
    # La porte d'affinité (O2) sert les requêtes d'un même modèle d'abord :
    # même plafond, moins de bascules de modèle côté backend local (borne
    # d'équité : l'autre modèle n'attend jamais plus de `batch` requêtes).
    if limiter is None and settings.llm_max_concurrency > 0:
        limiter = ModelAffinityGate(settings.llm_max_concurrency)
    # Les variables OPENAI_* (fichier .env, hors dépôt) donnent l'accès dev/test à un
    # modèle fonctionnel. Elles ne sont pas la config de l'application (FACTORY_*).
    # override=False (défaut) : idempotent, ne surcharge jamais les vars déjà présentes
    # (ex. FACTORY_DB_URL passé par l'environnement).
    load_dotenv(override=False)
    base_url = os.environ.get("OPENAI_URL") or settings.llm_base_url
    api_key = os.environ.get("OPENAI_APIKEY") or settings.llm_api_key
    dev_model = os.environ.get("OPENAI_MODEL")
    if dev_model:
        # Dev/test : le modèle OPENAI_MODEL (fichier .env) est le seul modèle
        # fonctionnel ; il sert tous les rôles. Appliqué après load_models, qui
        # impose la contrainte `judge ≠ translator` (invariant 5) sur la config
        # versionnée — en dev/test on valide le pipeline de bout en bout, pas la
        # qualité, donc un seul modèle pour tous les rôles est acceptable.
        models = _override_all_roles(models, dev_model)
    # Avertissements non bloquants : le garde-fou de famille surveille
    # l'invariant 5 (juge vs traducteur → biais d'auto-préférence) et
    # l'auto-relecture de la bible (`reviewer` vs `analyst`). Sur les modèles
    # EFFECTIFS (après la surcharge dev/test). Émis une seule fois par processus
    # (filtre `once`) pour ne pas inonder la sortie.
    for conflict in family_conflicts(models):
        warnings.warn(conflict.message, stacklevel=1)
    gateway = LlmGateway(
        models=models,
        artifacts=ArtifactStore(settings.artifacts_dir),
        budget=Budget(settings.budget_usd, run_id=run_id),
        base_url=base_url,
        api_key=api_key,
        run_id=run_id,
        # Le modèle dev/test (fichier .env) est un modèle de raisonnement qui, en mode
        # `response_format: json_object`, place le JSON dans `reasoning` et laisse
        # `content` vide. On désactive ce mode : le prompt impose déjà le JSON strict.
        json_mode=dev_model is None,
        limiter=limiter,
        timeout=settings.llm_timeout,
        max_attempts=settings.llm_max_attempts,
        retry_backoff=settings.llm_retry_backoff,
    )
    if settings.batch_enabled:
        # Client batch optionnel (M1) : même set de dépendances que la passerelle
        # synchrone (artefacts, budget, modèles, run_id, json_mode). La soumission par
        # lot est ensuite choisie par les phases éligibles (pré-passe map).
        gateway.batch = BatchClient(
            models=models,
            artifacts=gateway.artifacts,
            budget=gateway.budget,
            base_url=base_url,
            api_key=api_key,
            run_id=run_id,
            json_mode=gateway.json_mode,
            timeout=settings.llm_timeout,
        )
    return gateway


def _override_all_roles(models: ModelsConfig, model: str) -> ModelsConfig:
    """Remplace le modèle de tous les rôles par `model` (dev/test, un seul modèle).

    Les réglages de raisonnement (`thinking`/`reasoning_effort`) sont conservés :
    la surcharge ne porte que sur le modèle joignable, pas sur la sémantique des
    rôles.
    """
    roles = {name: replace(cfg, model=model, fallback=None) for name, cfg in models.roles.items()}
    return ModelsConfig(version=models.version, roles=roles, prices=models.prices)
