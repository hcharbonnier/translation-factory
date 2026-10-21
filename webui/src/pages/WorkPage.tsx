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
import { ErrorNote, HelpNote, HelpTip, Term, useConfirm, useSimpleMode, useT, type LabelKey } from "../help";
import { BudgetBadge, useWorkEvents } from "./DashboardPage";

const STAGES: {
  key: string;
  labelKey: LabelKey;
  topic: string;
  /** Explication courte affichée en mode guidé. */
  what: string;
  consequence: string;
}[] = [
  {
    key: "ingest",
    labelKey: "stage.ingest",
    topic: "stage.ingest",
    what: "Lit le fichier source et le découpe en chapitres et paragraphes.",
    consequence:
      "Ré-ingérer le fichier source (source enregistrée de l'œuvre) : remplace l'IR — chapitres/segments recréés, traductions et QA des segments supprimées.",
  },
  {
    key: "prepass",
    labelKey: "stage.prepass",
    topic: "stage.prepass",
    what: "Analyse l'œuvre et fixe la façon de traduire chaque nom et chaque terme.",
    consequence:
      "Relancer la pré-passe crée une nouvelle version de bible → invalidation en cascade des segments dépendants.",
  },
  {
    key: "translate",
    labelKey: "stage.translate",
    topic: "stage.translate",
    what: "Traduit chaque paragraphe dans la langue cible, en tenant compte du vocabulaire.",
    consequence:
      "Relancer la traduction ne traite que les segments stale ou forcés (force = nouvelles tentatives).",
  },
  {
    key: "audit",
    labelKey: "stage.audit",
    topic: "stage.audit",
    what: "Relit l'œuvre entière et signale les incohérences (noms, tutoiement, variantes).",
    consequence: "Relancer l'audit de cohérence (lecture seule).",
  },
  {
    key: "bench",
    labelKey: "stage.bench",
    topic: "stage.bench",
    what: "Traduit un échantillon pour estimer le coût et la durée du projet.",
    consequence: "Relancer le banc d'essai (consomme du LLM : échantillon + sondes).",
  },
  {
    key: "export",
    labelKey: "stage.export",
    topic: "stage.export",
    what: "Produit le livre final (EPUB) et le fichier bilingue (JSONL).",
    consequence: "Regénérer l'EPUB et le JSONL.",
  },
];

