/**
 * Leviers de raisonnement des roles (migration 0030).
 *
 * Le thinking / effort / budget appartient au **role**, plus au modele. Ces
 * fonctions pures construisent le corps de sauvegarde et les parametres de
 * l'apercu d'impact, et portent le contrat teste sans framework de composant.
 */

export type RoleThinkingChoice = "inherit" | "on" | "off";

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
 * Corps de sauvegarde. `off` est un kill-switch : effort et budget sont retires
 * (la combinaison est refusee par l'API, on ne l'envoie jamais).
 */
export function roleReasoningPayload(form: RoleReasoningForm): RoleReasoningPayload {
  const thinking =
    form.thinking === "inherit" ? null : form.thinking === "on";
  if (thinking === false) {
    return { thinking, reasoning_effort: null, reasoning_budget: null };
  }
  return {
    thinking,
    reasoning_effort: form.reasoning_effort.trim() || null,
    reasoning_budget: form.reasoning_budget.trim()
      ? Number(form.reasoning_budget)
      : null,
  };
}

/**
 * Parametres d'apercu d'impact : un champ vide projette le **retrait** du
 * reglage (`clear_*`), comme la sauvegarde avec la valeur absente.
 */
export function roleReasoningImpactParams(
  form: RoleReasoningForm,
): Record<string, string> {
  const payload = roleReasoningPayload(form);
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
  context_window: number | null | undefined;
  supports_structured_output: boolean | null | undefined;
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
