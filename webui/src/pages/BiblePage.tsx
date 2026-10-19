import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import {
  api,
  type BibleData,
  type BibleEntity,
  type BibleEntityDetail,
  type Impact,
  type Synonyms,
} from "../api";
import { useAuth } from "../auth";
import {
  AddressMatrixPanel,
  AliasPanel,
  FactPanel,
  RelationsPanel,
  StylePanel,
} from "./BibleFamilies";

const TYPES = ["character", "place", "faction", "item", "technique", "title"];

const INPUT = "mt-1 block w-full rounded border border-slate-300 dark:border-slate-700 px-2 py-1.5 text-sm";
const BTN = "rounded border border-slate-300 dark:border-slate-700 px-3 py-1.5 text-sm hover:bg-slate-100 dark:hover:bg-slate-800";
const BTN_PRIMARY = "rounded bg-slate-900 dark:bg-slate-100 px-3 py-1.5 text-sm text-white dark:text-slate-900 hover:bg-slate-700 dark:hover:bg-white";

interface DecisionForm {
  target_form: string;
  strategie: string;
  justification: string;
  valid_from_chapter: string;
  valid_to_chapter: string;
  invalidate: boolean;
  reason: string;
}

function EntityEditor({
  workId,
  entity,
  detail,
  canEdit,
}: {
  workId: string;
  entity: BibleEntity;
  detail: BibleEntityDetail | undefined;
  canEdit: boolean;
}) {
  const queryClient = useQueryClient();
  const [form, setForm] = useState<DecisionForm>({
    target_form: entity.current_decision?.target_form ?? "",
    strategie: entity.current_decision?.strategie ?? "",
    justification: entity.current_decision?.justification ?? "",
    valid_from_chapter: String(entity.current_decision?.valid_from_chapter ?? ""),
    valid_to_chapter: String(entity.current_decision?.valid_to_chapter ?? ""),
    invalidate: true,
    reason: "",
  });
  const [impact, setImpact] = useState<Impact | null>(null);
  const [synonyms, setSynonyms] = useState<Synonyms | null>(null);
  const [context, setContext] = useState("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setForm((f) => ({
      ...f,
      target_form: entity.current_decision?.target_form ?? "",
      strategie: entity.current_decision?.strategie ?? "",
      justification: entity.current_decision?.justification ?? "",
      valid_from_chapter: String(entity.current_decision?.valid_from_chapter ?? ""),
      valid_to_chapter: String(entity.current_decision?.valid_to_chapter ?? ""),
    }));
    setImpact(null);
    setSynonyms(null);
  }, [entity.id, entity.current_decision?.version]);

  const expectedVersion = entity.current_decision?.version ?? 0;

  const payload = () => ({
    expected_version: expectedVersion,
    target_form: form.target_form,
    strategie: form.strategie || null,
    justification: form.justification || null,
    valid_from_chapter: form.valid_from_chapter ? Number(form.valid_from_chapter) : null,
    valid_to_chapter: form.valid_to_chapter ? Number(form.valid_to_chapter) : null,
    reason: form.reason || null,
    invalidate: form.invalidate,
  });

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ["bible", workId] });
    void queryClient.invalidateQueries({ queryKey: ["bible-entity", workId, entity.id] });
  };

  const onError = (err: unknown) => setError(err instanceof Error ? err.message : "erreur");

  const preview = useMutation({
    mutationFn: () =>
      api<Impact>(`/works/${workId}/bible/entities/${entity.id}/impact`, {
        method: "POST",
        body: JSON.stringify(payload()),
      }),
    onSuccess: (data) => {
      setImpact(data);
      setError(null);
    },
    onError,
  });

  const save = useMutation({
    mutationFn: () =>
      api<{ decision: { version: number }; impact: Impact | null }>(
        `/works/${workId}/bible/entities/${entity.id}`,
        { method: "PATCH", body: JSON.stringify(payload()) },
      ),
    onSuccess: (data) => {
      setImpact(data.impact);
      setError(null);
      invalidate();
    },
    onError,
  });

  const suggest = useMutation({
    mutationFn: () =>
      api<Synonyms>(`/works/${workId}/bible/entities/${entity.id}/synonyms`, {
        method: "POST",
        body: JSON.stringify({ context }),
      }),
    onSuccess: (data) => {
      setSynonyms(data);
      setError(null);
    },
    onError,
  });

  return (
    <div className="rounded bg-white dark:bg-slate-900 p-4 shadow">
      <h2 className="mb-1 text-lg font-semibold">
        {entity.canonical_form}{" "}
        <span className="text-sm font-normal text-slate-500 dark:text-slate-400">
          ({entity.type} · v{expectedVersion} · {entity.current_decision?.auteur ?? "sans décision"})
        </span>
      </h2>
      <p className="mb-3 text-xs text-slate-500 dark:text-slate-400">
        {entity.id} · alias : {entity.aliases.map((a) => a.alias_form).join(", ") || "—"}
        {detail?.facts?.length ? ` · faits : ${detail.facts.length}` : ""}
      </p>
      {error && <p className="mb-3 rounded bg-red-50 dark:bg-red-950 px-3 py-2 text-sm text-red-700 dark:text-red-400">{error}</p>}

      <div className="grid gap-4 md:grid-cols-2">
        <div className="space-y-3">
          <label className="block text-sm">
            Forme cible
            <input
              className={INPUT}
              value={form.target_form}
              onChange={(e) => setForm({ ...form, target_form: e.target.value })}
            />
          </label>
          <label className="block text-sm">
            Stratégie
            <input
              className={INPUT}
              value={form.strategie}
              onChange={(e) => setForm({ ...form, strategie: e.target.value })}
            />
          </label>
          <label className="block text-sm">
            Justification
            <textarea
              className={INPUT}
              rows={3}
              value={form.justification}
              onChange={(e) => setForm({ ...form, justification: e.target.value })}
            />
          </label>
          <div className="flex gap-3">
            <label className="block text-sm">
              De (chapitre)
              <input
                className={INPUT}
                value={form.valid_from_chapter}
                onChange={(e) => setForm({ ...form, valid_from_chapter: e.target.value })}
              />
            </label>
            <label className="block text-sm">
              À (chapitre)
              <input
                className={INPUT}
                value={form.valid_to_chapter}
                onChange={(e) => setForm({ ...form, valid_to_chapter: e.target.value })}
              />
            </label>
          </div>
          <label className="block text-sm">
            Raison (journal d'audit)
            <input
              className={INPUT}
              value={form.reason}
              onChange={(e) => setForm({ ...form, reason: e.target.value })}
            />
          </label>
          {canEdit && (
            <div className="flex flex-wrap items-center gap-2">
              <button className={BTN} onClick={() => preview.mutate()}>
                Aperçu d'impact
              </button>
              <button className={BTN_PRIMARY} onClick={() => save.mutate()}>
                Valider {form.invalidate ? "et invalider" : "sans invalider"}
              </button>
              <label className="flex items-center gap-1 text-xs text-slate-600 dark:text-slate-300">
                <input
                  type="checkbox"
                  checked={form.invalidate}
                  onChange={(e) => setForm({ ...form, invalidate: e.target.checked })}
                />
                invalider les segments dépendants
              </label>
            </div>
          )}
          {impact && (
            <p className="rounded bg-amber-50 dark:bg-amber-950 px-3 py-2 text-sm text-amber-900 dark:text-amber-200">
              Impact : {impact.chapter_count} chapitre(s), {impact.segment_count} segment(s) passeront{" "}
              <code>stale</code>
              {impact.stale_chapters.length > 0 && ` — chapitres ${impact.stale_chapters.join(", ")}`}.
            </p>
          )}
        </div>

        <div className="space-y-3">
          <div>
            <h3 className="mb-1 text-sm font-semibold">Assistant synonymes</h3>
            <textarea
              className={INPUT}
              rows={3}
              placeholder="Extrait de contexte (facultatif)"
              value={context}
              onChange={(e) => setContext(e.target.value)}
            />
            {canEdit && (
              <button
                className={`${BTN} mt-2`}
                disabled={suggest.isPending}
                onClick={() => suggest.mutate()}
              >
                {suggest.isPending ? "Appel LLM…" : "Proposer des variantes"}
              </button>
            )}
            {synonyms && (
              <ul className="mt-2 space-y-1 text-sm">
                {synonyms.candidates.map((c) => (
                  <li key={c.form} className="flex items-start gap-2 rounded border border-slate-200 dark:border-slate-800 p-2">
                    <div>
                      <div className="font-medium">{c.form}</div>
                      <div className="text-xs text-slate-500 dark:text-slate-400">{c.justification}</div>
                    </div>
                    {canEdit && (
                      <button
                        className="ml-auto rounded border border-slate-300 dark:border-slate-700 px-2 py-0.5 text-xs"
                        onClick={() => setForm({ ...form, target_form: c.form })}
                      >
                        Utiliser
                      </button>
                    )}
                  </li>
                ))}
                {synonyms.candidates.length === 0 && (
                  <li className="text-slate-500 dark:text-slate-400">Aucune variante proposée.</li>
                )}
              </ul>
            )}
          </div>

          <div>
            <h3 className="mb-1 text-sm font-semibold">Historique des versions</h3>
            <ol className="space-y-2 text-sm">
              {(detail?.decision_history ?? []).map((v) => (
                <li key={v.version} className="rounded border border-slate-200 dark:border-slate-800 p-2">
                  <div className="flex justify-between">
                    <span className="font-medium">
                      v{v.version} · {v.target_form}
                    </span>
                    <span className="text-xs text-slate-500 dark:text-slate-400">{v.auteur}</span>
                  </div>
                  {v.justification && <div className="text-xs text-slate-500 dark:text-slate-400">{v.justification}</div>}
                </li>
              ))}
              {(detail?.decision_history ?? []).length === 0 && (
                <li className="text-slate-500 dark:text-slate-400">Aucune décision pour cette entité.</li>
              )}
            </ol>
            {(detail?.diffs ?? []).length > 0 && (
              <>
                <h3 className="mb-1 mt-3 text-sm font-semibold">Diffs</h3>
                <ul className="space-y-1 text-xs">
                  {detail?.diffs.map((d) => (
                    <li key={d.to_version} className="rounded bg-slate-50 dark:bg-slate-800 p-2">
                      v{d.from_version} → v{d.to_version} :{" "}
                      {Object.entries(d.changes)
                        .map(([field, change]) => `${field} : « ${String(change.from)} » → « ${String(change.to)} »`)
                        .join(" ; ")}
                    </li>
                  ))}
                </ul>
              </>
            )}
          </div>
        </div>
      </div>

      <div className="mt-4 grid gap-4 border-t border-slate-100 dark:border-slate-800 pt-4 md:grid-cols-2">
        <AliasPanel workId={workId} entity={entity} canEdit={canEdit} />
        <FactPanel workId={workId} entity={entity} facts={detail?.facts ?? []} canEdit={canEdit} />
      </div>
    </div>
  );
}

