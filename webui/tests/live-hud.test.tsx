import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { I18nProvider, SimpleModeProvider } from "../src/i18n";
import { LiveHud } from "../src/components/LiveHud";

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

const SNAPSHOT = {
  llm: {
    count: 2,
    calls: [
      {
        role: "translator",
        model: "m/one",
        run_id: "run-1",
        backend_id: "backend-1",
        started_at: "2026-01-01T12:00:00+00:00",
        elapsed_ms: 1500,
        thinking: true,
      },
      {
        role: "judge",
        model: "m/two",
        run_id: "run-2",
        backend_id: "backend-2",
        started_at: "2026-01-01T12:00:01+00:00",
        elapsed_ms: 300,
        thinking: false,
      },
    ],
  },
  jobs: {
    count: 1,
    jobs: [
      {
        id: 7,
        work_id: "w1",
        work_title: "Alpha",
        stage: "translate",
        status: "running",
        started_at: "2026-01-01T12:00:00+00:00",
        progress: {
          phase: "map",
          current: 3,
          total: 10,
          overall: { current: 3, total: 10, unit: "chapters", label: "prepass" },
        },
      },
    ],
  },
};

const EMPTY = {
  llm: { count: 0, calls: [] },
  jobs: { count: 0, jobs: [] },
};

function mockLive(body: unknown) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const path = pathOf(input);
    if (path === "/api/locales") return json({ locales: [] });
    if (path === "/api/live") return json(body);
    return json({ detail: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function wrap(node: ReactNode): ReactNode {
  const client = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });
  return (
    <QueryClientProvider client={client}>
      <SimpleModeProvider>
        <I18nProvider>{node}</I18nProvider>
      </SimpleModeProvider>
    </QueryClientProvider>
  );
}

describe("LiveHud", () => {
  beforeEach(() => {
    // Onglet cache : aucun rafraichissement periodique (pas de vrai minuteur).
    Object.defineProperty(document, "visibilityState", {
      configurable: true,
      get: () => "hidden",
    });
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    Object.defineProperty(document, "visibilityState", {
      configurable: true,
      get: () => "visible",
    });
  });

  it("affiche les compteurs et ouvre le detail des requetes LLM", async () => {
    mockLive(SNAPSHOT);
    const { container } = render(
      wrap(
        <div className="sticky top-0 z-30 backdrop-blur">
          <LiveHud />
        </div>,
      ),
    );

    const llmButton = await screen.findByRole("button", { name: /2 LLM request/ });
    expect(screen.getByRole("button", { name: /1 running job/ })).toBeTruthy();

    fireEvent.click(llmButton);
    const dialog = await screen.findByRole("dialog", { name: "LLM requests in flight" });
    // Le dialogue est monte dans un portail sur document.body, hors du bandeau
    // collant (backdrop-blur/stacking context) qui le rognait.
    expect(container.contains(dialog)).toBe(false);
    expect(document.body.contains(dialog)).toBe(true);
    const overlay = dialog.parentElement;
    expect(overlay).not.toBeNull();
    expect(overlay?.parentElement).toBe(document.body);

    expect(within(dialog).getByText("translator")).toBeTruthy();
    expect(within(dialog).getByText("m/one")).toBeTruthy();
    expect(within(dialog).getByText("run-1")).toBeTruthy();
    expect(within(dialog).getByText("1.5 s")).toBeTruthy();

    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("ferme le detail au clic sur le fond, hors du bandeau", async () => {
    mockLive(SNAPSHOT);
    const { container } = render(
      wrap(
        <div className="backdrop-blur">
          <LiveHud />
        </div>,
      ),
    );

    const llmButton = await screen.findByRole("button", { name: /2 LLM request/ });
    fireEvent.click(llmButton);

    const dialog = await screen.findByRole("dialog", { name: "LLM requests in flight" });
    expect(container.contains(dialog)).toBe(false);
    const overlay = dialog.parentElement as HTMLElement;
    expect(overlay).not.toBeNull();

    fireEvent.click(overlay);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("ouvre le detail des jobs avec oeuvre, etape, statut et progression", async () => {
    mockLive(SNAPSHOT);
    render(wrap(<LiveHud />));

    const jobsButton = await screen.findByRole("button", { name: /1 running job/ });
    fireEvent.click(jobsButton);

    const dialog = await screen.findByRole("dialog", { name: "Jobs running" });
    expect(within(dialog).getByText("Alpha")).toBeTruthy();
    expect(within(dialog).getByText("translate")).toBeTruthy();
    expect(dialog.textContent ?? "").toMatch(/running|in progress/i);
    expect(within(dialog).getByText("prepass : 3 / 10")).toBeTruthy();
  });

  it("rend un etat vide lisible quand aucun job ni requete n'est en vol", async () => {
    mockLive(EMPTY);
    render(wrap(<LiveHud />));

    const jobsButton = await screen.findByRole("button", { name: /0 running job/ });
    fireEvent.click(jobsButton);

    const dialog = await screen.findByRole("dialog", { name: "Jobs running" });
    expect(within(dialog).getByText("No running job.")).toBeTruthy();
  });
});
