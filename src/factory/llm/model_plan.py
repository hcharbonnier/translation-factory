"""Plan de modeles guide par capacites (backend uniquement, sans UI).

Le plan est un choix **manuel** : l'operateur designe un modele par *slot*
(fente de capacite) et le systeme propage ce modele aux roles du slot. Il
n'existe ni preset ni derivation automatique depuis les roles courants : un
plan neuf est vide (`GET` renvoie les slots sans selection).

Structure **equilibree** (decision operateur) — 2 slots + une seconde chance
optionnelle :

- `main`            -> `translator`, `extractor`, `summarizer`, `analyst`,
  `chapter_rule_generator`, `namer`, `reviewer`, `council` (un seul modele pour
  la traduction, les utilitaires et le nommage/relecture/conseil) ;
- `judge`           -> `judge` (famille **different** de `main` attendue ; garde
  souple, jamais bloquante) ;
- `second_chance`   -> `second_chance_translator` (optionnel ; non renseigne,
  le role retombe sur le modele du slot `main`).

Chaque selection de slot porte un reglage **tri-etat** `thinking` :
`None` = heriter (ne rien changer au role), `True` = forcer la pensee,
`False` = la couper. Un slot `second_chance` non renseigne herite de la
selection du slot `main` **le modele et le tri-etat `thinking`** ; un
tri-etat herite `None` laisse donc chaque role conserver son thinking stocke
(ce n'est pas une valeur effective copiee). `apply_plan` ecrit ce thinking ;
couper la pensee (`False`) efface `reasoning_effort`/`reasoning_budget` dans la
meme ecriture (combinaison refusee par `config_store`).

Persistance : une **seule valeur JSON** dans `app_settings` (cle `model_plan`),
sans migration de schema. `save_plan` est **inerte** : il n'ecrit aucun role et
ne change pas `config_version` (aucune traduction n'est invalidee). Seul
`apply_plan` ecrit les roles, via `config_store.save_role` (donc avec ses
validations et son journal de version).

Format JSON : `MODEL_PLAN_VERSION = 3` restructure le plan en slots
`main`/`judge`/`second_chance`. Le chargement reste tolerant aux anciens plans
(v1 et v2) : `main` est lu depuis l'ancien slot `translator`, `judge` et
`second_chance` gardent leur identifiant, et les anciens slots `naming`/`utility`
sont **ignores** (les roles concernes gardent leur modele courant jusqu'a la
prochaine application ; aucune surcharge silencieuse). Aucune migration ni
reecriture n'est faite au chargement : un ancien plan se lit tel quel et est
reecrit en v3 au prochain `save_plan`.

Garde-fous : les avertissements de famille et de seconde chance ne bloquent
**jamais** ; ils signalent. Une famille inconnue (identifiant sans prefixe
fournisseur) n'est jamais devinee : aucune comparaison de famille n'est alors
possible, donc aucun avertissement de famille n'est emis. En revanche, la
validation projetee partagee (`config_store.validate_role_projection` : profil
publie, garde de raisonnement D-J35 et echelle d'effort) reste appliquee :
`plan_view` remonte chaque conflit en **erreur bloquante** (role + slot) et
`apply_plan` pre-valide exactement la meme projection, donc la vue et
l'application ne peuvent pas diverger. Les roles surcharges
(`overrides[role] = true`) ne sont ni valides ni ecrits : c'est la porte de
sortie d'un role regle a la main. Une selection devenue indisponible (modele
supprime ou retire de l'instance) est une **erreur de validation**, pas un
avertissement souple : elle est signalee en lecture et refusee a l'application,
comme toute selection invalide.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from factory.db.orm import AppSetting, utcnow
from factory.llm import config_store as cs
from factory.llm.roles import (
    DEFAULT_OUTPUT_MODE,
    reasoning_compatibility,
)

#: Cle `app_settings` du plan (valeur JSON unique, pas de table dediee).
MODEL_PLAN_SETTING_KEY = "model_plan"

#: Version du format JSON persiste (evolution additive).
#: v2 : `slots[slot].thinking` (tri-etat ; absent = heriter).
#: v3 : structure equilibree `main`/`judge`/`second_chance`. Le chargement
#: accepte les plans v1/v2 sans migration (voir `LEGACY_SLOT_MAP`).
MODEL_PLAN_VERSION = 3

#: Ancien slot -> nouveau slot equivalent, applique **a la lecture uniquement**.
#: Un plan v1/v2 sans `main` alimente `main` depuis `translator` ; `judge` et
#: `second_chance` gardent leur identifiant. `naming`/`utility` ne sont pas
#: mappes : ils sont ignores, sans ecraser les modeles courants des roles.
LEGACY_SLOT_MAP: dict[str, str] = {"translator": "main"}

#: Message d'aide statique de la seconde chance : aucune metrique fiable de
#: « plus fort » n'existe, la recommendation est donc qualitative.
SECOND_CHANCE_GUIDANCE = (
    "No reliable strength metric exists: prefer a model that is strictly "
    "stronger than the main slot and from another family. This is "
    "guidance only; the plan never blocks on it."
)


@dataclass(frozen=True)
class SlotDefinition:
    """Definition d'un slot de capacite (statique, cote serveur)."""

    id: str
    label_key: str
    qualities: tuple[str, ...]
    roles: tuple[str, ...]
    optional: bool = False
    fallback_slot: str | None = None


