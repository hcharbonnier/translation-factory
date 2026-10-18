import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { Link } from "react-router-dom";
import { api, type Work } from "../api";
import { useAuth } from "../auth";

export function DashboardPage() {
  const { user } = useAuth();
  const works = useQuery({ queryKey: ["works"], queryFn: () => api<Work[]>("/works") });

  return (
    <section>
      <h1 className="mb-4 text-2xl font-semibold">Tableau de bord</h1>
      <p className="mb-4 text-slate-700">
        Bienvenue, {user?.username} ({user?.role}).
      </p>
      <table className="w-full border-collapse rounded bg-white text-sm shadow">
        <thead>
          <tr className="border-b border-slate-200 text-left text-slate-500">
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
            <tr key={w.id} className="border-b border-slate-100">
              <td className="p-3">
                <Link className="text-blue-700 hover:underline" to={`/works/${w.id}`}>
                  {w.title}
                </Link>
                <div className="text-xs text-slate-400">{w.id}</div>
              </td>
              <td className="p-3">
                {w.source_language} → {w.target_language}
              </td>
              <td className="p-3">
                {w.chapter_count}
                <span className="ml-2 text-xs text-slate-500">
                  {Object.entries(w.chapter_status)
                    .map(([s, n]) => `${s}: ${n}`)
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
              <td colSpan={6} className="p-6 text-center text-slate-500">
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
    };
    source.onmessage = refresh;
    return () => source.close();
  }, [workId, queryClient]);
}
