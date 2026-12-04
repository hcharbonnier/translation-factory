import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../src/auth";
import { AppShell } from "../src/components/AppShell";
import { ConfirmProvider } from "../src/help";
import { I18nProvider, SimpleModeProvider } from "../src/i18n";

const STORAGE_KEY = "factory.sidebar.collapsed";

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function mockApi() {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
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
    if (path === "/api/llm/config") return json({ dev_mode: false });
    if (path === "/api/live") return json({ llm: { count: 0, calls: [] }, jobs: { count: 0, jobs: [] } });
    if (path === "/api/budget") {
      return json({ spent_usd: 0, limit_usd: 10, operator_state: "running", auto_status: "ok" });
    }
    return json({ detail: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
}

function setup() {
  mockApi();
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/"]}>
        <SimpleModeProvider>
          <I18nProvider>
            <ConfirmProvider>
              <AuthProvider>
                <AppShell>
                  <p>content</p>
                </AppShell>
              </AuthProvider>
            </ConfirmProvider>
          </I18nProvider>
        </SimpleModeProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function sidebar(): HTMLElement {
  const aside = document.querySelector("aside");
  if (!aside) throw new Error("sidebar not found");
  return aside;
}

function classList(node: Element): string[] {
  return (node.getAttribute("class") ?? "").split(/\s+/).filter(Boolean);
}

beforeEach(() => {
  localStorage.clear();
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
  }));
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("AppShell collapsible sidebar", () => {
  it("starts expanded with labels and a full-width rail", () => {
    setup();

    const aside = sidebar();
    expect(classList(aside)).toContain("w-60");
    expect(classList(aside)).not.toContain("w-16");
    expect(within(aside).getByText("My books")).toBeTruthy();
    expect(within(aside).getByText("Library")).toBeTruthy();

    const toggle = within(aside).getByRole("button", { name: "Collapse the navigation" });
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
  });

  it("collapses to an icon-only rail, hides labels and persists the choice", () => {
    setup();

    const aside = sidebar();
    fireEvent.click(within(aside).getByRole("button", { name: "Collapse the navigation" }));

    expect(classList(aside)).toContain("w-16");
    expect(classList(aside)).not.toContain("w-60");
    expect(within(aside).queryByText("My books")).toBeNull();
    expect(within(aside).queryByText("Library")).toBeNull();

    const link = within(aside).getByRole("link", { name: "My books" });
    expect(link.getAttribute("title")).toBe("My books");

    const toggle = within(aside).getByRole("button", { name: "Expand the navigation" });
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(localStorage.getItem(STORAGE_KEY)).toBe("true");
  });

  it("restores the collapsed state from localStorage and can expand again", () => {
    localStorage.setItem(STORAGE_KEY, "true");
    setup();

    const aside = sidebar();
    expect(classList(aside)).toContain("w-16");
    expect(within(aside).queryByText("My books")).toBeNull();

    fireEvent.click(within(aside).getByRole("button", { name: "Expand the navigation" }));

    expect(classList(aside)).toContain("w-60");
    expect(within(aside).getByText("My books")).toBeTruthy();
    expect(localStorage.getItem(STORAGE_KEY)).toBe("false");
  });
});
