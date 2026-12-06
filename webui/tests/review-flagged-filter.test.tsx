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
  chapter_count: 2,
  chapter_status: { translated: 2 },
  cost_usd: 0,
  bible_version: 1,
  active_jobs: 0,
  archived_at: null,
};

const CATALOG: LlmCatalog = { models: [] };

type SegmentsByChapter = Record<number, SegmentInfo[]>;

function chapterInfo(index: number, segments: SegmentInfo[]): ChapterInfo {
  return {
    id: `w1.c000${index}`,
    index,
    title: `Chapitre ${index}`,
    char_count: segments.length * 10,
    segment_count: segments.length,
    status: "translated",
  };
}

function segment(
  chapter: number,
  index: number,
  texte: string,
  status: "accepted" | "flagged",
): SegmentInfo {
  return {
    id: `w1.c000${chapter}.p${String(index + 1).padStart(5, "0")}`,
    index,
    type: "narration",
    source_text: `Source ${chapter}-${index + 1}`,
    char_count: 8,
    translation: {
      id: chapter * 100 + index,
      attempt: 1,
      texte,
      model: "b1:m/current",
      status,
      context_hash: `hash-${chapter}-${index}`,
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

function buildFetch(byChapter: SegmentsByChapter, deferChapter?: number) {
  let release = () => {};
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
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
    if (path === "/api/works/w1/chapters") {
      const chapters = Object.keys(byChapter)
        .map(Number)
        .sort((a, b) => a - b)
        .map((index) => chapterInfo(index, byChapter[index]));
      return json(chapters);
    }
    const segmentsMatch = path.match(/^\/api\/works\/w1\/chapters\/(\d+)\/segments$/);
    if (segmentsMatch) {
      const chapter = Number(segmentsMatch[1]);
      if (chapter === deferChapter) {
        await gate;
      }
      return json(byChapter[chapter] ?? []);
    }
    if (/^\/api\/works\/w1\/chapters\/\d+\/(proposals|author-notes)$/.test(path)) {
      return json([]);
    }
    if (path === "/api/llm/catalog") return json(CATALOG);
    return json({ detail: "not found" });
  });
  return { fetchMock, release };
}

function setup(byChapter: SegmentsByChapter, options: { deferChapter?: number } = {}) {
  const { fetchMock, release } = buildFetch(byChapter, options.deferChapter);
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
  return { release, fetchMock };
}

function flaggedOnlyCheckbox() {
  return screen.getByRole("checkbox", { name: /Flagged only/i });
}

class FakeEventSource {
  onmessage: ((event: MessageEvent) => void) | null = null;
  close() {}
}

const FLAGGED = segment(1, 1, "Traduction signalee", "flagged");
const ACCEPTED_ONE = segment(1, 0, "Traduction acceptee", "accepted");
const ACCEPTED_TWO = segment(1, 2, "Autre traduction", "accepted");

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
    setup({ 1: [ACCEPTED_ONE, FLAGGED, ACCEPTED_TWO] });

    await screen.findByText("Traduction acceptee");
    expect(screen.getByText("Traduction signalee")).toBeTruthy();
    expect(screen.getByText("Autre traduction")).toBeTruthy();
    expect((flaggedOnlyCheckbox() as HTMLInputElement).checked).toBe(false);
    expect(screen.queryByText("1 flagged")).toBeNull();
  });

  it("shows only flagged paragraphs and the count when checked", async () => {
    setup({ 1: [ACCEPTED_ONE, FLAGGED, ACCEPTED_TWO] });
    await screen.findByText("Traduction acceptee");

    fireEvent.click(flaggedOnlyCheckbox());

    await waitFor(() => expect(screen.queryByText("Traduction acceptee")).toBeNull());
    expect(screen.queryByText("Autre traduction")).toBeNull();
    expect(screen.getByText("Traduction signalee")).toBeTruthy();
    expect(screen.getByText("1 flagged")).toBeTruthy();
  });

  it("restores every paragraph when the filter is unchecked", async () => {
    setup({ 1: [ACCEPTED_ONE, FLAGGED, ACCEPTED_TWO] });
    await screen.findByText("Traduction acceptee");

    fireEvent.click(flaggedOnlyCheckbox());
    await waitFor(() => expect(screen.queryByText("Traduction acceptee")).toBeNull());

    fireEvent.click(flaggedOnlyCheckbox());

    await screen.findByText("Traduction acceptee");
    expect(screen.getByText("Autre traduction")).toBeTruthy();
    expect(screen.queryByText("1 flagged")).toBeNull();
  });

  it("shows a distinct empty state and clears the filter when nothing is flagged", async () => {
    setup({ 1: [ACCEPTED_ONE, ACCEPTED_TWO] });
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

  it("does not flash an empty state while segments are loading", async () => {
    const { release, fetchMock } = setup({ 1: [FLAGGED] }, { deferChapter: 1 });

    const checkbox = await screen.findByRole("checkbox", { name: /Flagged only/i });
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(([input]) =>
          String(input).includes("/works/w1/chapters/1/segments"),
        ),
      ).toBe(true),
    );
    fireEvent.click(checkbox);

    expect(screen.queryByText("1 flagged")).toBeNull();
    expect(screen.queryByText("No paragraph in this chapter.")).toBeNull();
    expect(screen.queryByText("No flagged paragraph in this chapter.")).toBeNull();

    release();

    await screen.findByText("Traduction signalee");
    expect(screen.getByText("1 flagged")).toBeTruthy();
  });

  it("keeps the filter active when switching chapter", async () => {
    setup({
      1: [ACCEPTED_ONE, FLAGGED],
      2: [
        segment(2, 0, "Chapitre deux normal", "accepted"),
        segment(2, 1, "Chapitre deux signale", "flagged"),
      ],
    });
    await screen.findByText("Traduction acceptee");

    fireEvent.click(flaggedOnlyCheckbox());
    await waitFor(() => expect(screen.queryByText("Traduction acceptee")).toBeNull());

    const select = screen.getByRole("combobox");
    await waitFor(() => expect((select as HTMLSelectElement).options.length).toBe(2));
    fireEvent.change(select, { target: { value: "2" } });

    await screen.findByText("Chapitre deux signale");
    expect(screen.queryByText("Chapitre deux normal")).toBeNull();
    expect((flaggedOnlyCheckbox() as HTMLInputElement).checked).toBe(true);
    expect(screen.getByText("1 flagged")).toBeTruthy();
  });
});
