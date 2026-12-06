"""Registre process-local des requetes LLM en vol (HUD du bandeau).

Portee assumee : le registre vit dans le processus qui l'importe. Le processus
web ne voit donc que les appels qu'il emet lui-meme (executeur local). Les
appels emis par un worker Temporal - autre processus - ne sont **pas** visibles
ici : aucune telemetrie inter-processus n'est inventee. Ce registre n'est qu'un
indicateur de charge ; les traces `llm_calls` restent la provenance.

Le contrat est defensif : `begin`, `set_request`, `set_call`, `end`, `get`,
`snapshot` et `completed_snapshot` ne levent jamais, meme si un nettoyage
concurrent echoue. Un appelant peut donc les utiliser autour du transport sans
jamais alterer le chemin d'appel.

Chaque entree porte un identifiant stable et, quand `llm_debug_payloads` est
actif, une copie assainie du corps de requete **reellement** emis. Les en-tetes
et les cles d'authentification ne sont jamais conserves. Debug desactive : la
requete n'est pas attachee (le compteur reste bon marche, aucun acces base).

Les entrees terminees restent un court instant dans un cache borne (20 entrees,
60 s) pour qu'un clic ouvre encore le detail d'un appel qui vient de finir ;
au-dela, l'API retombe sur la table persistee `llm_calls`.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

#: Cache des appels termines : borne stricte (clic qui course la fin de l'appel).
_COMPLETED_MAX = 20
_COMPLETED_TTL_S = 60.0

#: Phases d'un appel **en vol** (avant un statut terminal `ok`/`error`/`canceled`).
#: `queued` = en attente du plafond de concurrence ; `rate_limited` = en attente du
#: creneau de debit ; `running` = requete emise (ou sur le point de l'etre).
INFLIGHT_PHASES = frozenset({"queued", "rate_limited", "running"})

#: Noms de champs porteurs de credentials : jamais recopies dans un instantane.
_SECRET_KEYS = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "api_key",
        "api-key",
        "apikey",
        "x-api-key",
        "password",
        "secret",
    }
)


@dataclass(frozen=True)
class _Entry:
    id: str
    token: str
    role: str
    model: str
    run_id: str | None
    backend_id: str | None
    thinking: bool | None
    started_at: datetime
    started_monotonic: float
    debug_payloads: bool = False
    request_payload: dict[str, Any] | None = None
    request_bytes: int | None = None
    llm_call_id: int | None = None
    status: str = "queued"
    ended_at: datetime | None = None
    ended_monotonic: float | None = None


_LOCK = threading.Lock()
_ENTRIES: dict[str, _Entry] = {}
_COMPLETED: dict[str, _Entry] = {}


def sanitize_payload(value: Any, *, depth: int = 0) -> Any:
    """Copie profonde JSON-safe, sans champ d'authentification.

    Le corps construit par la passerelle ne porte deja ni cle ni en-tete ; ce
    filtre est une ceinture : un appelant fautif ne peut pas faire fuiter un
    credential dans l'instantané du HUD. Public : l'API l'applique aussi aux
    lignes persistees `llm_calls` (repli), qui peuvent provenir d'une version
    anterieure ou d'un autre processus.
    """
    if depth > 20:
        return "[tronque]"
    if isinstance(value, dict):
        clean: dict[str, Any] = {}
        for raw_key, raw_value in value.items():
            key = str(raw_key)
            if key.strip().lower() in _SECRET_KEYS:
                continue
            clean[key] = sanitize_payload(raw_value, depth=depth + 1)
        return clean
    if isinstance(value, (list, tuple)):
        return [sanitize_payload(item, depth=depth + 1) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _serialize(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _prune_completed(now: float) -> None:
    """Retire les entrees terminees trop vieilles ou au-dela de la borne."""
    stale = [
        key
        for key, entry in _COMPLETED.items()
        if entry.ended_monotonic is None
        or now - entry.ended_monotonic > _COMPLETED_TTL_S
    ]
    for key in stale:
        _COMPLETED.pop(key, None)
    while len(_COMPLETED) > _COMPLETED_MAX:
        oldest = next(iter(_COMPLETED))
        _COMPLETED.pop(oldest, None)


def begin(
    role: str,
    model: str,
    run_id: str | None = None,
    backend_id: str | None = None,
    thinking: bool | None = None,
    *,
    debug_payloads: bool = False,
) -> str:
    """Enregistre une requete en vol et renvoie son jeton (identifiant stable).

    Ne leve jamais : en cas d'echec interne, renvoie une chaine vide que `end`
    ignore sans bruit.
    """
    try:
        token = uuid.uuid4().hex
        entry = _Entry(
            id=token,
            token=token,
            role=str(role),
            model=str(model),
            run_id=None if run_id is None else str(run_id),
            backend_id=None if backend_id is None else str(backend_id),
            thinking=None if thinking is None else bool(thinking),
            started_at=datetime.now(UTC),
            started_monotonic=time.monotonic(),
            debug_payloads=bool(debug_payloads),
            status="queued",
        )
        with _LOCK:
            _ENTRIES[token] = entry
        return token
    except Exception:  # noqa: BLE001 - le HUD ne doit jamais casser un appel LLM
        return ""


def set_request(token: str, payload: dict[str, Any]) -> None:
    """Attache l'instantane assaini du corps **reellement** emis.

    Appele au point de transport commun, une fois par tentative reelle (repli de
    transport inclus : la derniere requete emise gagne). Sans effet si le jeton
    est inconnu, deja termine, ou si les payloads de debug sont desactives.
    """
    if not token:
        return
    try:
        clean = sanitize_payload(payload)
        if not isinstance(clean, dict):
            return
        size = len(_serialize(clean).encode("utf-8"))
        with _LOCK:
            entry = _ENTRIES.get(token)
            if entry is None or not entry.debug_payloads:
                return
            _ENTRIES[token] = replace(entry, request_payload=clean, request_bytes=size)
    except Exception:  # noqa: BLE001
        return


def set_phase(token: str, phase: str) -> None:
    """Met a jour la phase d'un appel en vol (`queued`, `rate_limited`, `running`).

    Defensif comme le reste du registre : ne leve jamais, ignore un jeton
    inconnu, une phase non reconnue ou une entree deja terminee (un statut
    terminal pose par `set_call` n'est jamais ecrase). Les statuts terminaux
    restent donc du ressort de `set_call` / `end`.
    """
    if not token or not isinstance(phase, str) or phase not in INFLIGHT_PHASES:
        return
    try:
        with _LOCK:
            entry = _ENTRIES.get(token)
            if entry is None or entry.status not in INFLIGHT_PHASES:
                return
            _ENTRIES[token] = replace(entry, status=phase)
    except Exception:  # noqa: BLE001
        return


def set_call(token: str, llm_call_id: int | None, status: str) -> None:
    """Rattache l'identifiant `llm_calls` et le statut final a l'entree."""
    if not token:
        return
    try:
        with _LOCK:
            entry = _ENTRIES.get(token)
            if entry is None:
                return
            _ENTRIES[token] = replace(
                entry,
                llm_call_id=None if llm_call_id is None else int(llm_call_id),
                status=str(status),
            )
    except Exception:  # noqa: BLE001
        return


def end(token: str) -> None:
    """Retire une requete du registre (idempotent, jamais d'exception).

    L'entree rejoint le cache borne des appels termines : un clic qui suit la
    fin peut encore ouvrir le detail sans requete base.
    """
    if not token:
        return
    try:
        now = time.monotonic()
        with _LOCK:
            entry = _ENTRIES.pop(token, None)
            if entry is None:
                return
            finished = replace(
                entry,
                status="ok" if entry.status in INFLIGHT_PHASES else entry.status,
                ended_at=datetime.now(UTC),
                ended_monotonic=now,
            )
            _COMPLETED[finished.id] = finished
            _prune_completed(now)
    except Exception:  # noqa: BLE001
        return


def get(call_id: str) -> dict[str, Any] | None:
    """Instantane d'une entree (en vol ou recemment terminee), ou `None`.

    Aucun acces base : la requete n'est attachee que si le debug etait actif au
    debut de l'appel.
    """
    if not call_id:
        return None
    try:
        with _LOCK:
            entry = _ENTRIES.get(call_id) or _COMPLETED.get(call_id)
        if entry is None:
            return None
        if entry.ended_monotonic is not None:
            elapsed = max(0, int((entry.ended_monotonic - entry.started_monotonic) * 1000))
        else:
            elapsed = max(0, int((time.monotonic() - entry.started_monotonic) * 1000))
        return {
            "id": entry.id,
            "role": entry.role,
            "model": entry.model,
            "run_id": entry.run_id,
            "backend_id": entry.backend_id,
            "thinking": entry.thinking,
            "status": entry.status,
            "started_at": entry.started_at.isoformat(),
            "elapsed_ms": elapsed,
            "debug_payloads": entry.debug_payloads,
            "request_payload": entry.request_payload,
            "request_bytes": entry.request_bytes,
            "llm_call_id": entry.llm_call_id,
        }
    except Exception:  # noqa: BLE001
        return None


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
                "id": entry.id,
                "role": entry.role,
                "model": entry.model,
                "run_id": entry.run_id,
                "backend_id": entry.backend_id,
                "thinking": entry.thinking,
                "status": entry.status,
                "started_at": entry.started_at.isoformat(),
                "elapsed_ms": max(0, int((now - entry.started_monotonic) * 1000)),
                "llm_call_id": entry.llm_call_id,
            }
            for entry in entries
        ]
        return rows
    except Exception:  # noqa: BLE001
        return []


def completed_snapshot() -> list[dict[str, Any]]:
    """Copie triee (plus recente d'abord) des appels recemment termines.

    Meme forme que `snapshot`, mais le statut est terminal (`ok`, `error`,
    `canceled`) et `elapsed_ms` est fige a la fin (`ended - started`). La liste
    est bornee par le cache des termines (20 entrees, TTL 60 s) et ne porte ni
    payload ni secret : uniquement les metadonnees de suivi.
    """
    try:
        now = time.monotonic()
        with _LOCK:
            _prune_completed(now)
            entries = sorted(
                _COMPLETED.values(),
                key=lambda entry: (
                    entry.ended_monotonic
                    if entry.ended_monotonic is not None
                    else entry.started_monotonic
                ),
                reverse=True,
            )
        rows: list[dict[str, Any]] = []
        for entry in entries:
            ended = (
                entry.ended_monotonic
                if entry.ended_monotonic is not None
                else entry.started_monotonic
            )
            rows.append(
                {
                    "id": entry.id,
                    "role": entry.role,
                    "model": entry.model,
                    "run_id": entry.run_id,
                    "backend_id": entry.backend_id,
                    "thinking": entry.thinking,
                    "status": entry.status,
                    "started_at": entry.started_at.isoformat(),
                    "elapsed_ms": max(0, int((ended - entry.started_monotonic) * 1000)),
                    "llm_call_id": entry.llm_call_id,
                }
            )
        return rows
    except Exception:  # noqa: BLE001
        return []


def clear() -> None:
    """Vide le registre (tests unitaires uniquement)."""
    with _LOCK:
        _ENTRIES.clear()
        _COMPLETED.clear()
