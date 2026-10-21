import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, type Job, type WorkDetail } from "../api";
import { useAuth } from "../auth";
import { HelpField, HelpNote, HelpTip } from "../help";
import { useI18n } from "../i18n";
import { useWorkEvents } from "./DashboardPage";

const BTN_PRIMARY = "rounded bg-slate-900 dark:bg-slate-100 px-3 py-1.5 text-sm text-white dark:text-slate-900 hover:bg-slate-700 dark:hover:bg-white";
const INPUT = "mt-1 block w-full rounded border border-slate-300 dark:border-slate-700 px-2 py-1.5 text-sm";

export function ExportPage() {
  const { workId = "" } = useParams();
  const { hasRole } = useAuth();
  const canEdit = hasRole("editor");
  const queryClient = useQueryClient();
  const { t, label } = useI18n();
  const [message, setMessage] = useState<string | null>(null);
  const [glossary, setGlossary] = useState(true);
  const [outputDir, setOutputDir] = useState("");
  useWorkEvents(workId);

  const work = useQuery({
    queryKey: ["work", workId],
    queryFn: () => api<WorkDetail>(`/works/${workId}`),
  });

  const exportJob = useMutation({
    mutationFn: () =>
      api<Job>(`/works/${workId}/export`, {
        method: "POST",
        body: JSON.stringify({
          glossary,
          output_dir: outputDir.trim() || null,
        }),
      }),
    onSuccess: () => {
      setMessage(t("export.started"));
      void queryClient.invalidateQueries({ queryKey: ["work", workId] });
    },
    onError: (err) => setMessage(err instanceof Error ? err.message : t("export.error")),
  });

  const exportJobs = (work.data?.jobs ?? []).filter((j) => j.stage === "export");
  const lastExport = exportJobs[exportJobs.length - 1];

  return (
    <section>
      <div className="mb-4 flex items-center gap-3">
        <h1 className="text-2xl font-semibold">{label("stage.export")}</h1>
        <Link className="ml-auto text-sm text-blue-700 hover:underline dark:text-blue-400" to={`/works/${workId}`}>
          {t("export.back_to_work")}
        </Link>
      </div>

      {message && (
        <HelpNote tone="warning" className="mb-4">
          {message}
        </HelpNote>
      )}

      <HelpNote topic="stage.export" className="mb-4">
        <p>{t("export.intro")}</p>
      </HelpNote>

      <div className="rounded bg-white p-4 shadow dark:bg-slate-900">
        <div className="mb-3 flex flex-wrap items-center gap-3">
          <p className="text-sm text-slate-600 dark:text-slate-300">{t("export.description")}</p>
          {canEdit && (
            <button
              className={`${BTN_PRIMARY} ml-auto`}
              disabled={exportJob.isPending}
              onClick={() => exportJob.mutate()}
            >
              {exportJob.isPending ? t("export.btn.starting") : t("export.btn.start")}
              <HelpTip topic="stage.export" />
            </button>
          )}
        </div>
        {canEdit && (
          <div className="mb-3 flex flex-wrap items-end gap-4 text-sm">
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={glossary}
                onChange={(e) => setGlossary(e.target.checked)}
              />
              {t("export.glossary.label")}
              <HelpTip topic="export.glossary" />
            </label>
            <HelpField
              topic="export.outputDir"
              label={t("export.output_dir.label")}
              hint={t("export.output_dir.hint")}
            >
              <input
                className={`${INPUT} ml-2 w-40`}
                value={outputDir}
                onChange={(e) => setOutputDir(e.target.value)}
                placeholder="export"
              />
            </HelpField>
          </div>
        )}

        {lastExport && (
          <div className="rounded border border-slate-200 p-3 text-sm dark:border-slate-800">
            <div className="mb-2">
              {t("export.job_ref", { id: lastExport.id, status: lastExport.status })}
              {lastExport.finished_at &&
                ` · ${new Date(lastExport.finished_at).toLocaleString("fr-FR")}`}
            </div>
            {lastExport.result && (
              <div className="flex flex-wrap gap-3">
                <a
                  className="text-blue-700 hover:underline dark:text-blue-400"
                  href={`/api/artifacts/${String(lastExport.result.epub_artifact ?? "")}`}
                >
                  {t("export.btn.download_epub")}
                  <HelpTip topic="export.epub" />
                </a>
                <a
                  className="text-blue-700 hover:underline dark:text-blue-400"
                  href={`/api/artifacts/${String(lastExport.result.jsonl_artifact ?? "")}`}
                >
                  {t("export.btn.download_jsonl")}
                  <HelpTip topic="export.jsonl" />
                </a>
                <span className="text-xs text-slate-500 dark:text-slate-400">
                  {t("export.result_counts", {
                    chapters: String(lastExport.result.chapter_count ?? "?"),
                    segments: String(lastExport.result.segment_count ?? "?"),
                  })}
                </span>
              </div>
            )}
            {lastExport.error && (
              <p className="text-xs text-red-700 dark:text-red-400">{lastExport.error}</p>
            )}
          </div>
        )}

        {!lastExport && (
          <p className="text-slate-500 dark:text-slate-400">{t("export.empty")}</p>
        )}
      </div>
    </section>
  );
}
