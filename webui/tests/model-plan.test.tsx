import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ConfirmProvider } from "../src/help";
import { I18nProvider, SimpleModeProvider } from "../src/i18n";
import { ModelPlanTab } from "../src/pages/ModelPlanTab";
import type { ModelPlan, ModelPlanRole, ModelPlanSlot } from "../src/api";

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

const BACKENDS = [
  {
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
  },
];

const COMPAT_INCOMPATIBLE = {
  status: "incompatible",
  profile: null,
  hard_bound: false,
  can_disable: false,
  reason: "unknown",
  bound_kind: "none",
  can_bound_reasoning: false,
};

const MODELS = [
  {
    id: 1,
    model_name: "qwen/qwen3",
    source: "manual",
    backend_id: "b1",
    known: true,
    supports_structured_output: true,
    reasoning_options: null,
    reasoning_compatibility: COMPAT_INCOMPATIBLE,
  },
  {
    id: 2,
    model_name: "deepseek/deepseek-chat",
    source: "manual",
    backend_id: "b1",
    known: true,
    supports_structured_output: true,
    reasoning_options: { type: "effort", values: ["low", "high"] },
    reasoning_compatibility: {
      status: "indicative",
      profile: "effort",
      hard_bound: false,
      can_disable: true,
      reason: "effort_indicative",
      bound_kind: "indicative",
      can_bound_reasoning: false,
    },
  },
  {
    id: 3,
    model_name: "google/gemini-3",
    source: "manual",
    backend_id: "b1",
    known: true,
    supports_structured_output: true,
    reasoning_options: { type: "budget_tokens", min: 128, max: 8192 },
    reasoning_compatibility: {
      status: "compatible",
      profile: "budget_tokens",
      hard_bound: true,
      can_disable: true,
      reason: "budget_tokens",
      bound_kind: "hard",
      can_bound_reasoning: true,
    },
  },
  {
    id: 4,
    model_name: "qwen/qwen3-toggle",
    source: "manual",
    backend_id: "b1",
    known: true,
    supports_structured_output: true,
    reasoning_options: { type: "toggle" },
    reasoning_compatibility: {
      status: "compatible",
      profile: "toggle",
      hard_bound: false,
      can_disable: true,
      reason: "toggle",
      bound_kind: "on_off",
      can_bound_reasoning: false,
    },
  },
];

const SELECTED_QWEN = {
  backend_id: "b1",
  model: "qwen/qwen3",
  thinking: null,
  family: "qwen",
  available: true,
  reasoning_options: null,
  reasoning_compatibility: COMPAT_INCOMPATIBLE,
  can_bound_reasoning: false,
};

const SLOT_DEFS: Array<[string, string, string[], string[], boolean, string | null]> = [
  [
    "main",
    "models.plan.slot.main",
    ["translation_quality", "structured_output", "long_context", "cost_volume"],
    [
      "translator",
      "extractor",
      "summarizer",
      "analyst",
      "chapter_rule_generator",
      "namer",
      "reviewer",
      "council",
    ],
    false,
    null,
  ],
  [
    "judge",
    "models.plan.slot.judge",
    ["independent_family_from_main", "reasoning_structured_output", "calibration"],
    ["judge"],
    false,
    null,
  ],
  [
    "second_chance",
    "models.plan.slot.second_chance",
    ["stronger_than_main", "distinct_model_or_family"],
    ["second_chance_translator"],
    true,
    "main",
  ],
];

function roleRow(role: string, slotId: string, model: string | null = null): ModelPlanRole {
  return {
    role,
    slot_id: slotId,
    overridden: false,
    backend_id: model ? "b1" : null,
    model,
    thinking: null,
    planned_backend_id: null,
    planned_model: null,
    planned_thinking: null,
    planned_slot_id: null,
    matches_plan: false,
  };
}

function basePlan(): ModelPlan {
  return {
    slots: SLOT_DEFS.map(([id, labelKey, qualities, roles, optional, fallback]) => ({
      id,
      label_key: labelKey,
      qualities,
      roles,
      optional,
      fallback_slot: fallback,
      selected: null,
    })) satisfies ModelPlanSlot[],
    overrides: {},
    roles: [
      roleRow("translator", "main", "legacy/base"),
      roleRow("extractor", "main", "qwen/qwen3"),
      roleRow("summarizer", "main", "qwen/qwen3"),
      roleRow("analyst", "main", "qwen/qwen3"),
      roleRow("chapter_rule_generator", "main", "qwen/qwen3"),
      roleRow("namer", "main"),
      roleRow("reviewer", "main", "google/gemini-3"),
      roleRow("council", "main"),
      roleRow("judge", "judge", "google/gemini-3"),
      roleRow("second_chance_translator", "second_chance"),
    ],
    warnings: [],
    second_chance_guidance:
      "No reliable strength metric exists: prefer a strictly stronger model from another family.",
  };
}

