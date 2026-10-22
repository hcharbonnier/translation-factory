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
import { ErrorNote, HelpField, HelpNote, HelpTip } from "../help";
import { useI18n } from "../i18n";
import {
  AddressMatrixPanel,
  AliasPanel,
  FactPanel,
  RelationsPanel,
  StylePanel,
  auteurLabel,
} from "./BibleFamilies";

const TYPES = ["character", "place", "faction", "item", "technique", "title"];

const TYPE_LABEL: Record<string, string> = {
  character: "type.character",
  place: "type.place",
  faction: "type.faction",
  item: "type.item",
  technique: "type.technique",
  title: "type.title",
};

const INPUT = "mt-1 block w-full rounded border border-slate-300 px-2 py-1.5 text-sm dark:border-slate-700";
const BTN = "rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800";
const BTN_PRIMARY = "rounded bg-slate-900 px-3 py-1.5 text-sm text-white hover:bg-slate-700 dark:bg-slate-100 dark:text-slate-900 dark:hover:bg-white";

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
  const { t, label } = useI18n();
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

  const onError = (err: unknown) => setError(err instanceof Error ? err.message : t("bible.error.generic"));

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
    <div className="rounded bg-white p-4 shadow dark:bg-slate-900">
      <h2 className="mb-1 text-lg font-semibold">
        {entity.canonical_form}{" "}
        <span className="text-sm font-normal text-slate-500 dark:text-slate-400">
          ({TYPE_LABEL[entity.type] ? label(TYPE_LABEL[entity.type]) : entity.type} · v
          {expectedVersion} · {entity.current_decision?.auteur ?? t("bible.entity.no_decision")})
        </span>
      </h2>
      <p className="mb-3 text-xs text-slate-500 dark:text-slate-400">
        {entity.id} · {t("bible.entity.aliases", {
          aliases: entity.aliases.map((a) => a.alias_form).join(", ") || "—",
        })}
        {detail?.facts?.length ? ` · ${t("bible.entity.facts", { count: detail.facts.length })}` : ""}
      </p>
      {error && (
        <ErrorNote className="mb-3" hint={t("bible.error.check_field")}>
          {error}
        </ErrorNote>
      )}

      <div className="grid gap-4 md:grid-cols-2">
        <div className="space-y-3">
          <HelpField
            topic="bible.targetForm"
            label={t("bible.entity.target_form.label")}
            hint={t("bible.entity.target_form.hint")}
          >
            <input
              className={INPUT}
              value={form.target_form}
              onChange={(e) => setForm({ ...form, target_form: e.target.value })}
            />
          </HelpField>
          <HelpField
            topic="bible.strategy"
            label={t("bible.entity.strategy.label")}
            hint={t("bible.entity.strategy.hint")}
          >
            <input
              className={INPUT}
              value={form.strategie}
              onChange={(e) => setForm({ ...form, strategie: e.target.value })}
            />
          </HelpField>
          <HelpField
            topic="bible.justification"
            label={t("bible.entity.justification.label")}
            hint={t("bible.entity.justification.hint")}
          >
            <textarea
              className={INPUT}
              rows={3}
              value={form.justification}
              onChange={(e) => setForm({ ...form, justification: e.target.value })}
            />
          </HelpField>
          <div className="flex gap-3">
            <HelpField
              topic="bible.bounds"
              label={t("bible.entity.from_chapter.label")}
              hint={t("bible.entity.from_chapter.hint")}
            >
              <input
                className={INPUT}
                value={form.valid_from_chapter}
                onChange={(e) => setForm({ ...form, valid_from_chapter: e.target.value })}
              />
            </HelpField>
            <HelpField
              topic="bible.bounds"
              label={t("bible.entity.to_chapter.label")}
              hint={t("bible.entity.to_chapter.hint")}
            >
              <input
                className={INPUT}
                value={form.valid_to_chapter}
                onChange={(e) => setForm({ ...form, valid_to_chapter: e.target.value })}
              />
            </HelpField>
          </div>
          <HelpField
            topic="bible.reason"
            label={t("bible.entity.reason.label")}
            hint={t("bible.entity.reason.hint")}
          >
            <input
              className={INPUT}
              value={form.reason}
              onChange={(e) => setForm({ ...form, reason: e.target.value })}
            />
          </HelpField>
          {canEdit && (
            <div className="flex flex-wrap items-center gap-2">
              <button className={BTN} onClick={() => preview.mutate()}>
                {t("bible.entity.impact_preview")}
                <HelpTip topic="bible.impact" />
              </button>
              <button className={BTN_PRIMARY} onClick={() => save.mutate()}>
                {form.invalidate
                  ? t("bible.entity.save_with_invalidate")
                  : t("bible.entity.save_without_invalidate")}
                <HelpTip topic="bible.invalidate" />
              </button>
              <label className="flex items-center gap-1 text-xs text-slate-600 dark:text-slate-300">
                <input
                  type="checkbox"
                  checked={form.invalidate}
                  onChange={(e) => setForm({ ...form, invalidate: e.target.checked })}
                />
                {t("bible.entity.invalidate_checkbox")}
                <HelpTip topic="bible.invalidate" />
              </label>
            </div>
          )}
          {impact && (
            <HelpNote tone="warning" topic="bible.impact">
              {t("bible.entity.impact", {
                chapters: impact.chapter_count,
                segments: impact.segment_count,
              })}{" "}
              <span className="font-mono">stale</span>
              {impact.stale_chapters.length > 0 &&
                ` ${t("bible.entity.impact_chapters", {
                  chapters: impact.stale_chapters.join(", "),
                })}`}
              .
            </HelpNote>
          )}
        </div>

        <div className="space-y-3">
          <div>
            <h3 className="mb-1 text-sm font-semibold">
              {t("bible.synonyms.title")}
              <HelpTip topic="bible.synonyms" />
            </h3>
            <HelpField
              topic="bible.synonyms"
              label={t("bible.synonyms.context.label")}
              hint={t("bible.synonyms.context.hint")}
            >
              <textarea
                className={INPUT}
                rows={3}
                placeholder={t("bible.synonyms.context.placeholder")}
                value={context}
                onChange={(e) => setContext(e.target.value)}
              />
            </HelpField>
            {canEdit && (
              <button
                className={`${BTN} mt-2`}
                disabled={suggest.isPending}
                onClick={() => suggest.mutate()}
              >
                {suggest.isPending ? t("bible.synonyms.pending") : t("bible.synonyms.button")}
                <HelpTip topic="bible.synonyms" />
              </button>
            )}
            {synonyms && (
              <ul className="mt-2 space-y-1 text-sm">
                {synonyms.candidates.map((c) => (
                  <li key={c.form} className="flex items-start gap-2 rounded border border-slate-200 p-2 dark:border-slate-800">
                    <div>
                      <div className="font-medium">{c.form}</div>
                      <div className="text-xs text-slate-500 dark:text-slate-400">{c.justification}</div>
                    </div>
                    {canEdit && (
                      <button
                        className="ml-auto rounded border border-slate-300 px-2 py-0.5 text-xs dark:border-slate-700"
                        onClick={() => setForm({ ...form, target_form: c.form })}
                      >
                        {t("bible.synonyms.use")}
                      </button>
                    )}
                  </li>
                ))}
                {synonyms.candidates.length === 0 && (
                  <li className="text-slate-500 dark:text-slate-400">{t("bible.synonyms.empty")}</li>
                )}
              </ul>
            )}
          </div>

          <div>
            <h3 className="mb-1 text-sm font-semibold">
              {t("bible.history.title")}
              <HelpTip topic="bible.history" />
            </h3>
            <ol className="space-y-2 text-sm">
              {(detail?.decision_history ?? []).map((v) => (
                <li key={v.version} className="rounded border border-slate-200 p-2 dark:border-slate-800">
                  <div className="flex justify-between">
                    <span className="font-medium">
                      v{v.version} · {v.target_form}
                    </span>
                    <span className="text-xs text-slate-500 dark:text-slate-400">
                      {auteurLabel(t, v.auteur)}
                    </span>
                  </div>
                  {v.justification && <div className="text-xs text-slate-500 dark:text-slate-400">{v.justification}</div>}
                </li>
              ))}
              {(detail?.decision_history ?? []).length === 0 && (
                <li className="text-slate-500 dark:text-slate-400">{t("bible.history.empty")}</li>
              )}
            </ol>
            {(detail?.diffs ?? []).length > 0 && (
              <>
                <h3 className="mb-1 mt-3 text-sm font-semibold">
                  {t("bible.history.diffs_title")}
                  <HelpTip topic="bible.history" />
                </h3>
                <ul className="space-y-1 text-xs">
                  {detail?.diffs.map((d) => (
                    <li key={d.to_version} className="rounded bg-slate-50 p-2 dark:bg-slate-800">
                      {t("bible.history.diff_item", {
                        from_version: d.from_version ?? "",
                        to_version: d.to_version,
                        changes: Object.entries(d.changes)
                          .map(([field, change]) =>
                            t("bible.history.diff_field", {
                              field,
                              from: String(change.from),
                              to: String(change.to),
                            }),
                          )
                          .join(" ; "),
                      })}
                    </li>
                  ))}
                </ul>
              </>
            )}
          </div>
        </div>
      </div>

      <div className="mt-4 grid gap-4 border-t border-slate-100 pt-4 md:grid-cols-2 dark:border-slate-800">
        <AliasPanel workId={workId} entity={entity} canEdit={canEdit} />
        <FactPanel workId={workId} entity={entity} facts={detail?.facts ?? []} canEdit={canEdit} />
      </div>
    </div>
  );
}

