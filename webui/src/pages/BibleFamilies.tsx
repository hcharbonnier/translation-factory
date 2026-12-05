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
import { HelpField, HelpNote, HelpTip } from "../help";
import { useI18n } from "../i18n";
import { entityLabelParts, entityOptionLabel } from "./entityLabel";

export const INPUT =
  "mt-1 block w-full rounded-control border border-line-strong bg-surface px-2.5 py-1.5 text-sm text-ink placeholder:text-ink-mute focus:border-accent";
export const BTN =
  "inline-flex items-center gap-1 rounded-control border border-line-strong bg-surface px-2.5 py-1 text-xs font-medium text-ink hover:bg-surface-3 disabled:opacity-45";
export const BTN_PRIMARY =
  "inline-flex items-center gap-1 rounded-control bg-accent px-2.5 py-1 text-xs font-medium text-on-accent hover:bg-accent-ink disabled:opacity-45";

/** Libellé d'auteur de ligne : `inherited` = hérité d'une œuvre de série,
 * `delta` = entité découverte en cours de traduction (D-9). */
export function auteurLabel(t: (key: string) => string, auteur: string): string {
  if (auteur === "inherited") return t("bible.auteur.inherited");
  if (auteur === "delta") return t("bible.auteur.delta");
  return auteur;
}

export function EntityLabel({
  entity,
  fallback,
  className = "",
}: {
  entity?: BibleEntity | null;
  fallback?: string;
  className?: string;
}) {
  const { t } = useI18n();
  if (!entity) {
    return <span className={className}>{fallback ?? ""}</span>;
  }
  const parts = entityLabelParts(entity);
  const decision = entity.current_decision;
  const author = decision ? auteurLabel(t, decision.auteur) : "";
  return (
    <span
      className={`inline-flex min-w-0 max-w-full flex-wrap items-baseline gap-x-1 ${className}`}
    >
      <span className="max-w-[14rem] truncate" title={parts.original}>
        {parts.original}
      </span>
      {decision && parts.target !== null && !parts.same && (
        <span
          className="max-w-[10rem] truncate text-xs font-normal text-ink-mute"
          title={t("bible.entityLabel.translationTitle", {
            target: parts.target,
            version: decision.version,
            author,
          })}
        >
          <span aria-hidden="true">({parts.target})</span>
          <span className="sr-only">
            {t("bible.entityLabel.translationAria", {
              target: parts.target,
              version: decision.version,
              author,
            })}
          </span>
        </span>
      )}
      {decision && parts.target !== null && parts.same && (
        <span
          className="text-xs font-normal text-ink-mute"
          title={t("bible.entityLabel.conserveAria", {
            version: decision.version,
            author,
          })}
        >
          <span aria-hidden="true">({t("bible.entityLabel.conserve")})</span>
          <span className="sr-only">
            {t("bible.entityLabel.conserveAria", {
              version: decision.version,
              author,
            })}
          </span>
        </span>
      )}
    </span>
  );
}