SLOT_DEFINITIONS: tuple[SlotDefinition, ...] = (
    SlotDefinition(
        id="main",
        label_key="models.plan.slot.main",
        qualities=(
            "translation_quality",
            "structured_output",
            "long_context",
            "cost_volume",
        ),
        roles=(
            "translator",
            "extractor",
            "summarizer",
            "analyst",
            "chapter_rule_generator",
            "namer",
            "reviewer",
            "council",
        ),
    ),
    SlotDefinition(
        id="judge",
        label_key="models.plan.slot.judge",
        qualities=(
            "independent_family_from_main",
            "reasoning_structured_output",
            "calibration",
        ),
        roles=("judge",),
    ),
    SlotDefinition(
        id="second_chance",
        label_key="models.plan.slot.second_chance",
        qualities=("stronger_than_main", "distinct_model_or_family"),
        roles=("second_chance_translator",),
        optional=True,
        fallback_slot="main",
    ),
)

SLOT_BY_ID: dict[str, SlotDefinition] = {slot.id: slot for slot in SLOT_DEFINITIONS}

#: Ensemble des roles couverts par un slot (union statique).
PLAN_ROLES: tuple[str, ...] = tuple(
    role for slot in SLOT_DEFINITIONS for role in slot.roles
)

#: Codes d'avertissement stables (l'UI les traduit, le backend les utilise).
WARNING_JUDGE_FAMILY = "judge_family_matches_main"
WARNING_SECOND_CHANCE_IDENTICAL = "second_chance_matches_main"
WARNING_SECOND_CHANCE_FAMILY = "second_chance_family_matches_main"
#: Le slot `main` sert aussi le nommage et la relecture/conseil : l'independance
#: attendue par D-J35 est reduite. Avertissement **souple** (choix equilibre).
WARNING_MAIN_SHARED_INDEPENDENCE = "main_shared_naming_review_independence"
WARNING_TOGGLE_UNBOUNDED = "reasoning_toggle_unbounded"
WARNING_REASONING_INCOMPATIBLE = "reasoning_incompatible"
WARNING_SELECTION_UNAVAILABLE = "selection_unavailable"

#: Roles dont l'independance est reduite quand ils partagent le slot `main`.
SHARED_MAIN_ROLES: tuple[str, ...] = ("namer", "reviewer", "council")

SEVERITY_WARNING = "warning"
SEVERITY_ERROR = "error"


@dataclass(frozen=True)
class PlanSelection:
    """Modele choisi pour un slot (backend + identifiant fournisseur).

    `thinking` est tri-etat : `None` = heriter (ne rien changer au role),
    `True` = forcer la pensee, `False` = la couper (et effacer les leviers de
    raisonnement du role dans la meme ecriture).
    """

    backend_id: str
    model: str
    thinking: bool | None = None


@dataclass(frozen=True)
class ModelPlan:
    """Plan persiste : selections par slot + surcharges par role."""

    slots: dict[str, PlanSelection]
    overrides: dict[str, bool]


@dataclass(frozen=True)
class PlanTarget:
    """Role cible d'une application, avec la selection qui l'alimente."""

    role: str
    slot_id: str
    selection: PlanSelection | None
    source_slot_id: str | None
    overridden: bool


