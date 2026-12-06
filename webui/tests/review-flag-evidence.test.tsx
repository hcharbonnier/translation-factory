/** Review: a flag reason highlights its quoted evidence in the translation. */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { FlagReason, SegmentInfo } from "../src/api";
import { I18nProvider, SimpleModeProvider } from "../src/i18n";
import { SegmentRow } from "../src/pages/ReviewPage";

const TRANSLATION = "The old master Lin Daiyu arrived at the pavilion.";

function reason(overrides: Partial<FlagReason>): FlagReason {
  return {
    source: "judge",
    code: "judge_issue",
    severity: "major",
    segment_id: null,
    confidence: null,
    count: null,
    detail: "accuracy",
    expected: null,
    quote: null,
    ...overrides,
  };
}

function segmentWith(reasons: FlagReason[], texte = TRANSLATION): SegmentInfo {
  return {
    id: "w1.c0001.p00001",
    index: 0,
    type: "narration",
    source_text: "Source text",
    char_count: 11,
    translation: {
      id: 10,
      attempt: 1,
      texte,
      model: "b1:m/current",
      status: "flagged",
      context_hash: "hash-1",
      prompt_version: "v3",
      bible_version: 1,
      created_at: "2026-01-01T00:00:00Z",
      prompt_outdated: false,
    },
    history: [],
    qa: [],
    original_qa: [],
    flag_reasons: reasons,
    flag_severity: "warning",
  };
}

function renderRow(segment: SegmentInfo, canEdit = false) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <SimpleModeProvider>
        <I18nProvider>
          <table>
            <tbody>
              <SegmentRow
                workId="w1"
                chapterIndex={1}
                segment={segment}
                models={[]}
                canEdit={canEdit}
              />
            </tbody>
          </table>
        </I18nProvider>
      </SimpleModeProvider>
    </QueryClientProvider>,
  );
}

function evidenceChip(name: RegExp | string) {
  return screen.getByRole("button", { name });
}

function marks(): HTMLElement[] {
  return Array.from(document.querySelectorAll<HTMLElement>("mark"));
}

beforeEach(() => {
  localStorage.setItem("ui_locale", "en");
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify({ locales: [] }), { status: 200 })),
  );
});

afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.unstubAllGlobals();
});

describe("ReviewPage flag evidence", () => {
  it("highlights the quoted words when a reason is activated", () => {
    renderRow(segmentWith([reason({ quote: "old master" })]));
    fireEvent.click(evidenceChip(/Judge issue \(major\): accuracy/));

    expect(marks().map((mark) => mark.textContent)).toEqual(["old master"]);
    expect(screen.getByText(/"old master"/)).toBeTruthy();
    expect(screen.getByText("Flag evidence")).toBeTruthy();
    expect(screen.queryByText(/Quote not found in the translation/)).toBeNull();
  });

  it("highlights every occurrence of the quote", () => {
    renderRow(segmentWith([reason({ quote: "master" })], "master and master and master"));
    fireEvent.click(evidenceChip(/Judge issue \(major\): accuracy/));

    expect(marks().map((mark) => mark.textContent)).toEqual([
      "master",
      "master",
      "master",
    ]);
  });

  it("falls back to a case-insensitive match", () => {
    renderRow(segmentWith([reason({ quote: "OLD MASTER" })]));
    fireEvent.click(evidenceChip(/Judge issue \(major\): accuracy/));

    expect(marks().map((mark) => mark.textContent)).toEqual(["old master"]);
    expect(screen.queryByText(/Quote not found in the translation/)).toBeNull();
  });

  it("falls back to a whitespace-normalized match", () => {
    renderRow(segmentWith([reason({ quote: "old    master" })]));
    fireEvent.click(evidenceChip(/Judge issue \(major\): accuracy/));

    expect(marks().map((mark) => mark.textContent)).toEqual(["old master"]);
    expect(screen.queryByText(/Quote not found in the translation/)).toBeNull();
  });

  it("shows a not-found note without highlighting when the quote is absent", () => {
    renderRow(segmentWith([reason({ quote: "unicorn" })]));
    fireEvent.click(evidenceChip(/Judge issue \(major\): accuracy/));

    expect(marks()).toEqual([]);
    expect(screen.getByText(/Quote not found in the translation/)).toBeTruthy();
  });

  it("shows the expected bible name in chip, details and inline note", () => {
    renderRow(
      segmentWith([
        reason({
          source: "deterministic",
          code: "bible_name_missing",
          severity: "blocking",
          detail: "bible",
          expected: "Lin Daiyu",
        }),
      ]),
    );
    const chip = evidenceChip(/Bible name missing - Expected: Lin Daiyu/);
    fireEvent.click(chip);

    expect(chip.textContent).toContain("Bible name missing");
    expect(chip.textContent).toContain("Expected: Lin Daiyu");
    expect(screen.getByText("Expected: Lin Daiyu")).toBeTruthy();
    const note = screen.getByText("Flag evidence").closest("div");
    expect(note?.textContent).toContain("Expected: Lin Daiyu");
    expect(marks()).toEqual([]);
  });

  it("activates on keyboard focus and clears on Escape or blur", () => {
    renderRow(segmentWith([reason({ quote: "old master" })]));
    const chip = evidenceChip(/Judge issue \(major\): accuracy/);

    fireEvent.focus(chip);
    expect(marks()).toHaveLength(1);

    fireEvent.keyDown(chip, { key: "Escape" });
    expect(marks()).toEqual([]);

    fireEvent.focus(chip);
    expect(marks()).toHaveLength(1);

    fireEvent.blur(chip);
    expect(marks()).toEqual([]);
  });

  it("activates on hover and clears when the pointer leaves", () => {
    renderRow(segmentWith([reason({ quote: "old master" })]));
    const chip = evidenceChip(/Judge issue \(major\): accuracy/);

    fireEvent.mouseEnter(chip);
    expect(marks()).toHaveLength(1);

    fireEvent.mouseLeave(chip);
    expect(marks()).toEqual([]);
  });

  it("ignores a reason targeting another segment", () => {
    renderRow(
      segmentWith([
        reason({ quote: "old master", segment_id: "w1.c0001.p00002" }),
      ]),
    );

    expect(screen.queryByRole("button", { name: /Judge issue/ })).toBeNull();
    expect(marks()).toEqual([]);
  });

  it("keeps the edit mode usable with an active evidence", () => {
    renderRow(segmentWith([reason({ quote: "old master" })]), true);
    fireEvent.click(evidenceChip(/Judge issue \(major\): accuracy/));
    expect(marks()).toHaveLength(1);

    fireEvent.click(screen.getByRole("button", { name: /^(Fix|Edit)$/ }));
    expect(document.querySelector("textarea")).toBeTruthy();
    expect(marks()).toEqual([]);
  });
});
