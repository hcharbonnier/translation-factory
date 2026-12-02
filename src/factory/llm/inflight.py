"""Registre process-local des requetes LLM en vol (HUD du bandeau).

Portee assumee : le registre vit dans le processus qui l'importe. Le processus
web ne voit donc que les appels qu'il emet lui-meme (executeur local). Les
appels emis par un worker Temporal - autre processus - ne sont **pas** visibles
ici : aucune telemetrie inter-processus n'est inventee. Ce registre n'est qu'un
indicateur de charge ; les traces `llm_calls` restent la provenance.

Le contrat est defensif : `begin`, `end` et `snapshot` ne levent jamais, meme si
un nettoyage concurrent echoue. Un appelant peut donc les utiliser autour du
transport sans jamais alterer le chemin d'appel.
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any


@dataclass(frozen=True)
class _Entry:
    token: str
    role: str
    model: str
    run_id: str | None
    backend_id: str | None
    thinking: bool | None
    started_at: datetime
    started_monotonic: float


_LOCK = threading.Lock()
_ENTRIES: dict[str, _Entry] = {}


def begin(
    role: str,
    model: str,
    run_id: str | None = None,
    backend_id: str | None = None,
    thinking: bool | None = None,
) -> str:
    """Enregistre une requete en vol et renvoie son jeton.

    Ne leve jamais : en cas d'echec interne, renvoie une chaine vide que `end`
    ignore sans bruit.
    """
    try:
        token = uuid.uuid4().hex
        entry = _Entry(
            token=token,
            role=str(role),
            model=str(model),
            run_id=None if run_id is None else str(run_id),
            backend_id=None if backend_id is None else str(backend_id),
            thinking=None if thinking is None else bool(thinking),
            started_at=datetime.now(UTC),
            started_monotonic=time.monotonic(),
        )
        with _LOCK:
            _ENTRIES[token] = entry
        return token
    except Exception:  # noqa: BLE001 - le HUD ne doit jamais casser un appel LLM
        return ""


def end(token: str) -> None:
    """Retire une requete du registre (idempotent, jamais d'exception)."""
    if not token:
        return
    try:
        with _LOCK:
            _ENTRIES.pop(token, None)
    except Exception:  # noqa: BLE001
        return


def snapshot() -> list[dict[str, Any]]:
    """Copie triee (plus recente d'abord) des requetes en vol.

    `started_at` est une chaine ISO 8601 UTC et `elapsed_ms` un entier positif :
    le resultat est directement serialisable par l'API, sans secret ni prompt.
    """
    try:
        now = time.monotonic()
        with _LOCK:
            entries = sorted(
                _ENTRIES.values(), key=lambda entry: entry.started_monotonic, reverse=True
            )
        rows: list[dict[str, Any]] = [
            {
                "role": entry.role,
                "model": entry.model,
                "run_id": entry.run_id,
                "backend_id": entry.backend_id,
                "thinking": entry.thinking,
                "started_at": entry.started_at.isoformat(),
                "elapsed_ms": max(0, int((now - entry.started_monotonic) * 1000)),
            }
            for entry in entries
        ]
        return rows
    except Exception:  # noqa: BLE001
        return []


def clear() -> None:
    """Vide le registre (tests unitaires uniquement)."""
    with _LOCK:
        _ENTRIES.clear()