function savedPlan(): ModelPlan {
  const plan = basePlan();
  plan.slots = plan.slots.map((slot) =>
    slot.id === "main" ? { ...slot, selected: SELECTED_QWEN } : slot,
  );
  plan.roles = plan.roles.map((role) =>
    role.role === "translator"
      ? {
          ...role,
          planned_backend_id: "b1",
          planned_model: "qwen/qwen3",
          planned_slot_id: "main",
        }
      : role,
  );
  return plan;
}

interface ApiState {
  plan: ModelPlan;
  saveResponse: ModelPlan;
  applyResponse: {
    applied_roles: string[];
    skipped_roles: string[];
    impacts: unknown[];
    warnings: unknown[];
  };
  backends?: unknown[];
  models?: unknown[];
  saveError?: string;
  /** Roles dont l'endpoint d'impact renvoie 400 (conflit de projection). */
  impactErrorRoles?: string[];
  /** Reponse de l'apercu live (sinon le plan persiste) ; peut dependre du corps. */
  previewResponse?:
    | ModelPlan
    | ((body: Record<string, unknown>) => ModelPlan);
  /** Latence simulee de l'apercu, par modele du slot traducteur. */
  previewDelayByModel?: Record<string, number>;
}

interface RecordedCall {
  method: string;
  path: string;
  body: Record<string, unknown> | null;
}

