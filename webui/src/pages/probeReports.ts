/** Helpers purs d'affichage des rapports de sondes (V-10b). */

export type ProbeVerdictTone = "ok" | "warn" | "danger" | "neutral";

/** Ton du badge pour un verdict du contrat sonde (`ok` | `alert` | `skipped`). */
export function probeVerdictTone(verdict: string): ProbeVerdictTone {
  if (verdict === "ok") return "ok";
  if (verdict === "alert") return "danger";
  return "neutral";
}

function formatNumber(value: number | null): string {
  if (value === null || !Number.isFinite(value)) return "-";
  return Number.isInteger(value) ? String(value) : value.toFixed(3);
}

/** Valeur mesuree et seuil, separes par une barre oblique. */
export function probeMeasure(value: number | null, threshold: number | null): string {
  return `${formatNumber(value)} / ${formatNumber(threshold)}`;
}
