/** Review: the flag-reason block is rendered only on a flagged row. */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { SegmentInfo } from "../src/api";
import { I18nProvider, SimpleModeProvider } from "../src/i18n";
import { SegmentRow } from "../src/pages/ReviewPage";

const BASE_SEGMENT: SegmentInfo = {
  id: "w1.c0001.p00001",
  index: 0,
  type: "narration",
  source_text: "Source text",
  char_count: 11,
  translation: {
    id: 10,
    attempt: 1,
    texte: "Translated text",
    model: "b1:m/current",
    status: "accepted",
    context_hash: "hash-1",
    prompt_version: "v3",
    bible_version: 1,
    created_at: "2026-01-01T00:00:00Z",
    prompt_outdated: false,
  },
  history: [],
  qa: [],
  original_qa: [],
  flag_reasons: [],
};

const FLAGGED_SEGMENT: SegmentInfo = {
  ...BASE_SEGMENT,
  translation: { ...BASE_SEGMENT.translation!, status: "flagged" },
  flag_severity: "blocking",
  flag_reasons: [
    {
      source: "status",
      code: "status_flagged",
      severity: "warning",
      segment_id: null,
      confidence: null,
      count: null,
      detail: "quality checks",
    },
    {
      source: "deterministic",
      code: "deterministic_check_failed",
      severity: "blocking",
      segment_id: null,
      confidence: null,
      count: null,
      detail: "numbers",
    },
  ],
};

// Forme exacte du signalement (handover bible/glossaire) : une traduction longue
// suivie de trois raisons QA (statut + deux echecs deterministes). Avant le
// separateur textuel, extraire la ligne collait "Flag reason ..." a la fin de la
// traduction ; ce test verrouille la frontiere.
const REPORTED_SEGMENT: SegmentInfo = {
  ...BASE_SEGMENT,
  source_text: "Source text with the place name",
  translation: {
    ...BASE_SEGMENT.translation!,
    texte:
      "Centre de traitement special des dechets no 23 de la Federation de l'Eclat Stellaire",
    status: "flagged",
  },
  flag_severity: "warning",
  flag_reasons: [
    {
      source: "status",
      code: "status_flagged",
      severity: "warning",
      segment_id: null,
      confidence: null,
      count: null,
      detail: "quality checks",
    },
    {
      source: "deterministic",
      code: "deterministic_check_failed",
      severity: "warning",
      segment_id: null,
      confidence: null,
      count: null,
      detail: "gender_agreement",
    },
    {
      source: "deterministic",
      code: "deterministic_check_failed",
      severity: "warning",
      segment_id: null,
      confidence: null,
      count: null,
      detail: "names",
    },
  ],
};

const DRAFT_SEGMENT: SegmentInfo = {
  ...BASE_SEGMENT,
  translation: { ...BASE_SEGMENT.translation!, status: "draft" },
  qa: [
    {
      kind: "deterministic",
      checks: [],
      score: null,
      score_version: null,
      verdict: null,
      judge_model: null,
    },
  ],
};

const HUMAN_SEGMENT: SegmentInfo = {
  ...BASE_SEGMENT,
  translation: { ...BASE_SEGMENT.translation!, model: "human" },
  qa: [
    {
      kind: "deterministic",
      checks: [],
      score: null,
      score_version: null,
      verdict: null,
      judge_model: null,
    },
  ],
};

const UNAVAILABLE_SEGMENT: SegmentInfo = {
  ...BASE_SEGMENT,
  qa: [
    {
      kind: "judge",
      checks: { issues: [], confidence: null, notes: null, unavailable: "truncated" },
      score: null,
      score_version: null,
      verdict: "accepted",
      judge_model: "b1:m/judge",
    },
  ],
};

const UNAVAILABLE_FLAGGED_SEGMENT: SegmentInfo = {
  ...UNAVAILABLE_SEGMENT,
  translation: { ...UNAVAILABLE_SEGMENT.translation!, status: "flagged" },
  flag_reasons: [
    {
      source: "judge",
      code: "judge_unavailable",
      severity: "warning",
      segment_id: null,
      confidence: null,
      count: null,
      detail: "truncated",
    },
  ],
};

function renderRow(segment: SegmentInfo) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <SimpleModeProvider>
        <I18nProvider>
          <table>
            <tbody>
              <SegmentRow
                workId="w1"
                chapterIndex={1}
                segment={segment}
                models={[]}
                canEdit={false}
              />
            </tbody>
          </table>
        </I18nProvider>
      </SimpleModeProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  localStorage.setItem("ui_locale", "en");
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify({ locales: [] }), { status: 200 })),
  );
});

afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.unstubAllGlobals();
});

