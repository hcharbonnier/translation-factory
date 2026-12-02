/** Politique de traduction des noms : helpers purs partages par la fiche oeuvre.
 *
 * `auto` est la valeur par defaut explicite : les oeuvres existantes ne
 * changent pas de comportement tant qu'un choix local n'est pas enregistre.
 */

import type { NamePolicyValue, TranslationPolicy } from "../api";

export const NAME_POLICY_VALUES = ["auto", "translate", "keep", "meaningful"] as const;

/** Cles des trois categories, dans l'ordre d'affichage (personnages, organisations, lieux). */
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

/** Copie de travail a partir de la politique servie par l'API. */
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

/** Corps PUT : exactement les trois categories, jamais la provenance. */
export function namePolicyPayload(draft: NamePolicyDraft): NamePolicyDraft {
  return {
    characters: draft.characters,
    organizations: draft.organizations,
    places: draft.places,
  };
}

/** Vrai si la politique courante a ete heritee d'une oeuvre de reference. */
export function namePolicyInherited(policy: TranslationPolicy | null | undefined): boolean {
  return Boolean(policy?.origin);
}

/** Vrai si le brouillon differe de la politique servie (active Enregistrer). */
export function namePolicyChanged(
  draft: NamePolicyDraft,
  policy: TranslationPolicy | null | undefined,
): boolean {
  const current = namePolicyDraft(policy);
  return NAME_POLICY_DIMENSIONS.some((dimension) => draft[dimension] !== current[dimension]);
}