type BibleTab = "entites" | "matrice" | "relations" | "style";

const TABS: { key: BibleTab; labelKey: string; topic: string }[] = [
  { key: "entites", labelKey: "bible.tab.entities", topic: "bible.entity" },
  { key: "matrice", labelKey: "bible.tab.address", topic: "bible.address" },
  { key: "relations", labelKey: "bible.tab.relations", topic: "bible.relations" },
  { key: "style", labelKey: "bible.tab.style", topic: "bible.style" },
];

export function BiblePage() {
  const { workId = "" } = useParams();
  const { hasRole } = useAuth();
  const canEdit = hasRole("editor");
  const { t, label } = useI18n();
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
    return <p className="text-slate-500 dark:text-slate-400">{t("bible.loading")}</p>;
  }
  if (bible.isError || !bible.data) {
    return (
      <ErrorNote hint={t("bible.error.prepass_hint")}>
        {t("bible.error.not_found")}
      </ErrorNote>
    );
  }

  const entities = bible.data.entities.filter(
    (e) => typeFilter === "all" || e.type === typeFilter,
  );
  const selected = bible.data.entities.find((e) => e.id === selectedId) ?? null;

  return (
    <section>
      <div className="mb-4 flex items-center gap-3">
        <h1 className="text-2xl font-semibold">{t("bible.title")}</h1>
        <span className="text-sm text-slate-500 dark:text-slate-400">
          {t("bible.meta", {
            work_id: bible.data.work_id,
            version: bible.data.version,
            count: bible.data.entities.length,
          })}
        </span>
        <Link className="ml-auto text-sm text-blue-700 hover:underline dark:text-blue-400" to={`/works/${workId}`}>
          {t("bible.back_to_work")}
        </Link>
      </div>

      <HelpNote topic="bible" className="mb-4">
        <p>{t("bible.intro")}</p>
      </HelpNote>

      <div className="mb-4 flex flex-wrap items-center gap-2">
        {TABS.map(({ key, labelKey, topic }) => (
          <button
            key={key}
            className={`rounded px-3 py-1.5 text-sm ${
              tab === key
                ? "bg-slate-900 text-white dark:bg-slate-100 dark:text-slate-900"
                : "border border-slate-300 hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
            }`}
            onClick={() => setTab(key)}
          >
            {t(labelKey)}
            <HelpTip topic={topic} />
          </button>
        ))}
      </div>

      {tab === "entites" && (
        <>
          <div className="mb-4 flex items-center gap-2">
            <label className="text-sm">
              {t("bible.filter.type")}
              <HelpTip topic="bible.entity" />
              <select
                className="ml-2 rounded border border-slate-300 px-2 py-1 dark:border-slate-700"
                value={typeFilter}
                onChange={(e) => setTypeFilter(e.target.value)}
              >
                <option value="all">{t("bible.filter.all")}</option>
                {TYPES.map((typ) => (
                  <option key={typ} value={typ}>
                    {TYPE_LABEL[typ] ? label(TYPE_LABEL[typ]) : typ}
                  </option>
                ))}
              </select>
            </label>
          </div>

          <div className="grid gap-4 lg:grid-cols-2">
            <div className="rounded bg-white p-4 shadow dark:bg-slate-900">
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="border-b border-slate-200 text-left text-slate-500 dark:border-slate-800 dark:text-slate-400">
                      <th className="p-2">{t("bible.col.entity")}</th>
                      <th className="p-2">{t("bible.col.type")}</th>
                      <th className="p-2">{t("bible.col.frequency")}</th>
                      <th className="p-2">{t("bible.col.first_appearance")}</th>
                      <th className="p-2">{t("bible.col.decision")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {entities.map((e) => (
                      <tr
                        key={e.id}
                        className={`cursor-pointer border-b border-slate-100 hover:bg-slate-50 dark:border-slate-800 dark:hover:bg-slate-800 ${
                          e.id === selectedId ? "bg-blue-50 dark:bg-blue-950" : ""
                        }`}
                        onClick={() => setSelectedId(e.id)}
                      >
                        <td className="p-2">{e.canonical_form}</td>
                        <td className="p-2">
                          {TYPE_LABEL[e.type] ? label(TYPE_LABEL[e.type]) : e.type}
                        </td>
                        <td className="p-2">{e.frequency}</td>
                        <td className="p-2">{e.first_chapter ?? "—"}</td>
                        <td className="p-2">
                          {e.current_decision
                            ? `v${e.current_decision.version} · ${e.current_decision.target_form}`
                            : "—"}
                        </td>
                      </tr>
                    ))}
                    {entities.length === 0 && (
                      <tr>
                        <td colSpan={5} className="p-4 text-center text-slate-500 dark:text-slate-400">
                          {t("bible.empty.type")}
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            </div>
            {selected ? (
              <EntityEditor
                workId={workId}
                entity={selected}
                detail={detail.data}
                canEdit={canEdit}
              />
            ) : (
              <div className="rounded border border-dashed border-slate-300 p-6 text-slate-500 dark:border-slate-700 dark:text-slate-400">
                {t("bible.empty.select")}
              </div>
            )}
          </div>
        </>
      )}

      {tab === "matrice" && (
        <div className="rounded bg-white p-4 shadow dark:bg-slate-900">
          <AddressMatrixPanel
            workId={workId}
            rules={bible.data.address_rules}
            entities={bible.data.entities}
            canEdit={canEdit}
          />
        </div>
      )}
      {tab === "relations" && (
        <div className="rounded bg-white p-4 shadow dark:bg-slate-900">
          <RelationsPanel
            workId={workId}
            relations={bible.data.relations}
            entities={bible.data.entities}
            canEdit={canEdit}
          />
        </div>
      )}
      {tab === "style" && (
        <div className="rounded bg-white p-4 shadow dark:bg-slate-900">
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
