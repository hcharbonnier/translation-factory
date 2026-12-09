/** "Chapters" input of the stage options (WorkPage) - pure and testable (BF-14). */

export class ChaptersParseError extends Error {
  readonly entries: string[];

  constructor(entries: string[]) {
    super(`chapitres invalides : ${entries.join(", ")}`);
    this.entries = entries;
  }
}

export function parseChapters(raw: string): number[] | undefined {
  const trimmed = raw.trim();
  if (!trimmed) {
    return undefined;
  }
  // **Strict** parsing: any malformed entry blocks the launch with a
  // message - never transformed into the absence of a filter (a full run and its
  // LLM cost instead of the requested subset, BF-14).
  const entries = trimmed.split(",").map((s) => s.trim());
  const values: number[] = [];
  const invalid: string[] = [];
  for (const entry of entries) {
    const n = Number(entry);
    if (entry !== "" && Number.isInteger(n) && n > 0) {
      values.push(n);
    } else {
      invalid.push(entry);
    }
  }
  if (invalid.length > 0) {
    throw new ChaptersParseError(invalid);
  }
  return values.length > 0 ? values : undefined;
}
