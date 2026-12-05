/** Éditeur de bible (lexique) : entités, décisions de terminologie, annexes. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  api,
  workQueryKey,
  type BibleData,
  type BibleEntity,
  type BibleEntityDetail,
  type Impact,
  type Job,
  type JobConflict,
  type ProposalsApplyResult,
  type RenamePreview,
  type Synonyms,
} from "../api";
import { useAuth } from "../auth";
import { WorkLayout } from "../components/WorkLayout";
import { ErrorNote, HelpField, HelpNote, HelpTip, useConfirm } from "../help";
import { useI18n } from "../i18n";
import {
  AddressMatrixPanel,
  AliasPanel,
  FactPanel,
  RelationsPanel,
  StylePanel,
  auteurLabel,
} from "./BibleFamilies";
import { createJobRequest, jobActionRequest } from "./jobRequests";
import {
  Button,
  Checkbox,
  Chip,
  Panel,
  Select,
  Table,
  Tabs,
  TD,
  TextArea,
  TextInput,
  TH,
  TR,
  TEmpty,
  Toolbar,
} from "../ui";

const TYPES = ["character", "place", "faction", "item", "technique", "title"];

/** Filtre « décision » (N6) : non décidées, stratégie `keep`, ou auteur. */
const DECISION_FILTERS = [
  "all",
  "undecided",
  "keep",
  "namer",
  "council",
  "human",
  "inherited",
  "nomenclature",
] as const;

const GENDER_FILTERS = ["all", "masculine", "feminine", "neuter", "plural", "unknown"] as const;

/**
 * Columns wrap by content instead of being pinned or width-constrained: the
 * decision chip (version + target) breaks onto several lines, and the table
 * fits the content column without horizontal overflow on common widths.
 */
const WRAP_HEADER_CLASS = "whitespace-normal break-words";
const DECISION_HEADER_CLASS = WRAP_HEADER_CLASS;
const DECISION_CELL_CLASS = "whitespace-normal break-words";

export const TYPE_LABEL: Record<string, string> = {
  character: "type.character",
  place: "type.place",
  faction: "type.faction",
  item: "type.item",
  technique: "type.technique",
  title: "type.title",
};

interface DecisionForm {
  target_form: string;
  strategie: string;
  justification: string;
  valid_from_chapter: string;
  valid_to_chapter: string;
  invalidate: boolean;
  reason: string;
}

