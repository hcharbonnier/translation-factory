/** Page « Guide & aide » : parcours, explications et glossaire.
 *
 * Point d'entrée de l'aide : tout ce qui est expliqué dans les infobulles se
 * retrouve ici, en version longue, avec un sommaire et une recherche.
 */

import { useEffect, useMemo, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { HelpNote, HelpTip } from "../help";
import { HELP_GROUPS, HELP_TOPICS, type HelpTopic } from "../help/content";

const QUICK_STEPS: {
  title: string;
  detail: string;
  to: string;
  linkLabel: string;
  topic: string;
}[] = [
  {
    title: "1. Importer le fichier",
    detail:
      "Déposez le livre (TXT ou EPUB) et vérifiez le rapport d'import : chapitres, encodage, " +
      "numérotation. C'est l'étape la plus rapide, elle ne coûte rien.",
    to: "/import",
    linkLabel: "Ouvrir « Ajouter un livre »",
    topic: "stage.ingest",
  },
  {
    title: "2. Préparer le vocabulaire",
    detail:
      "L'application analyse l'œuvre et fixe la façon de traduire chaque nom et chaque terme. " +
      "C'est cette étape qui évite les incohérences d'un bout à l'autre du livre.",
    to: "",
    linkLabel: "Voir la fiche de l'œuvre",
    topic: "stage.prepass",
  },
  {
    title: "3. Traduire",
    detail:
      "Le texte est traduit chapitre par chapitre, en tenant compte du vocabulaire et des " +
      "chapitres précédents. Vous pouvez mettre en pause et reprendre à tout moment.",
    to: "",
    linkLabel: "Voir la fiche de l'œuvre",
    topic: "stage.translate",
  },
  {
    title: "4. Relire et contrôler",
    detail:
      "Parcourez les passages signalés, corrigez à la main ce qui doit l'être, et consultez " +
      "le rapport d'audit pour les incohérences à l'échelle de l'œuvre.",
    to: "",
    linkLabel: "Voir la fiche de l'œuvre",
    topic: "review",
  },
  {
    title: "5. Exporter",
    detail:
      "Récupérez le livre final au format EPUB (lisible sur une liseuse) et le fichier " +
      "bilingue, qui place chaque paragraphe original à côté de sa traduction.",
    to: "",
    linkLabel: "Voir la fiche de l'œuvre",
    topic: "stage.export",
  },
];

function topicMatches(topic: HelpTopic, needle: string): boolean {
  if (!needle) return true;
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

function TopicCard({
  id,
  topic,
  highlight,
}: {
  id: string;
  topic: HelpTopic;
  highlight: boolean;
}) {
  const related = (topic.related ?? []).filter((key) => HELP_TOPICS[key]);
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
      {topic.steps && (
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
            Détail technique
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
              {HELP_TOPICS[key].title}
            </a>
          ))}
        </div>
      )}
    </section>
  );
}

export function GuidePage() {
  const location = useLocation();
  const [search, setSearch] = useState("");
  const [highlight, setHighlight] = useState<string | null>(null);

  const needle = search.trim().toLowerCase();

  const byGroup = useMemo(
    () =>
      HELP_GROUPS.map((group) => ({
        group,
        topics: Object.entries(HELP_TOPICS)
          .filter(([, topic]) => (topic.group ?? "general") === group.key)
          .filter(([, topic]) => topicMatches(topic, needle)),
      })).filter((entry) => entry.topics.length > 0),
    [needle],
  );

  const total = byGroup.reduce((sum, entry) => sum + entry.topics.length, 0);

  // Sujet ciblé par le lien « Ouvrir dans le guide » : on met en évidence et on
  // amène le sujet à l'écran. Le listener `hashchange` couvre aussi les liens
  // internes au guide (navigation par ancre, sans rechargement de page).
  useEffect(() => {
    const apply = () => {
      const hash = window.location.hash.replace(/^#topic-/, "");
      if (!hash || !HELP_TOPICS[hash]) return;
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
        <h1 className="text-2xl font-semibold">Guide & aide</h1>
        <label className="ml-auto flex items-center gap-2 text-sm">
          Rechercher
          <input
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            placeholder="ex. budget, bible, pause…"
            className="w-56 rounded border border-slate-300 px-2 py-1 dark:border-slate-700"
          />
        </label>
      </div>

      <HelpNote topic="app" className="mb-4">
        <p>
          Ce guide reprend tout ce que l'application peut faire, expliqué sans jargon. Un bouton{" "}
          <span className="font-semibold">?</span> affiché à côté d'un champ ou d'une action
          ouvre la même explication, directement là où vous en avez besoin.
        </p>
      </HelpNote>

      <h2 className="mb-2 text-lg font-semibold">Premiers pas</h2>
      <ol className="mb-6 grid gap-3 md:grid-cols-2">
        {QUICK_STEPS.map((step) => (
          <li key={step.title} className="rounded bg-white p-4 shadow dark:bg-slate-900">
            <p className="flex items-center gap-1 font-semibold">
              {step.title}
              <HelpTip topic={step.topic} />
            </p>
            <p className="mt-1 text-sm text-slate-700 dark:text-slate-200">{step.detail}</p>
            {step.to ? (
              <Link
                to={step.to}
                className="mt-2 inline-block text-sm text-blue-700 hover:underline dark:text-blue-400"
              >
                {step.linkLabel} →
              </Link>
            ) : (
              <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">
                {step.linkLabel} (depuis la fiche d'une œuvre)
              </p>
            )}
          </li>
        ))}
      </ol>

      {needle && (
        <p className="mb-3 text-sm text-slate-500 dark:text-slate-400">
          {total} sujet(s) correspondent à « {search} ».
        </p>
      )}

      {byGroup.map(({ group, topics }) => (
        <div key={group.key} className="mb-6">
          <h2 className="mb-1 text-lg font-semibold">{group.label}</h2>
          <p className="mb-3 text-sm text-slate-500 dark:text-slate-400">{group.intro}</p>
          <div className="grid gap-3 lg:grid-cols-2">
            {topics.map(([id, topic]) => (
              <TopicCard
                key={id}
                id={id}
                topic={topic}
                highlight={highlight === id}
              />
            ))}
          </div>
        </div>
      ))}

      {total === 0 && (
        <p className="rounded bg-white p-6 text-center text-slate-500 shadow dark:bg-slate-900 dark:text-slate-400">
          Aucun sujet ne correspond à cette recherche.
        </p>
      )}
    </section>
  );
}
