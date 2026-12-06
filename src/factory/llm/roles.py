"""Modèle en mémoire des rôles LLM : rôle → modèle + raisonnement + plafonds.

La configuration effective vient de la base (`factory.llm.config_store`, D-M1) ;
la webui en est le seul éditeur — il n'existe aucun fichier de configuration de
modèles (D-M29). Les clés `fallback` n'existent plus (annexe 1a : le modèle de
repli est supprimé — on veut la certitude du modèle utilisé).

Gestion du raisonnement (modèles hybrides type Qwen3), par rôle :
- `thinking: true|false` — pensée activée / coupée pour les appels du rôle ;
- `reasoning_effort: low | mid | high | xhigh` — effort de raisonnement ; posé
  sans `thinking`, il vaut `thinking: true` ; `thinking: false` +
  `reasoning_effort` est refusé par la validation de configuration ;
- `effort_ladder: [paliers…]` — échelle d'escalade des fenêtres difficiles
  (`escalate_effort`) : liste strictement croissante d'au moins 2 paliers,
  défaut `[low, mid, high, xhigh]` ; l'escalade vise l'avant-dernier palier
  puis le dernier. La famille Qwen3 (chat templates low/medium/xhigh, « high »
  parfois refusé) utilise `[low, mid, xhigh]` ;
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

Ces réglages sont portés par le **rôle** (décision opérateur, migration `0030`) :
deux rôles partageant le même modèle peuvent penser différemment. Le profil
publié du modèle (`reasoning_options`) reste la source des valeurs autorisées et
borne le choix.

**Invariant 5 (juge d'une autre famille) = responsabilité de l'admin (D-M9)** :
plus aucune détection ni blocage dans le code (annexe 1b) ; le rappel
méthodologique porte dans la carte-guide du rôle `judge` (annexe 2).
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

#: Rôle de la « seconde chance » : re-traduction guidée des segments flaggés avec
#: un modèle dédié, plus fort, avant publication (décision de conception,
#: `docs/rapport.md` §6). Court, sans collision avec `reviewer` (relecture de la
#: nomenclature de pré-passe). Son `spec` entre dans les clés d'idempotence
#: `second_chance_key` (`translation/repair.py`) et il est journalisé tel quel
#: dans `llm_calls.role`.
SECOND_CHANCE_ROLE = "second_chance_translator"

#: Température par défaut des rôles de traduction (F-9, T11) : basse, pour une
#: sortie stable et reproductible. Les autres rôles gardent la valeur historique
#: d'appel (0,0) tant que l'admin n'a rien fixé. Une valeur explicite en base
#: (`llm_roles.temperature`) prime ; `None` retombe sur ce défaut de rôle.
DEFAULT_ROLE_TEMPERATURES: dict[str, float] = {
    "translator": 0.2,
    SECOND_CHANCE_ROLE: 0.2,
}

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
# `effort_ladder` (réglage du rôle) — voir `escalate_effort`.
DEFAULT_EFFORT_LADDER: tuple[str, ...] = ("low", "mid", "high", "xhigh")


class RoleConfigError(ValueError):
    pass


@dataclass(frozen=True)
class RoleConfig:
    model: str
    thinking: bool | None = None
    reasoning_effort: str | None = None
    reasoning_budget: int | None = None
    max_token: int | None = None
    #: Température du rôle (F-9, T11). `None` = pas de réglage : l'appelant
    #: garde la valeur historique (0,0), sauf défaut de rôle
    #: (`DEFAULT_ROLE_TEMPERATURES`, résolu au chargement de la base). La
    #: contrainte des modèles raisonnants (famille GPT-5+) est appliquée au
    #: moment de la requête par `llm.client._request_temperature` : une
    #: température ≠ 1 y est ramenée à 1 tant que la pensée est active.
    temperature: float | None = None
    effort_ladder: tuple[str, ...] = DEFAULT_EFFORT_LADDER
    output_mode: str = DEFAULT_OUTPUT_MODE
    # Backend ayant servi la requête (`llm_backends.id`, id stable `bk_…`, D-M8) :
    # présent, il préfixe le `spec` — deux backends servant le même nom de modèle
    # sont deux requêtes différentes (invariant 6) ; `None` = appel sans backend
    # rattaché (tests, chemins directs).
    backend_id: str | None = None

    @property
    def spec(self) -> str:
        """Identifiant effectif du rôle : modèle + réglages de comportement.

        Pour les clés d'idempotence et la provenance (invariant 6) : changer
        `thinking`/`reasoning_effort`/`reasoning_budget`/`max_token`/`output_mode`
        change l'identifiant → les segments déjà traités par le rôle sont
        invalidés et re-traités, comme dans un build. Sans réglage : identique
        au `model` (rétro-compatibilité). `temperature` (F-9) n'entre dans le
        spec que lorsqu'elle est **réglée** (`None` = comportement historique
        de l'appel) : une valeur explicite change la requête, donc la clé.

        Chaque composant ne figure que s'il change la requête : `thinking:on`
        quand il est posé (ou qu'un `reasoning_effort`/`reasoning_budget`
        l'implique), jamais pour un rôle qui n'envoie aucun levier de
        raisonnement. `effort_ladder` est exclu : il pilote l'escalade des
        fenêtres difficiles, pas la requête.

        `output_mode` n'est mentionné que s'il diffère du défaut (`tool_call`) :
        le transport de la sortie structurée fait partie du contrat de la
        requête (même schéma, contrainte de décodage différente). Le repli
        automatique `auto → tool_call`, lui, est une dégradation de livraison
        (comme le timeout) : il n'entre pas dans le `spec`.

        Avec un `backend_id` (D-M8), le premier composant est
        `<backend_id>:<model>` : renommer un backend n'invalide rien (l'id est
        stable), changer de backend invalide (requête différente).
        """
        head = f"{self.backend_id}:{self.model}" if self.backend_id else self.model
        parts = [head]
        levers = (self.reasoning_effort, self.reasoning_budget)
        if self.thinking is not None or any(lever is not None for lever in levers):
            parts.append(f"thinking:{'off' if self.thinking is False else 'on'}")
        if self.reasoning_effort is not None:
            parts.append(f"effort:{self.reasoning_effort}")
        if self.reasoning_budget is not None:
            parts.append(f"budget:{self.reasoning_budget}")
        if self.max_token is not None:
            parts.append(f"max_token:{self.max_token}")
        if self.temperature is not None:
            parts.append(f"temp:{self.temperature:g}")
        if self.output_mode != DEFAULT_OUTPUT_MODE:
            parts.append(f"output:{self.output_mode}")
        return "|".join(parts)


def positive_int(value: Any) -> int | None:
    """Entier strictement positif ; `bool` est explicitement exclu."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


