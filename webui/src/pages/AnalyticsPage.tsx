/** Ecran Analytics (W7) : statistiques read-only de l'instance.
 *
 * Aucune ecriture, aucun appel LLM : uniquement `GET /api/analytics`, dont les
 * agregats sont calcules en SQL cote serveur (aucune ligne par segment, aucun
 * prompt, aucun secret, aucun texte d'histoire).
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import {
  api,
  type Analytics,
  type AnalyticsCostBreakdown,
  type AnalyticsResetResult,
  type Work,
} from "../api";
import { useAuth } from "../auth";
import { HelpNote, HelpTip, useConfirm } from "../help";
import { useI18n } from "../i18n";
import {
  Button,
  Chip,
  EmptyState,
  PageHeader,
  Panel,
  Select,
  Stat,
  StatGrid,
  Table,
  TD,
  TH,
  TR,
  TEmpty,
  Toolbar,
} from "../ui";

const PERIODS = [7, 30, 90, 0] as const;

const RESET_INVALIDATED_KEYS = [
  ["analytics"],
  ["budget"],
  ["works"],
  ["work"],
  ["llm-calls"],
  ["llm-payload"],
  ["live"],
  ["audit-log"],
];

function percent(value: number): string {
  return `${value.toFixed(1)} %`;
}

function money(value: number): string {
  return `$${value.toFixed(6)}`;
}

function seconds(value: number): string {
  if (!Number.isFinite(value) || value <= 0) return "0 s";
  if (value < 60) return `${value.toFixed(1)} s`;
  const minutes = Math.floor(value / 60);
  const rest = Math.round(value - minutes * 60);
  return `${minutes} min ${rest} s`;
}

function count(value: number): string {
  return value.toLocaleString();
}

function jobStatusLabel(
  status: string,
  t: (key: string, params?: Record<string, string | number>) => string,
): string {
  const key = `analytics.jstatus.${status}`;
  const label = t(key);
  return label === key ? status : label;
}

function num(value: number): string {
  return value.toLocaleString();
}

/** Ordre stable des statuts de traduction affiches dans le panneau qualite. */
const TRANSLATION_STATUSES = ["accepted", "flagged", "draft", "rejected", "superseded"] as const;

function BreakdownTable({
  title,
  rows,
}: {
  title: string;
  rows: AnalyticsCostBreakdown[];
}) {
  const { t } = useI18n();
  const maxCost = useMemo(
    () => rows.reduce((max, row) => Math.max(max, row.cost_usd), 0),
    [rows],
  );
  return (
    <div>
      <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-ink-mute">
        {title}
      </h3>
      {rows.length === 0 ? (
        <p className="text-xs text-ink-mute">{t("analytics.empty_breakdown")}</p>
      ) : (
        <Table>
          <thead>
            <tr>
              <TH>{t("analytics.key")}</TH>
              <TH className="text-right">{t("analytics.calls")}</TH>
              <TH className="text-right">{t("analytics.input_tokens")}</TH>
              <TH className="text-right">{t("analytics.output_tokens")}</TH>
              <TH className="text-right">{t("analytics.cost_usd")}</TH>
              <TH className="text-right">{t("analytics.avg_latency")}</TH>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <TR key={row.key || "unknown"}>
                <TD>
                  <span className="font-medium">{row.key || t("analytics.unknown")}</span>
                  <span className="mt-1 block h-1.5 w-full max-w-48 overflow-hidden rounded-full bg-surface-2">
                    <span
                      className="block h-full rounded-full bg-accent"
                      style={{
                        width: maxCost > 0 ? `${Math.max(2, (row.cost_usd / maxCost) * 100)}%` : "0%",
                      }}
                      aria-hidden="true"
                    />
                  </span>
                </TD>
                <TD className="text-right tabular-nums">{count(row.calls)}</TD>
                <TD className="text-right tabular-nums">{num(row.input_tokens)}</TD>
                <TD className="text-right tabular-nums">{num(row.output_tokens)}</TD>
                <TD className="text-right tabular-nums">{money(row.cost_usd)}</TD>
                <TD className="text-right tabular-nums">{row.avg_latency_ms.toFixed(0)} ms</TD>
              </TR>
            ))}
          </tbody>
        </Table>
      )}
    </div>
  );
}

