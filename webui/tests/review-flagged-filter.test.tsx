/** Review: the flagged-only filter narrows the table to flagged paragraphs. */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ChapterInfo, LlmCatalog, SegmentInfo } from "../src/api";
import { AuthProvider } from "../src/auth";
import { ConfirmProvider } from "../src/help";
import { I18nProvider, SimpleModeProvider } from "../src/i18n";
import { ReviewPage } from "../src/pages/ReviewPage";

const WORK = {
  id: "w1",
  title: "Test work",
  source_language: "zh",
  target_language: "fr",
  chapter_count: 1,
  chapter_status: { translated: 1 },
  cost_usd: 0,
  bible_version: 1,
  active_jobs: 0,
  archived_at: null,
};

const CHAPTER: ChapterInfo = {
  id: "w1.c0001",
  index: 1,
  title: "Chapitre 1",
  char_count: 30,
  segment_count: 3,
  status: "translated",
};

const CATALOG: LlmCatalog = { models: [] };

function segment(index: number, texte: string, status: "accepted" | "flagged"): SegmentInfo {
  return {
    id: `w1.c0001.p0000${index + 1}`,
    index,
    type: "narration",
    source_text: `Source ${index + 1}`,
    char_count: 8,
    translation: {
      id: 10 + index,
      attempt: 1,
      texte,
      model: "b1:m/current",
      status,
      context_hash: `hash-${index}`,
      prompt_version: "v3",
      bible_version: 1,
      created_at: "2026-01-01T00:00:00Z",
      prompt_outdated: false,
    },
    history: [],
    qa: [],
    original_qa: [],
    flag_reasons:
      status === "flagged"
        ? [
            {
              source: "status",
              code: "status_flagged",
              severity: "warning",
              segment_id: null,
              confidence: null,
              count: null,
              detail: "quality checks",
            },
          ]
        : [],
  };
}

function json(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

function setup(segments: SegmentInfo[]) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const raw =
      typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const path = new URL(raw, "http://localhost").pathname;

    if (path === "/api/auth/me") {
      return json({
        id: 1,
        username: "tester",
        role: "admin",
        is_active: true,
        must_change_password: false,
        created_at: "2026-01-01T00:00:00Z",
        last_login_at: null,
        theme: null,
      });
    }
    if (path === "/api/locales") return json({ locales: [] });
    if (path === "/api/works/w1") return json(WORK);
    if (path === "/api/works/w1/chapters") return json([CHAPTER]);
    if (path === "/api/works/w1/chapters/1/segments") return json(segments);
    if (path === "/api/works/w1/chapters/1/proposals") return json([]);
    if (path === "/api/works/w1/chapters/1/author-notes") return json([]);
    if (path === "/api/llm/catalog") return json(CATALOG);
    return json({ detail: "not found" });
  });
  vi.stubGlobal("fetch", fetchMock);

  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/works/w1/review"]}>
        <AuthProvider>
          <SimpleModeProvider>
            <I18nProvider>
              <ConfirmProvider>
                <Routes>
                  <Route path="/works/:workId/review" element={<ReviewPage />} />
                </Routes>
              </ConfirmProvider>
            </I18nProvider>
          </SimpleModeProvider>
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function flaggedOnlyCheckbox() {
  return screen.getByRole("checkbox", { name: /Flagged only/i });
}

class FakeEventSource {
  onmessage: ((event: MessageEvent) => void) | null = null;
  close() {}
}

const FLAGGED = segment(1, "Traduction signalee", "flagged");
const ACCEPTED_ONE = segment(0, "Traduction acceptee", "accepted");
const ACCEPTED_TWO = segment(2, "Autre traduction", "accepted");

beforeEach(() => {
  localStorage.setItem("ui_locale", "en");
  vi.stubGlobal("EventSource", FakeEventSource as unknown as typeof EventSource);
});

afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.unstubAllGlobals();
});

describe("ReviewPage flagged-only filter", () => {
  it("shows every paragraph when the filter is off", async () => {
    setup([ACCEPTED_ONE, FLAGGED, ACCEPTED_TWO]);

    await screen.findByText("Traduction acceptee");
    expect(screen.getByText("Traduction signalee")).toBeTruthy();
    expect(screen.getByText("Autre traduction")).toBeTruthy();
    expect((flaggedOnlyCheckbox() as HTMLInputElement).checked).toBe(false);
    expect(screen.queryByText("1 flagged")).toBeNull();
  });

  it("shows only flagged paragraphs and the count when checked", async () => {
    setup([ACCEPTED_ONE, FLAGGED, ACCEPTED_TWO]);
    await screen.findByText("Traduction acceptee");

    fireEvent.click(flaggedOnlyCheckbox());

    await waitFor(() => expect(screen.queryByText("Traduction acceptee")).toBeNull());
    expect(screen.queryByText("Autre traduction")).toBeNull();
    expect(screen.getByText("Traduction signalee")).toBeTruthy();
    expect(screen.getByText("1 flagged")).toBeTruthy();
  });

  it("restores every paragraph when the filter is unchecked", async () => {
    setup([ACCEPTED_ONE, FLAGGED, ACCEPTED_TWO]);
    await screen.findByText("Traduction acceptee");

    fireEvent.click(flaggedOnlyCheckbox());
    await waitFor(() => expect(screen.queryByText("Traduction acceptee")).toBeNull());

    fireEvent.click(flaggedOnlyCheckbox());

    await screen.findByText("Traduction acceptee");
    expect(screen.getByText("Autre traduction")).toBeTruthy();
    expect(screen.queryByText("1 flagged")).toBeNull();
  });

  it("shows a distinct empty state and clears the filter when nothing is flagged", async () => {
    setup([ACCEPTED_ONE, ACCEPTED_TWO]);
    await screen.findByText("Traduction acceptee");

    fireEvent.click(flaggedOnlyCheckbox());

    await screen.findByText("No flagged paragraph in this chapter.");
    expect(screen.queryByText("Traduction acceptee")).toBeNull();
    expect(screen.queryByText("No paragraph in this chapter.")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Show all paragraphs" }));

    await screen.findByText("Traduction acceptee");
    expect(screen.getByText("Autre traduction")).toBeTruthy();
    expect((flaggedOnlyCheckbox() as HTMLInputElement).checked).toBe(false);
  });
});
