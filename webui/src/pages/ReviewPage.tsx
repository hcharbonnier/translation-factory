import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, type ChapterInfo, type SegmentInfo } from "../api";
import { useAuth } from "../auth";
import { ErrorNote, HelpNote, HelpTip, Term, useT } from "../help";

const BTN = "rounded border border-slate-300 px-2 py-1 text-xs hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800";
const INPUT = "mt-1 block w-full rounded border border-slate-300 px-2 py-1.5 text-sm dark:border-slate-700";

function SegmentRow({
  workId,
  chapterIndex,
  segment,
  canEdit,
}: {
  workId: string;
  chapterIndex: number;
  segment: SegmentInfo;
  canEdit: boolean;
}) {
  const queryClient = useQueryClient();
  const t = useT();
  const [editing, setEditing] = useState(false);
  const [texte, setTexte] = useState(segment.translation?.texte ?? "");
  const [reason, setReason] = useState("");
  const [error, setError] = useState<string | null>(null);

  const invalidate = () =>
    queryClient.invalidateQueries({
      queryKey: ["segments", workId, chapterIndex],
    });

  const edit = useMutation({
    mutationFn: () =>
      api<SegmentInfo>(`/segments/${segment.id}`, {
        method: "PATCH",
        body: JSON.stringify({ texte, reason: reason || null }),
      }),
    onSuccess: () => {
      setEditing(false);
      setError(null);
      invalidate();
    },
    onError: (err) => setError(err instanceof Error ? err.message : "erreur"),
  });

  const mark = useMutation({
    mutationFn: (status: "accepted" | "flagged") =>
      api<SegmentInfo>(`/segments/${segment.id}`, {
        method: "PATCH",
        body: JSON.stringify({ status }),
      }),
    onSuccess: () => {
      setError(null);
      invalidate();
    },
    onError: (err) => setError(err instanceof Error ? err.message : "erreur"),
  });

  const retranslate = useMutation({
    mutationFn: () =>
      api<SegmentInfo>(`/segments/${segment.id}/retranslate`, { method: "POST" }),
    onSuccess: () => {
      setError(null);
      invalidate();
    },
    onError: (err) => setError(err instanceof Error ? err.message : "erreur"),
  });

  const tr = segment.translation;

  return (
    <tr className="border-b border-slate-100 align-top dark:border-slate-800">
      <td className="p-2 text-xs text-slate-400 dark:text-slate-500">{segment.index + 1}</td>
      <td className="p-2">
        {segment.source_text}
        {segment.source_text && (
          <div className="mt-1 text-xs text-slate-400 dark:text-slate-500">
            {segment.char_count} caractères
          </div>
        )}
      </td>
      <td className="p-2">
        {editing ? (
          <div className="space-y-2">
            <textarea
              className={INPUT}
              rows={3}
              value={texte}
              onChange={(e) => setTexte(e.target.value)}
            />
            <input
              className={INPUT}
              placeholder="raison (journal d'audit)"
              value={reason}
              onChange={(e) => setReason(e.target.value)}
            />
            <p className="text-xs text-slate-500 dark:text-slate-400">
              Votre version est conservée comme une nouvelle tentative ; les versions précédentes
              restent consultables.
            </p>
            <div className="flex gap-2">
              <button className={BTN} onClick={() => edit.mutate()}>
                Enregistrer (version {segment.history.length + 1})
                <HelpTip topic="review.edit" />
              </button>
              <button className={BTN} onClick={() => setEditing(false)}>
                Annuler
              </button>
            </div>
          </div>
        ) : (
          <div>
            <div>{tr?.texte ?? <span className="text-slate-400 dark:text-slate-500">non traduit</span>}</div>
            {tr && (
              <div className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                version {tr.attempt} · {tr.model ?? "—"} ·{" "}
                <span className={tr.status === "flagged" ? "text-amber-700 dark:text-amber-400" : "text-emerald-700 dark:text-emerald-400"}>
                  {tr.status === "flagged" ? "signalé" : tr.status === "accepted" ? "retenu" : tr.status}
                </span>
              </div>
            )}
          </div>
        )}
      </td>
      <td className="p-2 text-xs">
        {segment.qa.map((q, i) => (
          <div key={i} className="text-slate-600 dark:text-slate-300">
            {q.kind}
            {q.score !== null && ` · note ${q.score.toFixed(2)}`}
            {q.verdict && ` · ${q.verdict}`}
            {q.judge_model && ` · ${q.judge_model}`}
          </div>
        ))}
        {segment.qa.length === 0 && <span className="text-slate-400 dark:text-slate-500">—</span>}
      </td>
      <td className="p-2">
        {error && (
          <div className="mb-1">
            <ErrorNote>{error}</ErrorNote>
          </div>
        )}
        {canEdit && !editing && (
          <div className="flex flex-wrap gap-1">
            <button className={BTN} onClick={() => setEditing(true)}>
              {t("btn.edit")}
              <HelpTip topic="review.edit" />
            </button>
            <button className={BTN} onClick={() => retranslate.mutate()}>
              {t("btn.retranslate")}
              <HelpTip topic="review.retranslate" />
            </button>
            <button className={BTN} onClick={() => mark.mutate("accepted")}>
              {t("btn.accept")}
              <HelpTip topic="review.accept" />
            </button>
            <button className={BTN} onClick={() => mark.mutate("flagged")}>
              {t("btn.flag")}
              <HelpTip topic="review.flag" />
            </button>
          </div>
        )}
      </td>
    </tr>
  );
}

