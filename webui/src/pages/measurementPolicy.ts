/** Measurement conventions: pure helpers shared by the work record.
 *
 * `original` is the explicit default value: existing works do not
 * change behavior until a local choice is saved.
 */

import type {
  MeasurementUnitValue,
  TemperatureUnitValue,
  TranslationPolicy,
} from "../api";

/** Keys of the six dimensions, in display order. */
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

/** Served value, or default if the response is partial (legacy/corrupted). */
function pick<T extends string>(value: T | undefined, fallback: T): T {
  return value ?? fallback;
}

/** Working copy from the policy served by the API. */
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

/** PUT body of the measurements: exactly the six dimensions. */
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

/** True if the draft differs from the served measurements (enables Save). */
export function measurementPolicyChanged(
  draft: MeasurementPolicyDraft,
  policy: TranslationPolicy | null | undefined,
): boolean {
  const current = measurementPolicyDraft(policy);
  return MEASUREMENT_DIMENSIONS.some((dimension) => draft[dimension] !== current[dimension]);
}

/** True if a dimension accepts metric/imperial values. */
export function measurementIsTemperature(dimension: MeasurementDimension): boolean {
  return dimension === "temperature";
}

/** Values offered per dimension (temperature excludes metric/imperial). */
export function measurementValues(
  dimension: MeasurementDimension,
): readonly string[] {
  return measurementIsTemperature(dimension)
    ? ["celsius", "fahrenheit", "original"]
    : ["metric", "imperial", "original"];
}
