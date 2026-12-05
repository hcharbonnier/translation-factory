import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ConfirmProvider } from "../src/help";
import { I18nProvider, SimpleModeProvider } from "../src/i18n";
import { BackendsTab, SettingsTab } from "../src/pages/ModelsPage";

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

interface RecordedRequest {
  path: string;
  method: string;
  body: unknown;
}

function requestBody(init?: RequestInit): unknown {
  if (typeof init?.body !== "string") return null;
  try {
    return JSON.parse(init.body);
  } catch {
    return init.body;
  }
}

function setting(overrides: Record<string, unknown>) {
  return {
    default: null,
    value: null,
    minimum: null,
    maximum: null,
    choices: [],
    order: 0,
    restart: false,
    label_key: "",
    help_key: "",
    ...overrides,
  };
}

function wrap(node: ReactNode, withConfirm = false): ReactNode {
  const client = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });
  const content = withConfirm ? <ConfirmProvider>{node}</ConfirmProvider> : node;
  return (
    <QueryClientProvider client={client}>
      <SimpleModeProvider>
        <I18nProvider>{content}</I18nProvider>
      </SimpleModeProvider>
    </QueryClientProvider>
  );
}

const MAX_CONCURRENCY = setting({
  key: "llm_max_concurrency",
  kind: "int",
  value: 0,
  minimum: 0,
  order: 21,
  label_key: "settings.llm_max_concurrency.label",
  help_key: "settings.llm_max_concurrency.help",
});

const CONFIDENCE = setting({
  key: "confidence_threshold",
  kind: "float",
  value: 0.5,
  minimum: 0.0,
  maximum: 1.0,
  order: 30,
  label_key: "settings.confidence_threshold.label",
  help_key: "settings.confidence_threshold.help",
});

const TOKEN_CAP = setting({
  key: "budget_token_cap",
  kind: "int|null",
  value: 1000,
  minimum: 1,
  order: 11,
  label_key: "settings.budget_token_cap.label",
  help_key: "settings.budget_token_cap.help",
});

let requests: RecordedRequest[] = [];

