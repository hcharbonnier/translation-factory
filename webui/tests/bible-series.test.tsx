import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type {
  BibleData,
  SeriesBible,
  WorkDetail,
} from "../src/api";
import { AuthProvider } from "../src/auth";
import { ConfirmProvider } from "../src/help";
import { I18nProvider, SimpleModeProvider } from "../src/i18n";
import { BiblePage } from "../src/pages/BiblePage";
import { SeriesBiblePanel } from "../src/pages/BibleSeries";

const SERIES: SeriesBible = {
  series_key: "w1",
  focus_work_id: "w2",
  works: [
    {
      id: "w1",
      title: "Tome 1",
      source_language: "zh-s",
      target_language: "fr",
      chapter_count: 3,
      chapter_status: { translated: 3 },
      bible_version: 2,
      archived_at: null,
      inherited_decisions: 0,
      local_decisions: 1,
      undecided_entities: 0,
    },
    {
      id: "w2",
      title: "Tome 2",
      source_language: "zh-s",
      target_language: "fr",
      chapter_count: 2,
      chapter_status: { translated: 1, flagged: 1 },
      bible_version: 1,
      archived_at: null,
      inherited_decisions: 1,
      local_decisions: 1,
      undecided_entities: 1,
    },
  ],
  relations: [{ work_id: "w2", related_work_id: "w1", kind: "sequel" }],
  total_entries: 4,
  limit: 500,
  offset: 0,
  truncated: false,
  entries: [
    {
      work_id: "w1",
      entity_id: "e1",
      canonical_form: "Hero",
      type: "character",
      target_form: "Heros",
      strategie: "transcription",
      auteur: "nomenclature",
      inherited: false,
      origin_work_id: null,
      origin_ref_id: null,
      origin_work_title: null,
      version: 1,
    },
    {
      work_id: "w2",
      entity_id: "e2",
      canonical_form: "Hero",
      type: "character",
      target_form: "Heros",
      strategie: "transcription",
      auteur: "inherited",
      inherited: true,
      origin_work_id: "w1",
      origin_ref_id: "42",
      origin_work_title: "Tome 1",
      version: 1,
    },
    {
      work_id: "w2",
      entity_id: "e3",
      canonical_form: "Ville",
      type: "place",
      target_form: "La Ville",
      strategie: "translation",
      auteur: "human",
      inherited: false,
      origin_work_id: null,
      origin_ref_id: null,
      origin_work_title: null,
      version: 2,
    },
    {
      work_id: "w2",
      entity_id: "e6",
      canonical_form: "Relique",
      type: "item",
      target_form: null,
      strategie: null,
      auteur: null,
      inherited: false,
      origin_work_id: null,
      origin_ref_id: null,
      origin_work_title: null,
      version: null,
    },
  ],
};

const WORK: Partial<WorkDetail> = {
  id: "w2",
  title: "Tome 2",
  source_language: "zh-s",
  target_language: "fr",
  chapter_count: 2,
  chapter_status: { translated: 1, flagged: 1 },
  cost_usd: 0,
  bible_version: 1,
  active_jobs: 0,
  archived_at: null,
  relations: [],
};

const BIBLE: BibleData = {
  work_id: "w2",
  version: 1,
  entities: [],
  style_guide: null,
  style_version: null,
  style_auteur: null,
  address_rules: [],
  relations: [],
  unknown_gender_count: 0,
};

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function localesFetch() {
  return vi.fn(async (input: RequestInfo | URL, _init?: RequestInit) => {
    const raw =
      typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const path = new URL(raw, "http://localhost").pathname;
    if (path === "/api/locales") return json({ locales: [] });
    return json({ detail: "not found" }, 404);
  });
}

class FakeEventSource {
  onmessage: ((event: MessageEvent) => void) | null = null;
  close() {
    // no stream to close in the test
  }
}

function setupPanel(data: SeriesBible = SERIES, fetchMock = localesFetch()) {
  vi.stubGlobal("fetch", fetchMock);
  render(
    <MemoryRouter>
      <SimpleModeProvider>
        <I18nProvider>
          <ConfirmProvider>
            <SeriesBiblePanel data={data} loading={false} error={false} />
          </ConfirmProvider>
        </I18nProvider>
      </SimpleModeProvider>
    </MemoryRouter>,
  );
  return fetchMock;
}

