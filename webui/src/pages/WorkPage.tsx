/** Fiche œuvre — vue pipeline unifiée.
 *
 * Le pipeline **est** l'objet principal : chaque étape est une carte qui porte
 * à la fois l'état de l'étape, le job qui l'exécute (progression, erreurs,
 * résultat), ses commandes contextuelles et son historique. Plus aucun
 * mélange « statut à gauche / boutons à droite » ni tableau de jobs séparé :
 * l'historique complet reste disponible, en disclosure, en bas de page.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useDialogFocus } from "../a11y";
import {
  api,
  workQueryKey,
  type ConfigDrift,
  type InheritanceRefresh,
  type Job,
  type JobConflict,
  type JobProgress,
  type TranslationPolicy,
  type WorkArchive,
  type WorkDetail,
  type WorkPurge,
} from "../api";
import { useAuth } from "../auth";
import { JobEtaChip, useJobEta } from "../components/JobEta";
import { TranslationStatsGrid } from "../components/TranslationStatsGrid";
import { WorkLayout, useStatusLabel } from "../components/WorkLayout";
import { ErrorNote, HelpNote, HelpTip, Term, useConfirm, useSimpleMode } from "../help";
import { useI18n } from "../i18n";
import { ChaptersParseError, parseChapters } from "./chapters";
import { etaSampleFromProgress } from "./jobEta";
import { progressView } from "./jobProgress";
import {
  createJobRequest,
  jobActionRequest,
  type CreateJobInput,
  type JobActionInput,
} from "./jobRequests";
import {
  DEFAULT_NAME_POLICY,
  NAME_POLICY_DIMENSIONS,
  namePolicyDraft,
  namePolicyPayload,
  type NamePolicyDimension,
  type NamePolicyDraft,
} from "./namePolicy";
import {
  DEFAULT_MEASUREMENT_POLICY,
  MEASUREMENT_DIMENSIONS,
  measurementPolicyDraft,
  measurementPolicyPayload,
  measurementValues,
  type MeasurementDimension,
  type MeasurementPolicyDraft,
} from "./measurementPolicy";
import {
  DEFAULT_TIME_FORMAT,
  TIME_FORMAT_VALUES,
  timeFormatDraft,
  timeFormatPayload,
  type TimeFormatDraft,
} from "./timeFormat";
import { unmetStagePrerequisites } from "./stagePrerequisites";
import {
  Button,
  CHAPTER_STATUS_KEY,
  Checkbox,
  Chip,
  Collapsible,
  Disclosure,
  Field,
  Panel,
  Progress,
  Select,
  Stat,
  StatGrid,
  Table,
  TD,
  TH,
  TR,
  TEmpty,
  TextInput,
  buttonClass,
  chapterStatusTone,
  cn,
  statusTone,
  toneSurface,
} from "../ui";

// ------------------------------------------------------------- étapes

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

/** Jobs actifs qui verrouillent le lancement de `stage` — calculés par le serveur
 * (source de vérité unique : statuts actifs, étapes du pipeline, appartenance
 * des tâches). Le client ne duplique aucune de ces listes. */
function fetchConflicts(workId: string, stage: string): Promise<JobConflict[]> {
  return api<JobConflict[]>(`/works/${workId}/jobs/conflicts?stage=${encodeURIComponent(stage)}`);
}

/** Progression d'un job (W6) : legacy ou jauges globale + tache. */
export function JobProgressBlock({
  progress,
  status,
  startedAt,
}: {
  progress: JobProgress;
  status?: string;
  startedAt?: string | null;
}) {
  const { t, label } = useI18n();
  const running = status === "running";
  const estimate = useJobEta(progress, running, startedAt);
  const hasEtaTarget = etaSampleFromProgress(progress, 0) !== null;
  const { phase, current, total, message } = progress;
  const view = progressView(progress);
  const phaseKey = phase ? PHASE_KEYS[phase] : undefined;
  const phaseText = phase
    ? phaseKey
      ? t(phaseKey)
      : PHASE_STAGE_LABELS[phase]
        ? label(PHASE_STAGE_LABELS[phase])
        : phase
    : "";
  const text = (entry: NonNullable<typeof view.overall>) =>
    `${entry.labelKey ? t(entry.labelKey) : entry.labelText || phaseText} ` +
    `${entry.count}${entry.unitKey ? ` ${t(entry.unitKey)}` : entry.unitText ? ` ${entry.unitText}` : ""}`;
  if (view.overall || view.task) {
    return (
      <div className="space-y-2">
        {view.overall && (
          <div className="space-y-1">
            <Progress label={t("hud.progress")} value={view.overall.ratio} />
            <p className="text-xs text-ink-mute">{text(view.overall)}</p>
            {running && hasEtaTarget && <JobEtaChip estimate={estimate} />}
          </div>
        )}
        {view.task && (
          <div className="space-y-1">
            <Progress label={t("hud.progress")} value={view.task.ratio} tone="ok" />
            <p className="text-xs text-ink-mute">{text(view.task)}</p>
          </div>
        )}
        {message ? <p className="text-xs text-ink-mute">· {message}</p> : null}
      </div>
    );
  }
  return (
    <div className="space-y-1.5">
      <Progress label={t("hud.progress")} value={view.legacy.ratio} />
      <p className="text-xs text-ink-mute">
        {phase ? `${phaseText} ` : ""}
        {typeof current === "number" && typeof total === "number"
          ? view.legacy.count
          : ""}
        {message ? ` · ${message}` : ""}
      </p>
      {running && hasEtaTarget && <JobEtaChip estimate={estimate} />}
    </div>
  );
}

