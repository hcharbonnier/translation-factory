import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../src/auth";
import { ConfirmProvider, PromptProvider } from "../src/help";
import { I18nProvider, SimpleModeProvider } from "../src/i18n";
import { SystemPage } from "../src/pages/SystemPage";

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

const HEALTH = {
  status: "ok",
  services: [{ name: "llm", ok: true, status: "ok", detail: "ready", backends: [] }],
  checked_at: "2026-01-01T00:00:00Z",
};

const BUDGET = {
  limit_usd: 10,
  spent_usd: 0,
  ratio: 0,
  auto_status: "ok",
  operator_state: "running",
  updated_at: null,
};

const LLM_CONFIG = {
  base_url: "",
  timeout_s: 60,
  max_concurrency: 4,
  prompts_version: "v1",
  models_version: null,
  config_ready: true,
  dev_mode: false,
  roles: [],
};

const LOCALES = [
  { code: "en", label: "English", origin: "source", generated_at: "", model: "", strings: 4 },
  { code: "es", label: "Español", origin: "llm", generated_at: "", model: "stub", strings: 2 },
  { code: "de", label: "Deutsch", origin: "llm", generated_at: "", model: "stub", strings: 4 },
  { code: "fr", label: "Français", origin: "llm", generated_at: "", model: "stub", strings: 4 },
];

const COVERAGE = {
  default_locale: "en",
  source_total: 4,
  needs_update: 2,
  locales: [
    {
      code: "en",
      label: "English",
      origin: "source",
      total: 4,
      translated: 4,
      missing: 0,
      missing_keys: [],
      source_changed: false,
      up_to_date: true,
    },
    {
      code: "es",
      label: "Español",
      origin: "llm",
      total: 4,
      translated: 2,
      missing: 2,
      missing_keys: ["strings:new.key", "labels:new.label"],
      source_changed: false,
      up_to_date: false,
    },
    {
      code: "de",
      label: "Deutsch",
      origin: "llm",
      total: 4,
      translated: 4,
      missing: 0,
      missing_keys: [],
      source_changed: false,
      up_to_date: true,
    },
    {
      code: "fr",
      label: "Français",
      origin: "llm",
      total: 4,
      translated: 4,
      missing: 0,
      missing_keys: [],
      source_changed: true,
      up_to_date: false,
    },
  ],
};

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

function setup(options: { coverage?: unknown; coverageStatus?: number } = {}) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = pathOf(input);
    const method = (init?.method ?? "GET").toUpperCase();
    if (path === "/api/auth/me") return json(ADMIN);
    if (path === "/api/system/health") return json(HEALTH);
    if (path === "/api/budget") return json(BUDGET);
    if (path === "/api/llm/config") return json(LLM_CONFIG);
    if (path === "/api/auth/sessions") return json([]);
    if (path === "/api/locales/coverage") {
      return json(
        options.coverage ?? COVERAGE,
        options.coverageStatus ?? 200,
      );
    }
    if (path === "/api/locales" && method === "POST") {
      return json({
        code: "es",
        status: "running",
        done: 0,
        total: 1,
        error: "",
        model: "",
        cost_usd: 0,
        strings: 4,
        started_at: "2026-01-01T00:00:00Z",
        finished_at: "",
      });
    }
    if (path === "/api/locales") return json({ locales: LOCALES, default_locale: "en" });
    return json({ detail: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function makeClient(): QueryClient {
  return new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
}

function wrap(node: ReactNode): ReactNode {
  return (
    <QueryClientProvider client={makeClient()}>
      <SimpleModeProvider>
        <I18nProvider>
          <AuthProvider>
            <ConfirmProvider>
              <PromptProvider>
                <MemoryRouter>{node}</MemoryRouter>
              </PromptProvider>
            </ConfirmProvider>
          </AuthProvider>
        </I18nProvider>
      </SimpleModeProvider>
    </QueryClientProvider>
  );
}

async function rowOf(label: string): Promise<HTMLElement> {
  const nodes = await screen.findAllByText(label);
  const row = nodes
    .map((node) => node.closest("tr"))
    .find((node): node is HTMLTableRowElement => node !== null);
  if (!row) throw new Error(`row not found for ${label}`);
  return row;
}

beforeEach(() => {
  vi.stubGlobal("localStorage", {
    getItem: () => "en",
    setItem: () => undefined,
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("SystemPage locale coverage", () => {
  it("shows a banner when some languages need an update", async () => {
    setup();
    render(wrap(<SystemPage />));

    expect(
      await screen.findByText(/UI translations need update: 2 language/),
    ).toBeTruthy();
    expect(screen.getByText(/whole bundle is re-translated/)).toBeTruthy();
  });

  it("shows per-language coverage, missing keys and source-changed flags", async () => {
    setup();
    render(wrap(<SystemPage />));

    const es = await rowOf("Español");
    expect(within(es).getByText("2 / 4 keys")).toBeTruthy();
    expect(within(es).getByText("2 missing")).toBeTruthy();
    expect(within(es).getByText(/strings:new\.key/)).toBeTruthy();

    const fr = await rowOf("Français");
    expect(within(fr).getByText("source changed")).toBeTruthy();
  });

  it("shows up to date for complete languages and offers an update otherwise", async () => {
    setup();
    render(wrap(<SystemPage />));

    const de = await rowOf("Deutsch");
    expect(within(de).getByText("Up to date")).toBeTruthy();
    expect(within(de).queryByRole("button", { name: "Update" })).toBeNull();

    const es = await rowOf("Español");
    expect(within(es).queryByRole("button", { name: "Update" })).toBeTruthy();
  });

  it("starts an update through the existing locale translation endpoint", async () => {
    const fetchMock = setup();
    render(wrap(<SystemPage />));

    const es = await rowOf("Español");
    fireEvent.click(within(es).getByRole("button", { name: "Update" }));

    await waitFor(() => {
      const post = fetchMock.mock.calls.find(
        ([input, init]) =>
          pathOf(input) === "/api/locales" && (init as RequestInit | undefined)?.method === "POST",
      );
      expect(post).toBeTruthy();
      const body = JSON.parse(String((post?.[1] as RequestInit).body));
      expect(body).toMatchObject({ code: "es", label: "Español" });
    });
    expect(await screen.findByText(/Translation in progress/)).toBeTruthy();
  });

  it("shows a note when coverage cannot be loaded", async () => {
    setup({ coverage: { detail: "boom" }, coverageStatus: 500 });
    render(wrap(<SystemPage />));

    expect(await screen.findByText(/Language coverage is unavailable/)).toBeTruthy();
    expect(screen.queryByText(/UI translations need update/)).toBeNull();
  });

  it("falls back to the list counts when coverage is empty", async () => {
    setup({
      coverage: { locales: [], default_locale: "en", source_total: 0, needs_update: 0 },
    });
    render(wrap(<SystemPage />));

    const es = await rowOf("Español");
    expect(within(es).getByText("2 strings")).toBeTruthy();
    expect(screen.queryByText(/UI translations need update/)).toBeNull();
  });
});
