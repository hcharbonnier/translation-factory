/** ETA chip and hook shared by job progress displays. */

import { useEffect, useRef, useState } from "react";
import type { JobProgress } from "../api";
import { useI18n } from "../i18n";
import { Chip } from "../ui";
import {
  computeEta,
  etaSampleFromProgress,
  formatEtaParts,
  pushEtaSample,
  type EtaEstimate,
  type EtaSample,
} from "../pages/jobEta";

const EMPTY: EtaEstimate = { remainingMs: null, msPerUnit: null, samples: 0 };

/**
 * Collect progress samples while a job runs and recompute the estimate once
 * per second. No sample is created outside a running job, so the display never
 * falls back to a fake rate derived from `started_at`.
 */
export function useJobEta(
  progress: JobProgress | null | undefined,
  running: boolean,
): EtaEstimate {
  const samples = useRef<EtaSample[]>([]);
  const [tick, setTick] = useState(() => Date.now());

  useEffect(() => {
    if (!running) {
      samples.current = [];
      return;
    }
    if (!progress) {
      return;
    }
    const sample = etaSampleFromProgress(progress, Date.now());
    if (sample) {
      pushEtaSample(samples.current, sample);
    }
  }, [progress, running]);

  useEffect(() => {
    if (!running) {
      return;
    }
    setTick(Date.now());
    const timer = window.setInterval(() => setTick(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [running]);

  if (!running) {
    return EMPTY;
  }
  return computeEta(samples.current, tick);
}

/** Concise ETA line: `~ 12 min remaining` or `calculating...`. */
export function JobEtaChip({ estimate }: { estimate: EtaEstimate }) {
  const { t } = useI18n();
  if (estimate.remainingMs === null) {
    return (
      <span data-testid="job-eta" className="text-xs text-ink-mute">
        {t("work.eta.calculating")}
      </span>
    );
  }
  const label = formatEtaParts(estimate.remainingMs);
  return (
    <span data-testid="job-eta" className="inline-flex items-center">
      <Chip tone="accent">
        {t("work.eta.remaining", { value: t(label.key, label.params) })}
      </Chip>
    </span>
  );
}
