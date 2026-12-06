import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ConfirmProvider } from "../src/help";
import { I18nProvider, SimpleModeProvider } from "../src/i18n";
import { RolesTab } from "../src/pages/ModelsPage";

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

const BACKEND = {
  id: "b1",
  name: "OpenRouter",
  provider: "openrouter",
  protocol: "openai_chat",
  base_url: "https://openrouter.ai/api/v1",
  key_set: true,
  key_hint: "â€¦1234",
  extra_headers: null,
  timeout_s: 60,
  max_concurrency: 4,
  rate_limit_per_second: null,
  enabled: true,
  created_at: null,
  updated_at: null,
};

function role(model: string) {
  return {
    role: "judge",
    backend_id: "b1",
    model,
    spec: null,
    thinking: null,
    reasoning_effort: null,
    reasoning_budget: null,
    max_token: null,
    temperature: null,
    effort_ladder: [],
    output_mode: "tool_call",
    guide_key: "models.guide.judge",
    assigned: true,
    fallback: null,
  };
}

function catalogModel(model: string, reasoning: Record<string, unknown> | null) {
  return {
    id: 1,
    model_name: model,
    source: "manual",
    backend_id: "b1",
    known: true,
    supports_structured_output: true,
    reasoning_options: reasoning,
    reasoning_compatibility:
      reasoning === null
        ? {
            status: "incompatible",
            profile: null,
            hard_bound: false,
            can_disable: false,
            reason: "unknown",
          }
        : {
            status: "indicative",
            profile: "effort",
            hard_bound: false,
            can_disable: true,
            reason: "effort_indicative",
          },
  };
}

function mockFetch(model: string, reasoning: Record<string, unknown> | null) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = pathOf(input);
    const method = (init?.method ?? "GET").toUpperCase();
    if (path === "/api/locales") return json({ locales: [] });
    if (path === "/api/llm/backends" && method === "GET") return json([BACKEND]);
    if (path === "/api/llm/roles" && method === "GET") return json([role(model)]);
    if (path === "/api/llm/catalog" && method === "GET") {
      return json({ models: [catalogModel(model, reasoning)] });
    }
    return json({ detail: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function setup() {
  const client = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });
  const tree: ReactNode = (
    <QueryClientProvider client={client}>
      <SimpleModeProvider>
        <I18nProvider>
          <ConfirmProvider>
            <RolesTab canWrite onError={() => {}} />
          </ConfirmProvider>
        </I18nProvider>
      </SimpleModeProvider>
    </QueryClientProvider>
  );
  return render(tree);
}

function saveButton(): HTMLButtonElement {
  return screen.getByRole("button", { name: /^save$/i }) as HTMLButtonElement;
}

beforeEach(() => {
  mockFetch("m/unknown", null);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("Roles reasoning guardrail", () => {
  it("blocks saving when an unknown model is used with reasoning on", async () => {
    setup();
    await screen.findAllByText("judge");
    expect(await screen.findByText("incompatible")).toBeTruthy();
    expect(saveButton().disabled).toBe(false);

    fireEvent.change(screen.getAllByRole("combobox")[1], { target: { value: "on" } });

    await waitFor(() => expect(saveButton().disabled).toBe(true));
    expect(
      screen.getByText(/cannot save: this model cannot bound/i),
    ).toBeTruthy();
  });

  it("allows an effort model but marks it indicative", async () => {
    vi.unstubAllGlobals();
    mockFetch("m/effort", { type: "effort", values: ["low", "high"] });
    setup();
    await screen.findAllByText("judge");
    expect(await screen.findByText("indicative bound")).toBeTruthy();

    fireEvent.change(screen.getAllByRole("combobox")[1], { target: { value: "on" } });

    await waitFor(() => expect(saveButton().disabled).toBe(false));
    expect(screen.queryByText(/cannot save: this model cannot bound/i)).toBeNull();
  });
});




