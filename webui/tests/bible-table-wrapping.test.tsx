import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { BibleData, BibleEntity, WorkDetail } from "../src/api";
import { AuthProvider } from "../src/auth";
import { ConfirmProvider } from "../src/help";
import { I18nProvider, SimpleModeProvider } from "../src/i18n";
import { BiblePage } from "../src/pages/BiblePage";

const WORK: Partial<WorkDetail> = {
  id: "w1",
  title: "Wrapping decision work",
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
    canonical_form: "Hero of the long canonical form",
    first_chapter: 1,
    revealed_at_chapter: 1,
    frequency: 42,
    gender: null,
    gender_from_chapter: null,
    role: null,
    aliases: [],
    current_decision: {
      version: 3,
      target_form: "Un tres long nom cible qui doit passer a la ligne",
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

function hasWrapping(classes: string[]): boolean {
  return (
    classes.includes("break-words") &&
    (classes.includes("whitespace-normal") || classes.includes("flex-wrap"))
  );
}

function entityRow(): HTMLTableRowElement {
  const table = document.querySelector("table.border-collapse");
  if (!table) throw new Error("entity table not found");
  const rows = Array.from(table.querySelectorAll("tbody tr")) as HTMLTableRowElement[];
  const row = rows.find((candidate) => candidate.textContent?.includes("Hero"));
  if (!row) throw new Error("entity row not found");
  return row;
}

function forceOverflowClasses(classes: string[]): string[] {
  return classes.filter(
    (name) =>
      name === "sticky" ||
      name === "whitespace-nowrap" ||
      name === "table-fixed" ||
      /^min-w-/.test(name) ||
      /^w-\[/.test(name) ||
      /^w-(0|px|2|4|8|10|12|16|20|24|28|32|36|40|44|48|52|56|60|64|72|80|96)$/.test(
        name,
      ),
  );
}

beforeEach(() => {
  vi.stubGlobal("EventSource", FakeEventSource as unknown as typeof EventSource);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("BiblePage entity table wrapping", () => {
  it("lets the entity, type and decision headers wrap instead of forcing nowrap", async () => {
    setup();

    for (const name of ["Entity", "Type", "Decision"]) {
      const header = await screen.findByRole("columnheader", { name });
      expect(hasWrapping(classList(header))).toBe(true);
    }

    const decision = screen.getByRole("columnheader", { name: "Decision" });
    expect(classList(decision)).not.toContain("sticky");
    expect(classList(decision)).not.toContain("whitespace-nowrap");
  });

  it("wraps entity, type and decision values and drops sticky positioning", async () => {
    setup();

    await screen.findByText("Hero of the long canonical form");
    const cells = Array.from(entityRow().querySelectorAll("td")) as HTMLElement[];
    expect(cells).toHaveLength(7);

    for (const index of [0, 1, 6]) {
      expect(hasWrapping(classList(cells[index]))).toBe(true);
      expect(classList(cells[index])).not.toContain("sticky");
      expect(classList(cells[index])).not.toContain("whitespace-nowrap");
      expect(classList(cells[index])).not.toContain("truncate");
      expect(classList(cells[index])).not.toContain("overflow-hidden");
    }

    for (const name of ["Entity", "Type", "Decision"]) {
      const header = screen.getByRole("columnheader", { name });
      expect(classList(header)).not.toContain("truncate");
      expect(classList(header)).not.toContain("hidden");
    }

    const chip = cells[6].querySelector("span");
    expect(chip).not.toBeNull();
    expect(hasWrapping(classList(chip))).toBe(true);
  });

  it("keeps secondary columns visible and forces no column widths", async () => {
    setup();

    await screen.findByText("Hero of the long canonical form");
    for (const name of ["Freq.", "1st occ."]) {
      const header = screen.getByRole("columnheader", { name });
      expect(classList(header)).not.toContain("hidden");
      expect(classList(header)).not.toContain("xl:hidden");
    }

    const cells = Array.from(entityRow().querySelectorAll("td")) as HTMLElement[];
    for (const [index, label] of [
      [2, "frequency"],
      [3, "first appearance"],
    ] as const) {
      expect(classList(cells[index])).not.toContain("hidden");
      expect(classList(cells[index]).join(" ")).not.toContain(label);
    }

    const table = document.querySelector("table.border-collapse");
    expect(table).not.toBeNull();
    expect(classList(table)).not.toContain("table-fixed");
    if (table) {
      expect(forceOverflowClasses(classList(table))).toEqual([]);
    }

    for (const node of [entityRow(), ...cells]) {
      expect(forceOverflowClasses(classList(node))).toEqual([]);
    }
  });
});