@dataclass(frozen=True)
class ModelWindowLimits:
    """Limites publiées d'un modèle, épinglées avec la configuration des rôles.

    `context_window` est la valeur éditable par l'admin ; les autres métadonnées
    viennent de la carte fournisseur/LiteLLM. Ce sont des plafonds techniques :
    le fenêtrage leur applique ses propres marges et bornes qualité.
    """

    context_window: int | None = None
    max_output_tokens: int | None = None
    default_reasoning_effort: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "context_window": self.context_window,
            "max_output_tokens": self.max_output_tokens,
            "default_reasoning_effort": self.default_reasoning_effort,
        }


#: Fraction du plafond de sortie effectif retenue comme budget de raisonnement
#: par defaut (profil `budget_tokens`) quand l'utilisateur n'a pose aucune borne.
#: 0.2 (20 %) laisse l'essentiel de la fenetre a la reponse et reste
#: strictement sous le plafond ; voir `resolve_effective_reasoning`.
DEFAULT_REASONING_BUDGET_FRACTION = 0.2

#: Statuts de la garde de raisonnement (invariant 4 : sortie fiable et bornee).
#:
#: - `compatible` : le provider expose une borne exploitable (budget dur ou
#:   bascule on/off qui honore le kill-switch) ;
#: - `indicative` : le provider n'expose qu'un effort, une borne **douce** :
#:   le role reste utilisable, mais la garde le signale comme non dur ;
#: - `incompatible` : aucune borne exploitable (profil inconnu, ou raisonnement
#:   impose qui ignore `thinking: false`).
REASONING_COMPATIBLE = "compatible"
REASONING_INDICATIVE = "indicative"
REASONING_INCOMPATIBLE = "incompatible"

#: Raisons stables (l'UI les traduit, le backend les utilise pour le message).
REASONING_REASON_BUDGET = "budget_tokens"
REASONING_REASON_EFFORT = "effort_indicative"
REASONING_REASON_TOGGLE = "toggle"
REASONING_REASON_MANDATORY = "reasoning_mandatory"
REASONING_REASON_UNKNOWN = "unknown"