/** Résultat d'un job sous forme de puces « clé : valeur ». */
function JobResultChips({ result }: { result: Record<string, unknown> }) {
  const entries = Object.entries(result)
    .filter(([k, v]) => k !== "work_id" && (typeof v !== "object" || v === null))
    .slice(0, 4);
  if (entries.length === 0) {
    return null;
  }
  return (
    <div className="flex flex-wrap gap-1.5">
      {entries.map(([k, v]) => (
        <Chip key={k} title={`${k}: ${String(v)}`}>
          <span className="text-ink-mute">{k}</span>
          <span className="font-semibold">{String(v)}</span>
        </Chip>
      ))}
    </div>
  );
}

// ------------------------------------------------------- translation settings

type PolicyWarningChoice = "settings" | "launch" | "cancel";

/** Dialogue unique de definition des reglages de traduction (noms + mesures + heures). */
function TranslationSettingsDialog({
  namePolicy,
  measurementPolicy,
  timeFormat,
  onNamePolicy,
  onMeasurementPolicy,
  onTimeFormat,
  onSave,
  onClose,
  saving,
  disabled,
  origin,
  originTitle,
}: {
  namePolicy: NamePolicyDraft;
  measurementPolicy: MeasurementPolicyDraft;
  timeFormat: TimeFormatDraft;
  onNamePolicy: (draft: NamePolicyDraft) => void;
  onMeasurementPolicy: (draft: MeasurementPolicyDraft) => void;
  onTimeFormat: (draft: TimeFormatDraft) => void;
  onSave: () => void;
  onClose: () => void;
  saving: boolean;
  disabled: boolean;
  origin: string | null;
  originTitle: string | null;
}) {
  const { t } = useI18n();
  const titleId = useId();
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const cancelRef = useRef<HTMLButtonElement | null>(null);

  useDialogFocus(dialogRef, cancelRef, true, onClose);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 p-4"
      onClick={onClose}
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className="max-h-[88vh] w-full max-w-3xl overflow-y-auto rounded-card border border-line bg-surface p-6 shadow-pop"
        onClick={(event) => event.stopPropagation()}
      >
        <h2 id={titleId} className="flex items-center gap-1 text-base font-semibold text-ink">
          {t("work.translation_settings.title")}
          <HelpTip topic="stage.prepass" />
        </h2>
        <p className="mt-2 text-sm leading-relaxed text-ink-soft">
          {t("work.translation_settings.intro")}
        </p>
        {origin && (
          <p className="mt-2 text-xs text-ink-mute">
            {t("work.name_policy.inherited", { work: originTitle || origin })}
          </p>
        )}

        <section className="mt-5">
          <h3 className="text-sm font-semibold text-ink">{t("work.name_policy.title")}</h3>
          <p className="mt-1 text-xs text-ink-mute">{t("work.name_policy.intro")}</p>
          <div className="mt-3 grid gap-4 sm:grid-cols-3">
            {NAME_POLICY_DIMENSIONS.map((dimension: NamePolicyDimension) => (
              <Field key={dimension} label={t(`work.name_policy.dimension.${dimension}`)}>
                <Select
                  value={namePolicy[dimension]}
                  disabled={disabled}
                  onChange={(event) =>
                    onNamePolicy({
                      ...namePolicy,
                      [dimension]: event.target.value as NamePolicyDraft[NamePolicyDimension],
                    })
                  }
                >
                  <option value="auto">{t("work.name_policy.value.auto")}</option>
                  <option value="translate">{t("work.name_policy.value.translate")}</option>
                  <option value="keep">{t("work.name_policy.value.keep")}</option>
                  <option value="meaningful">{t("work.name_policy.value.meaningful")}</option>
                </Select>
              </Field>
            ))}
          </div>
          <HelpNote tone="warning" className="mt-3">
            {t("work.name_policy.warning")}
          </HelpNote>
        </section>

        <section className="mt-6">
          <h3 className="text-sm font-semibold text-ink">
            {t("work.measurement_policy.title")}
          </h3>
          <p className="mt-1 text-xs text-ink-mute">{t("work.measurement_policy.intro")}</p>
          <div className="mt-3 grid gap-4 sm:grid-cols-3">
            {MEASUREMENT_DIMENSIONS.map((dimension: MeasurementDimension) => (
              <Field
                key={dimension}
                label={t(`work.measurement_policy.dimension.${dimension}`)}
              >
                <Select
                  value={measurementPolicy[dimension]}
                  disabled={disabled}
                  onChange={(event) =>
                    onMeasurementPolicy({
                      ...measurementPolicy,
                      [dimension]: event.target
                        .value as MeasurementPolicyDraft[MeasurementDimension],
                    })
                  }
                >
                  {measurementValues(dimension).map((value) => (
                    <option key={value} value={value}>
                      {t(`work.measurement_policy.value.${value}`)}
                    </option>
                  ))}
                </Select>
              </Field>
            ))}
          </div>
          <HelpNote tone="warning" className="mt-3">
            {t("work.measurement_policy.warning")}
          </HelpNote>
        </section>

        <section className="mt-6">
          <h3 className="text-sm font-semibold text-ink">{t("work.time_format.title")}</h3>
          <p className="mt-1 text-xs text-ink-mute">{t("work.time_format.intro")}</p>
          <div className="mt-3 grid gap-4 sm:grid-cols-3">
            <Field label={t("work.time_format.label")}>
              <Select
                value={timeFormat}
                disabled={disabled}
                onChange={(event) => onTimeFormat(event.target.value as TimeFormatDraft)}
              >
                {TIME_FORMAT_VALUES.map((value) => (
                  <option key={value} value={value}>
                    {t(`work.time_format.value.${value}`)}
                  </option>
                ))}
              </Select>
            </Field>
          </div>
          <HelpNote tone="warning" className="mt-3">
            {t("work.time_format.warning")}
          </HelpNote>
        </section>

        <div className="mt-6 flex justify-end gap-2">
          <Button ref={cancelRef} variant="secondary" onClick={onClose}>
            {t("dialog.cancel")}
          </Button>
          <Button variant="primary" busy={saving} disabled={disabled} onClick={onSave}>
            {t("work.translation_settings.save")}
          </Button>
        </div>
      </div>
    </div>
  );
}

