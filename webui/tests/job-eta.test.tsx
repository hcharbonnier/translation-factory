import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { I18nProvider, SimpleModeProvider } from "../src/i18n";
import { JobProgressBlock } from "../src/pages/WorkPage";
import type { JobProgress } from "../src/api";

function progress(current: number, total: number, label = "translate"): JobProgress {
  return {
    overall: { current, total, unit: "segments", label },
  };
}

function view(value: JobProgress, status: string, startedAt: string | null = null) {
  return (
    <SimpleModeProvider>
      <I18nProvider>
        <JobProgressBlock progress={value} status={status} startedAt={startedAt} />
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

  it("keeps estimating when the gauge advances less often than 45 seconds", () => {
    const { rerender } = render(view(progress(0, 10), "running"));

    act(() => {
      vi.advanceTimersByTime(90_000);
    });
    rerender(view(progress(2, 10), "running"));
    act(() => {
      vi.advanceTimersByTime(1000);
    });

    // 2 units in 90 s -> 45 s per unit, 8 remaining -> 6 min.
    expect(screen.getByTestId("job-eta").textContent).toMatch(/6 min remaining/);
  });

  it("estimates from the first sample when the job start is known", () => {
    const startedAt = new Date(Date.now() - 60_000).toISOString();
    render(view(progress(2, 10), "running", startedAt));

    act(() => {
      vi.advanceTimersByTime(1000);
    });

    // 2 units in 60 s -> 30 s per unit, 8 remaining -> 4 min.
    expect(screen.getByTestId("job-eta").textContent).toMatch(/4 min remaining/);
  });

  it("resets the estimate across a stage transition", () => {
    const startedAt = new Date(Date.now() - 60_000).toISOString();
    const { rerender } = render(view(progress(2, 10, "a"), "running", startedAt));
    act(() => {
      vi.advanceTimersByTime(1000);
    });
    expect(screen.getByTestId("job-eta").textContent).toMatch(/4 min remaining/);

    // New stage: the old job-start anchor must not be reused.
    rerender(view(progress(0, 10, "b"), "running", startedAt));
    act(() => {
      vi.advanceTimersByTime(1000);
    });
    expect(screen.getByTestId("job-eta").textContent).toContain("calculating");

    rerender(view(progress(1, 10, "b"), "running", startedAt));
    act(() => {
      vi.advanceTimersByTime(1000);
    });
    expect(screen.getByTestId("job-eta").textContent).toMatch(/9 s remaining/);
  });

  it("never shows an ETA when the job is not running", () => {
    for (const status of ["paused", "done", "failed", "canceled"]) {
      const { unmount } = render(view(progress(4, 10), status));
      expect(screen.queryByTestId("job-eta")).toBeNull();
      unmount();
    }
  });
});
