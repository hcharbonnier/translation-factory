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
      className={`scroll-mt-24 rounded-card border bg-surface p-5 shadow-card ${
        highlight ? "border-accent ring-2 ring-accent/25" : "border-line"
      }`}
    >
      <h3 className="flex items-center gap-1 text-base font-semibold text-ink">
        {topic.title}
        <HelpTip topic={id} />
      </h3>
      <p className="mt-1.5 text-sm leading-relaxed text-ink-soft">{topic.plain}</p>
      {topic.steps && topic.steps.length > 0 && (
        <ol className="mt-2.5 list-inside list-decimal space-y-1 text-sm text-ink-soft">
          {topic.steps.map((step) => (
            <li key={step}>{step}</li>
          ))}
        </ol>
      )}
      {topic.warning && (
        <HelpNote tone="warning" className="mt-2.5">
          {topic.warning}
        </HelpNote>
      )}
      {topic.technical && (
        <details className="mt-2.5">
          <summary className="cursor-pointer text-xs font-medium text-ink-mute">
            {t("guide.technical_details")}
          </summary>
          <p className="mt-1 text-xs text-ink-soft">{topic.technical}</p>
        </details>
      )}
      {related.length > 0 && (
        <div className="mt-3 flex flex-wrap gap-1">
          {related.map((key) => (
            <a
              key={key}
              href={`#topic-${key}`}
              className="rounded-pill border border-line-strong bg-surface px-2 py-0.5 text-xs text-ink-soft hover:bg-surface-3 hover:text-ink"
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
        <h1 className="text-xl font-semibold tracking-tight text-ink">{t("guide.title")}</h1>
        <label className="ms-auto flex items-center gap-2 text-sm text-ink-soft">
          {t("guide.search_label")}
          <input
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            placeholder={t("guide.search_placeholder")}
            className="w-64 rounded-control border border-line-strong bg-surface px-2.5 py-1.5 text-sm text-ink placeholder:text-ink-mute focus:border-accent"
          />
        </label>
      </div>

      <HelpNote topic="app" className="mb-5">
        <p>{t("guide.intro")}</p>
      </HelpNote>

      <h2 className="mb-2.5 text-base font-semibold text-ink">{t("guide.first_steps")}</h2>
      <ol className="mb-7 grid gap-3 md:grid-cols-2">
        {QUICK_STEPS.map((step) => (
          <li key={step.titleKey} className="rounded-card border border-line bg-surface p-4 shadow-card">
            <p className="flex items-center gap-1 font-semibold text-ink">
              {t(step.titleKey)}
              <HelpTip topic={step.topic} />
            </p>
            <p className="mt-1 text-sm leading-relaxed text-ink-soft">{t(step.detailKey)}</p>
            {step.to ? (
              <Link
                to={step.to}
                className="mt-2.5 inline-block text-sm font-medium text-accent hover:underline"
              >
                {t(step.linkKey)} →
              </Link>
            ) : (
              <p className="mt-2.5 text-xs text-ink-mute">
                {t(step.linkKey)} {t("guide.work_link_note")}
              </p>
            )}
          </li>
        ))}
      </ol>

      {needle && (
        <p className="mb-3 text-sm text-ink-mute">
          {t("guide.results_count", { count: total, search })}
        </p>
      )}

      {byGroup.map(({ group, topics }) => (
        <div key={group.key} className="mb-7">
          <h2 className="mb-1 text-base font-semibold text-ink">{t(group.labelKey)}</h2>
          <p className="mb-3 text-sm text-ink-mute">{t(group.introKey)}</p>
          <div className="grid gap-3 lg:grid-cols-2">
            {topics.map((id) => (
              <TopicCard key={id} id={id} highlight={highlight === id} />
            ))}
          </div>
        </div>
      ))}

      {total === 0 && (
        <p className="rounded-card border border-line bg-surface p-8 text-center text-sm text-ink-mute shadow-card">
          {t("guide.empty")}
        </p>
      )}
    </section>
  );
}
