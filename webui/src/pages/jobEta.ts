/** Pure remaining-duration estimator for running jobs.
 *
 * The web UI polls job progress on a timer. This module keeps the estimation
 * logic free of React and of the wall clock: callers feed timestamped samples
 * and ask for an estimate at a given time. A sample is taken from the global
 * gauge (`overall`) when present, otherwise from the legacy `current`/`total`
 * pair.
 *
 * The estimator deliberately refuses to guess before real progress exists: it
 * needs a positive, monotonic delta. A `started_at` timestamp is only used as a
 * synthetic anchor (0 units at stage start), never as a rate on its own.
 */

export interface EtaSample {
  /** Timestamp of the observation, in milliseconds. */
  at: number;
  /** Processed units at that time. */
  current: number;
  /** Total units announced by the job (may change between stages). */
  total: number;
  /** Stage identity used to reset the estimate when the work changes. */
  stage: string;
}

export interface EtaEstimate {
  /** Remaining duration in milliseconds, or null when not enough signal. */
  remainingMs: number | null;
  /** Smoothed duration of one unit in milliseconds, or null. */
  msPerUnit: number | null;
  /** Number of usable samples behind the estimate. */
  samples: number;
}

export interface EtaOptions {
  /** Maximum number of recent samples kept for smoothing. */
  windowSize?: number;
  /** Maximum age of a sample relative to the latest one, in milliseconds. */
  windowMs?: number;
  /** Minimum number of samples before an estimate is returned. */
  minSamples?: number;
  /** Upper bound for absurd durations, in milliseconds. */
  maxRemainingMs?: number;
  /** Use every sample of the current stage instead of the rolling time window. */
  adaptiveWindow?: boolean;
  /** Synthetic sample marking the start of the current stage (0 processed). */
  anchor?: EtaSample | null;
  /** Reject an estimate whose latest sample is older than this, in milliseconds. */
  staleMs?: number;
}

const DEFAULT_WINDOW_SIZE = 5;
const DEFAULT_WINDOW_MS = 45_000;
const DEFAULT_MIN_SAMPLES = 2;
const DEFAULT_MAX_REMAINING_MS = 24 * 60 * 60 * 1000;
const DEFAULT_STALE_MS = 30 * 60 * 1000;

const EMPTY: EtaEstimate = { remainingMs: null, msPerUnit: null, samples: 0 };

/** Minimal structural view of a job progress payload. */
export interface EtaProgressInput {
  phase?: string;
  current?: number;
  total?: number;
  overall?: {
    current?: number;
    total?: number;
    label?: string;
  } | null;
}

function isNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

/** Build a timestamped sample from a progress payload, or null without a total. */
export function etaSampleFromProgress(
  progress: EtaProgressInput | null | undefined,
  at: number,
): EtaSample | null {
  if (!progress) {
    return null;
  }
  const overall = progress.overall;
  if (overall && isNumber(overall.current) && isNumber(overall.total) && overall.total > 0) {
    const current = Math.min(overall.total, Math.max(0, overall.current));
    return {
      at,
      current,
      total: overall.total,
      stage: `overall:${overall.label ?? progress.phase ?? ""}`,
    };
  }
  if (isNumber(progress.current) && isNumber(progress.total) && progress.total > 0) {
    const current = Math.min(progress.total, Math.max(0, progress.current));
    return {
      at,
      current,
      total: progress.total,
      stage: `legacy:${progress.phase ?? ""}`,
    };
  }
  return null;
}

/**
 * Append a sample to the rolling buffer.
 *
 * A sample whose value is identical to the previous one is ignored: refreshing
 * its timestamp would deflate the measured rate. The buffer is bounded so the
 * estimate always reflects recent work.
 */
export function pushEtaSample(
  samples: EtaSample[],
  sample: EtaSample,
  windowSize = DEFAULT_WINDOW_SIZE,
): void {
  const last = samples[samples.length - 1];
  if (
    last &&
    last.current === sample.current &&
    last.total === sample.total &&
    last.stage === sample.stage
  ) {
    return;
  }
  samples.push(sample);
  const max = Math.max(2, windowSize);
  while (samples.length > max) {
    samples.shift();
  }
}

function median(values: number[]): number {
  const sorted = [...values].sort((a, b) => a - b);
  const middle = Math.floor(sorted.length / 2);
  if (sorted.length % 2 === 1) {
    return sorted[middle];
  }
  return (sorted[middle - 1] + sorted[middle]) / 2;
}

/**
 * Accept an anchor only when it belongs to the latest stage and sits before the
 * first real sample. A mismatched or backwards anchor is dropped instead of
 * silently corrupting the measured rate.
 */
function validAnchor(
  anchor: EtaSample | null | undefined,
  first: EtaSample | undefined,
  last: EtaSample,
): EtaSample | null {
  if (!anchor) {
    return null;
  }
  if (!isNumber(anchor.at) || !isNumber(anchor.current) || !isNumber(anchor.total)) {
    return null;
  }
  if (anchor.stage !== last.stage || anchor.total !== last.total) {
    return null;
  }
  if (anchor.current < 0 || anchor.current > last.current) {
    return null;
  }
  if (first && (anchor.at > first.at || anchor.current > first.current)) {
    return null;
  }
  return anchor;
}

