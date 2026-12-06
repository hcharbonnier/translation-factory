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

function translationParagraph(sourceText = "Source text"): HTMLElement {
  const sourceCell = screen.getByText(sourceText).closest("td");
  const translationCell = sourceCell?.nextElementSibling;
  const paragraph = translationCell?.querySelector<HTMLElement>("p");
  if (!paragraph) throw new Error("translation paragraph not found");
  return paragraph;
}

function assertTranslationIntact(text: string, sourceText = "Source text") {
  expect(translationParagraph(sourceText).textContent).toBe(text);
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
    assertTranslationIntact("master and master and master");
  });

  it("keeps overlapping candidate occurrences sorted and non-overlapping", () => {
    renderRow(segmentWith([reason({ quote: "aa" })], "aaaaa"));
    fireEvent.click(evidenceChip(/Judge issue \(major\): accuracy/));

    expect(marks().map((mark) => mark.textContent)).toEqual(["aa", "aa"]);
    assertTranslationIntact("aaaaa");
  });

  it("caps the highlights at 20 without dropping text", () => {
    const text = Array.from({ length: 25 }, () => "token").join(" ");
    renderRow(segmentWith([reason({ quote: "token" })], text));
    fireEvent.click(evidenceChip(/Judge issue \(major\): accuracy/));

    expect(marks()).toHaveLength(20);
    assertTranslationIntact(text);
  });

  it("handles special characters literally, without HTML injection", () => {
    const text = 'Tom & "Jerry" <tag> (a+b)*c [x]';
    renderRow(segmentWith([reason({ quote: "<tag> (a+b)*c" })], text));
    fireEvent.click(evidenceChip(/Judge issue \(major\): accuracy/));

    expect(marks().map((mark) => mark.textContent)).toEqual(["<tag> (a+b)*c"]);
    assertTranslationIntact(text);
    expect(document.querySelector("tag")).toBeNull();
  });

  it("ignores an empty or whitespace-only quote", () => {
    renderRow(segmentWith([reason({ quote: "   " })]));
    const chip = evidenceChip(/Judge issue \(major\): accuracy/);
    fireEvent.click(chip);

    expect(chip.getAttribute("aria-pressed")).toBe("true");
    expect(marks()).toEqual([]);
    expect(screen.queryByText("Flag evidence")).toBeNull();
    expect(screen.queryByText(/Quote not found in the translation/)).toBeNull();
  });

  it("reports a quote longer than the whole translation as not found", () => {
    renderRow(segmentWith([reason({ quote: "this quote is longer than the translation" })]));
    fireEvent.click(evidenceChip(/Judge issue \(major\): accuracy/));

    expect(marks()).toEqual([]);
    expect(screen.getByText(/Quote not found in the translation/)).toBeTruthy();
    assertTranslationIntact(TRANSLATION);
  });

  it("keeps original ranges when Unicode lowercasing expands", () => {
    const text = "\u0130stanbul old master";
    renderRow(segmentWith([reason({ quote: "\u0130STANBUL old master" })], text));
    fireEvent.click(evidenceChip(/Judge issue \(major\): accuracy/));

    expect(marks().map((mark) => mark.textContent)).toEqual([text]);
    assertTranslationIntact(text);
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

  it("handles several normalized occurrences and keeps original ranges", () => {
    const text = "Alpha   beta and ALPHA\tBETA";
    renderRow(segmentWith([reason({ quote: "alpha beta" })], text));
    fireEvent.click(evidenceChip(/Judge issue \(major\): accuracy/));

    expect(marks().map((mark) => mark.textContent)).toEqual(["Alpha   beta", "ALPHA\tBETA"]);
    assertTranslationIntact(text);
  });

  it("caps normalized occurrences at 20 without dropping text", () => {
    const text = Array.from({ length: 25 }, () => "Alpha   beta").join(" | ");
    renderRow(segmentWith([reason({ quote: "alpha beta" })], text));
    fireEvent.click(evidenceChip(/Judge issue \(major\): accuracy/));

    expect(marks()).toHaveLength(20);
    assertTranslationIntact(text);
  });

  it("matches Greek final sigma case-insensitively", () => {
    const text = "\u03A3\u039F\u03A6\u039F\u03A3 arrived.";
    renderRow(segmentWith([reason({ quote: "\u03C3\u03BF\u03C6\u03BF\u03C2" })], text));
    fireEvent.click(evidenceChip(/Judge issue \(major\): accuracy/));

    expect(marks().map((mark) => mark.textContent)).toEqual([
      "\u03A3\u039F\u03A6\u039F\u03A3",
    ]);
    assertTranslationIntact(text);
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

  it("highlights the stray form and names the expected bible form", () => {
    const text = "The old master Daiyu Lin arrived.";
    renderRow(
      segmentWith(
        [
          reason({
            source: "deterministic",
            code: "bible_name_stray",
            severity: "blocking",
            detail: "bible",
            expected: "Lin Daiyu",
            quote: "Daiyu Lin",
          }),
        ],
        text,
      ),
    );
    const chip = evidenceChip(/Bible name stray - Expected: Lin Daiyu/);
    fireEvent.click(chip);

    expect(marks().map((mark) => mark.textContent)).toEqual(["Daiyu Lin"]);
    assertTranslationIntact(text);
    const note = screen.getByText("Flag evidence").closest("div");
    expect(note?.textContent).toContain('"Daiyu Lin"');
    expect(note?.textContent).toContain("Expected: Lin Daiyu");
    expect(screen.queryByText(/Quote not found in the translation/)).toBeNull();
  });

  it("activates on keyboard focus and clears on Escape or blur", () => {
    renderRow(segmentWith([reason({ quote: "old master" })]));
    const chip = evidenceChip(/Judge issue \(major\): accuracy/);
    expect(chip.tagName).toBe("BUTTON");
    expect(chip.getAttribute("type")).toBe("button");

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

  it("keeps evidence on pointer leave while the chip is focused", () => {
    renderRow(segmentWith([reason({ quote: "old master" })]));
    const chip = evidenceChip(/Judge issue \(major\): accuracy/);

    fireEvent.click(chip);
    expect(marks()).toHaveLength(1);

    fireEvent.mouseLeave(chip);
    expect(marks()).toHaveLength(1);

    fireEvent.blur(chip);
    expect(marks()).toEqual([]);
  });

  it("returns to the focused chip after leaving a hovered sibling", () => {
    renderRow(
      segmentWith([
        reason({ detail: "accuracy", quote: "old master" }),
        reason({ detail: "terminology", quote: "pavilion" }),
      ]),
    );
    const first = evidenceChip(/Judge issue \(major\): accuracy/);
    const second = evidenceChip(/Judge issue \(major\): terminology/);

    fireEvent.focus(first);
    expect(marks().map((mark) => mark.textContent)).toEqual(["old master"]);

    fireEvent.mouseEnter(second);
    expect(marks().map((mark) => mark.textContent)).toEqual(["pavilion"]);

    fireEvent.mouseLeave(second);
    expect(marks().map((mark) => mark.textContent)).toEqual(["old master"]);
  });

  it("activates a reason without quote or expected without an empty note", () => {
    renderRow(
      segmentWith([
        reason({
          source: "status",
          code: "status_flagged",
          severity: "warning",
          detail: "quality checks",
        }),
      ]),
    );
    const chip = evidenceChip("Translation flagged");
    fireEvent.click(chip);

    expect(chip.getAttribute("aria-pressed")).toBe("true");
    expect(marks()).toEqual([]);
    expect(screen.queryByText("Flag evidence")).toBeNull();
    const live = document.querySelector('[aria-live="polite"]');
    expect(live?.textContent).toBe("");
  });

  it("never highlights the source column", () => {
    const segment = segmentWith([reason({ quote: "old master" })], "old master in translation");
    segment.source_text = "old master in source";
    renderRow(segment);
    fireEvent.click(evidenceChip(/Judge issue \(major\): accuracy/));

    const sourceCell = screen.getByText("old master in source").closest("td");
    expect(sourceCell).not.toBeNull();
    expect(sourceCell?.querySelector("mark")).toBeNull();
    const translationCell = translationParagraph("old master in source").closest("td");
    expect(translationCell?.querySelectorAll("mark")).toHaveLength(1);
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
