"""Chargement de `models.yaml` : rôles → modèle + fallback.

Contrainte d'invariant (non bloquante) : le rôle `judge` devrait être d'une
famille de modèles différente du rôle `translator` (biais d'auto-préférence).
Un conflit ne lève pas d'erreur — la passerelle émet un avertissement CLI
(`family_conflict`, non bloquant) : un seul modèle pour tous les rôles reste
acceptable en dev/test.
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


def family_conflict(models: ModelsConfig) -> str | None:
    """Message d'avertissement si le juge partage la famille du traducteur.

    Invariant 5 (biais d'auto-préférence) : le juge devrait être d'une autre
    famille de modèles que le traducteur. Non bloquant — c'est un avertissement
    (CLI), pas une erreur : un seul modèle pour tous les rôles est acceptable en
    dev/test où l'on valide le pipeline, pas la qualité.
    """
    translator = models.roles.get("translator")
    judge = models.roles.get("judge")
    if translator is None or judge is None:
        return None
    if _model_family(translator.model) == _model_family(judge.model):
        return (
            f"juge ({judge.model}) et traducteur ({translator.model}) partagent la même "
            "famille de modèles — risque de biais d'auto-préférence (invariant 5)"
        )
    return None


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
    return ModelsConfig(version=int(data.get("version", 1)), roles=roles)