def model_family(model_name: str) -> str | None:
    """Famille derivee du prefixe fournisseur (`qwen/`, `deepseek/`, ...).

    Le catalogue ne porte pas de colonne `family` : le prefixe de l'identifiant
    OpenRouter est la seule information stable. Un identifiant sans prefixe
    (`deepseek-chat`) reste de famille inconnue (`None`) : jamais de famille
    devinee a partir du nom du modele.
    """
    name = (model_name or "").strip().lower()
    if "/" not in name:
        return None
    prefix = name.split("/", 1)[0].strip()
    return prefix or None


def resolve_targets(plan: ModelPlan) -> list[PlanTarget]:
    """Roles cibles du plan, dans l'ordre des slots.

    La seconde chance non renseignee retombe sur le slot `main` :
    `source_slot_id` vaut alors `main` (le role garde son `slot_id`
    `second_chance`). L'heritage porte sur la **selection entiere**, donc le
    modele **et** le tri-etat `thinking` du slot `main` : un tri-etat
    herite `None` conserve le thinking stocke de chaque role (le role garde son
    propre reglage). Un role surcharge reste cible mais ne sera ni valide ni
    ecrit par `apply_plan`.
    """
    targets: list[PlanTarget] = []
    for slot in SLOT_DEFINITIONS:
        selection = plan.slots.get(slot.id)
        source_slot_id: str | None = slot.id if selection is not None else None
        if selection is None and slot.fallback_slot is not None:
            selection = plan.slots.get(slot.fallback_slot)
            if selection is not None:
                source_slot_id = slot.fallback_slot
        for role in slot.roles:
            targets.append(
                PlanTarget(
                    role=role,
                    slot_id=slot.id,
                    selection=selection,
                    source_slot_id=source_slot_id,
                    overridden=bool(plan.overrides.get(role)),
                )
            )
    return targets


def projected_reasoning(
    selection: PlanSelection, row: Any
) -> tuple[bool | None, str | None, int | None]:
    """Raisonnement projete apres application du thinking du slot.

    Source **unique** partagee par `plan_view` et `apply_plan` : `None` dans le
    slot = conserver le thinking stocke ; `False` = couper la pensee **et**
    effacer `reasoning_effort`/`reasoning_budget` (combinaison refusee par
    `config_store`). Retourne `(thinking, effort, budget)`.

    `effort_ladder` est volontairement **hors** de cette projection :
    - une pensee coupee sur un modele a efforts conserve l'echelle stockee,
      mais celle-ci est **inerte** (`escalate_effort` ne s'execute jamais sous
      `thinking: false`) : elle sert si l'operateur rallume la pensee plus tard ;
    - un changement de modele vers `toggle`/`budget_tokens` rend une echelle
      stockee **invalide** (D-M20). Ce cas n'est pas efface silencieusement :
      `plan_view` le signale en erreur bloquante et `apply_plan` refuse sans
      ecriture partielle. L'operateur retire l'echelle (ou surcharge le role).
    """
    stored_thinking = row.thinking if row is not None else None
    thinking = selection.thinking if selection.thinking is not None else stored_thinking
    if thinking is False:
        return thinking, None, None
    effort = row.reasoning_effort if row is not None else None
    budget = row.reasoning_budget if row is not None else None
    return thinking, effort, budget


async def validate_selection(session: AsyncSession, selection: PlanSelection) -> None:
    """Le modele choisi existe et a ete **ajoute a l'instance**.

    Un simple candidat de catalogue (`active=False`) n'est pas un choix : il
    faut d'abord l'ajouter (meme contrat que la selection des roles). Aucun
    modele n'est invente ni normalise : l'identifiant fournisseur est la verite.
    """
    backend = await cs.get_backend(session, selection.backend_id)
    row = await cs.get_model(session, selection.backend_id, selection.model)
    if row is None:
        raise cs.ConfigError(
            f"modele non enregistre : {selection.model!r} sur le backend "
            f"{backend.name!r} — ajoutez-le d'abord (ecran Modeles)"
        )
    if not row.active:
        raise cs.ConfigError(
            f"modele non ajoute a l'instance : {selection.model!r} — "
            "ajoutez-le d'abord (ecran Modeles)"
        )


