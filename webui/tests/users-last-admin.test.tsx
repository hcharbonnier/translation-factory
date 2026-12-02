import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../src/auth";
import { ConfirmProvider, PromptProvider } from "../src/help";
import { I18nProvider, SimpleModeProvider } from "../src/i18n";
import { UsersPage } from "../src/pages/UsersPage";

const ADMIN = {
  id: 1,
  username: "admin",
  role: "admin",
  is_active: true,
  must_change_password: false,
  created_at: "2026-01-01T00:00:00Z",
  last_login_at: null,
  theme: null,
};

const EDITOR = {
  id: 2,
  username: "ed",
  role: "editor",
  is_active: true,
  must_change_password: false,
  created_at: "2026-01-01T00:00:00Z",
  last_login_at: null,
  theme: null,
};

function json(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

function setup(users: unknown[]) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const raw =
      typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const path = raw.replace(/^https?:\/\/[^/]+/, "");
    if (path === "/api/auth/me") return json(ADMIN);
    if (path === "/api/locales") return json({ locales: [] });
    if (path === "/api/users") return json(users);
    if (path.startsWith("/api/audit-log")) return json([]);
    return json({ detail: "not found" });
  });
  vi.stubGlobal("fetch", fetchMock);

  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const tree: ReactNode = (
    <QueryClientProvider client={client}>
      <SimpleModeProvider>
        <I18nProvider>
          <AuthProvider>
            <ConfirmProvider>
              <PromptProvider>
                <UsersPage />
              </PromptProvider>
            </ConfirmProvider>
          </AuthProvider>
        </I18nProvider>
      </SimpleModeProvider>
    </QueryClientProvider>
  );
  return render(tree);
}

beforeEach(() => {
  vi.stubGlobal("localStorage", {
    getItem: () => "en",
    setItem: () => undefined,
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("UsersPage last active administrator", () => {
  it("disables deletion, demotion and deactivation for the only active admin", async () => {
    setup([ADMIN, EDITOR]);
    await screen.findByText(/last active administrator/i);

    const selects = screen.getAllByRole("combobox") as HTMLSelectElement[];
    expect(selects[1].disabled).toBe(true);
    expect(selects[2].disabled).toBe(false);

    const checkboxes = screen.getAllByRole("checkbox") as HTMLInputElement[];
    expect(checkboxes[0].disabled).toBe(true);
    expect(checkboxes[1].disabled).toBe(false);

    const deleteButtons = screen.getAllByRole("button", {
      name: /delete/i,
    }) as HTMLButtonElement[];
    expect(deleteButtons[0].disabled).toBe(true);
    expect(deleteButtons[1].disabled).toBe(false);
  });

  it("keeps actions enabled when another active admin exists", async () => {
    setup([ADMIN, { ...EDITOR, id: 3, username: "root", role: "admin" }]);
    await screen.findByText("root");
    expect(screen.queryByText(/last active administrator/i)).toBeNull();

    const checkboxes = screen.getAllByRole("checkbox") as HTMLInputElement[];
    expect(checkboxes[0].disabled).toBe(false);
    expect(checkboxes[1].disabled).toBe(false);

    const deleteButtons = screen.getAllByRole("button", {
      name: /delete/i,
    }) as HTMLButtonElement[];
    expect(deleteButtons[0].disabled).toBe(true);
    expect(deleteButtons[1].disabled).toBe(false);
  });
});
