/** Page « Guide & aide » : parcours, explications et glossaire.
 *
 * Point d'entrée de l'aide : tout ce qui est expliqué dans les infobulles se
 * retrouve ici, en version longue, avec un sommaire et une recherche.
 */

import { useEffect, useMemo, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { HelpNote, HelpTip } from "../help";
import { HELP_GROUPS, HELP_TOPIC_GROUPS } from "../help/content";
import { useI18n, type BundleHelp } from "../i18n";

/** Les cinq premiers pas : chaque texte vient du bundle d'interface. */
const QUICK_STEPS: {
  titleKey: string;
  detailKey: string;
  to: string;
  linkKey: string;
  topic: string;
}[] = [
  {
    titleKey: "guide.step1_title",
    detailKey: "guide.step1_detail",
    to: "/import",
    linkKey: "guide.step1_link",
    topic: "stage.ingest",
  },
  {
    titleKey: "guide.step2_title",
    detailKey: "guide.step2_detail",
    to: "",
    linkKey: "guide.work_link",
    topic: "stage.prepass",
  },
  {
    titleKey: "guide.step3_title",
    detailKey: "guide.step3_detail",
    to: "",
    linkKey: "guide.work_link",
    topic: "stage.translate",
  },
  {
    titleKey: "guide.step4_title",
    detailKey: "guide.step4_detail",
    to: "",
    linkKey: "guide.work_link",
    topic: "review",
  },
  {
    titleKey: "guide.step5_title",
    detailKey: "guide.step5_detail",
    to: "",
    linkKey: "guide.work_link",
    topic: "stage.export",
  },
];

function topicMatches(topic: BundleHelp | undefined, needle: string): boolean {
  if (!needle) return true;
  if (!topic) return false;
  const haystack = [
    topic.title,
    topic.plain,
    topic.technical ?? "",
    ...(topic.steps ?? []),
  ]
    .join(" ")
    .toLowerCase();
  return haystack.includes(needle);
}

function TopicCard({ id, highlight }: { id: string; highlight: boolean }) {
  const { t, help } = useI18n();
  const topic = help(id);
  if (!topic) {
    return null;
  }
  const related = (topic.related ?? []).filter((key) => help(key));
  return (
    <section
      id={`topic-${id}`}
      className={`scroll-mt-24 rounded border bg-white p-4 shadow dark:bg-slate-900 ${
        highlight
          ? "border-blue-400 ring-2 ring-blue-200 dark:border-blue-500 dark:ring-blue-900"
          : "border-slate-200 dark:border-slate-800"
      }`}
    >
      <h3 className="flex items-center gap-1 text-base font-semibold">
        {topic.title}
        <HelpTip topic={id} />
      </h3>
      <p className="mt-1 text-sm text-slate-700 dark:text-slate-200">{topic.plain}</p>
      {topic.steps && topic.steps.length > 0 && (
        <ol className="mt-2 list-inside list-decimal space-y-0.5 text-sm text-slate-700 dark:text-slate-200">
          {topic.steps.map((step) => (
            <li key={step}>{step}</li>
          ))}
        </ol>
      )}
      {topic.warning && (
        <HelpNote tone="warning" className="mt-2">
          {topic.warning}
        </HelpNote>
      )}
      {topic.technical && (
        <details className="mt-2">
          <summary className="cursor-pointer text-xs text-slate-500 dark:text-slate-400">
            {t("guide.technical_details")}
          </summary>
          <p className="mt-1 text-xs text-slate-600 dark:text-slate-300">{topic.technical}</p>
        </details>
      )}
      {related.length > 0 && (
        <div className="mt-2 flex flex-wrap gap-1">
          {related.map((key) => (
            <a
              key={key}
              href={`#topic-${key}`}
              className="rounded border border-slate-300 px-2 py-0.5 text-xs hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
            >
              {help(key)?.title ?? key}
            </a>
          ))}
        </div>
      )}
    </section>
  );
}

export function GuidePage() {
  const location = useLocation();
  const { t, help } = useI18n();
  const [search, setSearch] = useState("");
  const [highlight, setHighlight] = useState<string | null>(null);

  const needle = search.trim().toLowerCase();

  const byGroup = useMemo(
    () =>
      HELP_GROUPS.map((group) => ({
        group,
        topics: Object.keys(HELP_TOPIC_GROUPS)
          .filter((id) => HELP_TOPIC_GROUPS[id] === group.key)
          .filter((id) => Boolean(help(id)))
          .filter((id) => topicMatches(help(id), needle)),
      })).filter((entry) => entry.topics.length > 0),
    [needle, help],
  );

  const total = byGroup.reduce((sum, entry) => sum + entry.topics.length, 0);

  // Sujet ciblé par le lien « Ouvrir dans le guide » : on met en évidence et on
  // amène le sujet à l'écran. Le listener `hashchange` couvre aussi les liens
  // internes au guide (navigation par ancre, sans rechargement de page).
  useEffect(() => {
    const apply = () => {
      const hash = window.location.hash.replace(/^#topic-/, "");
      if (!hash || !HELP_TOPIC_GROUPS[hash]) return;
      setHighlight(hash);
      const node = document.getElementById(`topic-${hash}`);
      if (node) {
        node.scrollIntoView({ behavior: "smooth", block: "center" });
      }
    };
    apply();
    window.addEventListener("hashchange", apply);
    return () => window.removeEventListener("hashchange", apply);
  }, [location.hash]);

  return (
    <section>
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <h1 className="text-2xl font-semibold">{t("guide.title")}</h1>
        <label className="ml-auto flex items-center gap-2 text-sm">
          {t("guide.search_label")}
          <input
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            placeholder={t("guide.search_placeholder")}
            className="w-56 rounded border border-slate-300 px-2 py-1 dark:border-slate-700"
          />
        </label>
      </div>

      <HelpNote topic="app" className="mb-4">
        <p>{t("guide.intro")}</p>
      </HelpNote>

      <h2 className="mb-2 text-lg font-semibold">{t("guide.first_steps")}</h2>
      <ol className="mb-6 grid gap-3 md:grid-cols-2">
        {QUICK_STEPS.map((step) => (
          <li key={step.titleKey} className="rounded bg-white p-4 shadow dark:bg-slate-900">
            <p className="flex items-center gap-1 font-semibold">
              {t(step.titleKey)}
              <HelpTip topic={step.topic} />
            </p>
            <p className="mt-1 text-sm text-slate-700 dark:text-slate-200">{t(step.detailKey)}</p>
            {step.to ? (
              <Link
                to={step.to}
                className="mt-2 inline-block text-sm text-blue-700 hover:underline dark:text-blue-400"
              >
                {t(step.linkKey)} →
              </Link>
            ) : (
              <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">
                {t(step.linkKey)} {t("guide.work_link_note")}
              </p>
            )}
          </li>
        ))}
      </ol>

      {needle && (
        <p className="mb-3 text-sm text-slate-500 dark:text-slate-400">
          {t("guide.results_count", { count: total, search })}
        </p>
      )}

      {byGroup.map(({ group, topics }) => (
        <div key={group.key} className="mb-6">
          <h2 className="mb-1 text-lg font-semibold">{t(group.labelKey)}</h2>
          <p className="mb-3 text-sm text-slate-500 dark:text-slate-400">{t(group.introKey)}</p>
          <div className="grid gap-3 lg:grid-cols-2">
            {topics.map((id) => (
              <TopicCard key={id} id={id} highlight={highlight === id} />
            ))}
          </div>
        </div>
      ))}

      {total === 0 && (
        <p className="rounded bg-white p-6 text-center text-slate-500 shadow dark:bg-slate-900 dark:text-slate-400">
          {t("guide.empty")}
        </p>
      )}
    </section>
  );
}