export function AnalyticsPage() {
  const { t } = useI18n();
  const { hasRole } = useAuth();
  const canEdit = hasRole("editor");
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const [days, setDays] = useState<number>(30);
  const [workId, setWorkId] = useState<string>("");

  const works = useQuery({ queryKey: ["works"], queryFn: () => api<Work[]>("/works") });
  const analytics = useQuery({
    queryKey: ["analytics", workId, days],
    queryFn: () => {
      const params = new URLSearchParams();
      if (workId) params.set("work_id", workId);
      params.set("days", String(days));
      return api<Analytics>(`/analytics?${params.toString()}`);
    },
  });

  const reset = useMutation({
    mutationFn: () =>
      api<AnalyticsResetResult>("/analytics/reset", {
        method: "POST",
        body: JSON.stringify(workId ? { work_id: workId } : {}),
      }),
    onSuccess: () => {
      for (const key of RESET_INVALIDATED_KEYS) {
        void queryClient.invalidateQueries({ queryKey: key });
      }
    },
  });

  async function resetAnalytics() {
    const selected = works.data?.find((work) => work.id === workId);
    const ok = await confirm({
      title: t("analytics.reset_title"),
      message: workId
        ? t("analytics.reset_message_work", { work: selected?.title ?? workId })
        : t("analytics.reset_message_all"),
      topic: "analytics.cost",
      consequences: [
        t("analytics.reset_consequence_1"),
        t("analytics.reset_consequence_2"),
        t("analytics.reset_consequence_3"),
      ],
      confirmLabel: t("analytics.reset_confirm"),
      danger: true,
    });
    if (ok) {
      reset.mutate();
    }
  }

  const data = analytics.data;

  const error = analytics.error;
  const isEmpty =
    data !== undefined &&
    data.volumes.works.total === 0 &&
    data.volumes.chapters.total === 0 &&
    data.volumes.segments.total === 0 &&
    data.cost.totals.calls === 0 &&
    data.throughput.jobs.total === 0 &&
    data.throughput.runs.count === 0;

  return (
    <section>
      <PageHeader
        title={
          <span className="flex items-center gap-1">
            {t("analytics.title")}
            <HelpTip topic="analytics.overview" />
          </span>
        }
        meta={
          data && (
            <Chip tone={data.window.all_time ? "neutral" : "accent"}>
              {data.window.all_time
                ? t("analytics.period_all_time")
                : t("analytics.period_days", { days: data.window.days })}
            </Chip>
          )
        }
        actions={
          <Toolbar>
            <label className="flex items-center gap-2 text-sm text-ink-soft">
              <span className="sr-only">{t("analytics.period_label")}</span>
              <Select
                className="w-36"
                value={String(days)}
                onChange={(event) => setDays(Number(event.target.value))}
                aria-label={t("analytics.period_label")}
              >
                {PERIODS.map((period) => (
                  <option key={period} value={String(period)}>
                    {period === 0
                      ? t("analytics.period_all_time")
                      : t("analytics.period_days", { days: period })}
                  </option>
                ))}
              </Select>
            </label>
            <label className="flex items-center gap-2 text-sm text-ink-soft">
              <span className="sr-only">{t("analytics.work_label")}</span>
              <Select
                className="w-52"
                value={workId}
                onChange={(event) => setWorkId(event.target.value)}
                aria-label={t("analytics.work_label")}
              >
                <option value="">{t("analytics.work_all")}</option>
                {(works.data ?? []).map((work) => (
                  <option key={work.id} value={work.id}>
                    {work.title}
                  </option>
                ))}
              </Select>
            </label>
            {canEdit && (
              <Button
                size="sm"
                variant="quiet"
                disabled={reset.isPending}
                onClick={() => void resetAnalytics()}
              >
                {reset.isPending ? t("analytics.reset_pending") : t("analytics.reset")}
              </Button>
            )}
          </Toolbar>
        }
      >
        <p>{t("analytics.intro")}</p>
      </PageHeader>

      {error && (
        <HelpNote tone="danger" className="mb-4">
          {error instanceof Error ? error.message : t("common.error")}
        </HelpNote>
      )}

      {reset.error && (
        <HelpNote tone="danger" className="mb-4">
          {reset.error instanceof Error ? reset.error.message : t("common.error")}
        </HelpNote>
      )}

      {reset.data && (
        <HelpNote tone="success" className="mb-4">
          {t("analytics.reset_done", { count: reset.data.deleted })}
        </HelpNote>
      )}

      {analytics.isLoading && !data && (
        <p className="text-sm text-ink-mute">{t("common.loading")}</p>
      )}

      {isEmpty && <EmptyState title={t("analytics.empty_title")}>{t("analytics.empty_body")}</EmptyState>}

      {data && !isEmpty && (
        <>
          <StatGrid>
            <Stat label={t("analytics.kpi_works")} value={count(data.volumes.works.total)} hint={t("analytics.kpi_works_hint", { archived: data.volumes.works.archived })} />
            <Stat
              label={t("analytics.kpi_chapters")}
              value={percent(data.volumes.chapters.translated_pct)}
              hint={t("analytics.count_of_total", {
                count: data.volumes.chapters.translated,
                total: data.volumes.chapters.total,
              })}
              tone="ok"
            />
            <Stat
              label={t("analytics.kpi_segments")}
              value={percent(data.volumes.segments.coverage_pct)}
              hint={t("analytics.count_of_total", {
                count: data.volumes.segments.translated,
                total: data.volumes.segments.total,
              })}
              tone="ok"
            />
            <Stat
              label={t("analytics.kpi_cost")}
              value={money(data.cost.totals.cost_usd)}
              hint={t("analytics.kpi_budget", {
                ratio: percent(data.cost.budget.ratio * 100),
              })}
            />
            <Stat label={t("analytics.kpi_calls")} value={count(data.cost.totals.calls)} hint={t("analytics.kpi_tokens", { input: num(data.cost.totals.input_tokens), output: num(data.cost.totals.output_tokens) })} />
            <Stat
              label={t("analytics.kpi_flagged")}
              value={percent(data.quality.flagged_pct)}
              hint={t("analytics.count_of_total", {
                count: data.quality.translations.flagged,
                total: data.quality.translations.performed,
              })}
              tone={data.quality.flagged_pct >= 10 ? "warn" : "neutral"}
            />
          </StatGrid>

          <Panel
            className="mt-5"
            title={
              <span className="flex items-center gap-1">
                {t("analytics.volumes_title")}
                <HelpTip topic="analytics.volumes" />
              </span>
            }
            description={t("analytics.volumes_note")}
          >
            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
              <div>
                <h3 className="mb-1 text-xs font-semibold uppercase tracking-wide text-ink-mute">
                  {t("analytics.works")}
                </h3>
                <p className="text-sm text-ink">
                  {t("analytics.volumes_works", {
                    total: data.volumes.works.total,
                    active: data.volumes.works.active,
                    archived: data.volumes.works.archived,
                  })}
                </p>
              </div>
              <div>
                <h3 className="mb-1 text-xs font-semibold uppercase tracking-wide text-ink-mute">
                  {t("analytics.chapters")}
                </h3>
                <p className="text-sm text-ink">
                  {t("analytics.volumes_chapters", {
                    total: data.volumes.chapters.total,
                    ingested: data.volumes.chapters.ingested,
                    stale: data.volumes.chapters.stale,
                    flagged: data.volumes.chapters.flagged,
                  })}
                </p>
              </div>
              <div>
                <h3 className="mb-1 text-xs font-semibold uppercase tracking-wide text-ink-mute">
                  {t("analytics.segments")}
                </h3>
                <p className="text-sm text-ink">
                  {t("analytics.volumes_segments", {
                    total: data.volumes.segments.total,
                    draft: data.volumes.segments.draft,
                    flagged: data.volumes.segments.flagged,
                    finalized: data.volumes.segments.finalized,
                  })}
                </p>
              </div>
              <div>
                <h3 className="mb-1 text-xs font-semibold uppercase tracking-wide text-ink-mute">
                  {t("analytics.entities")}
                </h3>
                <p className="text-sm text-ink">
                  {t("analytics.volumes_entities", {
                    total: data.volumes.entities.total,
                    aliases: data.volumes.entities.aliases,
                    decisions: data.volumes.entities.decisions,
                    unknown: data.volumes.entities.unknown_gender,
                  })}
                </p>
              </div>
            </div>
          </Panel>

          <Panel
            className="mt-5"
            title={
              <span className="flex items-center gap-1">
                {t("analytics.quality_title")}
                <HelpTip topic="analytics.quality" />
              </span>
            }
            description={t("analytics.quality_note")}
          >
            <div className="grid gap-5 lg:grid-cols-2">
              <div>
                <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-ink-mute">
                  {t("analytics.translations_title")}
                </h3>
                <Table>
                  <thead>
                    <tr>
                      <TH>{t("analytics.status")}</TH>
                      <TH className="text-right">{t("analytics.count")}</TH>
                    </tr>
                  </thead>
                  <tbody>
                    {TRANSLATION_STATUSES.map((status) => (
                      <TR key={status}>
                        <TD>{t(`analytics.tstatus.${status}`)}</TD>
                        <TD className="text-right tabular-nums">
                          {count(data.quality.translations[status])}
                        </TD>
                      </TR>
                    ))}
                  </tbody>
                </Table>
                <p className="mt-2 text-xs text-ink-mute">
                  {t("analytics.performed_note", {
                    performed: data.quality.translations.performed,
                    total: data.quality.translations.total,
                  })}
                </p>
              </div>

              <div>
                <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-ink-mute">
                  {t("analytics.qa_title")}
                </h3>
                <div className="grid gap-3 sm:grid-cols-2">
                  <div>
                    <p className="mb-1 text-xs font-medium text-ink-mute">
                      {t("analytics.qa_by_verdict")}
                    </p>
                    <ul className="space-y-1 text-sm">
                      {Object.entries(data.quality.qa.by_verdict).length === 0 && (
                        <li className="text-xs text-ink-mute">{t("analytics.no_data")}</li>
                      )}
                      {Object.entries(data.quality.qa.by_verdict).map(([verdict, value]) => (
                        <li key={verdict} className="flex items-center justify-between gap-2">
                          <span className="text-ink-soft">{verdict}</span>
                          <span className="tabular-nums text-ink">{count(value)}</span>
                        </li>
                      ))}
                    </ul>
                  </div>
                  <div>
                    <p className="mb-1 text-xs font-medium text-ink-mute">
                      {t("analytics.qa_by_kind")}
                    </p>
                    <ul className="space-y-1 text-sm">
                      {Object.entries(data.quality.qa.by_kind).length === 0 && (
                        <li className="text-xs text-ink-mute">{t("analytics.no_data")}</li>
                      )}
                      {Object.entries(data.quality.qa.by_kind).map(([kind, value]) => (
                        <li key={kind} className="flex items-center justify-between gap-2">
                          <span className="text-ink-soft">{kind}</span>
                          <span className="tabular-nums text-ink">{count(value)}</span>
                        </li>
                      ))}
                    </ul>
                  </div>
                </div>
                <p className="mt-3 text-sm text-ink-soft">
                  {t("analytics.second_chance_summary", {
                    attempted: data.quality.second_chance.attempted,
                    repaired: data.quality.second_chance.repaired,
                    flagged: data.quality.second_chance.flagged_original,
                    pct: percent(data.quality.second_chance.repair_pct),
                  })}
                </p>
              </div>
            </div>
          </Panel>

          <Panel
            className="mt-5"
            title={
              <span className="flex items-center gap-1">
                {t("analytics.cost_title")}
                <HelpTip topic="analytics.cost" />
              </span>
            }
            description={t("analytics.cost_note", {
              avg: data.cost.totals.avg_latency_ms.toFixed(0),
              max: data.cost.totals.max_latency_ms,
              budget: money(data.cost.budget.spent_usd),
              limit: data.cost.budget.limit_usd.toFixed(2),
            })}
          >
            <div className="grid gap-5 xl:grid-cols-3">
              <BreakdownTable title={t("analytics.by_role")} rows={data.cost.by_role} />
              <BreakdownTable title={t("analytics.by_model")} rows={data.cost.by_model} />
              <BreakdownTable title={t("analytics.by_backend")} rows={data.cost.by_backend} />
            </div>
          </Panel>

          <Panel
            className="mt-5"
            title={
              <span className="flex items-center gap-1">
                {t("analytics.throughput_title")}
                <HelpTip topic="analytics.throughput" />
              </span>
            }
            description={t("analytics.throughput_note", {
              avg: seconds(data.throughput.jobs.avg_duration_s),
              runs: data.throughput.runs.count,
            })}
          >
            <div className="grid gap-5 lg:grid-cols-2">
              <div>
                <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-ink-mute">
                  {t("analytics.jobs_title")}
                </h3>
                <p className="mb-2 text-sm text-ink-soft">
                  {t("analytics.jobs_summary", {
                    total: data.throughput.jobs.total,
                    succeeded: data.throughput.jobs.succeeded,
                    failed: data.throughput.jobs.failed,
                    canceled: data.throughput.jobs.canceled,
                  })}
                </p>
                <Table>
                  <thead>
                    <tr>
                      <TH>{t("analytics.status")}</TH>
                      <TH className="text-right">{t("analytics.count")}</TH>
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries(data.throughput.jobs.by_status).length === 0 && (
                      <TEmpty colSpan={2}>{t("analytics.no_data")}</TEmpty>
                    )}
                    {Object.entries(data.throughput.jobs.by_status).map(([status, value]) => (
                      <TR key={status}>
                        <TD>{jobStatusLabel(status, t)}</TD>
                        <TD className="text-right tabular-nums">{count(value)}</TD>
                      </TR>
                    ))}
                  </tbody>
                </Table>
              </div>

              <div>
                <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-ink-mute">
                  {t("analytics.runs_title")}
                </h3>
                {data.throughput.runs.latest ? (
                  <p className="mb-2 text-sm text-ink-soft">
                    {t("analytics.latest_run", {
                      id: data.throughput.runs.latest.id,
                      status: data.throughput.runs.latest.status,
                      version: data.throughput.runs.latest.prompts_version ?? "-",
                      bible: data.throughput.runs.latest.bible_version ?? "-",
                    })}
                  </p>
                ) : (
                  <p className="mb-2 text-xs text-ink-mute">{t("analytics.no_data")}</p>
                )}
                <Table>
                  <thead>
                    <tr>
                      <TH>{t("analytics.run")}</TH>
                      <TH>{t("analytics.status")}</TH>
                      <TH>{t("analytics.started")}</TH>
                    </tr>
                  </thead>
                  <tbody>
                    {data.throughput.runs.items.length === 0 && (
                      <TEmpty colSpan={3}>{t("analytics.no_data")}</TEmpty>
                    )}
                    {data.throughput.runs.items.map((run) => (
                      <TR key={run.id}>
                        <TD className="ui-mono text-xs">{run.id}</TD>
                        <TD>{jobStatusLabel(run.status, t)}</TD>
                        <TD className="text-xs text-ink-mute">
                          {new Date(run.started_at).toLocaleString()}
                        </TD>
                      </TR>
                    ))}
                  </tbody>
                </Table>
              </div>
            </div>

            <div className="mt-5">
              <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-ink-mute">
                {t("analytics.failed_jobs_title")}
              </h3>
              {data.throughput.failed_jobs.length === 0 ? (
                <p className="text-xs text-ink-mute">{t("analytics.failed_jobs_empty")}</p>
              ) : (
                <Table>
                  <thead>
                    <tr>
                      <TH>{t("analytics.work")}</TH>
                      <TH>{t("analytics.stage")}</TH>
                      <TH>{t("analytics.error")}</TH>
                      <TH>{t("analytics.finished")}</TH>
                    </tr>
                  </thead>
                  <tbody>
                    {data.throughput.failed_jobs.map((job) => (
                      <TR key={job.id}>
                        <TD>{job.work_title ?? job.work_id}</TD>
                        <TD>{job.stage}</TD>
                        <TD className="text-xs text-ink-soft">{job.error ?? "-"}</TD>
                        <TD className="text-xs text-ink-mute">
                          {job.finished_at ? new Date(job.finished_at).toLocaleString() : "-"}
                        </TD>
                      </TR>
                    ))}
                  </tbody>
                </Table>
              )}
            </div>
          </Panel>
        </>
      )}
    </section>
  );
}

export default AnalyticsPage;
