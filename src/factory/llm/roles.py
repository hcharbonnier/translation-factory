"""Chargement de `models.yaml` : rôles → modèle + fallback + raisonnement + plafonds.

Gestion du raisonnement (modèles hybrides type Qwen3), par rôle :
- `thinking: true|false` — pensée activée / coupée pour les appels du rôle
  (s'applique au modèle principal ET au repli) ;
- `reasoning_effort: low | mid | high | xhigh` — effort de raisonnement ; posé
  sans `thinking`, il vaut `thinking: true` ; `thinking: false` +
  `reasoning_effort` est refusé au chargement ;
- `max_token: <entier > 0>` — plafond de tokens de sortie (champ `max_tokens`
  de la requête) ; absent : aucun plafond envoyé au backend.

Contrainte d'invariant (non bloquante) : le rôle `judge` devrait être d'une
famille de modèles différente du rôle `translator` (biais d'auto-préférence).
Un conflit ne lève pas d'erreur — la passerelle émet un avertissement CLI
(`family_conflict`, non bloquant) : un seul modèle pour tous les rôles reste
acceptable en dev/test.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

REASONING_EFFORTS: tuple[str, ...] = ("low", "mid", "high", "xhigh")


class RoleConfigError(ValueError):
    pass


@dataclass(frozen=True)
class RoleConfig:
    model: str
    fallback: str | None = None
    thinking: bool | None = None
    reasoning_effort: str | None = None
    max_token: int | None = None

    @property
    def spec(self) -> str:
        """Identifiant effectif du rôle : modèle + réglages de comportement.

        Pour les clés d'idempotence et la provenance (invariant 6) : changer
        `thinking`/`reasoning_effort`/`max_token` change l'identifiant → les
        segments déjà traités par le rôle sont invalidés et re-traités, comme
        dans un build. Sans réglage : identique à `model` (rétro-compatibilité).

        Chaque composant ne figure que s'il change la requête : `thinking:on`
        quand il est posé (ou qu'un `reasoning_effort` l'implique), jamais pour
        un rôle qui n'envoie aucun levier de raisonnement.
        """
        parts = [self.model]
        if self.thinking is not None or self.reasoning_effort is not None:
            parts.append(f"thinking:{'off' if self.thinking is False else 'on'}")
        if self.reasoning_effort is not None:
            parts.append(f"effort:{self.reasoning_effort}")
        if self.max_token is not None:
            parts.append(f"max_token:{self.max_token}")
        return "|".join(parts)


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
    for name, raw in data["roles"].items():
        if not isinstance(raw, dict) or "model" not in raw:
            raise RoleConfigError(f"rôle `{name}` : `model` manquant")
        roles[str(name)] = _load_role(str(name), raw)
    return ModelsConfig(version=int(data.get("version", 1)), roles=roles)


def _load_role(name: str, raw: dict[Any, Any]) -> RoleConfig:
    if "level" in raw:
        raise RoleConfigError(f"rôle `{name}` : la clé `level` a été renommée `reasoning_effort`")
    thinking = raw.get("thinking")
    if thinking is not None and not isinstance(thinking, bool):
        raise RoleConfigError(f"rôle `{name}` : `thinking` doit être un booléen (true/false)")
    effort = raw.get("reasoning_effort")
    if effort is not None:
        if not isinstance(effort, str) or effort not in REASONING_EFFORTS:
            raise RoleConfigError(
                f"rôle `{name}` : `reasoning_effort` invalide : {effort!r} "
                f"(attendu : {', '.join(REASONING_EFFORTS)})"
            )
        if thinking is False:
            raise RoleConfigError(f"rôle `{name}` : `reasoning_effort` requiert `thinking: true`")
    max_token = raw.get("max_token")
    # bool est un sous-type d'int en Python : l'exclure explicitement.
    if (
        max_token is not None
        and (isinstance(max_token, bool) or not isinstance(max_token, int) or max_token <= 0)
    ):
        raise RoleConfigError(f"rôle `{name}` : `max_token` doit être un entier > 0")
    return RoleConfig(
        model=str(raw["model"]),
        fallback=raw.get("fallback"),
        thinking=thinking,
        reasoning_effort=effort,
        max_token=max_token,
    )
