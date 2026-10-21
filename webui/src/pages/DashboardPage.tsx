import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, type Budget, type Work } from "../api";
import { useAuth } from "../auth";
import { HelpNote, HelpTip, useT, type LabelKey } from "../help";
import { nextStepFor } from "./nextStep";

/** Libellés des statuts de chapitre (`chapters.status`, W6 fine). */
const CHAPTER_STATUS_KEY: Record<string, LabelKey> = {
  ingested: "chapter.ingested",
  translated: "chapter.translated",
  flagged: "chapter.flagged",
  stale: "chapter.stale",
};

const ONBOARDING_KEY = "onboarding_dismissed";

/** Badge « budget consommé » (W6.4) — tableau de bord et fiche œuvre. */
export function BudgetBadge() {
  const budget = useQuery({ queryKey: ["budget"], queryFn: () => api<Budget>("/budget") });
  const t = useT();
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
      {t("hud.budget")} : {spent_usd.toFixed(4)} $
      {operator_state !== "running" && ` · ${operator_state === "paused" ? "en pause" : "arrêté"}`}
      <HelpTip topic="sys.budget" />
    </span>
  );
}

/** Carte « premiers pas » : le parcours minimal, une fois pour toutes. */
function Onboarding() {
  const t = useT();
  const [dismissed, setDismissed] = useState(() => {
    try {
      return localStorage.getItem(ONBOARDING_KEY) === "1";
    } catch {
      return false;
    }
  });

  if (dismissed) {
    return null;
  }

  const steps = [
    { label: "Importez votre fichier (TXT ou EPUB)", to: "/import", topic: "stage.ingest" },
    { label: "Préparez le vocabulaire de l'œuvre", to: "", topic: "stage.prepass" },
    { label: "Lancez la traduction", to: "", topic: "stage.translate" },
    { label: "Relisez les passages signalés", to: "", topic: "review" },
    { label: "Exportez le livre final", to: "", topic: "stage.export" },
  ];

  return (
    <HelpNote title="Bienvenue — les six étapes, dans l'ordre" topic="app" className="mb-4">
      <ol className="mt-1 list-inside list-decimal space-y-1">
        {steps.map((step) => (
          <li key={step.label}>
            {step.label}
            <HelpTip topic={step.topic} />
            {step.to && (
              <Link
                to={step.to}
                className="ml-1 text-blue-700 hover:underline dark:text-blue-400"
              >
                → {t("nav.import")}
              </Link>
            )}
          </li>
        ))}
      </ol>
      <p className="mt-2 text-xs">
        Chaque étape s'explique en détail dans le guide, et un bouton « ? » accompagne chaque
        action à l'écran.
      </p>
      <div className="mt-2 flex gap-3">
        <Link
          to="/guide"
          className="rounded border border-slate-300 px-2 py-1 text-xs hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
        >
          Ouvrir le guide
        </Link>
        <button
          type="button"
          className="rounded border border-slate-300 px-2 py-1 text-xs hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
          onClick={() => {
            try {
              localStorage.setItem(ONBOARDING_KEY, "1");
            } catch {
              // stockage indisponible : la carte réapparaîtra à la prochaine visite.
            }
            setDismissed(true);
          }}
        >
          Masquer
        </button>
      </div>
    </HelpNote>
  );
}

export function DashboardPage() {
  const { user } = useAuth();
  const t = useT();
  const works = useQuery({ queryKey: ["works"], queryFn: () => api<Work[]>("/works") });

  return (
    <section>
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <h1 className="text-2xl font-semibold">{t("nav.dashboard")}</h1>
        <span className="ml-auto">
          <BudgetBadge />
        </span>
      </div>
      <p className="mb-4 text-slate-700 dark:text-slate-200">
        Bienvenue, {user?.username} ({user?.role}).
      </p>

      <Onboarding />

      <HelpNote topic="app" className="mb-4">
        <p>
          Chaque ligne est un projet de traduction. La colonne « Suite » indique ce qu'il reste à
          faire ; cliquez sur le titre du livre pour ouvrir sa fiche et lancer les étapes.
        </p>
      </HelpNote>

      <div className="overflow-x-auto">
        <table className="w-full border-collapse rounded bg-white dark:bg-slate-900 text-sm shadow">
          <thead>
            <tr className="border-b border-slate-200 dark:border-slate-800 text-left text-slate-500 dark:text-slate-400">
              <th className="p-3">
                {t("col.work")}
                <HelpTip topic="stage.ingest" />
              </th>
              <th className="p-3">
                {t("col.languages")}
                <HelpTip topic="import.langs" />
              </th>
              <th className="p-3">
                {t("col.chapters")}
                <HelpTip topic="term.chapter" />
              </th>
              <th className="p-3">
                {t("col.bible")}
                <HelpTip topic="bible" />
              </th>
              <th className="p-3">
                {t("col.cost")}
                <HelpTip topic="audit.costs" />
              </th>
              <th className="p-3">
                {t("col.jobs")}
                <HelpTip topic="job" />
              </th>
              <th className="p-3">Suite</th>
            </tr>
          </thead>
          <tbody>
            {works.data?.map((w) => {
              const next = nextStepFor(w);
              return (
                <tr key={w.id} className="border-b border-slate-100 dark:border-slate-800 align-top">
                  <td className="p-3">
                    <Link
                      className="text-blue-700 dark:text-blue-400 hover:underline"
                      to={`/works/${w.id}`}
                    >
                      {w.title}
                    </Link>
                    {w.archived_at && (
                      <span className="ml-2 rounded bg-slate-200 px-1.5 py-0.5 text-xs text-slate-600 dark:bg-slate-700 dark:text-slate-300">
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
                        .map(([s, n]) => {
                          const key = CHAPTER_STATUS_KEY[s];
                          return `${key ? t(key) : s} : ${n}`;
                        })
                        .join(" · ")}
                    </span>
                  </td>
                  <td className="p-3">{w.bible_version ? `v${w.bible_version}` : "—"}</td>
                  <td className="p-3">{w.cost_usd.toFixed(4)} $</td>
                  <td className="p-3">{w.active_jobs}</td>
                  <td className="p-3 text-xs">
                    {next ? (
                      <HelpNote tone={next.tone} topic={next.topic}>
                        {next.text}
                      </HelpNote>
                    ) : (
                      <span className="text-slate-400 dark:text-slate-500">—</span>
                    )}
                  </td>
                </tr>
              );
            })}
            {works.data?.length === 0 && (
              <tr>
                <td colSpan={7} className="p-6 text-center text-slate-500 dark:text-slate-400">
                  Aucune œuvre ingérée pour l'instant. Commencez par importer un fichier.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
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