#: Nature de la borne de raisonnement — vocabulaire unique partage backend/UI.
#:
#: - `hard` : budget de tokens (borne **dure**, graduee) ;
#: - `indicative` : effort seul (borne **douce**, non plafonnante) ;
#: - `on_off` : bascule on/off fiable (kill-switch disponible, pas de borne
#:   graduee : la pensee activee n'est **pas** plafonnee) ;
#: - `none` : aucune borne exploitable (profil inconnu, raisonnement impose).
#:
#: `hard_bound` reste expose pour la retro-compatibilite ; `can_bound_reasoning`
#: est le seul drapeau « borne graduee » (vrai uniquement pour `hard`).
BOUND_KIND_HARD = "hard"
BOUND_KIND_INDICATIVE = "indicative"
BOUND_KIND_ON_OFF = "on_off"
BOUND_KIND_NONE = "none"


@dataclass(frozen=True)
class ReasoningCompatibility:
    """Classification d'un profil publie vis-a-vis de la borne du raisonnement.

    Source unique de la regle, partagee par la validation de sauvegarde
    (`config_store`) et l'exposition catalogue (webui) : un modele qui ne peut
    pas borner son raisonnement doit etre visible comme tel, et un role qui
    demanderait ce raisonnement doit etre refuse.

    `bound_kind` porte le vocabulaire commun (`hard`, `indicative`, `on_off`,
    `none`) : un profil `toggle` est `on_off`, **jamais** « borne », meme si le
    kill-switch le rend compatible. `can_bound_reasoning` n'est vrai que pour une
    borne **graduee** (`hard`).
    """

    status: str
    profile: str | None
    hard_bound: bool
    can_disable: bool
    reason: str
    bound_kind: str = BOUND_KIND_NONE

    @property
    def compatible(self) -> bool:
        return self.status != REASONING_INCOMPATIBLE

    @property
    def can_bound_reasoning(self) -> bool:
        return self.bound_kind == BOUND_KIND_HARD

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "profile": self.profile,
            "hard_bound": self.hard_bound,
            "can_disable": self.can_disable,
            "reason": self.reason,
            "bound_kind": self.bound_kind,
            "can_bound_reasoning": self.can_bound_reasoning,
        }


def _reasoning_refuses_disable(reasoning_options: dict[str, Any]) -> bool:
    """Le provider refuse-t-il explicitement la desactivation du raisonnement ?

    Tout refus publie gagne : `mandatory` lu par verite (bool, 1, chaine non
    vide), `can_disable: false` ou `disable: false`. Des champs contradictoires
    ne peuvent donc jamais produire un faux compatible.
    """
    return (
        bool(reasoning_options.get("mandatory"))
        or reasoning_options.get("can_disable") is False
        or reasoning_options.get("disable") is False
    )


