import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import {
  api,
  type AddressRuleInfo,
  type BibleEdit,
  type BibleEntity,
  type FactInfo,
  type RelationInfo,
} from "../api";

export const INPUT = "mt-1 block w-full rounded border border-slate-300 dark:border-slate-700 px-2 py-1.5 text-sm";
export const BTN =
  "rounded border border-slate-300 dark:border-slate-700 px-2 py-1 text-xs hover:bg-slate-100 dark:hover:bg-slate-800 disabled:opacity-40";
export const BTN_PRIMARY =
  "rounded bg-slate-900 dark:bg-slate-100 px-2 py-1 text-xs text-white dark:text-slate-900 hover:bg-slate-700 dark:hover:bg-white disabled:opacity-40";

function ImpactNote({ edit }: { edit: BibleEdit | null }) {
  if (!edit?.impact) {
    return null;
  }
  return (
    <p className="mt-2 rounded bg-amber-50 dark:bg-amber-950 px-2 py-1 text-xs text-amber-900 dark:text-amber-200">
      v{edit.row.version} enregistrée · {edit.impact.segment_count} segment(s) invalide(s) sur{" "}
      {edit.impact.chapter_count} chapitre(s)
    </p>
  );
}

function useFamily(workId: string, extraKeys: unknown[][] = []) {
  const queryClient = useQueryClient();
  return {
    invalidate: () => {
      void queryClient.invalidateQueries({ queryKey: ["bible", workId] });
      for (const key of extraKeys) {
        void queryClient.invalidateQueries({ queryKey: key });
      }
    },
  };
}

// --------------------------------------------------------------------- alias