export function EntityEditor({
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

  // C-5 : le genre est une décision humaine (append-only, jamais re-tranchée).
  const saveGender = useMutation({
    mutationFn: (gender: string | null) =>
      api(`/works/${workId}/bible/entities/${entity.id}/gender`, {
        method: "PATCH",
        body: JSON.stringify({ gender, from_chapter: null, invalidate: true }),
      }),
    onSuccess: () => {
      setError(null);
      invalidate();
    },
    onError,
  });

  return (
    <Panel
      title={
        <span className="flex flex-wrap items-center gap-2">
          <span className="text-base">{entity.canonical_form}</span>
          <Chip>{TYPE_LABEL[entity.type] ? label(TYPE_LABEL[entity.type]) : entity.type}</Chip>
          <Chip tone="accent">v{expectedVersion}</Chip>
          <Chip tone="neutral">
            {entity.current_decision?.auteur ?? t("bible.entity.no_decision")}
          </Chip>
          {entity.current_decision?.confidence != null && (
            <Chip tone="neutral">
              {t("bible.confidence.value", {
                confidence: entity.current_decision.confidence.toFixed(2),
              })}
            </Chip>
          )}
        </span>
      }
      description={
        <span>
          <span className="ui-mono">{entity.id}</span>
          {" · "}
          {t("bible.entity.aliases", {
            aliases: entity.aliases.map((a) => a.alias_form).join(", ") || "—",
          })}
          {detail?.facts?.length
            ? ` · ${t("bible.entity.facts", { count: detail.facts.length })}`
            : ""}
        </span>
      }
    >
      {error && (
        <ErrorNote className="mb-3" hint={t("bible.error.check_field")}>
          {error}
        </ErrorNote>
      )}

      <div className="grid gap-5 lg:grid-cols-2">
        <div className="space-y-3.5">
          <HelpField
            topic="bible.gender"
            label={t("bible.entity.gender.label")}
            hint={t("bible.entity.gender.hint")}
          >
            <Select
              className="mt-1"
              value={entity.gender ?? ""}
              disabled={!canEdit || saveGender.isPending}
              onChange={(e) =>
                saveGender.mutate(e.target.value === "" ? null : e.target.value)
              }
            >
              <option value="">{t("bible.entity.gender.unknown")}</option>
              <option value="feminine">{t("bible.entity.gender.feminine")}</option>
              <option value="masculine">{t("bible.entity.gender.masculine")}</option>
              <option value="neuter">{t("bible.entity.gender.neuter")}</option>
              <option value="plural">{t("bible.entity.gender.plural")}</option>
            </Select>
          </HelpField>
          <HelpField
            topic="bible.targetForm"
            label={t("bible.entity.target_form.label")}
            hint={t("bible.entity.target_form.hint")}
          >
            <TextInput
              className="mt-1"
              value={form.target_form}
              onChange={(e) => setForm({ ...form, target_form: e.target.value })}
            />
          </HelpField>
          <HelpField
            topic="bible.strategy"
            label={t("bible.entity.strategy.label")}
            hint={t("bible.entity.strategy.hint")}
          >
            <TextInput
              className="mt-1"
              value={form.strategie}
              onChange={(e) => setForm({ ...form, strategie: e.target.value })}
            />
          </HelpField>
          <HelpField
            topic="bible.justification"
            label={t("bible.entity.justification.label")}
            hint={t("bible.entity.justification.hint")}
          >
            <TextArea
              className="mt-1 font-sans text-sm"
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
              <TextInput
                className="mt-1"
                value={form.valid_from_chapter}
                onChange={(e) => setForm({ ...form, valid_from_chapter: e.target.value })}
              />
            </HelpField>
            <HelpField
              topic="bible.bounds"
              label={t("bible.entity.to_chapter.label")}
              hint={t("bible.entity.to_chapter.hint")}
            >
              <TextInput
                className="mt-1"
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
            <TextInput
              className="mt-1"
              value={form.reason}
              onChange={(e) => setForm({ ...form, reason: e.target.value })}
            />
          </HelpField>
          {canEdit && (
            <Toolbar>
              <Button busy={preview.isPending} onClick={() => preview.mutate()}>
                {t("bible.entity.impact_preview")}
                <HelpTip topic="bible.impact" />
              </Button>
              <Button
                variant="primary"
                busy={save.isPending}
                onClick={() => save.mutate()}
              >
                {form.invalidate
                  ? t("bible.entity.save_with_invalidate")
                  : t("bible.entity.save_without_invalidate")}
                <HelpTip topic="bible.invalidate" />
              </Button>
              <Checkbox
                checked={form.invalidate}
                onChange={(e) => setForm({ ...form, invalidate: e.target.checked })}
                label={
                  <span>
                    {t("bible.entity.invalidate_checkbox")}
                    <HelpTip topic="bible.invalidate" />
                  </span>
                }
              />
            </Toolbar>
          )}
          {impact && (
            <HelpNote tone="warning" topic="bible.impact">
              {t("bible.entity.impact", {
                chapters: impact.chapter_count,
                segments: impact.segment_count,
              })}{" "}
              <span className="ui-mono text-[11px]">stale</span>
              {impact.stale_chapters.length > 0 &&
                ` ${t("bible.entity.impact_chapters", {
                  chapters: impact.stale_chapters.join(", "),
                })}`}
              .
            </HelpNote>
          )}
        </div>

        <div className="space-y-5">
          <div>
            <h3 className="mb-2 flex items-center gap-1 text-sm font-semibold text-ink">
              {t("bible.synonyms.title")}
              <HelpTip topic="bible.synonyms" />
            </h3>
            <HelpField
              topic="bible.synonyms"
              label={t("bible.synonyms.context.label")}
              hint={t("bible.synonyms.context.hint")}
            >
              <TextArea
                className="mt-1 font-sans text-sm"
                rows={3}
                placeholder={t("bible.synonyms.context.placeholder")}
                value={context}
                onChange={(e) => setContext(e.target.value)}
              />
            </HelpField>
            {canEdit && (
              <Button
                className="mt-2"
                busy={suggest.isPending}
                onClick={() => suggest.mutate()}
              >
                {suggest.isPending ? t("bible.synonyms.pending") : t("bible.synonyms.button")}
                <HelpTip topic="bible.synonyms" />
              </Button>
            )}
            {synonyms && (
              <ul className="mt-2.5 space-y-1.5">
                {synonyms.candidates.map((c) => (
                  <li
                    key={c.form}
                    className="flex items-start gap-2 rounded-control border border-line bg-surface-2 px-3 py-2"
                  >
                    <div>
                      <div className="text-sm font-medium text-ink">{c.form}</div>
                      <div className="text-xs text-ink-mute">{c.justification}</div>
                    </div>
                    {canEdit && (
                      <Button
                        size="sm"
                        className="ms-auto"
                        onClick={() => setForm({ ...form, target_form: c.form })}
                      >
                        {t("bible.synonyms.use")}
                      </Button>
                    )}
                  </li>
                ))}
                {synonyms.candidates.length === 0 && (
                  <li className="text-sm text-ink-mute">{t("bible.synonyms.empty")}</li>
                )}
              </ul>
            )}
          </div>

          <div>
            <h3 className="mb-2 flex items-center gap-1 text-sm font-semibold text-ink">
              {t("bible.history.title")}
              <HelpTip topic="bible.history" />
            </h3>
            <ol className="space-y-1.5">
              {(detail?.decision_history ?? []).map((v) => (
                <li
                  key={v.version}
                  className="rounded-control border border-line bg-surface-2 px-3 py-2"
                >
                  <div className="flex justify-between gap-2">
                    <span className="text-sm font-medium text-ink">
                      v{v.version} · {v.target_form}
                    </span>
                    <span className="text-xs text-ink-mute">{auteurLabel(t, v.auteur)}</span>
                  </div>
                  {v.justification && (
                    <div className="mt-0.5 text-xs text-ink-mute">{v.justification}</div>
                  )}
                </li>
              ))}
              {(detail?.decision_history ?? []).length === 0 && (
                <li className="text-sm text-ink-mute">{t("bible.history.empty")}</li>
              )}
            </ol>
            {(detail?.diffs ?? []).length > 0 && (
              <>
                <h3 className="mb-2 mt-4 flex items-center gap-1 text-sm font-semibold text-ink">
                  {t("bible.history.diffs_title")}
                  <HelpTip topic="bible.history" />
                </h3>
                <ul className="space-y-1.5">
                  {detail?.diffs.map((d) => (
                    <li
                      key={d.to_version}
                      className="rounded-control bg-surface-3 px-3 py-2 text-xs text-ink-soft"
                    >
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

      <div className="mt-5 grid gap-5 border-t border-line pt-5 lg:grid-cols-2">
        <AliasPanel workId={workId} entity={entity} canEdit={canEdit} />
        <FactPanel workId={workId} entity={entity} facts={detail?.facts ?? []} canEdit={canEdit} />
      </div>
    </Panel>
  );
}

type BibleTab = "entites" | "matrice" | "relations" | "style";

const TABS: { key: BibleTab; labelKey: string; topic: string; panelId: string }[] = [
  { key: "entites", labelKey: "bible.tab.entities", topic: "bible.entity", panelId: "bible-panel-entites" },
  { key: "matrice", labelKey: "bible.tab.address", topic: "bible.address", panelId: "bible-panel-matrice" },
  { key: "relations", labelKey: "bible.tab.relations", topic: "bible.relations", panelId: "bible-panel-relations" },
  { key: "style", labelKey: "bible.tab.style", topic: "bible.style", panelId: "bible-panel-style" },
];

export function BiblePage() {
  const { workId = "" } = useParams();
  const { hasRole } = useAuth();
  const canEdit = hasRole("editor");
  const { t, label } = useI18n();
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const navigate = useNavigate();
  const [typeFilter, setTypeFilter] = useState("all");
  const [decisionFilter, setDecisionFilter] = useState<(typeof DECISION_FILTERS)[number]>("all");
  const [genderFilter, setGenderFilter] = useState<(typeof GENDER_FILTERS)[number]>("all");
  const [confidenceSort, setConfidenceSort] = useState<"none" | "asc" | "desc">("none");
  const [tab, setTab] = useState<BibleTab>("entites");
  const [massBusy, setMassBusy] = useState(false);
  const [massNote, setMassNote] = useState<string | null>(null);
  const [massJobStarted, setMassJobStarted] = useState(false);
  const [massError, setMassError] = useState<string | null>(null);

  const bible = useQuery({
    queryKey: ["bible", workId],
    queryFn: () => api<BibleData>(`/works/${workId}/bible`),
  });

  if (bible.isLoading) {
    return (
      <WorkLayout>
        <p className="text-sm text-ink-mute">{t("bible.loading")}</p>
      </WorkLayout>
    );
  }
  if (bible.isError || !bible.data) {
    return (
      <WorkLayout>
        <ErrorNote hint={t("bible.error.prepass_hint")}>{t("bible.error.not_found")}</ErrorNote>
      </WorkLayout>
    );
  }

  /** Libellé d'étape pour les dialogues (le nommage n'est pas une carte du rail). */
  function stageLabelOf(stageKey: string): string {
    return stageKey === "rename" ? label("stage.rename") : label(`stage.${stageKey}`);
  }
  function conflictNames(conflicts: JobConflict[]): string {
    return conflicts.map((c) => stageLabelOf(c.stage)).join(", ");
  }
  const massErrorText = (err: unknown) =>
    err instanceof Error ? err.message : t("bible.error.generic");

  /** Ratifie les propositions du namer : v+1 `human`, formes inchangées (N6). */
  async function applyProposals() {
    setMassError(null);
    setMassNote(null);
    setMassJobStarted(false);
    setMassBusy(true);
    try {
      const preview = await api<RenamePreview>(`/works/${workId}/bible/proposals`);
      if (preview.selected === 0) {
        setMassNote(t("bible.naming.no_proposals"));
        return;
      }
      const ok = await confirm({
        title: t("bible.naming.apply_confirm_title", { count: preview.selected }),
        message: t("bible.naming.apply_confirm_message"),
        topic: "bible.naming",
        consequences: [
          t("bible.naming.apply_consequence_1", { count: preview.selected }),
          t("bible.naming.apply_consequence_2", {
            chapters: preview.chapter_count,
            segments: preview.segment_count,
          }),
        ],
        confirmLabel: t("bible.naming.apply"),
      });
      if (!ok) {
        return;
      }
      const result = await api<ProposalsApplyResult>(
        `/works/${workId}/bible/proposals/apply`,
        {
          method: "POST",
          body: JSON.stringify({
            invalidate: true,
            // Verrou ancré sur l'aperçu : seules les versions prévisualisées
            // peuvent être ratifiées — une proposition apparue ou changée
            // depuis est écartée par le serveur (skipped), jamais gelée à
            // l'insu du relecteur.
            expected_versions: Object.fromEntries(
              preview.entities.map((e) => [e.entity_id, e.version]),
            ),
          }),
        },
      );
      setMassNote(
        t("bible.naming.apply_done", {
          applied: result.applied,
          skipped: result.skipped,
          chapters: result.impact?.chapter_count ?? 0,
          segments: result.impact?.segment_count ?? 0,
        }),
      );
      void queryClient.invalidateQueries({ queryKey: ["bible", workId] });
      void queryClient.invalidateQueries({ queryKey: ["bible-entity", workId] });
      void queryClient.invalidateQueries({ queryKey: workQueryKey(workId) });
    } catch (err) {
      setMassError(massErrorText(err));
    } finally {
      setMassBusy(false);
    }
  }

  /** Lance le job `rename` (N7 identité, N6 non décidées) avec reprise de conflits. */
  async function launchRename(scope: "identity" | "undecided") {
    setMassError(null);
    setMassNote(null);
    setMassJobStarted(false);
    setMassBusy(true);
    try {
      const preview = await api<RenamePreview>(
        `/works/${workId}/bible/rename-preview?scope=${scope}`,
      );
      if (preview.selected === 0) {
        setMassNote(
          scope === "undecided"
            ? t("bible.naming.none_undecided")
            : t("bible.naming.none_identity"),
        );
        return;
      }
      const conflicts = await api<JobConflict[]>(
        `/works/${workId}/jobs/conflicts?stage=rename`,
      );
      const external = conflicts.filter((c) => !c.hard_stoppable);
      if (external.length > 0) {
        // Job CLI en cours : arrêt coopératif, sans relance (même dialogue que la fiche œuvre).
        const toStop = external.filter((c) => c.status !== "stopping");
        const ok = await confirm({
          title: t("work.confirm.external_title", { running: conflictNames(external) }),
          message: t("work.confirm.external_message"),
          topic: "job",
          consequences: [
            ...toStop.map((c) =>
              t("work.confirm.external_consequence_1", {
                running: stageLabelOf(c.stage),
                job: c.id,
              }),
            ),
            t("work.confirm.external_consequence_2", { stage: stageLabelOf("rename") }),
          ],
          confirmLabel:
            toStop.length > 0 ? t("work.confirm.external_stop") : t("work.confirm.external_ack"),
          danger: toStop.length > 0,
        });
        if (ok) {
          for (const c of toStop) {
            const request = jobActionRequest({ jobId: c.id, action: "stop" });
            await api(request.path, request.options);
          }
        }
        return;
      }
      const takeover = conflicts.length > 0;
      const consequences = [
        t(
          scope === "undecided"
            ? "bible.naming.consequence_undecided_1"
            : "bible.naming.consequence_identity_1",
          { count: preview.selected },
        ),
        t("bible.naming.consequence_2", {
          chapters: preview.chapter_count,
          segments: preview.segment_count,
        }),
      ];
      if (takeover) {
        for (const c of conflicts) {
          consequences.push(
            t("work.confirm.stop_launch_consequence_1", { running: stageLabelOf(c.stage) }),
          );
        }
        consequences.push(t("work.confirm.stop_launch_consequence_2"));
        consequences.push(
          t("work.confirm.stop_launch_consequence_3", { stage: stageLabelOf("rename") }),
        );
      }
      const ok = await confirm({
        title: takeover
          ? t("work.confirm.stop_launch_title", {
              running: conflictNames(conflicts),
              stage: stageLabelOf("rename"),
            })
          : t(
              scope === "undecided"
                ? "bible.naming.confirm_undecided_title"
                : "bible.naming.confirm_identity_title",
              { count: preview.selected },
            ),
        message:
          scope === "undecided"
            ? t("bible.naming.confirm_undecided_message")
            : t("bible.naming.confirm_identity_message"),
        topic: "bible.naming",
        consequences,
        confirmLabel: takeover ? t("work.confirm.stop_launch") : t("bible.naming.launch"),
        danger: takeover,
      });
      if (!ok) {
        return;
      }
      const request = createJobRequest(workId, {
        stage: "rename",
        params: { invalidate: true, scope },
        stopActive: takeover,
        stopJobIds: takeover ? conflicts.map((c) => c.id) : undefined,
      });
      await api<Job>(request.path, request.options);
      setMassNote(t("bible.naming.job_started"));
      setMassJobStarted(true);
      void queryClient.invalidateQueries({ queryKey: workQueryKey(workId) });
    } catch (err) {
      setMassError(massErrorText(err));
    } finally {
      setMassBusy(false);
    }
  }

  const undecidedCount = bible.data.entities.filter(
    (e) => e.current_decision === null,
  ).length;
  // C-5 : entités sans genre décidé — jamais devinées.
  const unknownGenderCount = bible.data.unknown_gender_count;

  const entitiesAll = bible.data.entities;

  const normalizeGender = (gender: string | null): string =>
    gender === null || gender === "" || gender === "unknown" ? "unknown" : gender;

  const matchesDecisionValue = (e: BibleEntity, value: string) => {
    const d = e.current_decision;
    switch (value) {
      case "all":
        return true;
      case "undecided":
        return d === null;
      case "keep":
        return d?.strategie?.includes("keep") ?? false;
      default:
        return d?.auteur === value;
    }
  };

  const typeCounts = new Map<string, number>();
  const genderCounts = new Map<string, number>();
  for (const e of entitiesAll) {
    typeCounts.set(e.type, (typeCounts.get(e.type) ?? 0) + 1);
    const g = normalizeGender(e.gender);
    genderCounts.set(g, (genderCounts.get(g) ?? 0) + 1);
  }
  const countIn = (counts: Map<string, number>, value: string) =>
    value === "all" ? entitiesAll.length : (counts.get(value) ?? 0);
  const decisionCount = (value: string) =>
    entitiesAll.filter((e) => matchesDecisionValue(e, value)).length;
  const optionLabel = (text: string, count: number) =>
    t("bible.filter.option", { label: text, count });

  let entities = entitiesAll.filter(
    (e) =>
      (typeFilter === "all" || e.type === typeFilter) &&
      matchesDecisionValue(e, decisionFilter) &&
      (genderFilter === "all" || normalizeGender(e.gender) === genderFilter),
  );
  if (confidenceSort !== "none") {
    // Tri croissant par défaut (les propositions les plus fragiles d'abord) ;
    // les confiances inconnues (décision non namer) restent en fin de liste.
    const order = confidenceSort === "asc" ? 1 : -1;
    entities = [...entities].sort((a, b) => {
      const ca = a.current_decision?.confidence ?? Number.POSITIVE_INFINITY;
      const cb = b.current_decision?.confidence ?? Number.POSITIVE_INFINITY;
      return order * (ca - cb);
    });
  }

  return (
    <WorkLayout>
      <p className="mb-4 text-sm text-ink-soft">
        {t("bible.meta", {
          work_id: bible.data.work_id,
          version: bible.data.version,
          count: bible.data.entities.length,
        })}
      </p>

      <HelpNote topic="bible" className="mb-5">
        <p>{t("bible.intro")}</p>
      </HelpNote>

      <div className="mb-5">
        <HelpNote tone={undecidedCount > 0 ? "warning" : "info"} topic="bible.naming">
          <span className="flex flex-wrap items-center gap-2">
            {undecidedCount > 0
              ? t("bible.undecided.count", { count: undecidedCount })
              : t("bible.undecided.none")}
          </span>
        </HelpNote>
      </div>

      <div className="mb-5">
        <HelpNote tone={unknownGenderCount > 0 ? "warning" : "info"} topic="bible.gender">
          <span className="flex flex-wrap items-center gap-2">
            {unknownGenderCount > 0
              ? t("bible.gender.unknown_count", { count: unknownGenderCount })
              : t("bible.gender.none_unknown")}
          </span>
        </HelpNote>
      </div>

      <Tabs
        className="mb-5"
        value={tab}
        onChange={(key) => setTab(key as BibleTab)}
        items={TABS.map(({ key, labelKey, panelId }) => ({
          key,
          panelId,
          label: (
            <span className="flex items-center gap-1">
              {t(labelKey)}
              <HelpTip topic={TABS.find((x) => x.key === key)?.topic ?? "bible"} />
            </span>
          ),
        }))}
      />

      {tab === "entites" && (
        <div role="tabpanel" id="bible-panel-entites" aria-labelledby="bible-panel-entites-tab" tabIndex={0}>
          <Toolbar className="mb-4">
            <label className="flex items-center gap-2 text-sm text-ink-soft">
              <span className="flex items-center gap-1">
                {t("bible.filter.type")}
                <HelpTip topic="bible.entity" />
              </span>
              <Select
                className="w-44"
                value={typeFilter}
                aria-label={t("bible.filter.type")}
                onChange={(e) => setTypeFilter(e.target.value)}
              >
                <option value="all">
                  {optionLabel(t("bible.filter.all"), countIn(typeCounts, "all"))}
                </option>
                {TYPES.map((typ) => (
                  <option key={typ} value={typ}>
                    {optionLabel(
                      TYPE_LABEL[typ] ? label(TYPE_LABEL[typ]) : typ,
                      countIn(typeCounts, typ),
                    )}
                  </option>
                ))}
              </Select>
            </label>
            <label className="flex items-center gap-2 text-sm text-ink-soft">
              <span className="flex items-center gap-1">
                {t("bible.filter.decision")}
                <HelpTip topic="bible.naming" />
              </span>
              <Select
                className="w-44"
                value={decisionFilter}
                aria-label={t("bible.filter.decision")}
                onChange={(e) =>
                  setDecisionFilter(e.target.value as (typeof DECISION_FILTERS)[number])
                }
              >
                {DECISION_FILTERS.map((value) => (
                  <option key={value} value={value}>
                    {optionLabel(t(`bible.filter.decision.${value}`), decisionCount(value))}
                  </option>
                ))}
              </Select>
            </label>
            <label className="flex items-center gap-2 text-sm text-ink-soft">
              <span className="flex items-center gap-1">
                {t("bible.filter.gender")}
                <HelpTip topic="bible.gender" />
              </span>
              <Select
                className="w-44"
                value={genderFilter}
                aria-label={t("bible.filter.gender")}
                onChange={(e) =>
                  setGenderFilter(e.target.value as (typeof GENDER_FILTERS)[number])
                }
              >
                {GENDER_FILTERS.map((value) => (
                  <option key={value} value={value}>
                    {optionLabel(
                      value === "all"
                        ? t("bible.filter.all")
                        : t(`bible.entity.gender.${value}`),
                      countIn(genderCounts, value),
                    )}
                  </option>
                ))}
              </Select>
            </label>
            {canEdit && (
              <>
                <Button className="ms-auto" busy={massBusy} onClick={() => void applyProposals()}>
                  {t("bible.naming.apply")}
                  <HelpTip topic="bible.naming" />
                </Button>
                <Button busy={massBusy} onClick={() => void launchRename("undecided")}>
                  {t("bible.naming.rename_undecided")}
                  <HelpTip topic="bible.naming" />
                </Button>
                <Button busy={massBusy} onClick={() => void launchRename("identity")}>
                  {t("bible.naming.rename_identity")}
                  <HelpTip topic="bible.naming" />
                </Button>
              </>
            )}
          </Toolbar>

          {massError && (
            <ErrorNote className="mb-4" hint={t("bible.error.check_field")}>
              {massError}
            </ErrorNote>
          )}
          {massNote && (
            <HelpNote tone="success" topic="bible.naming" className="mb-4">
              <span className="flex flex-wrap items-center gap-2">
                {massNote}
                {massJobStarted && (
                  <Link className="underline" to={`/works/${workId}`}>
                    {t("bible.naming.follow")}
                  </Link>
                )}
              </span>
            </HelpNote>
          )}

          <Panel padded={false}>
            <Table>
                <thead>
                  <tr>
                    <TH className={WRAP_HEADER_CLASS}>{t("bible.col.entity")}</TH>
                    <TH className={WRAP_HEADER_CLASS}>{t("bible.col.type")}</TH>
                    {/* Every column stays visible: the layout is driven by
                        content wrapping, not by hidden columns or forced
                        widths. */}
                    <TH>{t("bible.col.frequency")}</TH>
                    <TH>{t("bible.col.first_appearance")}</TH>
                    <TH>{t("bible.col.strategy")}</TH>
                    <TH>
                      <button
                        type="button"
                        className="inline-flex items-center gap-1"
                        onClick={() =>
                          setConfidenceSort((s) =>
                            s === "none" ? "asc" : s === "asc" ? "desc" : "none",
                          )
                        }
                      >
                        {t("bible.col.confidence")}
                        {confidenceSort === "asc" && <span aria-hidden>↑</span>}
                        {confidenceSort === "desc" && <span aria-hidden>↓</span>}
                      </button>
                    </TH>
                    <TH className={DECISION_HEADER_CLASS}>{t("bible.col.decision")}</TH>
                  </tr>
                </thead>
                <tbody>
                  {entities.map((e) => (
                    <TR
                      key={e.id}
                      className="group cursor-pointer"
                      onClick={() => navigate(`/works/${workId}/bible/${e.id}`)}
                    >
                        <TD className="whitespace-normal break-words font-medium">
                          <Link
                            className="underline-offset-2 hover:underline"
                            to={`/works/${workId}/bible/${e.id}`}
                            onClick={(event) => event.stopPropagation()}
                          >
                            {e.canonical_form}
                          </Link>
                        </TD>
                        <TD className="whitespace-normal break-words text-xs text-ink-soft">
                          {TYPE_LABEL[e.type] ? label(TYPE_LABEL[e.type]) : e.type}
                        </TD>
                        <TD className="tabular-nums">{e.frequency}</TD>
                        <TD className="tabular-nums">{e.first_chapter ?? "—"}</TD>
                        <TD
                          className="max-w-40 truncate text-xs text-ink-soft"
                          title={e.current_decision?.strategie ?? undefined}
                        >
                          {e.current_decision?.strategie ?? "—"}
                        </TD>
                        <TD className="tabular-nums">
                          {e.current_decision?.confidence != null
                            ? e.current_decision.confidence.toFixed(2)
                            : "—"}
                        </TD>
                        <TD className={DECISION_CELL_CLASS}>
                          {e.current_decision ? (
                            <Chip
                              tone="accent"
                              className="max-w-full flex-wrap whitespace-normal break-words"
                            >
                              v{e.current_decision.version} · {e.current_decision.target_form}
                            </Chip>
                          ) : (
                            "—"
                          )}
                        </TD>
                    </TR>
                  ))}
                  {entities.length === 0 && (
                    <TEmpty colSpan={7}>{t("bible.empty.type")}</TEmpty>
                  )}
                </tbody>
              </Table>
          </Panel>
        </div>
      )}

      {tab === "matrice" && (
        <div role="tabpanel" id="bible-panel-matrice" aria-labelledby="bible-panel-matrice-tab" tabIndex={0}>
        <Panel>
          <AddressMatrixPanel
            workId={workId}
            rules={bible.data.address_rules}
            entities={bible.data.entities}
            canEdit={canEdit}
          />
        </Panel>
        </div>
      )}
      {tab === "relations" && (
        <div role="tabpanel" id="bible-panel-relations" aria-labelledby="bible-panel-relations-tab" tabIndex={0}>
        <Panel>
          <RelationsPanel
            workId={workId}
            relations={bible.data.relations}
            entities={bible.data.entities}
            canEdit={canEdit}
          />
        </Panel>
        </div>
      )}
      {tab === "style" && (
        <div role="tabpanel" id="bible-panel-style" aria-labelledby="bible-panel-style-tab" tabIndex={0}>
        <Panel>
          <StylePanel
            workId={workId}
            styleGuide={bible.data.style_guide}
            styleVersion={bible.data.style_version}
            canEdit={canEdit}
          />
        </Panel>
        </div>
      )}
    </WorkLayout>
  );
}
