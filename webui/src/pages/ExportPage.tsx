import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, type Job, type WorkDetail } from "../api";
import { useAuth } from "../auth";
import { HelpField, HelpNote, HelpTip, useT } from "../help";
import { useWorkEvents } from "./DashboardPage";

const BTN_PRIMARY = "rounded bg-slate-900 dark:bg-slate-100 px-3 py-1.5 text-sm text-white dark:text-slate-900 hover:bg-slate-700 dark:hover:bg-white";
const INPUT = "mt-1 block w-full rounded border border-slate-300 dark:border-slate-700 px-2 py-1.5 text-sm";

export function ExportPage() {
  const { workId = "" } = useParams();
  const { hasRole } = useAuth();
  const canEdit = hasRole("editor");
  const queryClient = useQueryClient();
  const t = useT();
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
      setMessage("Export lancé : le livre et le fichier bilingue sont en préparation.");
      void queryClient.invalidateQueries({ queryKey: ["work", workId] });
    },
    onError: (err) => setMessage(err instanceof Error ? err.message : "erreur"),
  });

  const exportJobs = (work.data?.jobs ?? []).filter((j) => j.stage === "export");
  const lastExport = exportJobs[exportJobs.length - 1];

  return (
    <section>
      <div className="mb-4 flex items-center gap-3">
        <h1 className="text-2xl font-semibold">{t("stage.export")}</h1>
        <Link className="ml-auto text-sm text-blue-700 hover:underline dark:text-blue-400" to={`/works/${workId}`}>
          ← Fiche œuvre
        </Link>
      </div>

      {message && (
        <HelpNote tone="warning" className="mb-4">
          {message}
        </HelpNote>
      )}

      <HelpNote topic="stage.export" className="mb-4">
        <p>
          L'export reconstruit le livre final à partir des traductions validées. Cette opération
          est sans risque : elle ne modifie rien au projet et peut être relancée autant de fois
          que nécessaire.
        </p>
      </HelpNote>

      <div className="rounded bg-white p-4 shadow dark:bg-slate-900">
        <div className="mb-3 flex flex-wrap items-center gap-3">
          <p className="text-sm text-slate-600 dark:text-slate-300">
            Produit le livre EPUB (lisible sur une liseuse) et le fichier bilingue JSONL (chaque
            paragraphe original à côté de sa traduction).
          </p>
          {canEdit && (
            <button
              className={`${BTN_PRIMARY} ml-auto`}
              disabled={exportJob.isPending}
              onClick={() => exportJob.mutate()}
            >
              {exportJob.isPending ? "Lancement…" : "Lancer l'export"}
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
              Ajouter le glossaire en annexe
              <HelpTip topic="export.glossary" />
            </label>
            <HelpField
              topic="export.outputDir"
              label="Répertoire de sortie"
              hint="Dossier de destination dans l'espace de stockage de l'application. Laissez vide pour le dossier par défaut (« export »)."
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
              Tâche #{lastExport.id} · {lastExport.status}
              {lastExport.finished_at &&
                ` · ${new Date(lastExport.finished_at).toLocaleString("fr-FR")}`}
            </div>
            {lastExport.result && (
              <div className="flex flex-wrap gap-3">
                <a
                  className="text-blue-700 hover:underline dark:text-blue-400"
                  href={`/api/artifacts/${String(lastExport.result.epub_artifact ?? "")}`}
                >
                  {t("btn.export")} l'EPUB
                  <HelpTip topic="export.epub" />
                </a>
                <a
                  className="text-blue-700 hover:underline dark:text-blue-400"
                  href={`/api/artifacts/${String(lastExport.result.jsonl_artifact ?? "")}`}
                >
                  {t("btn.export")} le JSONL
                  <HelpTip topic="export.jsonl" />
                </a>
                <span className="text-xs text-slate-500 dark:text-slate-400">
                  {String(lastExport.result.chapter_count ?? "?")} chapitres ·{" "}
                  {String(lastExport.result.segment_count ?? "?")} paragraphes
                </span>
              </div>
            )}
            {lastExport.error && (
              <p className="text-xs text-red-700 dark:text-red-400">{lastExport.error}</p>
            )}
          </div>
        )}

        {!lastExport && (
          <p className="text-slate-500 dark:text-slate-400">Aucun export pour l'instant.</p>
        )}
      </div>
    </section>
  );
}
