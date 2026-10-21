import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import {
  api,
  apiUpload,
  type ChapterRuleSuggestion,
  type IngestionReport,
  type Job,
} from "../api";
import { ErrorNote, HelpField, HelpNote, HelpTip, useT } from "../help";

const INPUT = "mt-1 block w-full rounded border border-slate-300 px-2 py-1.5 text-sm dark:border-slate-700";
const BTN_PRIMARY =
  "rounded bg-slate-900 px-3 py-1.5 text-sm text-white hover:bg-slate-700 dark:bg-slate-100 dark:text-slate-900 dark:hover:bg-white disabled:opacity-40";

const JOB_ACTIVE = new Set(["pending", "running", "paused"]);
const PHASE_LABELS: Record<string, string> = {
  parsing: "Analyse du fichier source",
  building: "Segmentation des chapitres",
  saving: "Enregistrement",
  done: "Terminé",
};

const LANGS = [
  { value: "", label: "auto (détection)" },
  { value: "zh-s", label: "chinois simplifié (zh-s)" },
  { value: "zh-t", label: "chinois traditionnel (zh-t)" },
  { value: "ja", label: "japonais (ja)" },
  { value: "ko", label: "coréen (ko)" },
  { value: "en", label: "anglais (en)" },
  { value: "fr", label: "français (fr)" },
];

