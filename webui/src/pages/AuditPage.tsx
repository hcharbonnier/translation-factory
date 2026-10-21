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
import { HelpNote, HelpTip, useConfirm } from "../help";
import { useI18n } from "../i18n";

const BTN = "rounded border border-slate-300 dark:border-slate-700 px-3 py-1.5 text-sm hover:bg-slate-100 dark:hover:bg-slate-800";
const BTN_PRIMARY = "rounded bg-slate-900 dark:bg-slate-100 px-3 py-1.5 text-sm text-white dark:text-slate-900 hover:bg-slate-700 dark:hover:bg-white";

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
    <div className="mb-6 rounded bg-white p-4 shadow dark:bg-slate-900">
      <h2 className="mb-1 font-semibold">
        {t("audit.config.title")}
        <HelpTip topic="audit.config" />
      </h2>
      <p className="mb-3 text-xs text-slate-500 dark:text-slate-400">
        {t("audit.config.endpoint", { endpoint: config.data?.base_url ?? "—" })} ·{" "}
        {t("audit.config.prompts", { version: config.data?.prompts_version ?? "—" })} ·{" "}
        {t("audit.config.timeout", { seconds: config.data?.timeout_s ?? "—" })} ·{" "}
        {t("audit.config.batch", {
          state: config.data?.batch_enabled
            ? t("audit.config.batch_on")
            : t("audit.config.batch_off"),
        })}{" "}
        {t("audit.config.note_start")}
        <code className="font-mono">.env</code> /{" "}
        <code className="font-mono">models.yaml</code>
        {t("audit.config.note_end")}
      </p>
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-slate-200 text-left text-slate-500 dark:border-slate-800 dark:text-slate-400">
              <th className="p-2">{t("audit.config.col_role")}</th>
              <th className="p-2">{t("audit.config.col_model")}</th>
              <th className="p-2">{t("audit.config.col_fallback")}</th>
              <th className="p-2">{t("audit.config.col_spec")}</th>
              <th className="p-2">{t("audit.config.col_test")}</th>
            </tr>
          </thead>
          <tbody>
            {config.data?.roles.map((r) => {
              const result = results[r.role];
              return (
                <tr key={r.role} className="border-b border-slate-100 dark:border-slate-800">
                  <td className="p-2">
                    {r.role}
                    <HelpTip topic="term.llm" />
                  </td>
                  <td className="p-2">{r.model}</td>
                  <td className="p-2">{r.fallback ?? "—"}</td>
                  <td className="p-2 text-xs text-slate-500 dark:text-slate-400">{r.spec}</td>
                  <td className="p-2">
                    {canEdit && (
                      <button
                        className={BTN}
                        disabled={result === "pending"}
                        onClick={() => void testRole(r.role)}
                      >
                        {result === "pending" ? "…" : t("audit.config.test_button")}
                        <HelpTip topic="audit.config" />
                      </button>
                    )}
                    {result && result !== "pending" && (
                      <span
                        className={`ml-2 text-xs ${result.ok ? "text-emerald-700 dark:text-emerald-400" : "text-red-700 dark:text-red-400"}`}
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
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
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
    <section>
      <div className="mb-4 flex items-center gap-3">
        <h1 className="text-2xl font-semibold">{t("audit.title")}</h1>
        <Link className="ml-auto text-sm text-blue-700 dark:text-blue-400 hover:underline" to={`/works/${workId}`}>
          {t("audit.back_to_work")}
        </Link>
      </div>

      {message && (
        <HelpNote tone="warning" className="mb-4">
          {message}
        </HelpNote>
      )}

      <HelpNote topic="audit" className="mb-4">
        <p>{t("audit.intro")}</p>
      </HelpNote>

      <div className="mb-6 rounded bg-white p-4 shadow dark:bg-slate-900">
        <div className="mb-3 flex flex-wrap items-center gap-3">
          <h2 className="font-semibold">
            {t("audit.findings.title")}
            <HelpTip topic="audit.findings" />
          </h2>
          {canEdit && (
            <button className={`${BTN} ml-auto`} onClick={() => void invalidateAll()}>
              {t("audit.invalidate.button")}
              <HelpTip topic="audit.invalidate" />
            </button>
          )}
          {canEdit && (
            <Link className={BTN_PRIMARY} to={`/works/${workId}/bible`}>
              {t("audit.findings.fix_in_glossary")}
              <HelpTip topic="bible" />
            </Link>
          )}
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-slate-200 text-left text-slate-500 dark:border-slate-800 dark:text-slate-400">
                <th className="p-2">{t("audit.findings.type_header")}</th>
                <th className="p-2">{t("audit.findings.item_header")}</th>
                <th className="p-2">{t("audit.findings.paragraph_header")}</th>
                <th className="p-2">{t("audit.findings.detail_header")}</th>
              </tr>
            </thead>
            <tbody>
              {findings.data?.map((f, i) => (
                <tr key={i} className="border-b border-slate-100 dark:border-slate-800">
                  <td className="p-2">{f.kind}</td>
                  <td className="p-2">{f.entity_id ?? "—"}</td>
                  <td className="p-2 text-xs">{f.segment_id ?? "—"}</td>
                  <td className="p-2 text-xs text-slate-500 dark:text-slate-400">{f.details}</td>
                </tr>
              ))}
              {findings.data?.length === 0 && (
                <tr>
                  <td colSpan={4} className="p-6 text-center text-slate-500 dark:text-slate-400">
                    {t("audit.findings.empty")}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      <div className="mb-6 rounded bg-white p-4 shadow dark:bg-slate-900">
        <h2 className="mb-3 font-semibold">
          {t("audit.costs.title")}
          <HelpTip topic="audit.costs" />
        </h2>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-slate-200 text-left text-slate-500 dark:border-slate-800 dark:text-slate-400">
                <th className="p-2">{t("audit.costs.role_header")}</th>
                <th className="p-2">{t("audit.costs.calls_header")}</th>
                <th className="p-2">{t("audit.costs.input_header")}</th>
                <th className="p-2">{t("audit.costs.output_header")}</th>
                <th className="p-2">{t("audit.costs.cost_header")}</th>
              </tr>
            </thead>
            <tbody>
              {costs.data?.by_role.map((r) => (
                <tr key={r.role} className="border-b border-slate-100 dark:border-slate-800">
                  <td className="p-2">{r.role}</td>
                  <td className="p-2">{r.calls}</td>
                  <td className="p-2">{r.input_tokens}</td>
                  <td className="p-2">{r.output_tokens}</td>
                  <td className="p-2">{r.cost_usd.toFixed(4)} $</td>
                </tr>
              ))}
            </tbody>
            <tfoot>
              <tr className="font-semibold">
                <td className="p-2">{t("audit.costs.total_row")}</td>
                <td className="p-2">{costs.data?.total_calls ?? 0}</td>
                <td className="p-2">—</td>
                <td className="p-2">—</td>
                <td className="p-2">{(costs.data?.total_cost_usd ?? 0).toFixed(4)} $</td>
              </tr>
            </tfoot>
          </table>
        </div>
      </div>

      <LlmConfigCard />
    </section>
  );
}
