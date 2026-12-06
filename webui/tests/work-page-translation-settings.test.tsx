import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { Job, TranslationPolicy, WorkDetail } from "../src/api";
import { AuthProvider } from "../src/auth";
import { ConfirmProvider } from "../src/help";
import { I18nProvider, SimpleModeProvider } from "../src/i18n";
import {
  DEFAULT_TIME_FORMAT,
  timeFormatChanged,
  timeFormatDraft,
  timeFormatPayload,
} from "../src/pages/timeFormat";
import { WorkPage } from "../src/pages/WorkPage";

const DEFAULT_POLICY: TranslationPolicy = {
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
};

const DEFAULT_POLICY_BODY = {
  characters: "auto",
  organizations: "auto",
  places: "auto",
  measurements: { ...DEFAULT_POLICY.measurements },
  times: "auto",
};

function makeWork(policy: Partial<TranslationPolicy> = {}): WorkDetail {
  return {
    id: "w1",
    title: "Settings work",
    source_language: "zh",
    target_language: "fr",
    chapter_count: 2,
    chapter_status: { ingested: 2 },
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
    translation_policy: { ...DEFAULT_POLICY, ...policy },
    jobs: [],
    stages: {},
  };
}

function makeJob(stage: string, status = "running"): Job {
  return {
    id: 8,
    work_id: "w1",
    stage,
    status,
    params: {},
    progress: null,
    result: null,
    error: null,
    triggered_by: "tester",
    started_at: null,
    finished_at: null,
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

function setup(
  initial: WorkDetail,
  { role = "admin" }: { role?: "admin" | "reader" } = {},
): { calls: RecordedCall[]; work: WorkDetail } {
  const work = initial;
  const calls: RecordedCall[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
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
          role,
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
      if (path === "/api/works/w1/translation-policy" && method === "PUT") {
        work.translation_policy = {
          ...body,
          origin: null,
          origin_title: null,
          confirmed_at: "2026-12-05T12:00:00Z",
        };
        return json(work.translation_policy);
      }
      if (path === "/api/works/w1/jobs" && method === "POST") {
        return json(makeJob(String(body?.stage ?? "prepass")));
      }
      if (path === "/api/jobs/8/rerun" && method === "POST") {
        return json(makeJob("prepass"));
      }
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
  return { calls, work };
}

class FakeEventSource {
  onmessage: ((event: MessageEvent) => void) | null = null;
  close() {
    // rien a fermer
  }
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

it("groups both policies in one card with a summary and status", async () => {
  setup(makeWork());
  await screen.findByRole("heading", { name: /Translation settings/i });
  expect(screen.getByText(/Not configured/i)).toBeTruthy();
  expect(screen.getByText(/Characters: Automatic/i)).toBeTruthy();
  expect(screen.getByText(/Distance and length: Keep source unit/i)).toBeTruthy();
  expect(screen.getByText(/^Automatic$/i)).toBeTruthy();
  expect(screen.queryByRole("heading", { name: /Proper-name translation policy/i })).toBeNull();
  expect(screen.queryByRole("heading", { name: /Measurements and units/i })).toBeNull();
  expect(screen.queryByRole("heading", { name: /^Clock times$/i })).toBeNull();
});

it("opens the dialog with both sections and saves the combined policy", async () => {
  const { calls } = setup(makeWork());
  await screen.findByRole("heading", { name: /Translation settings/i });
  fireEvent.click(screen.getByRole("button", { name: /Define translation settings/i }));

  const dialog = await screen.findByRole("dialog");
  within(dialog).getByRole("heading", { name: /Proper-name translation policy/i });
  within(dialog).getByRole("heading", { name: /Measurements and units/i });
  within(dialog).getByRole("heading", { name: /^Clock times$/i });
  const selects = within(dialog).getAllByRole("combobox");
  expect(selects).toHaveLength(10);
  fireEvent.change(selects[2], { target: { value: "keep" } });
  fireEvent.change(selects[3], { target: { value: "metric" } });
  fireEvent.change(selects[9], { target: { value: "24h" } });
  fireEvent.click(within(dialog).getByRole("button", { name: /Save translation settings/i }));

  await waitFor(() => {
    const put = calls.find(
      (call) => call.path === "/api/works/w1/translation-policy" && call.method === "PUT",
    );
    expect(put?.body).toEqual({
      characters: "auto",
      organizations: "auto",
      places: "keep",
      measurements: {
        distance: "metric",
        weight: "original",
        volume: "original",
        area: "original",
        speed: "original",
        temperature: "original",
      },
      times: "24h",
    });
  });
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(await screen.findByText(/^Configured$/i)).toBeTruthy();
});

it("saves a 12-hour clock time choice and shows it in the summary", async () => {
  const { calls } = setup(makeWork());
  await screen.findByRole("heading", { name: /Translation settings/i });
  fireEvent.click(screen.getByRole("button", { name: /Define translation settings/i }));

  const dialog = await screen.findByRole("dialog");
  const selects = within(dialog).getAllByRole("combobox");
  fireEvent.change(selects[9], { target: { value: "12h" } });
  fireEvent.click(within(dialog).getByRole("button", { name: /Save translation settings/i }));

  await waitFor(() => {
    const put = calls.find(
      (call) => call.path === "/api/works/w1/translation-policy" && call.method === "PUT",
    );
    expect(put?.body).toMatchObject({ times: "12h" });
  });
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(await screen.findByText(/^12-hour$/i)).toBeTruthy();
});

it("drafts, payloads and detects an unsaved clock time change", () => {
  expect(timeFormatDraft(null)).toBe(DEFAULT_TIME_FORMAT);
  expect(timeFormatDraft(undefined)).toBe(DEFAULT_TIME_FORMAT);
  expect(timeFormatDraft(DEFAULT_POLICY)).toBe("auto");
  expect(timeFormatDraft({ ...DEFAULT_POLICY, times: "12h" })).toBe("12h");
  expect(timeFormatPayload("24h")).toEqual({ times: "24h" });
  expect(timeFormatChanged(DEFAULT_TIME_FORMAT, DEFAULT_POLICY)).toBe(false);
  expect(timeFormatChanged("12h", DEFAULT_POLICY)).toBe(true);
  expect(timeFormatChanged("24h", { ...DEFAULT_POLICY, times: "24h" })).toBe(false);
});

it("shows the inherited origin notice on the grouped card", async () => {
  setup(makeWork({ origin: "w0", origin_title: "Tome 0" }));
  expect(await screen.findByText(/Inherited from Tome 0/i)).toBeTruthy();
});

it("warns before launching an unconfirmed prepass and can cancel", async () => {
  const { calls } = setup(makeWork());
  await screen.findByRole("heading", { name: /2\. Prepare the vocabulary/i });
  fireEvent.click(buttonStartingWith(stageCard(/2\. Prepare the vocabulary/i), "Start"));

  const dialog = await screen.findByRole("dialog");
  expect(within(dialog).getByText(/Translation settings not confirmed/i)).toBeTruthy();
  fireEvent.click(within(dialog).getByRole("button", { name: /Cancel/i }));

  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(calls.filter((call) => call.path === "/api/works/w1/jobs")).toHaveLength(0);
});

it("launches anyway from the unconfirmed prepass warning", async () => {
  const { calls } = setup(makeWork());
  await screen.findByRole("heading", { name: /2\. Prepare the vocabulary/i });
  fireEvent.click(buttonStartingWith(stageCard(/2\. Prepare the vocabulary/i), "Start"));

  const dialog = await screen.findByRole("dialog");
  fireEvent.click(within(dialog).getByRole("button", { name: /Launch anyway/i }));

  await waitFor(() => {
    const posts = calls.filter(
      (call) => call.path === "/api/works/w1/jobs" && call.method === "POST",
    );
    expect(posts).toHaveLength(1);
    expect(posts[0].body).toMatchObject({ stage: "prepass" });
  });
});

it("opens the settings dialog from the prepass warning without launching", async () => {
  const { calls } = setup(makeWork());
  await screen.findByRole("heading", { name: /2\. Prepare the vocabulary/i });
  fireEvent.click(buttonStartingWith(stageCard(/2\. Prepare the vocabulary/i), "Start"));

  const warning = await screen.findByRole("dialog");
  fireEvent.click(within(warning).getByRole("button", { name: /Define translation settings/i }));

  const dialog = await screen.findByRole("dialog");
  within(dialog).getByRole("heading", { name: /Proper-name translation policy/i });
  within(dialog).getByRole("heading", { name: /Measurements and units/i });
  within(dialog).getByRole("heading", { name: /^Clock times$/i });
  expect(screen.queryByText(/Translation settings not confirmed/i)).toBeNull();
  expect(calls.filter((call) => call.path === "/api/works/w1/jobs")).toHaveLength(0);
});

it("launches a confirmed prepass directly, even with default values", async () => {
  const { calls } = setup(makeWork({ confirmed_at: "2026-12-05T12:00:00Z" }));
  await screen.findByRole("heading", { name: /2\. Prepare the vocabulary/i });
  expect(screen.getByText(/^Configured$/i)).toBeTruthy();
  fireEvent.click(buttonStartingWith(stageCard(/2\. Prepare the vocabulary/i), "Start"));

  await waitFor(() => {
    const posts = calls.filter(
      (call) => call.path === "/api/works/w1/jobs" && call.method === "POST",
    );
    expect(posts).toHaveLength(1);
  });
  expect(screen.queryByText(/Translation settings not confirmed/i)).toBeNull();
});


it("saves an all-default policy as the explicit confirmation", async () => {
  const { calls } = setup(makeWork());
  await screen.findByRole("heading", { name: /Translation settings/i });
  expect(screen.getByText(/Not configured/i)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: /Define translation settings/i }));

  const dialog = await screen.findByRole("dialog");
  fireEvent.click(within(dialog).getByRole("button", { name: /Save translation settings/i }));

  await waitFor(() => {
    const put = calls.find(
      (call) => call.path === "/api/works/w1/translation-policy" && call.method === "PUT",
    );
    expect(put?.body).toEqual(DEFAULT_POLICY_BODY);
  });
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(await screen.findByText(/^Configured$/i)).toBeTruthy();
});

it("closes the settings dialog with Escape", async () => {
  setup(makeWork());
  await screen.findByRole("heading", { name: /Translation settings/i });
  fireEvent.click(screen.getByRole("button", { name: /Define translation settings/i }));
  const dialog = await screen.findByRole("dialog");
  expect(dialog.getAttribute("aria-modal")).toBe("true");
  fireEvent.keyDown(window, { key: "Escape" });
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
});

it("disables defining settings on an archived work", async () => {
  const work = makeWork();
  work.archived_at = "2026-12-05T12:00:00Z";
  setup(work);
  await screen.findByRole("heading", { name: /Translation settings/i });
  const button = screen.getByRole("button", { name: /Define translation settings/i });
  expect((button as HTMLButtonElement).disabled).toBe(true);
  expect(screen.getByText(/Not configured/i)).toBeTruthy();
});

it("hides the settings button for a reader", async () => {
  setup(makeWork(), { role: "reader" });
  await screen.findByRole("heading", { name: /Translation settings/i });
  expect(
    screen.queryByRole("button", { name: /Define translation settings/i }),
  ).toBeNull();
  expect(screen.getByText(/Not configured/i)).toBeTruthy();
});

it("warns before redoing a finished prepass with its original settings", async () => {
  const work = makeWork();
  work.jobs = [makeJob("prepass", "done")];
  const { calls } = setup(work);
  await screen.findByRole("heading", { name: /2\. Prepare the vocabulary/i });
  fireEvent.click(buttonStartingWith(stageCard(/2\. Prepare the vocabulary/i), "Redo (same settings)"));

  const warning = await screen.findByRole("dialog");
  fireEvent.click(within(warning).getByRole("button", { name: /Launch anyway/i }));

  const confirm = await screen.findByRole("dialog");
  fireEvent.click(within(confirm).getByRole("button", { name: /Run again/i }));

  await waitFor(() => {
    const posts = calls.filter(
      (call) => call.path === "/api/jobs/8/rerun" && call.method === "POST",
    );
    expect(posts).toHaveLength(1);
  });
});
