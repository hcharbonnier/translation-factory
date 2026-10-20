import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  api,
  type Job,
  type JobProgress,
  type WorkArchive,
  type WorkDetail,
  type WorkPurge,
} from "../api";
import { useAuth } from "../auth";
import { BudgetBadge, useWorkEvents } from "./DashboardPage";

const STAGES: { key: string; label: string; consequence: string }[] = [
  {
    key: "ingest",
    label: "Ingestion",
    consequence:
      "Ré-ingérer le fichier source (source enregistrée de l'œuvre) : remplace l'IR — chapitres/segments recréés, traductions et QA des segments supprimées.",
  },
  {
    key: "prepass",
    label: "Pré-passe",
    consequence:
      "Relancer la pré-passe crée une nouvelle version de bible → invalidation en cascade des segments dépendants.",
  },
  {
    key: "translate",
    label: "Traduction",
    consequence:
      "Relancer la traduction ne traite que les segments stale ou forcés (force = nouvelles tentatives).",
  },
  { key: "audit", label: "Audit", consequence: "Relancer l'audit de cohérence (lecture seule)." },
  {
    key: "bench",
    label: "Banc d'essai",
    consequence: "Relancer le banc d'essai (consomme du LLM : échantillon + sondes).",
  },
  { key: "export", label: "Export", consequence: "Regénérer l'EPUB et le JSONL." },
];

const STATUS_LABEL: Record<string, string> = {
  none: "non lancée",
  pending: "en attente",
  running: "en cours",
  paused: "en pause",
  done: "terminée",
  failed: "échec",
  canceled: "arrêtée",
};

/** Libellés des phases de progression (`jobs.progress.phase`, W6 fine). */
const PHASE_LABELS: Record<string, string> = {
  parsing: "analyse",
  building: "construction",
  saving: "enregistrement",
  done: "terminé",
};

function statusClass(status: string): string {
  if (status === "done") return "bg-emerald-100 dark:bg-emerald-900 text-emerald-800 dark:text-emerald-300";
  if (status === "running") return "bg-blue-100 dark:bg-blue-900 text-blue-800 dark:text-blue-300";
  if (status === "paused") return "bg-amber-100 dark:bg-amber-900 text-amber-800 dark:text-amber-300";
  if (status === "failed") return "bg-red-100 dark:bg-red-900 text-red-800 dark:text-red-300";
  return "bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300";
}

const BTN =
  "rounded border border-slate-300 dark:border-slate-700 px-2 py-1 text-xs hover:bg-slate-100 dark:hover:bg-slate-800 disabled:opacity-40";
const BTN_PRIMARY = "rounded bg-slate-900 dark:bg-slate-100 px-2 py-1 text-xs text-white dark:text-slate-900 hover:bg-slate-700 dark:hover:bg-white";
const BTN_DANGER = "rounded border border-red-300 dark:border-red-800 px-2 py-1 text-xs text-red-700 dark:text-red-400 hover:bg-red-50 dark:hover:bg-red-950";
const INPUT = "rounded border border-slate-300 dark:border-slate-700 px-2 py-1 text-xs";

function parseChapters(raw: string): number[] | undefined {
  const values = raw
    .split(",")
    .map((s) => Number(s.trim()))
    .filter((n) => Number.isFinite(n) && n > 0);
  return values.length > 0 ? values : undefined;
}

/** Barre de progression d'un job (W6) : `{phase, current, total, message}`. */
function JobProgressBar({ progress }: { progress: JobProgress }) {
  const { phase, current, total, message } = progress;
  const ratio =
    typeof current === "number" && typeof total === "number" && total > 0
      ? Math.min(1, current / total)
      : null;
  return (
    <div className="flex min-w-44 flex-col gap-1">
      {ratio !== null && (
        <div className="h-2 w-44 rounded bg-slate-100 dark:bg-slate-800">
          <div
            className="h-2 rounded bg-blue-500 transition-all"
            style={{ width: `${Math.round(ratio * 100)}%` }}
          />
        </div>
      )}
      <span className="text-xs text-slate-500 dark:text-slate-400">
        {phase ? `${PHASE_LABELS[phase] ?? phase} ` : ""}
        {typeof current === "number" && typeof total === "number" ? `${current}/${total}` : ""}
        {message ? ` · ${message}` : ""}
      </span>
    </div>
  );
}

