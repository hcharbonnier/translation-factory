import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter, Route, Routes, useLocation, useParams } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { I18nProvider, SimpleModeProvider } from "../src/i18n";
import { LiveHud } from "../src/components/LiveHud";
import { tokenizeJson } from "../src/components/JsonBlock";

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
        llm_call_id: null,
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
        llm_call_id: null,
      },
    ],
    completed: [],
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
  llm: { count: 0, calls: [], completed: [] },
  jobs: { count: 0, jobs: [] },
};

const LOCALE_SNAPSHOT = {
  ...SNAPSHOT,
  locale_jobs: [
    {
      code: "es",
      label: "Español",
      status: "running",
      done: 3,
      total: 10,
      started_at: "2026-01-01T12:00:00+00:00",
      model: "",
      cost_usd: 0,
    },
  ],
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
    stream: true,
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
        llm_call_id: null,
      }),
    ),
    completed: [],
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

const RUNNING_CALL = {
  id: "call-1",
  role: "translator",
  model: "m/one",
  run_id: "run-1",
  backend_id: "backend-1",
  started_at: "2026-01-01T12:00:00+00:00",
  elapsed_ms: 1500,
  thinking: true,
  status: "running",
  llm_call_id: null,
};

function liveSnapshot(llm: {
  count: number;
  calls: unknown[];
  completed?: unknown[];
}) {
  return { llm: { completed: [], ...llm }, jobs: { count: 0, jobs: [] } };
}

function mockLive(
  body: unknown | (() => unknown),
  detail: unknown = DETAIL,
  detailsById: Record<string, unknown> = {},
  missingDetailIds: string[] = [],
) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const path = pathOf(input);
    if (path === "/api/locales") return json({ locales: [] });
    if (path === "/api/live") {
      return json(typeof body === "function" ? (body as () => unknown)() : body);
    }
    if (path.startsWith("/api/live/llm/")) {
      const id = decodeURIComponent(path.slice("/api/live/llm/".length));
      if (missingDetailIds.includes(id)) return json({ detail: "not found" }, 404);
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

function makeClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });
}

