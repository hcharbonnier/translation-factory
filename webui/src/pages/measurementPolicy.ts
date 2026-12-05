/** Conventions de mesures : helpers purs partages par la fiche oeuvre.
 *
 * `original` est la valeur par defaut explicite : les oeuvres existantes ne
 * changent pas de comportement tant qu'un choix local n'est pas enregistre.
 */

import type {
  MeasurementUnitValue,
  TemperatureUnitValue,
  TranslationPolicy,
} from "../api";

/** Cles des six dimensions, dans l'ordre d'affichage. */
export const MEASUREMENT_DIMENSIONS = [
  "distance",
  "weight",
  "volume",
  "area",
  "speed",
  "temperature",
] as const;

export type MeasurementDimension = (typeof MEASUREMENT_DIMENSIONS)[number];

export interface MeasurementPolicyDraft {
  distance: MeasurementUnitValue;
  weight: MeasurementUnitValue;
  volume: MeasurementUnitValue;
  area: MeasurementUnitValue;
  speed: MeasurementUnitValue;
  temperature: TemperatureUnitValue;
}

export const DEFAULT_MEASUREMENT_POLICY: MeasurementPolicyDraft = {
  distance: "original",
  weight: "original",
  volume: "original",
  area: "original",
  speed: "original",
  temperature: "original",
};

/** Valeur servie, ou defaut si la reponse est partielle (legacy/corrompue). */
function pick<T extends string>(value: T | undefined, fallback: T): T {
  return value ?? fallback;
}

/** Copie de travail a partir de la politique servie par l'API. */
export function measurementPolicyDraft(
  policy: TranslationPolicy | null | undefined,
): MeasurementPolicyDraft {
  const measurements = policy?.measurements;
  if (!measurements) {
    return { ...DEFAULT_MEASUREMENT_POLICY };
  }
  return {
    distance: pick(measurements.distance, DEFAULT_MEASUREMENT_POLICY.distance),
    weight: pick(measurements.weight, DEFAULT_MEASUREMENT_POLICY.weight),
    volume: pick(measurements.volume, DEFAULT_MEASUREMENT_POLICY.volume),
    area: pick(measurements.area, DEFAULT_MEASUREMENT_POLICY.area),
    speed: pick(measurements.speed, DEFAULT_MEASUREMENT_POLICY.speed),
    temperature: pick(measurements.temperature, DEFAULT_MEASUREMENT_POLICY.temperature),
  };
}

/** Corps PUT des mesures : exactement les six dimensions. */
export function measurementPolicyPayload(
  draft: MeasurementPolicyDraft,
): MeasurementPolicyDraft {
  return {
    distance: draft.distance,
    weight: draft.weight,
    volume: draft.volume,
    area: draft.area,
    speed: draft.speed,
    temperature: draft.temperature,
  };
}

/** Vrai si le brouillon differe des mesures servies (active Enregistrer). */
export function measurementPolicyChanged(
  draft: MeasurementPolicyDraft,
  policy: TranslationPolicy | null | undefined,
): boolean {
  const current = measurementPolicyDraft(policy);
  return MEASUREMENT_DIMENSIONS.some((dimension) => draft[dimension] !== current[dimension]);
}

/** Vrai si une dimension accepte les valeurs metriques/imperiales. */
export function measurementIsTemperature(dimension: MeasurementDimension): boolean {
  return dimension === "temperature";
}

/** Valeurs proposees par dimension (temperature exclut metric/imperial). */
export function measurementValues(
  dimension: MeasurementDimension,
): readonly string[] {
  return measurementIsTemperature(dimension)
    ? ["celsius", "fahrenheit", "original"]
    : ["metric", "imperial", "original"];
}