async def load_plan(session: AsyncSession) -> ModelPlan:
    """Plan persiste ; plan **vide** si la cle est absente ou illisible.

    Une valeur corrompue ne casse jamais la lecture : les selections invalides
    sont ignorees (l'UI repart d'un slot vide). Les anciens plans (v1/v2) sont
    lus sans migration : `main` vient de l'ancien slot `translator` quand il est
    present, `judge`/`second_chance` gardent leur identifiant, et
    `naming`/`utility` sont ignores (les roles concernes conservent leur modele
    courant jusqu'a la prochaine application).
    """
    row = await session.get(AppSetting, MODEL_PLAN_SETTING_KEY)
    data = row.value if row is not None and isinstance(row.value, dict) else {}
    slots: dict[str, PlanSelection] = {}
    raw_slots = data.get("slots")
    if isinstance(raw_slots, dict):
        # Tolerance ascendante : un plan sans `main` mais avec `translator`.
        read_slots = dict(raw_slots)
        for legacy_id, slot_id in LEGACY_SLOT_MAP.items():
            if slot_id not in read_slots and legacy_id in read_slots:
                read_slots[slot_id] = read_slots[legacy_id]
        for slot_id in SLOT_BY_ID:
            raw = read_slots.get(slot_id)
            if not isinstance(raw, dict):
                continue
            backend_id = raw.get("backend_id")
            model = raw.get("model")
            if (
                isinstance(backend_id, str)
                and backend_id
                and isinstance(model, str)
                and model
            ):
                raw_thinking = raw.get("thinking")
                slots[slot_id] = PlanSelection(
                    backend_id=backend_id,
                    model=model,
                    # v1 sans champ / valeur invalide -> heriter (`None`).
                    thinking=raw_thinking if isinstance(raw_thinking, bool) else None,
                )
    overrides: dict[str, bool] = {}
    raw_overrides = data.get("overrides")
    if isinstance(raw_overrides, dict):
        for role, value in raw_overrides.items():
            if role in PLAN_ROLES and value is True:
                overrides[role] = True
    return ModelPlan(slots=slots, overrides=overrides)


async def save_plan(
    session: AsyncSession,
    *,
    selections: dict[str, PlanSelection | None],
    overrides: dict[str, bool],
    user_id: int | None = None,
) -> ModelPlan:
    """Remplace le plan persiste — **sans ecrire aucun role** (inerte).

    Le corps est autoritaire pour les slots couverts : un slot absent ou `None`
    efface la selection. Chaque selection est validee (backend + modele ajoute) ;
    une surcharge ne peut viser qu'un role couvert par un slot. Aucun bump de
    `config_version` : le plan seul n'invalide rien.
    """
    slots = _validated_slots(selections, overrides)
    for selection in slots.values():
        await validate_selection(session, selection)
    normalized = _normalized_overrides(overrides)
    payload: dict[str, Any] = {
        "version": MODEL_PLAN_VERSION,
        "slots": {
            slot_id: {
                "backend_id": selection.backend_id,
                "model": selection.model,
                "thinking": selection.thinking,
            }
            for slot_id, selection in slots.items()
        },
        "overrides": normalized,
    }
    row = await session.get(AppSetting, MODEL_PLAN_SETTING_KEY)
    if row is None:
        session.add(
            AppSetting(key=MODEL_PLAN_SETTING_KEY, value=payload, updated_by=user_id)
        )
    else:
        row.value = payload
        row.updated_by = user_id
        row.updated_at = utcnow()
    await session.flush()
    return ModelPlan(slots=slots, overrides=normalized)


def _validated_slots(
    selections: dict[str, PlanSelection | None],
    overrides: dict[str, bool],
) -> dict[str, PlanSelection]:
    """Valide les noms de slots/roles et rend les selections non nulles.

    Le corps est autoritaire : un slot absent ou `None` est efface. Aucune
    selection n'est inventee ni normalisee ; l'existence du modele est validee a
    part (`validate_selection` pour la sauvegarde, `plan_view` pour l'apercu).
    """
    unknown = sorted(set(selections) - set(SLOT_BY_ID))
    if unknown:
        raise cs.ConfigError(
            f"slot inconnu : {', '.join(unknown)} "
            f"(attendu : {', '.join(SLOT_BY_ID)})"
        )
    unknown_roles = sorted(set(overrides) - set(PLAN_ROLES))
    if unknown_roles:
        raise cs.ConfigError(
            f"role inconnu pour une surcharge : {', '.join(unknown_roles)} "
            f"(attendu : {', '.join(PLAN_ROLES)})"
        )
    return {
        slot_id: selection
        for slot_id, selection in selections.items()
        if selection is not None
    }


