/** Export : déclenchement EPUB + JSONL, téléchargement des artefacts. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useParams } from "react-router-dom";
import { api, workQueryKey, type Job, type WorkDetail } from "../api";
import { useAuth } from "../auth";
import { WorkLayout } from "../components/WorkLayout";
import { HelpField, HelpNote, HelpTip } from "../help";
import { useI18n } from "../i18n";
import { Button, Checkbox, Chip, EmptyState, Panel, TextInput, cn } from "../ui";

/** Etats d'un job encore en cours (polling de repli si l'evenement SSE est manque). */
const EXPORT_ACTIVE = new Set(["pending", "running", "paused", "stopping"]);

function DownloadLink({ children, topic, href }: { children: string; topic: string; href: string }) {
  return (
    <a
      className="inline-flex items-center gap-1 rounded-control border border-line-strong bg-surface px-3 py-1.5 text-sm font-medium text-ink hover:bg-surface-3"
      href={href}
    >
      {children}
      <HelpTip topic={topic} />
    </a>
  );
}

export function ExportPage() {
  const { workId = "" } = useParams();
  const { hasRole } = useAuth();
  const canEdit = hasRole("editor");
  const queryClient = useQueryClient();
  const { t, locale } = useI18n();
  const [message, setMessage] = useState<string | null>(null);
  const [glossary, setGlossary] = useState(true);
  const [notes, setNotes] = useState(false);
  const [outputDir, setOutputDir] = useState("");

  const work = useQuery({
    queryKey: workQueryKey(workId),
    queryFn: () => api<WorkDetail>(`/works/${workId}`),
    // Repli au polling tant que le dernier job d'export n'est pas terminal :
    // les liens de telechargement ne dependent pas du seul evenement SSE.
    refetchInterval: (query) => {
      const exportJobs = (query.state.data?.jobs ?? []).filter((j) => j.stage === "export");
      const latest = exportJobs[exportJobs.length - 1];
      return latest && EXPORT_ACTIVE.has(latest.status) ? 4000 : false;
    },
  });

  const exportJob = useMutation({
    mutationFn: () =>
      api<Job>(`/works/${workId}/export`, {
        method: "POST",
        body: JSON.stringify({
          glossary,
          notes,
          output_dir: outputDir.trim() || null,
        }),
      }),
    onSuccess: () => {
      setMessage(t("export.started"));
      void queryClient.invalidateQueries({ queryKey: workQueryKey(workId) });
    },
    onError: (err) => setMessage(err instanceof Error ? err.message : t("export.error")),
  });

  const exportJobs = (work.data?.jobs ?? []).filter((j) => j.stage === "export");
  const lastExport = exportJobs[exportJobs.length - 1];
  // Un lien de telechargement n'est rendu que pour un identifiant non vide :
  // un export sans artefact (echec, sortie vide) affiche une note explicite.
  const exportResult = lastExport?.result ?? null;
  const epubArtifact =
    exportResult && typeof exportResult.epub_artifact === "string"
      ? exportResult.epub_artifact
      : "";
  const jsonlArtifact =
    exportResult && typeof exportResult.jsonl_artifact === "string"
      ? exportResult.jsonl_artifact
      : "";
  const hasArtifacts = epubArtifact !== "" || jsonlArtifact !== "";
  const exportTerminal =
    lastExport?.status === "done" || lastExport?.status === "failed";

  return (
    <WorkLayout>
      {message && (
        <HelpNote tone="warning" className="mb-4">
          {message}
        </HelpNote>
      )}

      <HelpNote topic="stage.export" className="mb-5">
        <p>{t("export.intro")}</p>
      </HelpNote>

      <Panel
        title={t("export.description")}
        actions={
          canEdit && (
            <Button
              variant="primary"
              busy={exportJob.isPending}
              onClick={() => exportJob.mutate()}
            >
              {exportJob.isPending ? t("export.btn.starting") : t("export.btn.start")}
              <HelpTip topic="stage.export" />
            </Button>
          )
        }
      >
        {canEdit && (
          <div className="mb-4 flex flex-wrap items-end gap-5">
            <Checkbox
              checked={glossary}
              onChange={(e) => setGlossary(e.target.checked)}
              label={
                <span>
                  {t("export.glossary.label")}
                  <HelpTip topic="export.glossary" />
                </span>
              }
            />
            <Checkbox
              checked={notes}
              onChange={(e) => setNotes(e.target.checked)}
              label={
                <span>
                  {t("export.notes.label")}
                  <HelpTip topic="export.notes" />
                </span>
              }
            />
            <HelpField
              topic="export.outputDir"
              label={t("export.output_dir.label")}
              hint={t("export.output_dir.hint")}
              className="w-56"
            >
              <TextInput
                className="mt-1"
                value={outputDir}
                onChange={(e) => setOutputDir(e.target.value)}
                placeholder="export"
              />
            </HelpField>
          </div>
        )}

        {lastExport ? (
          <div className="rounded-card border border-line bg-surface-2 px-4 py-3.5">
            <div className="flex flex-wrap items-center gap-2.5 text-sm text-ink">
              <Chip tone={lastExport.status === "done" ? "ok" : lastExport.status === "failed" ? "danger" : "run"}>
                {t("export.job_ref", { id: lastExport.id, status: lastExport.status })}
              </Chip>
              {lastExport.finished_at && (
                <span className="text-xs text-ink-mute">
                  {new Date(lastExport.finished_at).toLocaleString(locale)}
                </span>
              )}
            </div>
            {lastExport.result && (
              <div className="mt-3 flex flex-wrap items-center gap-3">
                {epubArtifact !== "" && (
                  <DownloadLink topic="export.epub" href={`/api/artifacts/${epubArtifact}`}>
                    {t("export.btn.download_epub")}
                  </DownloadLink>
                )}
                {jsonlArtifact !== "" && (
                  <DownloadLink topic="export.jsonl" href={`/api/artifacts/${jsonlArtifact}`}>
                    {t("export.btn.download_jsonl")}
                  </DownloadLink>
                )}
                <span className="text-xs text-ink-mute">
                  {t("export.result_counts", {
                    chapters: String(lastExport.result.chapter_count ?? "?"),
                    segments: String(lastExport.result.segment_count ?? "?"),
                  })}
                </span>
              </div>
            )}
            {!hasArtifacts && exportTerminal && (
              <p className="mt-2 text-xs text-ink-mute">{t("export.no_artifacts")}</p>
            )}
            {lastExport.error && <p className="mt-2 text-xs text-danger">{lastExport.error}</p>}
          </div>
        ) : (
          <EmptyState className={cn("mt-1")}>{t("export.empty")}</EmptyState>
        )}
      </Panel>
    </WorkLayout>
  );
}
