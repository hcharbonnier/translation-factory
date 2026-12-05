import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { WorkDetail } from "../src/api";
import { AuthProvider } from "../src/auth";
import { ConfirmProvider } from "../src/help";
import { I18nProvider, SimpleModeProvider } from "../src/i18n";
import { WorkPage } from "../src/pages/WorkPage";

const WORK: WorkDetail = {
  id: "w1",
  title: "Policy work",
  source_language: "zh",
  target_language: "fr",
  chapter_count: 1,
  chapter_status: { ingested: 1 },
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
    origin: null,
    origin_title: null,
  },
  jobs: [],
  stages: {},
};

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function setup(work: WorkDetail): unknown[] {
  const calls: unknown[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const raw =
        typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
      const url = new URL(raw, "http://localhost");
      const method = (init?.method ?? "GET").toUpperCase();
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      calls.push({ path: url.pathname, method, body });
      if (url.pathname === "/api/auth/me") {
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
      if (url.pathname === "/api/locales") return json({ locales: [] });
      if (url.pathname === "/api/works/w1/config-drift") {
        return json({ deprecated: false, stale_segments: 0, stale_chapters: 0, current_specs: [], stale_specs: [] });
      }
      if (url.pathname === "/api/works/w1/jobs/conflicts") return json([]);
      if (url.pathname === "/api/works/w1/translation-policy" && method === "PUT") {
        return json({ ...body, origin: null, origin_title: null });
      }
      if (url.pathname === "/api/works/w1" && method === "GET") return json(work);
      return json({ detail: "not found" }, 404);
    }),
  );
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

class FakeEventSource {
  onmessage: ((event: MessageEvent) => void) | null = null;
  close() {
    // rien a fermer
  }
}

beforeEach(() => {
  vi.stubGlobal("EventSource", FakeEventSource as unknown as typeof EventSource);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("renders the policy panel and saves the three categories", async () => {
  const calls = setup(WORK);
  await screen.findByRole("heading", { name: /Proper-name translation policy/i });
  const selects = await screen.findAllByRole("combobox");
  expect(selects).toHaveLength(9);
  fireEvent.change(selects[2], { target: { value: "keep" } });
  fireEvent.click(screen.getByRole("button", { name: /Save policy/i }));
  await waitFor(() => {
    const put = calls.find(
      (call) => (call as { path: string; method: string }).path === "/api/works/w1/translation-policy" &&
        (call as { method: string }).method === "PUT",
    ) as { body: Record<string, unknown> } | undefined;
    expect(put?.body).toEqual({
      characters: "auto",
      organizations: "auto",
      places: "keep",
      measurements: {
        distance: "original",
        weight: "original",
        volume: "original",
        area: "original",
        speed: "original",
        temperature: "original",
      },
    });
  });
});

it("saves the measurement panel without resetting names", async () => {
  const namedWork = {
    ...WORK,
    translation_policy: {
      ...WORK.translation_policy,
      characters: "keep" as const,
      organizations: "translate" as const,
    },
  };
  const calls = setup(namedWork);
  await screen.findByRole("heading", { name: /Measurements and units/i });
  const selects = await screen.findAllByRole("combobox");
  fireEvent.change(selects[3], { target: { value: "metric" } });
  fireEvent.click(screen.getByRole("button", { name: /Save measurements/i }));
  await waitFor(() => {
    const put = calls.find(
      (call) => (call as { path: string; method: string }).path === "/api/works/w1/translation-policy" &&
        (call as { method: string }).method === "PUT",
    ) as { body: Record<string, unknown> } | undefined;
    expect(put?.body).toEqual({
      characters: "keep",
      organizations: "translate",
      places: "auto",
      measurements: {
        distance: "metric",
        weight: "original",
        volume: "original",
        area: "original",
        speed: "original",
        temperature: "original",
      },
    });
  });
});

it("shows the inherited origin hint", async () => {
  setup({
    ...WORK,
    translation_policy: { ...WORK.translation_policy, origin: "w0", origin_title: "Tome 0" },
  });
  expect(await screen.findByText(/Inherited from Tome 0/i)).toBeTruthy();
});
