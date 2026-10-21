import type { Work } from "../api";

/** Indication « que faire maintenant » pour une œuvre.
 *
 * Purement pédagogique : l'application ne bloque jamais une étape, elle se
 * contente de dire dans quel ordre les étapes ont du sens.
 */
export interface NextStep {
  /** Ce qu'il reste à faire, en une phrase. */
  text: string;
  /** Sujet d'aide associé. */
  topic: string;
  /** Ton de l'indication. */
  tone: "info" | "warning" | "success";
}

export function nextStepFor(work: Work): NextStep | null {
  if (work.archived_at) {
    return {
      text: "Cette œuvre est archivée : elle reste consultable, mais aucune étape ne peut plus être lancée.",
      topic: "work.archive",
      tone: "info",
    };
  }
  if (work.active_jobs > 0) {
    return {
      text: "Une étape est en cours : ouvrez la fiche de l'œuvre pour voir où elle en est.",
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
      text: "Étape 2 : préparez le vocabulaire de l'œuvre (pré-passe) avant de traduire.",
      topic: "stage.prepass",
      tone: "info",
    };
  }
  if (stale > 0) {
    return {
      text: `${stale} chapitre(s) sont à refaire (vocabulaire modifié) : relancez la traduction.`,
      topic: "term.stale",
      tone: "warning",
    };
  }
  if (flagged > 0) {
    return {
      text: `${flagged} chapitre(s) contiennent des passages signalés : relisez-les.`,
      topic: "review",
      tone: "warning",
    };
  }
  if (ingested > 0 && translated === 0) {
    return {
      text: "Étape 3 : le vocabulaire est prêt, lancez la traduction.",
      topic: "stage.translate",
      tone: "info",
    };
  }
  if (translated > 0) {
    return {
      text: "Étape 6 : la traduction est en place, vous pouvez exporter le livre.",
      topic: "stage.export",
      tone: "success",
    };
  }
  return null;
}
