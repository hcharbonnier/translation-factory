/** Écran Import (W6.1) : dépôt de fichier, langues, progression, rapport. */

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
import { JobEtaChip, useJobEta } from "../components/JobEta";
import { etaSampleFromProgress } from "./jobEta";
import {
  Button,
  Disclosure,
  Field,
  PageHeader,
  Panel,
  Progress,
  Select,
  TextInput,
  buttonClass,
} from "../ui";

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

/** Étape courante de l'ingestion (texte lisible, pas de code technique). */
function usePhaseLabel() {
  const { t } = useI18n();
  return (phase: string): string => {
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
}

function SuggestionBox({ suggestion }: { suggestion: ChapterRuleSuggestion }) {
  const { t } = useI18n();
  return (
    <div
      className={`mt-3 rounded-control border px-3.5 py-2.5 text-xs ${
        suggestion.valid
          ? "border-ok/25 bg-ok-soft text-ok"
          : "border-warn/25 bg-warn-soft text-warn"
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
        <ul className="mt-1.5 list-inside list-disc">
          {suggestion.examples.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      )}
      {suggestion.holes.length > 0 && (
        <p className="mt-1.5 text-danger">
          {t("import.suggest.holes", { holes: suggestion.holes.join(", ") })}
        </p>
      )}
      {suggestion.cuts.length > 0 && (
        <Disclosure
          className="mt-1.5 border-0 bg-transparent"
          summary={t("import.suggest.cuts", { count: suggestion.cuts.length })}
        >
          <ul className="list-inside list-disc">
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
        </Disclosure>
      )}
      {suggestion.long_chapters.length > 0 && (
        <p className="mt-1.5 text-danger">
          {t("import.suggest.long_chapters", { chapters: suggestion.long_chapters.join(", ") })}
        </p>
      )}
      {suggestion.uncovered.length > 0 && (
        <Disclosure
          className="mt-1.5 border-0 bg-transparent"
          summary={t("import.suggest.uncovered", { count: suggestion.uncovered.length })}
        >
          <ul className="list-inside list-disc">
            {suggestion.uncovered.map((line) => (
              <li key={line}>? {line}</li>
            ))}
          </ul>
        </Disclosure>
      )}
      {suggestion.warnings.length > 0 && (
        <p className="mt-1.5 text-warn">
          {t("import.suggest.warnings", { warnings: suggestion.warnings.join(", ") })}
        </p>
      )}
    </div>
  );
}

export function ImportPage() {
  const { t, label } = useI18n();
  const phaseLabel = usePhaseLabel();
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
  const eta = useJobEta(current?.progress, current?.status === "running");
  const etaReady = etaSampleFromProgress(current?.progress, 0) !== null;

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

  return (
    <section className="max-w-3xl">
      <PageHeader title={label("nav.import")}>{t("import.intro")}</PageHeader>

      <HelpNote topic="import.file" className="mb-5">
        <p>{t("import.note.after_import")}</p>
      </HelpNote>

      <Panel className="mb-5">
        {/* 1. Fichier source */}
        <div className="border-b border-line pb-4">
          <div className="mb-1.5 flex items-center gap-2 text-xs font-semibold uppercase tracking-wide text-ink-mute">
            1 · {t("import.field.file.label")}
            <HelpTip topic="import.file" />
          </div>
          <input
            type="file"
            accept=".txt,.epub"
            aria-label={t("import.field.file.label")}
            className="block w-full cursor-pointer rounded-control border border-line-strong bg-surface-2 px-2.5 py-1.5 text-sm text-ink file:me-3 file:rounded-control file:border-0 file:bg-surface-3 file:px-3 file:py-1 file:text-xs file:font-medium"
            onChange={(e) => setFile(e.target.files?.[0] ?? null)}
          />
          <p className="mt-1 text-xs text-ink-mute">{t("import.field.file.hint")}</p>
        </div>

        {/* 2. Langues et identité */}
        <div className="border-b border-line py-4">
          <div className="mb-3 text-xs font-semibold uppercase tracking-wide text-ink-mute">
            2 · {t("import.field.source_lang.label")} / {t("import.field.target_lang.label")}
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <HelpField
              topic="import.langs"
              label={t("import.field.source_lang.label")}
              hint={t("import.field.source_lang.hint")}
            >
              <Select
                className="mt-1"
                value={sourceLang}
                onChange={(e) => setSourceLang(e.target.value)}
              >
                {LANGS.map((l) => (
                  <option key={l.value} value={l.value}>
                    {t(l.key)}
                  </option>
                ))}
              </Select>
            </HelpField>
            <HelpField
              topic="import.langs"
              label={t("import.field.target_lang.label")}
              hint={t("import.field.target_lang.hint")}
            >
              <Select
                className="mt-1"
                value={targetLang}
                onChange={(e) => setTargetLang(e.target.value)}
              >
                {LANGS.map((l) => (
                  <option key={l.value} value={l.value}>
                    {t(l.key)}
                  </option>
                ))}
              </Select>
            </HelpField>
          </div>
          <div className="mt-4">
            <HelpField
              topic="import.workId"
              label={t("import.field.work_id.label")}
              hint={t("import.field.work_id.hint")}
            >
              <TextInput
                className="mt-1"
                value={workId}
                onChange={(e) => setWorkId(e.target.value)}
                placeholder={t("import.field.work_id.placeholder")}
              />
            </HelpField>
          </div>
        </div>

        {/* 3. Règle de chapitrage */}
        <div className="border-b border-line py-4">
          <HelpField
            topic="import.regex"
            label={t("import.field.chapter_regex.label")}
            hint={t("import.field.chapter_regex.hint")}
          >
            <TextInput
              className="mt-1"
              value={chapterRegex}
              onChange={(e) => setChapterRegex(e.target.value)}
              placeholder={t("import.field.chapter_regex.placeholder")}
            />
          </HelpField>
          <div className="mt-2.5 flex flex-wrap items-center gap-2">
            <Button
              size="sm"
              busy={suggestRule.isPending}
              disabled={!file}
              onClick={() => suggestRule.mutate()}
            >
              {suggestRule.isPending ? t("import.suggest.pending") : t("import.suggest.button")}
              <HelpTip topic="import.suggest" />
            </Button>
            <span className="text-xs text-ink-mute">{t("import.suggest.hint")}</span>
          </div>
          {suggestion && <SuggestionBox suggestion={suggestion} />}
        </div>

        {/* 4. Série littéraire */}
        <div className="py-4">
          <HelpField
            topic="import.series"
            label={t("import.field.relation.label")}
            hint={t("import.field.relation.hint")}
          >
            <Select
              className="mt-1"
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
            </Select>
          </HelpField>
          {relation && (
            <div className="mt-3">
              <HelpField
                topic="import.series"
                label={t("import.field.related_work.label")}
                hint={t("import.field.related_work.hint")}
              >
                <Select
                  className="mt-1"
                  value={relatedWorkId}
                  onChange={(e) => setRelatedWorkId(e.target.value)}
                >
                  <option value="">{t("import.field.related_work.placeholder")}</option>
                  {(worksQuery.data ?? []).map((w) => (
                    <option key={w.id} value={w.id}>
                      {w.id} · {w.title}
                    </option>
                  ))}
                </Select>
              </HelpField>
              {parentWork && parentWork.target_language !== targetLang && (
                <p className="mt-1.5 text-xs text-warn">
                  {t("import.relation.target_mismatch", {
                    parent: parentWork.target_language,
                    target: targetLang,
                  })}
                </p>
              )}
            </div>
          )}
        </div>

        {error && (
          <ErrorNote className="mb-4" hint={t("import.error.hint")}>
            {error}
          </ErrorNote>
        )}

        <div className="flex items-center gap-3 border-t border-line pt-4">
          <Button
            variant="primary"
            busy={ingest.isPending}
            disabled={!file || running}
            onClick={() => ingest.mutate()}
          >
            {ingest.isPending
              ? t("import.button.uploading")
              : running
                ? t("import.button.running")
                : t("import.button.start")}
            <HelpTip topic="stage.ingest" />
          </Button>
          <Field
            label={<span className="sr-only">{t("import.progress.title")}</span>}
            className="flex-1"
          >
            {running ? (
              <Progress
                label={t("import.progress.title")}
                value={
                  current?.progress?.total
                    ? (current.progress.current ?? 0) / current.progress.total
                    : null
                }
              />
            ) : null}
          </Field>
        </div>
        {current && running && (
          <p className="mt-2 text-xs text-ink-mute">
            {phaseLabel(current.progress?.phase ?? "")}
            {current.progress?.total
              ? ` — ${current.progress.current ?? 0}/${current.progress.total}`
              : ""}
            {current.progress?.message ? ` · ${current.progress.message}` : ""}
            {current.status === "running" && etaReady && (
              <span className="ms-2 inline-block align-middle">
                <JobEtaChip estimate={eta} />
              </span>
            )}
          </p>
        )}
      </Panel>

      {current && current.status === "failed" && (
        <ErrorNote className="mb-4" hint={t("import.error.retry_hint")}>
          {t("import.error.interrupted", { error: current.error ?? "" })}
        </ErrorNote>
      )}
      {current && current.status === "canceled" && (
        <HelpNote tone="warning" className="mb-4">
          {t("import.error.canceled")}
        </HelpNote>
      )}

      {rep && (
        <Panel
          title={
            <span className="flex items-center gap-1.5">
              {t("import.report.title")}
              <HelpTip topic="import.report" />
              {rep.fatal && <span className="text-danger">{t("import.report.fatal")}</span>}
            </span>
          }
          actions={
            <Link className={buttonClass("secondary", "sm")} to={`/works/${rep.work_id}`}>
              {t("import.report.open_work", { title: rep.title ?? rep.work_id })}
              <HelpTip topic="pipeline" />
            </Link>
          }
        >
          <p className="mb-3 text-sm whitespace-pre-wrap text-ink-soft">{rep.summary}</p>
          <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
            <div className="rounded-card border border-line bg-surface-2 px-3.5 py-2.5 text-sm text-ink">
              {t("import.report.chapters", { count: rep.chapter_count })}
            </div>
            <div className="rounded-card border border-line bg-surface-2 px-3.5 py-2.5 text-sm text-ink">
              {t("import.report.paragraphs", { count: rep.segment_count })}
            </div>
            <div className="rounded-card border border-line bg-surface-2 px-3.5 py-2.5 text-sm text-ink">
              {t("import.report.chars", { count: rep.total_chars })}
            </div>
            <div className="rounded-card border border-line bg-surface-2 px-3.5 py-2.5 text-sm text-ink">
              {t("import.report.truncated", { count: rep.truncated.length })}
            </div>
          </div>
          {rep.encoding && (
            <p className="mt-2.5 text-xs text-ink-mute">
              {t("import.report.encoding", { encoding: rep.encoding })}
              {rep.fallback && ` · ${t("import.report.fallback", { fallback: rep.fallback })}`}
              {rep.renumbered && ` · ${t("import.report.renumbered")}`}
              {rep.chapter_regex && ` · ${t("import.report.regex", { regex: rep.chapter_regex })}`}
            </p>
          )}
          {rep.fallback && (
            <HelpNote tone="warning" className="mt-2.5">
              {t("import.report.fallback_note", { fallback: rep.fallback })}
            </HelpNote>
          )}
          {rep.warnings.map((w) => (
            <p key={w} className="mt-1 text-xs text-warn">
              {w}
            </p>
          ))}
          {rep.holes.length > 0 && (
            <p className="mt-2.5 text-sm text-danger">
              {t("import.report.holes", { holes: rep.holes.join(", ") })}
            </p>
          )}
          {rep.duplicates.length > 0 && (
            <p className="mt-1 text-sm text-danger">
              {t("import.report.duplicates", { duplicates: rep.duplicates.join(", ") })}
            </p>
          )}
          {rep.empty.length > 0 && (
            <p className="mt-1 text-sm text-warn">
              {t("import.report.empty", { chapters: rep.empty.join(", ") })}
            </p>
          )}
        </Panel>
      )}
    </section>
  );
}