const STATUS_KEY: Record<string, LabelKey> = {
  none: "status.none",
  pending: "status.pending",
  running: "status.running",
  paused: "status.paused",
  done: "status.done",
  failed: "status.failed",
  canceled: "status.canceled",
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
  const t = useT();
  const { simple } = useSimpleMode();
  const confirm = useConfirm();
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
    return (
      <ErrorNote hint="Vérifiez le lien, ou revenez à la liste de vos œuvres.">
        Œuvre introuvable.
      </ErrorNote>
    );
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

  async function launch(stageKey: string) {
    if (stageKey === "bench") {
      navigate(`/works/${workId}/eval`);
      return;
    }
    const stage = STAGES.find((s) => s.key === stageKey);
    if (stageKey === "ingest") {
      // Seule étape destructrice au lancement : avertissement avant exécution.
      const ok = await confirm({
        title: `Lancer « ${t(stage?.labelKey ?? "stage.ingest")} » ?`,
        message: stage?.what,
        topic: "stage.ingest",
        consequences: [stage?.consequence ?? ""],
        confirmLabel: "Lancer",
      });
      if (!ok) {
        return;
      }
    }
    createJob.mutate({ stage: stageKey, params: paramsFor(stageKey) });
  }

  async function relaunch(job: Job) {
    const stage = STAGES.find((s) => s.key === job.stage);
    const ok = await confirm({
      title: `Relancer « ${stage ? t(stage.labelKey) : job.stage} » ?`,
      message: stage?.what,
      topic: "job.rerun",
      consequences: [stage?.consequence ?? ""],
      confirmLabel: "Relancer",
    });
    if (ok) {
      act.mutate({ jobId: job.id, action: "rerun", force: false });
    }
  }

  async function archiveWork() {
    const ok = await confirm({
      title: "Archiver cette œuvre ?",
      message: "L'œuvre reste consultable, mais aucune étape ne pourra plus être lancée.",
      topic: "work.archive",
      consequences: [
        "plus aucune étape ne sera déclenchable",
        "le fichier source sera copié dans le répertoire d'archivage",
        "les données restent consultables (provenance intacte)",
        "un job actif interdit l'archivage",
      ],
      confirmLabel: "Archiver",
    });
    if (ok) {
      archive.mutate();
    }
  }

  async function purgeWork() {
    const ok = await confirm({
      title: "Supprimer définitivement cette œuvre archivée ?",
      message: "Cette action est irréversible.",
      topic: "work.purge",
      consequences: [
        "IRRÉVERSIBLE : IR, traductions, QA, bible, résumés et jobs supprimés",
        "conservés : journal d'audit et journal de coût (appels LLM)",
        "les fichiers (source archivée) restent sur le disque",
      ],
      confirmLabel: "Supprimer définitivement",
      danger: true,
    });
    if (ok) {
      purge.mutate();
    }
  }

  return (
    <section>
      <div className="mb-1 flex flex-wrap items-center gap-3">
        <h1 className="text-2xl font-semibold">{detail.title}</h1>
        {archived && (
          <span className="rounded bg-slate-200 px-2 py-1 text-xs text-slate-600 dark:bg-slate-700 dark:text-slate-300">archivée</span>
        )}
        <Link
          className="rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
          to={`/works/${workId}/bible`}
        >
          Vocabulaire
          <HelpTip topic="bible" />
        </Link>
        <Link
          className="rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
          to={`/works/${workId}/review`}
        >
          Relecture
          <HelpTip topic="review" />
        </Link>
        <Link
          className="rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
          to={`/works/${workId}/audit`}
        >
          Audit
          <HelpTip topic="audit" />
        </Link>
        <Link
          className="rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
          to={`/works/${workId}/eval`}
        >
          Évaluation
          <HelpTip topic="stage.bench" />
        </Link>
        <Link
          className="rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
          to={`/works/${workId}/provenance`}
        >
          Provenance
          <HelpTip topic="prov.runs" />
        </Link>
        <Link
          className="rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
          to={`/works/${workId}/export`}
        >
          Export
          <HelpTip topic="stage.export" />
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
      {error && (
        <ErrorNote className="mb-3" hint="Vérifiez l'état de l'étape, puis réessayez.">
          {error}
        </ErrorNote>
      )}

      <HelpNote topic="pipeline" className="mb-4">
        <p>
          Les six étapes se lancent depuis cette page, dans l'ordre. Une étape déjà terminée peut
          être refaite : l'application vous explique alors ce que cela implique avant de lancer.
        </p>
      </HelpNote>

      <div className="mb-6 rounded bg-white p-4 shadow dark:bg-slate-900">
        <div className="mb-3 flex flex-wrap items-center gap-3">
          <h2 className="font-semibold">{t("hud.steps")}</h2>
          {canEdit && (
            <>
              <button
                className="ml-auto text-xs text-blue-700 hover:underline dark:text-blue-400"
                onClick={() => setShowOptions(!showOptions)}
              >
                {showOptions ? "Masquer les options" : `${t("hud.options")}…`}
                <HelpTip topic="options.advanced" />
              </button>
              {archived ? (
                <>
                  <span className="text-xs text-slate-500 dark:text-slate-400">œuvre archivée</span>
                  <button className={BTN_DANGER} onClick={() => void purgeWork()} disabled={purge.isPending}>
                    {purge.isPending ? "Suppression…" : "Supprimer…"}
                  </button>
                </>
              ) : (
                <button className={BTN_DANGER} onClick={() => void archiveWork()}>
                  Archiver…
                </button>
              )}
            </>
          )}
        </div>

        {canEdit && showOptions && (
          <div className="mb-4 grid gap-4 rounded border border-slate-200 p-3 text-xs dark:border-slate-800">
            <div className="space-y-2">
              <div className="font-semibold text-slate-600 dark:text-slate-300">
                {t("stage.prepass")}
                <HelpTip topic="stage.prepass" />
              </div>
              <label className="block">
                Nombre de chapitres traités en même temps
                <HelpTip topic="term.concurrency" />
                <input
                  className={`${INPUT} ml-2 w-16`}
                  value={prepassConcurrency}
                  onChange={(e) => setPrepassConcurrency(e.target.value)}
                  placeholder="défaut"
                />
                <span className="mt-1 block text-slate-500 dark:text-slate-400">
                  Laissez vide pour le réglage par défaut. Plus de chapitres en même temps = plus
                  rapide, mais plus d'appels simultanés au service de traduction.
                </span>
              </label>
              <label className="block">
                Chapitres à traiter
                <HelpTip topic="stage.prepass" />
                <input
                  className={`${INPUT} ml-2 w-32`}
                  value={prepassChapters}
                  onChange={(e) => setPrepassChapters(e.target.value)}
                  placeholder="1,2,5 ou tous"
                />
                <span className="mt-1 block text-slate-500 dark:text-slate-400">
                  Liste de numéros séparés par des virgules (ex. 1,2,5). Vide = toute l'œuvre.
                </span>
              </label>
            </div>
            <div className="space-y-2">
              <div className="font-semibold text-slate-600 dark:text-slate-300">
                {t("stage.translate")}
                <HelpTip topic="stage.translate" />
              </div>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={temporal}
                  onChange={(e) => setTemporal(e.target.checked)}
                />
                Mode <Term topic="term.temporal">durable</Term> (survit à un redémarrage)
                <HelpTip topic="term.temporal" />
              </label>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={translateForce}
                  onChange={(e) => setTranslateForce(e.target.checked)}
                />
                Retraduire même les traductions déjà faites
                <HelpTip topic="term.attempt" />
              </label>
              <label className="block">
                Chapitres à traduire
                <HelpTip topic="stage.translate" />
                <input
                  className={`${INPUT} ml-2 w-32`}
                  value={onlyChapters}
                  onChange={(e) => setOnlyChapters(e.target.value)}
                  placeholder="tous si vide"
                />
                <span className="mt-1 block text-slate-500 dark:text-slate-400">
                  Sans cette option, seuls les passages « à refaire » sont repris. Indiquez des
                  numéros (ex. 3,7) pour cibler des chapitres.
                </span>
              </label>
            </div>
            <div className="space-y-2">
              <div className="font-semibold text-slate-600 dark:text-slate-300">
                {t("stage.export")}
                <HelpTip topic="stage.export" />
              </div>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={glossary}
                  onChange={(e) => setGlossary(e.target.checked)}
                />
                Ajouter le glossaire en annexe
                <HelpTip topic="export.glossary" />
              </label>
              <label className="block">
                Répertoire (relatif aux artefacts)
                <HelpTip topic="export.outputDir" />
                <input
                  className={`${INPUT} ml-2 w-32`}
                  value={outputDir}
                  onChange={(e) => setOutputDir(e.target.value)}
                  placeholder="export"
                />
                <span className="mt-1 block text-slate-500 dark:text-slate-400">
                  Dossier de destination dans l'espace de stockage de l'application. Vide = dossier
                  par défaut.
                </span>
              </label>
            </div>
          </div>
        )}

        <ol className="space-y-3">
          {STAGES.map(({ key, labelKey, topic, what }) => {
            const job = latestByStage.get(key);
            const status = job?.status ?? "none";
            return (
              <li key={key} className="flex flex-wrap items-start gap-3 border-b border-slate-100 pb-3 dark:border-slate-800">
                <span className="w-44">
                  <span className="font-medium">
                    {t(labelKey)}
                    <HelpTip topic={topic} />
                  </span>
                  {simple && (
                    <span className="mt-0.5 block text-xs text-slate-500 dark:text-slate-400">
                      {what}
                    </span>
                  )}
                </span>
                <span className={`rounded px-2 py-0.5 text-xs ${statusClass(status)}`}>
                  {STATUS_KEY[status] ? t(STATUS_KEY[status]) : status}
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
                  <span className="ml-auto flex flex-wrap gap-2">
                    {(status === "none" || status === "failed" || status === "canceled") && (
                      <button className={BTN_PRIMARY} onClick={() => void launch(key)} disabled={archived && key !== "bench"}>
                        {key === "bench" ? "Ouvrir…" : t("btn.launch")}
                        <HelpTip topic={key === "bench" ? "stage.bench" : "job"} />
                      </button>
                    )}
                    {status === "done" && job && (
                      <button className={BTN} onClick={() => void relaunch(job)} disabled={archived}>
                        {t("btn.rerun")}…
                        <HelpTip topic="job.rerun" />
                      </button>
                    )}
                    {status === "running" && job && (
                      <>
                        <button
                          className={BTN}
                          title="Pause : l'unité de travail en cours va à son terme, puis l'étape se suspend."
                          onClick={() => act.mutate({ jobId: job.id, action: "pause" })}
                        >
                          {t("btn.pause")}
                          <HelpTip topic="job.pause" />
                        </button>
                        <button
                          className={BTN}
                          title="Arrêt : les requêtes LLM en cours sont abandonnées et rien n'est relancé."
                          onClick={() => act.mutate({ jobId: job.id, action: "stop" })}
                        >
                          {t("btn.stop")}
                          <HelpTip topic="job.stop" />
                        </button>
                      </>
                    )}
                    {status === "paused" && job && (
                      <>
                        <button className={BTN} onClick={() => act.mutate({ jobId: job.id, action: "resume" })}>
                          {t("btn.resume")}
                          <HelpTip topic="job.resume" />
                        </button>
                        <button
                          className={BTN}
                          title="Arrêt : les requêtes LLM en cours sont abandonnées et rien n'est relancé."
                          onClick={() => act.mutate({ jobId: job.id, action: "stop" })}
                        >
                          {t("btn.stop")}
                          <HelpTip topic="job.stop" />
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

      <div className="rounded bg-white p-4 shadow dark:bg-slate-900">
        <h2 className="mb-3 font-semibold">
          {t("hud.history")}
          <HelpTip topic="job" />
        </h2>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-slate-200 text-left text-slate-500 dark:border-slate-800 dark:text-slate-400">
                <th className="p-2">#</th>
                <th className="p-2">Étape</th>
                <th className="p-2">{t("col.status")}</th>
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
                      {STATUS_KEY[job.status] ? t(STATUS_KEY[job.status]) : job.status}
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
      </div>
    </section>
  );
}
