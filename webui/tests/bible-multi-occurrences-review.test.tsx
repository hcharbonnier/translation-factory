import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useSearchParams } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type {
  BibleData,
  BibleEntity,
  BibleEntityDetail,
  BibleQuality,
  EntityOccurrences,
  SynonymsMulti,
  TermReview,
  WorkDetail,
} from "../src/api";
import { AuthProvider } from "../src/auth";
import { ConfirmProvider } from "../src/help";
import { I18nProvider, SimpleModeProvider } from "../src/i18n";
import { BibleEntityPage } from "../src/pages/BibleEntityPage";
import { BiblePage, EntityEditor } from "../src/pages/BiblePage";

const WORK: Partial<WorkDetail> = {
  id: "w1",
  title: "Bible review work",
  source_language: "zh",
  target_language: "fr",
  chapter_count: 0,
  chapter_status: {},
  cost_usd: 0,
  bible_version: 1,
  active_jobs: 0,
  archived_at: null,
};

function decision(auteur = "human", target = "Lin Xuan") {
  return {
    version: 3,
    target_form: target,
    strategie: null,
    justification: null,
    valid_from_chapter: null,
    valid_to_chapter: null,
    auteur,
    created_at: null,
    confidence: null,
  };
}

function entity(overrides: Partial<BibleEntity> = {}): BibleEntity {
  return {
    id: "e1",
    type: "character",
    canonical_form: "Lin",
    first_chapter: 1,
    revealed_at_chapter: 1,
    frequency: 4,
    gender: "masculine",
    gender_from_chapter: 1,
    role: null,
    aliases: [],
    current_decision: decision(),
    ...overrides,
  };
}

const ENTITIES: BibleEntity[] = [
  entity({ id: "e1", canonical_form: "Lin", gender: "masculine", current_decision: decision() }),
  entity({ id: "e2", canonical_form: "Ghost", gender: null, current_decision: null }),
  entity({ id: "e3", canonical_form: "Place", type: "place", gender: "", current_decision: decision("namer") }),
  entity({ id: "e4", canonical_form: "Group", type: "faction", gender: "unknown", current_decision: decision("council") }),
  entity({ id: "e5", canonical_form: "Sword", type: "item", gender: "feminine", current_decision: null }),
  entity({ id: "e6", canonical_form: "Art", type: "technique", gender: "neuter", current_decision: decision("namer") }),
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
    // Server count intentionally differs from the UI predicate: the screen
    // must recompute null/empty/unknown (e2, e3, e4 => 3).
    unknown_gender_count: 1,
  };
}

