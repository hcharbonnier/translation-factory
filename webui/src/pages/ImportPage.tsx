import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import {
  api,
  apiUpload,
  type ChapterRuleSuggestion,
  type IngestionReport,
  type Job,
  type RelationKind,
  type Work,
} from "../api";
import { ErrorNote, HelpField, HelpNote, HelpTip } from "../help";
import { useI18n } from "../i18n";

const INPUT = "mt-1 block w-full rounded border border-slate-300 px-2 py-1.5 text-sm dark:border-slate-700";
const BTN_PRIMARY =
  "rounded bg-slate-900 px-3 py-1.5 text-sm text-white hover:bg-slate-700 dark:bg-slate-100 dark:text-slate-900 dark:hover:bg-white disabled:opacity-40";

const JOB_ACTIVE = new Set(["pending", "running", "paused", "stopping"]);

const LANGS = [
  { value: "", key: "import.lang.auto" },
  { value: "zh-s", key: "import.lang.zh_s" },
  { value: "zh-t", key: "import.lang.zh_t" },
  { value: "ja", key: "import.lang.ja" },
  { value: "ko", key: "import.lang.ko" },
  { value: "en", key: "import.lang.en" },
  { value: "fr", key: "import.lang.fr" },
];

/** Écran Import (W6.1) : dépôt de fichier, langues, progression, rapport. */
export function ImportPage() {
  const { t, label } = useI18n();
  const [file, setFile] = useState<File | null>(null);
  const [sourceLang, setSourceLang] = useState("");
  const [targetLang, setTargetLang] = useState("fr");
  const [workId, setWorkId] = useState("");
  const [chapterRegex, setChapterRegex] = useState("");
  const [relation, setRelation] = useState<"" | RelationKind>("");
  const [relatedWorkId, setRelatedWorkId] = useState("");
  const [suggestion, setSuggestion] = useState<ChapterRuleSuggestion | null>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Série littéraire : liste des œuvres existantes pour choisir l'œuvre de
  // référence (suite / même univers / préquelle).
  const worksQuery = useQuery({
    queryKey: ["works"],
    queryFn: () => api<Work[]>("/works"),
  });
  const parentWork = worksQuery.data?.find((w) => w.id === relatedWorkId);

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
      // La relation est toujours transmise : sans œuvre de référence, le
      // serveur refuse (400) au lieu d'importer une œuvre autonome en silence.
      if (relation) {
        form.append("relation", relation);
        if (relatedWorkId) {
          form.append("related_work_id", relatedWorkId);
        }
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
      setError(err instanceof Error ? err.message : t("import.error.generic"));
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
        reason: err instanceof Error ? err.message : t("import.error.generic"),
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

  // Étape courante de l'ingestion (texte lisible, pas de code technique).
  const phaseLabel = (phase: string): string => {
    switch (phase) {
      case "parsing":
        return t("import.phase.parsing");
      case "building":
        return t("import.phase.building");
      case "saving":
        return t("import.phase.saving");
      case "done":
        return t("import.phase.done");
      default:
        return t("import.phase.start");
    }
  };

  return (
    <section className="max-w-3xl">
      <h1 className="mb-1 text-2xl font-semibold">{label("nav.import")}</h1>
      <p className="mb-4 text-sm text-slate-500 dark:text-slate-400">{t("import.intro")}</p>

      <HelpNote topic="import.file" className="mb-4">
        <p>{t("import.note.after_import")}</p>
      </HelpNote>

      <div className="rounded bg-white p-4 shadow dark:bg-slate-900">
        <HelpField
          topic="import.file"
          label={t("import.field.file.label")}
          hint={t("import.field.file.hint")}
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
            label={t("import.field.source_lang.label")}
            hint={t("import.field.source_lang.hint")}
          >
            <select className={INPUT} value={sourceLang} onChange={(e) => setSourceLang(e.target.value)}>
              {LANGS.map((l) => (
                <option key={l.value} value={l.value}>
                  {t(l.key)}
                </option>
              ))}
            </select>
          </HelpField>
          <HelpField
            topic="import.langs"
            label={t("import.field.target_lang.label")}
            hint={t("import.field.target_lang.hint")}
          >
            <select className={INPUT} value={targetLang} onChange={(e) => setTargetLang(e.target.value)}>
              {LANGS.map((l) => (
                <option key={l.value} value={l.value}>
                  {t(l.key)}
                </option>
              ))}
            </select>
          </HelpField>
        </div>
        <div className="mt-3">
          <HelpField
            topic="import.workId"
            label={t("import.field.work_id.label")}
            hint={t("import.field.work_id.hint")}
          >
            <input
              className={INPUT}
              value={workId}
              onChange={(e) => setWorkId(e.target.value)}
              placeholder={t("import.field.work_id.placeholder")}
            />
          </HelpField>
        </div>
        <div className="mt-3">
          <HelpField
            topic="import.regex"
            label={t("import.field.chapter_regex.label")}
            hint={t("import.field.chapter_regex.hint")}
          >
            <input
              className={INPUT}
              value={chapterRegex}
              onChange={(e) => setChapterRegex(e.target.value)}
              placeholder={t("import.field.chapter_regex.placeholder")}
            />
          </HelpField>
        </div>
        <div className="mt-3">
          <HelpField
            topic="import.series"
            label={t("import.field.relation.label")}
            hint={t("import.field.relation.hint")}
          >
            <select
              className={INPUT}
              value={relation}
              onChange={(e) => {
                setRelation(e.target.value as "" | RelationKind);
                if (!e.target.value) {
                  setRelatedWorkId("");
                }
              }}
            >
              <option value="">{t("import.relation.none")}</option>
              <option value="sequel">{t("import.relation.sequel")}</option>
              <option value="same_universe">{t("import.relation.same_universe")}</option>
              <option value="prequel">{t("import.relation.prequel")}</option>
            </select>
          </HelpField>
        </div>
        {relation && (
          <div className="mt-3">
            <HelpField
              topic="import.series"
              label={t("import.field.related_work.label")}
              hint={t("import.field.related_work.hint")}
            >
              <select
                className={INPUT}
                value={relatedWorkId}
                onChange={(e) => setRelatedWorkId(e.target.value)}
              >
                <option value="">{t("import.field.related_work.placeholder")}</option>
                {(worksQuery.data ?? []).map((w) => (
                  <option key={w.id} value={w.id}>
                    {w.id} · {w.title}
                  </option>
                ))}
              </select>
            </HelpField>
            {parentWork && parentWork.target_language !== targetLang && (
              <p className="mt-1 text-xs text-amber-700 dark:text-amber-400">
                {t("import.relation.target_mismatch", {
                  parent: parentWork.target_language,
                  target: targetLang,
                })}
              </p>
            )}
          </div>
        )}
        <div className="mt-2 flex flex-wrap items-center gap-2">
          <button
            type="button"
            className="rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 disabled:opacity-40 dark:border-slate-700 dark:hover:bg-slate-800"
            disabled={!file || suggestRule.isPending}
            onClick={() => suggestRule.mutate()}
          >
            {suggestRule.isPending ? t("import.suggest.pending") : t("import.suggest.button")}
            <HelpTip topic="import.suggest" />
          </button>
          <span className="text-xs text-slate-500 dark:text-slate-400">
            {t("import.suggest.hint")}
          </span>
        </div>
        {suggestion && (
          <div
            className={`mt-2 rounded px-3 py-2 text-xs ${
              suggestion.valid ? "bg-emerald-50 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300" : "bg-amber-50 text-amber-800 dark:bg-amber-950 dark:text-amber-300"
            }`}
          >
            {suggestion.valid ? (
              <>{t("import.suggest.accepted", { count: suggestion.match_count })}</>
            ) : (
              <>
                {t("import.suggest.rejected", {
                  code: suggestion.reason_code ?? "",
                  reason: suggestion.reason ?? "",
                })}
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
                {t("import.suggest.holes", { holes: suggestion.holes.join(", ") })}
              </p>
            )}
            {suggestion.cuts.length > 0 && (
              <details className="mt-1">
                <summary className="cursor-pointer">
                  {t("import.suggest.cuts", { count: suggestion.cuts.length })}
                </summary>
                <ul className="mt-1 list-inside list-disc">
                  {suggestion.cuts.map((cut) => (
                    <li key={`${cut.line}:${cut.number}`}>
                      {t("import.suggest.cut_item", {
                        line: cut.line,
                        chapter: cut.number,
                        chars: cut.chars,
                        text: cut.text,
                      })}
                    </li>
                  ))}
                </ul>
              </details>
            )}
            {suggestion.long_chapters.length > 0 && (
              <p className="mt-1 text-red-700 dark:text-red-400">
                {t("import.suggest.long_chapters", { chapters: suggestion.long_chapters.join(", ") })}
              </p>
            )}
            {suggestion.uncovered.length > 0 && (
              <details className="mt-1">
                <summary className="cursor-pointer">
                  {t("import.suggest.uncovered", { count: suggestion.uncovered.length })}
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
                {t("import.suggest.warnings", { warnings: suggestion.warnings.join(", ") })}
              </p>
            )}
          </div>
        )}
        {error && (
          <ErrorNote className="mt-3" hint={t("import.error.hint")}>
            {error}
          </ErrorNote>
        )}
        <button
          className={`${BTN_PRIMARY} mt-4`}
          disabled={!file || ingest.isPending || running}
          onClick={() => ingest.mutate()}
        >
          {ingest.isPending
            ? t("import.button.uploading")
            : running
              ? t("import.button.running")
              : t("import.button.start")}
          <HelpTip topic="stage.ingest" />
        </button>
      </div>

      {current && running && (
        <div className="mt-4 rounded bg-white p-4 shadow dark:bg-slate-900">
          <h2 className="mb-2 font-semibold">{t("import.progress.title")}</h2>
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
            {phaseLabel(current.progress?.phase ?? "")}
            {current.progress?.total
              ? ` — ${current.progress.current ?? 0}/${current.progress.total}`
              : ""}
            {current.progress?.message ? ` · ${current.progress.message}` : ""}
          </p>
        </div>
      )}

      {current && current.status === "failed" && (
        <ErrorNote className="mt-4" hint={t("import.error.retry_hint")}>
          {t("import.error.interrupted", { error: current.error ?? "" })}
        </ErrorNote>
      )}
      {current && current.status === "canceled" && (
        <p className="mt-4 rounded bg-amber-50 px-3 py-2 text-sm text-amber-800 dark:bg-amber-950 dark:text-amber-300">
          {t("import.error.canceled")}
        </p>
      )}

      {rep && (
        <div className="mt-4 rounded bg-white p-4 shadow dark:bg-slate-900">
          <h2 className="mb-2 font-semibold">
            {t("import.report.title")}
            <HelpTip topic="import.report" />
            {rep.fatal && <span className="text-red-700 dark:text-red-400"> {t("import.report.fatal")}</span>}
          </h2>
          <p className="mb-2 text-sm whitespace-pre-wrap text-slate-600 dark:text-slate-300">{rep.summary}</p>
          <div className="grid grid-cols-2 gap-2 text-sm sm:grid-cols-4">
            <div className="rounded bg-slate-50 p-2 dark:bg-slate-800">
              {t("import.report.chapters", { count: rep.chapter_count })}
            </div>
            <div className="rounded bg-slate-50 p-2 dark:bg-slate-800">
              {t("import.report.paragraphs", { count: rep.segment_count })}
            </div>
            <div className="rounded bg-slate-50 p-2 dark:bg-slate-800">
              {t("import.report.chars", { count: rep.total_chars })}
            </div>
            <div className="rounded bg-slate-50 p-2 dark:bg-slate-800">
              {t("import.report.truncated", { count: rep.truncated.length })}
            </div>
          </div>
          {rep.encoding && (
            <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">
              {t("import.report.encoding", { encoding: rep.encoding })}
              {rep.fallback && ` · ${t("import.report.fallback", { fallback: rep.fallback })}`}
              {rep.renumbered && ` · ${t("import.report.renumbered")}`}
              {rep.chapter_regex && ` · ${t("import.report.regex", { regex: rep.chapter_regex })}`}
            </p>
          )}
          {rep.fallback && (
            <HelpNote tone="warning" className="mt-2">
              {t("import.report.fallback_note", { fallback: rep.fallback })}
            </HelpNote>
          )}
          {rep.warnings.map((w) => (
            <p key={w} className="mt-1 text-xs text-amber-700 dark:text-amber-400">
              {w}
            </p>
          ))}
          {rep.holes.length > 0 && (
            <p className="mt-2 text-sm text-red-700 dark:text-red-400">
              {t("import.report.holes", { holes: rep.holes.join(", ") })}
            </p>
          )}
          {rep.duplicates.length > 0 && (
            <p className="mt-1 text-sm text-red-700 dark:text-red-400">
              {t("import.report.duplicates", { duplicates: rep.duplicates.join(", ") })}
            </p>
          )}
          {rep.empty.length > 0 && (
            <p className="mt-1 text-sm text-amber-700 dark:text-amber-400">
              {t("import.report.empty", { chapters: rep.empty.join(", ") })}
            </p>
          )}
          <Link
            className="mt-3 inline-block rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
            to={`/works/${rep.work_id}`}
          >
            {t("import.report.open_work", { title: rep.title ?? rep.work_id })}
            <HelpTip topic="pipeline" />
          </Link>
        </div>
      )}
    </section>
  );
}
