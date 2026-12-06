"""Etat persistant d'une traduction de langue d'interface.

Le fichier `artifacts/i18n/<code>.state.json` est ecrit par la tache de fond
lancée par `POST /api/locales`. Il est lu par l'endpoint d'avancement
(`GET /api/locales/{code}/progress`) et par le bandeau temps reel
(`GET /api/live`) : ce module est le point d'acces unique a ce format.

La lecture est **best-effort** : un fichier absent, illisible ou mal forme est
ignore (l'appelant traite l'absence d'etat comme « inconnu »). Aucun contenu
sensible n'y est stocke : code, avancement, modele et cout uniquement.

Depuis la detection de couverture, l'etat porte aussi `source_digest`
(empreinte de contenu du bundle source au lancement), `mode` (`full` ou
`incremental`) et `missing` (nombre de cles manquantes traduites en mode
incremental). `source_digest` sert de **baseline** : une langue sans empreinte
(etat anterieur a cette evolution) n'est pas signalee comme perimee, et la
premiere traduction lancee apres l'evolution etablit la reference.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

#: Suffixe des fichiers d'etat, sous `artifacts_dir/i18n/`.
STATE_SUFFIX = ".state.json"


def state_dir(settings: Any) -> Path:
    """Repertoire des etats de traduction de langues."""
    return Path(settings.artifacts_dir) / "i18n"


def state_path(settings: Any, code: str) -> Path:
    """Chemin du fichier d'etat d'une langue."""
    return state_dir(settings) / f"{code}{STATE_SUFFIX}"


def read_state(path: Path) -> dict[str, Any]:
    """Lit un fichier d'etat ; retourne `{}` s'il est absent ou invalide."""
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def iter_states(settings: Any) -> list[dict[str, Any]]:
    """Etats connus, tries par code de langue (lecture best-effort)."""
    directory = state_dir(settings)
    if not directory.is_dir():
        return []
    try:
        paths = sorted(directory.glob(f"*{STATE_SUFFIX}"))
    except OSError:
        return []
    states: list[dict[str, Any]] = []
    for path in paths:
        state = read_state(path)
        if state:
            states.append(state)
    return states
