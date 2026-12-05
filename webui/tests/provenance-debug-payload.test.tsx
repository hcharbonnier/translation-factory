import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { LlmCallDetail, WorkDetail } from "../src/api";
import { AuthProvider } from "../src/auth";
import { ConfirmProvider } from "../src/help";
import { I18nProvider, SimpleModeProvider } from "../src/i18n";
import { ProvenancePage } from "../src/pages/ProvenancePage";

const WORK: Partial<WorkDetail> = {
  id: "w1",
  title: "Provenance work",
  source_language: "zh",
  target_language: "fr",
  chapter_count: 0,
  chapter_status: {},
  cost_usd: 0,
  bible_version: 1,
  active_jobs: 0,
  archived_at: null,
};

type CallFixture = LlmCallDetail & { has_debug_payload: boolean };

function call(overrides: Partial<CallFixture>): CallFixture {
  return {
    id: 1,
    run_id: "prepass-w1",
    role: "extractor",
    model: "m-test",
    prompt_version: "v3",
    bible_version: 1,
    input_tokens: 10,
    output_tokens: 5,
    cached_tokens: 0,
    reasoning_tokens: 0,
    latency_ms: 12,
    cost_usd: 0.001,
    idempotency_key: "k-1",
    status: "ok",
    payload_ref: null,
    has_debug_payload: false,
    created_at: "2026-01-01T12:00:00Z",
    ...overrides,
  };
}

const CALLS: CallFixture[] = [
  call({ id: 1, payload_ref: "artifact-1", has_debug_payload: true }),
  call({ id: 2, payload_ref: null, has_debug_payload: false }),
  call({
    id: 3,
    role: "translator",
    status: "error",
    input_tokens: 5,
    output_tokens: 2,
    payload_ref: null,
    has_debug_payload: true,
  }),
  call({ id: 4, role: "judge", payload_ref: "artifact-4", has_debug_payload: false }),
];

const DEBUG = {
  available: true,
  reason: null,
  request_payload: {
    model: "m-test",
    messages: [{ role: "user", content: "bonjour" }],
  },
  request_bytes: 128,
  response_payload: "upstream timeout",
  response_bytes: 16,
  thinking: { thinking: { type: "enabled" }, reasoning_effort: "high" },
  truncated: false,
};

const DEBUG_UNAVAILABLE = {
  ...DEBUG,
  available: false,
  request_payload: null,
  request_bytes: null,
  response_payload: null,
  response_bytes: null,
  thinking: null,
  reason: "no debug payload recorded (llm_debug_payloads off at call time or not captured)",
};

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

interface RecordedCall {
  path: string;
  method: string;
}