def reasoning_compatibility(
    reasoning_options: dict[str, Any] | None,
) -> ReasoningCompatibility:
    """Classe le profil publie d'un modele (budget / effort / toggle / inconnu).

    Regles (documentees dans l'interface) :

    - `budget_tokens` -> `compatible`, borne **dure** ;
    - `effort` -> `indicative` : le niveau oriente le raisonnement sans le
      plafonner (degradation assumee, signalee dans l'UI) ;
    - `toggle` -> `compatible` si la desactivation est possible, sinon
      `incompatible` (`mandatory: true`, `can_disable: false` ou
      `disable: false` publies par le provider). Un `toggle` sans refus publie
      est suppose desactivable (le provider ne publie que on/off) ; un refus
      explicite gagne toujours, y compris face a un champ contradictoire ;
    - profil absent ou inconnu -> `incompatible` (raison `unknown`).

    `None`/`unknown` n'est **pas** un refus inconditionnel : la validation ne
    bloque que si le role demande reellement du raisonnement (voir
    `reasoning_guard_blocks`), ce qui preserve les affectations existantes qui
    n'activent rien.
    """
    if not isinstance(reasoning_options, dict):
        return ReasoningCompatibility(
            status=REASONING_INCOMPATIBLE,
            profile=None,
            hard_bound=False,
            can_disable=False,
            reason=REASONING_REASON_UNKNOWN,
            bound_kind=BOUND_KIND_NONE,
        )
    profile = reasoning_options.get("type")
    if profile == "budget_tokens":
        return ReasoningCompatibility(
            status=REASONING_COMPATIBLE,
            profile=profile,
            hard_bound=True,
            can_disable=not _reasoning_refuses_disable(reasoning_options),
            reason=REASONING_REASON_BUDGET,
            bound_kind=BOUND_KIND_HARD,
        )
    if profile == "effort":
        return ReasoningCompatibility(
            status=REASONING_INDICATIVE,
            profile=profile,
            hard_bound=False,
            can_disable=not _reasoning_refuses_disable(reasoning_options),
            reason=REASONING_REASON_EFFORT,
            bound_kind=BOUND_KIND_INDICATIVE,
        )
    if profile == "toggle":
        # Tout risque publie gagne : `mandatory` est lu par verite (bool, 1,
        # chaine non vide) et une desactivation explicitement refusee
        # (`can_disable: false`, `disable: false`) suffit. Des champs
        # contradictoires ne peuvent donc jamais produire un faux compatible.
        mandatory = _reasoning_refuses_disable(reasoning_options)
        if mandatory:
            return ReasoningCompatibility(
                status=REASONING_INCOMPATIBLE,
                profile=profile,
                hard_bound=False,
                can_disable=False,
                reason=REASONING_REASON_MANDATORY,
                bound_kind=BOUND_KIND_NONE,
            )
        return ReasoningCompatibility(
            status=REASONING_COMPATIBLE,
            profile=profile,
            hard_bound=False,
            can_disable=True,
            reason=REASONING_REASON_TOGGLE,
            bound_kind=BOUND_KIND_ON_OFF,
        )
    return ReasoningCompatibility(
        status=REASONING_INCOMPATIBLE,
        profile=profile if isinstance(profile, str) else None,
        hard_bound=False,
        can_disable=False,
        reason=REASONING_REASON_UNKNOWN,
        bound_kind=BOUND_KIND_NONE,
    )


def reasoning_requested(
    thinking: bool | None,
    reasoning_effort: str | None,
    reasoning_budget: int | None,
) -> bool:
    """Le role demande-t-il explicitement du raisonnement ?

    `thinking: true`, un effort ou un budget posent la demande. `thinking: None`
    (heritage du provider) n'est pas une demande explicite : les affectations
    existantes qui ne reglent rien restent valides. Un profil qui **impose** le
    raisonnement est traite a part (il ne peut pas etre desactive).
    """
    return thinking is True or reasoning_effort is not None or reasoning_budget is not None


def reasoning_guard_blocks(
    compat: ReasoningCompatibility,
    *,
    thinking: bool | None,
    reasoning_effort: str | None,
    reasoning_budget: int | None,
) -> bool:
    """La sauvegarde doit-elle etre refusee pour ce modele et ce choix ?

    Un raisonnement **impose** est toujours incompatible (le kill-switch est
    ignore). Un profil inconnu ne bloque que si le role demande du raisonnement.
    """
    if compat.status != REASONING_INCOMPATIBLE:
        return False
    if compat.reason == REASONING_REASON_MANDATORY:
        return True
    return reasoning_requested(thinking, reasoning_effort, reasoning_budget)


def resolve_effective_reasoning(
    role: RoleConfig,
    limits: ModelWindowLimits,
    reasoning_options: dict[str, Any] | None,
) -> RoleConfig:
    """Resout le raisonnement effectif d'un role (leviers envoyes et `spec`).

    Un role qui active le raisonnement sans borne explicite doit envoyer une
    valeur sure : sinon le planificateur reserve un budget que la requete
    n'envoie pas (juge) ou n'en reserve aucun (traduction), et le `spec` ne
    reflete pas ce qui part reellement. Regles, par profil publie :

    - `thinking: false` -> aucun levier (kill-switch operateur) ;
    - `reasoning_budget` explicite -> conserve tel quel (jamais ecrase) ;
    - profil `budget_tokens` sans budget -> defaut
      `DEFAULT_REASONING_BUDGET_FRACTION * plafond effectif`, borne par
      `[min, max]` publies et strictement sous le plafond effectif ;
    - profil `effort` sans effort -> plus petit palier publie (un palier autre
      que `none` est prefere) ;
    - profil `toggle`/inconnu -> aucun defaut (on/off seulement).

    Fonction pure : elle ne lit ni la base ni le reseau, et ne s'applique
    qu'avant le calcul de `spec` (provenance et cle d'idempotence).
    """
    if role.thinking is False:
        # Kill-switch operateur : aucun levier, meme si une config construite a
        # la main porte une borne (la validation de sauvegarde l'interdit deja).
        if role.reasoning_effort is None and role.reasoning_budget is None:
            return role
        return replace(role, reasoning_effort=None, reasoning_budget=None)
    profile = reasoning_options.get("type") if isinstance(reasoning_options, dict) else None
    if profile == "budget_tokens":
        if role.reasoning_budget is not None:
            return role
        budget = _default_reasoning_budget(role, limits, reasoning_options)
        return role if budget is None else replace(role, reasoning_budget=budget)
    if profile == "effort":
        if role.reasoning_effort is not None:
            return role
        effort = _default_reasoning_effort(reasoning_options)
        return role if effort is None else replace(role, reasoning_effort=effort)
    return role


