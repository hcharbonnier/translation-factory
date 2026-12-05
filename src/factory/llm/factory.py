"""Construction de la passerelle LLM depuis la configuration + .env (dev/test).

Les variables `OPENAI_URL` / `OPENAI_APIKEY` (fichier `.env`, hors dépôt) donnent
l'accès à un modèle fonctionnel pendant le développement ; elles ne sont pas la
configuration de l'application (celle-ci reste portée par `FACTORY_*` et la
base de configuration, D-M1/D-M29).

La surcharge dev/test d'un **modèle** unique (D-M13) n'est pas lue ici : elle
vient de la résolution de config (`config_store.dev_override_model` — base
avant env) et porte le drapeau `ModelsConfig.dev_override`. Un seul point de
décision : le modèle appelé est toujours celui affiché (bannière dev comprise).
"""

from __future__ import annotations

import os

from dotenv import load_dotenv
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from factory.config import Settings
from factory.llm.affinity import Limiter, ModelAffinityGate
from factory.llm.artifacts import ArtifactStore
from factory.llm.budget import Budget
from factory.llm.client import LlmGateway, unpriced_role_models
from factory.llm.rate_limit import RateLimitRegistry
from factory.llm.roles import ModelsConfig


def build_gateway(
    settings: Settings,
    models: ModelsConfig,
    session_factory: async_sessionmaker[AsyncSession],
    *,
    run_id: str | None = None,
    limiter: Limiter | None = None,
    rate_limiters: RateLimitRegistry | None = None,
    json_mode: bool | None = None,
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
    # Debit d'emissions (appels/s, 0 = illimite) : registre processus-local. Un
    # registre partage peut etre injecte (worker Temporal, gestionnaire de jobs)
    # pour borner l'ensemble des passerelles du processus ; sinon il est propre
    # a cette passerelle (cas CLI). Les retries applicatifs franchissent la porte.
    if rate_limiters is None:
        rate_limiters = RateLimitRegistry()
    # Les variables OPENAI_* (fichier .env, hors dépôt) donnent l'accès dev/test à un
    # modèle fonctionnel. Elles ne sont pas la config de l'application (FACTORY_*).
    # override=False (défaut) : idempotent, ne surcharge jamais les vars déjà présentes
    # (ex. FACTORY_DB_URL passé par l'environnement).
    load_dotenv(override=False)
    base_url = os.environ.get("OPENAI_URL") or settings.llm_base_url
    api_key = os.environ.get("OPENAI_APIKEY") or settings.llm_api_key
    return LlmGateway(
        models=models,
        artifacts=ArtifactStore(settings.artifacts_dir),
        budget=Budget(
            settings.budget_usd,
            run_id=run_id,
            limit_tokens=settings.budget_token_cap,
            unpriced_roles=unpriced_role_models(models),
        ),
        base_url=base_url,
        api_key=api_key,
        run_id=run_id,
        # Dev/test (D-M13) : le modèle de surcharge est un modèle de raisonnement
        # qui, en `response_format: json_object`, place le JSON dans `reasoning` et
        # laisse `content` vide — le mode JSON est désactivé quand la surcharge est
        # active (`models.dev_override`) : le prompt impose déjà le JSON strict.
        # `json_mode` explicite (route chapitre : sortie texte libre) : un appel
        # sans schéma ne doit jamais être contraint en JSON — le fallback
        # `response_format: json_object` y ferait s'effondrer le modèle en
        # dictionnaire dégénéré (mesuré : 11 129 tokens de raisonnement pour
        # 78 octets de sortie).
        json_mode=(
            (not models.dev_override) if json_mode is None else json_mode
        ),
        limiter=limiter,
        rate_limiters=rate_limiters,
        rate_limit_per_second=settings.llm_rate_limit_per_second,
        timeout=settings.llm_timeout,
        max_attempts=settings.llm_max_attempts,
        retry_base_delay_s=settings.llm_retry_base_delay_s,
        retry_max_delay_s=settings.llm_retry_max_delay_s,
        data_collection=settings.llm_data_collection,
        zdr=settings.llm_zdr,
        debug_payloads=settings.llm_debug_payloads,
    )