def _normalized_overrides(overrides: dict[str, bool]) -> dict[str, bool]:
    return {role: True for role, value in overrides.items() if value}


async def preview_plan_view(
    session: AsyncSession,
    *,
    selections: dict[str, PlanSelection | None],
    overrides: dict[str, bool],
) -> dict[str, Any]:
    """Apercu **non persistant** du plan projete (meme corps que le PUT).

    Construit le plan en memoire, puis appelle exactement `plan_view` : les
    avertissements et erreurs de projection sont ceux de la vue persistee, sans
    ecrire `app_settings`, aucun role, ni bumper `config_version`. Aucun audit
    n'est journalise (l'apercu n'est pas une action). Contrairement a
    `save_plan`, l'apercu ne refuse pas une selection indisponible : il la
    remonte comme erreur `selection_unavailable` (comportement de `plan_view`).
    """
    plan = ModelPlan(
        slots=_validated_slots(selections, overrides),
        overrides=_normalized_overrides(overrides),
    )
    return await plan_view(session, plan)


async def plan_view(
    session: AsyncSession, plan: ModelPlan | None = None
) -> dict[str, Any]:
    """Vue complete consommee par l'API (slots, roles, surcharges, avertissements).

    Les avertissements sont recalcules a chaque lecture : famille, seconde
    chance, profil `toggle`, selection devenue indisponible et validation
    projetee de chaque role non surcharge. Les conflits projetes (profil publie
    incompatible, ex. `toggle` + `reasoning_effort`, ou echelle refusee) et les
    selections indisponibles sont des **erreurs** qui bloquent l'application ;
    les autres restent des avertissements souples. La validation projetee est
    celle de `apply_plan` (`validate_role_projection`), donc la vue ne peut pas
    annoncer applicables des roles que l'application refuserait.
    """
    current = plan if plan is not None else await load_plan(session)
    stored = await cs.load_roles(session)
    details: dict[str, dict[str, Any]] = {}
    # Row de modele par couple backend/modele : une seule lecture par selection,
    # réutilisée pour les details et la validation projetee de chaque role.
    model_rows: dict[tuple[str, str], Any] = {}
    slots_out: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    for slot in SLOT_DEFINITIONS:
        selection = current.slots.get(slot.id)
        detail = None
        if selection is not None:
            key = (selection.backend_id, selection.model)
            if key in model_rows:
                model_row = model_rows[key]
            else:
                model_row = await cs.get_model(
                    session, selection.backend_id, selection.model
                )
                model_rows[key] = model_row
            detail = _selection_details(selection, model_row)
            details[slot.id] = detail
            if not detail["available"]:
                warnings.append(
                    _warning(
                        WARNING_SELECTION_UNAVAILABLE,
                        SEVERITY_ERROR,
                        slot_id=slot.id,
                        message=(
                            f"slot `{slot.id}`: model `{selection.model}` is no longer "
                            "registered and active on its backend; re-select it."
                        ),
                    )
                )
            elif detail["profile_type"] == "toggle":
                warnings.append(
                    _warning(
                        WARNING_TOGGLE_UNBOUNDED,
                        SEVERITY_WARNING,
                        slot_id=slot.id,
                        message=(
                            f"slot `{slot.id}`: model `{selection.model}` is on/off only; "
                            "thinking ON is unbounded (thinking OFF is a hard bound)."
                        ),
                        guidance=(
                            "Choose a budget_tokens model for a graded bound, or an "
                            "effort model for an indicative bound."
                        ),
                    )
                )
        slots_out.append(
            {
                "id": slot.id,
                "label_key": slot.label_key,
                "qualities": list(slot.qualities),
                "roles": list(slot.roles),
                "optional": slot.optional,
                "fallback_slot": slot.fallback_slot,
                "selected": detail,
            }
        )

    warnings.extend(_family_warnings(current, details))
    warnings.extend(_independence_warnings(current))

    targets = resolve_targets(current)
    roles_out: list[dict[str, Any]] = []
    for target in targets:
        row = stored.get(target.role)
        current_backend = row.backend_id if row is not None else None
        current_model = row.model if row is not None else None
        selection = target.selection
        planned_backend = selection.backend_id if selection is not None else None
        planned_model = selection.model if selection is not None else None
        current_thinking = row.thinking if row is not None else None
        planned_thinking = selection.thinking if selection is not None else None
        matches = (
            selection is not None
            and row is not None
            and row.backend_id == selection.backend_id
            and row.model == selection.model
            # `None` = heriter : le thinking stocke n'entre pas dans la comparaison.
            and (selection.thinking is None or row.thinking == selection.thinking)
        )
        roles_out.append(
            {
                "role": target.role,
                "slot_id": target.slot_id,
                "overridden": target.overridden,
                "backend_id": current_backend,
                "model": current_model,
                "thinking": current_thinking,
                "planned_backend_id": planned_backend,
                "planned_model": planned_model,
                "planned_thinking": planned_thinking,
                "planned_slot_id": target.source_slot_id,
                "matches_plan": matches,
            }
        )
        if target.overridden or selection is None:
            continue
        detail = details.get(target.source_slot_id or "")
        if detail is None or not detail["available"]:
            continue
        model_row = model_rows.get((selection.backend_id, selection.model))
        # Projection exacte de `apply_plan` : couper la pensee efface les
        # leviers de raisonnement dans la meme ecriture, donc la validation
        # projetee doit les voir absents (sinon conflit fantome).
        projected_thinking, projected_effort, projected_budget = projected_reasoning(
            selection, row
        )
        try:
            cs.validate_role_projection(
                target.role,
                selection.model,
                model_row,
                thinking=projected_thinking,
                reasoning_effort=projected_effort,
                reasoning_budget=projected_budget,
                effort_ladder=(
                    list(row.effort_ladder)
                    if row is not None and row.effort_ladder
                    else None
                ),
            )
        except cs.ConfigError as exc:
            warnings.append(
                _warning(
                    WARNING_REASONING_INCOMPATIBLE,
                    SEVERITY_ERROR,
                    slot_id=target.slot_id,
                    role=target.role,
                    message=str(exc),
                    guidance=(
                        "Clear the conflicting role setting (reasoning effort, "
                        "budget or effort ladder), choose a model that publishes "
                        "the matching profile, or override this role."
                    ),
                )
            )

    return {
        "slots": slots_out,
        "overrides": {role: True for role, value in current.overrides.items() if value},
        "roles": roles_out,
        "warnings": warnings,
        "second_chance_guidance": SECOND_CHANCE_GUIDANCE,
    }


