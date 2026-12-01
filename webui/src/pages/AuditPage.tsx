/** Audit de cohérence : signalements, coûts LLM, configuration des rôles. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import {
  api,
  workQueryKey,
  type AuditFinding,
  type AuditFindingRecord,
  type Job,
  type JobConflict,
  type LlmCallsStats,
  type LlmConfig,
  type LlmTestResult,
  type WorkDetail,
} from "../api";
import { useAuth } from "../auth";
import { WorkLayout, useStatusLabel } from "../components/WorkLayout";
import { HelpNote, HelpTip, useConfirm } from "../help";
import { useI18n } from "../i18n";
import { Button, Chip, Panel, Table, TD, TH, TR, TEmpty, Toolbar, buttonClass, cn } from "../ui";
import { createJobRequest } from "./jobRequests";

const SEVERITY_KEYS: Record<string, string> = {
  blocking: "audit.severity.blocking",
  warning: "audit.severity.warning",
};

const RECORD_STATUS_KEYS: Record<string, string> = {
  open: "audit.status.open",
  reported: "audit.status.reported",
  repaired: "audit.status.repaired",
  remaining: "audit.status.remaining",
};

function severityTone(severity: string): "danger" | "warn" {
  return severity === "blocking" ? "danger" : "warn";
}

function recordStatusTone(status: string): "ok" | "warn" | "danger" | "neutral" {
  if (status === "repaired") return "ok";
  if (status === "remaining") return "danger";
  if (status === "open") return "warn";
  return "neutral";
}

function activeJob(job: Job | undefined): boolean {
  return job !== undefined && ["pending", "running", "paused", "stopping"].includes(job.status);
}

function LlmConfigCard() {
  const { hasRole } = useAuth();
  const { t } = useI18n();
  const canEdit = hasRole("editor");
  const [results, setResults] = useState<Record<string, LlmTestResult | "pending">>({});

  const config = useQuery({
    queryKey: ["llm-config"],
    queryFn: () => api<LlmConfig>("/llm/config"),
  });

  async function testRole(role: string) {
    setResults((r) => ({ ...r, [role]: "pending" }));
    try {
      const result = await api<LlmTestResult>("/llm/test", {
        method: "POST",
        body: JSON.stringify({ role }),
      });
      setResults((r) => ({ ...r, [role]: result }));
    } catch (err) {
      setResults((r) => ({
        ...r,
        [role]: {
          ok: false,
          role,
          model: null,
          latency_ms: null,
          cost_usd: null,
          response: null,
          error: err instanceof Error ? err.message : t("audit.error"),
        },
      }));
    }
  }

  return (
    <Panel
      title={
        <span className="flex items-center gap-1">
          {t("audit.config.title")}
          <HelpTip topic="audit.config" />
        </span>
      }
      description={
        <span>
          {t("audit.config.endpoint", { endpoint: config.data?.base_url ?? "—" })} ·{" "}
          {t("audit.config.prompts", { version: config.data?.prompts_version ?? "—" })} ·{" "}
          {t("audit.config.timeout", { seconds: config.data?.timeout_s ?? "—" })} ·{" "}
          {t("audit.config.note")}
        </span>
      }
    >
      <div className="mb-2 flex items-center gap-2">
        <Link to="/models" className={buttonClass("secondary", "sm")}>
          {t("models.audit.manage_link")}
        </Link>
        <span className="text-xs text-ink-mute">
          {config.data?.config_ready
            ? t("models.source.db")
            : t("models.source.incomplete")}
        </span>
      </div>
      <Table>
        <thead>
          <tr>
            <TH>{t("audit.config.col_role")}</TH>
            <TH>{t("audit.config.col_model")}</TH>
            <TH>{t("audit.config.col_spec")}</TH>
            <TH>{t("audit.config.col_test")}</TH>
          </tr>
        </thead>
        <tbody>
          {config.data?.roles.map((r) => {
            const result = results[r.role];
            return (
              <TR key={r.role}>
                <TD>
                  <span className="flex items-center gap-1 font-medium">
                    {r.role}
                    <HelpTip topic="term.llm" />
                  </span>
                </TD>
                <TD className="ui-mono">{r.model}</TD>
                <TD className="text-xs text-ink-mute">{r.spec}</TD>
                <TD>
                  <Toolbar>
                    {canEdit && (
                      <Button
                        size="sm"
                        busy={result === "pending"}
                        onClick={() => void testRole(r.role)}
                      >
                        {result === "pending" ? "…" : t("audit.config.test_button")}
                        <HelpTip topic="audit.config" />
                      </Button>
                    )}
                    {result && result !== "pending" && (
                      <span
                        className={cn(
                          "text-xs",
                          result.ok ? "text-ok" : "text-danger",
                        )}
                      >
                        {result.ok
                          ? t("audit.config.test_result", {
                              model: result.model ?? "?",
                              latency: result.latency_ms ?? "?",
                              cost: (result.cost_usd ?? 0).toFixed(6),
                            })
                          : result.error}
                      </span>
                    )}
                  </Toolbar>
                </TD>
              </TR>
            );
          })}
        </tbody>
      </Table>
    </Panel>
  );
}

export function AuditPage() {
  const { workId = "" } = useParams();
  const { hasRole } = useAuth();
  const canEdit = hasRole("editor");
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const { t } = useI18n();
  const statusLabel = useStatusLabel();
  const [message, setMessage] = useState<string | null>(null);

  const findings = useQuery({
    queryKey: ["audit-findings", workId],
    queryFn: () => api<AuditFinding[]>(`/works/${workId}/audit`),
  });
  const costs = useQuery({
    queryKey: ["llm-calls"],
    queryFn: () => api<LlmCallsStats>("/llm-calls"),
  });

  // La boucle fermée (G-1) écrit des rondes ; l'écran suit le job d'audit via
  // l'état partagé de l'œuvre (`workQueryKey`, rafraîchi par SSE) et recharge
  // la trace persistée dès qu'une nouvelle ronde est commitée.
  const work = useQuery({
    queryKey: workQueryKey(workId),
    queryFn: () => api<WorkDetail>(`/works/${workId}`),
    refetchInterval: (query) =>
      (query.state.data?.jobs ?? []).some((job) => activeJob(job)) ? 3000 : false,
  });
  const auditJob = [...(work.data?.jobs ?? [])]
    .filter((job) => job.stage === "audit")
    .sort((a, b) => b.id - a.id)[0];
  const running = activeJob(auditJob);
  const history = useQuery({
    queryKey: ["audit-history", workId],
    queryFn: () => api<AuditFindingRecord[]>(`/works/${workId}/audit/history`),
    refetchInterval: running ? 3000 : false,
  });

  // Dernier rafraîchissement de la trace à la fin du job (le poll s'arrête
  // avec le statut, la dernière ronde peut avoir été commitée après lui).
  const previousJobStatus = useRef<string | undefined>(undefined);
  useEffect(() => {
    const status = auditJob?.status;
    if (previousJobStatus.current && previousJobStatus.current !== status) {
      void queryClient.invalidateQueries({ queryKey: ["audit-history", workId] });
      void queryClient.invalidateQueries({ queryKey: ["audit-findings", workId] });
    }
    previousJobStatus.current = status;
  }, [auditJob?.status, queryClient, workId]);

  const launch = useMutation({
    mutationFn: (input: { stopActive: boolean; stopJobIds?: number[] }) => {
      const request = createJobRequest(workId, {
        stage: "audit",
        params: {},
        stopActive: input.stopActive,
        stopJobIds: input.stopJobIds,
      });
      return api<Job>(request.path, request.options);
    },
    onSuccess: (job) => {
      setMessage(t("audit.run.started", { job: job.id }));
      void queryClient.invalidateQueries({ queryKey: workQueryKey(workId) });
      void queryClient.invalidateQueries({ queryKey: ["audit-history", workId] });
    },
    onError: (err) => setMessage(err instanceof Error ? err.message : t("audit.error")),
  });

  async function runAudit() {
    let conflicts: JobConflict[];
    try {
      conflicts = await api<JobConflict[]>(`/works/${workId}/jobs/conflicts?stage=audit`);
    } catch (err) {
      setMessage(err instanceof Error ? err.message : t("audit.error"));
      return;
    }
    // Jobs externes (non arrêtables en force) : on refuse plutôt que d'ignorer
    // le conflit. Les jobs arrêtables sont repris, comme sur la vue Travail.
    if (conflicts.some((conflict) => !conflict.hard_stoppable)) {
      setMessage(t("audit.run.conflict"));
      return;
    }
    const takeover = conflicts.length > 0;
    const ok = await confirm({
      title: t("audit.run.confirm_title"),
      message: t("audit.run.confirm_message"),
      topic: "stage.audit",
      consequences: [
        t("audit.run.consequence_blocking"),
        t("audit.run.consequence_warning"),
        t("audit.run.consequence_cost"),
      ],
      confirmLabel: t("audit.run.button"),
    });
    if (ok) {
      launch.mutate({
        stopActive: takeover,
        stopJobIds: takeover ? conflicts.map((conflict) => conflict.id) : undefined,
      });
    }
  }

  const invalidate = useMutation({
    mutationFn: () =>
      api<{ stale_chapters: number[]; segment_count: number }>(`/works/${workId}/invalidate`, {
        method: "POST",
      }),
    onSuccess: (data) => {
      setMessage(
        t("audit.invalidation_result", {
          chapters: data.stale_chapters.length,
          segments: data.segment_count,
        }),
      );
      void queryClient.invalidateQueries({ queryKey: ["audit-findings", workId] });
    },
    onError: (err) => setMessage(err instanceof Error ? err.message : t("audit.error")),
  });

  async function invalidateAll() {
    const ok = await confirm({
      title: t("audit.invalidate.confirm_title"),
      message: t("audit.invalidate.confirm_message"),
      topic: "audit.invalidate",
      consequences: [
        t("audit.invalidate.consequence_keep"),
        t("audit.invalidate.consequence_queue"),
      ],
      confirmLabel: t("audit.invalidate.confirm_button"),
    });
    if (ok) {
      invalidate.mutate();
    }
  }

  return (
    <WorkLayout>
      {message && (
        <HelpNote tone="warning" className="mb-4">
          {message}
        </HelpNote>
      )}

      <HelpNote topic="audit" className="mb-5">
        <p>{t("audit.intro")}</p>
      </HelpNote>

      <Panel
        className="mb-5"
        title={
          <span className="flex items-center gap-1">
            {t("audit.run.title")}
            <HelpTip topic="stage.audit" />
          </span>
        }
        actions={
          canEdit && (
            <Button size="sm" busy={launch.isPending} onClick={() => void runAudit()}>
              {t("audit.run.button")}
              <HelpTip topic="stage.audit" />
            </Button>
          )
        }
      >
        <p className="mb-2 text-sm text-ink-soft">{t("audit.run.intro")}</p>
        {auditJob ? (
          <div className="flex flex-wrap items-center gap-2 text-xs text-ink-mute">
            <Chip tone={running ? "run" : auditJob.status === "failed" ? "danger" : "neutral"}>
              {statusLabel(auditJob.status)}
            </Chip>
            <span className="ui-mono">#{auditJob.id}</span>
            {typeof auditJob.result?.rounds === "number" && (
              <span>
                {t("audit.run.last_summary", {
                  rounds: auditJob.result.rounds,
                  repaired:
                    typeof auditJob.result.repaired_segments === "number"
                      ? auditJob.result.repaired_segments
                      : 0,
                  remaining:
                    typeof auditJob.result.remaining_blocking === "number"
                      ? auditJob.result.remaining_blocking
                      : 0,
                })}
              </span>
            )}
            {auditJob.error && <span className="text-danger">{auditJob.error}</span>}
          </div>
        ) : (
          <p className="text-xs text-ink-mute">{t("audit.run.never")}</p>
        )}
      </Panel>

      <Panel
        className="mb-5"
        title={
          <span className="flex items-center gap-1">
            {t("audit.findings.title")}
            <HelpTip topic="audit.findings" />
          </span>
        }
        actions={
          canEdit && (
            <>
              <Button size="sm" onClick={() => void invalidateAll()}>
                {t("audit.invalidate.button")}
                <HelpTip topic="audit.invalidate" />
              </Button>
              <Link className={buttonClass("primary", "sm")} to={`/works/${workId}/bible`}>
                {t("audit.findings.fix_in_glossary")}
                <HelpTip topic="bible" />
              </Link>
            </>
          )
        }
      >
        <Table>
          <thead>
            <tr>
              <TH>{t("audit.severity.header")}</TH>
              <TH>{t("audit.findings.type_header")}</TH>
              <TH>{t("audit.findings.item_header")}</TH>
              <TH>{t("audit.findings.paragraph_header")}</TH>
              <TH>{t("audit.findings.detail_header")}</TH>
            </tr>
          </thead>
          <tbody>
            {findings.data?.map((f, i) => (
              <TR key={i}>
                <TD>
                  <Chip tone={severityTone(f.severity)}>
                    {t(SEVERITY_KEYS[f.severity] ?? "audit.severity.warning")}
                  </Chip>
                </TD>
                <TD>
                  <span className="font-medium">{f.kind}</span>
                </TD>
                <TD className="ui-mono text-xs">{f.entity_id ?? "—"}</TD>
                <TD className="ui-mono text-xs">{f.segment_id ?? "—"}</TD>
                <TD className="text-xs text-ink-mute">{f.details}</TD>
              </TR>
            ))}
            {findings.data?.length === 0 && (
              <TEmpty colSpan={5}>{t("audit.findings.empty")}</TEmpty>
            )}
          </tbody>
        </Table>
      </Panel>

      <Panel
        className="mb-5"
        title={
          <span className="flex items-center gap-1">
            {t("audit.history.title")}
            <HelpTip topic="audit.findings" />
          </span>
        }
        description={t("audit.history.intro")}
      >
        <Table>
          <thead>
            <tr>
              <TH>{t("audit.history.round_header")}</TH>
              <TH>{t("audit.severity.header")}</TH>
              <TH>{t("audit.history.status_header")}</TH>
              <TH>{t("audit.findings.type_header")}</TH>
              <TH>{t("audit.findings.item_header")}</TH>
              <TH>{t("audit.findings.paragraph_header")}</TH>
              <TH>{t("audit.findings.detail_header")}</TH>
            </tr>
          </thead>
          <tbody>
            {history.data?.map((record) => (
              <TR key={record.id}>
                <TD className="tabular-nums">{record.round}</TD>
                <TD>
                  <Chip tone={severityTone(record.severity)}>
                    {t(SEVERITY_KEYS[record.severity] ?? "audit.severity.warning")}
                  </Chip>
                </TD>
                <TD>
                  <Chip tone={recordStatusTone(record.status)}>
                    {t(RECORD_STATUS_KEYS[record.status] ?? "audit.status.open")}
                  </Chip>
                </TD>
                <TD>
                  <span className="font-medium">{record.kind}</span>
                </TD>
                <TD className="ui-mono text-xs">{record.entity_id ?? "—"}</TD>
                <TD className="ui-mono text-xs">{record.segment_id ?? "—"}</TD>
                <TD className="text-xs text-ink-mute">{record.details}</TD>
              </TR>
            ))}
            {history.data?.length === 0 && (
              <TEmpty colSpan={7}>{t("audit.history.empty")}</TEmpty>
            )}
          </tbody>
        </Table>
      </Panel>

      <Panel
        className="mb-5"
        title={
          <span className="flex items-center gap-1">
            {t("audit.costs.title")}
            <HelpTip topic="audit.costs" />
          </span>
        }
      >
        <Table>
          <thead>
            <tr>
              <TH>{t("audit.costs.role_header")}</TH>
              <TH>{t("audit.costs.calls_header")}</TH>
              <TH>{t("audit.costs.input_header")}</TH>
              <TH>{t("audit.costs.output_header")}</TH>
              <TH>{t("audit.costs.cost_header")}</TH>
            </tr>
          </thead>
          <tbody>
            {costs.data?.by_role.map((r) => (
              <TR key={r.role}>
                <TD>{r.role}</TD>
                <TD className="tabular-nums">{r.calls}</TD>
                <TD className="tabular-nums">{r.input_tokens}</TD>
                <TD className="tabular-nums">{r.output_tokens}</TD>
                <TD className="tabular-nums">{r.cost_usd.toFixed(6)} $</TD>
              </TR>
            ))}
          </tbody>
          <tfoot>
            <tr className="border-t border-line-strong text-sm font-semibold text-ink">
              <td className="px-3 py-2.5">{t("audit.costs.total_row")}</td>
              <td className="px-3 py-2.5 tabular-nums">{costs.data?.total_calls ?? 0}</td>
              <td className="px-3 py-2.5">—</td>
              <td className="px-3 py-2.5">—</td>
              <td className="px-3 py-2.5 tabular-nums">
                {(costs.data?.total_cost_usd ?? 0).toFixed(6)} $
              </td>
            </tr>
          </tfoot>
        </Table>
      </Panel>

      <LlmConfigCard />
    </WorkLayout>
  );
}
