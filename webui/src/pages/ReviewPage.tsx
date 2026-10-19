import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, type ChapterInfo, type SegmentInfo } from "../api";
import { useAuth } from "../auth";

const BTN = "rounded border border-slate-300 dark:border-slate-700 px-2 py-1 text-xs hover:bg-slate-100 dark:hover:bg-slate-800";
const INPUT = "mt-1 block w-full rounded border border-slate-300 dark:border-slate-700 px-2 py-1.5 text-sm";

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
  const [editing, setEditing] = useState(false);
  const [texte, setTexte] = useState(segment.translation?.texte ?? "");
  const [reason, setReason] = useState("");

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
      invalidate();
    },
  });

  const mark = useMutation({
    mutationFn: (status: "accepted" | "flagged") =>
      api<SegmentInfo>(`/segments/${segment.id}`, {
        method: "PATCH",
        body: JSON.stringify({ status }),
      }),
    onSuccess: invalidate,
  });

  const retranslate = useMutation({
    mutationFn: () =>
      api<SegmentInfo>(`/segments/${segment.id}/retranslate`, { method: "POST" }),
    onSuccess: invalidate,
  });

  const tr = segment.translation;

  return (
    <tr className="border-b border-slate-100 dark:border-slate-800 align-top">
      <td className="p-2 text-xs text-slate-400 dark:text-slate-500">{segment.index + 1}</td>
      <td className="p-2">{segment.source_text}</td>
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
              placeholder="raison (audit)"
              value={reason}
              onChange={(e) => setReason(e.target.value)}
            />
            <div className="flex gap-2">
              <button className={BTN} onClick={() => edit.mutate()}>
                Enregistrer (attempt {segment.history.length + 1})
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
                attempt {tr.attempt} · {tr.model ?? "—"} ·{" "}
                <span className={tr.status === "flagged" ? "text-amber-700 dark:text-amber-400" : "text-emerald-700 dark:text-emerald-400"}>
                  {tr.status}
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
            {q.score !== null && ` · score ${q.score.toFixed(2)}`}
            {q.verdict && ` · ${q.verdict}`}
            {q.judge_model && ` · ${q.judge_model}`}
          </div>
        ))}
        {segment.qa.length === 0 && <span className="text-slate-400 dark:text-slate-500">—</span>}
      </td>
      <td className="p-2">
        {canEdit && !editing && (
          <div className="flex flex-wrap gap-1">
            <button className={BTN} onClick={() => setEditing(true)}>
              Éditer
            </button>
            <button className={BTN} onClick={() => retranslate.mutate()}>
              Re-traduire
            </button>
            <button className={BTN} onClick={() => mark.mutate("accepted")}>
              Accepter
            </button>
            <button className={BTN} onClick={() => mark.mutate("flagged")}>
              Flaguer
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
      <div className="mb-4 flex items-center gap-3">
        <h1 className="text-2xl font-semibold">Relecture</h1>
        <label className="text-sm">
          Chapitre :{" "}
          <select
            className="rounded border border-slate-300 dark:border-slate-700 px-2 py-1"
            value={chapterIndex}
            onChange={(e) => setChapterIndex(Number(e.target.value))}
          >
            {chapters.data?.map((c) => (
              <option key={c.index} value={c.index}>
                {c.index} · {c.status} · {c.segment_count} segments
              </option>
            ))}
          </select>
        </label>
        <Link className="ml-auto text-sm text-blue-700 dark:text-blue-400 hover:underline" to={`/works/${workId}`}>
          ← Fiche œuvre
        </Link>
      </div>

      <div className="rounded bg-white dark:bg-slate-900 p-4 shadow">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-slate-200 dark:border-slate-800 text-left text-slate-500 dark:text-slate-400">
              <th className="p-2">#</th>
              <th className="p-2">Source</th>
              <th className="p-2">Traduction</th>
              <th className="p-2">QA</th>
              <th className="p-2">Actions</th>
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
                  Aucun segment dans ce chapitre.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </section>
  );
}
