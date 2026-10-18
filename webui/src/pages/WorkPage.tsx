import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, type Job, type WorkDetail } from "../api";
import { useAuth } from "../auth";
import { useWorkEvents } from "./DashboardPage";

const STAGES: { key: string; label: string; consequence: string }[] = [
  { key: "ingest", label: "Ingestion", consequence: "Ré-ingérer le fichier source." },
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

function statusClass(status: string): string {
  if (status === "done") return "bg-emerald-100 text-emerald-800";
  if (status === "running") return "bg-blue-100 text-blue-800";
  if (status === "paused") return "bg-amber-100 text-amber-800";
  if (status === "failed") return "bg-red-100 text-red-800";
  return "bg-slate-100 text-slate-600";
}

const BTN =
  "rounded border border-slate-300 px-2 py-1 text-xs hover:bg-slate-100 disabled:opacity-40";
const BTN_PRIMARY = "rounded bg-slate-900 px-2 py-1 text-xs text-white hover:bg-slate-700";

export function WorkPage() {
  const { workId = "" } = useParams();
  const { hasRole } = useAuth();
  const canEdit = hasRole("editor");
  const queryClient = useQueryClient();
  const [error, setError] = useState<string | null>(null);
  const [temporal, setTemporal] = useState(false);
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

  if (work.isLoading) {
    return <p className="text-slate-500">Chargement…</p>;
  }
  if (work.isError || !work.data) {
    return <p className="text-red-700">Œuvre introuvable.</p>;
  }

  const detail = work.data;
  const latestByStage = new Map(detail.jobs.map((j) => [j.stage, j]));

  function launch(stageKey: string) {
    const params: Record<string, unknown> = {};
    if (stageKey === "translate" && temporal) {
      params.temporal = true;
    }
    createJob.mutate({ stage: stageKey, params });
  }

  function relaunch(job: Job) {
    const stage = STAGES.find((s) => s.key === job.stage);
    const warning = stage?.consequence ?? "";
    if (window.confirm(`Relancer l'étape « ${stage?.label ?? job.stage} » ?\n\n${warning}`)) {
      act.mutate({ jobId: job.id, action: "rerun", force: false });
    }
  }

  return (
    <section>
      <div className="mb-1 flex items-center gap-3">
        <h1 className="text-2xl font-semibold">{detail.title}</h1>
        <Link
          className="rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100"
          to={`/works/${workId}/bible`}
        >
          Bible
        </Link>
        <Link
          className="rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100"
          to={`/works/${workId}/review`}
        >
          Relecture
        </Link>
        <Link
          className="rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100"
          to={`/works/${workId}/audit`}
        >
          Audit
        </Link>
        <Link
          className="ml-auto rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100"
          to={`/works/${workId}/export`}
        >
          Export
        </Link>
      </div>
      <p className="mb-4 text-sm text-slate-500">
        {detail.id} · {detail.source_language} → {detail.target_language} ·{" "}
        {detail.chapter_count} chapitres · bible {detail.bible_version ? `v${detail.bible_version}` : "—"} ·{" "}
        {detail.cost_usd.toFixed(4)} $
      </p>
      {error && <p className="mb-3 rounded bg-red-50 px-3 py-2 text-sm text-red-700">{error}</p>}

      <div className="mb-6 rounded bg-white p-4 shadow">
        <div className="mb-3 flex items-center gap-3">
          <h2 className="font-semibold">Étapes</h2>
          {canEdit && (
            <label className="ml-auto flex items-center gap-2 text-xs text-slate-600">
              <input
                type="checkbox"
                checked={temporal}
                onChange={(e) => setTemporal(e.target.checked)}
              />
              Traduction via Temporal (durable)
            </label>
          )}
        </div>
        <ol className="space-y-3">
          {STAGES.map(({ key, label }) => {
            const job = latestByStage.get(key);
            const status = job?.status ?? "none";
            return (
              <li key={key} className="flex flex-wrap items-center gap-3 border-b border-slate-100 pb-3">
                <span className="w-32 font-medium">{label}</span>
                <span className={`rounded px-2 py-0.5 text-xs ${statusClass(status)}`}>
                  {STATUS_LABEL[status] ?? status}
                </span>
                {job?.error && <span className="text-xs text-red-700">{job.error}</span>}
                {job?.result && (
                  <span className="text-xs text-slate-500">
                    {Object.entries(job.result)
                      .filter(([k]) => k !== "work_id")
                      .map(([k, v]) => `${k}: ${String(v)}`)
                      .join(" · ")}
                  </span>
                )}
                {canEdit && (
                  <span className="ml-auto flex gap-2">
                    {(status === "none" || status === "failed" || status === "canceled") && (
                      <button className={BTN_PRIMARY} onClick={() => launch(key)}>
                        Lancer
                      </button>
                    )}
                    {status === "done" && job && (
                      <button className={BTN} onClick={() => relaunch(job)}>
                        Relancer…
                      </button>
                    )}
                    {status === "running" && job && (
                      <>
                        <button className={BTN} onClick={() => act.mutate({ jobId: job.id, action: "pause" })}>
                          Pause
                        </button>
                        <button className={BTN} onClick={() => act.mutate({ jobId: job.id, action: "stop" })}>
                          Arrêter
                        </button>
                      </>
                    )}
                    {status === "paused" && job && (
                      <>
                        <button className={BTN} onClick={() => act.mutate({ jobId: job.id, action: "resume" })}>
                          Reprise
                        </button>
                        <button className={BTN} onClick={() => act.mutate({ jobId: job.id, action: "stop" })}>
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

      <div className="rounded bg-white p-4 shadow">
        <h2 className="mb-3 font-semibold">Historique des jobs</h2>
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-slate-200 text-left text-slate-500">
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
              <tr key={job.id} className="border-b border-slate-100">
                <td className="p-2">{job.id}</td>
                <td className="p-2">{job.stage}</td>
                <td className="p-2">
                  <span className={`rounded px-2 py-0.5 text-xs ${statusClass(job.status)}`}>
                    {STATUS_LABEL[job.status] ?? job.status}
                  </span>
                </td>
                <td className="p-2">{job.triggered_by ?? "—"}</td>
                <td className="p-2 text-xs text-slate-500">
                  {job.started_at ? new Date(job.started_at).toLocaleString("fr-FR") : "—"}
                </td>
                <td className="p-2 text-xs text-slate-500">
                  {job.finished_at ? new Date(job.finished_at).toLocaleString("fr-FR") : "—"}
                </td>
                <td className="p-2 text-xs text-slate-500">
                  {job.error ?? (job.result ? JSON.stringify(job.result) : "—")}
                </td>
              </tr>
            ))}
            {detail.jobs.length === 0 && (
              <tr>
                <td colSpan={7} className="p-4 text-center text-slate-500">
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