function mockApi(debug: unknown = DEBUG): RecordedCall[] {
  const calls: RecordedCall[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const raw =
      typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const path = new URL(raw, "http://localhost").pathname;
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
    if (path === "/api/works/w1" && method === "GET") return json(WORK);
    if (path === "/api/works/w1/runs") return json([]);
    if (path === "/api/llm/roles") return json([]);
    if (path === "/api/llm-calls/detail") {
      return json({ items: CALLS, total: CALLS.length, limit: 25, offset: 0 });
    }
    if (path === "/api/llm-calls/1/payload") {
      return json({ parsed: { draft: "brouillon" }, raw: "sortie brute" });
    }
    if (path.endsWith("/debug")) return json(debug);
    return json({ detail: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return calls;
}

class FakeEventSource {
  onmessage: ((event: MessageEvent) => void) | null = null;
  close() {
    // no stream to close in the test
  }
}

function setup(debug: unknown = DEBUG): RecordedCall[] {
  const calls = mockApi(debug);
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/works/w1/provenance"]}>
        <AuthProvider>
          <SimpleModeProvider>
            <I18nProvider>
              <ConfirmProvider>
                <Routes>
                  <Route path="/works/:workId/provenance" element={<ProvenancePage />} />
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

function rowFor(id: number): HTMLElement {
  const rows = screen.getAllByRole("row");
  const row = rows.find((entry) => entry.firstElementChild?.textContent === String(id));
  expect(row, `row ${id}`).toBeTruthy();
  return row as HTMLElement;
}

beforeEach(() => {
  localStorage.setItem("ui_locale", "en");
  localStorage.setItem("simple_mode", "1");
  vi.stubGlobal("EventSource", FakeEventSource as unknown as typeof EventSource);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("ProvenancePage debug payloads", () => {
  it("shows the debug action only when a payload was captured", async () => {
    setup();
    await waitFor(() => expect(rowFor(1)).toBeTruthy());

    const withBoth = rowFor(1);
    expect(
      within(withBoth).getByRole("button", { name: "See the raw response" }),
    ).toBeTruthy();
    expect(
      within(withBoth).getByRole("button", { name: "See request and response" }),
    ).toBeTruthy();

    const noPayload = rowFor(2);
    expect(within(noPayload).queryByRole("button")).toBeNull();

    const failedDebugOnly = rowFor(3);
    expect(
      within(failedDebugOnly).getByRole("button", { name: "See request and response" }),
    ).toBeTruthy();
    expect(
      within(failedDebugOnly).queryByRole("button", { name: "See the raw response" }),
    ).toBeNull();

    const artifactOnly = rowFor(4);
    expect(
      within(artifactOnly).getByRole("button", { name: "See the raw response" }),
    ).toBeTruthy();
    expect(
      within(artifactOnly).queryByRole("button", { name: "See request and response" }),
    ).toBeNull();
  });

  it("loads the debug payload lazily and renders request, response and thinking", async () => {
    const calls = setup();
    await waitFor(() => expect(rowFor(3)).toBeTruthy());
    expect(calls.some((entry) => entry.path.endsWith("/debug"))).toBe(false);

    fireEvent.click(
      within(rowFor(3)).getByRole("button", { name: "See request and response" }),
    );

    expect(await screen.findByText("Request")).toBeTruthy();
    expect(screen.getByText("Response")).toBeTruthy();
    expect(screen.getByText("Reasoning settings")).toBeTruthy();

    const region = rowFor(3).nextElementSibling as HTMLElement;
    await waitFor(() => expect(region.textContent).toContain('"content": "bonjour"'));
    expect(region.textContent).toContain("upstream timeout");
    expect(region.textContent).toContain('"reasoning_effort": "high"');
    expect(region.textContent).toContain("128 B");
    expect(region.textContent).toContain("16 B");

    expect(calls.filter((entry) => entry.path === "/api/llm-calls/3/debug")).toHaveLength(1);
    expect(calls.some((entry) => entry.path === "/api/llm-calls/3/payload")).toBe(false);
  });

  it("keeps the artifact viewer on its own endpoint", async () => {
    const calls = setup();
    await waitFor(() => expect(rowFor(1)).toBeTruthy());

    fireEvent.click(within(rowFor(1)).getByRole("button", { name: "See the raw response" }));

    await waitFor(() =>
      expect((rowFor(1).nextElementSibling as HTMLElement).textContent).toContain("brouillon"),
    );
    expect(calls.some((entry) => entry.path === "/api/llm-calls/1/payload")).toBe(true);
    expect(calls.some((entry) => entry.path === "/api/llm-calls/1/debug")).toBe(false);

    fireEvent.click(within(rowFor(1)).getByRole("button", { name: "See request and response" }));

    expect(await screen.findByText("Request")).toBeTruthy();
    expect(calls.some((entry) => entry.path === "/api/llm-calls/1/debug")).toBe(true);
  });

  it("explains when the debug endpoint has nothing to show", async () => {
    setup(DEBUG_UNAVAILABLE);
    await waitFor(() => expect(rowFor(3)).toBeTruthy());

    fireEvent.click(
      within(rowFor(3)).getByRole("button", { name: "See request and response" }),
    );

    expect(
      await screen.findByText(
        "No debug payload recorded for this call (debug capture was off at call time or nothing was captured).",
      ),
    ).toBeTruthy();
  });
});
