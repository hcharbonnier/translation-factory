/** W4 : proposition IA d'un segment en mode edition, sans persistance. */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ChapterInfo, LlmCatalog, SegmentInfo } from "../src/api";
import { AuthProvider } from "../src/auth";
import { ConfirmProvider } from "../src/help";
import { I18nProvider, SimpleModeProvider } from "../src/i18n";
import { ReviewPage } from "../src/pages/ReviewPage";

const WORK = {
  id: "w1",
  title: "Test work",
  source_language: "zh",
  target_language: "fr",
  chapter_count: 1,
  chapter_status: { translated: 1 },
  cost_usd: 0,
  bible_version: 1,
  active_jobs: 0,
  archived_at: null,
};

const CHAPTER: ChapterInfo = {
  id: "w1.c0001",
  index: 1,
  title: "Chapitre 1",
  char_count: 6,
  segment_count: 1,
  status: "translated",
};

const SEGMENT: SegmentInfo = {
  id: "w1.c0001.p00001",
  index: 0,
  type: "narration",
  source_text: "林黛玉醒来。",
  char_count: 6,
  translation: {
    id: 10,
    attempt: 1,
    texte: "traduction 0",
    model: "b1:m/current",
    status: "accepted",
    context_hash: "hash-1",
    prompt_version: "v3",
    bible_version: 1,
    created_at: "2026-01-01T00:00:00Z",
    prompt_outdated: false,
  },
  history: [],
  qa: [],
  original_qa: [],
};

const CATALOG: LlmCatalog = {
  models: [
    {
      id: 2,
      model_name: "m/current",
      source: "manual",
      backend_id: "b1",
      known: true,
      supports_structured_output: true,
      reasoning_options: { type: "effort", values: ["low", "mid", "high"] },
    },
    {
      id: 7,
      model_name: "m/other",
      source: "manual",
      backend_id: "b1",
      known: true,
      supports_structured_output: true,
      reasoning_options: null,
    },
  ],
};

interface RecordedCall {
  path: string;
  method: string;
  body: unknown;
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

let proposalHandler: (body: unknown) => Response;

function mockApi(segment: SegmentInfo = SEGMENT): RecordedCall[] {
  const calls: RecordedCall[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const raw =
      typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const path = new URL(raw, "http://localhost").pathname;
    const method = (init?.method ?? "GET").toUpperCase();
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ path, method, body });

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
    if (path === "/api/works/w1") return json(WORK);
    if (path === "/api/works/w1/chapters") return json([CHAPTER]);
    if (path === "/api/works/w1/chapters/1/segments") return json([segment]);
    if (path === "/api/works/w1/chapters/1/proposals") return json([]);
    if (path === "/api/works/w1/chapters/1/author-notes") return json([]);
    if (path === "/api/llm/catalog") return json(CATALOG);
    if (path === `/api/segments/${segment.id}/ai-proposal` && method === "POST") {
      return proposalHandler(body);
    }
    return json({ detail: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return calls;
}

function setup(segment: SegmentInfo = SEGMENT): RecordedCall[] {
  const calls = mockApi(segment);
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/works/w1/review"]}>
        <AuthProvider>
          <SimpleModeProvider>
            <I18nProvider>
              <ConfirmProvider>
                <Routes>
                  <Route path="/works/:workId/review" element={<ReviewPage />} />
                </Routes>
              </ConfirmProvider>
            </I18nProvider>
          </SimpleModeProvider>
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return calls;
}

function openEditor() {
  const edit = screen.getByRole("button", { name: /^(Fix|Edit|Corriger|Éditer)/i });
  fireEvent.click(edit);
}

class FakeEventSource {
  onmessage: ((event: MessageEvent) => void) | null = null;
  close() {
    // rien a fermer dans le test
  }
}

beforeEach(() => {
  vi.stubGlobal("EventSource", FakeEventSource as unknown as typeof EventSource);
  proposalHandler = () =>
    json({
      text: "Nouvelle version IA.",
      model: "m/other",
      model_label: "Backend one - m/other",
      latency_ms: 42,
      cost_usd: 0.0021,
      thinking: null,
      cached: false,
      reasoning_fallback: false,
      reasoning_note: null,
    });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("ReviewPage AI proposal", () => {
  it("fills the editor without PATCH and shows the not-saved note", async () => {
    const calls = setup();
    await screen.findByText("traduction 0");

    openEditor();
    const select = (await screen.findByRole("combobox", {
      name: /Model|Modèle/i,
    })) as HTMLSelectElement;
    await waitFor(() => expect(select.value).toBe("2"));

    fireEvent.change(select, { target: { value: "7" } });
    fireEvent.click(screen.getByRole("button", { name: /AI proposal|Proposition IA/i }));

    await waitFor(() => {
      const textarea = document.querySelector("textarea") as HTMLTextAreaElement;
      expect(textarea.value).toBe("Nouvelle version IA.");
    });
    expect(screen.getByText(/not saved|non enregistrée/i)).toBeTruthy();
    const note = screen.getByText(/not saved|non enregistrée/i);
    expect(note.textContent).toMatch(/m\/other/);
    expect(note.textContent).toMatch(/0\.0021/);
    expect(note.textContent).toMatch(/42 ms/);

    const proposal = calls.find((c) => c.path === `/api/segments/${SEGMENT.id}/ai-proposal`);
    expect(proposal?.method).toBe("POST");
    expect(proposal?.body).toEqual({ model: 7 });
    expect(
      calls.some((c) => c.path === `/api/segments/${SEGMENT.id}` && c.method === "PATCH"),
    ).toBe(false);
  });

  it("defaults to the first active model when the current model is inactive", async () => {
    const retired: SegmentInfo = {
      ...SEGMENT,
      translation: { ...SEGMENT.translation!, model: "b1:m/retired" },
    };
    setup(retired);
    await screen.findByText("traduction 0");

    openEditor();
    const select = (await screen.findByRole("combobox", {
      name: /Model|Modèle/i,
    })) as HTMLSelectElement;
    await waitFor(() => expect(select.value).toBe("2"));
  });

  it("surfaces the error and leaves the editor untouched", async () => {
    proposalHandler = () => json({ detail: "modele indisponible" }, 502);
    setup();
    await screen.findByText("traduction 0");

    openEditor();
    await screen.findByRole("combobox", { name: /Model|Modèle/i });
    fireEvent.click(screen.getByRole("button", { name: /AI proposal|Proposition IA/i }));

    expect(await screen.findByText(/modele indisponible/i)).toBeTruthy();
    const textarea = document.querySelector("textarea") as HTMLTextAreaElement;
    expect(textarea.value).toBe("traduction 0");
  });
});