function mockApi(state: ApiState) {
  const calls: RecordedCall[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = pathOf(input);
    const method = (init?.method ?? "GET").toUpperCase();
    const body =
      typeof init?.body === "string" ? (JSON.parse(init.body) as Record<string, unknown>) : null;
    calls.push({ method, path, body });
    if (path === "/api/locales") return json({ locales: [] });
    if (path === "/api/llm/backends" && method === "GET") {
      return json(state.backends ?? BACKENDS);
    }
    if (path === "/api/llm/catalog" && method === "GET") {
      return json({ models: state.models ?? MODELS });
    }
    if (path === "/api/llm/model-plan" && method === "GET") return json(state.plan);
    if (path === "/api/llm/model-plan/preview" && method === "POST") {
      const preview =
        typeof state.previewResponse === "function"
          ? state.previewResponse(body ?? {})
          : state.previewResponse ?? state.plan;
      const slots = (body?.slots ?? {}) as Record<string, { model?: string } | null>;
      const delay = slots.main?.model
        ? state.previewDelayByModel?.[slots.main.model] ?? 0
        : 0;
      if (delay > 0) await new Promise((resolve) => setTimeout(resolve, delay));
      return json(preview);
    }
    if (path === "/api/llm/model-plan" && method === "PUT") {
      if (state.saveError) return json({ detail: state.saveError }, 400);
      state.plan = state.saveResponse;
      return json(state.plan);
    }
    if (path === "/api/llm/model-plan/apply" && method === "POST") {
      return json(state.applyResponse);
    }
    if (path.startsWith("/api/llm/roles/") && path.includes("/impact")) {
      const match = path.match(/^\/api\/llm\/roles\/([^/?]+)\/impact/);
      const role = match ? decodeURIComponent(match[1]) : "";
      if ((state.impactErrorRoles ?? []).includes(role)) {
        return json(
          { detail: "profil `toggle` : seul `thinking` (on/off) est publié" },
          400,
        );
      }
      const changed = role === "translator";
      return json({
        role,
        current_spec: "old",
        new_spec: "new",
        changed,
        segments: changed ? 120 : 0,
        chapters: changed ? 5 : 0,
        global_impact: changed,
        message: changed ? "translator changes the whole corpus" : "no change",
      });
    }
    return json({ detail: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return { calls, fetchMock };
}

function setup(
  onError: (message: string | null) => void = () => {},
  onOpenRoles: () => void = () => {},
) {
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
            <ModelPlanTab canWrite onError={onError} onOpenRoles={onOpenRoles} />
          </ConfirmProvider>
        </I18nProvider>
      </SimpleModeProvider>
    </QueryClientProvider>
  );
  return render(tree);
}

function selects(): HTMLSelectElement[] {
  return screen
    .getAllByRole("combobox")
    .filter((element) => / - Model$/i.test(element.getAttribute("aria-label") ?? "")) as HTMLSelectElement[];
}

function thinkingSelects(): HTMLSelectElement[] {
  return screen
    .getAllByRole("combobox")
    .filter((element) => / - Thinking$/i.test(element.getAttribute("aria-label") ?? "")) as HTMLSelectElement[];
}

function saveButton(): HTMLButtonElement {
  return screen.getByRole("button", { name: /^save$/i }) as HTMLButtonElement;
}

function applyButton(): HTMLButtonElement {
  return screen.getByRole("button", { name: /apply (the )?plan/i }) as HTMLButtonElement;
}

function defaultState(overrides: Partial<ApiState> = {}): ApiState {
  return {
    plan: basePlan(),
    saveResponse: savedPlan(),
    applyResponse: {
      applied_roles: ["translator"],
      skipped_roles: [],
      impacts: [
        {
          role: "translator",
          current_spec: "old",
          new_spec: "new",
          changed: true,
          segments: 120,
          chapters: 5,
          global_impact: true,
          message: "translator changes the whole corpus",
        },
      ],
      warnings: [],
    },
    ...overrides,
  };
}

beforeEach(() => {
  vi.stubGlobal("fetch", vi.fn());
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("Model plan tab", () => {
  it("renders the two slots plus the optional second chance, starting empty", async () => {
    mockApi(defaultState());
    setup();

    expect(await screen.findByText("Main")).toBeTruthy();
    expect(screen.getByText("Judge")).toBeTruthy();
    expect(screen.getByText("Second chance")).toBeTruthy();

    expect(screen.getByText("Translation quality")).toBeTruthy();
    expect(screen.getByText("Long context")).toBeTruthy();
    expect(screen.getByText(/Serves roles: translator, extractor/)).toBeTruthy();
    expect(screen.getByText(/falls back to the main slot/i)).toBeTruthy();

    // No auto-selection from the current roles: every picker is empty.
    const pickers = selects();
    expect(pickers).toHaveLength(3);
    for (const picker of pickers) expect(picker.value).toBe("");
    // Thinking cannot be chosen before a model: every tri-state is disabled
    // and defaults to Inherit.
    const thinking = thinkingSelects();
    expect(thinking).toHaveLength(3);
    for (const picker of thinking) {
      expect(picker.value).toBe("inherit");
      expect(picker.disabled).toBe(true);
    }
    expect(saveButton().disabled).toBe(true);
    expect(applyButton().disabled).toBe(true);
  });

  it("records a voluntary selection and separates save from apply", async () => {
    const { calls } = mockApi(defaultState());
    setup();

    await screen.findByText("Main");
    fireEvent.change(selects()[0], { target: { value: "b1:qwen/qwen3" } });

    expect(selects()[0].value).toBe("b1:qwen/qwen3");
    expect(thinkingSelects()[0].disabled).toBe(false);
    expect(thinkingSelects()[0].value).toBe("inherit");
    expect(saveButton().disabled).toBe(false);
    expect(applyButton().disabled).toBe(true);
    expect(screen.getByText(/unsaved changes/i)).toBeTruthy();

    fireEvent.click(saveButton());

    await waitFor(() => {
      const put = calls.find(
        (call) => call.method === "PUT" && call.path === "/api/llm/model-plan",
      );
      expect(put).toBeTruthy();
      expect(put?.body?.slots).toMatchObject({
        main: { backend_id: "b1", model: "qwen/qwen3" },
        judge: null,
        second_chance: null,
      });
      expect(put?.body?.overrides).toEqual({});
    });

    // Saving is inert: no role write and no apply call.
    expect(calls.some((call) => call.method === "POST" && call.path.includes("/apply"))).toBe(
      false,
    );
    expect(
      calls.some((call) => call.method === "PUT" && call.path.startsWith("/api/llm/roles/")),
    ).toBe(false);

    await screen.findByText(/plan saved\. no role was written/i);
    expect(applyButton().disabled).toBe(false);
  });

  it("shows the on/off-only badge and warning on selection, before save", async () => {
    const preview = basePlan();
    preview.warnings = [
      {
        code: "reasoning_toggle_unbounded",
        severity: "warning",
        slot_id: "main",
        role: null,
        message: "backend toggle preview",
        guidance: "backend guidance",
      },
    ];
    const { calls } = mockApi(defaultState({ previewResponse: preview }));
    setup();

    await screen.findByText("Main");
    fireEvent.change(selects()[0], { target: { value: "b1:qwen/qwen3-toggle" } });

    // Badge + avertissement derives localement : visibles sans Enregistrer.
    expect(screen.getByText("on/off only")).toBeTruthy();
    expect(
      screen.getByText("on/off only: thinking ON is unbounded"),
    ).toBeTruthy();
    expect(screen.getByText(/qwen\/qwen3-toggle is on\/off only/i)).toBeTruthy();
    expect(
      screen.queryByText("hard bound"),
    ).toBeNull();

    // L'apercu backend est appele (source de verite), mais aucun PUT.
    await waitFor(
      () =>
        expect(
          calls.some(
            (call) => call.method === "POST" && call.path === "/api/llm/model-plan/preview",
          ),
        ).toBe(true),
      { timeout: 2000 },
    );
    expect(
      calls.some((call) => call.method === "PUT" && call.path === "/api/llm/model-plan"),
    ).toBe(false);
    const previewCall = calls.find(
      (call) => call.method === "POST" && call.path === "/api/llm/model-plan/preview",
    );
    expect(previewCall?.body?.slots).toMatchObject({
      main: { backend_id: "b1", model: "qwen/qwen3-toggle" },
    });

    // Le toggle est fusionne avec l'avertissement backend (meme code + slot) :
    // un seul avertissement, sans doublon local/backend.
    expect(await screen.findByText("backend toggle preview")).toBeTruthy();
    expect(
      screen.getAllByText("on/off only: thinking ON is unbounded"),
    ).toHaveLength(1);

    // Un modele budget affiche « hard bound » : le vocabulaire distingue les
    // trois natures de borne, jamais un toggle « borne ».
    fireEvent.change(selects()[0], { target: { value: "b1:google/gemini-3" } });
    expect(screen.getByText("hard bound")).toBeTruthy();
    expect(screen.queryByText("on/off only")).toBeNull();
  });

  it("previews projected role conflicts live without saving", async () => {
    const preview = basePlan();
    preview.warnings = [
      {
        code: "reasoning_incompatible",
        severity: "error",
        slot_id: "main",
        role: "reviewer",
        message: "role reviewer: model toggle refuses stored effort",
        guidance: null,
      },
    ];
    const { calls } = mockApi(defaultState({ previewResponse: preview }));
    setup();

    await screen.findByText("Main");
    fireEvent.change(selects()[0], { target: { value: "b1:qwen/qwen3-toggle" } });

    // Conflit projete : affiche et bloquant, avant tout Enregistrer.
    expect(
      (
        await screen.findAllByText("Reasoning incompatible with this role", undefined, {
          timeout: 2000,
        })
      ).length,
    ).toBeGreaterThan(0);
    expect(screen.getAllByText(/reviewer/).length).toBeGreaterThan(0);
    expect(screen.getByText("Errors blocking apply")).toBeTruthy();
    expect(
      calls.some((call) => call.method === "PUT" && call.path === "/api/llm/model-plan"),
    ).toBe(false);
  });

  it("debounces previews and ignores a stale response", async () => {
    const previewFor = (body: Record<string, unknown>): ModelPlan => {
      const slots = (body.slots ?? {}) as Record<string, { model?: string } | null>;
      const model = slots.main?.model;
      const plan = basePlan();
      plan.warnings =
        model === "qwen/qwen3-toggle"
          ? [
              {
                code: "reasoning_toggle_unbounded",
                severity: "warning",
                slot_id: "main",
                role: null,
                message: "stale toggle preview",
                guidance: null,
              },
            ]
          : [
              {
                code: "selection_unavailable",
                severity: "error",
                slot_id: "main",
                role: null,
                message: "fresh gemini preview",
                guidance: null,
              },
            ];
      return plan;
    };
    const { calls } = mockApi(
      defaultState({
        previewResponse: previewFor,
        previewDelayByModel: {
          "qwen/qwen3-toggle": 500,
          "google/gemini-3": 0,
        },
      }),
    );
    setup();

    await screen.findByText("Main");
    fireEvent.change(selects()[0], { target: { value: "b1:qwen/qwen3-toggle" } });

    // Attendre que le premier apercu soit parti (debounce 400 ms), puis
    // changer encore : sa reponse tardive ne doit pas ecraser la nouvelle.
    await waitFor(
      () =>
        expect(
          calls.some(
            (call) => call.method === "POST" && call.path === "/api/llm/model-plan/preview",
          ),
        ).toBe(true),
      { timeout: 2000 },
    );
    fireEvent.change(selects()[0], { target: { value: "b1:google/gemini-3" } });

    expect(
      (
        await screen.findAllByText("Selected model unavailable", undefined, {
          timeout: 3000,
        })
      ).length,
    ).toBeGreaterThan(0);
    // Laisser la reponse obsolete (toggle, ~900 ms) arriver *apres* la nouvelle :
    // elle ne doit ni ecraser la vue fraiche ni reafficher son avertissement.
    await new Promise((resolve) => setTimeout(resolve, 800));
    expect(
      screen.queryByText("on/off only: thinking ON is unbounded"),
    ).toBeNull();
    expect(screen.queryByText("stale toggle preview")).toBeNull();
    expect(
      screen.getAllByText("Selected model unavailable").length,
    ).toBeGreaterThan(0);
    // Debounce : un apercu par selection stabilisee, pas un par frappe.
    const previews = calls.filter(
      (call) => call.method === "POST" && call.path === "/api/llm/model-plan/preview",
    );
    expect(previews).toHaveLength(2);
    expect(previews[previews.length - 1]?.body?.slots).toMatchObject({
      main: { backend_id: "b1", model: "google/gemini-3" },
    });
  });

  it("shows warning severity, guidance and second-chance guidance", async () => {
    const plan = basePlan();
    plan.slots = plan.slots.map((slot) =>
      slot.id === "judge"
        ? {
            ...slot,
            selected: {
              ...SELECTED_QWEN,
              model: "deepseek/deepseek-chat",
              family: "deepseek",
              available: false,
            },
          }
        : slot,
    );
    plan.warnings = [
      {
        code: "reasoning_toggle_unbounded",
        severity: "warning",
        slot_id: "main",
        role: null,
        message: "slot main: model qwen/qwen3 uses a toggle reasoning profile.",
        guidance: "Toggle models expose on/off only.",
      },
      {
        code: "selection_unavailable",
        severity: "error",
        slot_id: "judge",
        role: null,
        message: "slot judge: model deepseek/deepseek-chat is no longer registered.",
        guidance: null,
      },
      {
        code: "reasoning_incompatible",
        severity: "error",
        slot_id: "main",
        role: "extractor",
        message: "role extractor: model qwen/qwen3 forces reasoning.",
        guidance: null,
      },
      {
        code: "judge_family_matches_main",
        severity: "warning",
        slot_id: "judge",
        role: null,
        message: "slot judge: model google/gemini-3 is close to the translator family.",
        guidance: "Prefer a model from another family.",
      },
    ];
    mockApi(defaultState({ plan }));
    setup();

    expect(await screen.findByText("on/off only: thinking ON is unbounded")).toBeTruthy();
    expect(screen.getByText(/toggle models expose on\/off only/i)).toBeTruthy();
    // Error-severity warnings are shown both on their slot and next to the
    // Apply button (role + conflict), so there are several matches.
    expect(screen.getAllByText("Selected model unavailable").length).toBeGreaterThan(0);
    expect(
      screen.getAllByText("Reasoning incompatible with this role").length,
    ).toBeGreaterThan(0);
    expect(screen.getByText("Judge family close to the main model")).toBeTruthy();
    // The blocking errors are repeated inline next to the Apply button.
    expect(screen.getByText("Errors blocking apply")).toBeTruthy();
    expect(screen.getAllByText("Warning").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Error").length).toBeGreaterThan(0);
    expect(
      screen.getByText(/no reliable strength metric exists/i),
    ).toBeTruthy();
    // Error-severity warnings block Apply; soft warnings do not.
    expect(applyButton().disabled).toBe(true);
    expect(
      screen.getByText(/apply is blocked while the plan has errors/i),
    ).toBeTruthy();
  });

  it("shows the main independence warning without blocking apply", async () => {
    const plan = savedPlan();
    plan.warnings = [
      {
        code: "main_shared_naming_review_independence",
        severity: "warning",
        slot_id: "main",
        role: null,
        message:
          "the main slot drives namer, reviewer, council with the same model; independence is reduced.",
        guidance:
          "This is the balanced trade-off. Override a role to keep an independent model.",
      },
    ];
    mockApi(defaultState({ plan }));
    setup();

    await screen.findByText("Main");
    expect(screen.getByText("Naming and review share the main model")).toBeTruthy();
    expect(screen.getByText(/drives namer, reviewer, council/i)).toBeTruthy();
    expect(
      screen.getByText(/this is the balanced trade-off/i),
    ).toBeTruthy();
    // Advisory only: Apply stays enabled.
    expect(applyButton().disabled).toBe(false);
  });

  it("requires confirmation before applying a plan that invalidates cached work", async () => {
    const { calls } = mockApi(defaultState());
    setup();

    await screen.findByText("Main");
    fireEvent.change(selects()[0], { target: { value: "b1:qwen/qwen3" } });
    fireEvent.click(saveButton());
    await screen.findByText(/plan saved\. no role was written/i);

    fireEvent.click(applyButton());

    expect(await screen.findByText("Apply the model plan?")).toBeTruthy();
    expect(
      screen.getByText(
        "translator: 120 segment(s) over 5 chapter(s) will be invalidated.",
      ),
    ).toBeTruthy();
    expect(
      screen.getByText("The translator changes: the whole translated corpus is invalidated."),
    ).toBeTruthy();

    // Cancelling leaves the roles untouched.
    fireEvent.click(screen.getByRole("button", { name: /^cancel$/i }));
    await waitFor(() =>
      expect(
        calls.some((call) => call.method === "POST" && call.path === "/api/llm/model-plan/apply"),
      ).toBe(false),
    );

    fireEvent.click(applyButton());
    await screen.findByText("Apply the model plan?");
    fireEvent.click(screen.getByRole("button", { name: /apply and invalidate/i }));

    await waitFor(() =>
      expect(
        calls.filter(
          (call) => call.method === "POST" && call.path === "/api/llm/model-plan/apply",
        ),
      ).toHaveLength(1),
    );
    expect(await screen.findByText("Applied roles:")).toBeTruthy();
    expect(screen.getByText(/skipped roles \(overridden\):/i)).toBeTruthy();
    expect(
      calls.some((call) => call.method === "PUT" && call.path.startsWith("/api/llm/roles/")),
    ).toBe(false);
  });

  it("names the role when an apply pre-flight impact check fails", async () => {
    const onError = vi.fn();
    const plan = savedPlan();
    const { calls } = mockApi(
      defaultState({ plan, impactErrorRoles: ["translator"] }),
    );
    setup(onError);

    await screen.findByText("Main");
    fireEvent.click(applyButton());

    // Inline near the Apply button: role name + conflict, not only the banner.
    expect(await screen.findByText("Apply pre-flight failed")).toBeTruthy();
    expect(screen.getByText(/translator: .*toggle/i)).toBeTruthy();
    await waitFor(() =>
      expect(onError).toHaveBeenCalledWith(expect.stringContaining("translator:")),
    );
    // A failed pre-flight never sends the apply request.
    expect(
      calls.some(
        (call) => call.method === "POST" && call.path === "/api/llm/model-plan/apply",
      ),
    ).toBe(false);
  });

  it("marks overrides and persists them without applying roles", async () => {
    const plan = savedPlan();
    const { calls } = mockApi(defaultState({ plan }));
    const onOpenRoles = vi.fn();
    setup(() => {}, onOpenRoles);

    await screen.findByText("Main");
    fireEvent.click(screen.getByRole("button", { name: /advanced settings/i }));
    const checkbox = screen.getByRole("checkbox", { name: "translator" }) as HTMLInputElement;
    fireEvent.click(checkbox);

    expect(checkbox.checked).toBe(true);
    expect(screen.getAllByText("Overridden (skipped)").length).toBeGreaterThan(0);
    expect(saveButton().disabled).toBe(false);

    fireEvent.click(screen.getByRole("button", { name: /open the per-role editor/i }));
    expect(onOpenRoles).toHaveBeenCalledTimes(1);

    fireEvent.click(saveButton());
    await waitFor(() => {
      const put = calls.find(
        (call) => call.method === "PUT" && call.path === "/api/llm/model-plan",
      );
      expect(put?.body?.overrides).toEqual({ translator: true });
    });
    expect(
      calls.some((call) => call.method === "PUT" && call.path.startsWith("/api/llm/roles/")),
    ).toBe(false);
  });

  it("shows an unavailable current model but never lets it be re-selected", async () => {
    const plan = basePlan();
    plan.slots = plan.slots.map((slot) =>
      slot.id === "judge"
        ? {
            ...slot,
            selected: {
              ...SELECTED_QWEN,
              model: "gone/model",
              family: "gone",
              available: false,
            },
          }
        : slot,
    );
    plan.warnings = [
      {
        code: "selection_unavailable",
        severity: "error",
        slot_id: "judge",
        role: null,
        message: "slot judge: model gone/model is no longer registered.",
        guidance: null,
      },
    ];
    const disabledBackend = {
      ...BACKENDS[0],
      id: "b2",
      name: "Disabled backend",
      enabled: false,
    };
    const disabledModel = {
      ...MODELS[0],
      id: 4,
      model_name: "qwen/hidden",
      backend_id: "b2",
    };
    mockApi(
      defaultState({
        plan,
        backends: [...BACKENDS, disabledBackend],
        models: [...MODELS, disabledModel],
      }),
    );
    setup();

    const judge = (await screen.findByRole("combobox", {
      name: /judge - model/i,
    })) as HTMLSelectElement;
    const stale = within(judge).getByRole("option", {
      name: /gone\/model \(unavailable\)/i,
    }) as HTMLOptionElement;
    expect(stale.disabled).toBe(true);
    // Models on a disabled backend are not offered at all.
    expect(
      within(judge).queryByRole("option", { name: /disabled backend - qwen\/hidden/i }),
    ).toBeNull();
    // A selection_unavailable error blocks apply.
    expect(applyButton().disabled).toBe(true);
  });

  it("skips overridden roles when applying and reports them", async () => {
    const plan = savedPlan();
    plan.slots = plan.slots.map((slot) =>
      slot.id === "main" ? { ...slot, selected: SELECTED_QWEN } : slot,
    );
    plan.roles = plan.roles.map((role) =>
      role.role === "translator"
        ? {
            ...role,
            overridden: true,
            planned_backend_id: "b1",
            planned_model: "qwen/qwen3",
            planned_slot_id: "main",
          }
        : role,
    );
    plan.overrides = { translator: true };
    const { calls } = mockApi(
      defaultState({
        plan,
        applyResponse: {
          applied_roles: [],
          skipped_roles: ["translator"],
          impacts: [],
          warnings: [],
        },
      }),
    );
    setup();

    await screen.findByText("Main");
    expect(screen.getAllByText("Overridden (skipped)").length).toBeGreaterThan(0);
    fireEvent.click(applyButton());

    await screen.findByText("Applied roles:");
    const skippedLabel = screen.getByText("Skipped roles (overridden):");
    expect(skippedLabel.parentElement?.textContent).toContain("translator");
    // Overridden roles are neither previewed nor planned for writing.
    expect(
      calls.some(
        (call) => call.method === "GET" && call.path.includes("/impact"),
      ),
    ).toBe(false);
  });

  it("applies without confirmation when no role spec changes", async () => {
    const plan = savedPlan();
    plan.slots = plan.slots.map((slot) =>
      slot.id === "main" ? { ...slot, selected: SELECTED_QWEN } : slot,
    );
    // Current assignment already equals the plan: no cached work is invalidated.
    plan.roles = plan.roles.map((role) =>
      role.role === "translator"
        ? { ...role, backend_id: "b1", model: "qwen/qwen3", matches_plan: true }
        : role,
    );
    const { calls } = mockApi(
      defaultState({
        plan,
        applyResponse: {
          applied_roles: ["translator"],
          skipped_roles: [],
          impacts: [
            {
              role: "translator",
              current_spec: "same",
              new_spec: "same",
              changed: false,
              segments: 0,
              chapters: 0,
              global_impact: false,
              message: "no change",
            },
          ],
          warnings: [],
        },
      }),
    );
    setup();

    await screen.findByText("Main");
    fireEvent.click(applyButton());

    await screen.findByText("Applied roles:");
    expect(screen.queryByText("Apply the model plan?")).toBeNull();
    expect(
      calls.some((call) => call.method === "GET" && call.path.includes("/impact")),
    ).toBe(false);
  });

  it("surfaces backend validation errors from save", async () => {
    const onError = vi.fn();
    mockApi(
      defaultState({
        saveError: "modele non ajoute a l'instance : qwen/qwen3 - ajoutez-le d'abord",
      }),
    );
    setup(onError);

    await screen.findByText("Main");
    fireEvent.change(selects()[0], { target: { value: "b1:qwen/qwen3" } });
    fireEvent.click(saveButton());

    await waitFor(() =>
      expect(onError).toHaveBeenCalledWith(
        expect.stringContaining("modele non ajoute a l'instance"),
      ),
    );
  });

  it("reflects the persisted tri-state, treating a missing thinking as Inherit", async () => {
    const plan = basePlan();
    plan.slots = plan.slots.map((slot) => {
      if (slot.id === "main") {
        return { ...slot, selected: { ...SELECTED_QWEN, thinking: false } };
      }
      if (slot.id === "judge") {
        return {
          ...slot,
          selected: {
            ...SELECTED_QWEN,
            model: "deepseek/deepseek-chat",
            family: "deepseek",
            thinking: true,
          },
        };
      }
      if (slot.id === "second_chance") {
        // v1 plan (or a backend that omits the field): no forced thinking.
        return { ...slot, selected: { ...SELECTED_QWEN, thinking: null } };
      }
      return slot;
    });
    mockApi(defaultState({ plan }));
    setup();

    await screen.findByText("Main");
    expect(thinkingSelects()[0].value).toBe("off");
    expect(thinkingSelects()[1].value).toBe("on");
    expect(thinkingSelects()[2].value).toBe("inherit");
    expect(thinkingSelects()[0].disabled).toBe(false);
    expect(screen.getByText("Thinking: Off")).toBeTruthy();
    expect(screen.getByText("Thinking: On")).toBeTruthy();
    expect(screen.getByText("Thinking: Inherit")).toBeTruthy();
  });

  it("carries tri-state thinking through preview and save", async () => {
    const previewFor = (body: Record<string, unknown>): ModelPlan => {
      const slots = (body.slots ?? {}) as Record<
        string,
        { model?: string; thinking?: boolean | null } | null
      >;
      const plan = basePlan();
      const thinking = slots.main?.thinking;
      if (slots.main?.model && thinking !== null && thinking !== undefined) {
        plan.warnings = [
          {
            code: "judge_family_matches_main",
            severity: "warning",
            slot_id: "main",
            role: null,
            message: thinking ? "preview thinking on" : "preview thinking off",
            guidance: null,
          },
        ];
      }
      return plan;
    };
    const { calls } = mockApi(defaultState({ previewResponse: previewFor }));
    setup();

    await screen.findByText("Main");
    fireEvent.change(selects()[0], { target: { value: "b1:deepseek/deepseek-chat" } });
    // Inherit is the default: no thinking is forced.
    expect(thinkingSelects()[0].value).toBe("inherit");

    fireEvent.change(thinkingSelects()[0], { target: { value: "on" } });
    expect(
      await screen.findByText("preview thinking on", undefined, { timeout: 2000 }),
    ).toBeTruthy();
    expect(screen.getByText("Thinking: On")).toBeTruthy();
    expect(
      calls.some(
        (call) =>
          call.method === "POST" &&
          call.path === "/api/llm/model-plan/preview" &&
          ((call.body?.slots as Record<string, { thinking?: boolean | null }>)?.main
            ?.thinking ?? null) === true,
      ),
    ).toBe(true);

    // A thinking-only change (same model) is projected live.
    fireEvent.change(thinkingSelects()[0], { target: { value: "off" } });
    expect(
      await screen.findByText("preview thinking off", undefined, { timeout: 2000 }),
    ).toBeTruthy();
    expect(screen.getByText("Thinking: Off")).toBeTruthy();
    expect(screen.getByText(/thinking off is a hard bound/i)).toBeTruthy();
    // A thinking-only change is unsaved: apply stays disabled and nothing is
    // written to the persisted plan until Save.
    expect(applyButton().disabled).toBe(true);
    expect(
      calls.some((call) => call.method === "POST" && call.path.endsWith("/apply")),
    ).toBe(false);

    fireEvent.click(saveButton());
    await waitFor(() => {
      const put = calls.find(
        (call) => call.method === "PUT" && call.path === "/api/llm/model-plan",
      );
      expect(put?.body?.slots).toMatchObject({
        main: {
          backend_id: "b1",
          model: "deepseek/deepseek-chat",
          thinking: false,
        },
      });
    });
  });

  it("treats thinking off as a hard bound on a toggle model", async () => {
    const preview = basePlan();
    // The backend emits the toggle warning from the profile alone; the UI must
    // hide it once thinking is forced off (a hard bound).
    preview.warnings = [
      {
        code: "reasoning_toggle_unbounded",
        severity: "warning",
        slot_id: "main",
        role: null,
        message: "backend toggle preview",
        guidance: "backend guidance",
      },
    ];
    mockApi(defaultState({ previewResponse: preview }));
    setup();

    await screen.findByText("Main");
    fireEvent.change(selects()[0], { target: { value: "b1:qwen/qwen3-toggle" } });
    expect(
      await screen.findByText("on/off only: thinking ON is unbounded"),
    ).toBeTruthy();
    expect(await screen.findByText("backend toggle preview")).toBeTruthy();

    // Forced ON on an on/off profile keeps the unbounded warning.
    fireEvent.change(thinkingSelects()[0], { target: { value: "on" } });
    expect(screen.getByText("Thinking: On")).toBeTruthy();
    expect(screen.getByText("on/off only: thinking ON is unbounded")).toBeTruthy();

    fireEvent.change(thinkingSelects()[0], { target: { value: "off" } });
    await waitFor(() =>
      expect(screen.queryByText("on/off only: thinking ON is unbounded")).toBeNull(),
    );
    await waitFor(() => expect(screen.queryByText("backend toggle preview")).toBeNull());
    expect(screen.getByText(/thinking off is a hard bound/i)).toBeTruthy();
  });
});
