"""Configuration de l'application (pydantic-settings, préfixe FACTORY_)."""

from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FACTORY_", env_file=".env", extra="ignore")

    db_url: str = "postgresql+psycopg://factory:factory@localhost:5432/factory"
    temporal_address: str = "localhost:7233"

    llm_base_url: str = "http://localhost:4000/v1"
    llm_api_key: str = ""
    # Plafond de requêtes concurrentes vers le backend LLM : 0 = illimité.
    # Les appels en excès patientent dans une file (sémaphore FIFO) avant émission.
    llm_max_concurrency: Annotated[int, Field(ge=0)] = 0

    budget_usd: float = 100.0
    batch_enabled: bool = False
    arc_concurrency: int = 2

    artifacts_dir: Path = Path("artifacts")
    prompts_dir: Path = Path("prompts")
    models_file: Path = Path("models.yaml")

    log_level: str = "INFO"
    default_target_language: str = "fr"

    @property
    def prompts_version(self) -> str:
        return "v2"


@lru_cache
def get_settings() -> Settings:
    return Settings()