/** Avertissement de pre-passe : politique non confirmee, lancement permis. */
function PolicyWarningDialog({
  onDefine,
  onLaunchAnyway,
  onCancel,
}: {
  onDefine: () => void;
  onLaunchAnyway: () => void;
  onCancel: () => void;
}) {
  const { t } = useI18n();
  const titleId = useId();
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const cancelRef = useRef<HTMLButtonElement | null>(null);

  useDialogFocus(dialogRef, cancelRef, true, onCancel);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 p-4"
      onClick={onCancel}
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className="w-full max-w-lg rounded-card border border-line bg-surface p-6 shadow-pop"
        onClick={(event) => event.stopPropagation()}
      >
        <h2 id={titleId} className="flex items-center gap-1 text-base font-semibold text-ink">
          {t("work.policy_warning.title")}
          <HelpTip topic="stage.prepass" />
        </h2>
        <p className="mt-2 text-sm leading-relaxed text-ink-soft">
          {t("work.policy_warning.message")}
        </p>
        <HelpNote tone="warning" className="mt-3">
          {t("work.policy_warning.consequence")}
        </HelpNote>
        <div className="mt-6 flex flex-wrap justify-end gap-2">
          <Button ref={cancelRef} variant="secondary" onClick={onCancel}>
            {t("dialog.cancel")}
          </Button>
          <Button variant="secondary" onClick={onLaunchAnyway}>
            {t("work.policy_warning.launch_anyway")}
          </Button>
          <Button variant="primary" onClick={onDefine}>
            {t("work.policy_warning.define")}
          </Button>
        </div>
      </div>
    </div>
  );
}

// ------------------------------------------------------------- page