/** Écran Import (W6.1) : dépôt de fichier, langues, progression, rapport. */
export function ImportPage() {
  const t = useT();
  const [file, setFile] = useState<File | null>(null);
  const [sourceLang, setSourceLang] = useState("");
  const [targetLang, setTargetLang] = useState("fr");
  const [workId, setWorkId] = useState("");
  const [chapterRegex, setChapterRegex] = useState("");
  const [suggestion, setSuggestion] = useState<ChapterRuleSuggestion | null>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [error, setError] = useState<string | null>(null);

  const ingest = useMutation({
    mutationFn: () => {
      const form = new FormData();
      if (file) {
        form.append("file", file);
      }
      if (sourceLang) {
        form.append("source_lang", sourceLang);
      }
      if (targetLang) {
        form.append("target_lang", targetLang);
      }
      if (workId.trim()) {
        form.append("work_id", workId.trim());
      }
      if (chapterRegex.trim()) {
        form.append("chapter_regex", chapterRegex.trim());
      }
      // Import asynchrone (202) : le job créé pilote la progression.
      return apiUpload<Job>("/works/ingest", form);
    },
    onSuccess: (data) => {
      setJob(data);
      setError(null);
    },
    onError: (err: unknown) => {
      setJob(null);
      setError(err instanceof Error ? err.message : "erreur");
    },
  });

  // Progression : le job d'ingestion est suivi par polling jusqu'à son état
  // final ; le rapport n'est lu qu'une fois l'ingestion terminée.
  const jobQuery = useQuery({
    queryKey: ["ingest-job", job?.work_id ?? "", job?.id ?? 0],
    queryFn: () => api<Job[]>(`/works/${job?.work_id}/jobs`),
    enabled: !!job,
    refetchInterval: (query) => {
      const latest = query.state.data?.find((j) => j.id === job?.id) ?? job;
      return latest && JOB_ACTIVE.has(latest.status) ? 700 : false;
    },
  });
  const current = jobQuery.data?.find((j) => j.id === job?.id) ?? job;
  const running = !!current && JOB_ACTIVE.has(current.status);

  // Rapport final : porté par `jobs.result` (provenance incluse : encodage,
  // repli, règle fournie) — lisible après rechargement de la page.
  const rep = (current?.result?.report as IngestionReport | undefined) ?? undefined;

  // Assistant E8 : propose une règle de titres (regex) via un petit LLM, hors
  // ingestion — la règle est validée côté serveur avant d'être retournée.
  const suggestRule = useMutation({
    mutationFn: () => {
      const form = new FormData();
      if (file) {
        form.append("file", file);
      }
      return apiUpload<ChapterRuleSuggestion>("/works/ingest/suggest-chapter-regex", form);
    },
    onSuccess: (data) => {
      setSuggestion(data);
      if (data.valid && data.pattern) {
        setChapterRegex(data.pattern);
      }
    },
    onError: (err: unknown) => {
      setSuggestion({
        pattern: null,
        examples: [],
        valid: false,
        reason: err instanceof Error ? err.message : "erreur",
        reason_code: "REQUEST_FAILED",
        match_count: 0,
        encoding: null,
        warnings: [],
        uncovered: [],
        holes: [],
        cuts: [],
        long_chapters: [],
        provenance: {},
      });
    },
  });

  return (
    <section className="max-w-3xl">
      <h1 className="mb-1 text-2xl font-semibold">{t("nav.import")}</h1>
      <p className="mb-4 text-sm text-slate-500 dark:text-slate-400">
        Déposez votre livre, choisissez les langues, puis lancez l'import. L'application lit le
        fichier et le découpe en chapitres et paragraphes : cette étape est gratuite et
        instantanée.
      </p>

      <HelpNote topic="import.file" className="mb-4">
        <p>
          Après l'import, la fiche de l'œuvre s'ouvre : vous y lancerez la préparation du
          vocabulaire, puis la traduction. L'import ne consomme aucun appel au service de
          traduction.
        </p>
      </HelpNote>

      <div className="rounded bg-white p-4 shadow dark:bg-slate-900">
        <HelpField
          topic="import.file"
          label="Fichier source (TXT ou EPUB)"
          hint="Le texte du livre à traduire. Formats acceptés : TXT (fichier texte) ou EPUB (liseuse). Taille maximale : 64 Mo."
        >
          <input
            type="file"
            accept=".txt,.epub"
            className={INPUT}
            onChange={(e) => setFile(e.target.files?.[0] ?? null)}
          />
        </HelpField>
        <div className="mt-3 grid grid-cols-2 gap-3">
          <HelpField
            topic="import.langs"
            label="Langue du texte original"
            hint="Laissez « auto » si vous ne connaissez pas la langue : l'application la détecte."
          >
            <select className={INPUT} value={sourceLang} onChange={(e) => setSourceLang(e.target.value)}>
              {LANGS.map((l) => (
                <option key={l.value} value={l.value}>
                  {l.label}
                </option>
              ))}
            </select>
          </HelpField>
          <HelpField
            topic="import.langs"
            label="Langue de la traduction souhaitée"
            hint="La langue dans laquelle vous voulez obtenir le livre."
          >
            <select className={INPUT} value={targetLang} onChange={(e) => setTargetLang(e.target.value)}>
              {LANGS.map((l) => (
                <option key={l.value} value={l.value}>
                  {l.label}
                </option>
              ))}
            </select>
          </HelpField>
        </div>
        <div className="mt-3">
          <HelpField
            topic="import.workId"
            label="Identifiant d'œuvre (facultatif)"
            hint="Le nom interne du projet (par exemple « w001 »). Laissez vide : un identifiant est attribué automatiquement."
          >
            <input
              className={INPUT}
              value={workId}
              onChange={(e) => setWorkId(e.target.value)}
              placeholder="auto si vide"
            />
          </HelpField>
        </div>
        <div className="mt-3">
          <HelpField
            topic="import.regex"
            label="Règle de titres de chapitre (facultatif)"
            hint="À remplir seulement si les chapitres ne sont pas reconnus automatiquement. Sans règle, l'application essaie les formats habituels, puis une détection générale, puis un seul chapitre — jamais zéro."
          >
            <input
              className={INPUT}
              value={chapterRegex}
              onChange={(e) => setChapterRegex(e.target.value)}
              placeholder="ex. ^Chapitre ([0-9]+) ?(.*)$"
            />
          </HelpField>
        </div>
        <div className="mt-2 flex flex-wrap items-center gap-2">
          <button
            type="button"
            className="rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 disabled:opacity-40 dark:border-slate-700 dark:hover:bg-slate-800"
            disabled={!file || suggestRule.isPending}
            onClick={() => suggestRule.mutate()}
          >
            {suggestRule.isPending ? "Analyse en cours…" : "Proposer un découpage (assistant)"}
            <HelpTip topic="import.suggest" />
          </button>
          <span className="text-xs text-slate-500 dark:text-slate-400">
            L'assistant propose une règle de titres et affiche un aperçu.
          </span>
        </div>
        {suggestion && (
          <div
            className={`mt-2 rounded px-3 py-2 text-xs ${
              suggestion.valid ? "bg-emerald-50 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300" : "bg-amber-50 text-amber-800 dark:bg-amber-950 dark:text-amber-300"
            }`}
          >
            {suggestion.valid ? (
              <>
                Règle retenue ({suggestion.match_count} titres) — remplie dans le champ ci-dessus,
                à vérifier avant l'import.
              </>
            ) : (
              <>
                Règle rejetée [{suggestion.reason_code}] : {suggestion.reason}
              </>
            )}
            {suggestion.examples.length > 0 && (
              <ul className="mt-1 list-inside list-disc">
                {suggestion.examples.map((line) => (
                  <li key={line}>{line}</li>
                ))}
              </ul>
            )}
            {suggestion.holes.length > 0 && (
              <p className="mt-1 text-red-700 dark:text-red-400">
                Trous de numérotation : {suggestion.holes.join(", ")}
              </p>
            )}
            {suggestion.cuts.length > 0 && (
              <details className="mt-1">
                <summary className="cursor-pointer">
                  Coupures ({suggestion.cuts.length}) — aperçu de la répartition
                </summary>
                <ul className="mt-1 list-inside list-disc">
                  {suggestion.cuts.map((cut) => (
                    <li key={`${cut.line}:${cut.number}`}>
                      ligne {cut.line} — chapitre {cut.number} ({cut.chars} car.) : {cut.text}
                    </li>
                  ))}
                </ul>
              </details>
            )}
            {suggestion.long_chapters.length > 0 && (
              <p className="mt-1 text-red-700 dark:text-red-400">
                Chapitres anormalement longs : {suggestion.long_chapters.join(", ")}
              </p>
            )}
            {suggestion.uncovered.length > 0 && (
              <details className="mt-1">
                <summary className="cursor-pointer">
                  Candidats non couverts par la règle ({suggestion.uncovered.length}) — faux
                  négatifs potentiels
                </summary>
                <ul className="mt-1 list-inside list-disc">
                  {suggestion.uncovered.map((line) => (
                    <li key={line}>? {line}</li>
                  ))}
                </ul>
              </details>
            )}
            {suggestion.warnings.length > 0 && (
              <p className="mt-1 text-amber-700 dark:text-amber-400">
                Avertissements : {suggestion.warnings.join(", ")}
              </p>
            )}
          </div>
        )}
        {error && (
          <ErrorNote
            className="mt-3"
            hint="Vérifiez que le fichier est bien en TXT ou EPUB, et qu'il n'est pas protégé par mot de passe."
          >
            {error}
          </ErrorNote>
        )}
        <button
          className={`${BTN_PRIMARY} mt-4`}
          disabled={!file || ingest.isPending || running}
          onClick={() => ingest.mutate()}
        >
          {ingest.isPending
            ? "Dépôt du fichier…"
            : running
              ? "Import en cours…"
              : "Importer le livre"}
          <HelpTip topic="stage.ingest" />
        </button>
      </div>

      {current && running && (
        <div className="mt-4 rounded bg-white p-4 shadow dark:bg-slate-900">
          <h2 className="mb-2 font-semibold">Import en cours…</h2>
          <div className="h-2 w-full rounded bg-slate-100 dark:bg-slate-800">
            <div
              className="h-2 rounded bg-slate-900 transition-all dark:bg-slate-100"
              style={{
                width: current.progress?.total
                  ? `${Math.round(((current.progress.current ?? 0) / current.progress.total) * 100)}%`
                  : "5%",
              }}
            />
          </div>
          <p className="mt-2 text-xs text-slate-600 dark:text-slate-300">
            {PHASE_LABELS[current.progress?.phase ?? ""] ?? "Démarrage"}
            {current.progress?.total
              ? ` — ${current.progress.current ?? 0}/${current.progress.total}`
              : ""}
            {current.progress?.message ? ` · ${current.progress.message}` : ""}
          </p>
        </div>
      )}

      {current && current.status === "failed" && (
        <ErrorNote className="mt-4" hint="Corrigez la cause puis relancez l'import.">
          Import interrompu : {current.error}
        </ErrorNote>
      )}
      {current && current.status === "canceled" && (
        <p className="mt-4 rounded bg-amber-50 px-3 py-2 text-sm text-amber-800 dark:bg-amber-950 dark:text-amber-300">
          Import annulé.
        </p>
      )}

      {rep && (
        <div className="mt-4 rounded bg-white p-4 shadow dark:bg-slate-900">
          <h2 className="mb-2 font-semibold">
            Rapport d'import
            <HelpTip topic="import.report" />
            {rep.fatal && <span className="text-red-700 dark:text-red-400"> — fatal</span>}
          </h2>
          <p className="mb-2 text-sm whitespace-pre-wrap text-slate-600 dark:text-slate-300">{rep.summary}</p>
          <div className="grid grid-cols-2 gap-2 text-sm sm:grid-cols-4">
            <div className="rounded bg-slate-50 p-2 dark:bg-slate-800">chapitres : {rep.chapter_count}</div>
            <div className="rounded bg-slate-50 p-2 dark:bg-slate-800">paragraphes : {rep.segment_count}</div>
            <div className="rounded bg-slate-50 p-2 dark:bg-slate-800">caractères : {rep.total_chars}</div>
            <div className="rounded bg-slate-50 p-2 dark:bg-slate-800">tronqués : {rep.truncated.length}</div>
          </div>
          {rep.encoding && (
            <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">
              encodage : {rep.encoding}
              {rep.fallback && ` · découpage de repli : ${rep.fallback}`}
              {rep.renumbered && " · chapitres renumérotés"}
              {rep.chapter_regex && ` · règle fournie : ${rep.chapter_regex}`}
            </p>
          )}
          {rep.fallback && (
            <HelpNote tone="warning" className="mt-2">
              Découpage de repli ({rep.fallback}) : aucun titre de chapitre n'a été reconnu
              automatiquement — vérifier le découpage avant de lancer la traduction.
            </HelpNote>
          )}
          {rep.warnings.map((w) => (
            <p key={w} className="mt-1 text-xs text-amber-700 dark:text-amber-400">
              {w}
            </p>
          ))}
          {rep.holes.length > 0 && (
            <p className="mt-2 text-sm text-red-700 dark:text-red-400">
              Trous de numérotation : {rep.holes.join(", ")}
            </p>
          )}
          {rep.duplicates.length > 0 && (
            <p className="mt-1 text-sm text-red-700 dark:text-red-400">
              Doublons : {rep.duplicates.join(", ")}
            </p>
          )}
          {rep.empty.length > 0 && (
            <p className="mt-1 text-sm text-amber-700 dark:text-amber-400">
              Chapitres vides : {rep.empty.join(", ")}
            </p>
          )}
          <Link
            className="mt-3 inline-block rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
            to={`/works/${rep.work_id}`}
          >
            Voir la fiche œuvre ({rep.title ?? rep.work_id})
            <HelpTip topic="pipeline" />
          </Link>
        </div>
      )}
    </section>
  );
}
