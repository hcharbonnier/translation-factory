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

const BTN = "rounded border border-slate-300 dark:border-slate-700 px-3 py-1.5 text-sm hover:bg-slate-100 dark:hover:bg-slate-800";
const BTN_PRIMARY = "rounded bg-slate-900 dark:bg-slate-100 px-3 py-1.5 text-sm text-white dark:text-slate-900 hover:bg-slate-700 dark:hover:bg-white";

function LlmConfigCard() {
  const { hasRole } = useAuth();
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
          error: err instanceof Error ? err.message : "erreur",
        },
      }));
    }
  }

  return (
    <div className="mb-6 rounded bg-white dark:bg-slate-900 p-4 shadow">
      <h2 className="mb-1 font-semibold">Configuration LLM</h2>
      <p className="mb-3 text-xs text-slate-500 dark:text-slate-400">
        Endpoint : {config.data?.base_url ?? "—"} · prompts {config.data?.prompts_version ?? "—"} ·
        timeout {config.data?.timeout_s ?? "—"} s · batch {config.data?.batch_enabled ? "oui" : "non"}
        . Conf modifiable via <code className="font-mono">.env</code> /{" "}
        <code className="font-mono">models.yaml</code> (déploiement) — l'UI la teste mais ne la
        modifie pas.
      </p>
      <table className="w-full text-sm">
        <thead>
          <tr className="border-b border-slate-200 dark:border-slate-800 text-left text-slate-500 dark:text-slate-400">
            <th className="p-2">Rôle</th>
            <th className="p-2">Modèle</th>
            <th className="p-2">Repli</th>
            <th className="p-2">Spec effectif</th>
            <th className="p-2">Test</th>
          </tr>
        </thead>
        <tbody>
          {config.data?.roles.map((r) => {
            const result = results[r.role];
            return (
              <tr key={r.role} className="border-b border-slate-100 dark:border-slate-800">
                <td className="p-2">{r.role}</td>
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
                      {result === "pending" ? "…" : "Tester"}
                    </button>
                  )}
                  {result && result !== "pending" && (
                    <span
                      className={`ml-2 text-xs ${result.ok ? "text-emerald-700 dark:text-emerald-400" : "text-red-700 dark:text-red-400"}`}
                    >
                      {result.ok
                        ? `ok · ${result.model ?? "?"} · ${result.latency_ms ?? "?"} ms · ${
                            (result.cost_usd ?? 0).toFixed(4)
                          } $`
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
  );
}

export function AuditPage() {
  const { workId = "" } = useParams();
  const { hasRole } = useAuth();
  const canEdit = hasRole("editor");
  const queryClient = useQueryClient();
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
        `Invalidation : ${data.stale_chapters.length} chapitre(s), ${data.segment_count} segment(s) marqués stale.`,
      );
      void queryClient.invalidateQueries({ queryKey: ["audit-findings", workId] });
    },
    onError: (err) => setMessage(err instanceof Error ? err.message : "erreur"),
  });

  return (
    <section>
      <div className="mb-4 flex items-center gap-3">
        <h1 className="text-2xl font-semibold">Audit de cohérence</h1>
        <Link className="ml-auto text-sm text-blue-700 dark:text-blue-400 hover:underline" to={`/works/${workId}`}>
          ← Fiche œuvre
        </Link>
      </div>

      {message && (
        <p className="mb-4 rounded bg-amber-50 dark:bg-amber-950 px-3 py-2 text-sm text-amber-900 dark:text-amber-200">{message}</p>
      )}

      <div className="mb-6 rounded bg-white dark:bg-slate-900 p-4 shadow">
        <div className="mb-3 flex items-center gap-3">
          <h2 className="font-semibold">Signalements</h2>
          {canEdit && (
            <button className={`${BTN} ml-auto`} onClick={() => invalidate.mutate()}>
              Invalider les traductions dépendantes
            </button>
          )}
          {canEdit && (
            <Link className={BTN_PRIMARY} to={`/works/${workId}/bible`}>
              Corriger dans la bible
            </Link>
          )}
        </div>
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-slate-200 dark:border-slate-800 text-left text-slate-500 dark:text-slate-400">
              <th className="p-2">Type</th>
              <th className="p-2">Entité</th>
              <th className="p-2">Segment</th>
              <th className="p-2">Détail</th>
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
                  Aucun signalement.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      <div className="rounded bg-white dark:bg-slate-900 p-4 shadow">
        <h2 className="mb-3 font-semibold">Coûts LLM</h2>
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-slate-200 dark:border-slate-800 text-left text-slate-500 dark:text-slate-400">
              <th className="p-2">Rôle</th>
              <th className="p-2">Appels</th>
              <th className="p-2">Tokens entrée</th>
              <th className="p-2">Tokens sortie</th>
              <th className="p-2">Coût</th>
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
              <td className="p-2">Total</td>
              <td className="p-2">{costs.data?.total_calls ?? 0}</td>
              <td className="p-2">—</td>
              <td className="p-2">—</td>
              <td className="p-2">{(costs.data?.total_cost_usd ?? 0).toFixed(4)} $</td>
            </tr>
          </tfoot>
        </table>
      </div>

      <LlmConfigCard />
    </section>
  );
}
