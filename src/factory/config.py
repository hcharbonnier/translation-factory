"""Configuration de l'application (pydantic-settings, préfixe FACTORY_)."""

from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from factory.qa.judge import JUDGE_PASSES_DEFAULT, JUDGE_PASSES_REINFORCED


class Settings(BaseSettings):
    # `populate_by_name` : les champs à `validation_alias` restent constructibles
    # par nom de champ (`Settings(batch_enabled=...)`) en plus de leur variable
    # d'environ documentée.
    model_config = SettingsConfigDict(
        env_prefix="FACTORY_", env_file=".env", extra="ignore", populate_by_name=True
    )

    db_url: str = "postgresql+psycopg://factory:factory@localhost:5432/factory"
    temporal_address: str = "localhost:7233"

    llm_base_url: str = "http://localhost:4000/v1"
    llm_api_key: str = ""
    # Plafond de requêtes concurrentes vers le backend LLM : 0 = illimité.
    # Les appels en excès patientent dans une file (sémaphore FIFO) avant émission.
    llm_max_concurrency: Annotated[int, Field(ge=0)] = 0
    # Parallélisme des unités LLM indépendantes d'une phase (fan-out interne :
    # lots de relecture, passes du juge, validations de variantes, pliages
    # d'arcs). Plafond PAR phase : chaque unité ouvre sa session DB — pointe ≈
    # `arc_concurrency × (1 + valeur)` côté traduction (pool : `db.engine`) ;
    # le plafond global de requêtes en vol vers le backend reste
    # `llm_max_concurrency`. Distinct de `llm_max_concurrency` : l'un
    # plafonne, l'autre lance (voir `factory.llm.parallel`).
    llm_phase_concurrency: Annotated[int, Field(ge=1)] = 4
    # Timeout maximal d'un appel LLM en secondes : borne read/write/pool du client
    # HTTP (la connexion reste bornée à 10 s, voir `httpx.Timeout` dans la passerelle).
    # Levier de transport, hors identité des appels (invariant 6) : sa modification
    # n'invalide aucune traduction. 600 s par défaut : aligné sur le `request_timeout`
    # des proxys OpenAI-compatibles courants ; en non-streaming la réponse n'arrive
    # qu'à la fin de la
    # génération, la borne doit donc couvrir les fenêtres les plus lentes.
    llm_timeout: Annotated[float, Field(gt=0)] = 600.0
    # Profondeur de retry par appel LLM et par modèle (tentatives successives
    # avant passage au modèle de repli du rôle) : `FACTORY_LLM_MAX_ATTEMPTS`.
    llm_max_attempts: Annotated[int, Field(ge=1, le=10)] = 2
    # Temporisation avant une nouvelle tentative, en secondes (double à chaque
    # essai) : `FACTORY_LLM_RETRY_BACKOFF`. Sans elle, les tentatives sont
    # rejouées à la milliseconde et une panne transitoire du backend (502,
    # changement de poids) épuise le budget de tentatives en une seconde — le
    # chapitre échoue alors que le backend était de nouveau disponible deux
    # secondes plus tard. Même esprit que le backoff d'activité Temporal
    # (`RETRY_POLICY`), mais dans l'exécuteur local. `0` = retry immédiat.
    # Levier de transport : son changement n'invalide aucune clé d'idempotence.
    llm_retry_backoff: Annotated[float, Field(ge=0)] = 2.0

    budget_usd: float = 100.0
    # Drapeau Batch API : la variable documentée partout (`.env.example`, plan
    # d'implémentation) est `FACTORY_BATCH` — sans alias, seuls
    # `FACTORY_BATCH_ENABLED` (jamais documenté) était écouté et le drapeau
    # posé dans `.env` était ignoré silencieusement (`extra="ignore"`).
    batch_enabled: bool = Field(default=False, validation_alias="FACTORY_BATCH")
    arc_concurrency: int = 2

    # Seconde chance sur les segments flaggés (décision de conception,
    # `docs/rapport.md` §6) : gate A/B, **off par défaut**. Le mécanisme ne
    # s'active que si ce réglage est posé (`FACTORY_SECOND_CHANCE=1`) **et** que
    # le rôle `second_chance_translator` est configuré dans `models.yaml` —
    # objectif : ablation mesurable (taux de flaggés résolus sans humain, coût
    # par segment accepté) avant toute activation par défaut.
    second_chance: bool = False

    # Juge multi-pass (C2.1) : passes indépendantes agrégées (majorité des
    # issues, score médian). Source unique des décomptes : les constantes de
    # `qa.judge` (`JUDGE_PASSES_DEFAULT` / `JUDGE_PASSES_REINFORCED`), importées
    # ici comme défauts. Le mode renforcé s'applique aux fenêtres à enjeu
    # (signal de difficulté C2.2 ou risques de scène) et ne doit pas dépasser le
    # nombre d'amorces distinctes de `qa.judge` (une amorce par passe).
    judge_passes: Annotated[int, Field(ge=1)] = JUDGE_PASSES_DEFAULT
    judge_passes_reinforced: Annotated[int, Field(ge=1)] = JUDGE_PASSES_REINFORCED

    # Webui (W1/W5) : cookies de session et durée de vie. `web_cookie_secure=True`
    # par défaut (HTTPS délégué au reverse proxy) ; les navigateurs acceptent
    # `Secure` sur `localhost` en dev.
    web_cookie_secure: bool = True
    web_session_ttl_hours: Annotated[int, Field(ge=1)] = 168

    artifacts_dir: Path = Path("artifacts")
    prompts_dir: Path = Path("prompts")
    models_file: Path = Path("models.yaml")
    # Archivage d'œuvre (W6.4) : copie du fichier source d'une œuvre archivée.
    archive_dir: Path = Path("archive")
    # Bundle d'interface : un fichier JSON par langue (`locales/en.json` est la
    # langue source, l'anglais). Les langues supplémentaires y sont écrites
    # après traduction par le modèle.
    locales_dir: Path = Path("locales")

    log_level: str = "INFO"
    default_target_language: str = "fr"

    @property
    def prompts_version(self) -> str:
        # Version figée des prompts (`prompts/{version}/`). Changer de version
        # change les clés d'idempotence : les résultats des anciennes versions ne
        # sont pas réutilisés (invariant 6) — c'est la voie normale pour éditer
        # un prompt (jamais une édition silencieuse de la version courante).
        return "v4"


@lru_cache
def get_settings() -> Settings:
    return Settings()
