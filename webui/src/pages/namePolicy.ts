/** Name translation policy: pure helpers shared by the work record.
 *
 * `auto` is the explicit default value: existing works do not
 * change behavior until a local choice is saved.
 */

import type { NamePolicyValue, TranslationPolicy } from "../api";

export const NAME_POLICY_VALUES = ["auto", "translate", "keep", "meaningful"] as const;

/** Keys of the three categories, in display order (characters, organizations, places). */
export const NAME_POLICY_DIMENSIONS = ["characters", "organizations", "places"] as const;

export type NamePolicyDimension = (typeof NAME_POLICY_DIMENSIONS)[number];

export interface NamePolicyDraft {
  characters: NamePolicyValue;
  organizations: NamePolicyValue;
  places: NamePolicyValue;
}

export const DEFAULT_NAME_POLICY: NamePolicyDraft = {
  characters: "auto",
  organizations: "auto",
  places: "auto",
};

/** Working copy from the policy served by the API. */
export function namePolicyDraft(policy: TranslationPolicy | null | undefined): NamePolicyDraft {
  if (!policy) {
    return { ...DEFAULT_NAME_POLICY };
  }
  return {
    characters: policy.characters,
    organizations: policy.organizations,
    places: policy.places,
  };
}

/** PUT body: exactly the three categories, never the provenance. */
export function namePolicyPayload(draft: NamePolicyDraft): NamePolicyDraft {
  return {
    characters: draft.characters,
    organizations: draft.organizations,
    places: draft.places,
  };
}

/** True if the current policy was inherited from a reference work. */
export function namePolicyInherited(policy: TranslationPolicy | null | undefined): boolean {
  return Boolean(policy?.origin);
}

/** True if the draft differs from the served policy (enables Save). */
export function namePolicyChanged(
  draft: NamePolicyDraft,
  policy: TranslationPolicy | null | undefined,
): boolean {
  const current = namePolicyDraft(policy);
  return NAME_POLICY_DIMENSIONS.some((dimension) => draft[dimension] !== current[dimension]);
}
