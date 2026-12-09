import type { Work } from "../api";

/** "What to do now" indication for a work.
 *
 * Purely pedagogical: the application never blocks a stage, it only
 * says in what order the stages make sense.
 *
 * A sentence is never built here: only the interface key and its
 * parameters, which the caller translates via `t()`.
 */
export interface NextStep {
  /** Interface string key: what remains to be done. */
  key: string;
  /** Parameters interpolated in the string (dynamic values). */
  params?: Record<string, string | number>;
  /** Associated help topic. */
  topic: string;
  /** Tone of the indication. */
  tone: "info" | "warning" | "success";
}

export function nextStepFor(work: Work): NextStep | null {
  if (work.archived_at) {
    return {
      key: "dashboard.next.archived",
      topic: "work.archive",
      tone: "info",
    };
  }
  if (work.active_jobs > 0) {
    return {
      key: "dashboard.next.running",
      topic: "job.progress",
      tone: "info",
    };
  }
  const status = work.chapter_status ?? {};
  const stale = status.stale ?? 0;
  const flagged = status.flagged ?? 0;
  const translated = status.translated ?? 0;
  const ingested = status.ingested ?? 0;

  if (work.bible_version === null) {
    return {
      key: "dashboard.next.prepass_step",
      topic: "stage.prepass",
      tone: "info",
    };
  }
  if (stale > 0) {
    return {
      key: "dashboard.next.stale",
      params: { chapters: stale },
      topic: "term.stale",
      tone: "warning",
    };
  }
  if (flagged > 0) {
    return {
      key: "dashboard.next.flagged",
      params: { chapters: flagged },
      topic: "review",
      tone: "warning",
    };
  }
  // As long as chapters remain `ingested`, translation stays the next
  // stage - including after a partial run (interrupted or failed): offering
  // the export of an incomplete work would be misleading (BF-13).
  if (ingested > 0) {
    return {
      key: "dashboard.next.translate_step",
      topic: "stage.translate",
      tone: "info",
    };
  }
  if (translated > 0) {
    return {
      key: "dashboard.next.export_step",
      topic: "stage.export",
      tone: "success",
    };
  }
  return null;
}
