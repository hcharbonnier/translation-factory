/** Prerequisites of a pipeline stage, used only for an advisory warning.
 *
 * Launching a stage whose earlier stages have not produced their output stays
 * allowed: this helper says what is missing so the page can warn before the
 * usual conflict/takeover flow. No server rule is duplicated here beyond the
 * data already loaded for the work.
 *
 * Missing or partial work data is treated as "unknown", never as "unmet": the
 * advisory warning must not fire on data the page does not actually have.
 */

/** The subset of the work detail needed to evaluate the prerequisites. */
export interface PrerequisiteWork {
  chapter_status?: Record<string, number> | null;
  bible_version?: number | null;
  chapter_count?: number | null;
}

export interface StagePrerequisite {
  /** i18n key of the missing prerequisite label. */
  key: string;
  /** Whether the work currently satisfies this prerequisite. */
  met: boolean;
}

interface PrerequisiteDefinition {
  key: string;
  check: (work: PrerequisiteWork | null | undefined) => boolean;
}

function chapterStatus(
  work: PrerequisiteWork | null | undefined,
): Record<string, number> | null {
  const status = work?.chapter_status;
  return status && typeof status === "object" ? status : null;
}

/** Unknown statuses (no `chapter_status`) count as met to avoid false warnings. */
function hasIngestedChapter(work: PrerequisiteWork | null | undefined): boolean {
  const status = chapterStatus(work);
  return status ? (status.ingested ?? 0) > 0 : true;
}

/** An absent `bible_version` field is unknown; an explicit `null` is unmet. */
function hasBible(work: PrerequisiteWork | null | undefined): boolean {
  if (work?.bible_version === undefined) return true;
  return work.bible_version !== null;
}

/** `stale` is excluded: a stale chapter still has no final translation. */
function hasTranslatedChapter(work: PrerequisiteWork | null | undefined): boolean {
  const status = chapterStatus(work);
  if (!status) return true;
  return (status.translated ?? 0) + (status.flagged ?? 0) > 0;
}

/** An absent or non-numeric chapter count is unknown, so it never warns. */
function hasChapters(work: PrerequisiteWork | null | undefined): boolean {
  const count = work?.chapter_count;
  if (typeof count !== "number" || !Number.isFinite(count)) return true;
  return count > 0;
}

const DEFINITIONS: Record<string, PrerequisiteDefinition[]> = {
  prepass: [{ key: "work.prereq.ingested", check: hasIngestedChapter }],
  translate: [
    { key: "work.prereq.bible", check: hasBible },
    { key: "work.prereq.ingested", check: hasIngestedChapter },
  ],
  audit: [{ key: "work.prereq.translated", check: hasTranslatedChapter }],
  export: [{ key: "work.prereq.translated", check: hasTranslatedChapter }],
  pipeline: [{ key: "work.prereq.ingestion_done", check: hasChapters }],
};

/** Every prerequisite of a stage, met or not (unknown stages have none). */
export function stagePrerequisites(
  stage: string,
  work: PrerequisiteWork | null | undefined,
): StagePrerequisite[] {
  return (DEFINITIONS[stage] ?? []).map((definition) => ({
    key: definition.key,
    met: definition.check(work),
  }));
}

/** The prerequisites a stage still misses; empty means the launch is nominal. */
export function unmetStagePrerequisites(
  stage: string,
  work: PrerequisiteWork | null | undefined,
): StagePrerequisite[] {
  return stagePrerequisites(stage, work).filter((prerequisite) => !prerequisite.met);
}
