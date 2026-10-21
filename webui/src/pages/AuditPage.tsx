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
    <div className="mb-6 rounded bg-white p-4 shadow dark:bg-slate-900">
      <h2 className="mb-1 font-semibold">
        Configuration du service de traduction
        <HelpTip topic="audit.config" />
      </h2>
      <p className="mb-3 text-xs text-slate-500 dark:text-slate-400">
        Endpoint : {config.data?.base_url ?? "—"} · consignes (prompts){" "}
        {config.data?.prompts_version ?? "—"} · délai maximal d'attente {config.data?.timeout_s ?? "—"} s
        · traitement par lots {config.data?.batch_enabled ? "oui" : "non"}. La configuration se règle
        dans les fichiers du serveur (<code className="font-mono">.env</code> /{" "}
        <code className="font-mono">models.yaml</code>) ; cette page permet de la vérifier, pas de
        la modifier.
      </p>
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-slate-200 text-left text-slate-500 dark:border-slate-800 dark:text-slate-400">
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
                        {result === "pending" ? "…" : "Tester"}
                        <HelpTip topic="audit.config" />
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
    </div>
  );
}

export function AuditPage() {
  const { workId = "" } = useParams();
  const { hasRole } = useAuth();
  const canEdit = hasRole("editor");
  const queryClient = useQueryClient();
  const confirm = useConfirm();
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
        `Invalidation : ${data.stale_chapters.length} chapitre(s), ${data.segment_count} segment(s) marqués à refaire.`,
      );
      void queryClient.invalidateQueries({ queryKey: ["audit-findings", workId] });
    },
    onError: (err) => setMessage(err instanceof Error ? err.message : "erreur"),
  });

  async function invalidateAll() {
    const ok = await confirm({
      title: "Invalider toutes les traductions dépendantes ?",
      message:
        "Les traductions qui ne sont plus conformes au vocabulaire sont marquées « à refaire » " +
        "et seront reprises au prochain lancement de la traduction.",
      topic: "audit.invalidate",
      consequences: [
        "aucun texte n'est supprimé : les traductions restent consultables",
        "les chapitres concernés repassent en file de re-traduction",
      ],
      confirmLabel: "Invalider",
    });
    if (ok) {
      invalidate.mutate();
    }
  }

  return (
    <section>
      <div className="mb-4 flex items-center gap-3">
        <h1 className="text-2xl font-semibold">Audit de cohérence</h1>
        <Link className="ml-auto text-sm text-blue-700 dark:text-blue-400 hover:underline" to={`/works/${workId}`}>
          ← Fiche œuvre
        </Link>
      </div>

      {message && (
        <HelpNote tone="warning" className="mb-4">
          {message}
        </HelpNote>
      )}

      <HelpNote topic="audit" className="mb-4">
        <p>
          L'audit relit l'œuvre entière et signale les incohérences. Le meilleur moyen de les
          corriger est de passer par le vocabulaire de l'œuvre : la correction se répercutera
          partout, au lieu d'être faite paragraphe par paragraphe.
        </p>
      </HelpNote>

      <div className="mb-6 rounded bg-white p-4 shadow dark:bg-slate-900">
        <div className="mb-3 flex flex-wrap items-center gap-3">
          <h2 className="font-semibold">
            Signalements
            <HelpTip topic="audit.findings" />
          </h2>
          {canEdit && (
            <button className={`${BTN} ml-auto`} onClick={() => void invalidateAll()}>
              Invalider les traductions dépendantes
              <HelpTip topic="audit.invalidate" />
            </button>
          )}
          {canEdit && (
            <Link className={BTN_PRIMARY} to={`/works/${workId}/bible`}>
              Corriger dans le vocabulaire
              <HelpTip topic="bible" />
            </Link>
          )}
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-slate-200 text-left text-slate-500 dark:border-slate-800 dark:text-slate-400">
                <th className="p-2">Type</th>
                <th className="p-2">Élément concerné</th>
                <th className="p-2">Paragraphe</th>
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
                    Aucun signalement : l'œuvre est cohérente.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      <div className="mb-6 rounded bg-white p-4 shadow dark:bg-slate-900">
        <h2 className="mb-3 font-semibold">
          Dépense par étape
          <HelpTip topic="audit.costs" />
        </h2>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-slate-200 text-left text-slate-500 dark:border-slate-800 dark:text-slate-400">
                <th className="p-2">Rôle</th>
                <th className="p-2">Appels</th>
                <th className="p-2">Mots en entrée</th>
                <th className="p-2">Mots en sortie</th>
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
      </div>

      <LlmConfigCard />
    </section>
  );
}
