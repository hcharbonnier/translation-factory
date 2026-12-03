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
  });

  it("does not render the reason block on an accepted row", () => {
    renderRow(BASE_SEGMENT);
    expect(screen.queryByText("Flag reason")).toBeNull();
  });
});
