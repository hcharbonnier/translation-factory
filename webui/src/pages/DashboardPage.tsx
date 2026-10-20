import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { Link } from "react-router-dom";
import { api, type Budget, type Work } from "../api";
import { useAuth } from "../auth";

/** Libellés des statuts de chapitre (`chapters.status`, W6 fine). */
export const CHAPTER_STATUS_LABEL: Record<string, string> = {
  ingested: "ingérés",
  translated: "traduits",
  flagged: "signalés",
  stale: "à re-traduire",
};

/** Badge « budget consommé » (W6.4) — tableau de bord et fiche œuvre. */
export function BudgetBadge() {
  const budget = useQuery({ queryKey: ["budget"], queryFn: () => api<Budget>("/budget") });
  if (!budget.data) {
    return null;
  }
  const { spent_usd, limit_usd, operator_state, auto_status } = budget.data;
  const warn = operator_state !== "running" || auto_status !== "ok";
  return (
    <span
      className={`rounded px-2 py-1 text-xs ${
        warn ? "bg-amber-100 dark:bg-amber-900 text-amber-900 dark:text-amber-200" : "bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300"
      }`}
      title={`plafond ${limit_usd.toFixed(2)} $ · statut auto ${auto_status}`}
    >
      budget : {spent_usd.toFixed(4)} $
      {operator_state !== "running" && ` · ${operator_state === "paused" ? "en pause" : "arrêté"}`}
    </span>
  );
}

export function DashboardPage() {
  const { user } = useAuth();
  const works = useQuery({ queryKey: ["works"], queryFn: () => api<Work[]>("/works") });

  return (
    <section>
      <div className="mb-4 flex items-center gap-3">
        <h1 className="text-2xl font-semibold">Tableau de bord</h1>
        <span className="ml-auto">
          <BudgetBadge />
        </span>
      </div>
      <p className="mb-4 text-slate-700 dark:text-slate-200">
        Bienvenue, {user?.username} ({user?.role}).
      </p>
      <table className="w-full border-collapse rounded bg-white dark:bg-slate-900 text-sm shadow">
        <thead>
          <tr className="border-b border-slate-200 dark:border-slate-800 text-left text-slate-500 dark:text-slate-400">
            <th className="p-3">Œuvre</th>
            <th className="p-3">Langues</th>
            <th className="p-3">Chapitres</th>
            <th className="p-3">Bible</th>
            <th className="p-3">Coût LLM</th>
            <th className="p-3">Jobs actifs</th>
          </tr>
        </thead>
        <tbody>
          {works.data?.map((w) => (
            <tr key={w.id} className="border-b border-slate-100 dark:border-slate-800">
              <td className="p-3">
                <Link className="text-blue-700 dark:text-blue-400 hover:underline" to={`/works/${w.id}`}>
                  {w.title}
                </Link>
                {w.archived_at && (
                  <span className="ml-2 rounded bg-slate-200 dark:bg-slate-700 px-1.5 py-0.5 text-xs text-slate-600 dark:text-slate-300">
                    archivée
                  </span>
                )}
                <div className="text-xs text-slate-400 dark:text-slate-500">{w.id}</div>
              </td>
              <td className="p-3">
                {w.source_language} → {w.target_language}
              </td>
              <td className="p-3">
                {w.chapter_count}
                <span className="ml-2 text-xs text-slate-500 dark:text-slate-400">
                  {Object.entries(w.chapter_status)
                    .map(([s, n]) => `${CHAPTER_STATUS_LABEL[s] ?? s} : ${n}`)
                    .join(" · ")}
                </span>
              </td>
              <td className="p-3">{w.bible_version ? `v${w.bible_version}` : "—"}</td>
              <td className="p-3">{w.cost_usd.toFixed(4)} $</td>
              <td className="p-3">{w.active_jobs}</td>
            </tr>
          ))}
          {works.data?.length === 0 && (
            <tr>
              <td colSpan={6} className="p-6 text-center text-slate-500 dark:text-slate-400">
                Aucune œuvre ingérée pour l'instant.
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </section>
  );
}

/** Rafraîchit les vues à chaque événement SSE de l'œuvre. */
export function useWorkEvents(workId: string) {
  const queryClient = useQueryClient();
  useEffect(() => {
    const source = new EventSource(`/api/works/${workId}/events`);
    const refresh = () => {
      void queryClient.invalidateQueries({ queryKey: ["work", workId] });
      void queryClient.invalidateQueries({ queryKey: ["works"] });
      void queryClient.invalidateQueries({ queryKey: ["budget"] });
    };
    source.onmessage = refresh;
    return () => source.close();
  }, [workId, queryClient]);
}