function wrap(node: ReactNode, client: QueryClient = makeClient()): ReactNode {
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

  it("affiche une traduction de langue en cours sans naviguer", async () => {
    mockLive(LOCALE_SNAPSHOT);
    render(wrap(<LiveHud />));

    const localesButton = await screen.findByRole("button", {
      name: /1 interface translation/,
    });
    fireEvent.click(localesButton);

    const dialog = await screen.findByRole("dialog", {
      name: "Interface translations running",
    });
    expect(within(dialog).getByText("Español")).toBeTruthy();
    const row = within(dialog).getByText("Español").closest("tr");
    expect(row).not.toBeNull();
    expect(within(row as HTMLElement).getByText(/running|in progress/)).toBeTruthy();
    expect(within(dialog).getByText("3 / 10 batches translated")).toBeTruthy();
    // Aucune navigation : ces lignes ne portent pas d'identifiant d'oeuvre.
    expect(within(dialog).queryByRole("button", { name: /Open work/ })).toBeNull();
    expect(within(dialog).queryByRole("button", { name: /Open LLM request/ })).toBeNull();
    expect(screen.getByTestId("hud-location").textContent).toBe("/");

    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("n'affiche pas de badge de langue quand aucune traduction n'est en cours", async () => {
    mockLive(EMPTY);
    render(wrap(<LiveHud />));

    await screen.findByRole("button", { name: /0 running job/ });
    expect(screen.queryByRole("button", { name: /interface translation/ })).toBeNull();
  });

  it("affiche -- quand la progression d'une langue n'est pas connue", async () => {
    mockLive({
      ...SNAPSHOT,
      locale_jobs: [
        {
          code: "de",
          label: "Deutsch",
          status: "running",
          done: 0,
          total: 0,
          started_at: "2026-01-01T12:00:00+00:00",
          model: "",
          cost_usd: 0,
        },
      ],
    });
    render(wrap(<LiveHud />));

    fireEvent.click(await screen.findByRole("button", { name: /1 interface translation/ }));
    const dialog = await screen.findByRole("dialog", {
      name: "Interface translations running",
    });
    expect(within(dialog).getByText("--")).toBeTruthy();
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

  const llmDialog = () =>
    screen.getByRole("dialog", { name: "LLM requests in flight" });

  it.each(["ok", "error"] as const)(
    "garde une requete listee avec son statut final %s apres sa sortie des appels en vol",
    async (finalStatus) => {
      let body: unknown = liveSnapshot({
        count: 1,
        calls: [RUNNING_CALL],
        completed: [],
      });
      mockLive(() => body);
      const client = makeClient();
      render(wrap(<LiveHud />, client));

      fireEvent.click(await screen.findByRole("button", { name: /1 LLM request/ }));
      await screen.findByRole("dialog", { name: "LLM requests in flight" });
      expect(within(llmDialog()).getByText("running")).toBeTruthy();

      body = liveSnapshot({
        count: 0,
        calls: [],
        completed: [{ ...RUNNING_CALL, status: finalStatus, elapsed_ms: 2000 }],
      });
      await client.refetchQueries({ queryKey: ["live"] });

      await waitFor(() => expect(within(llmDialog()).getByText(finalStatus)).toBeTruthy());
      expect(within(llmDialog()).getByText("translator")).toBeTruthy();
      expect(within(llmDialog()).getByText("2 s")).toBeTruthy();
      // Le badge reste le compte des appels en vol, pas la liste retenue.
      expect(screen.getByRole("button", { name: /0 LLM request/ })).toBeTruthy();

      // Meme apres expiration du cache des termines, la ligne reste et la
      // duree finale ne grandit plus.
      body = liveSnapshot({ count: 0, calls: [], completed: [] });
      await client.refetchQueries({ queryKey: ["live"] });
      await waitFor(() => expect(within(llmDialog()).getByText("2 s")).toBeTruthy());
      expect(within(llmDialog()).getByText(finalStatus)).toBeTruthy();
    },
  );

  it("resout une seule fois le statut final d'une ligne evincee des deux listes", async () => {
    let body: unknown = liveSnapshot({
      count: 1,
      calls: [RUNNING_CALL],
      completed: [],
    });
    const errorDetail = { ...DETAIL, id: "call-1", status: "error", elapsed_ms: 2600 };
    const fetchMock = mockLive(() => body, DETAIL, { "call-1": errorDetail });
    const client = makeClient();
    render(wrap(<LiveHud />, client));

    fireEvent.click(await screen.findByRole("button", { name: /1 LLM request/ }));
    await screen.findByRole("dialog", { name: "LLM requests in flight" });

    const detailFetches = () =>
      fetchMock.mock.calls.filter(([input]) => pathOf(input) === "/api/live/llm/call-1")
        .length;

    body = liveSnapshot({ count: 0, calls: [], completed: [] });
    await client.refetchQueries({ queryKey: ["live"] });

    await waitFor(() => expect(within(llmDialog()).getByText("error")).toBeTruthy());
    expect(within(llmDialog()).getByText("2.6 s")).toBeTruthy();
    expect(detailFetches()).toBe(1);

    // Un poll ulterieur ne reinterroge pas le detail deja resolu.
    await client.refetchQueries({ queryKey: ["live"] });
    await waitFor(() => expect(within(llmDialog()).getByText("error")).toBeTruthy());
    expect(detailFetches()).toBe(1);
  });

  it("reinitialise la liste retenue a la fermeture du dialogue", async () => {
    let body: unknown = liveSnapshot({
      count: 1,
      calls: [RUNNING_CALL],
      completed: [],
    });
    mockLive(() => body);
    const client = makeClient();
    render(wrap(<LiveHud />, client));

    fireEvent.click(await screen.findByRole("button", { name: /1 LLM request/ }));
    await screen.findByRole("dialog", { name: "LLM requests in flight" });

    body = liveSnapshot({
      count: 0,
      calls: [],
      completed: [{ ...RUNNING_CALL, status: "ok", elapsed_ms: 2000 }],
    });
    await client.refetchQueries({ queryKey: ["live"] });
    await waitFor(() => expect(within(llmDialog()).getByText("ok")).toBeTruthy());

    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    // Reouverture : la liste repart des seuls appels en vol courants (aucun).
    fireEvent.click(screen.getByRole("button", { name: /0 LLM request/ }));
    await screen.findByRole("dialog", { name: "LLM requests in flight" });
    expect(within(llmDialog()).getByText("No LLM request in flight.")).toBeTruthy();
    expect(within(llmDialog()).queryByText("ok")).toBeNull();
  });

  it("n'ajoute pas un termine jamais liste et garde le badge sur l'en-vol", async () => {
    const completedOnly = {
      ...RUNNING_CALL,
      id: "call-done",
      role: "judge",
      model: "m/two",
      status: "ok",
    };
    mockLive(liveSnapshot({ count: 1, calls: [RUNNING_CALL], completed: [completedOnly] }));
    render(wrap(<LiveHud />));

    fireEvent.click(await screen.findByRole("button", { name: /1 LLM request/ }));
    await screen.findByRole("dialog", { name: "LLM requests in flight" });

    expect(within(llmDialog()).getByText("translator")).toBeTruthy();
    expect(within(llmDialog()).queryByText("judge")).toBeNull();
    expect(screen.getByRole("button", { name: /1 LLM request/ })).toBeTruthy();
  });

  it("une phase en vol tardive n'ecrase ni le statut terminal ni la duree figee", async () => {
    let body: unknown = liveSnapshot({
      count: 1,
      calls: [RUNNING_CALL],
      completed: [],
    });
    mockLive(() => body);
    const client = makeClient();
    render(wrap(<LiveHud />, client));

    fireEvent.click(await screen.findByRole("button", { name: /1 LLM request/ }));
    await screen.findByRole("dialog", { name: "LLM requests in flight" });

    const completed = { ...RUNNING_CALL, status: "ok", elapsed_ms: 2000 };
    body = liveSnapshot({ count: 0, calls: [], completed: [completed] });
    await client.refetchQueries({ queryKey: ["live"] });
    await waitFor(() => expect(within(llmDialog()).getByText("ok")).toBeTruthy());

    // Instantane incoherent : la requete reapparait en vol avec une duree plus
    // grande, alors qu'elle est deja terminee. Rien ne doit ecraser le final.
    body = liveSnapshot({
      count: 1,
      calls: [{ ...RUNNING_CALL, elapsed_ms: 9000, status: "running" }],
      completed: [completed],
    });
    await client.refetchQueries({ queryKey: ["live"] });
    await waitFor(() => expect(within(llmDialog()).getByText("ok")).toBeTruthy());

    expect(within(llmDialog()).queryByText("running")).toBeNull();
    expect(within(llmDialog()).getByText("2 s")).toBeTruthy();
    expect(within(llmDialog()).queryByText("9 s")).toBeNull();
    // Une seule ligne : aucun doublon malgre l'identifiant present dans les deux listes.
    expect(within(llmDialog()).getAllByRole("button", { name: /Open LLM request/ })).toHaveLength(
      1,
    );
  });

  it("garde la derniere phase connue quand le detail d'une ligne evincee est introuvable", async () => {
    let body: unknown = liveSnapshot({
      count: 1,
      calls: [RUNNING_CALL],
      completed: [],
    });
    const fetchMock = mockLive(() => body, DETAIL, {}, ["call-1"]);
    const client = makeClient();
    render(wrap(<LiveHud />, client));

    fireEvent.click(await screen.findByRole("button", { name: /1 LLM request/ }));
    await screen.findByRole("dialog", { name: "LLM requests in flight" });

    const detailFetches = () =>
      fetchMock.mock.calls.filter(([input]) => pathOf(input) === "/api/live/llm/call-1")
        .length;

    body = liveSnapshot({ count: 0, calls: [], completed: [] });
    await client.refetchQueries({ queryKey: ["live"] });
    await waitFor(() => expect(detailFetches()).toBe(1));

    // Detail en 404 : la ligne reste listee avec sa derniere phase connue.
    expect(within(llmDialog()).getByText("running")).toBeTruthy();
    expect(within(llmDialog()).getByText("1.5 s")).toBeTruthy();

    await client.refetchQueries({ queryKey: ["live"] });
    await waitFor(() => expect(within(llmDialog()).getByText("running")).toBeTruthy());
    expect(detailFetches()).toBe(1);
  });

  it("borne les resolutions de statut par poll et ne reinterroge jamais une ligne", async () => {
    const calls = Array.from({ length: 7 }, (_, index) => ({
      ...RUNNING_CALL,
      id: `call-${index}`,
      started_at: `2026-01-01T12:00:0${index}+00:00`,
    }));
    let body: unknown = liveSnapshot({ count: 7, calls, completed: [] });
    const fetchMock = mockLive(() => body);
    const client = makeClient();
    render(wrap(<LiveHud />, client));

    fireEvent.click(await screen.findByRole("button", { name: /7 LLM request/ }));
    await screen.findByRole("dialog", { name: "LLM requests in flight" });

    const lookups = () =>
      fetchMock.mock.calls
        .map(([input]) => pathOf(input))
        .filter((path) => path.startsWith("/api/live/llm/"));

    body = liveSnapshot({ count: 0, calls: [], completed: [] });
    await client.refetchQueries({ queryKey: ["live"] });
    // Plafond par poll : 5 resolutions, pas une par ligne presente.
    await waitFor(() => expect(lookups()).toHaveLength(5));
    expect(new Set(lookups()).size).toBe(5);

    // Les lignes restantes sont resolues au poll suivant.
    await client.refetchQueries({ queryKey: ["live"] });
    await waitFor(() => expect(lookups()).toHaveLength(7));
    expect(new Set(lookups()).size).toBe(7);

    // Aucune ligne n'est reinterrogee ensuite.
    await client.refetchQueries({ queryKey: ["live"] });
    await waitFor(() => expect(within(llmDialog()).getAllByText("running")).toHaveLength(7));
    expect(lookups()).toHaveLength(7);
  });

  it("ouvre un appel termine via son identifiant persiste, pas son UUID", async () => {
    let body: unknown = liveSnapshot({
      count: 1,
      calls: [RUNNING_CALL],
      completed: [],
    });
    const completed = {
      ...RUNNING_CALL,
      status: "ok",
      elapsed_ms: 2000,
      llm_call_id: 123,
    };
    const fetchMock = mockLive(
      () => body,
      DETAIL,
      { "123": { ...DETAIL, id: "123", status: "ok" } },
      ["call-1"],
    );
    const client = makeClient();
    render(wrap(<LiveHud />, client));

    fireEvent.click(await screen.findByRole("button", { name: /1 LLM request/ }));
    await screen.findByRole("dialog", { name: "LLM requests in flight" });

    body = liveSnapshot({ count: 0, calls: [], completed: [completed] });
    await client.refetchQueries({ queryKey: ["live"] });
    await waitFor(() => expect(within(llmDialog()).getByText("ok")).toBeTruthy());

    // L'entree sort du cache borne : la ligne retenue doit garder l'identifiant
    // persiste et rester cliquable.
    body = liveSnapshot({ count: 0, calls: [], completed: [] });
    await client.refetchQueries({ queryKey: ["live"] });
    await waitFor(() => expect(within(llmDialog()).getByText("ok")).toBeTruthy());

    fireEvent.click(within(llmDialog()).getByRole("button", { name: /Open LLM request/ }));
    await screen.findByRole("dialog", { name: "LLM request" });

    const paths = fetchMock.mock.calls.map(([input]) => pathOf(input));
    expect(paths).toContain("/api/live/llm/123");
    expect(paths).not.toContain("/api/live/llm/call-1");
    // L'UUID est inconnu du backend mocke : seul l'identifiant persiste repond.
    const detail = screen.getByRole("dialog", { name: "LLM request" });
    expect(await within(detail).findByText("Request")).toBeTruthy();
    expect(within(detail).queryByText("Unable to load the request.")).toBeNull();
  });

  it("colore les jetons JSON et retourne a la ligne dans les deux blocs", async () => {
    const withResponse = {
      ...DETAIL,
      response_payload: { ok: true, message: "fine", count: 2, extra: null },
      response_bytes: 32,
    };
    mockLive(SNAPSHOT, withResponse);
    render(wrap(<LiveHud />));

    fireEvent.click(await screen.findByRole("button", { name: /2 LLM request/ }));
    const hud = await screen.findByRole("dialog", { name: "LLM requests in flight" });
    fireEvent.click(
      within(hud).getByRole("button", {
        name: /Open LLM request translator on m\/one/,
      }),
    );

    const detail = await screen.findByRole("dialog", { name: "LLM request" });
    await within(detail).findByText("Response");

    const blocks = Array.from(detail.querySelectorAll("pre"));
    expect(blocks).toHaveLength(2);
    for (const block of blocks) {
      // Retour a la ligne doux : pas de defilement horizontal force.
      expect(block.className).toContain("whitespace-pre-wrap");
      expect(block.className).toContain("[overflow-wrap:anywhere]");
      expect(block.className).toContain("max-h-80");
    }

    const request = blocks[0];
    expect(request.querySelectorAll('[data-json-token="key"]').length).toBeGreaterThan(0);
    expect(request.querySelectorAll('[data-json-token="string"]').length).toBeGreaterThan(0);
    expect(request.querySelectorAll('[data-json-token="number"]').length).toBeGreaterThan(0);
    expect(request.querySelectorAll('[data-json-token="boolean"]').length).toBeGreaterThan(0);
    expect(request.querySelectorAll('[data-json-token="punctuation"]').length).toBeGreaterThan(0);
    expect(request.textContent).toContain('"content": "bonjour"');

    const response = blocks[1];
    expect(response.querySelectorAll('[data-json-token="key"]').length).toBeGreaterThan(0);
    expect(response.querySelectorAll('[data-json-token="null"]').length).toBeGreaterThan(0);
    expect(response.textContent).toContain('"message": "fine"');
  });

  it("resout une ligne evincee via son identifiant persiste dans la boucle de repli", async () => {
    let body: unknown = liveSnapshot({
      count: 1,
      calls: [{ ...RUNNING_CALL, llm_call_id: 456 }],
      completed: [],
    });
    const fetchMock = mockLive(() => body);
    const client = makeClient();
    render(wrap(<LiveHud />, client));

    fireEvent.click(await screen.findByRole("button", { name: /1 LLM request/ }));
    await screen.findByRole("dialog", { name: "LLM requests in flight" });

    body = liveSnapshot({ count: 0, calls: [], completed: [] });
    await client.refetchQueries({ queryKey: ["live"] });

    const lookups = () =>
      fetchMock.mock.calls
        .map(([input]) => pathOf(input))
        .filter((path) => path.startsWith("/api/live/llm/"));
    await waitFor(() => expect(lookups()).toEqual(["/api/live/llm/456"]));
  });

  it("bascule du jeton en vol vers l'identifiant persiste entre deux ouvertures", async () => {
    let body: unknown = liveSnapshot({
      count: 1,
      calls: [RUNNING_CALL],
      completed: [],
    });
    const fetchMock = mockLive(() => body, DETAIL, {
      "123": { ...DETAIL, status: "ok" },
    });
    const client = makeClient();
    render(wrap(<LiveHud />, client));

    fireEvent.click(await screen.findByRole("button", { name: /1 LLM request/ }));
    await screen.findByRole("dialog", { name: "LLM requests in flight" });
    fireEvent.click(within(llmDialog()).getByRole("button", { name: /Open LLM request/ }));
    await screen.findByRole("dialog", { name: "LLM request" });
    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "LLM request" })).toBeNull(),
    );

    const paths = () => fetchMock.mock.calls.map(([input]) => pathOf(input));
    expect(paths()).toContain("/api/live/llm/call-1");

    body = liveSnapshot({
      count: 0,
      calls: [],
      completed: [{ ...RUNNING_CALL, status: "ok", llm_call_id: 123 }],
    });
    await client.refetchQueries({ queryKey: ["live"] });
    await waitFor(() => expect(within(llmDialog()).getByText("ok")).toBeTruthy());

    fireEvent.click(within(llmDialog()).getByRole("button", { name: /Open LLM request/ }));
    await screen.findByRole("dialog", { name: "LLM request" });
    await waitFor(() => expect(paths()).toContain("/api/live/llm/123"));
  });

  it("tokenise le JSON sans perdre ni dupliquer un caractere", () => {
    const value = {
      escaped: 'a"b\\c\nd\te',
      unicode: "\u4e16\u754c",
      numbers: [-12.5, 0, 1e30, -2e-7],
      nested: { ok: true, missing: null, list: [1, "two", false, { deep: "x" }] },
    };
    const source = JSON.stringify(value, null, 2);
    const tokens = tokenizeJson(source);
    expect(tokens).not.toBeNull();

    const list = tokens as NonNullable<typeof tokens>;
    expect(list.map((token) => token.text).join("")).toBe(source);

    const ofKind = (kind: string) => list.filter((token) => token.kind === kind);
    expect(ofKind("key").length).toBeGreaterThan(0);
    expect(ofKind("number").length).toBeGreaterThan(0);
    expect(ofKind("boolean").length).toBeGreaterThan(0);
    expect(ofKind("null").length).toBeGreaterThan(0);
    expect(ofKind("punctuation").length).toBeGreaterThan(0);

    // Une chaine echappee (guillemet, antislash, saut de ligne, tabulation)
    // reste un seul jeton, byte pour byte identique a la source.
    const strings = ofKind("string").map((token) => token.text);
    expect(strings).toContain(JSON.stringify('a"b\\c\nd\te'));
    expect(strings).toContain(JSON.stringify("\u4e16\u754c"));

    // Cles et valeurs de chaine sont distinguees.
    const keys = ofKind("key").map((token) => token.text);
    expect(keys).toContain('"escaped"');
    expect(strings).not.toContain('"escaped"');

    // Nombres negatifs, zero et exposant sont conserves tels quels.
    expect(ofKind("number").map((token) => token.text)).toEqual([
      "-12.5",
      "0",
      "1e+30",
      "-2e-7",
      "1",
    ]);
  });

  it("retombe en texte brut pour un JSON invalide ou au-dela de la borne", () => {
    expect(tokenizeJson("not json {")).toBeNull();
    const huge = JSON.stringify({ blob: "x".repeat(120_001) });
    expect(tokenizeJson(huge)).toBeNull();
  });

  it("retourne a la ligne un payload non JSON sans defilement horizontal", async () => {
    const plain = "not json at all: {broken";
    mockLive(SNAPSHOT, { ...DETAIL, request_payload: plain });
    render(wrap(<LiveHud />));

    fireEvent.click(await screen.findByRole("button", { name: /2 LLM request/ }));
    const hud = await screen.findByRole("dialog", { name: "LLM requests in flight" });
    fireEvent.click(
      within(hud).getByRole("button", {
        name: /Open LLM request translator on m\/one/,
      }),
    );

    const detail = await screen.findByRole("dialog", { name: "LLM request" });
    await within(detail).findByText("Request");
    const block = detail.querySelector("pre") as HTMLElement;
    expect(block.textContent).toBe(plain);
    expect(block.querySelectorAll("[data-json-token]")).toHaveLength(0);
    expect(block.className).toContain("whitespace-pre-wrap");
    expect(block.className).toContain("[overflow-wrap:anywhere]");
    expect(block.className).toContain("overflow-x-hidden");
    expect(block.className).toContain("overflow-y-auto");
  });
});
