import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Job, WorkDetail } from "../src/api";
import { AuthProvider } from "../src/auth";
import { ConfirmProvider } from "../src/help";
import { I18nProvider, SimpleModeProvider } from "../src/i18n";
import { WorkPage } from "../src/pages/WorkPage";

const BASE_WORK: WorkDetail = {
  id: "w1",
  title: "Test work",
  source_language: "zh",
  target_language: "fr",
  chapter_count: 0,
  chapter_status: {},
  cost_usd: 0,
  bible_version: null,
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

function makeJob(overrides: Partial<Job> = {}): Job {
  return {
    id: 7,
    work_id: "w1",
    stage: "translate",
    status: "done",
    params: {},
    progress: null,
    result: { chapters: 2 },
    error: null,
    triggered_by: "tester",
    started_at: null,
    finished_at: null,
    ...overrides,
  };
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

interface RecordedCall {
  path: string;
  method: string;
  body: unknown;
}

function mockApi(work: WorkDetail): RecordedCall[] {
  const calls: RecordedCall[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const raw =
      typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const url = new URL(raw, "http://localhost");
    const path = url.pathname;
    const method = (init?.method ?? "GET").toUpperCase();
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ path, method, body });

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
    if (path === "/api/works/w1/config-drift") {
      return json({
        deprecated: false,
        stale_segments: 0,
        stale_chapters: 0,
        current_specs: [],
        stale_specs: [],
      });
    }
    if (path === "/api/works/w1/jobs/conflicts") return json([]);
    if (path === "/api/works/w1" && method === "GET") return json(work);
    if (path === "/api/works/w1/jobs" && method === "POST") {
      return json(makeJob({ id: 8, status: "running" }));
    }
    return json({ detail: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return calls;
}

class FakeEventSource {
  onmessage: ((event: MessageEvent) => void) | null = null;
  close() {
    // rien à fermer dans le test
  }
}

function setup(work: WorkDetail): RecordedCall[] {
  const calls = mockApi(work);
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/works/w1"]}>
        <AuthProvider>
          <SimpleModeProvider>
            <I18nProvider>
              <ConfirmProvider>
                <Routes>
                  <Route path="/works/:workId" element={<WorkPage />} />
                </Routes>
              </ConfirmProvider>
            </I18nProvider>
          </SimpleModeProvider>
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return calls;
}

function stageCard(label: RegExp): HTMLElement {
  const heading = screen.getByRole("heading", { name: label });
  const card = heading.closest("li");
  if (!card) throw new Error("stage card not found");
  return card as HTMLElement;
}

function buttonStartingWith(container: HTMLElement, text: string): HTMLButtonElement {
  const button = Array.from(container.querySelectorAll("button")).find((candidate) =>
    (candidate.textContent ?? "").trim().startsWith(text),
  );
  if (!button) throw new Error(`button starting with "${text}" not found`);
  return button;
}

beforeEach(() => {
  vi.stubGlobal("EventSource", FakeEventSource as unknown as typeof EventSource);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("WorkPage stage prerequisites warning", () => {
  it("warns before launching translation without a pre-pass, cancel issues no job", async () => {
    const calls = setup(
      makeWork({ chapter_count: 2, chapter_status: { ingested: 2 }, bible_version: null }),
    );

    await screen.findByRole("heading", { name: /3\. Translate/i });
    const launch = await waitFor(() => buttonStartingWith(stageCard(/3\. Translate/i), "Start"));
    fireEvent.click(launch);

    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText(/Prerequisites not met/i)).toBeTruthy();
    expect(within(dialog).getByText(/pre-pass \(Bible\) result/i)).toBeTruthy();
    expect(within(dialog).getByText(/Nothing is blocked/i)).toBeTruthy();

    fireEvent.click(within(dialog).getByRole("button", { name: /cancel/i }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(calls.filter((call) => call.path === "/api/works/w1/jobs" && call.method === "POST")).toHaveLength(0);
  });

  it("confirms the warning then proceeds to create the job", async () => {
    const calls = setup(
      makeWork({ chapter_count: 2, chapter_status: { ingested: 2 }, bible_version: null }),
    );

    await screen.findByRole("heading", { name: /3\. Translate/i });
    const launch = await waitFor(() => buttonStartingWith(stageCard(/3\. Translate/i), "Start"));
    fireEvent.click(launch);

    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: /Launch anyway/i }));

    await waitFor(() => {
      const posts = calls.filter(
        (call) => call.path === "/api/works/w1/jobs" && call.method === "POST",
      );
      expect(posts).toHaveLength(1);
      expect(posts[0].body).toMatchObject({ stage: "translate" });
    });
  });

  it("warns on the full pipeline launch when ingestion has produced nothing", async () => {
    const calls = setup(makeWork({ chapter_count: 0, chapter_status: {} }));

    const pipeline = await waitFor(() => {
      const button = screen
        .getAllByRole("button")
        .find((candidate) => (candidate.textContent ?? "").includes("Run the whole pipeline"));
      if (!button) throw new Error("pipeline button not ready");
      return button;
    });
    fireEvent.click(pipeline);

    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText(/Prerequisites not met/i)).toBeTruthy();
    expect(within(dialog).getByText(/completed ingestion/i)).toBeTruthy();

    fireEvent.click(within(dialog).getByRole("button", { name: /cancel/i }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(
      calls.filter((call) => call.path === "/api/works/w1/jobs" && call.method === "POST"),
    ).toHaveLength(0);
  });
});

describe("WorkPage completed stage actions", () => {
  it("labels the displayed-settings relaunch explicitly and keeps both rerun paths", async () => {
    setup(
      makeWork({
        chapter_count: 2,
        chapter_status: { translated: 2 },
        bible_version: 1,
        jobs: [makeJob()],
      }),
    );

    await screen.findByRole("heading", { name: /3\. Translate/i });
    const card = stageCard(/3\. Translate/i);
    await waitFor(() =>
      expect(
        within(card).getByRole("button", { name: /Relaunch \(shown settings\)/i }),
      ).toBeTruthy(),
    );

    const shown = within(card).getByRole("button", { name: /Relaunch \(shown settings\)/i });
    const original = within(card).getByRole("button", { name: /Redo \(same settings\)/i });
    expect(shown).toBeTruthy();
    expect(original).toBeTruthy();
    expect(within(card).queryByRole("button", { name: /^Start/ })).toBeNull();
  });
});