async def apply_plan(
    session: AsyncSession, *, user_id: int | None = None
) -> dict[str, Any]:
    """Ecrit les roles des slots selectionnes, en respectant les surcharges.

    Pre-validation **avant toute ecriture** : selections existantes, puis
    validation projetee de chaque role non surcharge
    (`config_store.validate_role_projection` — la **meme** que `plan_view` :
    profil publie, garde D-J35 et echelle d'effort), puis rayon d'invalidation
    (`config_store.role_impact`). Une erreur sur un role annule l'application
    entiere (aucune ecriture partielle) ; la surcharge du role est la porte de
    sortie. Le thinking du slot est ecrit tel quel (`None` = conserver le
    thinking stocke) ; le couper (`False`) efface `reasoning_effort` et
    `reasoning_budget` dans la meme ecriture. Les autres parametres du role
    (max_token, temperature, output_mode, echelle) sont conserves : seul le
    couple backend/modele et le thinking changent. L'echelle d'effort n'est
    jamais effacee par un thinking off : elle reste stockee mais inerte. En
    revanche, si le changement de modele rend l'echelle stockee invalide
    (`toggle`/`budget_tokens`, D-M20), la vue le signale et l'application est
    refusee avant toute ecriture — jamais un effacement silencieux. Un seul bump
    de `config_version` cloture l'application quand au moins un `spec` change
    (une application idempotente n'invalide rien).

    Les ecritures sont enveloppees dans un point de sauvegarde : meme une erreur
    de validation qui echapperait a la pre-validation ne laisse aucune ecriture
    partielle derriere elle.
    """
    plan = await load_plan(session)
    stored = await cs.load_roles(session)
    targets = resolve_targets(plan)
    selected = [target for target in targets if target.selection is not None]
    skipped = [target.role for target in selected if target.overridden]
    to_apply = [target for target in selected if not target.overridden]

    checked: set[tuple[str, str]] = set()
    for target in to_apply:
        selection = target.selection
        assert selection is not None
        key = (selection.backend_id, selection.model)
        if key in checked:
            continue
        checked.add(key)
        await validate_selection(session, selection)

    impacts: list[dict[str, Any]] = []
    errors: list[str] = []
    for target in to_apply:
        selection = target.selection
        assert selection is not None
        row = stored.get(target.role)
        model_row = await cs.get_model(session, selection.backend_id, selection.model)
        projected_thinking, projected_effort, projected_budget = projected_reasoning(
            selection, row
        )
        try:
            # Même validation projetée que `plan_view` : si la vue a signalé une
            # erreur, l'application la refuse ; si elle n'a rien signalé, rien
            # n'est refusé ici pour un conflit de réglages.
            cs.validate_role_projection(
                target.role,
                selection.model,
                model_row,
                thinking=projected_thinking,
                reasoning_effort=projected_effort,
                reasoning_budget=projected_budget,
                effort_ladder=(
                    list(row.effort_ladder)
                    if row is not None and row.effort_ladder
                    else None
                ),
            )
            impact = await cs.role_impact(
                session,
                target.role,
                backend_id=selection.backend_id,
                model=selection.model,
                # `None` = conserver le thinking stocke ; `False` = le couper,
                # ce qui projette aussi le retrait effort/budget (meme ecriture).
                thinking=selection.thinking,
                clear_reasoning_effort=projected_thinking is False,
                clear_reasoning_budget=projected_thinking is False,
            )
        except cs.ConfigError as exc:
            errors.append(f"{target.role}: {exc}")
        else:
            impacts.append(impact)
    if errors:
        raise cs.ConfigError(
            "plan de modeles refuse (aucun role ecrit) : " + " ; ".join(errors)
        )

    try:
        async with session.begin_nested():
            for target in to_apply:
                selection = target.selection
                assert selection is not None
                row = stored.get(target.role)
                projected_thinking, projected_effort, projected_budget = (
                    projected_reasoning(selection, row)
                )
                await cs.save_role(
                    session,
                    target.role,
                    backend_id=selection.backend_id,
                    model=selection.model,
                    max_token=row.max_token if row is not None else None,
                    temperature=row.temperature if row is not None else None,
                    thinking=projected_thinking,
                    reasoning_effort=projected_effort,
                    reasoning_budget=projected_budget,
                    effort_ladder=(
                        list(row.effort_ladder)
                        if row is not None and row.effort_ladder
                        else None
                    ),
                    output_mode=(
                        row.output_mode if row is not None else DEFAULT_OUTPUT_MODE
                    ),
                    updated_by=user_id,
                    reason=f"model-plan:{target.slot_id}",
                    bump=False,
                )
    except cs.ConfigError as exc:
        raise cs.ConfigError(
            "plan de modeles refuse (aucun role ecrit) : " + str(exc)
        ) from exc
    if to_apply and any(bool(impact.get("changed")) for impact in impacts):
        await cs.bump_config_version(
            session, changed_by=user_id, reason="model-plan:applied"
        )

    view = await plan_view(session, plan)
    return {
        "applied_roles": [target.role for target in to_apply],
        "skipped_roles": skipped,
        "impacts": impacts,
        "warnings": view["warnings"],
    }


