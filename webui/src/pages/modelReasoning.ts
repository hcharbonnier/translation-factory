/**
 * Reasoning levers of roles (migration 0030).
 *
 * Thinking / effort / budget belongs to the **role**, no longer to the model. These
 * pure functions build the save body and the parameters of the
 * impact preview, and carry the tested contract without a component framework.
 */

import type { ReasoningCompatibility } from "../api";

export type RoleThinkingChoice = "inherit" | "on" | "off";

/** Type of the profile published by the provider; `null` = no list/bounds. */
export type ReasoningProfileType = "effort" | "toggle" | "budget_tokens" | null;

export interface ReasoningOptionsLike {
  type?: string;
  values?: string[];
  min?: number;
  max?: number;
  /** Reasoning mandatory: the kill-switch is ignored (OpenRouter). */
  mandatory?: boolean;
  /** Metadata variants: the provider refuses deactivation. */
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
 * Nature of the reasoning bound - common backend/UI vocabulary.
 *
 * `hard` (graduated budget), `indicative` (soft effort), `on_off` (toggle: the
 * activated thinking is not capped) or `none`. A `toggle` model is
 * `on_off`, never "bounded". Fallback to the old vocabulary (`status`,
 * `hard_bound`, `reason`) for an earlier backend response.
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
 * Pure fallback of the backend guard: classifies a published profile as hard
 * bound (`budget_tokens`), indicative (`effort`) or incompatible (unknown,
 * mandatory reasoning). The backend exposes the same classification; this fallback is used when an
 * older response does not carry it yet.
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

/** Does the role explicitly request reasoning? */
export function reasoningRequested(form: RoleReasoningForm): boolean {
  return (
    form.thinking === "on" ||
    form.reasoning_effort.trim() !== "" ||
    form.reasoning_budget.trim() !== ""
  );
}

/**
 * Should the save be blocked? Mandatory reasoning is always
 * incompatible; an unknown profile only blocks if the role requests
 * reasoning. A role that turns off thinking stays allowed when the model
 * honors the kill-switch.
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

/** Form state from the role row (null = no explicit setting). */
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
 * Normalizes the levers with respect to the published profile of the chosen model: an
 * incompatible lever (budget on an effort profile, effort on a budget profile, any
 * lever on toggle) must never be sent in the body, even if an old
 * model had left it in the form state.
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
 * Save body. `off` is a kill-switch: effort and budget are removed
 * (the combination is refused by the API, it is never sent). The profile of the
 * chosen model also removes incompatible levers.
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
 * Impact preview parameters: an empty field projects the **removal** of the
 * setting (`clear_*`), like the save with the absent value.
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
 * Creation / edition body of a model: **no** reasoning lever.
 * They live on the role; the model keeps only its published profile.
 */
export function modelFormPayload(form: ModelFormInput): ModelFormInput {
  return {
    model_name: form.model_name,
    source: form.source ?? "manual",
    context_window: form.context_window,
    supports_structured_output: form.supports_structured_output,
  };
}
