/** Convention horaire : helpers purs partages par la fiche oeuvre.
 *
 * `auto` est la valeur par defaut : le format est resolu depuis le profil de la
 * langue cible (anglais en 12 h, autres cibles en 24 h). La regle "une heure
 * s'ecrit toujours en chiffres" est portee par le prompt, pas par ce reglage.
 */

import type { TimeFormatValue, TranslationPolicy } from "../api";

/** Valeurs proposees, dans l'ordre d'affichage. */
export const TIME_FORMAT_VALUES = ["auto", "12h", "24h"] as const;

export type TimeFormatDraft = TimeFormatValue;

export const DEFAULT_TIME_FORMAT: TimeFormatDraft = "auto";

/** Valeur servie, ou defaut si la reponse est partielle (legacy/corrompue). */
export function timeFormatDraft(
  policy: TranslationPolicy | null | undefined,
): TimeFormatDraft {
  const value = policy?.times;
  return value === "12h" || value === "24h" ? value : DEFAULT_TIME_FORMAT;
}

/** Corps PUT de la convention horaire (cle `times`). */
export function timeFormatPayload(
  draft: TimeFormatDraft,
): { times: TimeFormatDraft } {
  return { times: draft };
}

/** Vrai si le brouillon differe de la valeur servie (changement non enregistre). */
export function timeFormatChanged(
  draft: TimeFormatDraft,
  policy: TranslationPolicy | null | undefined,
): boolean {
  return draft !== timeFormatDraft(policy);
}