export function AliasPanel({
  workId,
  entity,
  canEdit,
}: {
  workId: string;
  entity: BibleEntity;
  canEdit: boolean;
}) {
  const { invalidate } = useFamily(workId, [["bible-entity", workId, entity.id]]);
  const [error, setError] = useState<string | null>(null);
  const [edit, setEdit] = useState<BibleEdit | null>(null);
  const [form, setForm] = useState({ alias_form: "", from_chapter: "", to_chapter: "" });
  const [editingId, setEditingId] = useState<number | null>(null);
  const [bounds, setBounds] = useState({ from_chapter: "", to_chapter: "" });

  const onError = (err: unknown) => setError(err instanceof Error ? err.message : "erreur");

  const add = useMutation({
    mutationFn: () =>
      api<BibleEdit>(`/works/${workId}/bible/aliases`, {
        method: "POST",
        body: JSON.stringify({
          entity_id: entity.id,
          alias_form: form.alias_form,
          from_chapter: form.from_chapter ? Number(form.from_chapter) : null,
          to_chapter: form.to_chapter ? Number(form.to_chapter) : null,
        }),
      }),
    onSuccess: (data) => {
      setEdit(data);
      setError(null);
      setForm({ alias_form: "", from_chapter: "", to_chapter: "" });
      invalidate();
    },
    onError,
  });

  const save = useMutation({
    mutationFn: (input: { id: number; expected_version: number }) =>
      api<BibleEdit>(`/works/${workId}/bible/aliases/${input.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          expected_version: input.expected_version,
          from_chapter: bounds.from_chapter ? Number(bounds.from_chapter) : null,
          to_chapter: bounds.to_chapter ? Number(bounds.to_chapter) : null,
        }),
      }),
    onSuccess: (data) => {
      setEdit(data);
      setError(null);
      setEditingId(null);
      invalidate();
    },
    onError,
  });

  return (
    <div>
      <h3 className="mb-1 text-sm font-semibold">Alias (versionnés, append-only)</h3>
      {error && <p className="mb-2 rounded bg-red-50 dark:bg-red-950 px-2 py-1 text-xs text-red-700 dark:text-red-400">{error}</p>}
      <table className="w-full text-xs">
        <thead>
          <tr className="border-b border-slate-200 dark:border-slate-800 text-left text-slate-500 dark:text-slate-400">
            <th className="p-1">Forme</th>
            <th className="p-1">De</th>
            <th className="p-1">À</th>
            <th className="p-1">Fréq.</th>
            <th className="p-1">Version</th>
            {canEdit && <th className="p-1"></th>}
          </tr>
        </thead>
        <tbody>
          {entity.aliases.map((a) => (
            <tr key={`${a.alias_form}-${a.version}`} className="border-b border-slate-100 dark:border-slate-800">
              <td className="p-1">{a.alias_form}</td>
              <td className="p-1">{a.from_chapter ?? "—"}</td>
              <td className="p-1">
                {editingId === a.id ? (
                  <input
                    className="w-16 rounded border border-slate-300 dark:border-slate-700 px-1"
                    value={bounds.to_chapter}
                    onChange={(e) => setBounds({ ...bounds, to_chapter: e.target.value })}
                  />
                ) : (
                  (a.to_chapter ?? "—")
                )}
              </td>
              <td className="p-1">{a.frequency}</td>
              <td className="p-1">
                v{a.version} · {a.auteur}
              </td>
              {canEdit && (
                <td className="p-1 text-right">
                  {editingId === a.id ? (
                    <>
                      <button
                        className={BTN_PRIMARY}
                        disabled={save.isPending}
                        onClick={() =>
                          a.id !== null &&
                          save.mutate({ id: a.id, expected_version: a.version })
                        }
                      >
                        OK
                      </button>{" "}
                      <button className={BTN} onClick={() => setEditingId(null)}>
                        Annuler
                      </button>
                    </>
                  ) : (
                    <button
                      className={BTN}
                      onClick={() => {
                        setEditingId(a.id);
                        setBounds({
                          from_chapter: a.from_chapter === null ? "" : String(a.from_chapter),
                          to_chapter: a.to_chapter === null ? "" : String(a.to_chapter),
                        });
                      }}
                    >
                      Bornes…
                    </button>
                  )}
                </td>
              )}
            </tr>
          ))}
          {entity.aliases.length === 0 && (
            <tr>
              <td colSpan={6} className="p-2 text-slate-500 dark:text-slate-400">
                Aucun alias.
              </td>
            </tr>
          )}
        </tbody>
      </table>
      {canEdit && (
        <div className="mt-2 flex flex-wrap items-end gap-2">
          <label className="text-xs">
            Nouvelle forme
            <input
              className={`${INPUT} w-32`}
              value={form.alias_form}
              onChange={(e) => setForm({ ...form, alias_form: e.target.value })}
            />
          </label>
          <label className="text-xs">
            De
            <input
              className={`${INPUT} w-20`}
              value={form.from_chapter}
              onChange={(e) => setForm({ ...form, from_chapter: e.target.value })}
            />
          </label>
          <label className="text-xs">
            À
            <input
              className={`${INPUT} w-20`}
              value={form.to_chapter}
              onChange={(e) => setForm({ ...form, to_chapter: e.target.value })}
            />
          </label>
          <button
            className={BTN_PRIMARY}
            disabled={!form.alias_form.trim() || add.isPending}
            onClick={() => add.mutate()}
          >
            Ajouter
          </button>
        </div>
      )}
      <ImpactNote edit={edit} />
    </div>
  );
}

// ---------------------------------------------------------------------- faits

export function FactPanel({
  workId,
  entity,
  facts,
  canEdit,
}: {
  workId: string;
  entity: BibleEntity;
  facts: FactInfo[];
  canEdit: boolean;
}) {
  const { invalidate } = useFamily(workId, [["bible-entity", workId, entity.id]]);
  const [error, setError] = useState<string | null>(null);
  const [edit, setEdit] = useState<BibleEdit | null>(null);
  const [form, setForm] = useState({ fact: "", revealed_at_chapter: "1" });
  const [editing, setEditing] = useState<{ id: number; fact: string; chapter: string } | null>(
    null,
  );

  const onError = (err: unknown) => setError(err instanceof Error ? err.message : "erreur");

  const add = useMutation({
    mutationFn: () =>
      api<BibleEdit>(`/works/${workId}/bible/facts`, {
        method: "POST",
        body: JSON.stringify({
          entity_id: entity.id,
          fact: form.fact,
          revealed_at_chapter: Number(form.revealed_at_chapter),
        }),
      }),
    onSuccess: (data) => {
      setEdit(data);
      setError(null);
      setForm({ fact: "", revealed_at_chapter: "1" });
      invalidate();
    },
    onError,
  });

  const save = useMutation({
    mutationFn: (input: { id: number; expected_version: number }) =>
      api<BibleEdit>(`/works/${workId}/bible/facts/${input.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          expected_version: input.expected_version,
          fact: editing?.fact,
          revealed_at_chapter: editing ? Number(editing.chapter) : undefined,
        }),
      }),
    onSuccess: (data) => {
      setEdit(data);
      setError(null);
      setEditing(null);
      invalidate();
    },
    onError,
  });

  return (
    <div>
      <h3 className="mb-1 text-sm font-semibold">Faits personnages (à date, versionnés)</h3>
      {error && <p className="mb-2 rounded bg-red-50 dark:bg-red-950 px-2 py-1 text-xs text-red-700 dark:text-red-400">{error}</p>}
      <ul className="space-y-1 text-xs">
        {facts.map((f) => (
          <li key={f.id} className="rounded border border-slate-200 dark:border-slate-800 p-2">
            {editing?.id === f.id ? (
              <div className="space-y-1">
                <textarea
                  className={`${INPUT} w-full`}
                  rows={2}
                  value={editing.fact}
                  onChange={(e) => setEditing({ ...editing, fact: e.target.value })}
                />
                <label>
                  Révélé au chapitre{" "}
                  <input
                    className="w-16 rounded border border-slate-300 dark:border-slate-700 px-1"
                    value={editing.chapter}
                    onChange={(e) => setEditing({ ...editing, chapter: e.target.value })}
                  />
                </label>{" "}
                <button
                  className={BTN_PRIMARY}
                  disabled={save.isPending}
                  onClick={() => save.mutate({ id: f.id, expected_version: f.version })}
                >
                  OK
                </button>{" "}
                <button className={BTN} onClick={() => setEditing(null)}>
                  Annuler
                </button>
              </div>
            ) : (
              <div className="flex items-start gap-2">
                <div>
                  <div>{f.fact}</div>
                  <div className="text-slate-500 dark:text-slate-400">
                    chapitre {f.revealed_at_chapter} · v{f.version} · {f.auteur}
                  </div>
                </div>
                {canEdit && (
                  <button
                    className={`${BTN} ml-auto`}
                    onClick={() =>
                      setEditing({
                        id: f.id,
                        fact: f.fact,
                        chapter: String(f.revealed_at_chapter),
                      })
                    }
                  >
                    Modifier
                  </button>
                )}
              </div>
            )}
          </li>
        ))}
        {facts.length === 0 && <li className="text-slate-500 dark:text-slate-400">Aucun fait.</li>}
      </ul>
      {canEdit && (
        <div className="mt-2 space-y-1">
          <textarea
            className={`${INPUT} w-full`}
            rows={2}
            placeholder="Nouveau fait (révélé au chapitre ci-dessous)"
            value={form.fact}
            onChange={(e) => setForm({ ...form, fact: e.target.value })}
          />
          <div className="flex items-end gap-2">
            <label className="text-xs">
              Chapitre
              <input
                className={`${INPUT} w-20`}
                value={form.revealed_at_chapter}
                onChange={(e) => setForm({ ...form, revealed_at_chapter: e.target.value })}
              />
            </label>
            <button
              className={BTN_PRIMARY}
              disabled={!form.fact.trim() || add.isPending}
              onClick={() => add.mutate()}
            >
              Ajouter le fait
            </button>
          </div>
        </div>
      )}
      <ImpactNote edit={edit} />
    </div>
  );
}

