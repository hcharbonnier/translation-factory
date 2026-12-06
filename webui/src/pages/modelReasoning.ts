/**
 * Leviers de raisonnement des roles (migration 0030).
 *
 * Le thinking / effort / budget appartient au **role**, plus au modele. Ces
 * fonctions pures construisent le corps de sauvegarde et les parametres de
 * l'apercu d'impact, et portent le contrat teste sans framework de composant.
 */

import type { ReasoningCompatibility } from "../api";

export type RoleThinkingChoice = "inherit" | "on" | "off";

/** Type du profil publie par le provider ; `null` = aucune liste/bornes. */
export type ReasoningProfileType = "effort" | "toggle" | "budget_tokens" | null;

export interface ReasoningOptionsLike {
  type?: string;
  values?: string[];
  min?: number;
  max?: number;
  /** Raisonnement impose : le kill-switch est ignore (OpenRouter). */
  mandatory?: boolean;
  /** Variantes de metadata : le provider refuse la desactivation. */
  can_disable?: boolean;
  disable?: boolean;
}

function reasoningRefusesDisable(options: ReasoningOptionsLike): boolean {
  return (
    Boolean(options.mandatory) ||
    options.can_disable === false ||
    options.disable === false
  );
}

/**
 * Nature de la borne de raisonnement — vocabulaire commun backend/UI.
 *
 * `hard` (budget gradue), `indicative` (effort doux), `on_off` (bascule : la
 * pensee activee n'est pas plafonnee) ou `none`. Un modele `toggle` est
 * `on_off`, jamais « borne ». Repli sur l'ancien vocabulaire (`status`,
 * `hard_bound`, `reason`) pour une reponse backend anterieure.
 */
export function boundKind(
  compat: ReasoningCompatibility,
): "hard" | "indicative" | "on_off" | "none" {
  if (compat.bound_kind) return compat.bound_kind;
  if (compat.status === "incompatible") return "none";
  if (compat.hard_bound) return "hard";
  return compat.reason === "toggle" ? "on_off" : "indicative";
}

/**
 * Repli pur de la garde backend : classe un profil publie en borne dure
 * (`budget_tokens`), indicative (`effort`) ou incompatible (inconnu, raisonnement
 * impose). Le backend expose la meme classification ; ce repli sert quand une
 * reponse plus ancienne ne la porte pas encore.
 */
export function reasoningCompatibility(
  options: ReasoningOptionsLike | null | undefined,
): ReasoningCompatibility {
  if (!options || typeof options.type !== "string") {
    return {
      status: "incompatible",
      profile: null,
      hard_bound: false,
      can_disable: false,
      reason: "unknown",
      bound_kind: "none",
      can_bound_reasoning: false,
    };
  }
  if (options.type === "budget_tokens") {
    return {
      status: "compatible",
      profile: options.type,
      hard_bound: true,
      can_disable: !reasoningRefusesDisable(options),
      reason: "budget_tokens",
      bound_kind: "hard",
      can_bound_reasoning: true,
    };
  }
  if (options.type === "effort") {
    return {
      status: "indicative",
      profile: options.type,
      hard_bound: false,
      can_disable: !reasoningRefusesDisable(options),
      reason: "effort_indicative",
      bound_kind: "indicative",
      can_bound_reasoning: false,
    };
  }
  if (options.type === "toggle") {
    const mandatory = reasoningRefusesDisable(options);
    if (mandatory) {
      return {
        status: "incompatible",
        profile: options.type,
        hard_bound: false,
        can_disable: false,
        reason: "reasoning_mandatory",
        bound_kind: "none",
        can_bound_reasoning: false,
      };
    }
    return {
      status: "compatible",
      profile: options.type,
      hard_bound: false,
      can_disable: true,
      reason: "toggle",
      bound_kind: "on_off",
      can_bound_reasoning: false,
    };
  }
  return {
    status: "incompatible",
    profile: options.type,
    hard_bound: false,
    can_disable: false,
    reason: "unknown",
    bound_kind: "none",
    can_bound_reasoning: false,
  };
}

/** Le role demande-t-il explicitement du raisonnement ? */
export function reasoningRequested(form: RoleReasoningForm): boolean {
  return (
    form.thinking === "on" ||
    form.reasoning_effort.trim() !== "" ||
    form.reasoning_budget.trim() !== ""
  );
}

/**
 * La sauvegarde doit-elle etre bloquee ? Un raisonnement impose est toujours
 * incompatible ; un profil inconnu ne bloque que si le role demande du
 * raisonnement. Un role qui coupe la pensee reste autorise quand le modele
 * honore le kill-switch.
 */
