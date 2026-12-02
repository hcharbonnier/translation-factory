import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { BibleData, BibleEntity, WorkDetail } from "../src/api";
import { AuthProvider } from "../src/auth";
import { ConfirmProvider } from "../src/help";
import { I18nProvider, SimpleModeProvider } from "../src/i18n";
import { BiblePage } from "../src/pages/BiblePage";

const WORK: Partial<WorkDetail> = {
  id: "w1",
  title: "Sticky decision work",
  source_language: "zh",
  target_language: "fr",
  chapter_count: 0,
  chapter_status: {},
  cost_usd: 0,
  bible_version: 1,
  active_jobs: 0,
  archived_at: null,
};

function entity(overrides: Partial<BibleEntity> = {}): BibleEntity {
  return {
    id: "e-hero",
    type: "character",
    canonical_form: "Hero",
    first_chapter: 1,
    revealed_at_chapter: 1,
    frequency: 42,
    gender: null,
    gender_from_chapter: null,
    role: null,
    aliases: [],
    current_decision: {
      version: 3,
      target_form: "Heros",
      strategie: "transpose",
      justification: null,
      valid_from_chapter: null,
      valid_to_chapter: null,
      auteur: "namer",
      created_at: null,
      confidence: 0.82,
    },
    ...overrides,
  };
}

function bible(): BibleData {
  return {
    work_id: "w1",
    version: 1,
    entities: [entity()],
    style_guide: null,
    style_version: null,
    style_auteur: null,
    address_rules: [],
    relations: [],
    unknown_gender_count: 0,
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
                </Routes>
              </ConfirmProvider>
            </I18nProvider>
          </SimpleModeProvider>
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function classList(node: Element | null): string[] {
  return (node?.getAttribute("class") ?? "").split(/\s+/).filter(Boolean);
}

function entityRow(): HTMLTableRowElement {
  const table = document.querySelector("table.border-collapse");
  if (!table) throw new Error("entity table not found");
  const rows = Array.from(table.querySelectorAll("tbody tr")) as HTMLTableRowElement[];
  const row = rows.find((candidate) => candidate.textContent?.includes("Hero"));
  if (!row) throw new Error("entity row not found");
  return row;
}

function decisionCell(): HTMLElement {
  const cells = entityRow().querySelectorAll("td");
  return cells[cells.length - 1] as HTMLElement;
}

beforeEach(() => {
  vi.stubGlobal("EventSource", FakeEventSource as unknown as typeof EventSource);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("BiblePage decision column", () => {
  it("pins the decision header to the right of the scroll container", async () => {
    setup();

    const header = await screen.findByRole("columnheader", { name: "Decision" });
    const classes = classList(header);
    for (const expected of [
      "sticky",
      "right-0",
      "z-20",
      "whitespace-nowrap",
      "border-l",
      "bg-surface",
    ]) {
      expect(classes).toContain(expected);
    }
    expect(header.tagName).toBe("TH");
  });

  it("pins decision cells and keeps the row background readable", async () => {
    setup();

    await screen.findByText("Hero");
    const cell = decisionCell();
    const classes = classList(cell);
    for (const expected of [
      "sticky",
      "right-0",
      "z-10",
      "whitespace-nowrap",
      "border-l",
      "bg-surface",
      "group-hover:bg-surface-2",
    ]) {
      expect(classes).toContain(expected);
    }

    fireEvent.click(entityRow());
    await waitFor(() => {
      const selected = classList(decisionCell());
      expect(selected).toContain("bg-accent-soft");
      expect(selected).not.toContain("bg-surface");
    });
  });

  it("splits the list and editor only on 2xl and hides secondary columns below xl", async () => {
    setup();

    const table = await screen.findByText("Hero");
    const grid = table.closest("div.grid");
    expect(grid).not.toBeNull();
    const gridClasses = classList(grid);
    expect(gridClasses).toContain("2xl:grid-cols-2");
    expect(gridClasses).not.toContain("lg:grid-cols-2");

    const frequency = screen.getByRole("columnheader", { name: "Freq." });
    expect(classList(frequency)).toContain("hidden");
    expect(classList(frequency)).toContain("xl:table-cell");

    const firstAppearance = screen.getByRole("columnheader", { name: "1st occ." });
    expect(classList(firstAppearance)).toContain("hidden");
    expect(classList(firstAppearance)).toContain("xl:table-cell");

    for (const name of ["Entity", "Type", "Strategy", "Confidence", "Decision"]) {
      const header = screen.getByRole("columnheader", { name });
      expect(classList(header)).not.toContain("hidden");
    }

    const cells = Array.from(entityRow().querySelectorAll("td"));
    expect(cells).toHaveLength(7);
    expect(classList(cells[2])).toContain("hidden");
    expect(classList(cells[3])).toContain("hidden");
    for (const index of [0, 1, 4, 5, 6]) {
      expect(classList(cells[index])).not.toContain("hidden");
    }
    expect(classList(cells[6])).toContain("sticky");
  });
});
