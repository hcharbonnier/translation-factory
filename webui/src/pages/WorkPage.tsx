import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  api,
  type InheritanceRefresh,
  type Job,
  type JobConflict,
  type JobProgress,
  type WorkArchive,
  type WorkDetail,
  type WorkPurge,
} from "../api";
import { useAuth } from "../auth";
import { ErrorNote, HelpNote, HelpTip, Term, useConfirm, useSimpleMode } from "../help";
import { useI18n } from "../i18n";
import { BudgetBadge, useWorkEvents } from "./DashboardPage";

const STAGES: {
  key: string;
  labelKey: string;
  topic: string;
  /** Clé de l'explication courte affichée en mode guidé. */
  whatKey: string;
  /** Clé de la conséquence annoncée avant un lancement. */
  consequenceKey: string;
}[] = [
  {
    key: "pipeline",
    labelKey: "stage.pipeline",
    topic: "pipeline",
    whatKey: "work.pipeline.what",
    consequenceKey: "work.pipeline.consequence_1",
  },
  {
    key: "ingest",
    labelKey: "stage.ingest",
    topic: "stage.ingest",
    whatKey: "work.stage.ingest.what",
    consequenceKey: "work.stage.ingest.consequence",
  },
  {
    key: "prepass",
    labelKey: "stage.prepass",
    topic: "stage.prepass",
    whatKey: "work.stage.prepass.what",
    consequenceKey: "work.stage.prepass.consequence",
  },
  {
    key: "translate",
    labelKey: "stage.translate",
    topic: "stage.translate",
    whatKey: "work.stage.translate.what",
    consequenceKey: "work.stage.translate.consequence",
  },
  {
    key: "audit",
    labelKey: "stage.audit",
    topic: "stage.audit",
    whatKey: "work.stage.audit.what",
    consequenceKey: "work.stage.audit.consequence",
  },
  {
    key: "bench",
    labelKey: "stage.bench",
    topic: "stage.bench",
    whatKey: "work.stage.bench.what",
    consequenceKey: "work.stage.bench.consequence",
  },
  {
    key: "export",
    labelKey: "stage.export",
    topic: "stage.export",
    whatKey: "work.stage.export.what",
    consequenceKey: "work.stage.export.consequence",
  },
];

const STATUS_KEY: Record<string, string> = {
  none: "status.none",
  pending: "status.pending",
  running: "status.running",
  paused: "status.paused",
  stopping: "status.stopping",
  done: "status.done",
  failed: "status.failed",
  canceled: "status.canceled",
};

/** Libellés des phases de progression (`jobs.progress.phase`, W6 fine). */
const PHASE_KEYS: Record<string, string> = {
  parsing: "work.phase.parsing",
  building: "work.phase.building",
  saving: "work.phase.saving",
  done: "work.phase.done",
};

/** Phases du pipeline complet : le nom de l'étape en cours (`stage.*`). */
const PHASE_STAGE_LABELS: Record<string, string> = {
  pipeline: "stage.pipeline",
  ingest: "stage.ingest",
  prepass: "stage.prepass",
  translate: "stage.translate",
  audit: "stage.audit",
  export: "stage.export",
};

