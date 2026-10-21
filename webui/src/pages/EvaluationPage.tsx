import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useParams } from "react-router-dom";
import { api, type BenchResult, type Calibration, type Job, type WorkDetail } from "../api";
import { useAuth } from "../auth";
import { HelpField, HelpNote, HelpTip } from "../help";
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
      {error && <p className="mb-3 rounded bg-red-50 px-3 py-2 text-sm text-red-700 dark:bg-red-950 dark:text-red-400">{error}</p>}

      <HelpNote topic="eval.bench" className="mb-4">
        <p>
          Cette page sert à mesurer avant de se lancer : le banc d'essai traduit un échantillon
          et en déduit le coût et la durée de l'œuvre entière ; la calibration vérifie que le
          correcteur automatique est d'accord avec un jugement humain.
        </p>
      </HelpNote>

      <div className="mb-6 rounded bg-white p-4 shadow dark:bg-slate-900">
        <h2 className="mb-3 font-semibold">
          Banc d'essai
          <HelpTip topic="stage.bench" />
        </h2>
        {canEdit && (
          <div className="mb-3 flex flex-wrap items-end gap-3">
            <HelpField
              topic="eval.sample"
              label="Chapitres testés"
              hint="Combien de chapitres sont traduits pendant l'essai. Une dizaine donne déjà un ordre de grandeur ; plus c'est élevé, plus l'estimation est fiable (et plus l'essai coûte cher)."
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
              label="Sondes de contamination"
              hint="Test de « triche » : on vérifie si le modèle connaissait déjà l'œuvre (certains livres figurent dans ses données d'entraînement). Un test de plus = une mesure plus fiable."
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
              Œuvre peu diffusée (témoin)
              <HelpTip topic="eval.witness" />
            </label>
            <button
              className={`${BTN_PRIMARY} mb-0.5`}
              disabled={startBench.isPending || running}
              onClick={() => startBench.mutate()}
            >
              {running ? "Banc en cours…" : "Lancer le banc"}
              <HelpTip topic="stage.bench" />
            </button>
          </div>
        )}
        {bench.isError && (
          <p className="text-sm text-slate-500 dark:text-slate-400">Aucun banc d'essai terminé pour l'instant.</p>
        )}
        {result && (
          <div>
            <div className="grid grid-cols-2 gap-2 text-sm sm:grid-cols-4">
              <div className="rounded bg-slate-50 p-2 dark:bg-slate-800">
                chapitres : {result.chapters_tested}/{result.total_chapters}
              </div>
              <div className="rounded bg-slate-50 p-2 dark:bg-slate-800">
                paragraphes : {result.segments_tested}
              </div>
              <div className="rounded bg-emerald-50 p-2 dark:bg-emerald-950">
                retenus : {result.accepted}
              </div>
              <div className="rounded bg-amber-50 p-2 dark:bg-amber-950">à revoir : {result.flagged}</div>
              <div className="rounded bg-slate-50 p-2 dark:bg-slate-800">
                réparations : {result.repairs}
              </div>
              <div className="rounded bg-slate-50 p-2 dark:bg-slate-800">
                appels au modèle : {result.llm_calls}
              </div>
              <div className="rounded bg-slate-50 p-2 dark:bg-slate-800">
                mots traités : {result.input_tokens}/{result.output_tokens}
              </div>
              <div className="rounded bg-slate-50 p-2 dark:bg-slate-800">
                coût : {result.cost_usd.toFixed(4)} $
              </div>
            </div>
            <p className="mt-3 text-sm">
              Extrapolation pour les {result.total_chapters} chapitres :{" "}
              <strong>{result.est_cost_usd.toFixed(2)} $</strong> ·{" "}
              {Math.round(result.est_duration_s / 60)} min · {result.est_llm_calls} appels au
              modèle.
            </p>
            {result.contamination && (
              <div className="mt-3 rounded border border-slate-200 p-3 text-sm dark:border-slate-800">
                <h3 className="mb-1 font-medium">
                  Contamination (le modèle connaissait-il déjà l'œuvre ?)
                  <HelpTip topic="eval.contamination" />
                  {result.contamination.is_witness && (
                    <span className="ml-2 rounded bg-amber-100 px-1.5 py-0.5 text-xs text-amber-800 dark:bg-amber-900 dark:text-amber-300">
                      témoin
                    </span>
                  )}
                </h3>
                <p>
                  {result.contamination.segments_probed} sondes · chute de qualité{" "}
                  {result.contamination.substitution_drop.toFixed(2)} · reconstitution{" "}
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
              <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">tâche #{result.job_id}</p>
            )}
          </div>
        )}
      </div>

      <div className="rounded bg-white p-4 shadow dark:bg-slate-900">
        <h2 className="mb-3 font-semibold">
          Calibration du correcteur
          <HelpTip topic="eval.calibration" />
        </h2>
        <p className="mb-2 text-sm text-slate-500 dark:text-slate-400">
          On compare les verdicts du correcteur automatique à des jugements humains sur un même
          échantillon, pour vérifier qu'ils sont d'accord. L'outil calcule le seuil de note à
          partir duquel un paragraphe doit être signalé.
        </p>
        <p className="mb-2 text-xs text-slate-500 dark:text-slate-400">
          Format attendu : un JSONL, c'est-à-dire un paragraphe par ligne, chaque ligne étant un
          objet JSON avec les champs <code>segment_id</code>, <code>human</code> (verdict
          humain), <code>issues</code>, <code>confidence</code> et <code>checks</code> (au moins
          30 lignes). Aucun appel au modèle n'est fait : la règle existante est rejouée, et le
          recalibrage reste une décision humaine.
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
              Seuil de signalement suggéré : <strong>{calibration.suggested_threshold.toFixed(2)}</strong>{" "}
              (seuil en usage : {calibration.operational_threshold.toFixed(2)}) · concordance{" "}
              {calibration.agreement.accuracy.toFixed(3)} · accord (kappa){" "}
              {calibration.agreement.kappa === null
                ? "indéfini"
                : calibration.agreement.kappa.toFixed(3)}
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
