import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { BibleData, BibleEntity, BibleEntityDetail, WorkDetail } from "../src/api";
import { AuthProvider } from "../src/auth";
import { ConfirmProvider } from "../src/help";
import { I18nProvider, SimpleModeProvider } from "../src/i18n";
import { BiblePage } from "../src/pages/BiblePage";
import { BibleEntityPage } from "../src/pages/BibleEntityPage";

const WORK: Partial<WorkDetail> = {
  id: "w1",
  title: "Filter work",
  source_language: "zh",
  target_language: "fr",
  chapter_count: 0,
  chapter_status: {},
  cost_usd: 0,
  bible_version: 1,
  active_jobs: 0,
  archived_at: null,
};

function decision(auteur: string, strategie: string | null = null) {
  return {
    version: 1,
    target_form: "cible",
    strategie,
    justification: null,
    valid_from_chapter: null,
    valid_to_chapter: null,
    auteur,
    created_at: null,
    confidence: null,
  };
}

function entity(overrides: Partial<BibleEntity>): BibleEntity {
  return {
    id: "e1",
    type: "character",
    canonical_form: "Entity",
    first_chapter: 1,
    revealed_at_chapter: 1,
    frequency: 1,
    gender: null,
    gender_from_chapter: null,
    role: null,
    aliases: [],
    current_decision: null,
    ...overrides,
  };
}

const ENTITIES: BibleEntity[] = [
  entity({ id: "e1", canonical_form: "Hero One", gender: "masculine", current_decision: decision("namer") }),
  entity({ id: "e2", canonical_form: "Hero Two", gender: null, current_decision: null }),
  entity({ id: "e3", canonical_form: "Place One", type: "place", gender: "", current_decision: decision("human") }),
  entity({ id: "e4", canonical_form: "Group One", type: "faction", gender: "unknown", current_decision: decision("council") }),
  entity({ id: "e5", canonical_form: "Object One", type: "item", gender: "feminine", current_decision: null }),
  entity({
    id: "e6",
    canonical_form: "Skill One",
    type: "technique",
    gender: "neuter",
    current_decision: decision("namer", "keep"),
  }),
  entity({ id: "e7", canonical_form: "Book One", type: "title", gender: "plural", current_decision: decision("inherited") }),
];

function bible(): BibleData {
  return {
    work_id: "w1",
    version: 1,
    entities: ENTITIES,
    style_guide: null,
    style_version: null,
    style_auteur: null,
    address_rules: [],
    relations: [],
    unknown_gender_count: 3,
  };
}

function detail(): BibleEntityDetail {
  return {
    ...ENTITIES[0],
    decision_history: [],
    diffs: [],
    facts: [],
    address_rules: [],
  };
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function mockApi() {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const raw =
      typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const path = new URL(raw, "http://localhost").pathname;
    const method = (init?.method ?? "GET").toUpperCase();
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
    if (path === "/api/works/w1/bible" && method === "GET") return json(bible());
    if (path === "/api/works/w1/bible/entities/e1" && method === "GET") return json(detail());
    return json({ detail: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
}

class FakeEventSource {
  onmessage: ((event: MessageEvent) => void) | null = null;
  close() {
    // no stream to close in the test
  }
}

function setup() {
  mockApi();
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/works/w1/bible"]}>
        <AuthProvider>
          <SimpleModeProvider>
            <I18nProvider>
              <ConfirmProvider>
                <Routes>
                  <Route path="/works/:workId/bible" element={<BiblePage />} />
                  <Route path="/works/:workId/bible/:entityId" element={<BibleEntityPage />} />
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

describe("BiblePage filters", () => {
  it("shows the global count of every type, decision and gender option", async () => {
    setup();

    await screen.findByText("Hero One");

    expect(screen.getAllByRole("option", { name: "all (7)" })).toHaveLength(3);
    expect(screen.getByRole("option", { name: "Character (2)" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "Place (1)" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "Group (1)" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "Object (1)" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "Technique (1)" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "Title (1)" })).toBeTruthy();

    expect(screen.getByRole("option", { name: "not decided yet (2)" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "strategy: keep (1)" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "author: namer (2)" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "author: council (1)" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "author: human (1)" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "author: inherited (1)" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "author: nomenclature (0)" })).toBeTruthy();
  });

  it("exposes the six gender values and normalizes null, empty and unknown", async () => {
    setup();

    await screen.findByText("Hero One");

    expect(screen.getByRole("option", { name: "Masculine (1)" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "Feminine (1)" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "Neuter (1)" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "Plural (1)" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "Unknown/Undefined (3)" })).toBeTruthy();

    const genderSelect = screen.getAllByRole("combobox")[2] as HTMLSelectElement;
    expect(Array.from(genderSelect.options).map((option) => option.value)).toEqual([
      "all",
      "masculine",
      "feminine",
      "neuter",
      "plural",
      "unknown",
    ]);

    fireEvent.change(genderSelect, { target: { value: "masculine" } });

    expect(screen.getByText("Hero One")).toBeTruthy();
    expect(screen.queryByText("Hero Two")).toBeNull();
    expect(screen.queryByText("Place One")).toBeNull();
    // Counts stay global, they are not intersected with the active filter.
    expect(screen.getByRole("option", { name: "Character (2)" })).toBeTruthy();

    fireEvent.change(genderSelect, { target: { value: "unknown" } });

    expect(screen.getByText("Hero Two")).toBeTruthy();
    expect(screen.getByText("Place One")).toBeTruthy();
    expect(screen.getByText("Group One")).toBeTruthy();
    expect(screen.queryByText("Hero One")).toBeNull();
  });

  it("navigates to the entity detail page from a row and no longer renders the editor inline", async () => {
    setup();

    await screen.findByText("Hero One");
    expect(screen.queryByText("Target form")).toBeNull();

    const link = screen.getByRole("link", { name: "Hero One" });
    expect(link.getAttribute("href")).toBe("/works/w1/bible/e1");

    const row = screen.getByText("Hero One").closest("tr");
    expect(row).not.toBeNull();
    fireEvent.click(row as HTMLTableRowElement);

    await screen.findByText("Target form");
    expect(screen.getByText("Back to the list")).toBeTruthy();
    expect(screen.queryByText("Hero Two")).toBeNull();
  });
});