def _selection_details(
    selection: PlanSelection, row: Any
) -> dict[str, Any]:
    """Details d'une selection : famille, profil publie, borne, disponibilite."""
    options = row.reasoning_options if row is not None else None
    compat = reasoning_compatibility(options)
    profile_type = options.get("type") if isinstance(options, dict) else None
    return {
        "backend_id": selection.backend_id,
        "model": selection.model,
        # Tri-etat du slot : `None` = heriter. Expose tel quel (pas de defaut
        # invente ici) pour que l'UI distingue « heriter » de « on/off ».
        "thinking": selection.thinking,
        "family": model_family(selection.model),
        "available": row is not None and row.active,
        "reasoning_options": options,
        "reasoning_compatibility": compat.as_dict(),
        "can_bound_reasoning": compat.can_bound_reasoning,
        "profile_type": profile_type,
    }


def _family(
    selection: PlanSelection | None,
    details: dict[str, dict[str, Any]],
    slot_id: str,
) -> str | None:
    if selection is None:
        return None
    detail = details.get(slot_id)
    if detail is None:
        return model_family(selection.model)
    family = detail.get("family")
    return family if isinstance(family, str) else None


def _same_family(
    left: PlanSelection | None,
    right: PlanSelection | None,
    details: dict[str, dict[str, Any]],
    left_slot: str,
    right_slot: str,
) -> bool:
    left_family = _family(left, details, left_slot)
    right_family = _family(right, details, right_slot)
    return left_family is not None and left_family == right_family