function setupPage(fetchMock: ReturnType<typeof vi.fn>) {
  vi.stubGlobal("fetch", fetchMock);
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/works/w2/bible"]}>
        <AuthProvider>
          <SimpleModeProvider>
            <I18nProvider>
              <ConfirmProvider>
                <Routes>
                  <Route path="/works/:workId/bible" element={<BiblePage />} />
                </Routes>
              </ConfirmProvider>
            </I18nProvider>
          </SimpleModeProvider>
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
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

describe("SeriesBiblePanel", () => {
  it("shows inherited origin, local and undecided decisions without writes", async () => {
    const fetchMock = localesFetch();
    setupPanel(SERIES, fetchMock);

    await screen.findByText(
      "Read-only: this view writes nothing and never re-decides a term.",
    );
    expect(screen.getByText("42")).toBeTruthy();
    expect(screen.getAllByText("Local").length).toBeGreaterThan(0);
    expect(screen.getByText("Undecided")).toBeTruthy();
    expect(screen.getByText("Followed by")).toBeTruthy();
    expect(screen.getByText("Sequel of")).toBeTruthy();
    expect(screen.getAllByRole("link", { name: "Tome 1" }).length).toBeGreaterThan(0);

    const entityLinks = screen.getAllByRole("link", { name: "Hero" });
    expect(entityLinks.some((link) => link.getAttribute("href") === "/works/w2/bible/e2")).toBe(
      true,
    );

    const filter = screen.getByRole("combobox");
    fireEvent.change(filter, { target: { value: "inherited" } });
    expect(screen.queryByText(/La Ville/)).toBeNull();

    fireEvent.change(filter, { target: { value: "local" } });
    expect(screen.getByText(/La Ville/)).toBeTruthy();
    expect(screen.queryByText("42")).toBeNull();
    expect(screen.queryByText("Relique")).toBeNull();

    fireEvent.change(filter, { target: { value: "undecided" } });
    expect(screen.getByText("Relique")).toBeTruthy();
    expect(screen.queryByText(/La Ville/)).toBeNull();
    expect(screen.queryByText("Hero")).toBeNull();

    fireEvent.change(filter, { target: { value: "all" } });
    expect(screen.getByText(/La Ville/)).toBeTruthy();
    expect(screen.getByText("Relique")).toBeTruthy();

    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    const methods = fetchMock.mock.calls.map(([, init]) =>
      ((init as RequestInit | undefined)?.method ?? "GET").toUpperCase(),
    );
    expect(methods.every((method) => method === "GET")).toBe(true);
  });

  it("shows a truncation note", async () => {
    const truncated: SeriesBible = {
      ...SERIES,
      entries: SERIES.entries.slice(0, 2),
      total_entries: 10,
      truncated: true,
    };
    setupPanel(truncated);
    await screen.findByText("Showing 2 of 10 decisions; the series view is capped.");
  });

  it("shows the no-relation and empty-decision states for a single work", async () => {
    const single: SeriesBible = {
      ...SERIES,
      focus_work_id: "w1",
      works: [SERIES.works[0]!],
      relations: [],
      entries: [],
      total_entries: 0,
      truncated: false,
    };
    setupPanel(single);
    await screen.findByText("No series relation is declared for this work yet.");
    expect(screen.getByText("No decision matches this filter.")).toBeTruthy();
  });
});

describe("BiblePage series tab", () => {
  it("loads the grouped series view on demand", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, _init?: RequestInit) => {
      const raw =
        typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
      const path = new URL(raw, "http://localhost").pathname;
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
      if (path === "/api/works/w2") return json(WORK);
      if (path === "/api/works/w2/bible") return json(BIBLE);
      if (path === "/api/works/w2/bible/series") return json(SERIES);
      return json({ detail: "not found" }, 404);
    });
    setupPage(fetchMock);

    await screen.findByRole("tab", { name: /Series/ });
    expect(
      fetchMock.mock.calls.some(([input]) => {
        const raw =
          typeof input === "string"
            ? input
            : input instanceof URL
              ? input.toString()
              : input.url;
        return new URL(raw, "http://localhost").pathname === "/api/works/w2/bible/series";
      }),
    ).toBe(false);

    fireEvent.click(screen.getByRole("tab", { name: /Series/ }));

    await screen.findByText(
      "Read-only grouped view of the vocabulary across the declared series. " +
        "Works are grouped by their series relations; inherited decisions show " +
        "the work and source row they come from.",
    );
    expect(
      fetchMock.mock.calls.some(([input]) => {
        const raw =
          typeof input === "string"
            ? input
            : input instanceof URL
              ? input.toString()
              : input.url;
        return new URL(raw, "http://localhost").pathname === "/api/works/w2/bible/series";
      }),
    ).toBe(true);
  });
});
