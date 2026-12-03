/** Puce de calibration du ratio (B-9) : états pair / online / default, en+fr. */

import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { I18nProvider, SimpleModeProvider } from "../src/i18n";
import {
  RatioCalibrationChip,
  type RatioCalibrationInfo,
} from "../src/pages/ReviewPage";

function renderChip(locale: string, calibration: RatioCalibrationInfo | null) {
  localStorage.setItem("ui_locale", locale);
  render(
    <SimpleModeProvider>
      <I18nProvider>
        <RatioCalibrationChip
          checks={calibration ? [{ name: "ratio", calibration }] : [{ name: "ratio" }]}
        />
      </I18nProvider>
    </SimpleModeProvider>,
  );
}

const DEFAULT_ONLINE: RatioCalibrationInfo = {
  state: "online",
  samples: 31,
  median: 7.0,
  bounds: [0.5, 21.0],
  source_family: "han",
};

const DEFAULT_GENERIC: RatioCalibrationInfo = {
  state: "default",
  samples: 3,
  median: 4.0,
  bounds: [0.5, 6.0],
  source_family: "japanese",
};

const PAIR: RatioCalibrationInfo = {
  state: "pair",
  samples: 10,
  median: 4.2,
  bounds: { narration: [1.58, 6.53], dialogue: [0.9, 6.2] },
  source_family: "han",
};

beforeEach(() => {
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

describe("RatioCalibrationChip", () => {
  it("shows the uncalibrated generic-defaults state in en and fr", () => {
    renderChip("en", DEFAULT_GENERIC);
    const en = screen.getByText("ratio uncalibrated (generic defaults)");
    expect(en.getAttribute("title")).toContain("japanese");
    expect(en.getAttribute("title")).toContain("3");
    cleanup();

    renderChip("fr", DEFAULT_GENERIC);
    expect(screen.getByText("ratio non calibré (défauts génériques)")).toBeTruthy();
  });

  it("shows the online state with its sample count and provenance", () => {
    renderChip("en", DEFAULT_ONLINE);
    const en = screen.getByText("ratio calibrated (online, n=31)");
    const title = en.getAttribute("title") ?? "";
    expect(title).toContain("han");
    expect(title).toContain("31");
    expect(title).toContain("7.00");
    expect(title).toContain("[0.50, 21.00]");
    cleanup();

    renderChip("fr", DEFAULT_ONLINE);
    expect(screen.getByText("ratio calibré (en ligne, n=31)")).toBeTruthy();
  });

  it("shows the calibrated pair state and its per-type bounds", () => {
    renderChip("en", PAIR);
    const en = screen.getByText("ratio calibrated (pair)");
    expect(en.getAttribute("title")).toContain("narration [1.58, 6.53]");
    cleanup();

    renderChip("fr", PAIR);
    expect(screen.getByText("ratio calibré (paire)")).toBeTruthy();
  });

  it("renders no chip when the ratio check has no calibration metadata", () => {
    renderChip("en", null);
    expect(screen.queryByText(/ratio (un)?calibrat/i)).toBeNull();
  });
});
