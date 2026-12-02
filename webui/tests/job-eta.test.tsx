import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { I18nProvider, SimpleModeProvider } from "../src/i18n";
import { JobProgressBlock } from "../src/pages/WorkPage";
import type { JobProgress } from "../src/api";

function progress(current: number, total: number): JobProgress {
  return {
    overall: { current, total, unit: "segments", label: "translate" },
  };
}

function view(value: JobProgress, status: string) {
  return (
    <SimpleModeProvider>
      <I18nProvider>
        <JobProgressBlock progress={value} status={status} />
      </I18nProvider>
    </SimpleModeProvider>
  );
}

function json(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-01-01T00:00:00Z"));
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => json({ locales: [] })),
  );
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("JobProgressBlock ETA", () => {
  it("shows the estimate only after enough progress samples, then hides when stopped", () => {
    const { rerender } = render(view(progress(0, 10), "running"));

    expect(screen.getByTestId("job-eta").textContent).toContain("calculating");

    act(() => {
      vi.advanceTimersByTime(1000);
    });
    rerender(view(progress(2, 10), "running"));
    act(() => {
      vi.advanceTimersByTime(1000);
    });

    expect(screen.getByTestId("job-eta").textContent).toMatch(/4 s remaining/);

    rerender(view(progress(2, 10), "done"));
    expect(screen.queryByTestId("job-eta")).toBeNull();
  });

  it("never shows an ETA when the job is not running", () => {
    for (const status of ["paused", "done", "failed", "canceled"]) {
      const { unmount } = render(view(progress(4, 10), status));
      expect(screen.queryByTestId("job-eta")).toBeNull();
      unmount();
    }
  });
});
