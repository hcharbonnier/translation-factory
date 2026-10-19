import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useParams } from "react-router-dom";
import { api, type BenchResult, type Calibration, type Job, type WorkDetail } from "../api";
import { useAuth } from "../auth";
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

  const onError = (err: unknown) => setError(err instanceof Error ? err.message : "erreur");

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
      <h1 className="mb-1 text-2xl font-semibold">Évaluation</h1>
      <p className="mb-4 text-sm text-slate-500 dark:text-slate-400">
        Banc d'essai (échantillon stratifié, sondes de contamination, extrapolation) et
        calibration du juge sur jeu annoté (accord humain/machine, seuil suggéré).
      </p>
      {error && <p className="mb-3 rounded bg-red-50 dark:bg-red-950 px-3 py-2 text-sm text-red-700 dark:text-red-400">{error}</p>}

      <div className="mb-6 rounded bg-white dark:bg-slate-900 p-4 shadow">
        <h2 className="mb-3 font-semibold">Banc d'essai</h2>
        {canEdit && (
          <div className="mb-3 flex flex-wrap items-end gap-3">
            <label className="text-sm">
              Chapitres testés
              <input
                type="number"
                min={1}
                max={200}
                className={`${INPUT} w-28`}
                value={sampleSize}
                onChange={(e) => setSampleSize(Number(e.target.value))}
              />
            </label>
            <label className="text-sm">
              Sondes
              <input
                type="number"
                min={0}
                max={50}
                className={`${INPUT} w-28`}
                value={probeSize}
                onChange={(e) => setProbeSize(Number(e.target.value))}
              />
            </label>
            <label className="flex items-center gap-2 pb-2 text-sm">
              <input
                type="checkbox"
                checked={isWitness}
                onChange={(e) => setIsWitness(e.target.checked)}
              />
              Œuvre témoin peu diffusée
            </label>
            <button
              className={`${BTN_PRIMARY} mb-0.5`}
              disabled={startBench.isPending || running}
              onClick={() => startBench.mutate()}
            >
              {running ? "Banc en cours…" : "Lancer le banc"}
            </button>
          </div>
        )}
        {bench.isError && (
          <p className="text-sm text-slate-500 dark:text-slate-400">Aucun banc d'essai terminé pour l'instant.</p>
        )}
        {result && (
          <div>
            <div className="grid grid-cols-2 gap-2 text-sm sm:grid-cols-4">
              <div className="rounded bg-slate-50 dark:bg-slate-800 p-2">
                chapitres : {result.chapters_tested}/{result.total_chapters}
              </div>
              <div className="rounded bg-slate-50 dark:bg-slate-800 p-2">segments : {result.segments_tested}</div>
              <div className="rounded bg-emerald-50 dark:bg-emerald-950 p-2">acceptés : {result.accepted}</div>
              <div className="rounded bg-amber-50 dark:bg-amber-950 p-2">flaggés : {result.flagged}</div>
              <div className="rounded bg-slate-50 dark:bg-slate-800 p-2">réparations : {result.repairs}</div>
              <div className="rounded bg-slate-50 dark:bg-slate-800 p-2">appels LLM : {result.llm_calls}</div>
              <div className="rounded bg-slate-50 dark:bg-slate-800 p-2">
                tokens : {result.input_tokens}/{result.output_tokens}
              </div>
              <div className="rounded bg-slate-50 dark:bg-slate-800 p-2">coût : {result.cost_usd.toFixed(4)} $</div>
            </div>
            <p className="mt-3 text-sm">
              Extrapolation ({result.total_chapters} chapitres) :{" "}
              <strong>{result.est_cost_usd.toFixed(2)} $</strong> ·{" "}
              {Math.round(result.est_duration_s / 60)} min · {result.est_llm_calls} appels LLM.
            </p>
            {result.contamination && (
              <div className="mt-3 rounded border border-slate-200 dark:border-slate-800 p-3 text-sm">
                <h3 className="mb-1 font-medium">
                  Contamination
                  {result.contamination.is_witness && (
                    <span className="ml-2 rounded bg-amber-100 dark:bg-amber-900 px-1.5 py-0.5 text-xs text-amber-800 dark:text-amber-300">
                      témoin
                    </span>
                  )}
                </h3>
                <p>
                  {result.contamination.segments_probed} sondes · chute substituée{" "}
                  {result.contamination.substitution_drop.toFixed(2)} · reconstruction{" "}
                  {(result.contamination.reconstruction_score * 100).toFixed(0)} %
                </p>
                {result.contamination.reconstructed_names.length > 0 && (
                  <p className="text-slate-500 dark:text-slate-400">
                    noms reconstruits : {result.contamination.reconstructed_names.join(", ")}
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
              <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">job #{result.job_id}</p>
            )}
          </div>
        )}
      </div>

      <div className="rounded bg-white dark:bg-slate-900 p-4 shadow">
        <h2 className="mb-3 font-semibold">Calibration du juge</h2>
        <p className="mb-2 text-sm text-slate-500 dark:text-slate-400">
          Jeu annoté JSONL (≥ 30 segments, une ligne par segment :{" "}
          <code>segment_id, human, issues, confidence, checks</code>). Aucun appel LLM : la
          règle opérationnelle est rejouée ; le recalibrage reste manuel.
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
              {runCalibration.isPending ? "Calcul…" : "Calibrer"}
            </button>
          </>
        )}
        {calibration && (
          <div className="mt-3">
            <p className="text-sm">
              Seuil suggéré : <strong>{calibration.suggested_threshold.toFixed(2)}</strong> (opérationnel :{" "}
              {calibration.operational_threshold.toFixed(2)}) · exactitude{" "}
              {calibration.agreement.accuracy.toFixed(3)} · kappa{" "}
              {calibration.agreement.kappa === null
                ? "indéfini"
                : calibration.agreement.kappa.toFixed(3)}
            </p>
            <pre className="mt-2 overflow-auto rounded bg-slate-50 dark:bg-slate-800 p-3 text-xs">
              {calibration.report}
            </pre>
          </div>
        )}
      </div>
    </section>
  );
}