export function WorkPage() {
  const { workId = "" } = useParams();
  const { hasRole } = useAuth();
  const navigate = useNavigate();
  const canEdit = hasRole("editor");
  const queryClient = useQueryClient();
  const { t, label, locale } = useI18n();
  const { simple } = useSimpleMode();
  const confirm = useConfirm();
  const statusLabel = useStatusLabel();
  const [error, setError] = useState<string | null>(null);
  const [temporal, setTemporal] = useState(false);
  const [prepassConcurrency, setPrepassConcurrency] = useState("");
  const [prepassChapters, setPrepassChapters] = useState("");
  const [translateForce, setTranslateForce] = useState(false);
  const [onlyChapters, setOnlyChapters] = useState("");
  const [glossary, setGlossary] = useState(true);
  const [outputDir, setOutputDir] = useState("");
  const [inheritResult, setInheritResult] = useState<InheritanceRefresh | null>(null);
  const [namePolicy, setNamePolicy] = useState<NamePolicyDraft>(DEFAULT_NAME_POLICY);
  const [measurementPolicy, setMeasurementPolicy] = useState<MeasurementPolicyDraft>(
    DEFAULT_MEASUREMENT_POLICY,
  );
  const [timeFormat, setTimeFormat] = useState<TimeFormatDraft>(DEFAULT_TIME_FORMAT);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [policyWarning, setPolicyWarning] = useState<{
    resolve: (choice: PolicyWarningChoice) => void;
  } | null>(null);

  const work = useQuery({
    queryKey: workQueryKey(workId),
    queryFn: () => api<WorkDetail>(`/works/${workId}`),
  });

  useEffect(() => {
    if (work.data) {
      setNamePolicy(namePolicyDraft(work.data.translation_policy));
      setMeasurementPolicy(measurementPolicyDraft(work.data.translation_policy));
      setTimeFormat(timeFormatDraft(work.data.translation_policy));
    }
  }, [work.data]);

  // Corpus déprécié (D-M24) : badge visuel + relance facultative, jamais auto.
  const drift = useQuery({
    queryKey: [...workQueryKey(workId), "config-drift"],
    queryFn: () => api<ConfigDrift>(`/works/${workId}/config-drift`),
  });

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: workQueryKey(workId) });
    void queryClient.invalidateQueries({ queryKey: ["works"] });
  };

  const onError = (err: unknown) => setError(err instanceof Error ? err.message : t("work.error"));

  const createJob = useMutation({
    mutationFn: (input: CreateJobInput) => {
      const request = createJobRequest(workId, input);
      return api<Job>(request.path, request.options);
    },
    onSuccess: () => {
      setError(null);
      invalidate();
    },
    onError,
  });

  const act = useMutation({
    mutationFn: (input: JobActionInput) => {
      const request = jobActionRequest(input);
      return api<Job>(request.path, request.options);
    },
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

  // Politique de traduction : choix local, a poser avant la pre-passe. Le
  // serveur efface la provenance heritee ; les decisions deja prises ne sont
  // pas re-tranchees (seules les entites non decidees sont rejouees).
  // Chaque panneau enregistre la politique **complete** (noms + mesures +
  // heures) : sauvegarder l'un ne remet jamais l'autre a zero.
  const savePolicy = useMutation({
    mutationFn: () =>
      api<TranslationPolicy>(`/works/${workId}/translation-policy`, {
        method: "PUT",
        body: JSON.stringify({
          ...namePolicyPayload(namePolicy),
          measurements: measurementPolicyPayload(measurementPolicy),
          ...timeFormatPayload(timeFormat),
        }),
      }),
    onSuccess: (data) => {
      setError(null);
      setNamePolicy(namePolicyDraft(data));
      setMeasurementPolicy(measurementPolicyDraft(data));
      setTimeFormat(timeFormatDraft(data));
      setSettingsOpen(false);
      invalidate();
    },
    onError,
  });

  if (work.isLoading) {
    return <p className="text-sm text-ink-mute">{t("work.loading")}</p>;
  }
  if (work.isError || !work.data) {
    return <ErrorNote hint={t("work.not_found.hint")}>{t("work.not_found")}</ErrorNote>;
  }

  const detail = work.data;
  const policyConfirmed = Boolean(detail.translation_policy.confirmed_at);

  function openTranslationSettings() {
    setNamePolicy(namePolicyDraft(detail.translation_policy));
    setMeasurementPolicy(measurementPolicyDraft(detail.translation_policy));
    setTimeFormat(timeFormatDraft(detail.translation_policy));
    setSettingsOpen(true);
  }

  function askPolicyConfirmation(): Promise<PolicyWarningChoice> {
    return new Promise((resolve) => setPolicyWarning({ resolve }));
  }

  function resolvePolicyWarning(choice: PolicyWarningChoice) {
    policyWarning?.resolve(choice);
    setPolicyWarning(null);
  }

  /** Avertit (sans bloquer) tant que les reglages ne sont pas confirmes. */
  async function confirmPolicyBeforePrepass(stageKey: string): Promise<boolean> {
    if (stageKey !== "prepass" || policyConfirmed) {
      return true;
    }
    const choice = await askPolicyConfirmation();
    if (choice === "settings") {
      openTranslationSettings();
      return false;
    }
    return choice === "launch";
  }

  const jobsByStage = new Map<string, Job[]>();
  for (const job of detail.jobs) {
    const list = jobsByStage.get(job.stage) ?? [];
    list.push(job);
    jobsByStage.set(job.stage, list);
  }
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
    if (stageKey === "pipeline") {
      return label("stage.pipeline");
    }
    // Job `rename` (plan nommage N6/N7) : lancé depuis l'écran Bible, visible
    // dans l'historique et les dialogues de conflits — pas une carte du rail.
    if (stageKey === "rename") {
      return label("stage.rename");
    }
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
    let params: Record<string, unknown>;
    try {
      params = paramsFor(stageKey);
    } catch (err) {
      // Saisie « chapitres » invalide (BF-14) : le lancement est bloqué avec un
      // message, la portée n'est jamais élargie silencieusement.
      if (err instanceof ChaptersParseError) {
        setError(t("work.err.chapters_invalid", { entries: err.entries.join(", ") }));
      } else {
        onError(err);
      }
      return;
    }
    if (!(await confirmPolicyBeforePrepass(stageKey))) {
      return;
    }
    const stage = STAGES.find((s) => s.key === stageKey);
    const unmet = unmetStagePrerequisites(stageKey, detail);
    if (unmet.length > 0) {
      // Avertissement consultatif : un lancement hors ordre reste permis, mais
      // l'utilisateur voit d'abord ce qui manque. Il précède le dialogue de
      // conflit/reprise ; une annulation n'émet aucun job.
      const ok = await confirm({
        title: t("work.prereq.title", { stage: stageLabelOf(stageKey) }),
        message: t("work.prereq.message", {
          prerequisites: unmet.map((prerequisite) => t(prerequisite.key)).join(", "),
        }),
        topic: stage?.topic ?? "pipeline",
        consequences: [t("work.prereq.consequence")],
        confirmLabel: t("work.prereq.confirm"),
      });
      if (!ok) {
        return;
      }
    }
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
        message: stage ? t(stage.whatKey) : t("work.pipeline.what"),
        topic: stage?.topic ?? "pipeline",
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
      params,
      stopActive: takeover,
      stopJobIds: takeover ? conflicts.map((c) => c.id) : undefined,
    });
  }

  async function relaunch(job: Job) {
    if (!(await confirmPolicyBeforePrepass(job.stage))) {
      return;
    }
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

  /** Options avancées d'une étape (uniquement dans le dépliant de l'étape). */
  function stageOptions(stageKey: string) {
    if (!canEdit) {
      return null;
    }
    if (stageKey === "prepass") {
      return (
        <div className="space-y-3">
          <Field
            label={t("work.opt.concurrency")}
            hint={t("work.opt.concurrency_hint")}
            aside={<HelpTip topic="term.concurrency" />}
          >
            <TextInput
              className="w-24"
              value={prepassConcurrency}
              onChange={(e) => setPrepassConcurrency(e.target.value)}
              placeholder={t("work.opt.default_placeholder")}
            />
          </Field>
          <Field
            label={t("work.opt.prepass_chapters")}
            hint={t("work.opt.chapters_hint")}
            aside={<HelpTip topic="stage.prepass" />}
          >
            <TextInput
              className="w-40"
              value={prepassChapters}
              onChange={(e) => setPrepassChapters(e.target.value)}
              placeholder={t("work.opt.chapters_placeholder")}
            />
          </Field>
        </div>
      );
    }
    if (stageKey === "translate") {
      return (
        <div className="space-y-3">
          <Checkbox
            checked={temporal}
            onChange={(e) => setTemporal(e.target.checked)}
            label={
              <span>
                <Term topic="term.temporal">{t("work.opt.temporal_durable")}</Term>{" "}
                {t("work.opt.temporal_note")}
                <HelpTip topic="term.temporal" />
              </span>
            }
          />
          <Checkbox
            checked={translateForce}
            onChange={(e) => setTranslateForce(e.target.checked)}
            label={
              <span>
                {t("work.opt.force")}
                <HelpTip topic="term.attempt" />
              </span>
            }
          />
          <Field
            label={t("work.opt.translate_chapters")}
            hint={t("work.opt.only_chapters_hint")}
            aside={<HelpTip topic="stage.translate" />}
          >
            <TextInput
              className="w-40"
              value={onlyChapters}
              onChange={(e) => setOnlyChapters(e.target.value)}
              placeholder={t("work.opt.only_chapters_placeholder")}
            />
          </Field>
        </div>
      );
    }
    if (stageKey === "export") {
      return (
        <div className="space-y-3">
          <Checkbox
            checked={glossary}
            onChange={(e) => setGlossary(e.target.checked)}
            label={
              <span>
                {t("work.opt.glossary")}
                <HelpTip topic="export.glossary" />
              </span>
            }
          />
          <Field
            label={t("work.opt.output_dir")}
            hint={t("work.opt.output_dir_hint")}
            aside={<HelpTip topic="export.outputDir" />}
          >
            <TextInput
              className="w-48"
              value={outputDir}
              onChange={(e) => setOutputDir(e.target.value)}
              placeholder="export"
            />
          </Field>
        </div>
      );
    }
    return null;
  }

  /** Commandes contextuelles d'une carte d'étape (selon l'état du job). */
  function stageActions(stageKey: string, job: Job | undefined, status: string) {
    if (!canEdit) {
      return null;
    }
    return (
      <>
        {(status === "none" || status === "failed" || status === "canceled") && (
          <Button
            variant="primary"
            size="sm"
            onClick={() => void launch(stageKey)}
            disabled={archived && stageKey !== "bench"}
          >
            {stageKey === "bench" ? t("work.btn.open") : label("btn.launch")}
            <HelpTip topic={stageKey === "bench" ? "stage.bench" : "job"} />
          </Button>
        )}
        {status === "done" && job && (
          <>
            {/* Deux chemins distincts (BF-08) : « Relancer (paramètres
                affichés) » exécute avec les options **affichées** ; « Refaire
                (mêmes paramètres) » rejoue le job terminé avec **ses**
                paramètres d'origine (rerun). */}
            <Button
              size="sm"
              onClick={() => void launch(stageKey)}
              disabled={archived && stageKey !== "bench"}
            >
              {stageKey === "bench" ? t("work.btn.open") : label("btn.rerun_current")}
              <HelpTip topic={stageKey === "bench" ? "stage.bench" : "job"} />
            </Button>
            <Button size="sm" onClick={() => void relaunch(job)} disabled={archived}>
              {label("btn.rerun_params")}…
              <HelpTip topic="job.rerun" />
            </Button>
          </>
        )}
        {status === "running" && job && (
          <>
            <Button
              size="sm"
              title={t("work.tip.pause")}
              onClick={() => act.mutate({ jobId: job.id, action: "pause" })}
            >
              {label("btn.pause")}
              <HelpTip topic="job.pause" />
            </Button>
            <Button
              size="sm"
              title={t("work.tip.stop")}
              onClick={() => act.mutate({ jobId: job.id, action: "stop" })}
            >
              {label("btn.stop")}
              <HelpTip topic="job.stop" />
            </Button>
          </>
        )}
        {status === "paused" && job && (
          <>
            <Button size="sm" onClick={() => act.mutate({ jobId: job.id, action: "resume" })}>
              {label("btn.resume")}
              <HelpTip topic="job.resume" />
            </Button>
            <Button
              size="sm"
              title={t("work.tip.stop")}
              onClick={() => act.mutate({ jobId: job.id, action: "stop" })}
            >
              {label("btn.stop")}
              <HelpTip topic="job.stop" />
            </Button>
          </>
        )}
        {status === "stopping" && job && (
          <Button
            variant="quiet"
            size="sm"
            title={t("work.tip.force_stop")}
            onClick={() => void forceStop(job)}
          >
            {label("btn.force_stop")}
            <HelpTip topic="job.stop" />
          </Button>
        )}
      </>
    );
  }

  const pipelineJob = latestByStage.get("pipeline");
  const pipelineStatus = pipelineJob?.status ?? "none";

  const savedNames = namePolicyDraft(detail.translation_policy);
  const savedMeasurements = measurementPolicyDraft(detail.translation_policy);
  const savedTimeFormat = timeFormatDraft(detail.translation_policy);
  const nameSummary = NAME_POLICY_DIMENSIONS.map(
    (dimension) =>
      `${t(`work.name_policy.dimension.${dimension}`)}: ` +
      `${t(`work.name_policy.value.${savedNames[dimension]}`)}`,
  ).join("; ");
  const measurementSummary = MEASUREMENT_DIMENSIONS.map(
    (dimension) =>
      `${t(`work.measurement_policy.dimension.${dimension}`)}: ` +
      `${t(`work.measurement_policy.value.${savedMeasurements[dimension]}`)}`,
  ).join("; ");
  const timeSummary = t(`work.time_format.value.${savedTimeFormat}`);

  return (
    <WorkLayout>
      {drift.data?.deprecated && (
        <HelpNote tone="warning" className="mb-4" topic="models.impact">
          <p className="flex flex-wrap items-center gap-2">
            <Chip tone="warn">{t("work.drift.badge")}</Chip>
            <span>
              {t("work.drift.message", {
                segments: drift.data.stale_segments,
                chapters: drift.data.stale_chapters,
              })}
            </span>
            <span className="text-xs text-ink-mute">{t("work.drift.relaunch")}</span>
          </p>
        </HelpNote>
      )}
      {detail.relations.length > 0 && (
        <Panel
          className="mb-4"
          title={
            <span className="flex items-center gap-1">
              {t("work.series.title")}
              <HelpTip topic="import.series" />
            </span>
          }
          actions={
            canEdit && (
              <Button
                size="sm"
                disabled={refreshInheritance.isPending}
                onClick={() => refreshInheritance.mutate()}
              >
                {t("work.series.refresh")}
              </Button>
            )
          }
        >
          <ul className="space-y-1 text-sm text-ink-soft">
            {detail.relations.map((rel) => (
              <li key={`${rel.kind}:${rel.related_work_id}`}>
                {t(`work.series.kind.${rel.kind}`)}{" "}
                <Link className="font-medium text-accent hover:underline" to={`/works/${rel.related_work_id}`}>
                  {rel.related_title || rel.related_work_id}
                </Link>
              </li>
            ))}
          </ul>
          {inheritResult && (
            <p className="mt-2 text-xs text-ink-mute">
              {t("work.series.refreshed", {
                copies: inheritResult.copied,
                stale: inheritResult.stale_chapters.length,
              })}
            </p>
          )}
        </Panel>
      )}

      {error && (
        <ErrorNote className="mb-4" hint={t("work.error.hint")}>
          {error}
        </ErrorNote>
      )}

      {/* Enchaînement complet : le « grand bouton », distinct des étapes */}
      <Panel
        className="mb-5 border-accent/35"
        bodyClassName="bg-accent-soft/50 rounded-card"
      >
        <div className="flex flex-wrap items-start gap-4">
          <div className="min-w-0 flex-1">
            <h2 className="flex items-center gap-1.5 text-sm font-semibold text-ink">
              {label("stage.pipeline")}
              <HelpTip topic="pipeline" />
            </h2>
            <p className="mt-1 max-w-2xl text-sm leading-relaxed text-ink-soft">
              {t("work.pipeline_help")}
            </p>
            {(pipelineStatus === "running" || pipelineStatus === "paused") && pipelineJob?.progress && (
              <div className="mt-3 max-w-md">
                <JobProgressBlock
                  progress={pipelineJob.progress}
                  status={pipelineStatus}
                  startedAt={pipelineJob.started_at}
                />
              </div>
            )}
            {pipelineJob?.error && (
              <p className="mt-2 text-xs text-danger">{pipelineJob.error}</p>
            )}
          </div>
          <div className="flex flex-col items-end gap-2">
            {pipelineJob && (
              <span className="flex items-center gap-2">
                <span className="text-xs text-ink-mute">#{pipelineJob.id}</span>
                <Chip tone={statusTone(pipelineStatus)}>
                  {statusLabel(pipelineStatus)}
                </Chip>
              </span>
            )}
            {canEdit &&
              (pipelineStatus === "running" || pipelineStatus === "paused" ? (
                <div className="flex gap-2">
                  {pipelineStatus === "paused" ? (
                    <Button
                      size="sm"
                      onClick={() =>
                        pipelineJob && act.mutate({ jobId: pipelineJob.id, action: "resume" })
                      }
                    >
                      {label("btn.resume")}
                    </Button>
                  ) : (
                    <Button
                      size="sm"
                      onClick={() =>
                        pipelineJob && act.mutate({ jobId: pipelineJob.id, action: "pause" })
                      }
                    >
                      {label("btn.pause")}
                    </Button>
                  )}
                  <Button
                    size="sm"
                    onClick={() =>
                      pipelineJob && act.mutate({ jobId: pipelineJob.id, action: "stop" })
                    }
                  >
                    {label("btn.stop")}
                  </Button>
                </div>
              ) : pipelineStatus === "stopping" && pipelineJob ? (
                <Button variant="quiet" size="sm" onClick={() => void forceStop(pipelineJob)}>
                  {label("btn.force_stop")}
                </Button>
              ) : (
                <Button
                  variant="primary"
                  size="lg"
                  onClick={() => void launch("pipeline")}
                  disabled={archived}
                >
                  {t("work.btn.pipeline")}
                  <HelpTip topic="job" />
                </Button>
              ))}
          </div>
        </div>
      </Panel>

      {/* Reglages de traduction : noms propres et mesures reunis dans une
          seule vue. Enregistrer confirme explicitement la politique (meme par
          defaut) ; la pre-passe avertit tant que la confirmation manque. */}
      <Panel
        className="mb-5"
        title={t("work.translation_settings.title")}
        description={t("work.translation_settings.intro")}
        actions={
          <>
            <Chip tone={policyConfirmed ? "ok" : "warn"}>
              {t(
                policyConfirmed
                  ? "work.translation_settings.status.configured"
                  : "work.translation_settings.status.unconfigured",
              )}
            </Chip>
            {canEdit && (
              <Button
                size="sm"
                variant="primary"
                disabled={archived}
                onClick={openTranslationSettings}
              >
                {t("work.translation_settings.define")}
              </Button>
            )}
          </>
        }
      >
        <dl className="grid gap-3 text-sm sm:grid-cols-2">
          <div>
            <dt className="text-xs font-medium text-ink-mute">
              {t("work.translation_settings.names_label")}
            </dt>
            <dd className="mt-0.5 text-ink-soft">{nameSummary}</dd>
          </div>
          <div>
            <dt className="text-xs font-medium text-ink-mute">
              {t("work.translation_settings.measurements_label")}
            </dt>
            <dd className="mt-0.5 text-ink-soft">{measurementSummary}</dd>
          </div>
          <div>
            <dt className="text-xs font-medium text-ink-mute">
              {t("work.translation_settings.times_label")}
            </dt>
            <dd className="mt-0.5 text-ink-soft">{timeSummary}</dd>
          </div>
        </dl>
        {detail.translation_policy.origin && (
          <p className="mt-3 text-xs text-ink-mute">
            {t("work.name_policy.inherited", {
              work:
                detail.translation_policy.origin_title ||
                detail.translation_policy.origin,
            })}
          </p>
        )}
        {!policyConfirmed && (
          <HelpNote tone="warning" className="mt-3">
            {t("work.translation_settings.unconfirmed_hint")}
          </HelpNote>
        )}
      </Panel>

      {/* Rail des étapes : l'état de l'étape ET celui de son job, ensemble */}
      <ol className="mb-5 space-y-3">
        {STAGES.map(({ key, labelKey, topic, whatKey }, index) => {
          const job = latestByStage.get(key);
          const status = job?.status ?? "none";
          const runs = jobsByStage.get(key) ?? [];
          const previousRuns = runs.slice(0, -1).reverse();
          const options = stageOptions(key);
          return (
            <li key={key} className="flex gap-3.5">
              {/* Marqueur + connecteur */}
              <div className="flex flex-col items-center">
                <span
                  className={cn(
                    "flex size-8 shrink-0 items-center justify-center rounded-full border text-xs font-semibold",
                    toneSurface(statusTone(status)),
                  )}
                >
                  {status === "done" ? "✓" : index + 1}
                </span>
                {index < STAGES.length - 1 && (
                  <span className="mt-1 w-px flex-1 bg-line" aria-hidden="true" />
                )}
              </div>

              {/* Carte d'étape */}
              <div className="min-w-0 flex-1 rounded-card border border-line bg-surface shadow-card">
                <header className="flex flex-wrap items-center gap-2.5 px-4 py-3">
                  <h3 className="flex items-center gap-1.5 text-sm font-semibold text-ink">
                    {label(labelKey)}
                    <HelpTip topic={topic} />
                  </h3>
                  <Chip tone={statusTone(status)}>
                    {statusLabel(status)}
                  </Chip>
                  {job && (
                    <span className="text-xs text-ink-mute">
                      <span className="ui-mono">#{job.id}</span>
                      {job.started_at && (
                        <> · {t("work.history.start")} {new Date(job.started_at).toLocaleString(locale)}</>
                      )}
                      {job.triggered_by && <> · {t("work.history.by")} {job.triggered_by}</>}
                    </span>
                  )}
                  <div className="ms-auto flex flex-wrap items-center gap-2">
                    {stageActions(key, job, status)}
                  </div>
                </header>

                <div className="space-y-3 px-4 pb-3.5">
                  {simple && <p className="text-xs text-ink-mute">{t(whatKey)}</p>}

                  {(status === "running" || status === "paused") && job?.progress && (
                        <JobProgressBlock
                          progress={job.progress}
                          status={job.status}
                          startedAt={job.started_at}
                        />
                  )}

                  {job?.error && <p className="text-xs text-danger">{job.error}</p>}

                  {job?.result && <JobResultChips result={job.result} />}

                  {(options !== null || previousRuns.length > 0 || job?.result) && (
                    <Disclosure
                      summary={
                        options !== null
                          ? t("work.details.options_and_history")
                          : t("work.details.history")
                      }
                    >
                      <div className="space-y-4">
                        {options !== null && (
                          <div>
                            <div className="mb-2 flex items-center gap-1.5 text-xs font-semibold text-ink-soft">
                              {label("hud.options")}
                              <HelpTip topic="options.advanced" />
                            </div>
                            {options}
                          </div>
                        )}

                        {previousRuns.length > 0 && (
                          <div>
                            <div className="mb-2 flex items-center gap-1.5 text-xs font-semibold text-ink-soft">
                              {label("hud.history")}
                              <HelpTip topic="job" />
                            </div>
                            <Table>
                              <thead>
                                <tr>
                                  <TH>#</TH>
                                  <TH>{label("col.status")}</TH>
                                  <TH>{t("work.history.by")}</TH>
                                  <TH>{t("work.history.start")}</TH>
                                  <TH>{t("work.history.end")}</TH>
                                  <TH>{t("work.history.result")}</TH>
                                </tr>
                              </thead>
                              <tbody>
                                {previousRuns.map((run) => (
                                  <TR key={run.id}>
                                    <TD className="ui-mono">{run.id}</TD>
                                    <TD>
                                      <Chip>{statusLabel(run.status)}</Chip>
                                    </TD>
                                    <TD className="text-xs text-ink-mute">{run.triggered_by ?? "—"}</TD>
                                    <TD className="text-xs text-ink-mute">
                                      {run.started_at
                                        ? new Date(run.started_at).toLocaleString(locale)
                                        : "—"}
                                    </TD>
                                    <TD className="text-xs text-ink-mute">
                                      {run.finished_at
                                        ? new Date(run.finished_at).toLocaleString(locale)
                                        : "—"}
                                    </TD>
                                    <TD className="text-xs text-ink-mute">
                                      {run.error ??
                                        (run.result
                                          ? Object.entries(run.result)
                                              .filter(
                                                ([k, v]) => k !== "work_id" && (typeof v !== "object" || v === null),
                                              )
                                              .slice(0, 4)
                                              .map(([k, v]) => `${k}: ${String(v)}`)
                                              .join(" · ")
                                          : "—")}
                                    </TD>
                                  </TR>
                                ))}
                              </tbody>
                            </Table>
                          </div>
                        )}
                      </div>
                    </Disclosure>
                  )}
                </div>
              </div>
            </li>
          );
        })}
      </ol>

      {/* Synthèse des chapitres (état global de l'œuvre) */}
      {Object.keys(detail.chapter_status).length > 0 && (
        <Panel
          className="mb-5"
          title={label("col.chapters")}
          actions={
            (detail.chapter_status.flagged ?? 0) > 0 && (
              <Link className={buttonClass("secondary", "sm")} to={`/works/${workId}/review`}>
                {t("work.link.review")}
                <HelpTip topic="review" />
              </Link>
            )
          }
        >
          <StatGrid>
            {Object.entries(detail.chapter_status).map(([status, count]) => {
              const key = CHAPTER_STATUS_KEY[status];
              return (
                <Stat
                  key={status}
                  label={key ? label(key) : status}
                  value={count}
                  tone={chapterStatusTone(status)}
                />
              );
            })}
          </StatGrid>
        </Panel>
      )}

      {/* Traductions publiées : flaggés, taux du traducteur, réparations
          (seconde chance) — les compteurs d'ablation de docs/rapport.md §6. */}
      {(detail.translations?.performed ?? 0) > 0 && (
        <Panel className="mb-5" title={t("work.translations.title")}>
          <TranslationStatsGrid stats={detail.translations} />
        </Panel>
      )}

      {/* Historique complet (toutes étapes confondues) */}
      <Collapsible
        className="mb-5"
        summary={
          <span className="flex items-center gap-1.5">
            {label("hud.history")}
            <HelpTip topic="job" />
          </span>
        }
      >
        <Table>
          <thead>
            <tr>
              <TH>#</TH>
              <TH>{t("work.history.stage")}</TH>
              <TH>{label("col.status")}</TH>
              <TH>{t("work.history.by")}</TH>
              <TH>{t("work.history.start")}</TH>
              <TH>{t("work.history.end")}</TH>
              <TH>{t("work.history.result")}</TH>
            </tr>
          </thead>
          <tbody>
            {[...detail.jobs].reverse().map((job) => (
              <TR key={job.id}>
                <TD className="ui-mono">{job.id}</TD>
                <TD>{stageLabelOf(job.stage)}</TD>
                <TD>
                  <Chip>{statusLabel(job.status)}</Chip>
                </TD>
                <TD className="text-xs text-ink-mute">{job.triggered_by ?? "—"}</TD>
                <TD className="text-xs text-ink-mute">
                  {job.started_at ? new Date(job.started_at).toLocaleString(locale) : "—"}
                </TD>
                <TD className="text-xs text-ink-mute">
                  {job.finished_at ? new Date(job.finished_at).toLocaleString(locale) : "—"}
                </TD>
                <TD className="text-xs text-ink-mute">
                  {job.status === "running" || job.status === "paused" ? (
                    job.progress ? (
                      <div className="min-w-44">
                    <JobProgressBlock
                      progress={job.progress}
                      status={status}
                      startedAt={job.started_at}
                    />
                      </div>
                    ) : (
                      "…"
                    )
                  ) : (
                    (job.error ?? (job.result ? JSON.stringify(job.result) : "—"))
                  )}
                </TD>
              </TR>
            ))}
            {detail.jobs.length === 0 && (
              <TEmpty colSpan={7}>{t("work.history.empty")}</TEmpty>
            )}
          </tbody>
        </Table>
      </Collapsible>

      {/* Cycle de vie de l'œuvre */}
      {canEdit && (
        <Panel
          title={t("work.lifecycle.title")}
          description={archived ? t("work.archived_hint") : undefined}
          actions={
            archived ? (
              <Button variant="quiet" size="sm" onClick={() => void purgeWork()} disabled={purge.isPending}>
                {purge.isPending ? t("work.btn.purge_pending") : t("work.btn.purge")}
              </Button>
            ) : (
              <Button variant="quiet" size="sm" onClick={() => void archiveWork()}>
                {t("work.btn.archive")}
              </Button>
            )
          }
        >
          <p className="text-xs text-ink-mute">{t("work.lifecycle.help")}</p>
        </Panel>
      )}

      {settingsOpen && (
        <TranslationSettingsDialog
          namePolicy={namePolicy}
          measurementPolicy={measurementPolicy}
          timeFormat={timeFormat}
          onNamePolicy={setNamePolicy}
          onMeasurementPolicy={setMeasurementPolicy}
          onTimeFormat={setTimeFormat}
          onSave={() => savePolicy.mutate()}
          onClose={() => setSettingsOpen(false)}
          saving={savePolicy.isPending}
          disabled={!canEdit || archived}
          origin={detail.translation_policy.origin}
          originTitle={detail.translation_policy.origin_title}
        />
      )}

      {policyWarning && (
        <PolicyWarningDialog
          onDefine={() => resolvePolicyWarning("settings")}
          onLaunchAnyway={() => resolvePolicyWarning("launch")}
          onCancel={() => resolvePolicyWarning("cancel")}
        />
      )}
    </WorkLayout>
  );
}