function ImpactNote({ edit }: { edit: BibleEdit | null }) {
  const { t } = useI18n();
  if (!edit?.impact) {
    return null;
  }
  return (
    <HelpNote tone="warning" topic="bible.invalidate" className="mt-2">
      {t("bible.impact.saved", {
        version: edit.row.version,
        segments: edit.impact.segment_count,
        chapters: edit.impact.chapter_count,
      })}
    </HelpNote>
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
  const { t } = useI18n();
  const [error, setError] = useState<string | null>(null);
  const [edit, setEdit] = useState<BibleEdit | null>(null);
  const [form, setForm] = useState({ alias_form: "", from_chapter: "", to_chapter: "" });
  const [editingId, setEditingId] = useState<number | null>(null);
  const [bounds, setBounds] = useState({ from_chapter: "", to_chapter: "" });

  const onError = (err: unknown) => setError(err instanceof Error ? err.message : t("bible.error.generic"));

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
      <h3 className="mb-1 text-sm font-semibold">
        {t("bible.alias.title")}
        <HelpTip topic="bible.alias" />
      </h3>
      <p className="mb-2 text-xs text-ink-mute">{t("bible.alias.intro")}</p>
      {error && <p className="mb-2 rounded bg-danger-soft px-2 py-1 text-xs text-danger">{error}</p>}
      <table className="w-full text-xs">
        <thead>
          <tr className="border-b border-line text-start text-ink-mute">
            <th scope="col" className="p-1">{t("bible.alias.col.form")}</th>
            <th scope="col" className="p-1">{t("bible.alias.col.from")}</th>
            <th scope="col" className="p-1">{t("bible.alias.col.to")}</th>
            <th scope="col" className="p-1">{t("bible.alias.col.frequency")}</th>
            <th scope="col" className="p-1">{t("bible.alias.col.version")}</th>
            {canEdit && <th scope="col" className="p-1"></th>}
          </tr>
        </thead>
        <tbody>
          {entity.aliases.map((a) => (
            <tr key={`${a.alias_form}-${a.version}`} className="border-b border-line">
              <td className="p-1">{a.alias_form}</td>
              <td className="p-1">{a.from_chapter ?? "—"}</td>
              <td className="p-1">
                {editingId === a.id ? (
                  <input
                    className="w-16 rounded border border-line-strong px-1"
                    aria-label={t("bible.alias.col.to")}
                    value={bounds.to_chapter}
                    onChange={(e) => setBounds({ ...bounds, to_chapter: e.target.value })}
                  />
                ) : (
                  (a.to_chapter ?? "—")
                )}
              </td>
              <td className="p-1">{a.frequency}</td>
              <td className="p-1">
                v{a.version} · {auteurLabel(t, a.auteur)}
              </td>
              {canEdit && (
                <td className="p-1 text-end">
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
                        {t("bible.action.ok")}
                      </button>{" "}
                      <button className={BTN} onClick={() => setEditingId(null)}>
                        {t("bible.action.cancel")}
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
                      {t("bible.alias.bounds")}
                    </button>
                  )}
                </td>
              )}
            </tr>
          ))}
          {entity.aliases.length === 0 && (
            <tr>
              <td colSpan={6} className="p-2 text-ink-mute">
                {t("bible.alias.empty")}
              </td>
            </tr>
          )}
        </tbody>
      </table>
      {canEdit && (
        <div className="mt-2 flex flex-wrap items-end gap-2">
          <HelpField
            topic="bible.alias"
            label={t("bible.alias.form.label")}
            hint={t("bible.alias.form.hint")}
          >
            <input
              className={`${INPUT} w-32`}
              value={form.alias_form}
              onChange={(e) => setForm({ ...form, alias_form: e.target.value })}
            />
          </HelpField>
          <HelpField
            topic="bible.bounds"
            label={t("bible.alias.from.label")}
            hint={t("bible.alias.from.hint")}
          >
            <input
              className={`${INPUT} w-20`}
              value={form.from_chapter}
              onChange={(e) => setForm({ ...form, from_chapter: e.target.value })}
            />
          </HelpField>
          <HelpField
            topic="bible.bounds"
            label={t("bible.alias.to.label")}
            hint={t("bible.alias.to.hint")}
          >
            <input
              className={`${INPUT} w-20`}
              value={form.to_chapter}
              onChange={(e) => setForm({ ...form, to_chapter: e.target.value })}
            />
          </HelpField>
          <button
            className={BTN_PRIMARY}
            disabled={!form.alias_form.trim() || add.isPending}
            onClick={() => add.mutate()}
          >
            {t("bible.alias.add")}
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
  const { t } = useI18n();
  const [error, setError] = useState<string | null>(null);
  const [edit, setEdit] = useState<BibleEdit | null>(null);
  const [form, setForm] = useState({ fact: "", revealed_at_chapter: "1" });
  const [editing, setEditing] = useState<{ id: number; fact: string; chapter: string } | null>(
    null,
  );

  const onError = (err: unknown) => setError(err instanceof Error ? err.message : t("bible.error.generic"));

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
      <h3 className="mb-1 text-sm font-semibold">
        {t("bible.facts.title")}
        <HelpTip topic="bible.facts" />
      </h3>
      <p className="mb-2 text-xs text-ink-mute">{t("bible.facts.intro")}</p>
      {error && <p className="mb-2 rounded bg-danger-soft px-2 py-1 text-xs text-danger">{error}</p>}
      <ul className="space-y-1 text-xs">
        {facts.map((f) => (
          <li key={f.id} className="rounded border border-line p-2">
            {editing?.id === f.id ? (
              <div className="space-y-1">
                <textarea
                  className={`${INPUT} w-full`}
                  rows={2}
                  aria-label={t("bible.facts.title")}
                  value={editing.fact}
                  onChange={(e) => setEditing({ ...editing, fact: e.target.value })}
                />
                <label>
                  {t("bible.facts.revealed_at")}{" "}
                  <input
                    className="w-16 rounded border border-line-strong px-1"
                    value={editing.chapter}
                    onChange={(e) => setEditing({ ...editing, chapter: e.target.value })}
                  />
                </label>{" "}
                <button
                  className={BTN_PRIMARY}
                  disabled={save.isPending}
                  onClick={() => save.mutate({ id: f.id, expected_version: f.version })}
                >
                  {t("bible.action.ok")}
                </button>{" "}
                <button className={BTN} onClick={() => setEditing(null)}>
                  {t("bible.action.cancel")}
                </button>
              </div>
            ) : (
              <div className="flex items-start gap-2">
                <div>
                  <div>{f.fact}</div>
                  <div className="text-ink-mute">
                    {t("bible.facts.meta", {
                      chapter: f.revealed_at_chapter,
                      version: f.version,
                      author: f.auteur,
                    })}
                  </div>
                </div>
                {canEdit && (
                  <button
                    className={`${BTN} ms-auto`}
                    onClick={() =>
                      setEditing({
                        id: f.id,
                        fact: f.fact,
                        chapter: String(f.revealed_at_chapter),
                      })
                    }
                  >
                    {t("bible.facts.edit")}
                  </button>
                )}
              </div>
            )}
          </li>
        ))}
        {facts.length === 0 && (
          <li className="text-ink-mute">{t("bible.facts.empty")}</li>
        )}
      </ul>
      {canEdit && (
        <div className="mt-2 space-y-1">
          <textarea
            className={`${INPUT} w-full`}
            rows={2}
            aria-label={t("bible.facts.placeholder")}
            placeholder={t("bible.facts.placeholder")}
            value={form.fact}
            onChange={(e) => setForm({ ...form, fact: e.target.value })}
          />
          <div className="flex items-end gap-2">
            <HelpField
              topic="bible.facts"
              label={t("bible.facts.chapter.label")}
              hint={t("bible.facts.chapter.hint")}
            >
              <input
                className={`${INPUT} w-20`}
                value={form.revealed_at_chapter}
                onChange={(e) => setForm({ ...form, revealed_at_chapter: e.target.value })}
              />
            </HelpField>
            <button
              className={BTN_PRIMARY}
              disabled={!form.fact.trim() || add.isPending}
              onClick={() => add.mutate()}
            >
              {t("bible.facts.add")}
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
  const { t } = useI18n();
  const [error, setError] = useState<string | null>(null);
  const [edit, setEdit] = useState<BibleEdit | null>(null);
  const [form, setForm] = useState({ entity_a: "", entity_b: "", form: "tu" });

  const onError = (err: unknown) => setError(err instanceof Error ? err.message : t("bible.error.generic"));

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

  const entityById = (id: string) => entities.find((e) => e.id === id);

  return (
    <div>
      <p className="mb-2 text-sm text-ink-mute">
        {t("bible.address.intro")}
        <HelpTip topic="bible.address" />
      </p>
      <p className="mb-2 text-xs text-ink-mute">{t("bible.entityLabel.legend")}</p>
      {error && <p className="mb-2 rounded bg-danger-soft px-2 py-1 text-xs text-danger">{error}</p>}
      <table className="w-full text-sm">
        <thead>
          <tr className="border-b border-line text-start text-ink-mute">
            <th scope="col" className="p-2">{t("bible.address.col.from")}</th>
            <th scope="col" className="p-2">{t("bible.address.col.to")}</th>
            <th scope="col" className="p-2">{t("bible.address.col.form")}</th>
            <th scope="col" className="p-2">{t("bible.address.col.range")}</th>
            <th scope="col" className="p-2">{t("bible.address.col.version")}</th>
            {canEdit && <th scope="col" className="p-2"></th>}
          </tr>
        </thead>
        <tbody>
          {rules.map((r) => (
            <tr key={r.id} className="border-b border-line">
              <td className="p-2">
                <EntityLabel entity={entityById(r.entity_a)} fallback={r.entity_a} />
              </td>
              <td className="p-2">
                <EntityLabel entity={entityById(r.entity_b)} fallback={r.entity_b} />
              </td>
              <td className="p-2">
                {canEdit ? (
                  <select
                    className="rounded border border-line-strong px-1 py-0.5"
                    aria-label={t("bible.address.col.form")}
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
              <td className="p-2 text-xs text-ink-mute">
                {t("bible.address.range", {
                  from: r.from_chapter ?? t("bible.address.range_start"),
                  to: r.to_chapter ?? t("bible.address.range_end"),
                })}
              </td>
              <td className="p-2 text-xs">
                v{r.version} · {auteurLabel(t, r.auteur)}
              </td>
              {canEdit && <td className="p-2"></td>}
            </tr>
          ))}
          {rules.length === 0 && (
            <tr>
              <td colSpan={6} className="p-4 text-center text-ink-mute">
                {t("bible.address.empty")}
              </td>
            </tr>
          )}
        </tbody>
      </table>
      {canEdit && (
        <div className="mt-3 flex flex-wrap items-end gap-2">
          <label className="text-xs">
            {t("bible.address.from")}
            <select
              className={INPUT}
              value={form.entity_a}
              onChange={(e) => setForm({ ...form, entity_a: e.target.value })}
            >
              <option value="">—</option>
              {entities.map((e) => (
                <option key={e.id} value={e.id}>
                  {entityOptionLabel(e)}
                </option>
              ))}
            </select>
          </label>
          <label className="text-xs">
            {t("bible.address.to")}
            <select
              className={INPUT}
              value={form.entity_b}
              onChange={(e) => setForm({ ...form, entity_b: e.target.value })}
            >
              <option value="">—</option>
              {entities.map((e) => (
                <option key={e.id} value={e.id}>
                  {entityOptionLabel(e)}
                </option>
              ))}
            </select>
          </label>
          <label className="text-xs">
            {t("bible.address.form")}
            <HelpTip topic="bible.address" />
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
            {t("bible.address.add")}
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
  const { t } = useI18n();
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

  const onError = (err: unknown) => setError(err instanceof Error ? err.message : t("bible.error.generic"));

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

  const entityById = (id: string) => entities.find((e) => e.id === id);

  return (
    <div>
      <p className="mb-2 text-sm text-ink-mute">
        {t("bible.relations.intro")}
        <HelpTip topic="bible.relations" />
      </p>
      <p className="mb-2 text-xs text-ink-mute">{t("bible.entityLabel.legend")}</p>
      {error && <p className="mb-2 rounded bg-danger-soft px-2 py-1 text-xs text-danger">{error}</p>}
      <ul className="space-y-2 text-sm">
        {relations.map((r) => (
          <li key={r.id} className="rounded border border-line p-2">
            <div className="flex min-w-0 items-start gap-2">
              <div className="min-w-0 flex-1">
                <strong className="block break-words">
                  <EntityLabel entity={entityById(r.subject_id)} fallback={r.subject_id} />
                  <span aria-hidden="true"> &rarr; </span>
                  <EntityLabel entity={entityById(r.object_id)} fallback={r.object_id} />
                </strong>
                <div className="mt-1 flex min-w-0 flex-wrap items-baseline gap-x-1 text-xs">
                  <span className="font-medium text-ink-mute">{t("bible.relations.type")}</span>
                  <span className="min-w-0 break-words rounded-full border border-line bg-surface-3 px-1.5 py-0.5 text-ink">
                    {r.relation}
                  </span>
                  {r.from_chapter !== null && (
                    <span className="text-ink-mute">
                      {t("bible.relations.from_chapter", { chapter: r.from_chapter })}
                    </span>
                  )}
                </div>
                <div className="text-xs text-ink-mute">
                  v{r.version} · {auteurLabel(t, r.auteur)}
                </div>
                {r.evidence.length > 0 && (
                  <ul className="mt-1 space-y-0.5 text-xs text-ink-soft">
                    {r.evidence.map((e, i) => (
                      <li key={i}>
                        {t("bible.relations.evidence", { chapter: e.chapter, quote: e.quote })}
                      </li>
                    ))}
                  </ul>
                )}
              </div>
              {canEdit && (
                <button
                  className={`${BTN} ms-auto`}
                  onClick={() =>
                    setEditing({
                      id: r.id,
                      evidence: r.evidence.map((e) => `${e.chapter} | ${e.quote}`).join("\n"),
                      chapter: r.from_chapter === null ? "" : String(r.from_chapter),
                    })
                  }
                >
                  {t("bible.relations.evidence_button")}
                </button>
              )}
            </div>
            {editing?.id === r.id && (
              <div className="mt-2 space-y-1">
                <textarea
                  className={`${INPUT} w-full font-mono text-xs`}
                  rows={3}
                  aria-label={t("bible.relations.evidence_placeholder")}
                  placeholder={t("bible.relations.evidence_placeholder")}
                  value={editing.evidence}
                  onChange={(e) => setEditing({ ...editing, evidence: e.target.value })}
                />
                <p className="text-xs text-ink-mute">
                  {t("bible.relations.evidence_help")}
                </p>
                <label className="text-xs">
                  {t("bible.relations.from_label")}{" "}
                  <input
                    className="w-16 rounded border border-line-strong px-1"
                    value={editing.chapter}
                    onChange={(e) => setEditing({ ...editing, chapter: e.target.value })}
                  />
                </label>{" "}
                <button
                  className={BTN_PRIMARY}
                  disabled={save.isPending}
                  onClick={() => save.mutate({ id: r.id, expected_version: r.version })}
                >
                  {t("bible.action.ok")}
                </button>{" "}
                <button className={BTN} onClick={() => setEditing(null)}>
                  {t("bible.action.cancel")}
                </button>
              </div>
            )}
          </li>
        ))}
        {relations.length === 0 && (
          <li className="text-ink-mute">{t("bible.relations.empty")}</li>
        )}
      </ul>
      {canEdit && (
        <div className="mt-3 flex flex-wrap items-end gap-2">
          <label className="text-xs">
            {t("bible.relations.subject")}
            <select
              className={INPUT}
              value={form.subject_id}
              onChange={(e) => setForm({ ...form, subject_id: e.target.value })}
            >
              <option value="">—</option>
              {entities.map((e) => (
                <option key={e.id} value={e.id}>
                  {entityOptionLabel(e)}
                </option>
              ))}
            </select>
          </label>
          <label className="text-xs">
            {t("bible.relations.object")}
            <select
              className={INPUT}
              value={form.object_id}
              onChange={(e) => setForm({ ...form, object_id: e.target.value })}
            >
              <option value="">—</option>
              {entities.map((e) => (
                <option key={e.id} value={e.id}>
                  {entityOptionLabel(e)}
                </option>
              ))}
            </select>
          </label>
          <label className="text-xs">
            {t("bible.relations.relation")}
            <input
              className={`${INPUT} w-32`}
              value={form.relation}
              onChange={(e) => setForm({ ...form, relation: e.target.value })}
            />
          </label>
          <label className="text-xs">
            {t("bible.relations.from")}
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
            {t("bible.relations.add")}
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
  const { t } = useI18n();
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
        throw new Error(t("bible.style.invalid_json"));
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
    onError: (err: unknown) => setError(err instanceof Error ? err.message : t("bible.error.generic")),
  });

  return (
    <div>
      <p className="mb-2 text-sm text-ink-mute">
        {t("bible.style.intro", { version: styleVersion ?? 0 })}
        <HelpTip topic="bible.style" />
      </p>
      {error && <p className="mb-2 rounded bg-danger-soft px-2 py-1 text-xs text-danger">{error}</p>}
      <textarea
        className={`${INPUT} h-64 w-full font-mono text-xs`}
        aria-label={t("bible.style.intro", { version: styleVersion ?? 0 })}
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
          {t("bible.style.save")}
          <HelpTip topic="bible.history" />
        </button>
      )}
      <ImpactNote edit={edit} />
    </div>
  );
}
