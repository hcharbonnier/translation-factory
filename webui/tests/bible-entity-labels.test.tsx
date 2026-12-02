import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AddressRuleInfo, BibleEntity, RelationInfo } from "../src/api";
import {
  AddressMatrixPanel,
  RelationsPanel,
} from "../src/pages/BibleFamilies";
import { I18nProvider, SimpleModeProvider } from "../src/i18n";

function decision(target: string, auteur = "namer", version = 4) {
  return {
    version,
    target_form: target,
    strategie: null,
    justification: null,
    valid_from_chapter: null,
    valid_to_chapter: null,
    auteur,
    created_at: null,
  };
}

function entity(
  id: string,
  canonical: string,
  current: ReturnType<typeof decision> | null,
): BibleEntity {
  return {
    id,
    type: "character",
    canonical_form: canonical,
    first_chapter: 1,
    revealed_at_chapter: 1,
    frequency: 10,
    gender: null,
    gender_from_chapter: null,
    role: null,
    aliases: [],
    current_decision: current,
  };
}

const LIN = entity("e1", "Lin", decision("Lin Xuan"));
const YUE = entity("e2", "Yue", decision("Yue Ming", "council", 6));
const SAME = entity("e3", "Shan", decision("Shan", "human", 2));
const PLAIN = entity("e4", "Wei", null);

function renderWithProviders(node: ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <SimpleModeProvider>
        <I18nProvider>{node}</I18nProvider>
      </SimpleModeProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  localStorage.setItem("ui_locale", "en");
  vi.stubGlobal(
    "fetch",
    vi.fn(async () =>
      new Response(JSON.stringify({ locales: [] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    ),
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const RULE: AddressRuleInfo = {
  id: 1,
  entity_a: "e1",
  entity_b: "e2",
  form: "tu",
  niveau: null,
  from_chapter: null,
  to_chapter: null,
  version: 1,
  auteur: "human",
};

const RULE_NO_DECISION: AddressRuleInfo = {
  ...RULE,
  id: 2,
  entity_a: "e4",
  entity_b: "e4",
};

const RELATION: RelationInfo = {
  id: 1,
  subject_id: "e1",
  object_id: "e2",
  relation: "sibling of",
  evidence: [],
  from_chapter: null,
  version: 1,
  auteur: "human",
};

describe("address matrix entity labels", () => {
  it("shows the current unvalidated translation next to both names", () => {
    renderWithProviders(
      <AddressMatrixPanel
        workId="w1"
        rules={[RULE, RULE_NO_DECISION]}
        entities={[LIN, YUE, PLAIN]}
        canEdit={false}
      />,
    );

    expect(screen.getByText("Lin")).toBeTruthy();
    expect(screen.getByText("(Lin Xuan)")).toBeTruthy();
    expect(screen.getByText("Yue")).toBeTruthy();
    expect(screen.getByText("(Yue Ming)")).toBeTruthy();
    expect(screen.getAllByText("Wei")).toHaveLength(2);
    expect(screen.getAllByText("Wei")[0].parentElement?.textContent).toBe("Wei");
    expect(screen.getByText(/Grey text next to a name is the current bible translation/)).toBeTruthy();

    const translated = screen.getByTitle(/Lin Xuan - current bible translation/);
    expect(translated.getAttribute("title")).toContain("version 4");
    expect(translated.getAttribute("title")).toContain("namer");
    expect(translated.className).toContain("truncate");
    expect(screen.getByText("(Lin Xuan)").getAttribute("aria-hidden")).toBe("true");
    expect(
      screen.getByText(/Current bible translation, not necessarily validated: Lin Xuan/),
    ).toBeTruthy();
  });

  it("offers the translation in the entity selectors", () => {
    renderWithProviders(
      <AddressMatrixPanel
        workId="w1"
        rules={[]}
        entities={[LIN, SAME]}
        canEdit={true}
      />,
    );

    const options = screen.getAllByRole("option", { name: "Lin (Lin Xuan)" });
    expect(options.length).toBeGreaterThanOrEqual(2);
    expect(screen.queryByRole("option", { name: "Shan (Shan)" })).toBeNull();
    expect(screen.getAllByRole("option", { name: "Shan" }).length).toBeGreaterThanOrEqual(2);
  });
});

describe("relations entity labels", () => {
  it("shows the current translation for the subject and the object", () => {
    renderWithProviders(
      <RelationsPanel
        workId="w1"
        relations={[RELATION, { ...RELATION, id: 2, subject_id: "e4", object_id: "e4" }]}
        entities={[LIN, YUE, PLAIN]}
        canEdit={false}
      />,
    );

    expect(screen.getByText("Lin")).toBeTruthy();
    expect(screen.getByText("(Lin Xuan)")).toBeTruthy();
    expect(screen.getByText("Yue")).toBeTruthy();
    expect(screen.getByText("(Yue Ming)")).toBeTruthy();
    expect(screen.getAllByText("Wei")).toHaveLength(2);
    expect(screen.getAllByText("Wei")[0].parentElement?.textContent).toBe("Wei");
    expect(screen.getByText(/Grey text next to a name is the current bible translation/)).toBeTruthy();
    expect(screen.getAllByText(/sibling of/)).toHaveLength(2);
  });

  it("marks an identical current translation without duplicating the form", () => {
    renderWithProviders(
      <RelationsPanel
        workId="w1"
        relations={[{ ...RELATION, subject_id: "e3", object_id: "e3" }]}
        entities={[SAME]}
        canEdit={false}
      />,
    );

    expect(screen.getAllByText("Shan")).toHaveLength(2);
    expect(screen.getAllByText("(same)")).toHaveLength(2);
  });
});
