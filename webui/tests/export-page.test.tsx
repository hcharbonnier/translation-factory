import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Job, WorkDetail } from "../src/api";
import { AuthProvider } from "../src/auth";
import { I18nProvider, SimpleModeProvider } from "../src/i18n";
import { ExportPage } from "../src/pages/ExportPage";

const BASE_WORK: WorkDetail = {
  id: "w1",
  title: "Test work",
  source_language: "zh",
  target_language: "fr",
  chapter_count: 3,
  chapter_status: {},
  cost_usd: 0,
  bible_version: 1,
  active_jobs: 0,
  archived_at: null,
  relations: [],
  translations: {
    performed: 0,
    flagged: 0,
    flagged_pct: 0,
    translator_performed: 0,
    translator_flagged: 0,
    translator_flagged_pct: 0,
    second_chance_used: 0,
    second_chance_repaired: 0,
    flagged_original: 0,
    second_chance_repair_pct: 0,
  },
  translation_policy: {
    characters: "auto",
    organizations: "auto",
    places: "auto",
    measurements: {
      distance: "original",
      weight: "original",
      volume: "original",
      area: "original",
      speed: "original",
      temperature: "original",
    },
    times: "auto",
    origin: null,
    origin_title: null,
    confirmed_at: null,
  },
  jobs: [],
  stages: {},
};

function makeWork(overrides: Partial<WorkDetail> = {}): WorkDetail {
  return { ...BASE_WORK, ...overrides };
}

function makeExportJob(overrides: Partial<Job> = {}): Job {
  return {
    id: 7,
    work_id: "w1",
    stage: "export",
    status: "done",
    params: {},
    progress: null,
    result: {
      epub_artifact: "ZXhwb3J0L3cxLmVwdWI",
      jsonl_artifact: "ZXhwb3J0L3cxLmpzb25s",
      chapter_count: 3,
      segment_count: 8,
    },
    error: null,
    triggered_by: "tester",
    started_at: null,
    finished_at: "2026-01-01T00:00:00Z",
    ...overrides,
  };
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

interface State {
  work: WorkDetail;
}

interface RecordedCall {
  path: string;
  method: string;
}

function mockApi(state: State): RecordedCall[] {
  const calls: RecordedCall[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const raw =
      typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const url = new URL(raw, "http://localhost");
    const path = url.pathname;
    const method = (init?.method ?? "GET").toUpperCase();
    calls.push({ path, method });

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
    if (path === "/api/works/w1" && method === "GET") return json(state.work);
    return json({ detail: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return calls;
}

class FakeEventSource {
  onmessage: ((event: MessageEvent) => void) | null = null;
  close() {
    // rien a fermer dans le test
  }
}

function setup(state: State): RecordedCall[] {
  const calls = mockApi(state);
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/works/w1/export"]}>
        <AuthProvider>
          <SimpleModeProvider>
            <I18nProvider>
              <Routes>
                <Route path="/works/:workId/export" element={<ExportPage />} />
              </Routes>
            </I18nProvider>
          </SimpleModeProvider>
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return calls;
}

/** Laisse les requetes initiales se resoudre sous minuteurs simules. */
async function flushInitialQueries(): Promise<void> {
  await act(async () => {
    for (let i = 0; i < 10; i += 1) await Promise.resolve();
  });
}

beforeEach(() => {
  vi.stubGlobal("EventSource", FakeEventSource as unknown as typeof EventSource);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("ExportPage download safeguards", () => {
  it("renders the download links when the export exposes artifact ids", async () => {
    setup({ work: makeWork({ jobs: [makeExportJob()] }) });

    const epub = await screen.findByRole("link", { name: /Download the EPUB/i });
    const jsonl = screen.getByRole("link", { name: /Download the JSONL/i });
    expect(epub.getAttribute("href")).toBe("/api/artifacts/ZXhwb3J0L3cxLmVwdWI");
    expect(jsonl.getAttribute("href")).toBe("/api/artifacts/ZXhwb3J0L3cxLmpzb25s");
    expect(screen.queryByText(/No downloadable file for this export yet/i)).toBeNull();
  });

  it("shows an explicit note instead of links when the export has no artifact ids", async () => {
    setup({
      work: makeWork({
        jobs: [
          makeExportJob({
            result: { chapter_count: 0, segment_count: 0 },
          }),
        ],
      }),
    });

    expect(await screen.findByText(/No downloadable file for this export yet/i)).toBeTruthy();
    expect(screen.queryByRole("link", { name: /Download the EPUB/i })).toBeNull();
    expect(screen.queryByRole("link", { name: /Download the JSONL/i })).toBeNull();
  });

  it("surfaces the export failure reason and never renders empty links", async () => {
    const reason =
      "aucune traduction finale a exporter pour w1 : lancer l'etape Translate avant l'Export";
    setup({
      work: makeWork({
        jobs: [makeExportJob({ status: "failed", result: null, error: reason })],
      }),
    });

    expect(await screen.findByText(reason)).toBeTruthy();
    expect(screen.queryByRole("link", { name: /Download the EPUB/i })).toBeNull();
    expect(screen.getByText(/No downloadable file for this export yet/i)).toBeTruthy();
  });

  it("stops polling when a terminal export arrives without any result", async () => {
    vi.useFakeTimers();
    try {
      const state = {
        work: makeWork({
          jobs: [makeExportJob({ status: "done", result: null })],
        }),
      };
      const calls = setup(state);
      await flushInitialQueries();
      expect(screen.getByText(/No downloadable file for this export yet/i)).toBeTruthy();

      const workCalls = () => calls.filter((call) => call.path === "/api/works/w1").length;
      const settled = workCalls();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(12000);
      });
      expect(workCalls()).toBe(settled);
    } finally {
      vi.useRealTimers();
    }
  });

  it("polls a running export, then stops once the job is terminal", async () => {
    vi.useFakeTimers();
    try {
      const state: State = {
        work: makeWork({ jobs: [makeExportJob({ status: "running", result: null })] }),
      };
      const calls = setup(state);

      // Laisse les requetes initiales (auth, locales, oeuvre) se resoudre : les
      // microtaches sont reelles, seuls les minuteurs sont simules.
      await flushInitialQueries();
      expect(screen.getByText(/Job #7/)).toBeTruthy();
      expect(screen.queryByRole("link", { name: /Download the EPUB/i })).toBeNull();

      state.work = makeWork({ jobs: [makeExportJob()] });
      const workCalls = () => calls.filter((call) => call.path === "/api/works/w1").length;

      // Un seul intervalle de 4 s suffit : le repli au polling rafraichit
      // l'oeuvre meme sans evenement SSE, puis s'arrete au statut terminal.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(4000);
        // Le fetch declenche par l'intervalle est asynchrone : laisser ses
        // microtaches se resoudre, puis purger le minuteur du scheduler React
        // avant d'observer le DOM.
        for (let i = 0; i < 10; i += 1) await Promise.resolve();
        await vi.advanceTimersByTimeAsync(1);
        for (let i = 0; i < 10; i += 1) await Promise.resolve();
      });
      const epub = screen.getByRole("link", { name: /Download the EPUB/i });
      expect(epub.getAttribute("href")).toBe("/api/artifacts/ZXhwb3J0L3cxLmVwdWI");
      const settled = workCalls();

      await act(async () => {
        await vi.advanceTimersByTimeAsync(8000);
      });
      expect(workCalls()).toBe(settled);
    } finally {
      vi.useRealTimers();
    }
  });
});
