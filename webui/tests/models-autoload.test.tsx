import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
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
let refreshCount = 0;

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function mockFetch() {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const raw =
      typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const path = raw.replace(/^https?:\/\/[^/]+/, "");
    const method = (init?.method ?? "GET").toUpperCase();

    if (path === "/api/locales") return json({ locales: [] });
    if (path === "/api/llm/backends" && method === "GET") return json(BACKENDS);

    const refresh = path.match(/^\/api\/llm\/backends\/([^/]+)\/models\/refresh$/);
    if (refresh && method === "POST") {
      const backendId = refresh[1];
      refreshCalls.push(backendId);
      refreshCount += 1;
      return json({
        backend_id: backendId,
        models: ["model-a", "model-b"],
        discovered: 2,
        latency_ms: refreshCount * 10,
      });
    }

    const models = path.match(/^\/api\/llm\/backends\/([^/]+)\/models$/);
    if (models && method === "GET") return json([]);

    return json({ detail: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function setup(canWrite = true) {
  const client = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });
  const onError = vi.fn();
  const tree = (write: boolean): ReactNode => (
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
  refreshCount = 0;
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
    const view = setup();
    await waitFor(() => expect(refreshCalls).toEqual(["b1"]));

    const backendSelect = screen.getAllByRole("combobox")[0];
    fireEvent.change(backendSelect, { target: { value: "b2" } });
    await waitFor(() => expect(refreshCalls).toEqual(["b1", "b2"]));

    fireEvent.change(backendSelect, { target: { value: "b1" } });
    await waitFor(() =>
      expect(backendSelect).toHaveValue("b1"),
    );
    expect(refreshCalls).toEqual(["b1", "b2"]);

    view.unmount();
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
    const view = setup(false);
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
    expect(await screen.findByText(/models listed by the provider in 20 ms/i)).toBeInTheDocument();
    expect(view.onError).toHaveBeenCalledWith(null);
  });
});
