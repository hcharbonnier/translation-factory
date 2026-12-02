/** Pure view model for job progress gauges (W6 detail).
 *
 * The backend keeps the legacy `{phase, current, total, message}` updated and
 * may add `overall` / `task` counters. This module decides what the work page
 * renders: a global gauge plus the current-task gauge when the structured
 * fields exist, otherwise the legacy single gauge. Keeping it pure makes the
 * rendering rules testable without a DOM.
 */

export interface ProgressCounter {
  current?: number;
  total?: number;
  unit?: string;
  label?: string;
}

export interface JobProgressInput {
  phase?: string;
  current?: number;
  total?: number;
  message?: string;
  overall?: ProgressCounter | null;
  task?: ProgressCounter | null;
}

export interface CounterView {
  ratio: number | null;
  count: string;
  unitKey: string | null;
  unitText: string;
  labelKey: string | null;
  labelText: string;
}

export interface ProgressView {
  overall: CounterView | null;
  task: CounterView | null;
  legacy: {
    ratio: number | null;
    count: string;
    phase: string;
    message: string;
  };
}

const STAGES = new Set(["prepass", "translate", "qa", "audit"]);
const TASKS = new Set([
  "map",
  "summaries",
  "reduction",
  "nomenclature",
  "style",
  "naming",
  "review",
  "freeze",
  "heritage",
  "translation",
  "qa",
  "seam",
  "second_chance",
  "delta",
  "re_translation",
  "audit_checks",
  "tu_vous",
  "style_metrics",
  "style_drift",
  "audit_correction",
]);
const UNITS = new Set([
  "chapters",
  "segments",
  "windows",
  "arcs",
  "findings",
  "calls",
  "rounds",
  "steps",
]);

function ratioOf(current?: number, total?: number): number | null {
  if (typeof current !== "number" || typeof total !== "number" || total <= 0) {
    return null;
  }
  return Math.min(1, Math.max(0, current / total));
}

function countOf(current?: number, total?: number): string {
  if (typeof current !== "number" || typeof total !== "number") {
    return "";
  }
  return `${current}/${total}`;
}

function counterView(
  value: ProgressCounter | null | undefined,
  kind: "stage" | "task",
): CounterView | null {
  if (!value) {
    return null;
  }
  const label = value.label ?? "";
  const knownLabel = kind === "stage" ? STAGES.has(label) : TASKS.has(label);
  const unit = value.unit ?? "";
  return {
    ratio: ratioOf(value.current, value.total),
    count: countOf(value.current, value.total),
    unitKey: UNITS.has(unit) ? `work.progress.unit.${unit}` : null,
    unitText: unit,
    labelKey: knownLabel ? `work.progress.${kind}.${label}` : null,
    labelText: label,
  };
}

export function progressView(progress: JobProgressInput): ProgressView {
  return {
    overall: counterView(progress.overall, "stage"),
    task: counterView(progress.task, "task"),
    legacy: {
      ratio: ratioOf(progress.current, progress.total),
      count: countOf(progress.current, progress.total),
      phase: progress.phase ?? "",
      message: progress.message ?? "",
    },
  };
}