export function reasoningGuardBlocks(
  compat: ReasoningCompatibility,
  form: RoleReasoningForm,
): boolean {
  if (compat.status !== "incompatible") return false;
  if (compat.reason === "reasoning_mandatory") return true;
  return reasoningRequested(form);
}

export interface RoleReasoningForm {
  thinking: RoleThinkingChoice;
  reasoning_effort: string;
  reasoning_budget: string;
}

export interface RoleReasoningPayload {
  thinking: boolean | null;
  reasoning_effort: string | null;
  reasoning_budget: number | null;
}

export interface RoleReasoningSource {
  thinking: boolean | null;
  reasoning_effort: string | null;
  reasoning_budget: number | null;
}

/** Etat du formulaire depuis la ligne de role (null = aucun reglage explicite). */
export function roleReasoningFromRole(role: RoleReasoningSource): RoleReasoningForm {
  return {
    thinking:
      role.thinking === null ? "inherit" : role.thinking ? "on" : "off",
    reasoning_effort: role.reasoning_effort ?? "",
    reasoning_budget:
      role.reasoning_budget === null ? "" : String(role.reasoning_budget),
  };
}

/**
 * Normalise les leviers vis-a-vis du profil publie du modele choisi : un levier
 * incompatible (budget sur un profil effort, effort sur un profil budget, tout
 * levier sur toggle) ne doit jamais partir dans le corps, meme si un ancien
 * modele l'avait laisse dans l'etat du formulaire.
 */
export function normalizeReasoningForm(
  form: RoleReasoningForm,
  profileType: ReasoningProfileType,
): RoleReasoningForm {
  if (form.thinking === "off") {
    return { thinking: form.thinking, reasoning_effort: "", reasoning_budget: "" };
  }
  return {
    thinking: form.thinking,
    reasoning_effort:
      profileType === "toggle" || profileType === "budget_tokens"
        ? ""
        : form.reasoning_effort,
    reasoning_budget:
      profileType === "budget_tokens" ? form.reasoning_budget : "",
  };
}

/**
 * Corps de sauvegarde. `off` est un kill-switch : effort et budget sont retires
 * (la combinaison est refusee par l'API, on ne l'envoie jamais). Le profil du
 * modele choisi retire aussi les leviers incompatibles.
 */
export function roleReasoningPayload(
  form: RoleReasoningForm,
  profileType: ReasoningProfileType,
): RoleReasoningPayload {
  const normalized = normalizeReasoningForm(form, profileType);
  const thinking =
    normalized.thinking === "inherit" ? null : normalized.thinking === "on";
  if (thinking === false) {
    return { thinking, reasoning_effort: null, reasoning_budget: null };
  }
  return {
    thinking,
    reasoning_effort: normalized.reasoning_effort.trim() || null,
    reasoning_budget: normalized.reasoning_budget.trim()
      ? Number(normalized.reasoning_budget)
      : null,
  };
}

/**
 * Parametres d'apercu d'impact : un champ vide projette le **retrait** du
 * reglage (`clear_*`), comme la sauvegarde avec la valeur absente.
 */
export function roleReasoningImpactParams(
  form: RoleReasoningForm,
  profileType: ReasoningProfileType,
): Record<string, string> {
  const payload = roleReasoningPayload(form, profileType);
  const params: Record<string, string> = {};
  if (payload.thinking === null) {
    params.clear_thinking = "true";
  } else {
    params.thinking = payload.thinking ? "true" : "false";
  }
  if (payload.reasoning_effort === null) {
    params.clear_reasoning_effort = "true";
  } else {
    params.reasoning_effort = payload.reasoning_effort;
  }
  if (payload.reasoning_budget === null) {
    params.clear_reasoning_budget = "true";
  } else {
    params.reasoning_budget = String(payload.reasoning_budget);
  }
  return params;
}

export interface ModelFormInput {
  model_name: string;
  source?: string;
  context_window?: number | null;
  supports_structured_output?: boolean | null;
}

/**
 * Corps de creation / edition d'un modele : **aucun** levier de raisonnement.
 * Ils vivent sur le role ; le modele ne conserve que son profil publie.
 */
export function modelFormPayload(form: ModelFormInput): ModelFormInput {
  return {
    model_name: form.model_name,
    source: form.source ?? "manual",
    context_window: form.context_window,
    supports_structured_output: form.supports_structured_output,
  };
}