// ---------------------------------------------------------- matrice d'appel

export function AddressMatrixPanel({
  workId,
  rules,
  entities,
  canEdit,
}: {
  workId: string;
  rules: AddressRuleInfo[];
  entities: BibleEntity[];
  canEdit: boolean;
}) {
  const { invalidate } = useFamily(workId);
  const [error, setError] = useState<string | null>(null);
  const [edit, setEdit] = useState<BibleEdit | null>(null);
  const [form, setForm] = useState({ entity_a: "", entity_b: "", form: "tu" });

  const onError = (err: unknown) => setError(err instanceof Error ? err.message : "erreur");

  const patch = useMutation({
    mutationFn: (input: { id: number; expected_version: number; form: string }) =>
      api<BibleEdit>(`/works/${workId}/bible/address-rules/${input.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          expected_version: input.expected_version,
          form: input.form,
        }),
      }),
    onSuccess: (data) => {
      setEdit(data);
      setError(null);
      invalidate();
    },
    onError,
  });

  const add = useMutation({
    mutationFn: () =>
      api<BibleEdit>(`/works/${workId}/bible/address-rules`, {
        method: "POST",
        body: JSON.stringify(form),
      }),
    onSuccess: (data) => {
      setEdit(data);
      setError(null);
      invalidate();
    },
    onError,
  });

  const label = (id: string) =>
    entities.find((e) => e.id === id)?.canonical_form ?? id;

  return (
    <div>
      <p className="mb-2 text-sm text-slate-500 dark:text-slate-400">
        Tu/vous par couple, borné par plage de chapitres. Une édition ajoute une nouvelle version
        qui prévaut sur la plage chevauchante.
      </p>
      {error && <p className="mb-2 rounded bg-red-50 dark:bg-red-950 px-2 py-1 text-xs text-red-700 dark:text-red-400">{error}</p>}
      <table className="w-full text-sm">
        <thead>
          <tr className="border-b border-slate-200 dark:border-slate-800 text-left text-slate-500 dark:text-slate-400">
            <th className="p-2">De</th>
            <th className="p-2">À</th>
            <th className="p-2">Forme</th>
            <th className="p-2">Plage</th>
            <th className="p-2">Version</th>
            {canEdit && <th className="p-2"></th>}
          </tr>
        </thead>
        <tbody>
          {rules.map((r) => (
            <tr key={r.id} className="border-b border-slate-100 dark:border-slate-800">
              <td className="p-2">{label(r.entity_a)}</td>
              <td className="p-2">{label(r.entity_b)}</td>
              <td className="p-2">
                {canEdit ? (
                  <select
                    className="rounded border border-slate-300 dark:border-slate-700 px-1 py-0.5"
                    value={r.form}
                    onChange={(e) =>
                      patch.mutate({
                        id: r.id,
                        expected_version: r.version,
                        form: e.target.value,
                      })
                    }
                  >
                    <option value="tu">tu</option>
                    <option value="vous">vous</option>
                  </select>
                ) : (
                  r.form
                )}
              </td>
              <td className="p-2 text-xs text-slate-500 dark:text-slate-400">
                {r.from_chapter ?? "début"} → {r.to_chapter ?? "fin"}
              </td>
              <td className="p-2 text-xs">
                v{r.version} · {r.auteur}
              </td>
              {canEdit && <td className="p-2"></td>}
            </tr>
          ))}
          {rules.length === 0 && (
            <tr>
              <td colSpan={6} className="p-4 text-center text-slate-500 dark:text-slate-400">
                Aucune règle d'appel.
              </td>
            </tr>
          )}
        </tbody>
      </table>
      {canEdit && (
        <div className="mt-3 flex flex-wrap items-end gap-2">
          <label className="text-xs">
            De
            <select
              className={INPUT}
              value={form.entity_a}
              onChange={(e) => setForm({ ...form, entity_a: e.target.value })}
            >
              <option value="">—</option>
              {entities.map((e) => (
                <option key={e.id} value={e.id}>
                  {e.canonical_form}
                </option>
              ))}
            </select>
          </label>
          <label className="text-xs">
            À
            <select
              className={INPUT}
              value={form.entity_b}
              onChange={(e) => setForm({ ...form, entity_b: e.target.value })}
            >
              <option value="">—</option>
              {entities.map((e) => (
                <option key={e.id} value={e.id}>
                  {e.canonical_form}
                </option>
              ))}
            </select>
          </label>
          <label className="text-xs">
            Forme
            <select
              className={INPUT}
              value={form.form}
              onChange={(e) => setForm({ ...form, form: e.target.value })}
            >
              <option value="tu">tu</option>
              <option value="vous">vous</option>
            </select>
          </label>
          <button
            className={BTN_PRIMARY}
            disabled={!form.entity_a || !form.entity_b || add.isPending}
            onClick={() => add.mutate()}
          >
            Ajouter la règle
          </button>
        </div>
      )}
      <ImpactNote edit={edit} />
    </div>
  );
}

// ---------------------------------------------------------------- relations

export function RelationsPanel({
  workId,
  relations,
  entities,
  canEdit,
}: {
  workId: string;
  relations: RelationInfo[];
  entities: BibleEntity[];
  canEdit: boolean;
}) {
  const { invalidate } = useFamily(workId);
  const [error, setError] = useState<string | null>(null);
  const [edit, setEdit] = useState<BibleEdit | null>(null);
  const [editing, setEditing] = useState<{ id: number; evidence: string; chapter: string } | null>(
    null,
  );
  const [form, setForm] = useState({
    subject_id: "",
    object_id: "",
    relation: "",
    from_chapter: "",
  });

  const onError = (err: unknown) => setError(err instanceof Error ? err.message : "erreur");

  const parseEvidence = (raw: string) =>
    raw
      .split("\n")
      .map((line) => line.trim())
      .filter(Boolean)
      .map((line) => {
        const [chapter, ...rest] = line.split("|");
        return { chapter: Number(chapter), quote: rest.join("|").trim() };
      });

  const save = useMutation({
    mutationFn: (input: { id: number; expected_version: number }) =>
      api<BibleEdit>(`/works/${workId}/bible/relations/${input.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          expected_version: input.expected_version,
          evidence: parseEvidence(editing?.evidence ?? ""),
          from_chapter: editing?.chapter ? Number(editing.chapter) : undefined,
        }),
      }),
    onSuccess: (data) => {
      setEdit(data);
      setError(null);
      setEditing(null);
      invalidate();
    },
    onError,
  });

  const add = useMutation({
    mutationFn: () =>
      api<BibleEdit>(`/works/${workId}/bible/relations`, {
        method: "POST",
        body: JSON.stringify({
          ...form,
          from_chapter: form.from_chapter ? Number(form.from_chapter) : null,
          evidence: [],
        }),
      }),
    onSuccess: (data) => {
      setEdit(data);
      setError(null);
      setForm({ subject_id: "", object_id: "", relation: "", from_chapter: "" });
      invalidate();
    },
    onError,
  });

  const label = (id: string) => entities.find((e) => e.id === id)?.canonical_form ?? id;

  return (
    <div>
      <p className="mb-2 text-sm text-slate-500 dark:text-slate-400">
        Relations entre entités, versionnées par libellé. Un libellé nouveau coexiste avec les
        précédents (évolution datée) ; l'édition révise les preuves.
      </p>
      {error && <p className="mb-2 rounded bg-red-50 dark:bg-red-950 px-2 py-1 text-xs text-red-700 dark:text-red-400">{error}</p>}
      <ul className="space-y-2 text-sm">
        {relations.map((r) => (
          <li key={r.id} className="rounded border border-slate-200 dark:border-slate-800 p-2">
            <div className="flex items-start gap-2">
              <div>
                <strong>
                  {label(r.subject_id)} → {label(r.object_id)}
                </strong>{" "}
                : {r.relation}
                {r.from_chapter !== null && (
                  <span className="text-xs text-slate-500 dark:text-slate-400"> (dès le chapitre {r.from_chapter})</span>
                )}
                <div className="text-xs text-slate-500 dark:text-slate-400">
                  v{r.version} · {r.auteur}
                </div>
                {r.evidence.length > 0 && (
                  <ul className="mt-1 space-y-0.5 text-xs text-slate-600 dark:text-slate-300">
                    {r.evidence.map((e, i) => (
                      <li key={i}>
                        ch. {e.chapter} — « {e.quote} »
                      </li>
                    ))}
                  </ul>
                )}
              </div>
              {canEdit && (
                <button
                  className={`${BTN} ml-auto`}
                  onClick={() =>
                    setEditing({
                      id: r.id,
                      evidence: r.evidence.map((e) => `${e.chapter} | ${e.quote}`).join("\n"),
                      chapter: r.from_chapter === null ? "" : String(r.from_chapter),
                    })
                  }
                >
                  Preuves…
                </button>
              )}
            </div>
            {editing?.id === r.id && (
              <div className="mt-2 space-y-1">
                <textarea
                  className={`${INPUT} w-full font-mono text-xs`}
                  rows={3}
                  placeholder="une preuve par ligne : chapitre | citation"
                  value={editing.evidence}
                  onChange={(e) => setEditing({ ...editing, evidence: e.target.value })}
                />
                <label className="text-xs">
                  Dès le chapitre{" "}
                  <input
                    className="w-16 rounded border border-slate-300 dark:border-slate-700 px-1"
                    value={editing.chapter}
                    onChange={(e) => setEditing({ ...editing, chapter: e.target.value })}
                  />
                </label>{" "}
                <button
                  className={BTN_PRIMARY}
                  disabled={save.isPending}
                  onClick={() => save.mutate({ id: r.id, expected_version: r.version })}
                >
                  OK
                </button>{" "}
                <button className={BTN} onClick={() => setEditing(null)}>
                  Annuler
                </button>
              </div>
            )}
          </li>
        ))}
        {relations.length === 0 && <li className="text-slate-500 dark:text-slate-400">Aucune relation.</li>}
      </ul>
      {canEdit && (
        <div className="mt-3 flex flex-wrap items-end gap-2">
          <label className="text-xs">
            Sujet
            <select
              className={INPUT}
              value={form.subject_id}
              onChange={(e) => setForm({ ...form, subject_id: e.target.value })}
            >
              <option value="">—</option>
              {entities.map((e) => (
                <option key={e.id} value={e.id}>
                  {e.canonical_form}
                </option>
              ))}
            </select>
          </label>
          <label className="text-xs">
            Objet
            <select
              className={INPUT}
              value={form.object_id}
              onChange={(e) => setForm({ ...form, object_id: e.target.value })}
            >
              <option value="">—</option>
              {entities.map((e) => (
                <option key={e.id} value={e.id}>
                  {e.canonical_form}
                </option>
              ))}
            </select>
          </label>
          <label className="text-xs">
            Libellé
            <input
              className={`${INPUT} w-32`}
              value={form.relation}
              onChange={(e) => setForm({ ...form, relation: e.target.value })}
            />
          </label>
          <label className="text-xs">
            Dès
            <input
              className={`${INPUT} w-20`}
              value={form.from_chapter}
              onChange={(e) => setForm({ ...form, from_chapter: e.target.value })}
            />
          </label>
          <button
            className={BTN_PRIMARY}
            disabled={!form.subject_id || !form.object_id || !form.relation.trim() || add.isPending}
            onClick={() => add.mutate()}
          >
            Ajouter
          </button>
        </div>
      )}
      <ImpactNote edit={edit} />
    </div>
  );
}

