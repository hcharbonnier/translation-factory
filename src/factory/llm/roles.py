"""Chargement de `models.yaml` : rôles → modèle + fallback.

Contrainte d'invariant : le rôle `judge` doit être d'une famille de modèles
différente du rôle `translator` (biais d'auto-préférence).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml


class RoleConfigError(ValueError):
    pass


@dataclass(frozen=True)
class RoleConfig:
    model: str
    fallback: str | None = None


@dataclass(frozen=True)
class ModelsConfig:
    version: int
    roles: dict[str, RoleConfig]

    def get(self, role: str) -> RoleConfig:
        try:
            return self.roles[role]
        except KeyError as exc:
            raise RoleConfigError(f"rôle inconnu : {role}") from exc


def _model_family(model: str) -> str:
    """Famille = premier segment de l'identifiant (`anthropic/claude-x` → `anthropic`)."""
    return model.split("/", 1)[0].lower()


def load_models(path: str | Path) -> ModelsConfig:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "roles" not in data:
        raise RoleConfigError(f"{path} : clé `roles` manquante")
    roles: dict[str, RoleConfig] = {}
    for name, spec in data["roles"].items():
        if not isinstance(spec, dict) or "model" not in spec:
            raise RoleConfigError(f"rôle `{name}` : `model` manquant")
        roles[str(name)] = RoleConfig(
            model=str(spec["model"]),
            fallback=spec.get("fallback"),
        )
    if (
        "translator" in roles
        and "judge" in roles
        and _model_family(roles["translator"].model) == _model_family(roles["judge"].model)
    ):
        raise RoleConfigError(
            "le juge doit être d'une famille de modèles différente du traducteur"
        )
    return ModelsConfig(version=int(data.get("version", 1)), roles=roles)