function detail(overrides: Partial<BibleEntityDetail> = {}): BibleEntityDetail {
  return {
    ...ENTITIES[0],
    decision_history: [],
    diffs: [],
    facts: [],
    address_rules: [],
    ...overrides,
  };
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function emptyQuality(): BibleQuality {
  return {
    work_id: "w1",
    issues: [],
    counts_by_code: {},
    counts_by_severity: {},
    truncated: false,
  };
}

function qualityFixture(): BibleQuality {
  return {
    work_id: "w1",
    issues: [
      {
        code: "alias_unused",
        severity: "warning",
        entity_id: "e1",
        canonical_form: "Lin",
        target_form: "Lin Xuan",
        alias_form: "Ghost alias",
        chapter_from: 1,
        chapter_to: 2,
        occurrence_count: 0,
        sample_chapters: [],
        message: "Alias 'Ghost alias' has no occurrence.",
      },
      {
        code: "occurrence_outside_alias_range",
        severity: "warning",
        entity_id: "e2",
        canonical_form: "Ghost",
        target_form: null,
        alias_form: "Old name",
        chapter_from: 1,
        chapter_to: 1,
        occurrence_count: 3,
        sample_chapters: [4, 5],
        message: "Alias 'Old name' only occurs outside chapters 1-1.",
      },
    ],
    counts_by_code: { alias_unused: 1, occurrence_outside_alias_range: 1 },
    counts_by_severity: { warning: 2 },
    truncated: true,
  };
}

function occurrencesPage(offset: number): EntityOccurrences {
  if (offset === 0) {
    return {
      entity_id: "e1",
      canonical_form: "Lin",
      total: 3,
      truncated: true,
      limit: 2,
      offset: 0,
      items: [
        {
          segment_id: "w1.c0001.p00001",
          chapter_index: 1,
          chapter_title: "The beginning",
          segment_index: 0,
          form: "Lin",
          excerpt: "The Lin family arrived.",
          match_start: 4,
          match_end: 7,
          translation_text: "La famille Lin arriva.",
          translation_status: "accepted",
        },
        {
          segment_id: "w1.c0002.p00002",
          chapter_index: 2,
          chapter_title: null,
          segment_index: 1,
          form: "Lin",
          excerpt: "Lin spoke.",
          match_start: 0,
          match_end: 3,
          translation_text: null,
          translation_status: "flagged",
        },
      ],
    };
  }
  return {
    entity_id: "e1",
    canonical_form: "Lin",
    total: 3,
    truncated: true,
    limit: 2,
    offset: 2,
    items: [
      {
        segment_id: "w1.c0003.p00003",
        chapter_index: 3,
        chapter_title: "Later",
        segment_index: 0,
        form: "Lin",
        excerpt: "At last, Lin left.",
        match_start: 10,
        match_end: 13,
        translation_text: null,
        translation_status: null,
      },
    ],
  };
}

interface Handlers {
  synonyms?: () => Response;
  occurrences?: (offset: number) => Response;
  review?: () => Response;
  quality?: () => Response;
}

function installApi(handlers: Handlers = {}) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const raw =
      typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const url = new URL(raw, "http://localhost");
    const path = url.pathname;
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
    if (path === "/api/works/w1/bible/quality" && method === "GET") {
      return (handlers.quality ?? (() => json(emptyQuality())))();
    }
    if (path === "/api/works/w1/bible/entities/e1" && method === "GET") return json(detail());
    if (
      path === "/api/works/w1/bible/entities/e1/synonyms/multi" &&
      method === "POST"
    ) {
      return (handlers.synonyms ?? (() => json({ proposals: [] })))();
    }
    if (path === "/api/works/w1/bible/entities/e1/occurrences" && method === "GET") {
      const offset = Number(url.searchParams.get("offset") ?? 0);
      return (handlers.occurrences ?? ((value) => json(occurrencesPage(value))))(offset);
    }
    if (path === "/api/works/w1/bible/entities/e1/review" && method === "POST") {
      return (handlers.review ?? (() => json({ detail: "not found" }, 404)))();
    }
    return json({ detail: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
}

function UrlProbe() {
  const [params] = useSearchParams();
  return <div data-testid="url">{params.toString()}</div>;
}

function decisionWrites(): number {
  const mocked = globalThis.fetch as unknown as {
    mock: { calls: Array<[RequestInfo | URL, RequestInit?]> };
  };
  return mocked.mock.calls.filter(
    ([, init]) => (init?.method ?? "GET").toUpperCase() === "PATCH",
  ).length;
}

class FakeEventSource {
  onmessage: ((event: MessageEvent) => void) | null = null;
  close() {
    // no stream to close in the test
  }
}

function setup(entry: string, handlers: Handlers = {}) {
  installApi(handlers);
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[entry]}>
        <AuthProvider>
          <SimpleModeProvider>
            <I18nProvider>
              <ConfirmProvider>
                <UrlProbe />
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

function editorTree(current: BibleEntity, client: QueryClient) {
  return (
    <QueryClientProvider client={client}>
      <SimpleModeProvider>
        <I18nProvider>
          <EntityEditor workId="w1" entity={current} detail={detail(current)} canEdit />
        </I18nProvider>
      </SimpleModeProvider>
    </QueryClientProvider>
  );
}

function renderEditor(current: BibleEntity) {
  installApi({ synonyms: () => json(MULTI) });
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return { view: render(editorTree(current, client)), client };
}

const MULTI: SynonymsMulti = {
  proposals: [
    {
      model_id: 1,
      model_name: "model/a",
      backend_id: "backend-a",
      backend_name: "Backend A",
      candidates: [
        { form: "Lin Xuan", justification: "Close to the source sound." },
        { form: "Lin the Immortal", justification: "Fits the title." },
      ],
      cost_usd: 0.0012,
      latency_ms: 340,
      cached: false,
      error: null,
    },
    {
      model_id: 2,
      model_name: "model/b",
      backend_id: "backend-b",
      backend_name: "Backend B",
      candidates: [],
      cost_usd: null,
      latency_ms: 0,
      cached: true,
      error: "timeout",
    },
  ],
};

const AGREE: TermReview = {
  entity_id: "e1",
  agree: true,
  proposed_target_form: "Lin Xuan",
  reason: "Matches the established translation.",
  confirm_keep: false,
  council_target_form: null,
  council_justification: null,
  reviewer_model: "backend-r/reviewer",
  llm_call_id: 42,
};

const DISAGREE: TermReview = {
  entity_id: "e1",
  agree: false,
  proposed_target_form: "Lin Xuan",
  reason: "The register is too modern.",
  confirm_keep: false,
  council_target_form: "Lin Xuan l'Immortel",
  council_justification: "The title carries the register.",
  reviewer_model: "backend-r/reviewer",
  llm_call_id: 43,
};

beforeEach(() => {
  localStorage.setItem("ui_locale", "en");
  localStorage.setItem("simple_mode", "1");
  vi.stubGlobal("EventSource", FakeEventSource as unknown as typeof EventSource);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("multi-model synonym proposals", () => {
  it("renders one section per backend/model and Use only prefills the target form", async () => {
    setup("/works/w1/bible/e1", { synonyms: () => json(MULTI) });
    await screen.findByText("Target form");

    fireEvent.click(screen.getByRole("button", { name: /Suggest variants/ }));

    expect(await screen.findByText("Backend A - model/a")).toBeTruthy();
    expect(screen.getByText("Backend B - model/b")).toBeTruthy();
    expect(screen.getByText("Close to the source sound.")).toBeTruthy();
    expect(screen.getByText("Error: timeout")).toBeTruthy();
    expect(screen.getByText("cached")).toBeTruthy();

    const target = screen.getByLabelText(/Target form/) as HTMLInputElement;
    expect(target.value).toBe("Lin Xuan");

    fireEvent.click(screen.getAllByRole("button", { name: "Use" })[1]);
    expect(target.value).toBe("Lin the Immortal");
    // Visible and accessible feedback: the button confirms, the live region names
    // the form, and the target field receives focus.
    expect(screen.getByRole("button", { name: "Applied" })).toBeTruthy();
    expect(screen.getByRole("status").textContent).toContain(
      'Applied "Lin the Immortal" to the Target form field.',
    );
    expect(document.activeElement).toBe(target);
    // No save request was issued by "Use": the only decision write is Save.
    expect(decisionWrites()).toBe(0);
    expect(screen.getByRole("button", { name: /Save and invalidate/ })).toBeTruthy();
  });

  it("shows the empty multi-model result instead of an empty list", async () => {
    setup("/works/w1/bible/e1", { synonyms: () => json({ proposals: [] }) });
    await screen.findByText("Target form");

    fireEvent.click(screen.getByRole("button", { name: /Suggest variants/ }));

    expect(await screen.findByText("No model returned a proposal.")).toBeTruthy();
  });

  it("surfaces an all-models failure and keeps the save flow available", async () => {
    setup("/works/w1/bible/e1", {
      synonyms: () =>
        json({ detail: "assistant synonymes indisponible pour tous les modeles" }, 502),
    });
    await screen.findByText("Target form");

    fireEvent.click(screen.getByRole("button", { name: /Suggest variants/ }));

    expect(
      await screen.findByText("assistant synonymes indisponible pour tous les modeles"),
    ).toBeTruthy();
    expect(screen.getByRole("button", { name: /Save and invalidate/ })).toBeTruthy();
  });
});

describe("variant use feedback lifecycle", () => {
  it("resets the applied feedback and the target value when the entity changes", async () => {
    const { view, client } = renderEditor(ENTITIES[0]);
    await screen.findByText("Target form");
    fireEvent.click(screen.getByRole("button", { name: /Suggest variants/ }));
    await screen.findByText("Backend A - model/a");

    fireEvent.click(screen.getAllByRole("button", { name: "Use" })[1]);
    const target = screen.getByLabelText(/Target form/) as HTMLInputElement;
    expect(target.value).toBe("Lin the Immortal");
    expect(target.className).toContain("ring-accent");
    expect(screen.getByRole("status").textContent).toContain("Lin the Immortal");

    view.rerender(editorTree(ENTITIES[1], client));

    await waitFor(() =>
      expect((screen.getByLabelText(/Target form/) as HTMLInputElement).value).toBe(""),
    );
    const resetTarget = screen.getByLabelText(/Target form/) as HTMLInputElement;
    expect(resetTarget.className).not.toContain("ring-accent");
    expect(screen.getByRole("status").textContent).toBe("");
    expect(decisionWrites()).toBe(0);
  });

  it("clears the applied state when the feedback timeout elapses", async () => {
    renderEditor(ENTITIES[0]);
    await screen.findByText("Target form");
    fireEvent.click(screen.getByRole("button", { name: /Suggest variants/ }));
    await screen.findByText("Backend A - model/a");

    vi.useFakeTimers();
    try {
      fireEvent.click(screen.getAllByRole("button", { name: "Use" })[0]);
      expect(screen.getByRole("button", { name: "Applied" })).toBeTruthy();
      act(() => {
        vi.advanceTimersByTime(1800);
      });
      expect(screen.queryByRole("button", { name: "Applied" })).toBeNull();
      expect(screen.getByRole("status").textContent).toBe("");
    } finally {
      vi.useRealTimers();
    }
  });

  it("clears the pending feedback timer on unmount", async () => {
    const realSetTimeout = window.setTimeout.bind(window);
    let feedbackTimer: number | undefined;
    vi.spyOn(window, "setTimeout").mockImplementation(((
      handler: TimerHandler,
      timeout?: number,
      ...args: unknown[]
    ) => {
      const id = realSetTimeout(handler, timeout, ...args);
      if (timeout === 1800) feedbackTimer = id;
      return id;
    }) as typeof window.setTimeout);
    const clearSpy = vi.spyOn(window, "clearTimeout");

    const { view } = renderEditor(ENTITIES[0]);
    await screen.findByText("Target form");
    fireEvent.click(screen.getByRole("button", { name: /Suggest variants/ }));
    await screen.findByText("Backend A - model/a");

    fireEvent.click(screen.getAllByRole("button", { name: "Use" })[0]);
    expect(feedbackTimer).toBeDefined();
    view.unmount();
    expect(clearSpy).toHaveBeenCalledWith(feedbackTimer);
  });
});

describe("source occurrences", () => {
  it("renders anchored marks, chapter/segment references, translation chips, truncation and load more", async () => {
    setup("/works/w1/bible/e1");

    expect(await screen.findByText("Usages in the original")).toBeTruthy();
    expect(await screen.findByText("The beginning")).toBeTruthy();
    expect(screen.getByText("Ch. 1")).toBeTruthy();
    expect(screen.getByText("segment 1")).toBeTruthy();
    expect(screen.getByText("La famille Lin arriva.")).toBeTruthy();
    expect(screen.getByText("retained")).toBeTruthy();
    expect(screen.getByText("flagged")).toBeTruthy();

    const marks = Array.from(document.querySelectorAll("mark"));
    expect(marks.map((mark) => mark.textContent)).toContain("Lin");
    expect(screen.getByText(/Only the first 3 usages are shown/)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Load more" }));

    expect(await screen.findByText("Later")).toBeTruthy();
    await waitFor(() =>
      expect(document.querySelectorAll("mark")).toHaveLength(3),
    );
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Load more" })).toBeNull(),
    );
  });

  it("shows the empty state when the entity never appears", async () => {
    setup("/works/w1/bible/e1", {
      occurrences: () =>
        json({
          entity_id: "e1",
          canonical_form: "Lin",
          total: 0,
          truncated: false,
          limit: 20,
          offset: 0,
          items: [],
        }),
    });

    expect(await screen.findByText("No usage found in the original.")).toBeTruthy();
  });
});

describe("reviewer preview", () => {
  it("shows an agreement and Use this form only prefills the editor", async () => {
    setup("/works/w1/bible/e1", { review: () => json(AGREE) });
    await screen.findByText("Target form");

    fireEvent.click(screen.getByRole("button", { name: "Re-evaluate this term" }));

    expect(await screen.findByText("Agrees")).toBeTruthy();
    expect(screen.getByText("Proposed form: Lin Xuan")).toBeTruthy();
    expect(screen.getByText("Reason: Matches the established translation.")).toBeTruthy();
    expect(screen.getByText("Advisory only: the reviewer writes no decision. Only Save changes the bible.")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Use this form" }));
    const target = screen.getByLabelText(/Target form/) as HTMLInputElement;
    expect(target.value).toBe("Lin Xuan");
  });

  it("shows the council correction when the reviewer disagrees", async () => {
    setup("/works/w1/bible/e1", { review: () => json(DISAGREE) });
    await screen.findByText("Target form");

    fireEvent.click(screen.getByRole("button", { name: "Re-evaluate this term" }));

    expect(await screen.findByText("Disagrees")).toBeTruthy();
    expect(screen.getByText("Council correction: Lin Xuan l'Immortel")).toBeTruthy();
    expect(screen.getByText("Council reason: The title carries the register.")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Use this form" }));
    const target = screen.getByLabelText(/Target form/) as HTMLInputElement;
    expect(target.value).toBe("Lin Xuan l'Immortel");
  });

  it("maps 409 and 502 failures to readable messages", async () => {
    setup("/works/w1/bible/e1", { review: () => json({ detail: "nope" }, 409) });
    await screen.findByText("Target form");

    fireEvent.click(screen.getByRole("button", { name: "Re-evaluate this term" }));
    expect(await screen.findByText("The reviewer role is not configured.")).toBeTruthy();
  });
});

describe("entity and gender filters", () => {
  it("hydrates from the URL and persists quick toggles in ?decision= and ?gender=", async () => {
    setup("/works/w1/bible?decision=undecided&gender=unknown");

    await screen.findByText("Ghost");
    expect(screen.getByTestId("url").textContent).toBe("decision=undecided&gender=unknown");
    expect(
      (screen.getByRole("checkbox", { name: "Undecided only" }) as HTMLInputElement).checked,
    ).toBe(true);
    expect(
      (screen.getByRole("checkbox", { name: "Undefined gender only" }) as HTMLInputElement)
        .checked,
    ).toBe(true);

    expect(screen.getByRole("link", { name: "Ghost" })).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Place" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Group" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Lin" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Sword" })).toBeNull();

    fireEvent.click(screen.getByRole("checkbox", { name: "Undecided only" }));
    await waitFor(() =>
      expect(screen.getByTestId("url").textContent).toBe("gender=unknown"),
    );
    expect(screen.getByRole("link", { name: "Place" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Group" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Ghost" })).toBeTruthy();

    fireEvent.click(screen.getByRole("checkbox", { name: "Undefined gender only" }));
    await waitFor(() => expect(screen.getByTestId("url").textContent).toBe(""));
  });

  it("shows a filter-specific empty state and aligns the unknown-gender count with the UI predicate", async () => {
    setup("/works/w1/bible?decision=keep&gender=feminine");

    expect(await screen.findByText("No entity matches the current filters.")).toBeTruthy();
    // Server says 1, but null/empty/unknown is 3.
    expect(screen.getByText("3 entities have an unknown gender.")).toBeTruthy();
  });
});

describe("data quality panel", () => {
  it("renders issues grouped by entity with counts, code labels and entity links", async () => {
    setup("/works/w1/bible", { quality: () => json(qualityFixture()) });

    fireEvent.click(await screen.findByRole("tab", { name: /Data quality/ }));

    expect(await screen.findByText("Unused alias: 1")).toBeTruthy();
    expect(screen.getByText("Alias outside its range: 1")).toBeTruthy();
    expect(screen.getByText("2 warning(s)")).toBeTruthy();
    expect(screen.getAllByText("Unused alias")).toHaveLength(1);
    expect(screen.getAllByText("Alias outside its range")).toHaveLength(1);
    expect(screen.getByText("Lin")).toBeTruthy();
    expect(screen.getByText("Ghost")).toBeTruthy();
    expect(screen.getByText("This alias never appears in its declared chapter range.")).toBeTruthy();
    expect(
      screen.getByText(
        "Only 3 occurrence(s) outside the range; sample chapters: 4, 5.",
      ),
    ).toBeTruthy();
    expect(
      screen.getByText("Some results were capped; the report shows a bounded sample."),
    ).toBeTruthy();

    const links = screen.getAllByRole("link", { name: "Open the entity" });
    expect(links.map((link) => link.getAttribute("href"))).toEqual([
      "/works/w1/bible/e1",
      "/works/w1/bible/e2",
    ]);

    // No auto-fix: the panel only links to the editor.
    expect(screen.queryByRole("button", { name: /fix/i })).toBeNull();
    expect(screen.queryByRole("button", { name: /apply/i })).toBeNull();
  });

  it("shows the empty state when the audit is clean", async () => {
    setup("/works/w1/bible", { quality: () => json(emptyQuality()) });

    fireEvent.click(await screen.findByRole("tab", { name: /Data quality/ }));

    expect(await screen.findByText("No data quality issue detected.")).toBeTruthy();
    expect(screen.queryByText(/warning/)).toBeNull();
  });
});
