"""Chargement de `models.yaml` : rôles → modèle + fallback + raisonnement + plafonds.

Gestion du raisonnement (modèles hybrides type Qwen3), par rôle :
- `thinking: true|false` — pensée activée / coupée pour les appels du rôle
  (s'applique au modèle principal ET au repli) ;
- `reasoning_effort: low | mid | high | xhigh` — effort de raisonnement ; posé
  sans `thinking`, il vaut `thinking: true` ; `thinking: false` +
  `reasoning_effort` est refusé au chargement ;
- `effort_ladder: [paliers…]` — échelle d'escalade des fenêtres difficiles
  (`escalate_effort`) : liste strictement croissante d'au moins 2 paliers de
  `REASONING_EFFORTS`, défaut `[low, mid, high, xhigh]` ; l'escalade vise
  l'avant-dernier palier puis le dernier. La famille Qwen3 (chat templates
  low/medium/xhigh, « high » parfois refusé) utilise `[low, mid, xhigh]` ;
- `max_token: <entier > 0>` — plafond de tokens de sortie des appels du rôle
  (champ `max_tokens` de la requête) ; absent : aucun plafond envoyé au backend ;
- `output_mode: tool_call | json_schema | auto` — transport de la sortie
  structurée : function calling (`tools` + `tool_choice`) ou réponse JSON
  contrainte (`response_format: json_schema`), même schéma strict dans les deux
  cas. `auto` tente `json_schema` et se replie sur `tool_call` si le backend
  refuse le champ `response_format`. Défaut : `tool_call` (historique) — un
  modèle qui ne sait pas émettre de *tool call* écrit l'appel en texte, **boucle
  sans s'arrêter** et sature le contexte du backend (invariant 4 : la sortie
  structurée doit être *fiable*, pas seulement contrainte).

Ces réglages sont **portés par le rôle**, pas par le backend : la passerelle
les émet dans les deux vocabulaires de raisonnement (voir
`gateway.reasoning_params`) — `metadata.enable_thinking` pour l'inférence
locale, `reasoning` (objet unifié) pour OpenRouter — afin que `thinking: false`
soit réellement opérant quel que soit le backend. Un endpoint qui **exige** le
raisonnement (OpenRouter : « Reasoning is mandatory ») voit la requête relâchée
plutôt que l'appel échouer (dégradation de livraison, `gateway.ReasoningMandatory`).

Contrainte d'invariant (non bloquante) : le rôle `judge` devrait être d'une
famille de modèles différente du rôle `translator` (biais d'auto-préférence).
Un conflit ne lève pas d'erreur — la passerelle émet un avertissement CLI
(`family_conflicts`, non bloquant) : un seul modèle pour tous les rôles reste
acceptable en dev/test. Le garde-fou couvre aussi `reviewer` vs `analyst`
(auto-relecture de la bible par la pré-passe), voir `family_conflicts`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import yaml

#: Rôle de la « seconde chance » : re-traduction guidée des segments flaggés avec
#: un modèle dédié, plus fort, avant publication (décision de conception,
#: `docs/rapport.md` §6). Court, sans collision avec `reviewer` (relecture de la
#: nomenclature de pré-passe). Son `spec` entre dans les clés d'idempotence
#: `second_chance_key` (`translation/repair.py`) et il est journalisé tel quel
#: dans `llm_calls.role`.
SECOND_CHANCE_ROLE = "second_chance_translator"

REASONING_EFFORTS: tuple[str, ...] = ("low", "mid", "high", "xhigh")

#: Transports de sortie structurée (invariant 4 : « sortie structurée en JSON schema »).
#:
#: - `tool_call` — function calling (`tools` + `tool_choice`) : la réponse revient dans
#:   `tool_calls[*].function.arguments`. Exige que le modèle sache émettre un *tool call*.
#: - `json_schema` — réponse JSON contrainte (`response_format: json_schema`) : le backend
#:   contraint le décodeur au **même** schéma strict et rend le JSON dans `content`.
#:   N'exige aucun *tool call* — un modèle qui écrit l'appel en texte et boucle sans
#:   s'arrêter (mesuré sur le rôle `judge`) reste utilisable.
#: - `auto` — `json_schema` d'abord, repli automatique sur `tool_call` si le backend
#:   refuse le champ `response_format` (dégradation de livraison, pas de contrat).
OUTPUT_MODES: tuple[str, ...] = ("tool_call", "json_schema", "auto")

#: Transport par défaut : function calling (comportement historique).
DEFAULT_OUTPUT_MODE = "tool_call"

# Échelle d'escalade par défaut (comportement historique de `escalate_effort`) :
# une fenêtre difficile vise `high`, puis `xhigh`. Configurable par rôle via
# `effort_ladder` (models.yaml) — voir `escalate_effort`.
DEFAULT_EFFORT_LADDER: tuple[str, ...] = ("low", "mid", "high", "xhigh")


class RoleConfigError(ValueError):
    pass


@dataclass(frozen=True)
class ModelPrice:
    """Tarif d'un modèle : USD par million de tokens (entrées / sorties).

    Levier de coût uniquement (comme le timeout) : sa modification ne change ni
    les requêtes, ni les clés d'idempotence, ni le `context_hash` (invariant 6).
    Les tokens de raisonnement sont comptés dans les sorties, les tokens en cache
    dans les entrées (facturation fournisseur usuelle).
    """

    input_per_mtok: float
    output_per_mtok: float


@dataclass(frozen=True)
class RoleConfig:
    model: str
    fallback: str | None = None
    thinking: bool | None = None
    reasoning_effort: str | None = None
    max_token: int | None = None
    effort_ladder: tuple[str, ...] = DEFAULT_EFFORT_LADDER
    output_mode: str = DEFAULT_OUTPUT_MODE

    @property
    def spec(self) -> str:
        """Identifiant effectif du rôle : modèle + réglages de comportement.

        Pour les clés d'idempotence et la provenance (invariant 6) : changer
        `thinking`/`reasoning_effort`/`max_token`/`output_mode` change l'identifiant
        → les segments déjà traités par le rôle sont invalidés et re-traités, comme
        dans un build. Sans réglage : identique à `model` (rétro-compatibilité).

        Chaque composant ne figure que s'il change la requête : `thinking:on`
        quand il est posé (ou qu'un `reasoning_effort` l'implique), jamais pour un
        rôle qui n'envoie aucun levier de raisonnement. `effort_ladder` est
        exclu : il pilote l'escalade des fenêtres difficiles, pas la requête.

        `output_mode` n'est mentionné que s'il diffère du défaut (`tool_call`) :
        le transport de la sortie structurée fait partie du contrat de la requête
        (même schéma, contrainte de décodage différente). Le repli automatique
        `auto → tool_call`, lui, est une dégradation de livraison (comme le
        timeout) : il n'entre pas dans le `spec`.
        """
        parts = [self.model]
        if self.thinking is not None or self.reasoning_effort is not None:
            parts.append(f"thinking:{'off' if self.thinking is False else 'on'}")
        if self.reasoning_effort is not None:
            parts.append(f"effort:{self.reasoning_effort}")
        if self.max_token is not None:
            parts.append(f"max_token:{self.max_token}")
        if self.output_mode != DEFAULT_OUTPUT_MODE:
            parts.append(f"output:{self.output_mode}")
        return "|".join(parts)


@dataclass(frozen=True)
class ModelsConfig:
    version: int
    roles: dict[str, RoleConfig]
    prices: dict[str, ModelPrice] = field(default_factory=dict)

    def get(self, role: str) -> RoleConfig:
        try:
            return self.roles[role]
        except KeyError as exc:
            raise RoleConfigError(f"rôle inconnu : {role}") from exc

    def price(self, model: str) -> ModelPrice | None:
        """Tarif du modèle, ou `None` si non tarifé (coût 0.0 + avertissement)."""
        return self.prices.get(model)


def without_thinking(cfg: RoleConfig) -> RoleConfig:
    """Config du rôle avec la **pensée coupée** — variante de repli d'un appel.

    Le remède d'une boucle de trace de raisonnement (invariant 4 : la sortie
    structurée doit être *fiable*) : la même question, posée sans trace. Le
    `spec` change (`thinking:off`) : le repli porte donc **sa propre clé
    d'idempotence** (invariant 6) — c'est un *appel différent*, pas un rejeu.

    L'effort est retiré avec la pensée : la combinaison `thinking: false` +
    `reasoning_effort` est refusée au chargement de `models.yaml`, elle ne peut
    pas être introduite par un repli.
    """
    return replace(cfg, thinking=False, reasoning_effort=None)


def escalate_effort(role: RoleConfig) -> tuple[RoleConfig, str | None]:
    """Escalade l'effort de raisonnement d'un rôle pour une fenêtre difficile (C2.2).

    L'échelle est celle du rôle (`effort_ladder` de models.yaml, défaut
    `low → mid → high → xhigh`) : la fenêtre difficile vise l'avant-dernier palier
    du ladder, la suivante le dernier. Avec le défaut, cela reproduit exactement
    l'échelle historique `None`/`low`/`mid` → `high`, `high` → `xhigh`. Un ladder
    sans « high » (famille Qwen3 : chat templates low/medium/xhigh, où « high »
    peut être refusé en 4xx) évite donc de cibler un palier que le backend
    refuserait — ex. `[low, mid, xhigh]` donne `low → mid → xhigh`.
    `thinking: false` explicite est un kill-switch opérateur : aucune escalade,
    on ne réactive pas la pensée derrière son dos. Retourne la config escaladée
    (`replace` : le spec change, invariant 6) et l'effort à passer à l'appel via
    `gateway.complete(reasoning_effort=...)` ; `(role, None)` s'il n'y a rien à
    faire.
    """
    if role.thinking is False:
        return role, None
    target = _next_effort(role.reasoning_effort, role.effort_ladder)
    if target is None:
        return role, None
    return replace(role, reasoning_effort=target), target


def _next_effort(current: str | None, ladder: tuple[str, ...]) -> str | None:
    """Palier suivant sur l'échelle `ladder` : avant-dernier, puis dernier.

    `current=None` (effort non réglé) est traité sous le premier palier ;
    `None` en retour = sommet atteint, rien à escalader.
    """
    rank = REASONING_EFFORTS.index
    hard, top = ladder[-2], ladder[-1]
    if current is None or rank(current) < rank(hard):
        return hard
    if rank(current) < rank(top):
        return top
    return None


#: Longueur minimale d'une famille pour que la règle « la famille de base est le
#: suffixe du nom dérivé » s'applique. En dessous, les faux positifs sont
#: fréquents (« o », famille de « o3-mini », ne doit pas être confondu avec
#: « code »).
_MIN_FAMILY_LEN = 3


def _model_family(model: str) -> str:
    """Famille = préfixe alphabétique du nom de modèle (`unsloth/qwen3.8-27b` → `qwen`).

    Le préfixe éventuel (fournisseur) est retiré, puis le premier jeton
    alphabétique est pris : `qwen3.6-35b-a3b` et `unsloth/qwen3.8-27b` partagent
    la famille `qwen` — un simple split sur « / » ne les départageait pas
    (invariant 5 : le conflit de famille juge/traducteur passait inaperçu).
    Les dérivés d'une famille de base sont départagés par `_same_family`.
    """
    name = model.rsplit("/", 1)[-1].lower()
    match = re.match(r"[a-z]+", name)
    return match.group(0) if match else name


def _same_family(first: str, second: str) -> bool:
    """Deux noms de modèle appartiennent-ils à la même famille ?

    - familles identiques (`qwen` vs `qwen`) ;
    - famille dérivée : la famille de base apparaît dans le nom dérivé —
      `translategemma` (de `gemma`), `chatglm` (de `glm`). La règle est
      l'inclusion, avec une longueur minimale de trois caractères pour écarter
      les jetons d'une lettre (« o » de « o3-mini », qui serait sinon confondu
      avec « code »).

    Limite connue : la règle est textuelle — un dérivé qui ne reprend pas le
    nom de sa famille de base (`mixtral`, `ministral` pour `mistral`) n'est pas
    détecté. Le prix à payer par ailleurs : un faux positif possible sur les
    préfixes de nommage (« code » dans « codellama », qui est en réalité un
    dérivé Llama). Le garde-fou est un avertissement non bloquant : mieux vaut
    un avertissement superflu qu'un conflit de famille non vu (biais
    d'auto-préférence, invariant 5).
    """
    if first == second:
        return True
    short, long = (first, second) if len(first) <= len(second) else (second, first)
    return len(short) >= _MIN_FAMILY_LEN and short in long


#: Préfixes de marque retirés avant comparaison : le même modèle peut être
#: orthographié différemment selon les backends (`NVIDIA-Nemotron-…`,
#: `nemotron-…`, `nvidia/nemotron-…`) — `_model_family` n'en extrait que le
#: premier jeton alphabétique (`nvidia` vs `nemotron`) et la comparaison brute
#: des noms ne voit pas l'égalité, ce qui laissait passer en force les
#: contraintes bloquantes de la seconde chance.
_VENDOR_PREFIXES: tuple[str, ...] = ("nvidia-",)


def _normalized_model_name(model: str) -> str:
    """Nom de modèle normalisé : préfixe fournisseur retiré, puis préfixes de
    marque connus retirés, en minuscules (`NVIDIA-Nemotron-3.5-…` et
    `nemotron-3.5-…` partagent la même racine)."""
    name = model.rsplit("/", 1)[-1].lower()
    for prefix in _VENDOR_PREFIXES:
        if name.startswith(prefix):
            name = name[len(prefix) :]
            break
    return name


def _same_model_name(first: str, second: str) -> bool:
    """Deux écritures désignent-elles le même modèle ? (égalité stricte ou racine normalisée)"""
    return first == second or _normalized_model_name(first) == _normalized_model_name(second)


def _second_chance_family(model: str) -> str:
    """Famille d'un modèle pour les contraintes de seconde chance : la
    normalisation retire les préfixes de marque avant d'extraire la famille
    (`NVIDIA-Nemotron-…` → famille `nemotron`, comme `nemotron-…`)."""
    return _model_family(_normalized_model_name(model))


@dataclass(frozen=True)
class FamilyConflict:
    """Conflit de famille détecté par le garde-fou (invariant 5)."""

    kind: str
    message: str


def family_conflicts(models: ModelsConfig) -> list[FamilyConflict]:
    """Conflits de famille détectés dans la configuration (garde-fou non bloquant).

    Deux paires sont surveillées, dans l'ordre d'importance :

    1. `judge` vs `translator` — **invariant 5** (biais d'auto-préférence) : le
       juge de la traduction doit être d'une autre famille que le traducteur ;
    2. `reviewer` vs `analyst` — la relecture de la nomenclature relit les
       décisions produites par l'analyste : même famille = auto-relecture de la
       bible (le modèle juge ses propres propositions).

    Le second garde-fou n'est pas bloquant : le regroupement O7 (un seul
    « écrivain » pour la scène, la traduction **et** la relecture) est un choix
    documenté (`docs/rapport.md` §6) ; l'avertissement rend
    la limite visible sans contredire ce choix.
    """
    conflicts: list[FamilyConflict] = []
    translator = models.roles.get("translator")
    judge = models.roles.get("judge")
    if (
        translator is not None
        and judge is not None
        and _same_family(_model_family(translator.model), _model_family(judge.model))
    ):
        conflicts.append(
            FamilyConflict(
                kind="judge-translator",
                message=(
                    f"juge ({judge.model}) et traducteur ({translator.model}) partagent la même "
                    "famille de modèles — risque de biais d'auto-préférence (invariant 5)"
                ),
            )
        )
    analyst = models.roles.get("analyst")
    reviewer = models.roles.get("reviewer")
    if (
        analyst is not None
        and reviewer is not None
        and _same_family(_model_family(analyst.model), _model_family(reviewer.model))
    ):
        conflicts.append(
            FamilyConflict(
                kind="reviewer-analyst",
                message=(
                    f"relecteur ({reviewer.model}) et analyste ({analyst.model}) partagent la "
                    "même famille de modèles : la relecture de la nomenclature relit les "
                    "décisions produites par le même modèle (auto-relecture de la bible) ; "
                    "choix documenté dans docs/rapport.md §6, garde-fou "
                    "signalé pour que la limite reste visible"
                ),
            )
        )
    conflicts.extend(_second_chance_conflicts(models))
    return conflicts


def _second_chance_conflicts(models: ModelsConfig) -> list[FamilyConflict]:
    """Vérifications du rôle de seconde chance (`SECOND_CHANCE_ROLE`).

    Contraintes de conception (seconde chance sur les segments flaggés) :
    `model` ≠ modèle du traducteur, `model` ≠ repli de disponibilité du
    traducteur (le fallback n'est jamais un vote de qualité), et famille du
    modèle ≠ famille du juge **et** ≠ famille du traducteur (invariant 5 — biais
    d'auto-préférence ; une seconde chance de la famille de l'écrivain ne
    « seconde » rien).

    Même régime que les autres garde-fous de cette fonction : **rapporté** (les
    modèles effectifs — après la surcharge dev/test du fichier `.env` — peuvent
    diverger de la config versionnée sans être bloqués). Sur la config
    versionnée, ces mêmes contraintes sont **bloquantes** au chargement
    (`load_models` → `RoleConfigError`) : le rôle est nouveau, aucune
    compatibilité n'est cassée.
    """
    second = models.roles.get(SECOND_CHANCE_ROLE)
    if second is None:
        return []
    conflicts: list[FamilyConflict] = []
    translator = models.roles.get("translator")
    if translator is not None:
        if _same_model_name(second.model, translator.model):
            conflicts.append(
                FamilyConflict(
                    kind="second-change-translator",
                    message=(
                        f"seconde chance ({second.model}) = modèle du traducteur : ce n'est pas "
                        "une seconde chance mais un rejeu de la même traduction"
                    ),
                )
            )
        if translator.fallback is not None and _same_model_name(second.model, translator.fallback):
            conflicts.append(
                FamilyConflict(
                    kind="second-change-fallback",
                    message=(
                        f"seconde chance ({second.model}) = repli de disponibilité du traducteur : "
                        "le fallback n'est jamais un vote de qualité, ne pas l'utiliser "
                        "comme seconde chance"
                    ),
                )
            )
        if _same_family(_second_chance_family(second.model), _second_chance_family(translator.model)):
            conflicts.append(
                FamilyConflict(
                    kind="second-change-translator-family",
                    message=(
                        f"seconde chance ({second.model}) et traducteur ({translator.model}) "
                        "partagent la même famille de modèles : la seconde chance ne « seconde » "
                        "rien — viser une famille tiers (ex. index-translate-35b-a3b-preview, "
                        "unsloth/qwen3.8-27b)"
                    ),
                )
            )
    judge = models.roles.get("judge")
    if judge is not None and _same_family(
        _second_chance_family(second.model), _second_chance_family(judge.model)
    ):
        conflicts.append(
            FamilyConflict(
                kind="second-change-judge",
                message=(
                    f"seconde chance ({second.model}) et juge ({judge.model}) partagent la même "
                    "famille de modèles : le juge évalue la sortie de la seconde chance (biais "
                    "d'auto-préférence, invariant 5)"
                ),
            )
        )
    return conflicts


def family_conflict(models: ModelsConfig) -> str | None:
    """Message d'avertissement si le juge partage la famille du traducteur.

    Invariant 5 (biais d'auto-préférence) : le juge devrait être d'une autre
    famille de modèles que le traducteur. Non bloquant — c'est un avertissement
    (CLI), pas une erreur : un seul modèle pour tous les rôles est acceptable en
    dev/test où l'on valide le pipeline, pas la qualité.

    Rétro-compatible : renvoie le **premier** conflit de `family_conflicts`
    (l'invariant 5 passe en tête).
    """
    conflicts = family_conflicts(models)
    return conflicts[0].message if conflicts else None


def load_models(path: str | Path) -> ModelsConfig:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "roles" not in data:
        raise RoleConfigError(f"{path} : clé `roles` manquante")
    roles: dict[str, RoleConfig] = {}
    for name, raw in data["roles"].items():
        if not isinstance(raw, dict) or "model" not in raw:
            raise RoleConfigError(f"rôle `{name}` : `model` manquant")
        roles[str(name)] = _load_role(str(name), raw)
    _validate_second_chance(roles)
    prices = _load_prices(data.get("pricing"))
    return ModelsConfig(version=int(data.get("version", 1)), roles=roles, prices=prices)


def _validate_second_chance(roles: dict[str, RoleConfig]) -> None:
    """Contraintes du rôle de seconde chance : bloquantes au chargement (config versionnée).

    Rôle absent → aucune vérification (le mécanisme de seconde chance est un
    gate, jamais un défaut). Rôle présent → chaque violation est une erreur de
    configuration `RoleConfigError` :

    - `model` ≠ modèle du traducteur : la seconde chance doit être un AUTRE
      modèle, pas un rejeu de la même traduction ;
    - `model` ≠ repli de disponibilité du traducteur : le fallback n'est jamais
      un vote de qualité — ne jamais l'utiliser comme seconde chance ;
    - `fallback` ≠ modèle **et** ≠ repli du traducteur : un repli qui retombe
      sur un modèle du traducteur n'est plus une seconde chance et rend la
      provenance ambiguë (`llm_calls.model` sert à classer les lignes publiées) ;
    - famille(`model`) ≠ famille(juge) **et** ≠ famille(traducteur) — via
      `_same_family`/`_model_family` (invariant 5 : biais d'auto-préférence du
      juge ; une seconde chance de la famille de l'écrivain ne « seconde » rien).

    Le rôle étant nouveau, bloquer ici ne casse aucune compatibilité ; les mêmes
    contrôles restent **rapportés** par `family_conflicts` pour les configs en
    mémoire (dev/test, surcharge du fichier `.env`). Candidats de famille tiers :
    `index-translate-35b-a3b-preview`, `unsloth/qwen3.8-27b`.
    """
    second = roles.get(SECOND_CHANCE_ROLE)
    if second is None:
        return
    translator = roles.get("translator")
    if translator is not None:
        if _same_model_name(second.model, translator.model):
            raise RoleConfigError(
                f"rôle `{SECOND_CHANCE_ROLE}` : `model` = modèle du traducteur "
                f"({second.model}) — la seconde chance doit être un autre modèle"
            )
        if translator.fallback is not None and _same_model_name(second.model, translator.fallback):
            raise RoleConfigError(
                f"rôle `{SECOND_CHANCE_ROLE}` : `model` = repli de disponibilité du traducteur "
                f"({second.model}) — le fallback n'est jamais un vote de qualité"
            )
        if second.fallback is not None and _same_model_name(second.fallback, translator.model):
            raise RoleConfigError(
                f"rôle `{SECOND_CHANCE_ROLE}` : `fallback` = modèle du traducteur "
                f"({second.fallback}) — un repli qui retombe sur le traducteur n'est pas "
                f"une seconde chance"
            )
        if (
            second.fallback is not None
            and translator.fallback is not None
            and _same_model_name(second.fallback, translator.fallback)
        ):
            raise RoleConfigError(
                f"rôle `{SECOND_CHANCE_ROLE}` : `fallback` = repli de disponibilité du traducteur "
                f"({second.fallback}) — le fallback n'est jamais un vote de qualité"
            )
        if _same_family(_second_chance_family(second.model), _second_chance_family(translator.model)):
            raise RoleConfigError(
                f"rôle `{SECOND_CHANCE_ROLE}` : famille de `model` ({second.model}) = famille du "
                f"traducteur ({translator.model}) — viser une famille tiers"
            )
    judge = roles.get("judge")
    if judge is not None and _same_family(
        _second_chance_family(second.model), _second_chance_family(judge.model)
    ):
        raise RoleConfigError(
            f"rôle `{SECOND_CHANCE_ROLE}` : famille de `model` ({second.model}) = famille du juge "
            f"({judge.model}) — biais d'auto-préférence (invariant 5)"
        )


def _load_prices(raw: Any) -> dict[str, ModelPrice]:
    """Section `pricing` de models.yaml : `{modèle: {input_per_mtok, output_per_mtok}}`.

    Absente ou vide → aucun tarif : les appels des modèles concernés coûtent 0.0
    (comportement inchangé, dev/test). Les tarifs ne portent que sur le coût —
    jamais sur les clés d'idempotence (invariant 6).
    """
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise RoleConfigError("clés `pricing` : table `{modèle: tarif}` attendue")
    prices: dict[str, ModelPrice] = {}
    for model, spec in raw.items():
        if not isinstance(spec, dict):
            raise RoleConfigError(
                f"tarif `{model}` : table `input_per_mtok` / `output_per_mtok` attendue"
            )
        input_rate = _price_value(model, spec.get("input_per_mtok"))
        output_rate = _price_value(model, spec.get("output_per_mtok"))
        prices[str(model)] = ModelPrice(input_per_mtok=input_rate, output_per_mtok=output_rate)
    return prices


def _price_value(model: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise RoleConfigError(f"tarif `{model}` : valeur invalide {value!r} (nombre >= 0 attendu)")
    return float(value)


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
    output_mode = raw.get("output_mode", DEFAULT_OUTPUT_MODE)
    if not isinstance(output_mode, str) or output_mode not in OUTPUT_MODES:
        raise RoleConfigError(
            f"rôle `{name}` : `output_mode` invalide : {output_mode!r} "
            f"(attendu : {', '.join(OUTPUT_MODES)})"
        )
    return RoleConfig(
        model=str(raw["model"]),
        fallback=raw.get("fallback"),
        thinking=thinking,
        reasoning_effort=effort,
        max_token=max_token,
        effort_ladder=_load_effort_ladder(name, raw.get("effort_ladder")),
        output_mode=output_mode,
    )


def _load_effort_ladder(name: str, raw: Any) -> tuple[str, ...]:
    """`effort_ladder` : échelle d'escalade de l'effort (défaut : low→mid→high→xhigh).

    Liste d'au moins 2 paliers de `REASONING_EFFORTS`, strictement croissante ;
    l'escalade (`escalate_effort`) vise l'avant-dernier palier puis le dernier.
    Exclue du `spec` : elle ne change pas la requête, seulement l'escalade.
    """
    if raw is None:
        return DEFAULT_EFFORT_LADDER
    if not isinstance(raw, list) or len(raw) < 2:
        raise RoleConfigError(
            f"rôle `{name}` : `effort_ladder` doit être une liste d'au moins 2 paliers "
            f"({', '.join(REASONING_EFFORTS)})"
        )
    for item in raw:
        if not isinstance(item, str) or item not in REASONING_EFFORTS:
            raise RoleConfigError(
                f"rôle `{name}` : `effort_ladder` invalide : {item!r} "
                f"(attendu : {', '.join(REASONING_EFFORTS)})"
            )
    ranks = [REASONING_EFFORTS.index(item) for item in raw]
    if ranks != sorted(set(ranks)):
        raise RoleConfigError(
            f"rôle `{name}` : `effort_ladder` doit être strictement croissant : {raw!r}"
        )
    return tuple(raw)
