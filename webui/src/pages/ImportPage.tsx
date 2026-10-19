import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { apiUpload, type IngestResult } from "../api";

const INPUT = "mt-1 block w-full rounded border border-slate-300 px-2 py-1.5 text-sm";
const BTN_PRIMARY =
  "rounded bg-slate-900 px-3 py-1.5 text-sm text-white hover:bg-slate-700 disabled:opacity-40";

const LANGS = [
  { value: "", label: "auto (détection)" },
  { value: "zh-s", label: "chinois simplifié (zh-s)" },
  { value: "zh-t", label: "chinois traditionnel (zh-t)" },
  { value: "ja", label: "japonais (ja)" },
  { value: "ko", label: "coréen (ko)" },
  { value: "en", label: "anglais (en)" },
  { value: "fr", label: "français (fr)" },
];

/** Écran Import (W6.1) : dépôt de fichier, langues, rapport d'ingestion. */
export function ImportPage() {
  const [file, setFile] = useState<File | null>(null);
  const [sourceLang, setSourceLang] = useState("");
  const [targetLang, setTargetLang] = useState("fr");
  const [workId, setWorkId] = useState("");
  const [result, setResult] = useState<IngestResult | null>(null);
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
      return apiUpload<IngestResult>("/works/ingest", form);
    },
    onSuccess: (data) => {
      setResult(data);
      setError(null);
    },
    onError: (err: unknown) => {
      setResult(null);
      setError(err instanceof Error ? err.message : "erreur");
    },
  });

  const rep = result?.report;

  return (
    <section className="max-w-3xl">
      <h1 className="mb-1 text-2xl font-semibold">Importer une œuvre</h1>
      <p className="mb-4 text-sm text-slate-500">
        Fichier source TXT ou EPUB (max 64 Mo) — ingestion déterministe, rapport affiché
        immédiatement. Un trou de numérotation interdit l'import (œuvre incohérente).
      </p>

      <div className="rounded bg-white p-4 shadow">
        <label className="block text-sm">
          Fichier source (TXT ou EPUB)
          <input
            type="file"
            accept=".txt,.epub"
            className={INPUT}
            onChange={(e) => setFile(e.target.files?.[0] ?? null)}
          />
        </label>
        <div className="mt-3 grid grid-cols-2 gap-3">
          <label className="block text-sm">
            Langue source
            <select className={INPUT} value={sourceLang} onChange={(e) => setSourceLang(e.target.value)}>
              {LANGS.map((l) => (
                <option key={l.value} value={l.value}>
                  {l.label}
                </option>
              ))}
            </select>
          </label>
          <label className="block text-sm">
            Langue cible
            <select className={INPUT} value={targetLang} onChange={(e) => setTargetLang(e.target.value)}>
              {LANGS.map((l) => (
                <option key={l.value} value={l.value}>
                  {l.label}
                </option>
              ))}
            </select>
          </label>
        </div>
        <label className="mt-3 block text-sm">
          Identifiant d'œuvre (optionnel, ex. w001)
          <input
            className={INPUT}
            value={workId}
            onChange={(e) => setWorkId(e.target.value)}
            placeholder="auto si vide"
          />
        </label>
        {error && (
          <p className="mt-3 rounded bg-red-50 px-3 py-2 text-sm text-red-700">{error}</p>
        )}
        <button
          className={`${BTN_PRIMARY} mt-4`}
          disabled={!file || ingest.isPending}
          onClick={() => ingest.mutate()}
        >
          {ingest.isPending ? "Import en cours…" : "Importer"}
        </button>
      </div>

      {rep && (
        <div className="mt-4 rounded bg-white p-4 shadow">
          <h2 className="mb-2 font-semibold">
            Rapport d'ingestion {rep.fatal && <span className="text-red-700">— fatal</span>}
          </h2>
          <p className="mb-2 text-sm text-slate-600 whitespace-pre-wrap">{rep.summary}</p>
          <div className="grid grid-cols-2 gap-2 text-sm sm:grid-cols-4">
            <div className="rounded bg-slate-50 p-2">chapitres : {rep.chapter_count}</div>
            <div className="rounded bg-slate-50 p-2">segments : {rep.segment_count}</div>
            <div className="rounded bg-slate-50 p-2">caractères : {rep.total_chars}</div>
            <div className="rounded bg-slate-50 p-2">tronqués : {rep.truncated.length}</div>
          </div>
          {rep.holes.length > 0 && (
            <p className="mt-2 text-sm text-red-700">Trous de numérotation : {rep.holes.join(", ")}</p>
          )}
          {rep.duplicates.length > 0 && (
            <p className="mt-1 text-sm text-red-700">Doublons : {rep.duplicates.join(", ")}</p>
          )}
          {rep.empty.length > 0 && (
            <p className="mt-1 text-sm text-amber-700">Chapitres vides : {rep.empty.join(", ")}</p>
          )}
          <Link
            className="mt-3 inline-block rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100"
            to={`/works/${result.work_id}`}
          >
            Voir la fiche œuvre ({result.title})
          </Link>
        </div>
      )}
    </section>
  );
}