function statusClass(status: string): string {
  if (status === "done") return "bg-emerald-100 dark:bg-emerald-900 text-emerald-800 dark:text-emerald-300";
  if (status === "running") return "bg-blue-100 dark:bg-blue-900 text-blue-800 dark:text-blue-300";
  if (status === "paused") return "bg-amber-100 dark:bg-amber-900 text-amber-800 dark:text-amber-300";
  if (status === "stopping") return "bg-amber-100 dark:bg-amber-900 text-amber-800 dark:text-amber-300";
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

/** Jobs actifs qui verrouillent le lancement de `stage` — calculés par le serveur
 * (source de vérité unique : statuts actifs, étapes du pipeline, appartenance
 * des tâches). Le client ne duplique aucune de ces listes. */
function fetchConflicts(workId: string, stage: string): Promise<JobConflict[]> {
  return api<JobConflict[]>(`/works/${workId}/jobs/conflicts?stage=${encodeURIComponent(stage)}`);
}

/** Barre de progression d'un job (W6) : `{phase, current, total, message}`. */
function JobProgressBar({ progress }: { progress: JobProgress }) {
  const { t, label } = useI18n();
  const { phase, current, total, message } = progress;
  const ratio =
    typeof current === "number" && typeof total === "number" && total > 0
      ? Math.min(1, current / total)
      : null;
  const phaseKey = phase ? PHASE_KEYS[phase] : undefined;
  const phaseText = phase
    ? phaseKey
      ? t(phaseKey)
      : PHASE_STAGE_LABELS[phase]
        ? label(PHASE_STAGE_LABELS[phase])
        : phase
    : "";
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
        {phase ? `${phaseText} ` : ""}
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
  const { t, label, locale } = useI18n();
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
  const [inheritResult, setInheritResult] = useState<InheritanceRefresh | null>(null);
  useWorkEvents(workId);

  const work = useQuery({
    queryKey: ["work", workId],
    queryFn: () => api<WorkDetail>(`/works/${workId}`),
  });

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ["work", workId] });
    void queryClient.invalidateQueries({ queryKey: ["works"] });
  };

  const onError = (err: unknown) => setError(err instanceof Error ? err.message : t("work.error"));

  const createJob = useMutation({
    mutationFn: (input: {
      stage: string;
      params?: Record<string, unknown>;
      stopActive?: boolean;
      stopJobIds?: number[];
    }) =>
      api<Job>(`/works/${workId}/jobs`, {
        method: "POST",
        body: JSON.stringify({
          stage: input.stage,
          params: input.params ?? {},
          stop_active: input.stopActive ?? false,
          stop_job_ids: input.stopJobIds ?? null,
        }),
      }),
    onSuccess: () => {
      setError(null);
      invalidate();
    },
    onError,
  });

  const act = useMutation({
    mutationFn: (input: {
      jobId: number;
      action: string;
      force?: boolean;
      stopActive?: boolean;
      stopJobIds?: number[];
    }) =>
      api<Job>(`/jobs/${input.jobId}/${input.action}`, {
        method: "POST",
        body: JSON.stringify({
          force: input.force ?? false,
          stop_active: input.stopActive ?? false,
          stop_job_ids: input.stopJobIds ?? null,
        }),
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

  // Série littéraire : reprise de l'héritage du lexique de l'œuvre de référence
  // (copie idempotente, puis invalidation des chapitres périmés).
  const refreshInheritance = useMutation({
    mutationFn: () =>
      api<InheritanceRefresh>(`/works/${workId}/inheritance/refresh`, {
        method: "POST",
        body: JSON.stringify({}),
      }),
    onSuccess: (data) => {
      setError(null);
      setInheritResult(data);
      invalidate();
    },
    onError,
  });

  if (work.isLoading) {
    return <p className="text-slate-500 dark:text-slate-400">{t("work.loading")}</p>;
  }
  if (work.isError || !work.data) {
    return (
      <ErrorNote hint={t("work.not_found.hint")}>{t("work.not_found")}</ErrorNote>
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
    if (stageKey === "pipeline") {
      // Enchaînement complet : chaque étape reçoit **ses** options (jamais de
      // mélange — `chapters` ne veut pas dire la même chose partout). Le mode
      // durable ne s'applique pas à l'enchaînement : signalé avant lancement.
      const nested: Record<string, unknown> = {};
      const pre = paramsFor("prepass");
      const tr = paramsFor("translate");
      delete tr.temporal;
      const ex = paramsFor("export");
      if (Object.keys(pre).length > 0) nested.prepass = pre;
      if (Object.keys(tr).length > 0) nested.translate = tr;
      if (Object.keys(ex).length > 0) nested.export = ex;
      return nested;
    }
    return params;
  }

  /** Conséquences annoncées avant un lancement (dialogue de confirmation). */
  function consequencesFor(
    stageKey: string,
    stage?: { consequenceKey: string },
  ): string[] {
    if (stageKey === "pipeline") {
      const items = [
        t("work.pipeline.consequence_1"),
        t("work.pipeline.consequence_2"),
        t("work.pipeline.consequence_3"),
        t("work.pipeline.consequence_4"),
        t("work.pipeline.consequence_5"),
      ];
      if (temporal) {
        items.push(t("work.pipeline.consequence_temporal"));
      }
      return items;
    }
    return stage ? [t(stage.consequenceKey)] : [];
  }

  function stageLabelOf(stageKey: string): string {
    const found = STAGES.find((s) => s.key === stageKey);
    return found ? label(found.labelKey) : stageKey;
  }

  /** Conséquences d'un « arrêter et lancer » : une ligne par job interrompu. */
  function stopConsequences(conflicts: JobConflict[], stageKey: string): string[] {
    return [
      ...conflicts.map((c) =>
        t("work.confirm.stop_launch_consequence_1", { running: stageLabelOf(c.stage) }),
      ),
      t("work.confirm.stop_launch_consequence_2"),
      t("work.confirm.stop_launch_consequence_3", { stage: stageLabelOf(stageKey) }),
    ];
  }

  function conflictNames(conflicts: JobConflict[]): string {
    return conflicts.map((c) => stageLabelOf(c.stage)).join(", ");
  }

  /** Jobs exécutés par un autre processus (CLI) : arrêt coopératif, sans relance. */
  async function offerExternalStop(conflicts: JobConflict[], stageKey: string) {
    const toStop = conflicts.filter((c) => c.status !== "stopping");
    const stopping = conflicts.filter((c) => c.status === "stopping");
    const ok = await confirm({
      title: t("work.confirm.external_title", { running: conflictNames(conflicts) }),
      message: t("work.confirm.external_message"),
      topic: "job",
      consequences: [
        ...toStop.map((c) =>
          t("work.confirm.external_consequence_1", {
            running: stageLabelOf(c.stage),
            job: c.id,
          }),
        ),
        ...stopping.map((c) =>
          t("work.confirm.external_stopping_consequence", {
            running: stageLabelOf(c.stage),
            job: c.id,
          }),
        ),
        t("work.confirm.external_consequence_2", { stage: stageLabelOf(stageKey) }),
      ],
      confirmLabel:
        toStop.length > 0 ? t("work.confirm.external_stop") : t("work.confirm.external_ack"),
      danger: toStop.length > 0,
    });
    if (ok) {
      for (const c of toStop) {
        act.mutate({ jobId: c.id, action: "stop" });
      }
    }
  }

  /** Fermeture forcée d'un job `stopping` (processus exécutant mort). */
  async function forceStop(job: Job) {
    const ok = await confirm({
      title: t("work.confirm.force_stop_title", { job: job.id }),
      message: t("work.confirm.force_stop_message"),
      topic: "job",
      consequences: [
        t("work.confirm.force_stop_consequence_1"),
        t("work.confirm.force_stop_consequence_2"),
      ],
      confirmLabel: t("work.confirm.force_stop"),
      danger: true,
    });
    if (ok) {
      act.mutate({ jobId: job.id, action: "stop", force: true });
    }
  }

  /** Conflits côté serveur (source de vérité) — `null` en cas d'erreur API. */
  async function conflictsFor(stageKey: string): Promise<JobConflict[] | null> {
    try {
      return await fetchConflicts(workId, stageKey);
    } catch (err) {
      onError(err);
      return null;
    }
  }

  async function launch(stageKey: string) {
    if (stageKey === "bench") {
      navigate(`/works/${workId}/eval`);
      return;
    }
    const stage = STAGES.find((s) => s.key === stageKey);
    const conflicts = await conflictsFor(stageKey);
    if (conflicts === null) {
      return;
    }
    const external = conflicts.filter((c) => !c.hard_stoppable);
    if (external.length > 0) {
      await offerExternalStop(external, stageKey);
      return;
    }
    const takeover = conflicts.length > 0;
    if (stageKey === "ingest" || stageKey === "pipeline" || takeover) {
      // Étapes à conséquences : avertissement avant exécution (ingest est
      // destructrice ; le pipeline enchaîne tout jusqu'à la première erreur).
      // Chaque job actif interrompu au lancement est nommé — l'arrêt ne vise
      // que les jobs confirmés (`stop_job_ids`), jamais un conflit apparu
      // entre-temps.
      const consequences = consequencesFor(stageKey, stage);
      if (takeover) {
        consequences.push(...stopConsequences(conflicts, stageKey));
      }
      const ok = await confirm({
        title: takeover
          ? t("work.confirm.stop_launch_title", {
              running: conflictNames(conflicts),
              stage: stageLabelOf(stageKey),
            })
          : t("work.confirm.launch_title", {
              stage: label(stage?.labelKey ?? "stage.ingest"),
            }),
        message: stage ? t(stage.whatKey) : undefined,
        topic: stage?.topic,
        consequences,
        confirmLabel: takeover ? t("work.confirm.stop_launch") : t("work.confirm.launch"),
        danger: takeover,
      });
      if (!ok) {
        return;
      }
    }
    createJob.mutate({
      stage: stageKey,
      params: paramsFor(stageKey),
      stopActive: takeover,
      stopJobIds: takeover ? conflicts.map((c) => c.id) : undefined,
    });
  }

  async function relaunch(job: Job) {
    const stage = STAGES.find((s) => s.key === job.stage);
    const conflicts = await conflictsFor(job.stage);
    if (conflicts === null) {
      return;
    }
    const external = conflicts.filter((c) => !c.hard_stoppable);
    if (external.length > 0) {
      await offerExternalStop(external, job.stage);
      return;
    }
    const takeover = conflicts.length > 0;
    const consequences = consequencesFor(job.stage, stage);
    if (takeover) {
      consequences.push(...stopConsequences(conflicts, job.stage));
    }
    const ok = await confirm({
      title: takeover
        ? t("work.confirm.stop_launch_title", {
            running: conflictNames(conflicts),
            stage: stageLabelOf(job.stage),
          })
        : t("work.confirm.rerun_title", {
            stage: stage ? label(stage.labelKey) : job.stage,
          }),
      message: stage ? t(stage.whatKey) : undefined,
      topic: "job.rerun",
      consequences,
      confirmLabel: takeover ? t("work.confirm.stop_launch") : t("work.confirm.rerun"),
      danger: takeover,
    });
    if (ok) {
      act.mutate({
        jobId: job.id,
        action: "rerun",
        force: false,
        stopActive: takeover,
        stopJobIds: takeover ? conflicts.map((c) => c.id) : undefined,
      });
    }
  }

  async function archiveWork() {
    const ok = await confirm({
      title: t("work.confirm.archive_title"),
      message: t("work.confirm.archive_message"),
      topic: "work.archive",
      consequences: [
        t("work.confirm.archive_consequence_1"),
        t("work.confirm.archive_consequence_2"),
        t("work.confirm.archive_consequence_3"),
        t("work.confirm.archive_consequence_4"),
      ],
      confirmLabel: t("work.confirm.archive"),
    });
    if (ok) {
      archive.mutate();
    }
  }

  async function purgeWork() {
    const ok = await confirm({
      title: t("work.confirm.purge_title"),
      message: t("work.confirm.purge_message"),
      topic: "work.purge",
      consequences: [
        t("work.confirm.purge_consequence_1"),
        t("work.confirm.purge_consequence_2"),
        t("work.confirm.purge_consequence_3"),
      ],
      confirmLabel: t("work.confirm.purge"),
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
          <span className="rounded bg-slate-200 px-2 py-1 text-xs text-slate-600 dark:bg-slate-700 dark:text-slate-300">{t("work.archived")}</span>
        )}
        <Link
          className="rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
          to={`/works/${workId}/bible`}
        >
          {t("work.link.vocabulary")}
          <HelpTip topic="bible" />
        </Link>
        <Link
          className="rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
          to={`/works/${workId}/review`}
        >
          {t("work.link.review")}
          <HelpTip topic="review" />
        </Link>
        <Link
          className="rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
          to={`/works/${workId}/audit`}
        >
          {t("work.link.audit")}
          <HelpTip topic="audit" />
        </Link>
        <Link
          className="rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
          to={`/works/${workId}/eval`}
        >
          {t("work.link.eval")}
          <HelpTip topic="stage.bench" />
        </Link>
        <Link
          className="rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
          to={`/works/${workId}/provenance`}
        >
          {t("work.link.provenance")}
          <HelpTip topic="prov.runs" />
        </Link>
        <Link
          className="rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
          to={`/works/${workId}/export`}
        >
          {t("work.link.export")}
          <HelpTip topic="stage.export" />
        </Link>
        <span className="ml-auto">
          <BudgetBadge />
        </span>
      </div>
      <p className="mb-4 text-sm text-slate-500 dark:text-slate-400">
        {detail.id} · {detail.source_language} → {detail.target_language} ·{" "}
        {t("work.summary.chapters", { count: detail.chapter_count })} ·{" "}
        {t("work.summary.glossary", {
          version: detail.bible_version ? `v${detail.bible_version}` : "—",
        })}{" "}
        · {detail.cost_usd.toFixed(4)} $
      </p>
      {detail.relations.length > 0 && (
        <div className="mb-4 rounded bg-white p-4 shadow dark:bg-slate-900">
          <h2 className="mb-1 font-semibold">
            {t("work.series.title")}
            <HelpTip topic="import.series" />
          </h2>
          <ul className="mb-2 text-sm text-slate-600 dark:text-slate-300">
            {detail.relations.map((rel) => (
              <li key={`${rel.kind}:${rel.related_work_id}`}>
                {t(`work.series.kind.${rel.kind}`)}{" "}
                <Link className="underline" to={`/works/${rel.related_work_id}`}>
                  {rel.related_title || rel.related_work_id}
                </Link>
              </li>
            ))}
          </ul>
          {canEdit && (
            <button
              className={BTN}
              disabled={refreshInheritance.isPending}
              onClick={() => refreshInheritance.mutate()}
            >
              {t("work.series.refresh")}
            </button>
          )}
          {inheritResult && (
            <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">
              {t("work.series.refreshed", {
                copies: inheritResult.copied,
                stale: inheritResult.stale_chapters.length,
              })}
            </p>
          )}
        </div>
      )}
      {error && (
        <ErrorNote className="mb-3" hint={t("work.error.hint")}>
          {error}
        </ErrorNote>
      )}

      <HelpNote topic="pipeline" className="mb-4">
        <p>{t("work.pipeline_help")}</p>
      </HelpNote>

      <div className="mb-6 rounded bg-white p-4 shadow dark:bg-slate-900">
        <div className="mb-3 flex flex-wrap items-center gap-3">
          <h2 className="font-semibold">{label("hud.steps")}</h2>
          {canEdit && (
            <>
              <button
                className="ml-auto text-xs text-blue-700 hover:underline dark:text-blue-400"
                onClick={() => setShowOptions(!showOptions)}
              >
                {showOptions ? t("work.options.hide") : `${label("hud.options")}…`}
                <HelpTip topic="options.advanced" />
              </button>
              {archived ? (
                <>
                  <span className="text-xs text-slate-500 dark:text-slate-400">{t("work.archived_hint")}</span>
                  <button className={BTN_DANGER} onClick={() => void purgeWork()} disabled={purge.isPending}>
                    {purge.isPending ? t("work.btn.purge_pending") : t("work.btn.purge")}
                  </button>
                </>
              ) : (
                <button className={BTN_DANGER} onClick={() => void archiveWork()}>
                  {t("work.btn.archive")}
                </button>
              )}
            </>
          )}
        </div>

        {canEdit && showOptions && (
          <div className="mb-4 grid gap-4 rounded border border-slate-200 p-3 text-xs dark:border-slate-800">
            <div className="space-y-2">
              <div className="font-semibold text-slate-600 dark:text-slate-300">
                {label("stage.prepass")}
                <HelpTip topic="stage.prepass" />
              </div>
              <label className="block">
                {t("work.opt.concurrency")}
                <HelpTip topic="term.concurrency" />
                <input
                  className={`${INPUT} ml-2 w-16`}
                  value={prepassConcurrency}
                  onChange={(e) => setPrepassConcurrency(e.target.value)}
                  placeholder={t("work.opt.default_placeholder")}
                />
                <span className="mt-1 block text-slate-500 dark:text-slate-400">
                  {t("work.opt.concurrency_hint")}
                </span>
              </label>
              <label className="block">
                {t("work.opt.prepass_chapters")}
                <HelpTip topic="stage.prepass" />
                <input
                  className={`${INPUT} ml-2 w-32`}
                  value={prepassChapters}
                  onChange={(e) => setPrepassChapters(e.target.value)}
                  placeholder={t("work.opt.chapters_placeholder")}
                />
                <span className="mt-1 block text-slate-500 dark:text-slate-400">
                  {t("work.opt.chapters_hint")}
                </span>
              </label>
            </div>
            <div className="space-y-2">
              <div className="font-semibold text-slate-600 dark:text-slate-300">
                {label("stage.translate")}
                <HelpTip topic="stage.translate" />
              </div>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={temporal}
                  onChange={(e) => setTemporal(e.target.checked)}
                />
                <Term topic="term.temporal">{t("work.opt.temporal_durable")}</Term>{" "}
                {t("work.opt.temporal_note")}
                <HelpTip topic="term.temporal" />
              </label>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={translateForce}
                  onChange={(e) => setTranslateForce(e.target.checked)}
                />
                {t("work.opt.force")}
                <HelpTip topic="term.attempt" />
              </label>
              <label className="block">
                {t("work.opt.translate_chapters")}
                <HelpTip topic="stage.translate" />
                <input
                  className={`${INPUT} ml-2 w-32`}
                  value={onlyChapters}
                  onChange={(e) => setOnlyChapters(e.target.value)}
                  placeholder={t("work.opt.only_chapters_placeholder")}
                />
                <span className="mt-1 block text-slate-500 dark:text-slate-400">
                  {t("work.opt.only_chapters_hint")}
                </span>
              </label>
            </div>
            <div className="space-y-2">
              <div className="font-semibold text-slate-600 dark:text-slate-300">
                {label("stage.export")}
                <HelpTip topic="stage.export" />
              </div>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={glossary}
                  onChange={(e) => setGlossary(e.target.checked)}
                />
                {t("work.opt.glossary")}
                <HelpTip topic="export.glossary" />
              </label>
              <label className="block">
                {t("work.opt.output_dir")}
                <HelpTip topic="export.outputDir" />
                <input
                  className={`${INPUT} ml-2 w-32`}
                  value={outputDir}
                  onChange={(e) => setOutputDir(e.target.value)}
                  placeholder="export"
                />
                <span className="mt-1 block text-slate-500 dark:text-slate-400">
                  {t("work.opt.output_dir_hint")}
                </span>
              </label>
            </div>
          </div>
        )}

        <ol className="space-y-3">
          {STAGES.map(({ key, labelKey, topic, whatKey }) => {
            const job = latestByStage.get(key);
            const status = job?.status ?? "none";
            return (
              <li key={key} className="flex flex-wrap items-start gap-3 border-b border-slate-100 pb-3 dark:border-slate-800">
                <span className="w-44">
                  <span className="font-medium">
                    {label(labelKey)}
                    <HelpTip topic={topic} />
                  </span>
                  {simple && (
                    <span className="mt-0.5 block text-xs text-slate-500 dark:text-slate-400">
                      {t(whatKey)}
                    </span>
                  )}
                </span>
                <span className={`rounded px-2 py-0.5 text-xs ${statusClass(status)}`}>
                  {STATUS_KEY[status] ? label(STATUS_KEY[status]) : status}
                </span>
                {job?.progress && (status === "running" || status === "paused") && (
                  <JobProgressBar progress={job.progress} />
                )}
                {job?.error && <span className="text-xs text-red-700 dark:text-red-400">{job.error}</span>}
                {job?.result && (
                  <span className="text-xs text-slate-500 dark:text-slate-400">
                    {Object.entries(job.result)
                      .filter(([k, v]) => k !== "work_id" && (typeof v !== "object" || v === null))
                      .slice(0, 4)
                      .map(([k, v]) => `${k}: ${String(v)}`)
                      .join(" · ")}
                  </span>
                )}
                {canEdit && (
                  <span className="ml-auto flex flex-wrap gap-2">
                    {(status === "none" || status === "failed" || status === "canceled") && (
                      <button className={BTN_PRIMARY} onClick={() => void launch(key)} disabled={archived && key !== "bench"}>
                        {key === "pipeline"
                          ? t("work.btn.pipeline")
                          : key === "bench"
                            ? t("work.btn.open")
                            : label("btn.launch")}
                        <HelpTip topic={key === "bench" ? "stage.bench" : "job"} />
                      </button>
                    )}
                    {status === "done" && job && (
                      <button className={BTN} onClick={() => void relaunch(job)} disabled={archived}>
                        {label("btn.rerun")}…
                        <HelpTip topic="job.rerun" />
                      </button>
                    )}
                    {status === "running" && job && (
                      <>
                        <button
                          className={BTN}
                          title={t("work.tip.pause")}
                          onClick={() => act.mutate({ jobId: job.id, action: "pause" })}
                        >
                          {label("btn.pause")}
                          <HelpTip topic="job.pause" />
                        </button>
                        <button
                          className={BTN}
                          title={t("work.tip.stop")}
                          onClick={() => act.mutate({ jobId: job.id, action: "stop" })}
                        >
                          {label("btn.stop")}
                          <HelpTip topic="job.stop" />
                        </button>
                      </>
                    )}
                    {status === "paused" && job && (
                      <>
                        <button className={BTN} onClick={() => act.mutate({ jobId: job.id, action: "resume" })}>
                          {label("btn.resume")}
                          <HelpTip topic="job.resume" />
                        </button>
                        <button
                          className={BTN}
                          title={t("work.tip.stop")}
                          onClick={() => act.mutate({ jobId: job.id, action: "stop" })}
                        >
                          {label("btn.stop")}
                          <HelpTip topic="job.stop" />
                        </button>
                      </>
                    )}
                    {status === "stopping" && job && (
                      <button
                        className={BTN_DANGER}
                        title={t("work.tip.force_stop")}
                        onClick={() => void forceStop(job)}
                      >
                        {label("btn.force_stop")}
                        <HelpTip topic="job.stop" />
                      </button>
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
          {label("hud.history")}
          <HelpTip topic="job" />
        </h2>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-slate-200 text-left text-slate-500 dark:border-slate-800 dark:text-slate-400">
                <th className="p-2">#</th>
                <th className="p-2">{t("work.history.stage")}</th>
                <th className="p-2">{label("col.status")}</th>
                <th className="p-2">{t("work.history.by")}</th>
                <th className="p-2">{t("work.history.start")}</th>
                <th className="p-2">{t("work.history.end")}</th>
                <th className="p-2">{t("work.history.result")}</th>
              </tr>
            </thead>
            <tbody>
              {[...detail.jobs].reverse().map((job) => (
                <tr key={job.id} className="border-b border-slate-100 dark:border-slate-800">
                  <td className="p-2">{job.id}</td>
                  <td className="p-2">{job.stage}</td>
                  <td className="p-2">
                    <span className={`rounded px-2 py-0.5 text-xs ${statusClass(job.status)}`}>
                      {STATUS_KEY[job.status] ? label(STATUS_KEY[job.status]) : job.status}
                    </span>
                  </td>
                  <td className="p-2">{job.triggered_by ?? "—"}</td>
                  <td className="p-2 text-xs text-slate-500 dark:text-slate-400">
                    {job.started_at ? new Date(job.started_at).toLocaleString(locale) : "—"}
                  </td>
                  <td className="p-2 text-xs text-slate-500 dark:text-slate-400">
                    {job.finished_at ? new Date(job.finished_at).toLocaleString(locale) : "—"}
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
                    {t("work.history.empty")}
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
