import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter, Route, Routes, useLocation, useParams } from "react-router-dom";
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
        id: "call-1",
        role: "translator",
        model: "m/one",
        run_id: "run-1",
        backend_id: "backend-1",
        started_at: "2026-01-01T12:00:00+00:00",
        elapsed_ms: 1500,
        thinking: true,
        status: "running",
      },
      {
        id: "call-2",
        role: "judge",
        model: "m/two",
        run_id: "run-2",
        backend_id: "backend-2",
        started_at: "2026-01-01T12:00:01+00:00",
        elapsed_ms: 300,
        thinking: false,
        status: "rate_limited",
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

const DETAIL = {
  id: "call-1",
  role: "translator",
  model: "m/one",
  model_label: null,
  run_id: "run-1",
  backend_id: "backend-1",
  thinking: true,
  status: "running",
  started_at: "2026-01-01T12:00:00+00:00",
  elapsed_ms: 1500,
  cost_usd: 0.0123,
  request_payload: {
    model: "m/one",
    messages: [{ role: "user", content: "bonjour" }],
    temperature: 0,
  },
  request_bytes: 128,
  response_payload: null,
  response_bytes: null,
  cached: null,
  reasoning_note: null,
  available: true,
  reason: null,
  truncated: false,
};

const UNAVAILABLE = {
  ...DETAIL,
  request_payload: null,
  request_bytes: null,
  available: false,
  reason: "debug payloads disabled (llm_debug_payloads off)",
};

const RATE_DETAIL = {
  ...DETAIL,
  id: "call-2",
  role: "judge",
  model: "m/two",
  status: "rate_limited",
};

const ALL_STATUSES = {
  llm: {
    count: 6,
    calls: ["queued", "rate_limited", "running", "ok", "error", "canceled"].map(
      (status) => ({
        id: `call-${status}`,
        role: "translator",
        model: `m/${status}`,
        run_id: `run-${status}`,
        backend_id: "backend-1",
        started_at: "2026-01-01T12:00:00+00:00",
        elapsed_ms: 100,
        thinking: false,
        status,
      }),
    ),
  },
  jobs: { count: 0, jobs: [] },
};

const ERROR_DETAIL = {
  ...DETAIL,
  id: "call-error",
  role: "translator",
  model: "m/error",
  status: "error",
};

function mockLive(
  body: unknown,
  detail: unknown = DETAIL,
  detailsById: Record<string, unknown> = {},
) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const path = pathOf(input);
    if (path === "/api/locales") return json({ locales: [] });
    if (path === "/api/live") return json(body);
    if (path.startsWith("/api/live/llm/")) {
      const id = decodeURIComponent(path.slice("/api/live/llm/".length));
      return json(detailsById[id] ?? detail);
    }
    return json({ detail: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function LocationProbe() {
  const location = useLocation();
  return <div data-testid="hud-location">{location.pathname}</div>;
}

function WorkRouteProbe() {
  const { workId } = useParams();
  return <div data-testid="hud-work">{workId}</div>;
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
        <I18nProvider>
          <MemoryRouter initialEntries={["/"]}>
            {node}
            <LocationProbe />
            <Routes>
              <Route path="/works/:workId" element={<WorkRouteProbe />} />
              <Route path="*" element={null} />
            </Routes>
          </MemoryRouter>
        </I18nProvider>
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
    // La phase reelle de chaque appel est visible (pas un "running" unique).
    expect(within(dialog).getByText("running")).toBeTruthy();
    expect(within(dialog).getByText("rate limited")).toBeTruthy();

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

  it("navigue vers le pipeline de l'oeuvre au clic sur une ligne de job", async () => {
    mockLive(SNAPSHOT);
    render(wrap(<LiveHud />));

    const jobsButton = await screen.findByRole("button", { name: /1 running job/ });
    fireEvent.click(jobsButton);
    const dialog = await screen.findByRole("dialog", { name: "Jobs running" });

    const row = within(dialog).getByRole("button", { name: /Open work Alpha/ });
    expect(row.getAttribute("aria-label")).toBe("Open work Alpha (stage translate)");
    expect(row.getAttribute("title")).toBe("Open the work pipeline");
    expect(row.getAttribute("tabindex")).toBe("0");
    fireEvent.click(row);

    await waitFor(() => expect(screen.getByTestId("hud-location").textContent).toBe("/works/w1"));
    await waitFor(() => expect(screen.getByTestId("hud-work").textContent).toBe("w1"));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    // Le bandeau reste monte : le popover doit pouvoir se rouvrir apres navigation.
    fireEvent.click(await screen.findByRole("button", { name: /1 running job/ }));
    await screen.findByRole("dialog", { name: "Jobs running" });
  });

  it("active une ligne de job au clavier (Entree et Espace) et ferme le detail", async () => {
    mockLive(SNAPSHOT);
    render(wrap(<LiveHud />));

    const jobsButton = await screen.findByRole("button", { name: /1 running job/ });
    fireEvent.click(jobsButton);
    let dialog = await screen.findByRole("dialog", { name: "Jobs running" });

    let row = within(dialog).getByRole("button", { name: /Open work Alpha/ });
    expect(fireEvent.keyDown(row, { key: "Enter" })).toBe(false);

    await waitFor(() => expect(screen.getByTestId("hud-location").textContent).toBe("/works/w1"));
    await waitFor(() => expect(screen.getByTestId("hud-work").textContent).toBe("w1"));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    fireEvent.click(await screen.findByRole("button", { name: /1 running job/ }));
    dialog = await screen.findByRole("dialog", { name: "Jobs running" });

    row = within(dialog).getByRole("button", { name: /Open work Alpha/ });
    // Espace est annule : la page ne defile pas et l'activation reste unique.
    expect(fireEvent.keyDown(row, { key: " " })).toBe(false);

    await waitFor(() => expect(screen.getByTestId("hud-location").textContent).toBe("/works/w1"));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("ne navigue pas depuis une ligne LLM (elle ouvre la requete)", async () => {
    mockLive(SNAPSHOT);
    render(wrap(<LiveHud />));

    const llmButton = await screen.findByRole("button", { name: /2 LLM request/ });
    fireEvent.click(llmButton);
    const hud = await screen.findByRole("dialog", { name: "LLM requests in flight" });

    const row = within(hud).getByRole("button", {
      name: /Open LLM request translator on m\/one/,
    });
    fireEvent.click(row);

    await screen.findByRole("dialog", { name: "LLM request" });
    expect(screen.getByTestId("hud-location").textContent).toBe("/");
    expect(screen.queryByTestId("hud-work")).toBeNull();
  });

  it("rend un etat vide lisible quand aucun job ni requete n'est en vol", async () => {
    mockLive(EMPTY);
    render(wrap(<LiveHud />));

    const jobsButton = await screen.findByRole("button", { name: /0 running job/ });
    fireEvent.click(jobsButton);

    const dialog = await screen.findByRole("dialog", { name: "Jobs running" });
    expect(within(dialog).getByText("No running job.")).toBeTruthy();
  });

  it("ouvre la requete LLM en lecture seule au clic sur une ligne", async () => {
    mockLive(SNAPSHOT);
    render(wrap(<LiveHud />));

    const llmButton = await screen.findByRole("button", { name: /2 LLM request/ });
    fireEvent.click(llmButton);
    const hud = await screen.findByRole("dialog", { name: "LLM requests in flight" });

    const row = within(hud).getByRole("button", {
      name: /Open LLM request translator on m\/one/,
    });
    fireEvent.click(row);

    const detail = await screen.findByRole("dialog", { name: "LLM request" });
    expect(await within(detail).findByText("Request")).toBeTruthy();
    expect(within(detail).getByText("running")).toBeTruthy();
    await waitFor(() => expect(detail.textContent ?? "").toContain('"content": "bonjour"'));
    expect(detail.textContent ?? "").toContain("128 B");
    expect(detail.textContent ?? "").toContain(".0123");

    // Escape ferme la vue de requete, pas le bandeau en dessous.
    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "LLM request" })).toBeNull(),
    );
    expect(screen.getByRole("dialog", { name: "LLM requests in flight" })).toBeTruthy();

    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("affiche la phase rate limited dans le detail d'une requete en attente", async () => {
    mockLive(SNAPSHOT, DETAIL, { "call-2": RATE_DETAIL });
    render(wrap(<LiveHud />));

    const llmButton = await screen.findByRole("button", { name: /2 LLM request/ });
    fireEvent.click(llmButton);
    const hud = await screen.findByRole("dialog", { name: "LLM requests in flight" });

    const row = within(hud).getByRole("button", {
      name: /Open LLM request judge on m\/two/,
    });
    fireEvent.click(row);

    const detail = await screen.findByRole("dialog", { name: "LLM request" });
    expect(await within(detail).findByText("rate limited")).toBeTruthy();
  });

  it("mappe tous les statuts LLM sans libelle brut, y compris dans le detail", async () => {
    mockLive(ALL_STATUSES, DETAIL, { "call-error": ERROR_DETAIL });
    render(wrap(<LiveHud />));

    const llmButton = await screen.findByRole("button", { name: /6 LLM request/ });
    fireEvent.click(llmButton);
    const hud = await screen.findByRole("dialog", { name: "LLM requests in flight" });

    for (const label of ["queued", "rate limited", "running", "ok", "error", "canceled"]) {
      expect(within(hud).getByText(label)).toBeTruthy();
    }
    expect(within(hud).queryByText(/hud\.llm\.status\./)).toBeNull();

    const row = within(hud).getByRole("button", {
      name: /Open LLM request translator on m\/error/,
    });
    fireEvent.click(row);

    const detail = await screen.findByRole("dialog", { name: "LLM request" });
    expect(await within(detail).findByText("error")).toBeTruthy();
    expect(within(detail).queryByText(/hud\.llm\.status\./)).toBeNull();
  });

  it("affiche l'etat non enregistre quand les payloads de debug sont desactives", async () => {
    mockLive(SNAPSHOT, UNAVAILABLE);
    render(wrap(<LiveHud />));

    const llmButton = await screen.findByRole("button", { name: /2 LLM request/ });
    fireEvent.click(llmButton);
    const hud = await screen.findByRole("dialog", { name: "LLM requests in flight" });

    const row = within(hud).getByRole("button", {
      name: /Open LLM request translator on m\/one/,
    });
    fireEvent.click(row);

    const detail = await screen.findByRole("dialog", { name: "LLM request" });
    await waitFor(() =>
      expect(within(detail).getByText(/Not recorded \(debug payloads disabled\)/)).toBeTruthy(),
    );
    expect(within(detail).queryByText("Request")).toBeNull();
  });
});
