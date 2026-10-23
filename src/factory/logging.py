"""Journalisation du backend : les logs partent vers la console standard (stdout).

Dans un conteneur, stdout est la seule console observable (`docker logs`,
`docker compose logs`, `scripts/deploy.sh`) : `configure_logging` branche la
racine de la hiérarchie `logging` sur `sys.stdout`, au niveau
`FACTORY_LOG_LEVEL` (`Settings.log_level`, `INFO` par défaut). Appelé au
démarrage de `web`, `worker` et `migrate`, il rend visibles les logs
applicatifs (`factory.*`), Temporal (`temporalio.*`) et alembic.

uvicorn est lancé avec `log_config=None` (`cli.web`) : sans configuration
propre, ses loggers (`uvicorn.error`, `uvicorn.access`) n'ont pas de handler et
remontent à la racine — ses lignes d'accès et de démarrage suivent donc le même
chemin, le même format et le même flux que le reste du backend.
"""

from __future__ import annotations

import logging
import sys

# Noms acceptés pour `FACTORY_LOG_LEVEL` (`warn`/`fatal` tolérés) : une valeur
# inconnue est refusée au démarrage plutôt qu'assimilée silencieusement à INFO.
_LEVELS = frozenset({"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"})
_ALIASES = {"WARN": "WARNING", "FATAL": "CRITICAL"}

_FORMAT = "%(asctime)s %(levelname)s %(name)s : %(message)s"
_DATEFMT = "%Y-%m-%d %H:%M:%S"
# Marqueur posé sur notre handler : idempotence sans dépendre de `sys.stdout`
# (remplacé par la capture pytest) et sans écraser les handlers tiers.
_MARKER = "_factory_stdout"


def _canonical_level(level: str) -> str:
    name = _ALIASES.get(level.upper(), level.upper())
    if name not in _LEVELS:
        raise ValueError(
            f"FACTORY_LOG_LEVEL invalide : {level!r} (attendu : CRITICAL | ERROR | WARNING | INFO | DEBUG)"
        )
    return name


def configure_logging(level: str) -> None:
    """Branche la racine sur stdout au niveau donné — idempotent, sans doublon.

    Un second appel réutilise le handler déjà posé (aucune ligne en double) et
    applique le niveau courant ; les handlers tiers déjà présents sont conservés
    et les loggers existants ne sont pas reconfigurés.
    """
    name = _canonical_level(level)
    root = logging.getLogger()
    if not any(bool(getattr(h, _MARKER, False)) for h in root.handlers):
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter(_FORMAT, _DATEFMT))
        setattr(handler, _MARKER, True)
        root.addHandler(handler)
    root.setLevel(name)