export function WorkPage() {
  const { workId = "" } = useParams();
  const { hasRole } = useAuth();
  const navigate = useNavigate();
  const canEdit = hasRole("editor");
  const queryClient = useQueryClient();
  const [error, setError] = useState<string | null>(null);
  const [showOptions, setShowOptions] = useState(false);
  const [temporal, setTemporal] = useState(false);
  const [prepassConcurrency, setPrepassConcurrency] = useState("");
  const [prepassChapters, setPrepassChapters] = useState("");
  const [translateForce, setTranslateForce] = useState(false);
  const [onlyChapters, setOnlyChapters] = useState("");
  const [glossary, setGlossary] = useState(true);
  const [outputDir, setOutputDir] = useState("");
  useWorkEvents(workId);

  const work = useQuery({
    queryKey: ["work", workId],
    queryFn: () => api<WorkDetail>(`/works/${workId}`),
  });

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ["work", workId] });
    void queryClient.invalidateQueries({ queryKey: ["works"] });
  };

  const onError = (err: unknown) => setError(err instanceof Error ? err.message : "erreur");

  const createJob = useMutation({
    mutationFn: (input: { stage: string; params?: Record<string, unknown> }) =>
      api<Job>(`/works/${workId}/jobs`, {
        method: "POST",
        body: JSON.stringify({ stage: input.stage, params: input.params ?? {} }),
      }),
    onSuccess: () => {
      setError(null);
      invalidate();
    },
    onError,
  });

  const act = useMutation({
    mutationFn: (input: { jobId: number; action: string; force?: boolean }) =>
      api<Job>(`/jobs/${input.jobId}/${input.action}`, {
        method: "POST",
        body: JSON.stringify({ force: input.force ?? false }),
      }),
    onSuccess: () => {
      setError(null);
      invalidate();
    },
    onError,
  });

  const archive = useMutation({
    mutationFn: () =>
      api<WorkArchive>(`/works/${workId}`, {
        method: "DELETE",
      }),
    onSuccess: () => {
      setError(null);
      invalidate();
    },
    onError,
  });

  // Suppression définitive (œuvre archivée uniquement) : purge complète en base.
  const purge = useMutation({
    mutationFn: () =>
      api<WorkPurge>(`/works/${workId}/purge`, {
        method: "DELETE",
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["works"] });
      navigate("/");
    },
    onError,
  });

  if (work.isLoading) {
    return <p className="text-slate-500 dark:text-slate-400">Chargement…</p>;
  }
  if (work.isError || !work.data) {
    return <p className="text-red-700 dark:text-red-400">Œuvre introuvable.</p>;
  }

  const detail = work.data;
  const latestByStage = new Map(detail.jobs.map((j) => [j.stage, j]));
  const archived = detail.archived_at !== null;

  function paramsFor(stageKey: string): Record<string, unknown> {
    const params: Record<string, unknown> = {};
    if (stageKey === "prepass") {
      const concurrency = Number(prepassConcurrency);
      if (Number.isFinite(concurrency) && concurrency > 0) {
        params.concurrency = concurrency;
      }
      const chapters = parseChapters(prepassChapters);
      if (chapters) {
        params.chapters = chapters;
      }
    }
    if (stageKey === "translate") {
      if (temporal) {
        params.temporal = true;
      }
      if (translateForce) {
        params.force = true;
      }
      const chapters = parseChapters(onlyChapters);
      if (chapters) {
        params.only_chapters = chapters;
      }
    }
    if (stageKey === "export") {
      params.glossary = glossary;
      if (outputDir.trim()) {
        params.output_dir = outputDir.trim();
      }
    }
    return params;
  }

  function launch(stageKey: string) {
    if (stageKey === "bench") {
      navigate(`/works/${workId}/eval`);
      return;
    }
    const stage = STAGES.find((s) => s.key === stageKey);
    if (stageKey === "ingest") {
      // Seule étape destructrice au lancement : avertissement avant exécution.
      if (!window.confirm(`Lancer l'étape « ${stage?.label ?? stageKey} » ?\n\n${stage?.consequence ?? ""}`)) {
        return;
      }
    }
    createJob.mutate({ stage: stageKey, params: paramsFor(stageKey) });
  }

  function relaunch(job: Job) {
    const stage = STAGES.find((s) => s.key === job.stage);
    const warning = stage?.consequence ?? "";
    if (window.confirm(`Relancer l'étape « ${stage?.label ?? job.stage} » ?\n\n${warning}`)) {
      act.mutate({ jobId: job.id, action: "rerun", force: false });
    }
  }

  function archiveWork() {
    const warning = [
      "Archiver cette œuvre ?",
      "",
      "- plus aucune étape ne sera déclenchable",
      "- le fichier source sera copié dans le répertoire d'archivage",
      "- les données restent consultables (provenance intacte)",
      "- un job actif interdit l'archivage",
    ].join("\n");
    if (window.confirm(warning)) {
      archive.mutate();
    }
  }

  function purgeWork() {
    const warning = [
      "Supprimer définitivement cette œuvre archivée ?",
      "",
      "- IRRÉVERSIBLE : IR, traductions, QA, bible, résumés et jobs supprimés",
      "- conservés : journal d'audit et journal de coût (appels LLM)",
      "- les fichiers (source archivée) restent sur le disque",
    ].join("\n");
    if (window.confirm(warning)) {
      purge.mutate();
    }
  }

  return (
    <section>
      <div className="mb-1 flex flex-wrap items-center gap-3">
        <h1 className="text-2xl font-semibold">{detail.title}</h1>
        {archived && (
          <span className="rounded bg-slate-200 dark:bg-slate-700 px-2 py-1 text-xs text-slate-600 dark:text-slate-300">archivée</span>
        )}
        <Link
          className="rounded border border-slate-300 dark:border-slate-700 px-3 py-1.5 text-sm hover:bg-slate-100 dark:hover:bg-slate-800"
          to={`/works/${workId}/bible`}
        >
          Bible
        </Link>
        <Link
          className="rounded border border-slate-300 dark:border-slate-700 px-3 py-1.5 text-sm hover:bg-slate-100 dark:hover:bg-slate-800"
          to={`/works/${workId}/review`}
        >
          Relecture
        </Link>
        <Link
          className="rounded border border-slate-300 dark:border-slate-700 px-3 py-1.5 text-sm hover:bg-slate-100 dark:hover:bg-slate-800"
          to={`/works/${workId}/audit`}
        >
          Audit
        </Link>
        <Link
          className="rounded border border-slate-300 dark:border-slate-700 px-3 py-1.5 text-sm hover:bg-slate-100 dark:hover:bg-slate-800"
          to={`/works/${workId}/eval`}
        >
          Évaluation
        </Link>
        <Link
          className="rounded border border-slate-300 dark:border-slate-700 px-3 py-1.5 text-sm hover:bg-slate-100 dark:hover:bg-slate-800"
          to={`/works/${workId}/provenance`}
        >
          Provenance
        </Link>
        <Link
          className="rounded border border-slate-300 dark:border-slate-700 px-3 py-1.5 text-sm hover:bg-slate-100 dark:hover:bg-slate-800"
          to={`/works/${workId}/export`}
        >
          Export
        </Link>
        <span className="ml-auto">
          <BudgetBadge />
        </span>
      </div>
      <p className="mb-4 text-sm text-slate-500 dark:text-slate-400">
        {detail.id} · {detail.source_language} → {detail.target_language} ·{" "}
        {detail.chapter_count} chapitres · bible {detail.bible_version ? `v${detail.bible_version}` : "—"} ·{" "}
        {detail.cost_usd.toFixed(4)} $
      </p>
      {error && <p className="mb-3 rounded bg-red-50 dark:bg-red-950 px-3 py-2 text-sm text-red-700 dark:text-red-400">{error}</p>}

      <div className="mb-6 rounded bg-white dark:bg-slate-900 p-4 shadow">
        <div className="mb-3 flex flex-wrap items-center gap-3">
          <h2 className="font-semibold">Étapes</h2>
          {canEdit && (
            <>
              <button
                className="ml-auto text-xs text-blue-700 dark:text-blue-400 hover:underline"
                onClick={() => setShowOptions(!showOptions)}
              >
                {showOptions ? "Masquer les options" : "Options avancées…"}
              </button>
              {archived ? (
                <>
                  <span className="text-xs text-slate-500 dark:text-slate-400">œuvre archivée</span>
                  <button className={BTN_DANGER} onClick={purgeWork} disabled={purge.isPending}>
                    {purge.isPending ? "Suppression…" : "Supprimer…"}
                  </button>
                </>
              ) : (
                <button className={BTN_DANGER} onClick={archiveWork}>
                  Archiver…
                </button>
              )}
            </>
          )}
        </div>

        {canEdit && showOptions && (
          <div className="mb-4 grid gap-3 rounded border border-slate-200 dark:border-slate-800 p-3 text-xs sm:grid-cols-3">
            <div className="space-y-1">
              <div className="font-semibold text-slate-600 dark:text-slate-300">Pré-passe</div>
              <label className="block">
                Concurrency
                <input
                  className={`${INPUT} ml-2 w-16`}
                  value={prepassConcurrency}
                  onChange={(e) => setPrepassConcurrency(e.target.value)}
                  placeholder="défaut"
                />
              </label>
              <label className="block">
                Chapitres
                <input
                  className={`${INPUT} ml-2 w-32`}
                  value={prepassChapters}
                  onChange={(e) => setPrepassChapters(e.target.value)}
                  placeholder="1,2,5 ou tous"
                />
              </label>
            </div>
            <div className="space-y-1">
              <div className="font-semibold text-slate-600 dark:text-slate-300">Traduction</div>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={temporal}
                  onChange={(e) => setTemporal(e.target.checked)}
                />
                via Temporal (durable)
              </label>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={translateForce}
                  onChange={(e) => setTranslateForce(e.target.checked)}
                />
                force (nouvelles tentatives)
              </label>
              <label className="block">
                Chapitres
                <input
                  className={`${INPUT} ml-2 w-32`}
                  value={onlyChapters}
                  onChange={(e) => setOnlyChapters(e.target.value)}
                  placeholder="tous si vide"
                />
              </label>
            </div>
            <div className="space-y-1">
              <div className="font-semibold text-slate-600 dark:text-slate-300">Export</div>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={glossary}
                  onChange={(e) => setGlossary(e.target.checked)}
                />
                glossaire en annexe
              </label>
              <label className="block">
                Répertoire (relatif aux artefacts)
                <input
                  className={`${INPUT} ml-2 w-32`}
                  value={outputDir}
                  onChange={(e) => setOutputDir(e.target.value)}
                  placeholder="export"
                />
              </label>
            </div>
          </div>
        )}

        <ol className="space-y-3">
          {STAGES.map(({ key, label }) => {
            const job = latestByStage.get(key);
            const status = job?.status ?? "none";
            return (
              <li key={key} className="flex flex-wrap items-center gap-3 border-b border-slate-100 dark:border-slate-800 pb-3">
                <span className="w-32 font-medium">{label}</span>
                <span className={`rounded px-2 py-0.5 text-xs ${statusClass(status)}`}>
                  {STATUS_LABEL[status] ?? status}
                </span>
                {job?.progress && (status === "running" || status === "paused") && (
                  <JobProgressBar progress={job.progress} />
                )}
                {job?.error && <span className="text-xs text-red-700 dark:text-red-400">{job.error}</span>}
                {job?.result && (
                  <span className="text-xs text-slate-500 dark:text-slate-400">
                    {Object.entries(job.result)
                      .filter(([k]) => k !== "work_id")
                      .slice(0, 4)
                      .map(([k, v]) => `${k}: ${String(v)}`)
                      .join(" · ")}
                  </span>
                )}
                {canEdit && (
                  <span className="ml-auto flex gap-2">
                    {(status === "none" || status === "failed" || status === "canceled") && (
                      <button className={BTN_PRIMARY} onClick={() => launch(key)} disabled={archived && key !== "bench"}>
                        {key === "bench" ? "Ouvrir…" : "Lancer"}
                      </button>
                    )}
                    {status === "done" && job && (
                      <button className={BTN} onClick={() => relaunch(job)} disabled={archived}>
                        Relancer…
                      </button>
                    )}
                    {status === "running" && job && (
                      <>
                        <button
                          className={BTN}
                          title="Pause : l'unité de travail en cours va à son terme, puis l'étape se suspend."
                          onClick={() => act.mutate({ jobId: job.id, action: "pause" })}
                        >
                          Pause
                        </button>
                        <button
                          className={BTN}
                          title="Arrêt : les requêtes LLM en cours sont abandonnées et rien n'est relancé."
                          onClick={() => act.mutate({ jobId: job.id, action: "stop" })}
                        >
                          Arrêter
                        </button>
                      </>
                    )}
                    {status === "paused" && job && (
                      <>
                        <button className={BTN} onClick={() => act.mutate({ jobId: job.id, action: "resume" })}>
                          Reprise
                        </button>
                        <button
                          className={BTN}
                          title="Arrêt : les requêtes LLM en cours sont abandonnées et rien n'est relancé."
                          onClick={() => act.mutate({ jobId: job.id, action: "stop" })}
                        >
                          Arrêter
                        </button>
                      </>
                    )}
                  </span>
                )}
              </li>
            );
          })}
        </ol>
      </div>

      <div className="rounded bg-white dark:bg-slate-900 p-4 shadow">
        <h2 className="mb-3 font-semibold">Historique des jobs</h2>
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-slate-200 dark:border-slate-800 text-left text-slate-500 dark:text-slate-400">
              <th className="p-2">#</th>
              <th className="p-2">Étape</th>
              <th className="p-2">Statut</th>
              <th className="p-2">Par</th>
              <th className="p-2">Début</th>
              <th className="p-2">Fin</th>
              <th className="p-2">Résultat / erreur</th>
            </tr>
          </thead>
          <tbody>
            {[...detail.jobs].reverse().map((job) => (
              <tr key={job.id} className="border-b border-slate-100 dark:border-slate-800">
                <td className="p-2">{job.id}</td>
                <td className="p-2">{job.stage}</td>
                <td className="p-2">
                  <span className={`rounded px-2 py-0.5 text-xs ${statusClass(job.status)}`}>
                    {STATUS_LABEL[job.status] ?? job.status}
                  </span>
                </td>
                <td className="p-2">{job.triggered_by ?? "—"}</td>
                <td className="p-2 text-xs text-slate-500 dark:text-slate-400">
                  {job.started_at ? new Date(job.started_at).toLocaleString("fr-FR") : "—"}
                </td>
                <td className="p-2 text-xs text-slate-500 dark:text-slate-400">
                  {job.finished_at ? new Date(job.finished_at).toLocaleString("fr-FR") : "—"}
                </td>
                <td className="p-2 text-xs text-slate-500 dark:text-slate-400">
                  {job.status === "running" || job.status === "paused" ? (
                    job.progress ? (
                      <JobProgressBar progress={job.progress} />
                    ) : (
                      "…"
                    )
                  ) : (
                    (job.error ?? (job.result ? JSON.stringify(job.result) : "—"))
                  )}
                </td>
              </tr>
            ))}
            {detail.jobs.length === 0 && (
              <tr>
                <td colSpan={7} className="p-4 text-center text-slate-500 dark:text-slate-400">
                  Aucun job pour l'instant.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </section>
  );
}