function mockSettingsFetch() {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = pathOf(input);
    const method = (init?.method ?? "GET").toUpperCase();
    requests.push({ path, method, body: requestBody(init) });

    if (path === "/api/locales") return json({ locales: [] });
    if (path === "/api/llm/settings" && method === "GET") {
      return json({ settings: [MAX_CONCURRENCY, CONFIDENCE, TOKEN_CAP] });
    }
    const update = path.match(/^\/api\/llm\/settings\/([^/]+)$/);
    if (update && method === "PUT") {
      const key = decodeURIComponent(update[1]);
      const body = requestBody(init) as { value?: unknown } | null;
      return json({ ...MAX_CONCURRENCY, key, value: body?.value ?? null });
    }
    if (path === "/api/llm/secrets/status" && method === "GET") {
      return json({
        master_key_set: true,
        master_key_state: "ok",
        master_key_min_len: 32,
        backends: [],
      });
    }
    if (path === "/api/llm/versions" && method === "GET") return json({ versions: [] });
    return json({ detail: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function settingPuts(): RecordedRequest[] {
  return requests.filter(
    (request) => request.method === "PUT" && request.path.startsWith("/api/llm/settings/"),
  );
}

describe("SettingsTab numeric bounds", () => {
  beforeEach(() => {
    requests = [];
    mockSettingsFetch();
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("rejects a negative llm_max_concurrency without calling PUT", async () => {
    const onError = vi.fn();
    render(wrap(<SettingsTab canWrite onError={onError} />));

    const input = (await screen.findByLabelText("LLM concurrency")) as HTMLInputElement;
    fireEvent.change(input, { target: { value: "-3" } });
    fireEvent.blur(input);

    await waitFor(() =>
      expect(onError).toHaveBeenCalledWith("Value must be at least 0."),
    );
    expect(settingPuts()).toEqual([]);
  });

  it("renders min/max and step from the API setting metadata", async () => {
    render(wrap(<SettingsTab canWrite onError={() => undefined} />));

    const intInput = (await screen.findByLabelText("LLM concurrency")) as HTMLInputElement;
    expect(intInput.min).toBe("0");
    expect(intInput.max).toBe("");
    expect(intInput.step).toBe("1");

    const floatInput = (await screen.findByLabelText("Judge confidence threshold")) as HTMLInputElement;
    expect(floatInput.min).toBe("0");
    expect(floatInput.max).toBe("1");
    expect(floatInput.step).toBe("any");
  });

  it("sends a valid value exactly once", async () => {
    const onError = vi.fn();
    render(wrap(<SettingsTab canWrite onError={onError} />));

    const input = (await screen.findByLabelText("LLM concurrency")) as HTMLInputElement;
    fireEvent.change(input, { target: { value: "4" } });
    fireEvent.blur(input);

    await waitFor(() => expect(settingPuts()).toHaveLength(1));
    expect(settingPuts()[0]?.body).toEqual({ value: 4 });
    expect(onError).toHaveBeenCalledWith(null);
  });

  it("accepts empty only for nullable numeric settings", async () => {
    const onError = vi.fn();
    render(wrap(<SettingsTab canWrite onError={onError} />));

    const nullable = (await screen.findByLabelText("Token ceiling (per run)")) as HTMLInputElement;
    fireEvent.change(nullable, { target: { value: "" } });
    fireEvent.blur(nullable);

    await waitFor(() => expect(settingPuts()).toHaveLength(1));
    expect(settingPuts()[0]?.body).toEqual({ value: null });

    const required = (await screen.findByLabelText("LLM concurrency")) as HTMLInputElement;
    fireEvent.change(required, { target: { value: "" } });
    fireEvent.blur(required);

    await waitFor(() =>
      expect(onError).toHaveBeenCalledWith("A value is required for this setting."),
    );
    expect(settingPuts()).toHaveLength(1);
  });
});

const PRESET = {
  id: "openai_compatible",
  label: "OpenAI compatible",
  kind: "hosted",
  provider: "openai",
  base_url: "https://llm.example/v1",
  protocols: ["openai_chat"],
  key_required: false,
  endpoint_editable: false,
};

function mockBackendsFetch() {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = pathOf(input);
    const method = (init?.method ?? "GET").toUpperCase();
    requests.push({ path, method, body: requestBody(init) });

    if (path === "/api/locales") return json({ locales: [] });
    if (path === "/api/llm/backends" && method === "GET") return json([]);
    if (path === "/api/llm/provider-presets" && method === "GET") return json([PRESET]);
    if (path === "/api/llm/backends" && method === "POST") {
      return json({ id: "b1", name: "Backend", enabled: true });
    }
    return json({ detail: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function backendPosts(): RecordedRequest[] {
  return requests.filter(
    (request) => request.method === "POST" && request.path === "/api/llm/backends",
  );
}

async function renderBackendForm(onError: (message: string | null) => void) {
  render(wrap(<BackendsTab canWrite onError={onError} />, true));
  const name = (await screen.findByRole("textbox")) as HTMLInputElement;
  fireEvent.change(name, { target: { value: "Backend" } });
  const timeout = (await screen.findByLabelText("Timeout (s)")) as HTMLInputElement;
  const concurrency = (await screen.findByLabelText("Concurrency")) as HTMLInputElement;
  return { timeout, concurrency };
}

describe("BackendsTab numeric bounds", () => {
  beforeEach(() => {
    requests = [];
    mockBackendsFetch();
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("never posts a negative max_concurrency", async () => {
    const onError = vi.fn();
    const { concurrency } = await renderBackendForm(onError);

    fireEvent.change(concurrency, { target: { value: "-5" } });
    expect(concurrency.value).toBe("0");

    fireEvent.click(screen.getByRole("button", { name: /save/i }));

    await waitFor(() => expect(backendPosts()).toHaveLength(1));
    const body = backendPosts()[0]?.body as { max_concurrency?: number };
    expect(body.max_concurrency).toBe(0);
    expect(body.max_concurrency ?? 0).toBeGreaterThanOrEqual(0);
  });

  it("keeps timeout at or above 1 and still saves valid values", async () => {
    const onError = vi.fn();
    const { timeout, concurrency } = await renderBackendForm(onError);

    fireEvent.change(timeout, { target: { value: "-10" } });
    expect(timeout.value).toBe("1");
    fireEvent.change(timeout, { target: { value: "30" } });
    fireEvent.change(concurrency, { target: { value: "7" } });

    fireEvent.click(screen.getByRole("button", { name: /save/i }));

    await waitFor(() => expect(backendPosts()).toHaveLength(1));
    const body = backendPosts()[0]?.body as {
      timeout_s?: number;
      max_concurrency?: number;
    };
    expect(body.timeout_s).toBe(30);
    expect(body.max_concurrency).toBe(7);
    expect(onError).toHaveBeenCalledWith(null);
  });

  it("posts an empty rate limit as inherit on create", async () => {
    const onError = vi.fn();
    await renderBackendForm(onError);

    const rate = (await screen.findByLabelText("Rate limit (calls/s)")) as HTMLInputElement;
    expect(rate.value).toBe("");

    fireEvent.click(screen.getByRole("button", { name: /save/i }));

    await waitFor(() => expect(backendPosts()).toHaveLength(1));
    const body = backendPosts()[0]?.body as {
      rate_limit_per_second?: number | null;
      clear_rate_limit?: boolean;
    };
    expect(body.rate_limit_per_second).toBeNull();
    expect(body.clear_rate_limit).toBeUndefined();
  });
});

const BACKEND = {
  id: "b1",
  name: "Backend",
  provider: "openai_compatible",
  protocol: "openai_chat",
  base_url: "https://llm.example/v1",
  key_set: false,
  key_hint: null,
  extra_headers: null,
  timeout_s: 600,
  max_concurrency: 0,
  rate_limit_per_second: 2.5,
  enabled: true,
};

function mockBackendsFetchWithBackend() {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = pathOf(input);
    const method = (init?.method ?? "GET").toUpperCase();
    requests.push({ path, method, body: requestBody(init) });

    if (path === "/api/locales") return json({ locales: [] });
    if (path === "/api/llm/backends" && method === "GET") return json([BACKEND]);
    if (path === "/api/llm/provider-presets" && method === "GET") return json([PRESET]);
    if (path === "/api/llm/backends/b1" && method === "PATCH") {
      const body = requestBody(init) as Record<string, unknown> | null;
      return json({
        ...BACKEND,
        rate_limit_per_second: body?.clear_rate_limit
          ? null
          : body?.rate_limit_per_second,
      });
    }
    return json({ detail: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("BackendsTab rate limit override", () => {
  beforeEach(() => {
    requests = [];
    mockBackendsFetchWithBackend();
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("clears the override when the edit field is emptied", async () => {
    render(wrap(<BackendsTab canWrite onError={() => undefined} />, true));

    fireEvent.click(await screen.findByRole("button", { name: /edit/i }));
    const rate = (await screen.findByLabelText("Rate limit (calls/s)")) as HTMLInputElement;
    expect(rate.value).toBe("2.5");

    fireEvent.change(rate, { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: /save/i }));

    await waitFor(() => {
      const patch = requests.find(
        (request) => request.method === "PATCH" && request.path === "/api/llm/backends/b1",
      );
      expect(patch?.body).toMatchObject({
        rate_limit_per_second: null,
        clear_rate_limit: true,
      });
    });
  });
});