def _family_warnings(
    plan: ModelPlan, details: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """Avertit sur les croisements de famille (jamais bloquant).

    Une famille inconnue (identifiant sans prefixe fournisseur) ne peut pas etre
    comparee : **aucun** avertissement de famille n'est alors emis, plutot qu'une
    famille devinee a partir du nom du modele. Seule l'egalite exacte du modele
    reste detectable dans ce cas.
    """
    warnings: list[dict[str, Any]] = []
    main = plan.slots.get("main")
    judge = plan.slots.get("judge")
    second = plan.slots.get("second_chance")

    if main is not None and judge is not None:
        identical = main.model == judge.model
        if identical or _same_family(judge, main, details, "judge", "main"):
            warnings.append(
                _warning(
                    WARNING_JUDGE_FAMILY,
                    SEVERITY_WARNING,
                    slot_id="judge",
                    message=(
                        f"judge slot model `{judge.model}` is in the same family as "
                        f"main slot model `{main.model}` (or identical); "
                        "the judge guardrail expects another family."
                    ),
                )
            )

    if main is not None and second is not None:
        if second.model == main.model:
            warnings.append(
                _warning(
                    WARNING_SECOND_CHANCE_IDENTICAL,
                    SEVERITY_WARNING,
                    slot_id="second_chance",
                    message=(
                        f"second-chance model `{second.model}` is identical to the "
                        f"main slot model `{main.model}`."
                    ),
                    guidance=SECOND_CHANCE_GUIDANCE,
                )
            )
        elif _same_family(second, main, details, "second_chance", "main"):
            warnings.append(
                _warning(
                    WARNING_SECOND_CHANCE_FAMILY,
                    SEVERITY_WARNING,
                    slot_id="second_chance",
                    message=(
                        f"second-chance model `{second.model}` is in the same family "
                        f"as the main slot model `{main.model}`."
                    ),
                    guidance=SECOND_CHANCE_GUIDANCE,
                )
            )
    return warnings


def _independence_warnings(plan: ModelPlan) -> list[dict[str, Any]]:
    """Signale la perte d'independance du nommage/relecture/conseil.

    La structure equilibree est un choix operateur **explicite** : un seul
    modele `main` sert le nommage (`namer`) et la relecture/conseil (`reviewer`,
    `council`), alors que D-J35 attend un relecteur d'une autre famille pour
    eviter l'auto-preference. L'avertissement ne bloque **jamais** ; il documente
    le compromis. Une surcharge de role reste la porte de sortie : le slot ne
    fait plus partager le modele aux roles surcharges, donc l'avertissement
    disparait quand moins de deux de ces roles sont encore servis par `main`.
    """
    if plan.slots.get("main") is None:
        return []
    shared = [role for role in SHARED_MAIN_ROLES if not plan.overrides.get(role)]
    if len(shared) < 2:
        return []
    roles = ", ".join(shared)
    return [
        _warning(
            WARNING_MAIN_SHARED_INDEPENDENCE,
            SEVERITY_WARNING,
            slot_id="main",
            message=(
                f"the main slot drives {roles} with the same model; editorial "
                "naming and review/council independence is reduced (D-J35 "
                "expects a distinct reviewer family)."
            ),
            guidance=(
                "This is the balanced trade-off. Override namer, reviewer or "
                "council in Advanced settings to keep an independent model."
            ),
        )
    ]


def _warning(
    code: str,
    severity: str,
    *,
    slot_id: str | None = None,
    role: str | None = None,
    message: str,
    guidance: str | None = None,
) -> dict[str, Any]:
    return {
        "code": code,
        "severity": severity,
        "slot_id": slot_id,
        "role": role,
        "message": message,
        "guidance": guidance,
    }
