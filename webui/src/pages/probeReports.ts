/** Pure display helpers of probe reports (V-10b). */

export type ProbeVerdictTone = "ok" | "warn" | "danger" | "neutral";

/** Badge tone for a probe contract verdict (`ok` | `alert` | `skipped`). */
export function probeVerdictTone(verdict: string): ProbeVerdictTone {
  if (verdict === "ok") return "ok";
  if (verdict === "alert") return "danger";
  return "neutral";
}

function formatNumber(value: number | null): string {
  if (value === null || !Number.isFinite(value)) return "-";
  return Number.isInteger(value) ? String(value) : value.toFixed(3);
}

/** Measured value and threshold, separated by a slash. */
export function probeMeasure(value: number | null, threshold: number | null): string {
  return `${formatNumber(value)} / ${formatNumber(threshold)}`;
}
