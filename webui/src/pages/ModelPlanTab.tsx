/** Slot-driven model plan (Models admin space).
 *
 * The operator designates **one model per slot**; the system propagates that model to the
 * roles of the slot. No preset and no automatic derivation: a new plan
 * is empty. Save (PUT) is inert; apply (POST) writes the roles and
 * invalidates the cache of the roles that change. Per-role overrides are an
 * escape hatch: an overridden role is ignored by the application.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import {
  api,
  type LlmBackendInfo,
  type LlmCatalog,
  type LlmCatalogModel,
  type LlmRoleImpact,
  type ModelPlan,
  type ModelPlanApply,
  type ModelPlanInput,
  type ModelPlanRole,
  type ModelPlanSelection,
  type ModelPlanSlot,
  type ModelPlanWarning,
  type ReasoningCompatibility,
} from "../api";
import { useConfirm, HelpNote } from "../help";
import { useI18n } from "../i18n";
import { boundKind, reasoningCompatibility } from "./modelReasoning";
import {
  Button,
  Checkbox,
  Chip,
  Collapsible,
  Field,
  Panel,
  Select,
  Table,
  TD,
  TH,
  TR,
  TEmpty,
  Toolbar,
} from "../ui";

const PLAN_QUERY_KEY = ["model-plan"];

function choiceValue(selection: ModelPlanSelection | null): string {
  return selection ? `${selection.backend_id}:${selection.model}` : "";
}

function decodeChoice(value: string): ModelPlanSelection | null {
  if (!value) return null;
  const split = value.indexOf(":");
  return {
    backend_id: value.slice(0, split),
    model: value.slice(split + 1),
    thinking: null,
  };
}

/** Tri-state `thinking` of a selection: inherit / on / off. */
type ThinkingChoice = "inherit" | "on" | "off";

function thinkingValue(selection: ModelPlanSelection | null): ThinkingChoice {
  if (!selection || selection.thinking === null) return "inherit";
  return selection.thinking ? "on" : "off";
}

function decodeThinking(value: string): boolean | null {
  if (value === "on") return true;
  if (value === "off") return false;
  return null;
}

/** Projected body, identical for the preview and the PUT (stable preview key). */
function planBody(
  plan: ModelPlan,
  selections: Record<string, ModelPlanSelection | null>,
  overrides: Record<string, boolean>,
): ModelPlanInput {
  return {
    slots: Object.fromEntries(
      plan.slots.map((slot) => [slot.id, selections[slot.id] ?? null]),
    ),
    overrides: Object.fromEntries(
      Object.entries(overrides)
        .filter(([, value]) => value)
        .sort(([left], [right]) => left.localeCompare(right)),
    ),
  };
}

function compatibilityTone(compat: ReasoningCompatibility): "ok" | "warn" | "danger" {
  const kind = boundKind(compat);
  if (kind === "hard") return "ok";
  if (kind === "indicative" || kind === "on_off") return "warn";
  return "danger";
}

function compatibilityBadgeKey(compat: ReasoningCompatibility): string {
  const kind = boundKind(compat);
  if (kind === "hard") return "models.models.compat.badge_hard";
  if (kind === "indicative") return "models.models.compat.badge_indicative";
  if (kind === "on_off") return "models.models.compat.badge_on_off";
  return "models.models.compat.badge_incompatible";
}

