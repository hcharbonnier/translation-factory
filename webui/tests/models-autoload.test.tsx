import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { StrictMode, type ReactNode } from "react";
import { BrowserRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ConfirmProvider } from "../src/help";
import { I18nProvider, SimpleModeProvider } from "../src/i18n";
import { ModelsTab } from "../src/pages/ModelsPage";

const BACKENDS = [
  { id: "b1", name: "Backend one" },
  { id: "b2", name: "Backend two" },
];

let refreshCalls: string[] = [];
let backendsHandler: () => Promise<Response> | Response;
let refreshHandler: (backendId: string, callIndex: number) => Promise<Response> | Response;

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

function refreshBody(backendId: string, callIndex: number) {
  return {
    backend_id: backendId,
    models: ["model-a", "model-b"],
    discovered: 2,
    latency_ms: callIndex * 10,
  };
}

function mockFetch() {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const raw =
      typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const path = raw.replace(/^https?:\/\/[^/]+/, "");
    const method = (init?.method ?? "GET").toUpperCase();

    if (path === "/api/locales") return json({ locales: [] });
    if (path === "/api/llm/backends" && method === "GET") return backendsHandler();

    const refresh = path.match(/^\/api\/llm\/backends\/([^/]+)\/models\/refresh$/);
    if (refresh && method === "POST") {
      const backendId = refresh[1];
      refreshCalls.push(backendId);
      return refreshHandler(backendId, refreshCalls.length);
    }

    const models = path.match(/^\/api\/llm\/backends\/([^/]+)\/models$/);
    if (models && method === "GET") return json([]);

    return json({ detail: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function setup({ canWrite = true, strict = false } = {}) {
  const client = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });
  const onError = vi.fn();
  const tree = (write: boolean): ReactNode => {
    const content = (
      <QueryClientProvider client={client}>
        <BrowserRouter>
          <SimpleModeProvider>
            <I18nProvider>
              <ConfirmProvider>
                <ModelsTab canWrite={write} onError={onError} />
              </ConfirmProvider>
            </I18nProvider>
          </SimpleModeProvider>
        </BrowserRouter>
      </QueryClientProvider>
    );
    return strict ? <StrictMode>{content}</StrictMode> : content;
  };
  const view = render(tree(canWrite));
  return {
    ...view,
    client,
    onError,
    rerenderWith: (write: boolean) => view.rerender(tree(write)),
  };
}

beforeEach(() => {
  refreshCalls = [];
  backendsHandler = () => json(BACKENDS);
  refreshHandler = (backendId, callIndex) => json(refreshBody(backendId, callIndex));
  mockFetch();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("ModelsTab provider catalogue autoload", () => {
  it("refreshes the default backend once on mount", async () => {
    setup();
    await waitFor(() => expect(refreshCalls).toEqual(["b1"]));
  });

  it("refreshes the newly selected backend and does not repeat an already seen one", async () => {
    setup();
    await waitFor(() => expect(refreshCalls).toEqual(["b1"]));

    const backendSelect = screen.getAllByRole("combobox")[0] as HTMLSelectElement;
    fireEvent.change(backendSelect, { target: { value: "b2" } });
    await waitFor(() => expect(refreshCalls).toEqual(["b1", "b2"]));

    fireEvent.change(backendSelect, { target: { value: "b1" } });
    await waitFor(() => expect(backendSelect.value).toBe("b1"));
    expect(refreshCalls).toEqual(["b1", "b2"]);
  });

  it("does not call refresh again on an unrelated rerender", async () => {
    const view = setup();
    await waitFor(() => expect(refreshCalls).toEqual(["b1"]));

    view.rerenderWith(true);
    view.rerenderWith(true);

    await waitFor(() => expect(screen.getAllByRole("combobox").length).toBeGreaterThan(0));
    expect(refreshCalls).toEqual(["b1"]);
  });

  it("does not auto-refresh without write access", async () => {
    const view = setup({ canWrite: false });
    await waitFor(() => expect(screen.getAllByRole("combobox").length).toBeGreaterThan(0));

    expect(refreshCalls).toEqual([]);
    expect(screen.queryByRole("button", { name: /reload the list|refresh/i })).toBeNull();

    view.rerenderWith(false);
    expect(refreshCalls).toEqual([]);
  });

  it("keeps the manual refresh working and renders its result", async () => {
    const view = setup();
    await waitFor(() => expect(refreshCalls).toEqual(["b1"]));

    fireEvent.click(screen.getByRole("button", { name: /reload the list|refresh/i }));

    await waitFor(() => expect(refreshCalls).toEqual(["b1", "b1"]));
    expect(await screen.findByText(/models listed by the provider in 20 ms/i)).toBeTruthy();
    expect(view.onError).toHaveBeenCalledWith(null);
  });

  it("issues a single provider call under StrictMode double-invoked effects", async () => {
    setup({ strict: true });
    await waitFor(() => expect(refreshCalls).toEqual(["b1"]));

    await new Promise((done) => setTimeout(done, 30));
    expect(refreshCalls).toEqual(["b1"]);
  });

  it("does not loop or crash when the automatic refresh fails", async () => {
    refreshHandler = () => json({ detail: "provider unavailable" }, 500);
    const view = setup();

    await waitFor(() => expect(view.onError).toHaveBeenCalled());
    await new Promise((done) => setTimeout(done, 30));

    expect(refreshCalls).toEqual(["b1"]);
    expect(screen.getAllByRole("combobox").length).toBeGreaterThan(0);
  });

  it("refreshes the default backend when the backend list arrives after mount", async () => {
    const backends = deferred<Response>();
    backendsHandler = () => backends.promise;
    setup();

    await waitFor(() => expect(screen.getAllByRole("combobox").length).toBeGreaterThan(0));
    expect(refreshCalls).toEqual([]);

    backends.resolve(json(BACKENDS));
    await waitFor(() => expect(refreshCalls).toEqual(["b1"]));
  });

  it("falls back to the first backend when the selected one is removed", async () => {
    const view = setup();
    await waitFor(() => expect(refreshCalls).toEqual(["b1"]));

    const backendSelect = screen.getAllByRole("combobox")[0] as HTMLSelectElement;
    fireEvent.change(backendSelect, { target: { value: "b2" } });
    await waitFor(() => expect(refreshCalls).toEqual(["b1", "b2"]));

    backendsHandler = () => json([BACKENDS[0]]);
    await view.client.invalidateQueries({ queryKey: ["llm-backends"] });

    await waitFor(() => expect(backendSelect.value).toBe("b1"));
    expect(refreshCalls).toEqual(["b1", "b2"]);
  });

  it("refreshes a backend switched to while another refresh is pending, once", async () => {
    const firstRefresh = deferred<Response>();
    refreshHandler = (backendId, callIndex) =>
      backendId === "b1" ? firstRefresh.promise : json(refreshBody(backendId, callIndex));
    setup();
    await waitFor(() => expect(refreshCalls).toEqual(["b1"]));

    const backendSelect = screen.getAllByRole("combobox")[0] as HTMLSelectElement;
    fireEvent.change(backendSelect, { target: { value: "b2" } });
    await new Promise((done) => setTimeout(done, 20));
    expect(refreshCalls).toEqual(["b1"]);

    firstRefresh.resolve(json(refreshBody("b1", 1)));
    await waitFor(() => expect(refreshCalls).toEqual(["b1", "b2"]));
    await new Promise((done) => setTimeout(done, 20));
    expect(refreshCalls).toEqual(["b1", "b2"]);
  });
});
