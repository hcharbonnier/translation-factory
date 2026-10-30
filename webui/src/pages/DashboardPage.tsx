/** Tableau de bord : la liste des œuvres, avec pour chacune l'état du
 * pipeline (répartition des chapitres) et l'action suivante recommandée. */

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api, type TranslationStats, type Work } from "../api";
import { useAuth } from "../auth";
import { TranslationStatsGrid } from "../components/TranslationStatsGrid";
import { HelpNote, HelpTip } from "../help";
import { useI18n } from "../i18n";
import { nextStepFor } from "./nextStep";
import {
  Button,
  CHAPTER_STATUS_KEY,
  Chip,
  EmptyState,
  PageHeader,
  Panel,
  StatusPill,
  chapterStatusDot,
  cn,
} from "../ui";

const ONBOARDING_KEY = "onboarding_dismissed";

/** Agrège les statistiques de traduction de toutes les œuvres listées.
 *
 * Les pourcentages sont recalculés sur les **totaux** (jamais une moyenne de
 * pourcentages) : le tableau de bord parle du corpus entier. Les dénominateurs
 * viennent de l'API (`flagged_original`) : aucun client ne redéfinit la
 * sémantique des taux.
 */
function aggregateTranslations(works: Work[]): TranslationStats {
  const total: TranslationStats = {
    performed: 0,
    flagged: 0,
    flagged_pct: 0,
    translator_performed: 0,
    translator_flagged: 0,
    translator_flagged_pct: 0,
    second_chance_used: 0,
    second_chance_repaired: 0,
    flagged_original: 0,
    second_chance_repair_pct: 0,
  };
  for (const w of works) {
    const s = w.translations;
    if (!s) continue;
    total.performed += s.performed;
    total.flagged += s.flagged;
    total.translator_performed += s.translator_performed;
    total.translator_flagged += s.translator_flagged;
    total.second_chance_used += s.second_chance_used;
    total.second_chance_repaired += s.second_chance_repaired;
    total.flagged_original += s.flagged_original;
  }
  total.flagged_pct = total.performed ? (100 * total.flagged) / total.performed : 0;
  total.translator_flagged_pct = total.translator_performed
    ? (100 * total.translator_flagged) / total.translator_performed
    : 0;
  total.second_chance_repair_pct = total.flagged_original
    ? (100 * total.second_chance_repaired) / total.flagged_original
    : 0;
  return total;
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
    <HelpNote title={t("dashboard.onboarding.title")} topic="app" className="mb-5">
      <ol className="mt-1.5 list-inside list-decimal space-y-1">
        {steps.map((step) => (
          <li key={step.key}>
            {t(step.key)}
            <HelpTip topic={step.topic} />
            {step.to && (
              <Link
                to={step.to}
                className="ml-1.5 font-medium text-accent hover:underline"
              >
                → {label("nav.import")}
              </Link>
            )}
          </li>
        ))}
      </ol>
      <p className="mt-2 text-xs">{t("dashboard.onboarding.footer")}</p>
      <div className="mt-3 flex gap-2">
        <Link
          to="/guide"
          className="inline-flex items-center rounded-control border border-line-strong bg-surface px-2.5 py-1 text-xs font-medium text-ink hover:bg-surface-3"
        >
          {t("dashboard.onboarding.open_guide")}
        </Link>
        <Button
          size="sm"
          variant="ghost"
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
        </Button>
      </div>
    </HelpNote>
  );
}

/** Barre de répartition des chapitres (traduits / à revoir / à refaire…). */
function ChapterBar({ work }: { work: Work }) {
  const { t, label } = useI18n();
  const entries = Object.entries(work.chapter_status);
  const total = entries.reduce((sum, [, n]) => sum + n, 0);
  if (total === 0) {
    return <span className="text-xs text-ink-mute">—</span>;
  }
  return (
    <div className="space-y-1.5">
      <div className="flex h-1.5 w-full overflow-hidden rounded-pill bg-surface-3">
        {entries.map(([status, n]) => (
          <span
            key={status}
            title={`${CHAPTER_STATUS_KEY[status] ? label(CHAPTER_STATUS_KEY[status]) : status} : ${n}`}
            className={cn("h-full", chapterStatusDot(status))}
            style={{ width: `${Math.round((n / total) * 100)}%` }}
          />
        ))}
      </div>
      <div className="flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-ink-mute">
        <span className="font-medium text-ink-soft">
          {t("work.summary.chapters", { count: work.chapter_count })}
        </span>
        {entries.map(([status, n]) => (
          <span key={status} className="inline-flex items-center gap-1">
            <span className={cn("size-1.5 rounded-full", chapterStatusDot(status))} />
            {CHAPTER_STATUS_KEY[status] ? label(CHAPTER_STATUS_KEY[status]) : status} : {n}
          </span>
        ))}
      </div>
    </div>
  );
}

