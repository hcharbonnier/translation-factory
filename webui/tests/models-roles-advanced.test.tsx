import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../src/auth";
import { ConfirmProvider } from "../src/help";
import { I18nProvider, SimpleModeProvider } from "../src/i18n";
import { ModelsPage } from "../src/pages/ModelsPage";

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

const USER = {
  id: 1,
  username: "admin",
  role: "admin",
  is_active: true,
  must_change_password: false,
  created_at: "2026-01-01T00:00:00Z",
  last_login_at: null,
  theme: null,
};

const BACKEND = {
  id: "b1",
  name: "OpenRouter",
  provider: "openrouter",
  protocol: "openai_chat",
  base_url: "https://openrouter.ai/api/v1",
  key_set: true,
  key_hint: "...1234",
  extra_headers: null,
  timeout_s: 60,
  max_concurrency: 4,
  rate_limit_per_second: null,
  enabled: true,
  created_at: null,
  updated_at: null,
};

const CATALOG_MODEL = {
  id: 1,
  model_name: "qwen/qwen3",
  source: "manual",
  backend_id: "b1",
  known: true,
  supports_structured_output: true,
  reasoning_options: null,
  reasoning_compatibility: {
    status: "incompatible",
    profile: null,
    hard_bound: false,
    can_disable: false,
    reason: "unknown",
  },
};

const ROLE = {
  role: "judge",
  backend_id: "b1",
  model: "qwen/qwen3",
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

const PLAN = {
  slots: [
    {
      id: "translator",
      label_key: "models.plan.slot.translator",
      qualities: ["translation_quality"],
      roles: ["translator"],
      optional: false,
      fallback_slot: null,
      selected: null,
    },
  ],
  overrides: {},
  roles: [],
  warnings: [],
  second_chance_guidance: "",
};

const CONFIG = {
  base_url: "",
  timeout_s: 600,
  max_concurrency: 4,
  prompts_version: "v1",
  models_version: null,
  config_ready: true,
  dev_mode: false,
  roles: [],
};

const SECRETS = {
  master_key_set: true,
  master_key_state: "ok",
  master_key_min_len: 32,
  cipher_id: "aes",
};

interface RecordedCall {
  method: string;
  path: string;
  body: Record<string, unknown> | null;
}

function mockApi() {
  const calls: RecordedCall[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = pathOf(input);
    const method = (init?.method ?? "GET").toUpperCase();
    const body =
      typeof init?.body === "string" ? (JSON.parse(init.body) as Record<string, unknown>) : null;
    calls.push({ method, path, body });
    if (path === "/api/auth/me" && method === "GET") return json(USER);
    if (path === "/api/locales") return json({ locales: [] });
    if (path === "/api/llm/config" && method === "GET") return json(CONFIG);
    if (path === "/api/llm/secrets/status" && method === "GET") return json(SECRETS);
    if (path === "/api/llm/backends" && method === "GET") return json([BACKEND]);
    if (path === "/api/llm/provider-presets" && method === "GET") return json([]);
    if (path === "/api/llm/catalog" && method === "GET") return json({ models: [CATALOG_MODEL] });
    if (path === "/api/llm/model-plan" && method === "GET") return json(PLAN);
    if (path === "/api/llm/roles" && method === "GET") return json([ROLE]);
    if (path.startsWith("/api/llm/roles/judge/impact") && method === "GET") {
      return json({
        role: "judge",
        current_spec: "old",
        new_spec: "new",
        changed: true,
        segments: 4,
        chapters: 1,
        global_impact: false,
        message: "judge changes 4 segments",
      });
    }
    if (path === "/api/llm/roles/judge" && method === "PUT") {
      return json({ ...ROLE, ...(body ?? {}) });
    }
    return json({ detail: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return calls;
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
      <AuthProvider>
        <SimpleModeProvider>
          <I18nProvider>
            <ConfirmProvider>
              <ModelsPage />
            </ConfirmProvider>
          </I18nProvider>
        </SimpleModeProvider>
      </AuthProvider>
    </QueryClientProvider>
  );
  return render(tree);
}

async function openPlan() {
  const planTab = await screen.findByRole("tab", { name: /model plan/i });
  fireEvent.click(planTab);
  await screen.findByText("Capacity slots");
}

async function openRoleEditor() {
  fireEvent.click(screen.getByRole("button", { name: /advanced settings/i }));
  fireEvent.click(screen.getByRole("button", { name: /open the per-role editor/i }));
  await screen.findByText("Per-role editor");
}

beforeEach(() => {
  vi.stubGlobal("fetch", vi.fn());
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("Models advanced role editor", () => {
  it("hides the Roles tab and opens the per-role editor from the plan's Advanced section", async () => {
    mockApi();
    setup();

    expect(await screen.findByRole("tab", { name: /model plan/i })).toBeTruthy();
    expect(
      screen.queryByRole("tab", { name: /roles|who does what/i }),
    ).toBeNull();

    await openPlan();
    await openRoleEditor();
    await screen.findByText("judge");

    // All per-role fields remain available in the advanced view.
    for (const label of [
      "Output cap (tokens)",
      "Temperature",
      "Effort ladder",
      "Structured output",
      "Thinking",
    ]) {
      expect(screen.getByText(label)).toBeTruthy();
    }
    expect(screen.getByRole("button", { name: /^test$/i })).toBeTruthy();
    expect(screen.getByRole("button", { name: /^save$/i })).toBeTruthy();

    // The advanced view is dedicated: the main tab bar is gone and a clear way
    // back to the plan is offered.
    expect(screen.queryByRole("tab", { name: /model plan/i })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /back to the model plan/i }));
    expect(await screen.findByText("Capacity slots")).toBeTruthy();
    expect(screen.getByRole("tab", { name: /model plan/i })).toBeTruthy();
  });

  it("saves a per-role edit from the advanced view", async () => {
    const calls = mockApi();
    setup();

    await openPlan();
    await openRoleEditor();
    await screen.findByText("judge");

    const cap = screen.getAllByRole("spinbutton")[0] as HTMLInputElement;
    fireEvent.change(cap, { target: { value: "2048" } });
    fireEvent.click(screen.getByRole("button", { name: /^save$/i }));

    expect(await screen.findByText("Impact of this change")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /save and re-translate/i }));

    await waitFor(() => {
      const put = calls.find(
        (call) => call.method === "PUT" && call.path === "/api/llm/roles/judge",
      );
      expect(put?.body).toMatchObject({ max_token: 2048, model: "qwen/qwen3" });
    });
  });
});
