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

function startedAtMs(startedAt: string | null | undefined): number | null {
  if (!startedAt) {
    return null;
  }
  const parsed = Date.parse(startedAt);
  return Number.isFinite(parsed) ? parsed : null;
}

/**
 * Anchor the first stage at the job start so a single post-start sample already
 * yields a rate. Without a usable timestamp the first sample is still kept, but
 * no rate is inferred from it alone.
 */
function stageAnchor(sample: EtaSample, startedAt: string | null | undefined): EtaSample | null {
  const start = startedAtMs(startedAt);
  if (start === null || start >= sample.at) {
    return null;
  }
  return { at: start, current: 0, total: sample.total, stage: sample.stage };
}

/**
 * Collect progress samples while a job runs and recompute the estimate once
 * per second. No sample is created outside a running job. The estimator keeps
 * the whole history of the current stage so a gauge that only moves at chapter
 * boundaries still produces an estimate.
 */
export function useJobEta(
  progress: JobProgress | null | undefined,
  running: boolean,
  startedAt?: string | null,
): EtaEstimate {
  const samples = useRef<EtaSample[]>([]);
  const anchor = useRef<EtaSample | null>(null);
  const [tick, setTick] = useState(() => Date.now());

  useEffect(() => {
    if (!running) {
      samples.current = [];
      anchor.current = null;
      return;
    }
    if (!progress) {
      return;
    }
    const last = samples.current[samples.current.length - 1];
    const sample = etaSampleFromProgress(progress, Date.now());
    if (!sample) {
      return;
    }
    if (!last) {
      anchor.current = stageAnchor(sample, startedAt);
    } else if (last.stage !== sample.stage || last.total !== sample.total) {
      // A new stage starts at an unknown time: job start no longer applies.
      samples.current = [];
      anchor.current = null;
    }
    pushEtaSample(samples.current, sample);
  }, [progress, running, startedAt]);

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
  return computeEta(samples.current, tick, {
    adaptiveWindow: true,
    anchor: anchor.current,
  });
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