def _option_int(options: dict[str, Any] | None, key: str) -> int | None:
    """Entier publie d'une option de profil (`min`/`max`), `bool` exclu."""
    value = options.get(key) if isinstance(options, dict) else None
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _default_reasoning_budget(
    role: RoleConfig, limits: ModelWindowLimits, options: dict[str, Any] | None
) -> int | None:
    """Budget de raisonnement par defaut (profil `budget_tokens`).

    Plafond effectif = `min(max_output_tokens publie, max_token du role)` (le
    plafond du role est ignore s'il est absent). Sans plafond connu, aucun
    defaut n'est invente. Le resultat est borne par `[min, max]` publies puis
    ramene strictement sous le plafond (headroom) ; un minimum publie >= au
    plafond rend le defaut impossible et rend `None`.
    """
    caps = [
        value
        for value in (positive_int(limits.max_output_tokens), positive_int(role.max_token))
        if value is not None
    ]
    if not caps:
        return None
    cap = min(caps)
    budget = int(cap * DEFAULT_REASONING_BUDGET_FRACTION)
    low = _option_int(options, "min")
    high = _option_int(options, "max")
    if low is not None and budget < low:
        budget = low
    if high is not None and budget > high:
        budget = high
    if budget <= 0 or budget >= cap:
        return None
    return budget


def _default_reasoning_effort(options: dict[str, Any] | None) -> str | None:
    """Plus petit palier publie (un palier autre que `none` prefere).

    Le plus bas est choisi par rang (`_effort_rank`), pas par position dans la
    liste : l'ordre publie n'est pas garanti ascendant. Un palier autre que
    `none` est prefere des qu'il en existe un ; sans liste publiee, aucun
    defaut.
    """
    values = options.get("values") if isinstance(options, dict) else None
    if not isinstance(values, list) or not values:
        return None
    published = [value for value in values if isinstance(value, str)]
    if not published:
        return None
    candidates = [value for value in published if value != "none"] or published
    return min(candidates, key=_effort_rank)


@dataclass(frozen=True)
class ModelsConfig:
    version: int
    roles: dict[str, RoleConfig]
    # Surcharge dev/test active (D-M13) : tous les rôles visent le même modèle.
    # `json_mode` est désactivé dans ce cas (le modèle de dev/test est un modèle
    # de raisonnement) — `build_gateway` s'appuie sur ce drapeau, jamais sur un
    # second point de lecture de la surcharge.
    dev_override: bool = False
    #: Métadonnées résolues en même temps que les rôles, jamais relues à mi-appel.
    window_limits: dict[str, ModelWindowLimits] = field(default_factory=dict)

    def get(self, role: str) -> RoleConfig:
        try:
            return self.roles[role]
        except KeyError as exc:
            raise RoleConfigError(
                f"rôle inconnu ou non configuré : {role} — assignez un modèle dans la webui (écran Modèles)"
            ) from exc


def without_thinking(cfg: RoleConfig) -> RoleConfig:
    """Config du rôle avec la **pensée coupée** — variante de repli d'un appel.

    Le remède d'une boucle de trace de raisonnement (invariant 4 : la sortie
    structurée doit être *fiable*) : la même question, posée sans trace. Le
    `spec` change (`thinking:off`) : le repli porte donc **sa propre clé
    d'idempotence** (invariant 6) — c'est un *appel différent*, pas un rejeu.

    L'effort et le budget sont retirés avec la pensée : la combinaison
    `thinking: false` + `reasoning_effort` est refusée par la validation de
    configuration, elle ne peut pas être introduite par un repli.
    """
    return replace(cfg, thinking=False, reasoning_effort=None, reasoning_budget=None)