export function ModelPlanTab({
  canWrite,
  onError,
  onOpenRoles,
}: {
  canWrite: boolean;
  onError: (message: string | null) => void;
  onOpenRoles: () => void;
}) {
  const { t, label } = useI18n();
  const queryClient = useQueryClient();
  const confirm = useConfirm();

  const plan = useQuery({
    queryKey: PLAN_QUERY_KEY,
    queryFn: () => api<ModelPlan>("/llm/model-plan"),
  });
  const backends = useQuery({
    queryKey: ["llm-backends"],
    queryFn: () => api<LlmBackendInfo[]>("/llm/backends"),
  });
  const catalog = useQuery({
    queryKey: ["llm-catalog"],
    queryFn: () => api<LlmCatalog>("/llm/catalog"),
  });

  /** Local selection, initialized from the persisted plan (empty at start). */
  const [selections, setSelections] = useState<Record<string, ModelPlanSelection | null>>({});
  const [overrides, setOverrides] = useState<Record<string, boolean>>({});
  const [dirty, setDirty] = useState(false);
  const [saved, setSaved] = useState(false);
  const [applyResult, setApplyResult] = useState<ModelPlanApply | null>(null);
  // **Non-persistent** preview of the projected plan: source of truth of the
  // "live" warnings (family, toggle, projected role conflicts) as long
  // as the changes are not saved. The body signature prevents
  // displaying the preview of a previous choice during the debounce.
  const [previewState, setPreviewState] = useState<{
    signature: string;
    view: ModelPlan;
  } | null>(null);
  // Request sequence: a late response from an old choice is ignored.
  const previewSeq = useRef(0);
  // Impact pre-flight errors (one per refused role), displayed near the
  // Apply button: the page banner is far away and does not always name the role.
  const [preflightErrors, setPreflightErrors] = useState<string[]>([]);

  // The persisted plan is the reference: a refetch (after save/apply) brings the
  // local selections up to date. Local changes do not trigger a
  // request, so the effect only runs on a real data change.
  useEffect(() => {
    if (!plan.data) return;
    const next: Record<string, ModelPlanSelection | null> = {};
    for (const slot of plan.data.slots) {
      next[slot.id] = slot.selected
        ? {
            backend_id: slot.selected.backend_id,
            model: slot.selected.model,
            thinking: slot.selected.thinking ?? null,
          }
        : null;
    }
    setSelections(next);
    setOverrides({ ...plan.data.overrides });
    setDirty(false);
    // A refetch of the plan (external edit, save, apply) invalidates an old pre-flight.
    setPreflightErrors([]);
  }, [plan.data]);

  // Live preview, short debounce: any modified selection / override is
  // projected by the backend **without writing**. The backend remains the source of
  // truth of the projected conflicts; the sequence ignores stale responses.
  useEffect(() => {
    if (!plan.data) return;
    if (!dirty) {
      previewSeq.current += 1;
      setPreviewState(null);
      return;
    }
    const body = planBody(plan.data, selections, overrides);
    const signature = JSON.stringify(body);
    const requestId = previewSeq.current + 1;
    previewSeq.current = requestId;
    const timer = setTimeout(() => {
      void api<ModelPlan>("/llm/model-plan/preview", {
        method: "POST",
        body: JSON.stringify(body),
      })
        .then((data) => {
          if (previewSeq.current === requestId) {
            setPreviewState({ signature, view: data });
          }
        })
        .catch((err) => {
          if (previewSeq.current === requestId) {
            onError(err instanceof Error ? err.message : t("models.error"));
          }
        });
    }, 400);
    return () => clearTimeout(timer);
  }, [dirty, selections, overrides, plan.data]);

  const invalidateAfterApply = () => {
    void queryClient.invalidateQueries({ queryKey: PLAN_QUERY_KEY });
    void queryClient.invalidateQueries({ queryKey: ["llm-roles"] });
    void queryClient.invalidateQueries({ queryKey: ["llm-config"] });
  };

  const save = useMutation({
    mutationFn: (body: ModelPlanInput) =>
      api<ModelPlan>("/llm/model-plan", {
        method: "PUT",
        body: JSON.stringify(body),
      }),
    onSuccess: (data) => {
      queryClient.setQueryData(PLAN_QUERY_KEY, data);
      setDirty(false);
      setSaved(true);
      setPreflightErrors([]);
      onError(null);
    },
    onError: (err) => onError(err instanceof Error ? err.message : t("models.error")),
  });

  const apply = useMutation({
    mutationFn: () => api<ModelPlanApply>("/llm/model-plan/apply", { method: "POST" }),
    onSuccess: (data) => {
      setApplyResult(data);
      setSaved(false);
      setPreflightErrors([]);
      onError(null);
      invalidateAfterApply();
    },
    onError: (err) => onError(err instanceof Error ? err.message : t("models.error")),
  });

  const backendName = (id: string | null): string =>
    id ? (backends.data ?? []).find((backend) => backend.id === id)?.name ?? id : "-";

  const modelLabel = (backendId: string | null, model: string | null): string =>
    model ? `${backendName(backendId)} - ${model}` : t("models.plan.role.unassigned");

  const catalogModels: LlmCatalogModel[] = catalog.data?.models ?? [];
  // A model is selectable only on a known active backend. As long as the
  // backend list is not loaded, no filtering is applied (no false empty).
  const enabledBackendIds = backends.data
    ? new Set(backends.data.filter((backend) => backend.enabled).map((backend) => backend.id))
    : null;
  const selectableModels = enabledBackendIds
    ? catalogModels.filter((entry) => enabledBackendIds.has(entry.backend_id))
    : catalogModels;

  function catalogEntry(selection: ModelPlanSelection | null): LlmCatalogModel | undefined {
    if (!selection) return undefined;
    return selectableModels.find(
      (entry) =>
        entry.backend_id === selection.backend_id && entry.model_name === selection.model,
    );
  }

  function slotChoices(
    selection: ModelPlanSelection | null,
  ): { value: string; label: string; disabled?: boolean }[] {
    const choices: { value: string; label: string; disabled?: boolean }[] = selectableModels
      .map((entry) => ({
        value: `${entry.backend_id}:${entry.model_name}`,
        label: `${backendName(entry.backend_id)} - ${entry.model_name}`,
      }))
      .sort((a, b) => a.label.localeCompare(b.label));
    const current = choiceValue(selection);
    if (current && !choices.some((choice) => choice.value === current) && selection) {
      // Selection became unavailable: displayed so as not to lose the state,
      // but **not re-selectable**.
      choices.unshift({
        value: current,
        label: t("models.plan.unavailable_option", {
          label: `${backendName(selection.backend_id)} - ${selection.model}`,
        }),
        disabled: true,
      });
    }
    return choices;
  }

  function selectionInfo(slot: ModelPlanSlot): ModelPlanSelection | null {
    return selections[slot.id] ?? null;
  }

  function updateSelection(slotId: string, value: string) {
    const previous = selections[slotId];
    const decoded = decodeChoice(value);
    // Thinking is a setting independent of the model: changing model must
    // not silently reset an explicit On/Off.
    const next =
      decoded && previous ? { ...decoded, thinking: previous.thinking } : decoded;
    setSelections({ ...selections, [slotId]: next });
    setDirty(true);
    setSaved(false);
    setApplyResult(null);
    setPreflightErrors([]);
    onError(null);
  }

  function updateThinking(slotId: string, value: string) {
    const current = selections[slotId];
    if (!current) return;
    setSelections({
      ...selections,
      [slotId]: { ...current, thinking: decodeThinking(value) },
    });
    setDirty(true);
    setSaved(false);
    setApplyResult(null);
    setPreflightErrors([]);
    onError(null);
  }

  function updateOverride(role: string, checked: boolean) {
    setOverrides({ ...overrides, [role]: checked });
    setDirty(true);
    setSaved(false);
    setApplyResult(null);
    setPreflightErrors([]);
    onError(null);
  }

  function submitSave() {
    if (!plan.data) return;
    save.mutate(planBody(plan.data, selections, overrides));
  }

  async function submitApply() {
    if (!plan.data || dirty) return;
    onError(null);
    setPreflightErrors([]);
    // Pre-flight of the invalidation scope: the application writes the roles, so
    // an explicit confirmation is required as soon as a role actually changes.
    const targets = plan.data.roles.filter(
      (role) =>
        !role.overridden &&
        !role.matches_plan &&
        role.planned_backend_id !== null &&
        role.planned_model !== null,
    );
    // `allSettled`: a refused role must not hide the others nor cut the
    // diagnostic. Each failure is prefixed by the faulty role.
    const settled = await Promise.allSettled(
      targets.map((role) =>
        api<LlmRoleImpact>(
          `/llm/roles/${role.role}/impact?` +
            new URLSearchParams({
              backend_id: String(role.planned_backend_id),
              model: String(role.planned_model),
            }),
        ),
      ),
    );
    const impacts: LlmRoleImpact[] = [];
    const failures: string[] = [];
    settled.forEach((result, index) => {
      if (result.status === "fulfilled") {
        impacts.push(result.value);
        return;
      }
      const reason = result.reason;
      const message = reason instanceof Error ? reason.message : String(reason);
      failures.push(`${targets[index].role}: ${message}`);
    });
    if (failures.length > 0) {
      setPreflightErrors(failures);
      onError(failures.join(" · "));
      return;
    }
    const changed = impacts.filter((impact) => impact.changed);
    if (changed.length > 0) {
      const global = changed.some((impact) => impact.global_impact);
      const confirmed = await confirm({
        title: t("models.plan.apply_confirm_title"),
        message: t("models.plan.apply_confirm_message", { count: changed.length }),
        consequences: [
          ...(global ? [t("models.plan.apply_confirm_global")] : []),
          ...changed.map((impact) =>
            t("models.plan.impact_line", {
              role: impact.role,
              segments: impact.segments,
              chapters: impact.chapters,
            }),
          ),
        ],
        topic: "models.impact",
        confirmLabel: t("models.plan.apply_confirm_button"),
        danger: true,
      });
      if (!confirmed) return;
    }
    apply.mutate();
  }

  // `toggle` warning derived **locally** from the published profile: it displays
  // as soon as the selection is made, without waiting for the backend preview (400 ms). The backend remains
  // the source of truth; any duplicate is merged below.
  function localToggleWarnings(): ModelPlanWarning[] {
    const warnings: ModelPlanWarning[] = [];
    for (const slot of plan.data?.slots ?? []) {
      const selection = selections[slot.id];
      if (!selection) continue;
      // `thinking: off` is a hard bound: the "on/off only" warning
      // only concerns thinking left inherited or forced to ON.
      if (selection.thinking === false) continue;
      const entry = catalogEntry(selection);
      if (!entry) continue;
      const compat =
        entry.reasoning_compatibility ??
        reasoningCompatibility(entry.reasoning_options);
      if (boundKind(compat) !== "on_off") continue;
      warnings.push({
        code: "reasoning_toggle_unbounded",
        severity: "warning",
        slot_id: slot.id,
        role: null,
        message: t("models.plan.warning.toggle_unbounded_message", {
          slot: slot.id,
          model: selection.model,
        }),
        guidance: t("models.plan.warning.toggle_unbounded_guidance"),
      });
    }
    return warnings;
  }

  function mergeWarnings(
    base: ModelPlanWarning[],
    extra: ModelPlanWarning[],
  ): ModelPlanWarning[] {
    const seen = new Set<string>();
    const merged: ModelPlanWarning[] = [];
    for (const warning of [...base, ...extra]) {
      const key = `${warning.code}|${warning.slot_id ?? ""}|${warning.role ?? ""}`;
      if (seen.has(key)) continue;
      seen.add(key);
      merged.push(warning);
    }
    return merged;
  }

  // As long as the local plan is not saved, the preview (or its local
  // instantaneous fallback) prevails; once saved, the persisted view is enough.
  const previewSignature = plan.data
    ? JSON.stringify(planBody(plan.data, selections, overrides))
    : "";
  const previewView =
    dirty && previewState?.signature === previewSignature
      ? previewState.view
      : null;
  const activeWarnings: ModelPlanWarning[] = dirty
    ? mergeWarnings(previewView?.warnings ?? [], localToggleWarnings())
    : (plan.data?.warnings ?? []);
  // A `off` thinking is a hard bound: the "on/off only" warning
  // (emitted by the backend as soon as the profile is toggle, without looking at the
  // tri-state) no longer applies. It is hidden so as not to contradict the state.
  const thinkingOff = (slotId: string | null): boolean => {
    if (!slotId) return false;
    const local = selections[slotId];
    if (local) return local.thinking === false;
    const persisted = plan.data?.slots.find((slot) => slot.id === slotId)?.selected;
    return persisted?.thinking === false;
  };
  const visibleWarnings: ModelPlanWarning[] = activeWarnings.filter(
    (warning) =>
      !(warning.code === "reasoning_toggle_unbounded" && thinkingOff(warning.slot_id)),
  );
  const displayView: ModelPlan | null = previewView ?? plan.data ?? null;
  const warningsBySlot = (slotId: string): ModelPlanWarning[] =>
    visibleWarnings.filter((warning) => warning.slot_id === slotId);
  const globalWarnings: ModelPlanWarning[] = visibleWarnings.filter(
    (warning) => warning.slot_id === null,
  );

  function WarningNote({ warning }: { warning: ModelPlanWarning }) {
    const error = warning.severity === "error";
    return (
      <HelpNote tone={error ? "danger" : "warning"} className="mt-2">
        <p className="flex flex-wrap items-center gap-1.5 text-xs font-semibold">
          <Chip tone={error ? "danger" : "warn"}>{t(`models.plan.severity.${warning.severity}`)}</Chip>
          <span>{t(`models.plan.warning.${warning.code}`)}</span>
          {warning.role && (
            <span className="ui-mono font-normal">({warning.role})</span>
          )}
        </p>
        <p className="mt-0.5 text-xs">{warning.message}</p>
        {warning.guidance && (
          <p className="mt-1 text-xs">
            <span className="font-semibold">{t("models.plan.guidance")}</span>{" "}
            {warning.guidance}
          </p>
        )}
      </HelpNote>
    );
  }

  const hasSelection = (plan.data?.slots ?? []).some(
    (slot) => selections[slot.id] !== null && selections[slot.id] !== undefined,
  );
  const displayRoles: ModelPlanRole[] = displayView?.roles ?? plan.data?.roles ?? [];
  // Plan errors (unavailable selection, incompatible reasoning)
  // block the application, as the backend does; soft warnings,
  // no. As long as the local plan is not saved, the live preview
  // prevails: a projected conflict already blocks before the Save.
  const blockingWarnings = visibleWarnings.filter(
    (warning) => warning.severity === "error",
  );
  const applyBlocked = blockingWarnings.length > 0;
  const catalogFailed = catalog.isError || backends.isError;

  if (plan.isLoading) {
    return <p className="text-sm text-ink-mute">{t("models.plan.loading")}</p>;
  }
  if (plan.isError || !plan.data) {
    return (
      <HelpNote tone="danger">
        <p>{t("models.plan.load_error")}</p>
      </HelpNote>
    );
  }

  return (
    <div className="space-y-5">
      <HelpNote topic="models.plan">
        <p>{t("models.plan.intro")}</p>
        <p className="mt-1">{t("models.plan.empty_note")}</p>
      </HelpNote>

      {catalogFailed && (
        <HelpNote tone="warning">
          <p>{t("models.plan.catalog_error")}</p>
        </HelpNote>
      )}

      <Panel title={t("models.plan.slots_title")}>
        <div className="space-y-4">
          {plan.data.slots.map((slot) => {
            const local = selectionInfo(slot);
            // Details of the projected slot (preview) as long as the local plan differs.
            const shown =
              (dirty && previewView
                ? previewView.slots.find((candidate) => candidate.id === slot.id)
                : undefined) ?? slot;
            const info =
              local &&
              shown.selected &&
              shown.selected.backend_id === local.backend_id &&
              shown.selected.model === local.model
                ? shown.selected
                : null;
            const entry = catalogEntry(local);
            const compat = info?.reasoning_compatibility ?? entry?.reasoning_compatibility ?? null;
            const slotWarnings = warningsBySlot(slot.id);
            return (
              <section
                key={slot.id}
                className="rounded-control border border-line p-4"
                aria-label={t(slot.label_key)}
              >
                <div className="flex flex-wrap items-center gap-2">
                  <h3 className="text-sm font-semibold text-ink">{t(slot.label_key)}</h3>
                  {slot.optional && <Chip tone="neutral">{t("models.plan.optional")}</Chip>}
                  {slot.fallback_slot && (
                    <span className="text-xs text-ink-mute">
                      {t("models.plan.fallback", {
                        slot: t(`models.plan.slot.${slot.fallback_slot}`),
                      })}
                    </span>
                  )}
                </div>
                <p className="mt-1 text-xs text-ink-mute">
                  {t("models.plan.slot_roles", { roles: slot.roles.join(", ") })}
                </p>
                <div className="mt-2">
                  <p className="text-xs font-medium text-ink-soft">
                    {t("models.plan.qualities")}
                  </p>
                  <div className="mt-1 flex flex-wrap gap-1">
                    {slot.qualities.map((quality) => (
                      <Chip key={quality} tone="neutral">
                        {t(`models.plan.quality.${quality}`)}
                      </Chip>
                    ))}
                  </div>
                </div>
                <div className="mt-3 grid max-w-2xl gap-3 sm:grid-cols-2">
                  <Field
                    label={t("models.plan.select_label")}
                    hint={t("models.plan.select_hint")}
                  >
                    <Select
                      aria-label={`${t(slot.label_key)} - ${t("models.plan.select_label")}`}
                      value={choiceValue(local)}
                      disabled={!canWrite}
                      onChange={(event) => updateSelection(slot.id, event.target.value)}
                    >
                      <option value="">{t("models.plan.select_placeholder")}</option>
                      {slotChoices(local).map((choice) => (
                        <option
                          key={choice.value}
                          value={choice.value}
                          disabled={choice.disabled}
                        >
                          {choice.label}
                        </option>
                      ))}
                    </Select>
                  </Field>
                  <Field
                    label={t("models.plan.thinking_label")}
                    hint={t("models.plan.thinking_hint")}
                  >
                    <Select
                      aria-label={`${t(slot.label_key)} - ${t("models.plan.thinking_label")}`}
                      value={thinkingValue(local)}
                      disabled={!canWrite || !local}
                      onChange={(event) => updateThinking(slot.id, event.target.value)}
                    >
                      <option value="inherit">{t("models.plan.thinking.inherit")}</option>
                      <option value="on">{t("models.plan.thinking.on")}</option>
                      <option value="off">{t("models.plan.thinking.off")}</option>
                    </Select>
                  </Field>
                </div>
                {local && (
                  <div className="mt-2 flex flex-wrap items-center gap-2">
                    <Chip tone={local.thinking === false ? "ok" : "neutral"}>
                      {t("models.plan.thinking_status", {
                        mode: t(`models.plan.thinking.${thinkingValue(local)}`),
                      })}
                    </Chip>
                    {local.thinking === false && (
                      <span className="text-xs text-ink-mute">
                        {t("models.plan.thinking_bound_off")}
                      </span>
                    )}
                    {local.thinking === true &&
                      compat &&
                      boundKind(compat) === "on_off" &&
                      !slotWarnings.some(
                        (warning) => warning.code === "reasoning_toggle_unbounded",
                      ) && (
                        <span className="text-xs text-warn">
                          {t("models.plan.thinking_bound_on")}
                        </span>
                      )}
                  </div>
                )}
                {(info || entry) && (
                  <div className="mt-2 flex flex-wrap items-center gap-2">
                    {info && (
                      <span className="ui-mono text-xs text-ink-mute">
                        {t("models.plan.family", {
                          family: info.family ?? t("models.plan.unknown_family"),
                        })}
                      </span>
                    )}
                    {compat && (
                      <Chip tone={compatibilityTone(compat)}>
                        {t(compatibilityBadgeKey(compat))}
                      </Chip>
                    )}
                  </div>
                )}
                {slotWarnings.map((warning, index) => (
                  <WarningNote
                    key={`${warning.code}-${warning.role ?? ""}-${index}`}
                    warning={warning}
                  />
                ))}
                {slot.id === "second_chance" && plan.data.second_chance_guidance && (
                  <p className="mt-2 text-xs text-ink-mute">
                    <span className="font-semibold">{t("models.plan.second_chance_guidance")}</span>{" "}
                    {plan.data.second_chance_guidance}
                  </p>
                )}
              </section>
            );
          })}
        </div>

        {globalWarnings.length > 0 && (
          <div className="mt-4">
            <p className="mb-1 text-xs font-semibold uppercase tracking-wide text-ink-mute">
              {t("models.plan.warnings_title")}
            </p>
            {globalWarnings.map((warning, index) => (
              <WarningNote
                key={`${warning.code}-${warning.message}-${index}`}
                warning={warning}
              />
            ))}
          </div>
        )}

        <Toolbar className="mt-5">
          {canWrite && (
            <Button
              type="button"
              variant="primary"
              busy={save.isPending}
              disabled={!dirty}
              onClick={submitSave}
            >
              {label("models.action.save")}
            </Button>
          )}
          {canWrite && (
            <Button
              type="button"
              variant="primary"
              busy={apply.isPending}
              disabled={dirty || !hasSelection || applyBlocked}
              onClick={() => void submitApply()}
              title={
                dirty
                  ? t("models.plan.dirty_warning")
                  : applyBlocked
                    ? t("models.plan.apply_blocked")
                    : undefined
              }
            >
              {label("models.action.apply_plan")}
            </Button>
          )}
        </Toolbar>
        {preflightErrors.length > 0 && (
          <HelpNote tone="danger" className="mt-3">
            <p className="text-xs font-semibold">{t("models.plan.preflight_failed")}</p>
            <ul className="mt-1 list-inside list-disc text-xs">
              {preflightErrors.map((message) => (
                <li key={message}>{message}</li>
              ))}
            </ul>
            <p className="mt-1 text-xs">{t("models.plan.preflight_hint")}</p>
          </HelpNote>
        )}
        {blockingWarnings.length > 0 && (
          <div className="mt-3">
            <p className="mb-1 text-xs font-semibold uppercase tracking-wide text-ink-mute">
              {t("models.plan.blocking_title")}
            </p>
            {blockingWarnings.map((warning, index) => (
              <WarningNote
                key={`${warning.code}-${warning.slot_id ?? ""}-${warning.role ?? ""}-${index}`}
                warning={warning}
              />
            ))}
          </div>
        )}
        <p className="mt-2 text-xs text-ink-mute">{t("models.plan.save_vs_apply")}</p>
        {dirty && (
          <p className="mt-1 text-xs text-warn">{t("models.plan.dirty_warning")}</p>
        )}
        {applyBlocked && (
          <p className="mt-1 text-xs text-danger">{t("models.plan.apply_blocked")}</p>
        )}
        {saved && !dirty && (
          <p className="mt-1 text-xs text-ok">{t("models.plan.saved")}</p>
        )}
      </Panel>

      <Panel title={t("models.plan.roles_title")}>
        <p className="mb-3 text-xs text-ink-mute">{t("models.plan.roles_hint")}</p>
        <Table>
          <thead>
            <tr>
              <TH>{t("models.plan.role.col.role")}</TH>
              <TH>{t("models.plan.role.col.current")}</TH>
              <TH>{t("models.plan.role.col.planned")}</TH>
              <TH>{t("models.plan.role.col.status")}</TH>
            </tr>
          </thead>
          <tbody>
            {displayRoles.length === 0 ? (
              <TEmpty colSpan={4}>-</TEmpty>
            ) : (
              displayRoles.map((role) => (
                <RoleRow
                  key={role.role}
                  role={role}
                  overridden={Boolean(overrides[role.role])}
                  modelLabel={modelLabel}
                />
              ))
            )}
          </tbody>
        </Table>

        <Collapsible className="mt-4" summary={t("models.plan.advanced")}>
          <p className="mb-3 text-xs text-ink-mute">{t("models.plan.advanced_hint")}</p>
          <div className="grid gap-2 sm:grid-cols-2">
            {displayRoles.map((role) => (
              <Checkbox
                key={role.role}
                label={
                  <span className="inline-flex items-center gap-1.5">
                    <span className="ui-mono text-xs">{role.role}</span>
                    {overrides[role.role] && (
                      <Chip tone="accent">{t("models.plan.role.overridden")}</Chip>
                    )}
                  </span>
                }
                checked={Boolean(overrides[role.role])}
                disabled={!canWrite}
                onChange={(event) => updateOverride(role.role, event.target.checked)}
              />
            ))}
          </div>
          <Toolbar className="mt-3">
            <Button type="button" variant="secondary" onClick={onOpenRoles}>
              {t("models.plan.open_role_editor")}
            </Button>
          </Toolbar>
        </Collapsible>
      </Panel>

      {applyResult && (
        <Panel title={t("models.plan.applied_title")}>
          <p className="text-sm">
            <span className="font-semibold">{t("models.plan.applied_roles_label")}</span>{" "}
            {applyResult.applied_roles.length > 0
              ? applyResult.applied_roles.join(", ")
              : t("models.plan.none")}
          </p>
          <p className="mt-1 text-sm">
            <span className="font-semibold">{t("models.plan.skipped_roles_label")}</span>{" "}
            {applyResult.skipped_roles.length > 0
              ? applyResult.skipped_roles.join(", ")
              : t("models.plan.none")}
          </p>
          <div className="mt-3">
            <p className="text-xs font-semibold uppercase tracking-wide text-ink-mute">
              {t("models.plan.impacts_title")}
            </p>
            {applyResult.impacts.filter((impact) => impact.changed).length === 0 ? (
              <p className="mt-1 text-xs text-ink-mute">{t("models.plan.no_impacts")}</p>
            ) : (
              <ul className="mt-1 list-inside list-disc text-xs text-ink-soft">
                {applyResult.impacts
                  .filter((impact) => impact.changed)
                  .map((impact) => (
                    <li key={impact.role}>
                      {t("models.plan.impact_line", {
                        role: impact.role,
                        segments: impact.segments,
                        chapters: impact.chapters,
                      })}
                    </li>
                  ))}
              </ul>
            )}
          </div>
          {applyResult.warnings.map((warning, index) => (
            <WarningNote
              key={`${warning.code}-${warning.slot_id ?? ""}-${warning.role ?? ""}-${index}`}
              warning={warning}
            />
          ))}
        </Panel>
      )}
    </div>
  );
}

