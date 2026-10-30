/** Habillage commun des pages d'œuvre : en-tête (identité, méta) + onglets.
 *
 * Toutes les vues d'une même œuvre partagent cet en-tête : la navigation est
 * toujours visible, plus de liens « retour » perdus dans les pages.
 */

import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { NavLink, useParams } from "react-router-dom";
import { api, workQueryKey, type WorkDetail } from "../api";
import { useWorkEvents } from "../events";
import { ErrorNote, HelpTip } from "../help";
import { useI18n } from "../i18n";
import { Chip, cn, PageHeader, StatusPill, JOB_STATUS_KEYS } from "../ui";

const WORK_TABS: Array<{
  to: string;
  labelKey: string;
  topic: string;
  end?: boolean;
}> = [
  { to: "", labelKey: "work.tab.pipeline", topic: "pipeline", end: true },
  { to: "/bible", labelKey: "work.link.vocabulary", topic: "bible" },
  { to: "/review", labelKey: "work.link.review", topic: "review" },
  { to: "/audit", labelKey: "work.link.audit", topic: "audit" },
  { to: "/eval", labelKey: "work.link.eval", topic: "stage.bench" },
  { to: "/export", labelKey: "work.link.export", topic: "stage.export" },
  { to: "/provenance", labelKey: "work.link.provenance", topic: "prov.runs" },
];
function tabClass({ isActive }: { isActive: boolean }): string {
  return cn(
    "-mb-px flex items-center gap-1.5 border-b-2 px-3.5 py-2.5 text-sm font-medium whitespace-nowrap transition-colors",
    isActive
      ? "border-accent text-accent-ink"
      : "border-transparent text-ink-mute hover:border-line-strong hover:text-ink",
  );
}

export function WorkLayout({ children }: { children: ReactNode }) {
  const { workId = "" } = useParams();
  const { t, label } = useI18n();
  useWorkEvents(workId);

  const work = useQuery({
    queryKey: workQueryKey(workId),
    queryFn: () => api<WorkDetail>(`/works/${workId}`),
  });

  if (work.isLoading) {
    return <p className="text-sm text-ink-mute">{t("work.loading")}</p>;
  }
  if (work.isError || !work.data) {
    return <ErrorNote hint={t("work.not_found.hint")}>{t("work.not_found")}</ErrorNote>;
  }

  const detail = work.data;
  const activeJobs = detail.active_jobs;
  const flaggedChapters = detail.chapter_status.flagged ?? 0;

  return (
    <section>
      <PageHeader
        title={
          <span className="flex flex-wrap items-center gap-2.5">
            {detail.title}
            {detail.archived_at !== null && <Chip>{t("work.archived")}</Chip>}
            {activeJobs > 0 && (
              <StatusPill
                status="running"
                label={t("work.summary.active_jobs", { count: activeJobs })}
              />
            )}
          </span>
        }
        meta={
          <span className="text-sm text-ink-mute">
            <span className="ui-mono">{detail.id}</span>
            {" · "}
            {detail.source_language} → {detail.target_language}
            {" · "}
            {t("work.summary.chapters", { count: detail.chapter_count })}
            {" · "}
            {t("work.summary.glossary", {
              version: detail.bible_version ? `v${detail.bible_version}` : "—",
            })}
            {" · "}
            {detail.cost_usd.toFixed(6)} $
          </span>
        }
      />

      <nav className="ui-scroll mb-5 flex gap-1 overflow-x-auto border-b border-line" aria-label={t("work.tab.nav_aria")}>
        {WORK_TABS.map((tab) => (
          <NavLink key={tab.to} to={`/works/${workId}${tab.to}`} end={tab.end} className={tabClass}>
            {tab.labelKey === "work.tab.pipeline" ? label(tab.labelKey) : t(tab.labelKey)}
            {/* Les chapitres à relire se voient depuis l'onglet lui-même. */}
            {tab.to === "/review" && flaggedChapters > 0 && (
              <span className="rounded-pill bg-warn-soft px-1.5 py-0.5 text-[11px] font-semibold text-warn">
                {flaggedChapters}
              </span>
            )}
            <HelpTip topic={tab.topic} />
          </NavLink>
        ))}
      </nav>

      {children}
    </section>
  );
}

/** Libellé d'un statut de job (fallback : la valeur brute). */
export function useStatusLabel() {
  const { label } = useI18n();
  return (status: string) => {
    const key = JOB_STATUS_KEYS[status];
    return key ? label(key) : status;
  };
}
