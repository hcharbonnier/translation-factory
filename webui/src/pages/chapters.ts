/** Saisie « chapitres » des options d'étape (WorkPage) — pure et testable (BF-14). */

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
  // Parsing **strict** : toute entrée mal formée bloque le lancement avec un
  // message — jamais transformée en absence de filtre (un run complet et son
  // coût LLM au lieu du sous-ensemble demandé, BF-14).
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