/** Estimate the remaining duration from timestamped samples at a given time. */
export function computeEta(
  samples: EtaSample[],
  now: number,
  options: EtaOptions = {},
): EtaEstimate {
  const windowSize = Math.max(2, Math.floor(options.windowSize ?? DEFAULT_WINDOW_SIZE));
  const windowMs = Math.max(1, options.windowMs ?? DEFAULT_WINDOW_MS);
  const minSamples = Math.max(2, options.minSamples ?? DEFAULT_MIN_SAMPLES);
  const maxRemainingMs = options.maxRemainingMs ?? DEFAULT_MAX_REMAINING_MS;
  const staleMs = Math.max(1, options.staleMs ?? DEFAULT_STALE_MS);

  if (!Array.isArray(samples) || samples.length === 0) {
    return { ...EMPTY, samples: samples?.length ?? 0 };
  }

  const last = samples[samples.length - 1];
  if (!isNumber(last.current) || !isNumber(last.total) || !isNumber(last.at)) {
    return EMPTY;
  }
  if (isNumber(now) && now - last.at > staleMs) {
    return { ...EMPTY, samples: 0 };
  }

  // Keep the suffix belonging to the latest total and stage: a new stage or a
  // new total is a clean restart, never a continuation of the old rate.
  const suffix: EtaSample[] = [];
  for (let index = samples.length - 1; index >= 0; index -= 1) {
    const sample = samples[index];
    if (sample.total !== last.total || sample.stage !== last.stage) {
      break;
    }
    suffix.unshift(sample);
  }

  const anchor = validAnchor(options.anchor, suffix[0], last);
  let history: EtaSample[];
  if (options.adaptiveWindow === true) {
    // A stage that advances once per chapter can be several minutes between
    // samples: keep the whole stage history (bounded by `windowSize`) instead
    // of discarding the previous chapter boundary after 45 seconds.
    history = suffix;
  } else {
    const reference = Math.max(now, last.at);
    const oldestAllowed = reference - windowMs;
    history = suffix.filter((sample) => sample.at >= oldestAllowed);
  }

  if (anchor && (!history[0] || anchor.at < history[0].at)) {
    history = [anchor, ...history.slice(-(windowSize - 1))];
  } else {
    history = history.slice(-windowSize);
  }

  // A backwards counter is noise (retry, rewind, stale event): ignore it while
  // keeping the surrounding monotonic samples.
  const monotonic: EtaSample[] = [];
  for (const sample of history) {
    const previous = monotonic[monotonic.length - 1];
    if (!previous || sample.current >= previous.current) {
      monotonic.push(sample);
    }
  }

  if (monotonic.length < minSamples) {
    return { ...EMPTY, samples: monotonic.length };
  }

  const remainingUnits = Math.max(0, last.total - last.current);
  if (remainingUnits === 0) {
    return { remainingMs: 0, msPerUnit: null, samples: monotonic.length };
  }

  const rates: number[] = [];
  for (let index = 1; index < monotonic.length; index += 1) {
    const previous = monotonic[index - 1];
    const current = monotonic[index];
    const elapsed = current.at - previous.at;
    const processed = current.current - previous.current;
    if (elapsed > 0 && processed > 0) {
      rates.push(processed / elapsed);
    }
  }

  if (rates.length === 0) {
    return { ...EMPTY, samples: monotonic.length };
  }

  const rate = median(rates);
  if (!Number.isFinite(rate) || rate <= 0) {
    return { ...EMPTY, samples: monotonic.length };
  }

  const remaining = remainingUnits / rate;
  if (!Number.isFinite(remaining)) {
    return { ...EMPTY, samples: monotonic.length };
  }
  const clamped = Math.min(maxRemainingMs, Math.max(0, remaining));
  return {
    remainingMs: clamped,
    msPerUnit: 1 / rate,
    samples: monotonic.length,
  };
}

export interface EtaLabel {
  key: string;
  params: Record<string, number>;
}

/**
 * Split a remaining duration into an i18n key and interpolation parameters.
 *
 * Under a minute the display uses seconds, under an hour it uses a short
 * minute form, and above an hour it keeps hours and minutes.
 */
export function formatEtaParts(remainingMs: number): EtaLabel {
  const seconds = Math.max(0, Math.round(Math.max(0, remainingMs) / 1000));
  if (seconds < 60) {
    return { key: "work.eta.unit.seconds", params: { count: seconds } };
  }
  // Rounding minutes first avoids showing "60 min" just under an hour.
  const roundedMinutes = Math.round(seconds / 60);
  if (roundedMinutes < 60) {
    return { key: "work.eta.unit.minutes", params: { count: Math.max(1, roundedMinutes) } };
  }
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.round((seconds % 3600) / 60);
  if (minutes === 0) {
    return { key: "work.eta.unit.hours", params: { count: hours } };
  }
  if (minutes >= 60) {
    return { key: "work.eta.unit.hours", params: { count: hours + 1 } };
  }
  return { key: "work.eta.unit.hours_minutes", params: { hours, minutes } };
}
