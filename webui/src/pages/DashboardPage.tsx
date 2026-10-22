import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, type Budget, type Work } from "../api";
import { useAuth } from "../auth";
import { HelpNote, HelpTip } from "../help";
import { useI18n } from "../i18n";
import { nextStepFor } from "./nextStep";

/** Libellés des statuts de chapitre (`chapters.status`, W6 fine). */
const CHAPTER_STATUS_KEY: Record<string, string> = {
  ingested: "chapter.ingested",
  translated: "chapter.translated",
  flagged: "chapter.flagged",
  stale: "chapter.stale",
};

const ONBOARDING_KEY = "onboarding_dismissed";

/** Badge « budget consommé » (W6.4) — tableau de bord et fiche œuvre. */
export function BudgetBadge() {
  const budget = useQuery({ queryKey: ["budget"], queryFn: () => api<Budget>("/budget") });
  const { t, label } = useI18n();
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
      title={t("dashboard.budget.title", { limit: limit_usd.toFixed(2), status: auto_status })}
    >
      {label("hud.budget")} : {spent_usd.toFixed(4)} $
      {operator_state !== "running" &&
        ` · ${operator_state === "paused" ? t("dashboard.budget.paused") : t("dashboard.budget.stopped")}`}
      <HelpTip topic="sys.budget" />
    </span>
  );
}

/** Carte « premiers pas » : le parcours minimal, une fois pour toutes. */
function Onboarding() {
  const { t, label } = useI18n();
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
    { key: "dashboard.onboarding.step.import", to: "/import", topic: "stage.ingest" },
    { key: "dashboard.onboarding.step.prepass", to: "", topic: "stage.prepass" },
    { key: "dashboard.onboarding.step.translate", to: "", topic: "stage.translate" },
    { key: "dashboard.onboarding.step.review", to: "", topic: "review" },
    { key: "dashboard.onboarding.step.export", to: "", topic: "stage.export" },
  ];

  return (
    <HelpNote title={t("dashboard.onboarding.title")} topic="app" className="mb-4">
      <ol className="mt-1 list-inside list-decimal space-y-1">
        {steps.map((step) => (
          <li key={step.key}>
            {t(step.key)}
            <HelpTip topic={step.topic} />
            {step.to && (
              <Link
                to={step.to}
                className="ml-1 text-blue-700 hover:underline dark:text-blue-400"
              >
                → {label("nav.import")}
              </Link>
            )}
          </li>
        ))}
      </ol>
      <p className="mt-2 text-xs">{t("dashboard.onboarding.footer")}</p>
      <div className="mt-2 flex gap-3">
        <Link
          to="/guide"
          className="rounded border border-slate-300 px-2 py-1 text-xs hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
        >
          {t("dashboard.onboarding.open_guide")}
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
          {t("dashboard.onboarding.hide")}
        </button>
      </div>
    </HelpNote>
  );
}

export function DashboardPage() {
  const { user } = useAuth();
  const { t, label } = useI18n();
  const works = useQuery({ queryKey: ["works"], queryFn: () => api<Work[]>("/works") });
  const role = user?.role ? label(`role.${user.role}`) : "";

  return (
    <section>
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <h1 className="text-2xl font-semibold">{label("nav.dashboard")}</h1>
        <span className="ml-auto">
          <BudgetBadge />
        </span>
      </div>
      <p className="mb-4 text-slate-700 dark:text-slate-200">
        {t("dashboard.welcome", { username: user?.username ?? "", role })}
      </p>

      <Onboarding />

      <HelpNote topic="app" className="mb-4">
        <p>{t("dashboard.table.help")}</p>
      </HelpNote>

      <div className="overflow-x-auto">
        <table className="w-full border-collapse rounded bg-white dark:bg-slate-900 text-sm shadow">
          <thead>
            <tr className="border-b border-slate-200 dark:border-slate-800 text-left text-slate-500 dark:text-slate-400">
              <th className="p-3">
                {label("col.work")}
                <HelpTip topic="stage.ingest" />
              </th>
              <th className="p-3">
                {label("col.languages")}
                <HelpTip topic="import.langs" />
              </th>
              <th className="p-3">
                {label("col.chapters")}
                <HelpTip topic="term.chapter" />
              </th>
              <th className="p-3">
                {label("col.bible")}
                <HelpTip topic="bible" />
              </th>
              <th className="p-3">
                {label("col.cost")}
                <HelpTip topic="audit.costs" />
              </th>
              <th className="p-3">
                {label("col.jobs")}
                <HelpTip topic="job" />
              </th>
              <th className="p-3">{t("dashboard.col.next")}</th>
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
                        {t("dashboard.archived")}
                      </span>
                    )}
                    {w.relations.map((rel) => (
                      <span
                        key={`${rel.kind}:${rel.related_work_id}`}
                        className="ml-2 rounded bg-slate-100 px-1.5 py-0.5 text-xs text-slate-600 dark:bg-slate-800 dark:text-slate-300"
                      >
                        {t(`work.series.kind.${rel.kind}`)}{" "}
                        <Link
                          className="underline"
                          to={`/works/${rel.related_work_id}`}
                          onClick={(e) => e.stopPropagation()}
                        >
                          {rel.related_work_id}
                        </Link>
                      </span>
                    ))}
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
                          return `${key ? label(key) : s} : ${n}`;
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
                        {t(next.key, next.params)}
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
                  {t("dashboard.empty")}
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
