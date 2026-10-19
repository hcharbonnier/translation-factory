"""Plafond de concurrence LLM (`FACTORY_LLM_MAX_CONCURRENCY`).

La passerelle borne les appels en vol par un sémaphore (0 = illimité). Par défaut
`build_gateway` en dérive un **par passerelle** ; le partage global entre jobs est
porté par le gestionnaire (`JobManager.llm_limiter`, parité worker Temporal).
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import async_sessionmaker

from factory.config import get_settings
from factory.llm.factory import build_gateway
from tests.helpers import default_models


async def test_build_gateway_derives_limiter_from_settings(engine, tmp_path) -> None:
    settings = get_settings().model_copy(
        update={"llm_max_concurrency": 2, "artifacts_dir": tmp_path}
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    models = default_models()
    first = build_gateway(settings, models, sessions, run_id="r1")
    second = build_gateway(settings, models, sessions, run_id="r2")
    assert first.limiter is not None
    assert second.limiter is not None
    # Dérivé par passerelle : le partage global est du ressort de l'appelant.
    assert first.limiter is not second.limiter


async def test_build_gateway_without_cap_has_no_limiter(engine, tmp_path) -> None:
    settings = get_settings().model_copy(
        update={"llm_max_concurrency": 0, "artifacts_dir": tmp_path}
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    gateway = build_gateway(settings, default_models(), sessions, run_id="r1")
    assert gateway.limiter is None