// -------------------------------------------------------------- guide de style

export function StylePanel({
  workId,
  styleGuide,
  styleVersion,
  canEdit,
}: {
  workId: string;
  styleGuide: Record<string, unknown> | null;
  styleVersion: number | null;
  canEdit: boolean;
}) {
  const { invalidate } = useFamily(workId);
  const [error, setError] = useState<string | null>(null);
  const [edit, setEdit] = useState<BibleEdit | null>(null);
  const [text, setText] = useState(() =>
    styleGuide ? JSON.stringify(styleGuide, null, 2) : "{}",
  );

  const save = useMutation({
    mutationFn: () => {
      let content: Record<string, unknown>;
      try {
        content = JSON.parse(text) as Record<string, unknown>;
      } catch {
        throw new Error("JSON invalide");
      }
      return api<BibleEdit>(`/works/${workId}/bible/style`, {
        method: "PATCH",
        body: JSON.stringify({ expected_version: styleVersion ?? 0, content }),
      });
    },
    onSuccess: (data) => {
      setEdit(data);
      setError(null);
      invalidate();
    },
    onError: (err: unknown) => setError(err instanceof Error ? err.message : "erreur"),
  });

  return (
    <div>
      <p className="mb-2 text-sm text-slate-500 dark:text-slate-400">
        Contenu du guide de style (JSON), versionné par œuvre — v{styleVersion ?? 0}.
      </p>
      {error && <p className="mb-2 rounded bg-red-50 dark:bg-red-950 px-2 py-1 text-xs text-red-700 dark:text-red-400">{error}</p>}
      <textarea
        className={`${INPUT} h-64 w-full font-mono text-xs`}
        value={text}
        onChange={(e) => setText(e.target.value)}
        readOnly={!canEdit}
      />
      {canEdit && (
        <button
          className={`${BTN_PRIMARY} mt-2`}
          disabled={save.isPending}
          onClick={() => save.mutate()}
        >
          Enregistrer (nouvelle version)
        </button>
      )}
      <ImpactNote edit={edit} />
    </div>
  );
}