export function ReviewPage() {
  const { workId = "" } = useParams();
  const { hasRole } = useAuth();
  const canEdit = hasRole("editor");
  const t = useT();
  const [chapterIndex, setChapterIndex] = useState(1);

  const chapters = useQuery({
    queryKey: ["chapters", workId],
    queryFn: () => api<ChapterInfo[]>(`/works/${workId}/chapters`),
  });
  const segments = useQuery({
    queryKey: ["segments", workId, chapterIndex],
    queryFn: () => api<SegmentInfo[]>(`/works/${workId}/chapters/${chapterIndex}/segments`),
  });

  return (
    <section>
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <h1 className="text-2xl font-semibold">Relecture</h1>
        <label className="text-sm">
          Chapitre :
          <HelpTip topic="term.chapter" />
          <select
            className="ml-2 rounded border border-slate-300 px-2 py-1 dark:border-slate-700"
            value={chapterIndex}
            onChange={(e) => setChapterIndex(Number(e.target.value))}
          >
            {chapters.data?.map((c) => (
              <option key={c.index} value={c.index}>
                {c.index} · {c.status} · {c.segment_count} paragraphes
              </option>
            ))}
          </select>
        </label>
        <Link className="ml-auto text-sm text-blue-700 hover:underline dark:text-blue-400" to={`/works/${workId}`}>
          ← Fiche œuvre
        </Link>
      </div>

      <HelpNote topic="review" className="mb-4">
        <p>
          Chaque paragraphe du texte original est affiché à côté de sa traduction, avec les
          contrôles automatiques. Corrigez à la main ce qui doit l'être : votre version est
          conservée à côté des précédentes, et l'ancienne n'est jamais perdue.
        </p>
      </HelpNote>

      <div className="rounded bg-white p-4 shadow dark:bg-slate-900">
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-slate-200 text-left text-slate-500 dark:border-slate-800 dark:text-slate-400">
                <th className="p-2">#</th>
                <th className="p-2">
                  {t("col.source")}
                  <HelpTip topic="review.source" />
                </th>
                <th className="p-2">
                  {t("col.translation")}
                  <HelpTip topic="review.translation" />
                </th>
                <th className="p-2">
                  <Term topic="term.qa">{t("col.qa")}</Term>
                  <HelpTip topic="review.qa" />
                </th>
                <th className="p-2">
                  {t("col.action")}
                  <HelpTip topic="review" />
                </th>
              </tr>
            </thead>
            <tbody>
              {segments.data?.map((s) => (
                <SegmentRow
                  key={s.id}
                  workId={workId}
                  chapterIndex={chapterIndex}
                  segment={s}
                  canEdit={canEdit}
                />
              ))}
              {segments.data?.length === 0 && (
                <tr>
                  <td colSpan={5} className="p-6 text-center text-slate-500 dark:text-slate-400">
                    Aucun paragraphe dans ce chapitre.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </section>
  );
}