function RoleRow({
  role,
  overridden,
  modelLabel,
}: {
  role: ModelPlanRole;
  overridden: boolean;
  modelLabel: (backendId: string | null, model: string | null) => string;
}) {
  const { t } = useI18n();
  const thinkingLabel = (value: boolean | null): string | null =>
    value === null
      ? null
      : t("models.plan.thinking_status", {
          mode: t(`models.plan.thinking.${value ? "on" : "off"}`),
        });
  const currentThinking = thinkingLabel(role.thinking);
  const plannedThinking = thinkingLabel(role.planned_thinking);
  return (
    <TR>
      <TD className="ui-mono text-xs font-medium">{role.role}</TD>
      <TD className="text-xs">
        {modelLabel(role.backend_id, role.model)}
        {currentThinking && (
          <span className="mt-0.5 block text-[11px] text-ink-mute">{currentThinking}</span>
        )}
      </TD>
      <TD className="text-xs">
        {role.planned_model
          ? modelLabel(role.planned_backend_id, role.planned_model)
          : t("models.plan.role.no_plan")}
        {plannedThinking && (
          <span className="mt-0.5 block text-[11px] text-ink-mute">{plannedThinking}</span>
        )}
      </TD>
      <TD>
        {overridden ? (
          <Chip tone="accent">{t("models.plan.role.overridden")}</Chip>
        ) : role.matches_plan ? (
          <Chip tone="ok">{t("models.plan.role.matches")}</Chip>
        ) : role.planned_model ? (
          <Chip tone="warn">{t("models.plan.role.differs")}</Chip>
        ) : (
          <Chip tone="neutral">{t("models.plan.role.no_plan")}</Chip>
        )}
      </TD>
    </TR>
  );
}