type BibleTab = "entites" | "matrice" | "relations" | "style";

const TABS: { key: BibleTab; label: string }[] = [
  { key: "entites", label: "Entités" },
  { key: "matrice", label: "Matrice d'appel" },
  { key: "relations", label: "Relations" },
  { key: "style", label: "Guide de style" },
];

export function BiblePage() {
  const { workId = "" } = useParams();
  const { hasRole } = useAuth();
  const canEdit = hasRole("editor");
  const [typeFilter, setTypeFilter] = useState("all");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [tab, setTab] = useState<BibleTab>("entites");

  const bible = useQuery({
    queryKey: ["bible", workId],
    queryFn: () => api<BibleData>(`/works/${workId}/bible`),
  });
  const detail = useQuery({
    queryKey: ["bible-entity", workId, selectedId],
    queryFn: () => api<BibleEntityDetail>(`/works/${workId}/bible/entities/${selectedId}`),
    enabled: selectedId !== null,
  });

  if (bible.isLoading) {
    return <p className="text-slate-500 dark:text-slate-400">Chargement…</p>;
  }
  if (bible.isError || !bible.data) {
    return <p className="text-red-700 dark:text-red-400">Bible introuvable.</p>;
  }

  const entities = bible.data.entities.filter(
    (e) => typeFilter === "all" || e.type === typeFilter,
  );
  const selected = bible.data.entities.find((e) => e.id === selectedId) ?? null;

  return (
    <section>
      <div className="mb-4 flex items-center gap-3">
        <h1 className="text-2xl font-semibold">Bible</h1>
        <span className="text-sm text-slate-500 dark:text-slate-400">
          {bible.data.work_id} · v{bible.data.version} · {bible.data.entities.length} entités
        </span>
        <Link className="ml-auto text-sm text-blue-700 dark:text-blue-400 hover:underline" to={`/works/${workId}`}>
          ← Fiche œuvre
        </Link>
      </div>

      <div className="mb-4 flex flex-wrap items-center gap-2">
        {TABS.map(({ key, label }) => (
          <button
            key={key}
            className={`rounded px-3 py-1.5 text-sm ${
              tab === key
                ? "bg-slate-900 dark:bg-slate-100 text-white dark:text-slate-900"
                : "border border-slate-300 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800"
            }`}
            onClick={() => setTab(key)}
          >
            {label}
          </button>
        ))}
      </div>

      {tab === "entites" && (
        <>
          <div className="mb-4 flex items-center gap-2">
            <label className="text-sm">
              Type :{" "}
              <select
                className="rounded border border-slate-300 dark:border-slate-700 px-2 py-1"
                value={typeFilter}
                onChange={(e) => setTypeFilter(e.target.value)}
              >
                <option value="all">tous</option>
                {TYPES.map((t) => (
                  <option key={t} value={t}>
                    {t}
                  </option>
                ))}
              </select>
            </label>
          </div>

          <div className="grid gap-4 lg:grid-cols-2">
            <div className="rounded bg-white dark:bg-slate-900 p-4 shadow">
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b border-slate-200 dark:border-slate-800 text-left text-slate-500 dark:text-slate-400">
                    <th className="p-2">Entité</th>
                    <th className="p-2">Type</th>
                    <th className="p-2">Fréq.</th>
                    <th className="p-2">1re app.</th>
                    <th className="p-2">Décision</th>
                  </tr>
                </thead>
                <tbody>
                  {entities.map((e) => (
                    <tr
                      key={e.id}
                      className={`cursor-pointer border-b border-slate-100 dark:border-slate-800 hover:bg-slate-50 dark:hover:bg-slate-800 ${
                        e.id === selectedId ? "bg-blue-50 dark:bg-blue-950" : ""
                      }`}
                      onClick={() => setSelectedId(e.id)}
                    >
                      <td className="p-2">{e.canonical_form}</td>
                      <td className="p-2">{e.type}</td>
                      <td className="p-2">{e.frequency}</td>
                      <td className="p-2">{e.first_chapter ?? "—"}</td>
                      <td className="p-2">
                        {e.current_decision
                          ? `v${e.current_decision.version} · ${e.current_decision.target_form}`
                          : "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {selected ? (
              <EntityEditor
                workId={workId}
                entity={selected}
                detail={detail.data}
                canEdit={canEdit}
              />
            ) : (
              <div className="rounded border border-dashed border-slate-300 dark:border-slate-700 p-6 text-slate-500 dark:text-slate-400">
                Sélectionnez une entité pour éditer sa décision de terminologie.
              </div>
            )}
          </div>
        </>
      )}

      {tab === "matrice" && (
        <div className="rounded bg-white dark:bg-slate-900 p-4 shadow">
          <AddressMatrixPanel
            workId={workId}
            rules={bible.data.address_rules}
            entities={bible.data.entities}
            canEdit={canEdit}
          />
        </div>
      )}
      {tab === "relations" && (
        <div className="rounded bg-white dark:bg-slate-900 p-4 shadow">
          <RelationsPanel
            workId={workId}
            relations={bible.data.relations}
            entities={bible.data.entities}
            canEdit={canEdit}
          />
        </div>
      )}
      {tab === "style" && (
        <div className="rounded bg-white dark:bg-slate-900 p-4 shadow">
          <StylePanel
            workId={workId}
            styleGuide={bible.data.style_guide}
            styleVersion={bible.data.style_version}
            canEdit={canEdit}
          />
        </div>
      )}
    </section>
  );
}
