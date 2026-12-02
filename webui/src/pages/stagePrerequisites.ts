/** Prerequisites of a pipeline stage, used only for an advisory warning.
 *
 * Launching a stage whose earlier stages have not produced their output stays
 * allowed: this helper says what is missing so the page can warn before the
 * usual conflict/takeover flow. No server rule is duplicated here beyond the
 * data already loaded for the work.
 */

import type { Work } from "../api";

/** The subset of the work detail needed to evaluate the prerequisites. */
export type PrerequisiteWork = Pick<Work, "chapter_status" | "bible_version" | "chapter_count">;

export interface StagePrerequisite {
  /** i18n key of the missing prerequisite label. */
  key: string;
  /** Whether the work currently satisfies this prerequisite. */
  met: boolean;
}

interface PrerequisiteDefinition {
  key: string;
  check: (work: PrerequisiteWork) => boolean;
}

/** `stale` is excluded: a stale chapter still has no final translation. */
function hasTranslatedChapter(work: PrerequisiteWork): boolean {
  const status = work.chapter_status;
  return (status.translated ?? 0) + (status.flagged ?? 0) > 0;
}

const DEFINITIONS: Record<string, PrerequisiteDefinition[]> = {
  prepass: [
    {
      key: "work.prereq.ingested",
      check: (work) => (work.chapter_status.ingested ?? 0) > 0,
    },
  ],
  translate: [
    {
      key: "work.prereq.bible",
      check: (work) => work.bible_version !== null,
    },
    {
      key: "work.prereq.ingested",
      check: (work) => (work.chapter_status.ingested ?? 0) > 0,
    },
  ],
  audit: [{ key: "work.prereq.translated", check: hasTranslatedChapter }],
  export: [{ key: "work.prereq.translated", check: hasTranslatedChapter }],
  pipeline: [
    {
      key: "work.prereq.ingestion_done",
      check: (work) => work.chapter_count > 0,
    },
  ],
};

/** Every prerequisite of a stage, met or not (unknown stages have none). */
export function stagePrerequisites(
  stage: string,
  work: PrerequisiteWork,
): StagePrerequisite[] {
  return (DEFINITIONS[stage] ?? []).map((definition) => ({
    key: definition.key,
    met: definition.check(work),
  }));
}

/** The prerequisites a stage still misses; empty means the launch is nominal. */
export function unmetStagePrerequisites(
  stage: string,
  work: PrerequisiteWork,
): StagePrerequisite[] {
  return stagePrerequisites(stage, work).filter((prerequisite) => !prerequisite.met);
}
