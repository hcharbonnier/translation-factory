/** Time convention: pure helpers shared by the work record.
 *
 * `auto` is the default value: the format is resolved from the profile of the
 * target language (English in 12 h, other targets in 24 h). The rule "a time
 * is always written in digits" is carried by the prompt, not by this setting.
 */

import type { TimeFormatValue, TranslationPolicy } from "../api";

/** Offered values, in display order. */
export const TIME_FORMAT_VALUES = ["auto", "12h", "24h"] as const;

export type TimeFormatDraft = TimeFormatValue;

export const DEFAULT_TIME_FORMAT: TimeFormatDraft = "auto";

/** Served value, or default if the response is partial (legacy/corrupted). */
export function timeFormatDraft(
  policy: TranslationPolicy | null | undefined,
): TimeFormatDraft {
  const value = policy?.times;
  return value === "12h" || value === "24h" ? value : DEFAULT_TIME_FORMAT;
}

/** PUT body of the time convention (`times` key). */
export function timeFormatPayload(
  draft: TimeFormatDraft,
): { times: TimeFormatDraft } {
  return { times: draft };
}

/** True if the draft differs from the served value (unsaved change). */
export function timeFormatChanged(
  draft: TimeFormatDraft,
  policy: TranslationPolicy | null | undefined,
): boolean {
  return draft !== timeFormatDraft(policy);
}