def escalate_effort(role: RoleConfig, *, steps: int = 1) -> tuple[RoleConfig, str | None]:
    """Escalade l'effort de raisonnement d'un rôle pour une fenêtre difficile (C2.2).

    L'échelle est celle du rôle (`effort_ladder`, défaut
    `low → mid → high → xhigh`) : une fenêtre difficile vise l'avant-dernier palier
    du ladder, la suivante le dernier. Avec le défaut, cela reproduit exactement
    l'échelle historique `None`/`low`/`mid` → `high`, `high` → `xhigh`. Un ladder
    sans « high » (famille Qwen3 : chat templates low/medium/xhigh, où « high »
    peut être refusé en 4xx) évite donc de cibler un palier que le backend
    refuserait — ex. `[low, mid, xhigh]` donne `low → mid → xhigh`.
    `thinking: false` explicite est un kill-switch opérateur : aucune escalade,
    on ne réactive pas la pensée derrière son dos. Un profil sans échelle
    (ladder vide : `toggle`/`budget_tokens`, D-M20) n'escalade pas non plus.
    Retourne la config escaladée (`replace` : le spec change, invariant 6) et
    l'effort à passer à l'appel via `gateway.complete(reasoning_effort=...)` ;
    `(role, None)` s'il n'y a rien à faire.

    `steps` (F-9) rend l'escalade **proportionnelle** : 1 cran = comportement
    historique (avant-dernier palier puis dernier), 2 crans = viser directement
    le sommet (une fenêtre dont les segments durs pèsent la moitié). Le sommet
    reste un plafond : au-delà, la config est rendue inchangée.
    """
    if role.thinking is False:
        return role, None
    if len(role.effort_ladder) < 2:
        return role, None
    target = _escalation_target(role.reasoning_effort, role.effort_ladder, max(1, steps))
    if target is None:
        return role, None
    return replace(role, reasoning_effort=target), target


#: Rangs d'effort pour l'escalade quand le palier courant est hors échelle :
#: ordre usuel des providers (le vocabulaire maison n'est plus une contrainte de
#: validation — D-M21 — mais reste un rang de comparaison pour l'escalade).
_RANK_HINTS: dict[str, float] = {
    "minimal": -1.0,
    "none": -1.0,
    "low": 0.0,
    "mid": 1.0,
    "medium": 1.0,
    "high": 2.0,
    "xhigh": 3.0,
    "x-high": 3.0,
    "max": 4.0,
}
#: Palier inconnu : rang intermédiaire (entre `mid` et `high`).
_RANK_UNKNOWN = 1.5


def _effort_rank(value: str) -> float:
    return _RANK_HINTS.get(value, _RANK_UNKNOWN)


def _escalation_target(current: str | None, ladder: tuple[str, ...], steps: int) -> str | None:
    """Palier visé après `steps` crans d'escalade (F-9, `escalate_effort`).

    Le premier cran vise l'avant-dernier palier (`ladder[-2]`, comportement
    historique) ; les suivants montent d'un palier, jusqu'au sommet. `current`
    hors échelle est situé par `_RANK_HINTS` (vocabulaire provider, D-M16).
    `None` en retour = sommet atteint, rien à escalader.
    """
    if len(ladder) < 2:
        return None
    hard_idx = len(ladder) - 2
    top_idx = len(ladder) - 1
    if current is None:
        start = hard_idx
    elif current in ladder:
        idx = ladder.index(current)
        if idx >= top_idx:
            return None
        start = max(idx + 1, hard_idx)
    else:
        rank = _effort_rank(current)
        found = next(
            (i for i, value in enumerate(ladder) if _effort_rank(value) > rank),
            None,
        )
        if found is None:
            return None
        start = max(found, hard_idx)
    return ladder[min(start + max(1, steps) - 1, top_idx)]


def ensure_effort_ladder_ordered(role: str, ladder: Any) -> None:
    """Monotonie stricte de l'échelle selon l'ordre usuel des efforts (D-M21).

    Règle **unique** partagée par la validation de configuration
    (`config_store._check_effort_ladder`) : une échelle acceptée par l'une est
    valide pour l'escalade (`escalate_effort`). Les valeurs inconnues restent
    acceptées (vocabulaire du provider qui prime) et sont comparées via
    `_effort_rank`.
    """
    ranks = [_effort_rank(item) for item in ladder]
    if len(set(ranks)) == len(ranks) and ranks != sorted(ranks):
        raise RoleConfigError(
            f"rôle `{role}` : `effort_ladder` doit être strictement croissant : {list(ladder)!r}"
        )
