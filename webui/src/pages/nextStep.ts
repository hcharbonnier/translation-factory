import type { Work } from "../api";

/** Indication « que faire maintenant » pour une œuvre.
 *
 * Purement pédagogique : l'application ne bloque jamais une étape, elle se
 * contente de dire dans quel ordre les étapes ont du sens.
 *
 * On ne renvoie jamais une phrase construite ici : la clé d'interface et ses
 * paramètres, que l'appelant traduit via `t()`.
 */
export interface NextStep {
  /** Clé de la chaîne d'interface : ce qu'il reste à faire. */
  key: string;
  /** Paramètres interpolés dans la chaîne (valeurs dynamiques). */
  params?: Record<string, string | number>;
  /** Sujet d'aide associé. */
  topic: string;
  /** Ton de l'indication. */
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
  // Tant que des chapitres restent `ingested`, la traduction reste la prochaine
  // étape — y compris après un run partiel (interrupté ou échoué) : proposer
  // l'export d'une œuvre incomplète serait trompeur (BF-13).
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