describe("ReviewPage flag reasons", () => {
  it("renders the reason block on a flagged row", () => {
    renderRow(FLAGGED_SEGMENT);
    expect(screen.getByText("Flag reason")).toBeTruthy();
    expect(screen.getAllByText("Check failed: numbers").length).toBeGreaterThan(0);
    expect(screen.getByText("blocking flag")).toBeTruthy();
  });

  it("renders a warning-only flag as warning, never blocking", () => {
    renderRow({
      ...FLAGGED_SEGMENT,
      flag_severity: "warning",
      flag_reasons: FLAGGED_SEGMENT.flag_reasons!.slice(0, 1),
    });
    expect(screen.getByText("warning flag")).toBeTruthy();
    expect(screen.queryByText("blocking flag")).toBeNull();
  });

  it("does not render the reason block on an accepted row", () => {
    renderRow(BASE_SEGMENT);
    expect(screen.queryByText("Flag reason")).toBeNull();
  });

  it("labels window-level QA and separates it from the translation text", () => {
    renderRow(FLAGGED_SEGMENT);
    const translationCell = screen.getByText("Translated text").closest("td");
    const qaCell = screen.getByText("Window-level QA").closest("td");
    expect(translationCell).not.toBeNull();
    expect(qaCell).not.toBeNull();
    // Copier la cellule de traduction ne ramène jamais les libellés QA/flag.
    expect(translationCell!.textContent).not.toContain("Flag reason");
    expect(translationCell!.textContent).not.toContain("Window-level QA");
    // La cellule QA s'ouvre sur un séparateur textuel réel, pas seulement CSS.
    expect(qaCell!.textContent?.trimStart()).toMatch(/^\|\s*Window-level QA/);
    // Le textContent de la ligne complète est délimité entre traduction et QA.
    const row = translationCell!.closest("tr");
    expect(row?.textContent).toMatch(/Translated text[\s\S]*\|\s*Window-level QA/);
  });

  it("keeps the reported translation plus three reasons unglued", () => {
    renderRow(REPORTED_SEGMENT);
    const translation = REPORTED_SEGMENT.translation!.texte;
    const translationCell = screen.getByText(translation).closest("td");
    const qaCell = screen.getByText("Window-level QA").closest("td");
    expect(translationCell).not.toBeNull();
    expect(qaCell).not.toBeNull();
    // La cellule traduction porte le texte stocke, jamais les libelles QA.
    expect(translationCell!.textContent).toContain(translation);
    expect(translationCell!.textContent).not.toContain("Flag reason");
    expect(translationCell!.textContent).not.toContain("Check failed");
    // La cellule QA s'ouvre sur le separateur textuel, jamais sur la traduction.
    expect(qaCell!.textContent?.trimStart()).toMatch(/^\|\s*Window-level QA/);
    expect(screen.getByText("3 reason(s)")).toBeTruthy();
    expect(screen.getAllByText("Check failed: gender_agreement").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Check failed: names").length).toBeGreaterThan(0);
    // Le textContent de la ligne delimite explicitement les deux cellules : le
    // separateur " | " precede le libelle QA, apres la traduction.
    const rowText = translationCell!.closest("tr")?.textContent ?? "";
    const translationAt = rowText.indexOf(translation);
    const qaAt = rowText.indexOf("| Window-level QA");
    expect(translationAt).toBeGreaterThanOrEqual(0);
    expect(qaAt).toBeGreaterThan(translationAt);
  });

  it("labels paragraph-level QA for a draft", () => {
    renderRow(DRAFT_SEGMENT);
    expect(screen.getByText("Segment QA")).toBeTruthy();
    expect(screen.queryByText("Window-level QA")).toBeNull();
  });

  it("labels paragraph-level QA for a human correction", () => {
    renderRow(HUMAN_SEGMENT);
    expect(screen.getByText("Segment QA")).toBeTruthy();
    expect(screen.queryByText("Window-level QA")).toBeNull();
  });

  it("renders an explicit judge-unavailable marker, never a clean verdict", () => {
    renderRow(UNAVAILABLE_SEGMENT);
    expect(screen.getByText(/Judge unavailable \(truncated\)/)).toBeTruthy();
  });

  it("renders the judge-unavailable flag reason", () => {
    renderRow(UNAVAILABLE_FLAGGED_SEGMENT);
    expect(screen.getAllByText("Judge unavailable: truncated").length).toBeGreaterThan(0);
  });

  it("renders no scope heading on a row without QA", () => {
    renderRow(BASE_SEGMENT);
    expect(screen.queryByText("Window-level QA")).toBeNull();
    expect(screen.queryByText("Segment QA")).toBeNull();
    expect(screen.getAllByText("—").length).toBeGreaterThan(0);
  });
});
