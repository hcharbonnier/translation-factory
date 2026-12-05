import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../src/App";
import { AuthProvider } from "../src/auth";
import { ConfirmProvider, PromptProvider } from "../src/help";
import { I18nProvider, SimpleModeProvider } from "../src/i18n";
import { AnalyticsPage } from "../src/pages/AnalyticsPage";

const ADMIN = {
  id: 1,
  username: "admin",
  role: "admin",
  is_active: true,
  must_change_password: false,
  created_at: "2026-01-01T00:00:00Z",
  last_login_at: null,
  theme: null,
};

const WORKS = [
  {
    id: "w1",
    title: "Alpha",
    source_language: "zh-s",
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
    translation_policy: {},
  },
];

function analyticsBody(overrides: Record<string, unknown> = {}) {
  return {
    generated_at: "2026-01-01T00:00:00Z",
    window: { days: 30, all_time: false, since: "2025-12-02T00:00:00Z", until: "2026-01-01T00:00:00Z" },
    work: null,
    volumes: {
      scope: "all-time",
      works: { total: 2, archived: 1, active: 1 },
      chapters: {
        total: 4,
        ingested: 1,
        translated: 2,
        finalized: 1,
        flagged: 1,
        stale: 1,
        translated_pct: 50.0,
        finalized_pct: 25.0,
      },
      segments: {
        total: 4,
        translated: 3,
        finalized: 1,
        flagged: 1,
        draft: 1,
        coverage_pct: 75.0,
        finalized_pct: 25.0,
      },
      entities: { total: 1, aliases: 1, decisions: 1, unknown_gender: 1 },
    },
    quality: {
      scope: "window",
      translations: {
        total: 4,
        accepted: 1,
        flagged: 1,
        draft: 1,
        rejected: 1,
        superseded: 0,
        performed: 3,
      },
      flagged_pct: 33.333,
      qa: { total: 2, by_verdict: { ok: 1, flagged: 1 }, by_kind: { deterministic: 1, judge: 1 } },
      second_chance: { attempted: 1, repaired: 1, flagged_original: 2, repair_pct: 50.0 },
    },
    cost: {
      window: { days: 30, all_time: false, since: "2025-12-02T00:00:00Z", until: "2026-01-01T00:00:00Z" },
      totals: {
        calls: 2,
        input_tokens: 15,
        output_tokens: 27,
        cached_tokens: 3,
        reasoning_tokens: 1,
        cost_usd: 1.23,
        avg_latency_ms: 200,
        max_latency_ms: 300,
      },
      by_role: [
        {
          key: "translator",
          calls: 1,
          input_tokens: 10,
          output_tokens: 20,
          cached_tokens: 3,
          reasoning_tokens: 1,
          cost_usd: 1.0,
          avg_latency_ms: 100,
          max_latency_ms: 100,
        },
        {
          key: "judge",
          calls: 1,
          input_tokens: 5,
          output_tokens: 7,
          cached_tokens: 0,
          reasoning_tokens: 0,
          cost_usd: 0.23,
          avg_latency_ms: 300,
          max_latency_ms: 300,
        },
      ],
      by_model: [
        {
          key: "m/translator",
          calls: 1,
          input_tokens: 10,
          output_tokens: 20,
          cached_tokens: 3,
          reasoning_tokens: 1,
          cost_usd: 1.0,
          avg_latency_ms: 100,
          max_latency_ms: 100,
        },
      ],
      by_backend: [
        {
          key: "b1",
          calls: 1,
          input_tokens: 10,
          output_tokens: 20,
          cached_tokens: 3,
          reasoning_tokens: 1,
          cost_usd: 1.0,
          avg_latency_ms: 100,
          max_latency_ms: 100,
        },
      ],
      budget: {
        limit_usd: 10.0,
        spent_usd: 1.23,
        ratio: 0.123,
        auto_status: "ok",
        operator_state: "running",
        updated_at: "2026-01-01T00:00:00Z",
      },
    },
    throughput: {
      scope: "window",
      jobs: {
        total: 3,
        by_status: { done: 1, failed: 1, canceled: 1 },
        succeeded: 1,
        failed: 1,
        canceled: 1,
        avg_duration_s: 60.0,
      },
      runs: {
        count: 1,
        latest: {
          id: "translate-w1",
          started_at: "2026-01-01T00:00:00Z",
          finished_at: "2026-01-01T00:01:00Z",
          status: "done",
          prompts_version: "p1",
          bible_version: 2,
          git_commit: "abc",
        },
        items: [
          {
            id: "translate-w1",
            started_at: "2026-01-01T00:00:00Z",
            finished_at: "2026-01-01T00:01:00Z",
            status: "done",
            prompts_version: "p1",
            bible_version: 2,
            git_commit: "abc",
          },
        ],
      },
      failed_jobs: [
        {
          id: 7,
          work_id: "w1",
          work_title: "Alpha",
          stage: "audit",
          status: "failed",
          error: "boom",
          finished_at: "2026-01-01T00:00:00Z",
        },
      ],
    },
    ...overrides,
  };
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function pathOf(input: RequestInfo | URL): string {
  const raw =
    typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
  return raw.replace(/^https?:\/\/[^/]+/, "");
}

function setup(
  handler: (path: string) => Promise<Response> | Response,
  user: typeof ADMIN = ADMIN,
) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, _init?: RequestInit) => {
    const path = pathOf(input);
    if (path === "/api/auth/me") return json(user);
    if (path === "/api/locales") return json({ locales: [] });
    if (path === "/api/live") return json({ llm: { count: 0, calls: [] }, jobs: { count: 0, jobs: [] } });
    if (path === "/api/llm/config") return json({ dev_mode: false });
    if (path === "/api/budget") return json(analyticsBody().cost.budget);
    if (path === "/api/works") return json(WORKS);
    return handler(path);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function wrap(node: ReactNode): ReactNode {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return (
    <QueryClientProvider client={client}>
      <SimpleModeProvider>
        <I18nProvider>
          <AuthProvider>
            <ConfirmProvider>
              <PromptProvider>{node}</PromptProvider>
            </ConfirmProvider>
          </AuthProvider>
        </I18nProvider>
      </SimpleModeProvider>
    </QueryClientProvider>
  );
}

beforeEach(() => {
  vi.stubGlobal("localStorage", {
    getItem: () => "en",
    setItem: () => undefined,
  });
  Object.defineProperty(window, "matchMedia", {
    configurable: true,
    writable: true,
    value: vi.fn(() => ({
      matches: false,
      media: "(prefers-color-scheme: dark)",
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })),
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("AnalyticsPage", () => {
  it("affiche les KPI, le cout et la qualite", async () => {
    setup(() => json(analyticsBody()));
    render(wrap(<AnalyticsPage />));

    expect(await screen.findByText("Total cost")).toBeTruthy();
    expect(screen.getByText("$1.230000")).toBeTruthy();
    expect(screen.getByText("75.0 %")).toBeTruthy();
    expect(screen.getByText("By role")).toBeTruthy();
    expect(screen.getByText("translator")).toBeTruthy();
    expect(screen.getByText(/Accepted/)).toBeTruthy();
    expect(screen.getByText(/Second chance/)).toBeTruthy();
    expect(screen.getByText("boom")).toBeTruthy();
    expect(screen.getAllByText("translate-w1").length).toBeGreaterThan(0);
  });

  it("recharge la fenetre quand on choisit 7 jours", async () => {
    const fetchMock = setup((path) =>
      path.startsWith("/api/analytics") ? json(analyticsBody()) : json({ detail: "not found" }, 404),
    );
    render(wrap(<AnalyticsPage />));

    await screen.findByText("Total cost");
    fireEvent.change(screen.getByLabelText("Period"), { target: { value: "7" } });

    await waitFor(() =>
      expect(fetchMock.mock.calls.some(([input]) => pathOf(input) === "/api/analytics?days=7")).toBe(
        true,
      ),
    );
  });

  it("filtre par oeuvre quand on choisit une oeuvre", async () => {
    const fetchMock = setup((path) =>
      path.startsWith("/api/analytics") ? json(analyticsBody()) : json({ detail: "not found" }, 404),
    );
    render(wrap(<AnalyticsPage />));

    await screen.findByText("Total cost");
    fireEvent.change(screen.getByLabelText("Work"), { target: { value: "w1" } });

    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(
          ([input]) => pathOf(input) === "/api/analytics?work_id=w1&days=30",
        ),
      ).toBe(true),
    );
  });

  it("affiche un etat vide quand l'instance n'a aucune donnee", async () => {
    setup(() =>
      json(
        analyticsBody({
          volumes: {
            scope: "all-time",
            works: { total: 0, archived: 0, active: 0 },
            chapters: {
              total: 0,
              ingested: 0,
              translated: 0,
              finalized: 0,
              flagged: 0,
              stale: 0,
              translated_pct: 0,
              finalized_pct: 0,
            },
            segments: {
              total: 0,
              translated: 0,
              finalized: 0,
              flagged: 0,
              draft: 0,
              coverage_pct: 0,
              finalized_pct: 0,
            },
            entities: { total: 0, aliases: 0, decisions: 0, unknown_gender: 0 },
          },
          quality: {
            scope: "window",
            translations: {
              total: 0,
              accepted: 0,
              flagged: 0,
              draft: 0,
              rejected: 0,
              superseded: 0,
              performed: 0,
            },
            flagged_pct: 0,
            qa: { total: 0, by_verdict: {}, by_kind: {} },
            second_chance: { attempted: 0, repaired: 0, flagged_original: 0, repair_pct: 0 },
          },
          cost: {
            window: analyticsBody().window,
            totals: {
              calls: 0,
              input_tokens: 0,
              output_tokens: 0,
              cached_tokens: 0,
              reasoning_tokens: 0,
              cost_usd: 0,
              avg_latency_ms: 0,
              max_latency_ms: 0,
            },
            by_role: [],
            by_model: [],
            by_backend: [],
            budget: analyticsBody().cost.budget,
          },
          throughput: {
            scope: "window",
            jobs: { total: 0, by_status: {}, succeeded: 0, failed: 0, canceled: 0, avg_duration_s: 0 },
            runs: { count: 0, latest: null, items: [] },
            failed_jobs: [],
          },
        }),
      ),
    );
    render(wrap(<AnalyticsPage />));

    expect(await screen.findByText("Nothing to measure yet")).toBeTruthy();
  });

  it("affiche l'erreur de l'API", async () => {
    setup(() => json({ detail: "indisponible" }, 500));
    render(wrap(<AnalyticsPage />));

    expect(await screen.findByText(/indisponible/)).toBeTruthy();
  });

  it("expose l'entree de navigation et la route /analytics", async () => {
    setup((path) =>
      path.startsWith("/api/analytics") ? json(analyticsBody()) : json({ detail: "not found" }, 404),
    );
    render(
      wrap(
        <MemoryRouter initialEntries={["/analytics"]}>
          <App />
        </MemoryRouter>,
      ),
    );

    const navLinks = await screen.findAllByRole("link", { name: "Analytics" });
    expect(navLinks.length).toBeGreaterThan(0);
    expect(await screen.findByText("Total cost")).toBeTruthy();
  });

  it("reinitialise l'historique analytique apres confirmation", async () => {
    const fetchMock = setup((path) => {
      if (path === "/api/analytics/reset") return json({ deleted: 2, work_id: null });
      return path.startsWith("/api/analytics")
        ? json(analyticsBody())
        : json({ detail: "not found" }, 404);
    });
    render(wrap(<AnalyticsPage />));

    await screen.findByText("Total cost");
    fireEvent.change(screen.getByLabelText("Work"), { target: { value: "w1" } });
    fireEvent.click(screen.getByRole("button", { name: "Reset analytics" }));

    const dialog = await screen.findByRole("dialog");
    expect(dialog.textContent).toContain("Reset analytics history?");
    expect(dialog.textContent).toContain(
      "This permanently deletes the LLM call and cost history for Alpha.",
    );

    fireEvent.click(screen.getByRole("button", { name: "Delete history" }));

    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(
          ([input, init]) =>
            pathOf(input) === "/api/analytics/reset" &&
            init?.method === "POST" &&
            init.body === JSON.stringify({ work_id: "w1" }),
        ),
      ).toBe(true),
    );
    expect(await screen.findByText("Deleted 2 LLM call(s).")).toBeTruthy();
  });

  it("replie sur l'anglais quand la cle francaise manque", async () => {
    vi.stubGlobal("localStorage", {
      getItem: (key: string) => (key === "ui_locale" ? "fr" : null),
      setItem: () => undefined,
    });
    setup((path) =>
      path.startsWith("/api/analytics")
        ? json(analyticsBody())
        : json({ detail: "not found" }, 404),
    );
    render(wrap(<AnalyticsPage />));

    expect(await screen.findByRole("button", { name: "Reset analytics" })).toBeTruthy();
  });

  it("masque la reinitialisation pour un lecteur", async () => {
    setup(
      (path) =>
        path.startsWith("/api/analytics")
          ? json(analyticsBody())
          : json({ detail: "not found" }, 404),
      { ...ADMIN, role: "reader" },
    );
    render(wrap(<AnalyticsPage />));

    await screen.findByText("Total cost");
    expect(screen.queryByRole("button", { name: "Reset analytics" })).toBeNull();
  });
});
