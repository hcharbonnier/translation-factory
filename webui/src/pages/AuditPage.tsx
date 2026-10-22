/** Audit de cohérence : signalements, coûts LLM, configuration des rôles. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import {
  api,
  type AuditFinding,
  type LlmCallsStats,
  type LlmConfig,
  type LlmTestResult,
} from "../api";
import { useAuth } from "../auth";
import { WorkLayout } from "../components/WorkLayout";
import { HelpNote, HelpTip, useConfirm } from "../help";
import { useI18n } from "../i18n";
import { Button, Panel, Table, TD, TH, TR, TEmpty, Toolbar, buttonClass, cn } from "../ui";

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
          {t("audit.config.batch", {
            state: config.data?.batch_enabled
              ? t("audit.config.batch_on")
              : t("audit.config.batch_off"),
          })}{" "}
          {t("audit.config.note_start")}
          <code className="ui-mono text-[11px]">.env</code> /{" "}
          <code className="ui-mono text-[11px]">models.yaml</code>
          {t("audit.config.note_end")}
        </span>
      }
    >
      <Table>
        <thead>
          <tr>
            <TH>{t("audit.config.col_role")}</TH>
            <TH>{t("audit.config.col_model")}</TH>
            <TH>{t("audit.config.col_fallback")}</TH>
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
                <TD className="text-xs text-ink-mute">{r.fallback ?? "—"}</TD>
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
                              cost: (result.cost_usd ?? 0).toFixed(4),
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
  const [message, setMessage] = useState<string | null>(null);

  const findings = useQuery({
    queryKey: ["audit-findings", workId],
    queryFn: () => api<AuditFinding[]>(`/works/${workId}/audit`),
  });
  const costs = useQuery({
    queryKey: ["llm-calls"],
    queryFn: () => api<LlmCallsStats>("/llm-calls"),
  });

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
                  <span className="font-medium">{f.kind}</span>
                </TD>
                <TD className="ui-mono text-xs">{f.entity_id ?? "—"}</TD>
                <TD className="ui-mono text-xs">{f.segment_id ?? "—"}</TD>
                <TD className="text-xs text-ink-mute">{f.details}</TD>
              </TR>
            ))}
            {findings.data?.length === 0 && (
              <TEmpty colSpan={4}>{t("audit.findings.empty")}</TEmpty>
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
                <TD className="tabular-nums">{r.cost_usd.toFixed(4)} $</TD>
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
                {(costs.data?.total_cost_usd ?? 0).toFixed(4)} $
              </td>
            </tr>
          </tfoot>
        </Table>
      </Panel>

      <LlmConfigCard />
    </WorkLayout>
  );
}
