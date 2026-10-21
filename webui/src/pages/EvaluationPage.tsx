import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useParams } from "react-router-dom";
import { api, type BenchResult, type Calibration, type Job, type WorkDetail } from "../api";
import { useAuth } from "../auth";
import { HelpField, HelpNote, HelpTip } from "../help";
import { useI18n } from "../i18n";
import { useWorkEvents } from "./DashboardPage";

const INPUT = "mt-1 block w-full rounded border border-slate-300 dark:border-slate-700 px-2 py-1.5 text-sm";
const BTN_PRIMARY =
  "rounded bg-slate-900 dark:bg-slate-100 px-3 py-1.5 text-sm text-white dark:text-slate-900 hover:bg-slate-700 dark:hover:bg-white disabled:opacity-40";

/** Écran Évaluation (W6.3) : banc d'essai + calibration du juge. */
export function EvaluationPage() {
  const { workId = "" } = useParams();
  const { hasRole } = useAuth();
  const canEdit = hasRole("editor");
  const queryClient = useQueryClient();
  const { t } = useI18n();
  const [error, setError] = useState<string | null>(null);
  const [sampleSize, setSampleSize] = useState(10);
  const [probeSize, setProbeSize] = useState(5);
  const [isWitness, setIsWitness] = useState(false);
  const [annotations, setAnnotations] = useState("");
  const [calibration, setCalibration] = useState<Calibration | null>(null);
  useWorkEvents(workId);

  const work = useQuery({
    queryKey: ["work", workId],
    queryFn: () => api<WorkDetail>(`/works/${workId}`),
  });
  const bench = useQuery({
    queryKey: ["bench", workId],
    queryFn: () => api<BenchResult>(`/works/${workId}/bench`),
    retry: false,
  });

  const onError = (err: unknown) => setError(err instanceof Error ? err.message : t("eval.error"));

  const startBench = useMutation({
    mutationFn: () =>
      api<Job>(`/works/${workId}/bench`, {
        method: "POST",
        body: JSON.stringify({
          sample_size: sampleSize,
          probe_size: probeSize,
          is_witness: isWitness,
        }),
      }),
    onSuccess: () => {
      setError(null);
      void queryClient.invalidateQueries({ queryKey: ["work", workId] });
    },
    onError,
  });

  const runCalibration = useMutation({
    mutationFn: () =>
      api<Calibration>("/calibrate", {
        method: "POST",
        body: JSON.stringify({ annotations }),
      }),
    onSuccess: (data) => {
      setCalibration(data);
      setError(null);
    },
    onError,
  });

  const benchJob = work.data?.jobs.find((j) => j.stage === "bench");
  const running = benchJob?.status === "running" || benchJob?.status === "pending";
  const result = bench.data;

  return (
    <section>
      <h1 className="mb-1 text-2xl font-semibold">{t("eval.title")}</h1>
      <p className="mb-4 text-sm text-slate-500 dark:text-slate-400">{t("eval.subtitle")}</p>
      {error && <p className="mb-3 rounded bg-red-50 px-3 py-2 text-sm text-red-700 dark:bg-red-950 dark:text-red-400">{error}</p>}

      <HelpNote topic="eval.bench" className="mb-4">
        <p>{t("eval.intro")}</p>
      </HelpNote>

      <div className="mb-6 rounded bg-white p-4 shadow dark:bg-slate-900">
        <h2 className="mb-3 font-semibold">
          {t("eval.bench.title")}
          <HelpTip topic="stage.bench" />
        </h2>
        {canEdit && (
          <div className="mb-3 flex flex-wrap items-end gap-3">
            <HelpField
              topic="eval.sample"
              label={t("eval.sample.label")}
              hint={t("eval.sample.hint")}
            >
              <input
                type="number"
                min={1}
                max={200}
                className={`${INPUT} w-28`}
                value={sampleSize}
                onChange={(e) => setSampleSize(Number(e.target.value))}
              />
            </HelpField>
            <HelpField
              topic="eval.probe"
              label={t("eval.probe.label")}
              hint={t("eval.probe.hint")}
            >
              <input
                type="number"
                min={0}
                max={50}
                className={`${INPUT} w-28`}
                value={probeSize}
                onChange={(e) => setProbeSize(Number(e.target.value))}
              />
            </HelpField>
            <label className="flex items-center gap-2 pb-2 text-sm">
              <input
                type="checkbox"
                checked={isWitness}
                onChange={(e) => setIsWitness(e.target.checked)}
              />
              {t("eval.witness.label")}
              <HelpTip topic="eval.witness" />
            </label>
            <button
              className={`${BTN_PRIMARY} mb-0.5`}
              disabled={startBench.isPending || running}
              onClick={() => startBench.mutate()}
            >
              {running ? t("eval.bench.running") : t("eval.bench.start")}
              <HelpTip topic="stage.bench" />
            </button>
          </div>
        )}
        {bench.isError && (
          <p className="text-sm text-slate-500 dark:text-slate-400">{t("eval.bench.empty")}</p>
        )}
        {result && (
          <div>
            <div className="grid grid-cols-2 gap-2 text-sm sm:grid-cols-4">
              <div className="rounded bg-slate-50 p-2 dark:bg-slate-800">
                {t("eval.result.chapters", {
                  tested: result.chapters_tested,
                  total: result.total_chapters,
                })}
              </div>
              <div className="rounded bg-slate-50 p-2 dark:bg-slate-800">
                {t("eval.result.segments", { segments: result.segments_tested })}
              </div>
              <div className="rounded bg-emerald-50 p-2 dark:bg-emerald-950">
                {t("eval.result.accepted", { accepted: result.accepted })}
              </div>
              <div className="rounded bg-amber-50 p-2 dark:bg-amber-950">
                {t("eval.result.flagged", { flagged: result.flagged })}
              </div>
              <div className="rounded bg-slate-50 p-2 dark:bg-slate-800">
                {t("eval.result.repairs", { repairs: result.repairs })}
              </div>
              <div className="rounded bg-slate-50 p-2 dark:bg-slate-800">
                {t("eval.result.llm_calls", { calls: result.llm_calls })}
              </div>
              <div className="rounded bg-slate-50 p-2 dark:bg-slate-800">
                {t("eval.result.words", {
                  input: result.input_tokens,
                  output: result.output_tokens,
                })}
              </div>
              <div className="rounded bg-slate-50 p-2 dark:bg-slate-800">
                {t("eval.result.cost", { cost: result.cost_usd.toFixed(4) })}
              </div>
            </div>
            <p className="mt-3 text-sm">
              {t("eval.extrapolation", {
                total: result.total_chapters,
                cost: result.est_cost_usd.toFixed(2),
                minutes: Math.round(result.est_duration_s / 60),
                calls: result.est_llm_calls,
              })}
            </p>
            {result.contamination && (
              <div className="mt-3 rounded border border-slate-200 p-3 text-sm dark:border-slate-800">
                <h3 className="mb-1 font-medium">
                  {t("eval.contamination.title")}
                  <HelpTip topic="eval.contamination" />
                  {result.contamination.is_witness && (
                    <span className="ml-2 rounded bg-amber-100 px-1.5 py-0.5 text-xs text-amber-800 dark:bg-amber-900 dark:text-amber-300">
                      {t("eval.contamination.witness_badge")}
                    </span>
                  )}
                </h3>
                <p>
                  {t("eval.contamination.stats", {
                    probed: result.contamination.segments_probed,
                    drop: result.contamination.substitution_drop.toFixed(2),
                    reconstruction: (result.contamination.reconstruction_score * 100).toFixed(0),
                  })}
                </p>
                {result.contamination.reconstructed_names.length > 0 && (
                  <p className="text-slate-500 dark:text-slate-400">
                    {t("eval.contamination.reconstructed_names", {
                      names: result.contamination.reconstructed_names.join(", "),
                    })}
                  </p>
                )}
                {result.contamination.warnings.map((w) => (
                  <p key={w} className="text-amber-700 dark:text-amber-400">
                    ! {w}
                  </p>
                ))}
              </div>
            )}
            {result.warnings.map((w) => (
              <p key={w} className="mt-1 text-sm text-amber-700 dark:text-amber-400">
                ! {w}
              </p>
            ))}
            {result.job_id !== null && (
              <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">
                {t("eval.job_ref", { id: result.job_id })}
              </p>
            )}
          </div>
        )}
      </div>

      <div className="rounded bg-white p-4 shadow dark:bg-slate-900">
        <h2 className="mb-3 font-semibold">
          {t("eval.calibration.title")}
          <HelpTip topic="eval.calibration" />
        </h2>
        <p className="mb-2 text-sm text-slate-500 dark:text-slate-400">{t("eval.calibration.intro")}</p>
        <p className="mb-2 text-xs text-slate-500 dark:text-slate-400">
          {t("eval.calibration.format_start")}
          <code className="font-mono">segment_id</code>, <code className="font-mono">human</code>
          {t("eval.calibration.format_mid")}
          <code className="font-mono">issues</code>, <code className="font-mono">confidence</code>
          {t("eval.calibration.format_last")}
          <code className="font-mono">checks</code>
          {t("eval.calibration.format_end")}
        </p>
        {canEdit && (
          <>
            <textarea
              className={`${INPUT} h-40 font-mono text-xs`}
              placeholder='{"segment_id": "w1.c0001.p00001", "human": "accepted", "issues": [], "confidence": 0.9}'
              value={annotations}
              onChange={(e) => setAnnotations(e.target.value)}
            />
            <button
              className={`${BTN_PRIMARY} mt-2`}
              disabled={!annotations.trim() || runCalibration.isPending}
              onClick={() => runCalibration.mutate()}
            >
              {runCalibration.isPending ? t("eval.calibration.running") : t("eval.calibration.button")}
            </button>
          </>
        )}
        {calibration && (
          <div className="mt-3">
            <p className="text-sm">
              {t("eval.calibration.threshold_label")}{" "}
              <strong>{calibration.suggested_threshold.toFixed(2)}</strong>{" "}
              {t("eval.calibration.threshold_details", {
                operational: calibration.operational_threshold.toFixed(2),
                accuracy: calibration.agreement.accuracy.toFixed(3),
                kappa:
                  calibration.agreement.kappa === null
                    ? t("eval.calibration.kappa_undefined")
                    : calibration.agreement.kappa.toFixed(3),
              })}
              <HelpTip topic="eval.kappa" />
            </p>
            <pre className="mt-2 overflow-auto rounded bg-slate-50 p-3 text-xs dark:bg-slate-800">
              {calibration.report}
            </pre>
          </div>
        )}
      </div>
    </section>
  );
}