function WorkRow({ work }: { work: Work }) {
  const { t } = useI18n();
  const next = nextStepFor(work);
  return (
    <article className="rounded-card border border-line bg-surface shadow-card transition-shadow hover:shadow-pop">
      <div className="flex flex-wrap items-start gap-x-6 gap-y-3 px-5 py-4">
        <div className="min-w-0 flex-1 basis-64">
          <div className="flex flex-wrap items-center gap-2">
            <Link
              to={`/works/${work.id}`}
              className="text-base font-semibold text-ink hover:text-accent hover:underline"
            >
              {work.title}
            </Link>
            {work.archived_at && <Chip>{t("dashboard.archived")}</Chip>}
            {work.relations.map((rel) => (
              <Chip key={`${rel.kind}:${rel.related_work_id}`} tone="accent">
                {t(`work.series.kind.${rel.kind}`)}{" "}
                <Link
                  className="underline"
                  to={`/works/${rel.related_work_id}`}
                  onClick={(e) => e.stopPropagation()}
                >
                  {rel.related_work_id}
                </Link>
              </Chip>
            ))}
          </div>
          <p className="mt-1 text-xs text-ink-mute">
            <span className="ui-mono">{work.id}</span>
            {" · "}
            {work.source_language} → {work.target_language}
            {" · "}
            {t("work.summary.glossary", {
              version: work.bible_version ? `v${work.bible_version}` : "—",
            })}
            {" · "}
            {work.cost_usd.toFixed(6)} $
            {(work.translations?.performed ?? 0) > 0 && (
              <>
                {" · "}
                {t("work.summary.flagged_pct", {
                  pct: (work.translations?.flagged_pct ?? 0).toFixed(1),
                })}
              </>
            )}
          </p>
          <div className="mt-2.5 max-w-xl">
            <ChapterBar work={work} />
          </div>
        </div>

        <div className="flex shrink-0 flex-col items-start gap-2 sm:items-end">
          {work.active_jobs > 0 ? (
            <StatusPill
              status="running"
              label={t("work.summary.active_jobs", { count: work.active_jobs })}
            />
          ) : (
            <span className="text-xs text-ink-mute">{t("dashboard.idle_jobs")}</span>
          )}
          {next ? (
            <HelpNote tone={next.tone} topic={next.topic} className="max-w-56 text-xs">
              {t(next.key, next.params)}
            </HelpNote>
          ) : (
            <span className="text-xs text-ink-mute">—</span>
          )}
          {next?.key === "dashboard.next.flagged" && (
            <Link
              className="text-xs font-medium text-accent hover:underline"
              to={`/works/${work.id}/review`}
            >
              → {t("work.link.review")}
            </Link>
          )}
        </div>
      </div>
    </article>
  );
}

export function DashboardPage() {
  const { user } = useAuth();
  const { t, label } = useI18n();
  const works = useQuery({ queryKey: ["works"], queryFn: () => api<Work[]>("/works") });
  const role = user?.role ? label(`role.${user.role}`) : "";

  return (
    <section>
      <PageHeader title={label("nav.dashboard")}>
        {t("dashboard.welcome", { username: user?.username ?? "", role })}
      </PageHeader>

      <Onboarding />

      <HelpNote topic="app" className="mb-4">
        <p>{t("dashboard.table.help")}</p>
      </HelpNote>

      {works.data && works.data.some((w) => (w.translations?.performed ?? 0) > 0) && (
        <Panel className="mb-4" title={t("work.translations.title")}>
          <TranslationStatsGrid stats={aggregateTranslations(works.data)} />
        </Panel>
      )}

      {works.data && works.data.length > 0 && (
        <div className="space-y-3">
          {works.data.map((w) => (
            <WorkRow key={w.id} work={w} />
          ))}
        </div>
      )}

      {works.data?.length === 0 && <EmptyState title={t("dashboard.empty")} />}
    </section>
  );
}
