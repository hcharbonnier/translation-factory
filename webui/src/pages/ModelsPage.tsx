/** Espace admin Modèles (M4) : backends, modèles, rôles, réglages (§7 du plan).
 *
 * Trois écrans en cascade (D-M14) + Réglages : chaque écran ne dépend que du
 * précédent. Écriture réservée à `admin` (D-M10) ; la lecture et les tests
 * restent ouverts à `editor`. Les secrets ne sortent jamais : la clé API est en
 * écriture seule (D-M11), l'aperçu d'impact (§7.4) précède tout changement de
 * rôle.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import {
  api,
  type LlmBackendInfo,
  type LlmBackendInput,
  type LlmBackendTest,
  type LlmCatalog,
  type LlmCatalogModel,
  type LlmConfig,
  type LlmConfigVersions,
  type LlmModelInfo,
  type LlmModelInput,
  type LlmModelDelete,
  type LlmModelsRefresh,
  type LlmProviderPreset,
  type LlmRoleAssignment,
  type LlmRoleImpact,
  type LlmSecretsStatus,
  type LlmSettingInfo,
  type LlmSettings,
  type LlmTestResult,
  type ReasoningCompatibility,
} from "../api";
import {
  boundKind,
  modelFormPayload,
  reasoningCompatibility,
  reasoningGuardBlocks,
  roleReasoningFromRole,
  roleReasoningImpactParams,
  roleReasoningPayload,
  type ReasoningProfileType,
  type RoleReasoningForm,
} from "./modelReasoning";
import { useAuth } from "../auth";
import { useDialogFocus } from "../a11y";
import { ModelPlanTab } from "./ModelPlanTab";
import { HelpField, HelpNote, HelpTip, useConfirm } from "../help";
import { useI18n } from "../i18n";
import {
  Button,
  Checkbox,
  Chip,
  Field,
  PageHeader,
  Panel,
  Select,
  Table,
  Tabs,
  TD,
  TextArea,
  TH,
  TR,
  TEmpty,
  TextInput,
  Toolbar,
  type TabItem,
} from "../ui";

type TabKey = "backends" | "models" | "plan" | "settings";

const PROTOCOLS = ["openai_chat", "openai_responses"];
const OUTPUT_MODES = ["tool_call", "json_schema", "auto"];

/** Types de reglage edites dans un champ numerique HTML. */
const NUMERIC_SETTING_KINDS = new Set(["int", "int|null", "float"]);

function isNumericKind(kind: string): boolean {
  return NUMERIC_SETTING_KINDS.has(kind);
}

/**
 * Normalise une saisie numerique bornee : vide ou non finie = pas de mise a
 * jour, valeur hors borne = borne (jamais un negatif envoye tel quel).
 */
function clampNumericInput(raw: string, minimum: number, integer: boolean): number | null {
  if (raw.trim() === "") return null;
  const parsed = Number(raw);
  if (!Number.isFinite(parsed)) return null;
  const value = integer ? Math.trunc(parsed) : parsed;
  return Math.max(minimum, value);
}

/** Message localisé d'un état de clé maîtresse non valide (D-M3). */
function masterKeyProblemKey(state: LlmSecretsStatus["master_key_state"]): string {
  if (state === "placeholder") return "models.secrets.master_key_placeholder";
  if (state === "too_short") return "models.secrets.master_key_too_short";
  return "models.secrets.master_key_missing";
}

export function ModelsPage() {
  const { t, label } = useI18n();
  const { hasRole } = useAuth();
  const canWrite = hasRole("admin");
  const [tab, setTab] = useState<TabKey>("backends");
  // Editeur par role : vue dediee ouverte depuis l'action « Advanced » du plan.
  // Il n'est plus un onglet principal (le plan est le chemin normal).
  const [rolesView, setRolesView] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const config = useQuery({
    queryKey: ["llm-config"],
    queryFn: () => api<LlmConfig>("/llm/config"),
  });
  const secrets = useQuery({
    queryKey: ["llm-secrets"],
    queryFn: () => api<LlmSecretsStatus>("/llm/secrets/status"),
    enabled: canWrite,
  });

  const tabs: TabItem[] = [
    { key: "backends", label: label("models.tab.backends"), panelId: "models-panel-backends" },
    { key: "models", label: label("models.tab.models"), panelId: "models-panel-models" },
    { key: "plan", label: label("models.tab.plan"), panelId: "models-panel-plan" },
    { key: "settings", label: label("models.tab.settings"), panelId: "models-panel-settings" },
  ];

  if (rolesView) {
    return (
      <section>
        <PageHeader title={t("models.roles.view_title")} />
        <HelpNote topic="models.roles" className="mb-4">
          <p>{t("models.roles.view_intro")}</p>
        </HelpNote>
        {error && <HelpNote tone="danger" className="mb-4"><p>{error}</p></HelpNote>}
        <Toolbar className="mb-4">
          <Button
            type="button"
            variant="secondary"
            onClick={() => {
              setRolesView(false);
              setTab("plan");
            }}
          >
            {t("models.roles.back_to_plan")}
          </Button>
        </Toolbar>
        <div id="models-panel-roles">
          <RolesTab canWrite={canWrite} onError={setError} />
        </div>
      </section>
    );
  }

  return (
    <section>
      <PageHeader title={t("models.title")} />
      <HelpNote topic="models.overview" className="mb-4">
        <p>{t("models.intro")}</p>
      </HelpNote>
      {config.data?.dev_mode && (
        <HelpNote tone="warning" className="mb-4">
          <p>{t("models.dev_banner")}</p>
        </HelpNote>
      )}
      {secrets.data && secrets.data.master_key_state !== "ok" && (
        <HelpNote tone="warning" className="mb-4">
          <p>
            {t(masterKeyProblemKey(secrets.data.master_key_state), {
              min: secrets.data.master_key_min_len,
            })}
          </p>
        </HelpNote>
      )}
      <p className="mb-4 text-xs text-ink-mute">
        {config.data?.config_ready
          ? t("models.source.db")
          : t("models.source.incomplete")}
      </p>
      {error && <HelpNote tone="danger" className="mb-4"><p>{error}</p></HelpNote>}
      <Tabs items={tabs} value={tab} onChange={(key) => setTab(key as TabKey)} className="mb-5" />
      {tab === "backends" && (
        <div role="tabpanel" id="models-panel-backends" aria-labelledby="models-panel-backends-tab">
          <BackendsTab canWrite={canWrite} onError={setError} />
        </div>
      )}
      {tab === "models" && (
        <div role="tabpanel" id="models-panel-models" aria-labelledby="models-panel-models-tab">
          <ModelsTab canWrite={canWrite} onError={setError} />
        </div>
      )}
      {tab === "plan" && (
        <div role="tabpanel" id="models-panel-plan" aria-labelledby="models-panel-plan-tab">
          <ModelPlanTab
            canWrite={canWrite}
            onError={setError}
            onOpenRoles={() => setRolesView(true)}
          />
        </div>
      )}
      {tab === "settings" && (
        <div role="tabpanel" id="models-panel-settings" aria-labelledby="models-panel-settings-tab">
          <SettingsTab canWrite={canWrite} onError={setError} />
        </div>
      )}
    </section>
  );
}

// ------------------------------------------------------------------ backends

export function BackendsTab({
  canWrite,
  onError,
}: {
  canWrite: boolean;
  onError: (message: string | null) => void;
}) {
  const { t, label } = useI18n();
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const backends = useQuery({
    queryKey: ["llm-backends"],
    queryFn: () => api<LlmBackendInfo[]>("/llm/backends"),
  });
  const presets = useQuery({
    queryKey: ["llm-provider-presets"],
    queryFn: () => api<LlmProviderPreset[]>("/llm/provider-presets"),
  });
  const blankForm = (): LlmBackendInput & { headers_text: string } => ({
    name: "",
    provider: "openai_compatible",
    protocol: "openai_chat",
    base_url: "",
    api_key: "",
    headers_text: "",
    timeout_s: 600,
    max_concurrency: 0,
    rate_limit_per_second: null,
    enabled: true,
  });
  const [form, setForm] = useState(blankForm);
  /** Backend en cours d'édition (`null` = création). */
  const [editing, setEditing] = useState<string | null>(null);
  const activePreset =
    presets.data?.find((p) => p.id === form.provider) ?? null;
  const isCustom = !activePreset || activePreset.kind === "custom";
  const [testResults, setTestResults] = useState<Record<string, LlmBackendTest | "pending">>({});

  const invalidate = () =>
    queryClient.invalidateQueries({ queryKey: ["llm-backends"] });

  const save = useMutation({
    mutationFn: (body: LlmBackendInput) =>
      api<LlmBackendInfo>("/llm/backends", {
        method: "POST",
        body: JSON.stringify(body),
      }),
    onSuccess: () => {
      setForm(blankForm());
      onError(null);
      void invalidate();
    },
    onError: (err) => onError(err instanceof Error ? err.message : t("models.error")),
  });

  /** Édition : PATCH — un champ vide conserve la valeur courante (clé, en-têtes). */
  const saveEdit = useMutation({
    mutationFn: (input: { id: string; body: LlmBackendInput }) =>
      api<LlmBackendInfo>(`/llm/backends/${input.id}`, {
        method: "PATCH",
        body: JSON.stringify(input.body),
      }),
    onSuccess: () => {
      setForm(blankForm());
      setEditing(null);
      onError(null);
      void invalidate();
    },
    onError: (err) => onError(err instanceof Error ? err.message : t("models.error")),
  });

  const update = useMutation({
    mutationFn: (input: { id: string; body: LlmBackendInput }) =>
      api<LlmBackendInfo>(`/llm/backends/${input.id}`, {
        method: "PATCH",
        body: JSON.stringify(input.body),
      }),
    onSuccess: () => void invalidate(),
    onError: (err) => onError(err instanceof Error ? err.message : t("models.error")),
  });

  const remove = useMutation({
    mutationFn: (id: string) => api(`/llm/backends/${id}`, { method: "DELETE" }),
    onSuccess: () => void invalidate(),
    onError: (err) => onError(err instanceof Error ? err.message : t("models.error")),
  });

  function parseHeaders(text: string): Record<string, string> | null {
    const entries: Record<string, string> = {};
    for (const line of text.split("\n")) {
      const trimmed = line.trim();
      if (!trimmed) continue;
      const split = trimmed.indexOf(":");
      if (split <= 0) return null;
      entries[trimmed.slice(0, split).trim()] = trimmed.slice(split + 1).trim();
    }
    return entries;
  }

  function selectPreset(preset: LlmProviderPreset) {
    setForm({
      ...form,
      provider: preset.id,
      protocol: preset.protocols[0] ?? "openai_chat",
      base_url: preset.base_url,
    });
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    const parsed = isCustom ? parseHeaders(form.headers_text ?? "") : {};
    if (parsed === null) {
      onError(t("models.backends.form.headers_error"));
      return;
    }
    const headers = Object.keys(parsed).length ? parsed : null;
    const timeoutS = Number(form.timeout_s ?? 600);
    const maxConcurrency = Number(form.max_concurrency ?? 0);
    if (!Number.isFinite(timeoutS) || timeoutS < 1) {
      onError(t("models.backends.form.timeout_error"));
      return;
    }
    if (!Number.isInteger(maxConcurrency) || maxConcurrency < 0) {
      onError(t("models.backends.form.concurrency_error"));
      return;
    }
    const rateLimit = form.rate_limit_per_second ?? null;
    if (rateLimit !== null && (!Number.isFinite(rateLimit) || rateLimit < 0)) {
      onError(t("models.backends.form.rate_limit_error"));
      return;
    }
    const body: LlmBackendInput = {
      name: form.name,
      provider: form.provider,
      protocol: activePreset?.protocols[0] ?? form.protocol,
      base_url: isCustom ? form.base_url : (activePreset?.base_url ?? form.base_url),
      api_key: form.api_key || undefined,
      extra_headers: headers,
      timeout_s: timeoutS,
      max_concurrency: maxConcurrency,
      rate_limit_per_second: rateLimit,
      // En edition, un champ vide efface la surcharge (retour a l'heritage).
      // Le champ n'existe qu'en mise a jour : la creation n'a rien a effacer.
      ...(editing !== null ? { clear_rate_limit: rateLimit === null } : {}),
      enabled: form.enabled,
    };
    if (editing) {
      saveEdit.mutate({ id: editing, body });
    } else {
      save.mutate(body);
    }
  }

  /** Édition : le formulaire se remplit ; clé et en-têtes restent vides (conservés). */
  function startEdit(backend: LlmBackendInfo) {
    setEditing(backend.id);
    setForm({
      name: backend.name,
      provider: backend.provider,
      protocol: backend.protocol,
      base_url: backend.base_url,
      api_key: "",
      headers_text: "",
      timeout_s: backend.timeout_s,
      max_concurrency: backend.max_concurrency,
      rate_limit_per_second: backend.rate_limit_per_second,
      enabled: backend.enabled,
    });
    onError(null);
  }

  function cancelEdit() {
    setEditing(null);
    setForm(blankForm());
  }

  async function testBackend(backend: LlmBackendInfo) {
    setTestResults((r) => ({ ...r, [backend.id]: "pending" }));
    try {
      const result = await api<LlmBackendTest>(`/llm/backends/${backend.id}/test`, {
        method: "POST",
      });
      setTestResults((r) => ({ ...r, [backend.id]: result }));
    } catch (err) {
      setTestResults((r) => ({
        ...r,
        [backend.id]: {
          ok: false,
          latency_ms: null,
          models_listed: null,
          error: err instanceof Error ? err.message : t("models.error"),
        },
      }));
    }
  }

  async function deleteBackend(backend: LlmBackendInfo) {
    const ok = await confirm({
      title: t("models.backends.delete_title", { name: backend.name }),
      message: t("models.backends.delete_message"),
      topic: "models.backends",
      confirmLabel: label("models.action.delete"),
      danger: true,
    });
    if (ok) remove.mutate(backend.id);
  }

  return (
    <>
      <Panel className="mb-5" title={t("models.backends.title")}>
        {(backends.data ?? []).length === 0 ? (
          <p className="text-sm text-ink-mute">{t("models.backends.empty")}</p>
        ) : (
          <Table>
            <thead>
              <tr>
                <TH>{t("models.backends.col.name")}</TH>
                <TH>{t("models.backends.col.provider")}</TH>
                <TH>{t("models.backends.col.protocol")}</TH>
                <TH>{t("models.backends.col.base_url")}</TH>
                <TH>{t("models.backends.col.key")}</TH>
                <TH>{t("models.backends.col.state")}</TH>
                <TH />
              </tr>
            </thead>
            <tbody>
              {(backends.data ?? []).map((backend) => {
                const result = testResults[backend.id];
                return (
                  <TR key={backend.id}>
                    <TD className="font-medium">{backend.name}</TD>
                    <TD className="ui-mono text-xs">{backend.provider}</TD>
                    <TD className="ui-mono text-xs">{backend.protocol}</TD>
                    <TD className="ui-mono text-xs">{backend.base_url}</TD>
                    <TD className="text-xs">
                      {backend.key_set
                        ? t("models.backends.key_set", { hint: backend.key_hint ?? "" })
                        : t("models.backends.key_none")}
                    </TD>
                    <TD>
                      <Chip tone={backend.enabled ? "ok" : "neutral"}>
                        {backend.enabled
                          ? t("models.backends.enabled")
                          : t("models.backends.disabled")}
                      </Chip>
                    </TD>
                    <TD>
                      <Toolbar>
                        {canWrite && (
                          <Button size="sm" variant="secondary" onClick={() => startEdit(backend)}>
                            {label("models.action.edit")}
                          </Button>
                        )}
                        {canWrite && (
                          <Button
                            size="sm"
                            variant="secondary"
                            busy={result === "pending"}
                            onClick={() => void testBackend(backend)}
                          >
                            {label("models.action.test")}
                          </Button>
                        )}
                        {canWrite && (
                          <Button
                            size="sm"
                            variant="secondary"
                            onClick={() =>
                              update.mutate({
                                id: backend.id,
                                body: { enabled: !backend.enabled },
                              })
                            }
                          >
                            {backend.enabled
                              ? t("models.backends.disabled")
                              : t("models.backends.enabled")}
                          </Button>
                        )}
                        {canWrite && (
                          <Button
                            size="sm"
                            variant="danger"
                            onClick={() => void deleteBackend(backend)}
                          >
                            {label("models.action.delete")}
                          </Button>
                        )}
                      </Toolbar>
                      {result && result !== "pending" && (
                        <p className="mt-1 text-xs">
                          {result.ok
                            ? t("models.backends.test_ok", {
                                count: result.models_listed ?? 0,
                                ms: result.latency_ms ?? 0,
                              })
                            : t("models.backends.test_ko", { error: result.error ?? "" })}
                        </p>
                      )}
                    </TD>
                  </TR>
                );
              })}
            </tbody>
          </Table>
        )}
      </Panel>

      {canWrite && (
        <Panel
          title={
            editing
              ? t("models.backends.form.edit_title")
              : label("models.action.add_backend")
          }
        >
          <form onSubmit={submit} className="grid gap-3.5 sm:grid-cols-2">
            <HelpField
              topic="models.backends"
              label={t("models.backends.form.preset")}
              hint={t("models.backends.form.preset_hint")}
              className="sm:col-span-2"
            >
              <Select
                value={form.provider ?? "openai_compatible"}
                onChange={(e) => {
                  const preset = presets.data?.find((p) => p.id === e.target.value);
                  if (preset) selectPreset(preset);
                }}
              >
                {(presets.data ?? []).map((preset) => (
                  <option key={preset.id} value={preset.id}>
                    {preset.label}
                  </option>
                ))}
              </Select>
            </HelpField>
            {activePreset && !isCustom && (
              <p className="ui-mono text-xs text-ink-mute sm:col-span-2">
                {activePreset.provider} · {activePreset.base_url} · {activePreset.protocols[0]}
              </p>
            )}
            <HelpField
              topic="models.backends"
              label={t("models.backends.form.name")}
              hint={t("models.backends.form.name_hint")}
            >
              <TextInput
                value={form.name ?? ""}
                onChange={(e) => setForm({ ...form, name: e.target.value })}
                required
              />
            </HelpField>
            {isCustom && (
              <>
                <HelpField
                  topic="models.backends"
                  label={t("models.backends.form.provider")}
                >
                  <TextInput
                    value={form.provider ?? ""}
                    onChange={(e) => setForm({ ...form, provider: e.target.value })}
                    required
                  />
                </HelpField>
                <HelpField
                  topic="models.backends"
                  label={t("models.backends.form.protocol")}
                >
                  <Select
                    value={form.protocol ?? "openai_chat"}
                    onChange={(e) => setForm({ ...form, protocol: e.target.value })}
                  >
                    {PROTOCOLS.map((protocol) => (
                      <option key={protocol} value={protocol}>
                        {protocol}
                      </option>
                    ))}
                  </Select>
                </HelpField>
                <HelpField
                  topic="models.backends"
                  label={t("models.backends.form.base_url")}
                >
                  <TextInput
                    value={form.base_url ?? ""}
                    onChange={(e) => setForm({ ...form, base_url: e.target.value })}
                    required
                  />
                </HelpField>
                <HelpField
                  topic="models.backends"
                  label={t("models.backends.form.headers")}
                  hint={t("models.backends.form.headers_hint")}
                >
                  <TextArea
                    value={form.headers_text}
                    onChange={(e) => setForm({ ...form, headers_text: e.target.value })}
                  />
                </HelpField>
              </>
            )}
            <HelpField
              topic="models.backends"
              label={t("models.backends.form.api_key")}
              hint={
                editing
                  ? t("models.backends.form.edit_keep")
                  : t("models.backends.form.api_key_hint")
              }
            >
              <TextInput
                type="password"
                autoComplete="off"
                value={form.api_key ?? ""}
                onChange={(e) => setForm({ ...form, api_key: e.target.value })}
              />
            </HelpField>
            <Field label={t("models.backends.form.timeout")}>
              <TextInput
                type="number"
                min={1}
                value={form.timeout_s ?? 600}
                onChange={(e) => {
                  const next = clampNumericInput(e.target.value, 1, false);
                  if (next !== null) setForm({ ...form, timeout_s: next });
                }}
              />
            </Field>
            <Field label={t("models.backends.form.concurrency")}>
              <TextInput
                type="number"
                min={0}
                value={form.max_concurrency ?? 0}
                onChange={(e) => {
                  const next = clampNumericInput(e.target.value, 0, true);
                  if (next !== null) setForm({ ...form, max_concurrency: next });
                }}
              />
            </Field>
            <Field label={t("models.backends.form.rate_limit")}>
              <TextInput
                type="number"
                min={0}
                step={0.1}
                aria-label={t("models.backends.form.rate_limit")}
                placeholder={t("models.backends.form.rate_limit_placeholder")}
                value={form.rate_limit_per_second ?? ""}
                onChange={(e) => {
                  const next = clampNumericInput(e.target.value, 0, false);
                  setForm({ ...form, rate_limit_per_second: next });
                }}
              />
            </Field>
            <Checkbox
              label={t("models.backends.form.enabled")}
              checked={form.enabled ?? true}
              onChange={(e) => setForm({ ...form, enabled: e.target.checked })}
            />
            <div className="flex gap-2 sm:col-span-2">
              <Button type="submit" busy={save.isPending || saveEdit.isPending}>
                {label("models.action.save")}
              </Button>
              {editing && (
                <Button type="button" variant="secondary" onClick={cancelEdit}>
                  {label("models.action.cancel")}
                </Button>
              )}
            </div>
          </form>
        </Panel>
      )}
    </>
  );
}

// -------------------------------------------------------------------- modèles

type Translate = ReturnType<typeof useI18n>["t"];

/** Compatibilite effective : champ backend, repli pur sur le profil publie. */
function modelCompatibility(
  model: LlmModelInfo | LlmCatalogModel,
): ReasoningCompatibility {
  return model.reasoning_compatibility ?? reasoningCompatibility(model.reasoning_options);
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

function compatibilityReasonKey(compat: ReasoningCompatibility): string {
  switch (compat.reason) {
    case "budget_tokens":
      return "models.models.compat.budget";
    case "effort_indicative":
      return "models.models.compat.effort";
    case "toggle":
      return "models.models.compat.toggle";
    case "reasoning_mandatory":
      return "models.models.compat.mandatory";
    default:
      return "models.models.compat.unknown";
  }
}

/**
 * Badge de garde de raisonnement : borne dure graduee (ok), indicative ou
 * on/off seulement (warn), ou non compatible (danger). L'explication est
 * affichee des que le modele n'offre pas de borne graduee.
 */
function ReasoningCompatibilityNote({
  t,
  compat,
  className,
}: {
  t: Translate;
  compat: ReasoningCompatibility;
  className?: string;
}) {
  return (
    <div className={className}>
      <Chip tone={compatibilityTone(compat)}>{t(compatibilityBadgeKey(compat))}</Chip>
      {boundKind(compat) !== "hard" && (
        <p className="mt-1 text-xs text-ink-mute">{t(compatibilityReasonKey(compat))}</p>
      )}
      {!compat.can_disable && compat.status !== "incompatible" && (
        <p className="mt-1 text-xs text-warn">{t("models.models.compat.cannot_disable")}</p>
      )}
    </div>
  );
}

function modelProfileLine(t: Translate, model: LlmModelInfo): string {
  const options = model.reasoning_options;
  if (!options) return t("models.models.profile_none");
  if (options.type === "effort") {
    const values = options.values ?? [];
    return values.length > 0
      ? t("models.models.profile_effort", { values: values.join(", ") })
      : t("models.models.profile_effort_unlisted");
  }
  if (options.type === "toggle") return t("models.models.profile_toggle");
  return t("models.models.profile_budget", { min: options.min ?? 0, max: options.max ?? 0 });
}

// Coût : carte du SDK, en lecture seule (D-M22) — hors carte / local = 0 $.
// Repli sur les prix **publiés** par le provider (information, pas la
// facturation : le budget reste sur la carte du SDK).
function modelCostLine(t: Translate, model: LlmModelInfo): string {
  const perM = (value: number | null) =>
    value === null ? "—" : `$${(value * 1_000_000).toFixed(2)}/Mtok`;
  const card = model.sdk_card;
  const published = model.published_card;
  if (card) return `${perM(card.input_cost_per_mtok)} in · ${perM(card.output_cost_per_mtok)} out`;
  if (published) {
    return t("models.models.cost_published", {
      prices: `${perM(published.input_cost_per_mtok)} in · ${perM(published.output_cost_per_mtok)} out`,
    });
  }
  return t("models.models.cost_off_card");
}

/** Ligne de tableau : profil publié + coût. */
function profileLine(t: Translate, model: LlmModelInfo): string {
  return `${modelProfileLine(t, model)} · ${modelCostLine(t, model)}`;
}

/**
 * Édition / ajout d'un modèle — layout **dédié** (dialogue sectionné) : le
 * formulaire en grille au bas de la page était illisible (trop de champs à
 * plat, métadonnées et choix mélangés).
 */
function ModelEditDialog({
  model,
  saving,
  onSubmit,
  onCancel,
}: {
  model: LlmModelInfo | null;
  saving: boolean;
  onSubmit: (body: LlmModelInput) => void;
  onCancel: () => void;
}) {
  const { t, label } = useI18n();
  const titleId = useId();
  const dialogRef = useRef<HTMLFormElement | null>(null);
  useDialogFocus(dialogRef, undefined, true, onCancel);
  const [form, setForm] = useState<LlmModelInput>(() => ({
    model_name: model?.model_name ?? "",
    source: model?.source ?? "manual",
    context_window: model?.context_window ?? null,
    supports_structured_output: model?.supports_structured_output ?? null,
  }));

  function submit(event: FormEvent) {
    event.preventDefault();
    // Aucun levier de raisonnement ici : ils appartiennent au role (0030).
    onSubmit(modelFormPayload(form));
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/45 p-4"
      onClick={onCancel}
    >
      <form
        ref={dialogRef}
        onSubmit={submit}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className="my-6 w-full max-w-2xl rounded-card border border-line bg-surface shadow-pop"
        onClick={(event) => event.stopPropagation()}
      >
        <header className="flex flex-wrap items-center gap-2.5 border-b border-line px-6 py-4">
          <h2 id={titleId} className="text-base font-semibold text-ink">
            {model ? t("models.models.form.edit_title") : label("models.action.add_model")}
          </h2>
          {model && <Chip className="ui-mono text-xs">{model.model_name}</Chip>}
        </header>

        <div className="space-y-5 px-6 py-5">
          <section className="space-y-3">
            <h3 className="text-xs font-semibold uppercase tracking-wide text-ink-mute">
              {t("models.models.form.identity")}
            </h3>
            {/* Le modèle est lié au fournisseur avec lequel il a été ajouté :
                pas de réglage de provider ici. */}
            <HelpField
              topic="models.thinking"
              label={t("models.models.form.model")}
              hint={t("models.models.form.model_hint")}
            >
              <TextInput
                value={form.model_name}
                onChange={(e) => setForm({ ...form, model_name: e.target.value })}
                required
                disabled={model !== null}
              />
            </HelpField>
          </section>

          <section className="space-y-3">
            <h3 className="text-xs font-semibold uppercase tracking-wide text-ink-mute">
              {t("models.models.form.section_context")}
            </h3>
            <div className="grid gap-3.5 sm:grid-cols-2">
              <Field label={t("models.models.form.context")}>
                <TextInput
                  type="number"
                  min={1}
                  value={form.context_window ?? ""}
                  onChange={(e) =>
                    setForm({
                      ...form,
                      context_window: e.target.value ? Number(e.target.value) : null,
                    })
                  }
                />
              </Field>
              <Checkbox
                className="self-end pb-1"
                label={t("models.models.form.structured")}
                checked={form.supports_structured_output === true}
                onChange={(e) =>
                  setForm({
                    ...form,
                    supports_structured_output: e.target.checked ? true : null,
                  })
                }
              />
            </div>
          </section>

          {model && (
            <section className="space-y-3">
              <h3 className="text-xs font-semibold uppercase tracking-wide text-ink-mute">
                {t("models.models.form.section_profile")}
              </h3>
              <p className="text-xs text-ink-mute">
                <span className="font-medium text-ink-soft">{t("models.models.form.profile")}</span>{" "}
                {modelProfileLine(t, model)}
              </p>
              <ReasoningCompatibilityNote t={t} compat={modelCompatibility(model)} />
              <p className="text-xs text-ink-mute">{t("models.models.form.reasoning_on_role")}</p>
            </section>
          )}

          {model && (
            <section className="space-y-1.5">
              <h3 className="text-xs font-semibold uppercase tracking-wide text-ink-mute">
                {t("models.models.form.cost")}
              </h3>
              <p className="text-xs text-ink-mute">{modelCostLine(t, model)}</p>
              <p className="text-xs text-ink-mute">
                {t("models.models.form.fetched", {
                  date: model.fetched_at ? new Date(model.fetched_at).toLocaleString() : "—",
                })}
              </p>
            </section>
          )}
        </div>

        <footer className="flex justify-end gap-2 border-t border-line px-6 py-4">
          <Button type="button" variant="secondary" onClick={onCancel}>
            {label("models.action.cancel")}
          </Button>
          <Button type="submit" busy={saving}>
            {label("models.action.save")}
          </Button>
        </footer>
      </form>
    </div>
  );
}

export function ModelsTab({
  canWrite,
  onError,
}: {
  canWrite: boolean;
  onError: (message: string | null) => void;
}) {
  const { t, label } = useI18n();
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const backends = useQuery({
    queryKey: ["llm-backends"],
    queryFn: () => api<LlmBackendInfo[]>("/llm/backends"),
  });
  const [backendId, setBackendId] = useState<string>("");
  const backendList = backends.data;
  // A selected backend that disappeared from the list falls back to the first
  // available backend instead of keeping a stale selection.
  const selectedBackendValid =
    !backendId ||
    !backendList ||
    backendList.some((backend) => backend.id === backendId);
  const activeBackend =
    (selectedBackendValid ? backendId : "") || backendList?.[0]?.id || "";
  useEffect(() => {
    if (!backendList) return;
    if (backendId && !backendList.some((backend) => backend.id === backendId)) {
      setBackendId("");
    }
  }, [backendList, backendId]);
  const models = useQuery({
    queryKey: ["llm-models", activeBackend],
    queryFn: () => api<LlmModelInfo[]>(`/llm/backends/${activeBackend}/models`),
    enabled: Boolean(activeBackend),
  });
  const [filter, setFilter] = useState("");
  const [catalogFilter, setCatalogFilter] = useState("");
  const [refreshResult, setRefreshResult] = useState<LlmModelsRefresh | null>(null);
  /** Dialogue d'édition / d'ajout (layout dédié) — `null` = fermé. */
  const [dialog, setDialog] = useState<
    { mode: "add" } | { mode: "edit"; model: LlmModelInfo } | null
  >(null);

  /** Mots saisis → tous doivent apparaître (ET), casse et accents ignorés. */
  function matchesWords(model: LlmModelInfo, words: string[]): boolean {
    const norm = (text: string) =>
      text.toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "");
    const haystack = norm(`${model.model_name} ${model.source}`);
    return words.every((word) => haystack.includes(norm(word)));
  }

  const matches = (model: LlmModelInfo, raw: string) =>
    matchesWords(model, raw.split(/\s+/).filter(Boolean));

  // Modèles **ajoutés** à l'instance, affichés en premier (§7.2 : la sélection
  // des rôles ne choisit que parmi eux) ; le filtre réduit la liste affichée.
  const addedModels = (models.data ?? [])
    .filter((model) => model.active && matches(model, filter))
    .sort((a, b) => a.model_name.localeCompare(b.model_name));
  // Candidats découverts au relevé du fournisseur : enregistrés, mais jamais
  // ajoutés — ils n'entrent dans l'instance que par un choix explicite.
  const candidates = (models.data ?? [])
    .filter((model) => !model.active && matches(model, catalogFilter))
    .sort((a, b) => a.model_name.localeCompare(b.model_name));

  /** Fournisseur du modèle : carte du SDK, repli sur le provider du backend. */
  const providerName = (model: LlmModelInfo): string =>
    model.sdk_card?.litellm_provider ??
    (backends.data ?? []).find((backend) => backend.id === model.backend_id)?.provider ??
    "—";

  const invalidate = () =>
    queryClient.invalidateQueries({ queryKey: ["llm-models"] });

  const save = useMutation({
    mutationFn: (body: LlmModelInput) =>
      api<LlmModelInfo>(`/llm/backends/${activeBackend}/models`, {
        method: "POST",
        body: JSON.stringify(body),
      }),
    onSuccess: () => {
      setDialog(null);
      onError(null);
      void invalidate();
    },
    onError: (err) => onError(err instanceof Error ? err.message : t("models.error")),
  });

  const refresh = useMutation({
    mutationFn: () =>
      api<LlmModelsRefresh>(`/llm/backends/${activeBackend}/models/refresh`, {
        method: "POST",
      }),
    onSuccess: (result) => {
      setRefreshResult(result);
      onError(null);
      void invalidate();
    },
    onError: (err) => onError(err instanceof Error ? err.message : t("models.error")),
  });

  // Load the provider catalogue automatically: once per backend per mount, on
  // first render and whenever the selected backend changes. The ref prevents
  // loops and duplicate calls on unrelated rerenders; the manual Refresh
  // button stays available. Write access is required (admin endpoint).
  const autoRefreshed = useRef<Set<string>>(new Set());
  useEffect(() => {
    if (!canWrite || !activeBackend) return;
    if (autoRefreshed.current.has(activeBackend)) return;
    if (refresh.isPending) return;
    autoRefreshed.current.add(activeBackend);
    refresh.mutate();
  }, [activeBackend, canWrite, refresh.isPending]);

  /** Ajout à l'instance : le candidat devient choisi, proposé aux rôles. */
  const activate = useMutation({
    mutationFn: (name: string) =>
      api<LlmModelInfo>(`/llm/backends/${activeBackend}/models`, {
        method: "POST",
        body: JSON.stringify({ model_name: name, active: true }),
      }),
    onSuccess: () => {
      onError(null);
      void invalidate();
    },
    onError: (err) => onError(err instanceof Error ? err.message : t("models.error")),
  });

  const remove = useMutation({
    mutationFn: (name: string) =>
      api<LlmModelDelete>(`/llm/backends/${activeBackend}/models/${name}`, {
        method: "DELETE",
      }),
    onSuccess: () => {
      // Le catalogue (sélecteur de rôles) et les affectations suivent la
      // suppression : la page Rôles est rafraîchie aussi.
      void invalidate();
      void queryClient.invalidateQueries({ queryKey: ["llm-catalog"] });
      void queryClient.invalidateQueries({ queryKey: ["llm-roles"] });
    },
    onError: (err) => onError(err instanceof Error ? err.message : t("models.error")),
  });

  async function deleteModel(model: LlmModelInfo) {
    // Avertissement si le modèle est encore assigné à des rôles : la
    // suppression reste possible, mais l'affectation est conservée et la
    // configuration du modèle disparaît.
    let usedBy: string[] = [];
    try {
      usedBy = (
        await api<LlmRoleAssignment[]>("/llm/roles")
      )
        .filter(
          (role) =>
            role.assigned &&
            role.backend_id === model.backend_id &&
            role.model === model.model_name,
        )
        .map((role) => role.role);
    } catch {
      // Aperçu best-effort : la suppression reste possible sans lui.
    }
    const ok = await confirm({
      title: t("models.models.delete_title", { name: model.model_name }),
      message:
        usedBy.length > 0
          ? t("models.models.delete_used_message")
          : t("models.models.delete_message"),
      consequences:
        usedBy.length > 0
          ? [t("models.models.delete_used_roles", { roles: usedBy.join(", ") })]
          : [],
      topic: "models.thinking",
      confirmLabel: label("models.action.delete"),
      danger: true,
    });
    if (ok) remove.mutate(model.model_name);
  }

  /** Édition : dialogue dédié, thinking choisi **parmi les paliers** (D-M7). */
  function openEdit(model: LlmModelInfo) {
    setDialog({ mode: "edit", model });
    onError(null);
  }

  return (
    <>
      <Panel
        className="mb-5"
        title={t("models.models.added_title")}
        actions={
          canWrite && (
            <Button onClick={() => setDialog({ mode: "add" })}>
              {label("models.action.add_model")}
            </Button>
          )
        }
      >
        <div className="mb-3 flex flex-wrap items-end gap-3">
          <Field label={t("models.models.select_backend")} className="grow">
            <Select
              value={activeBackend}
              onChange={(e) => setBackendId(e.target.value)}
            >
              {(backends.data ?? []).map((backend) => (
                <option key={backend.id} value={backend.id}>
                  {backend.name}
                </option>
              ))}
            </Select>
          </Field>
          <Field
            label={t("models.models.filter_label")}
            hint={t("models.models.filter_hint")}
            className="grow"
          >
            <TextInput
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
              placeholder={t("models.models.filter_placeholder")}
            />
          </Field>
        </div>
        <p className="mb-3 text-xs text-ink-mute">{t("models.models.added_hint")}</p>
        {addedModels.length === 0 ? (
          <p className="text-sm text-ink-mute">
            {(models.data ?? []).some((model) => model.active)
              ? t("models.models.empty_filtered")
              : t("models.models.empty")}
          </p>
        ) : (
          <Table>
            <thead>
              <tr>
                <TH>{t("models.models.col.model")}</TH>
                <TH>{t("models.models.col.provider")}</TH>
                <TH>{t("models.models.col.context")}</TH>
                <TH />
              </tr>
            </thead>
            <tbody>
              {addedModels.map((model) => (
                <TR key={model.model_name}>
                  <TD className="ui-mono text-xs">{model.model_name}</TD>
                  <TD className="text-xs">{providerName(model)}</TD>
                  <TD className="text-xs">{model.context_window ?? "—"}</TD>
                  <TD>
                    <p className="text-xs text-ink-mute">{profileLine(t, model)}</p>
                    <ReasoningCompatibilityNote
                      t={t}
                      compat={modelCompatibility(model)}
                      className="mt-1"
                    />
                    {canWrite && (
                      <Toolbar>
                        <Button size="sm" variant="secondary" onClick={() => openEdit(model)}>
                          {label("models.action.edit")}
                        </Button>
                        <Button
                          size="sm"
                          variant="danger"
                          onClick={() => void deleteModel(model)}
                        >
                          {label("models.action.delete")}
                        </Button>
                      </Toolbar>
                    )}
                  </TD>
                </TR>
              ))}
            </tbody>
          </Table>
        )}
      </Panel>

      <Panel className="mb-5" title={t("models.models.catalog_title")}>
        <div className="mb-3 flex flex-wrap items-end gap-3">
          <Field
            label={t("models.models.filter_label")}
            hint={t("models.models.filter_hint")}
            className="grow"
          >
            <TextInput
              value={catalogFilter}
              onChange={(e) => setCatalogFilter(e.target.value)}
              placeholder={t("models.models.filter_placeholder")}
            />
          </Field>
          {canWrite && (
            <Button
              variant="secondary"
              busy={refresh.isPending}
              onClick={() => refresh.mutate()}
            >
              {label("models.action.refresh")}
            </Button>
          )}
        </div>
        <p className="mb-3 text-xs text-ink-mute">{t("models.models.catalog_hint")}</p>
        {refreshResult && (
          <p className="mb-3 text-xs">
            {t("models.models.catalog_result", {
              count: refreshResult.models.length,
              ms: refreshResult.latency_ms,
            })}
          </p>
        )}
        {candidates.length === 0 ? (
          <p className="text-sm text-ink-mute">
            {(models.data ?? []).some((model) => !model.active)
              ? t("models.models.catalog_empty_filtered")
              : t("models.models.catalog_empty")}
          </p>
        ) : (
          <Table>
            <thead>
              <tr>
                <TH>{t("models.models.col.model")}</TH>
                <TH>{t("models.models.col.context")}</TH>
                <TH />
              </tr>
            </thead>
            <tbody>
              {candidates.map((model) => (
                <TR key={model.model_name}>
                  <TD className="ui-mono text-xs">{model.model_name}</TD>
                  <TD className="text-xs">{model.context_window ?? "—"}</TD>
                  <TD>
                    <p className="text-xs text-ink-mute">{profileLine(t, model)}</p>
                    <ReasoningCompatibilityNote
                      t={t}
                      compat={modelCompatibility(model)}
                      className="mt-1"
                    />
                    {canWrite && (
                      <Toolbar>
                        <Button
                          size="sm"
                          variant="secondary"
                          busy={
                            activate.isPending &&
                            activate.variables === model.model_name
                          }
                          onClick={() => activate.mutate(model.model_name)}
                        >
                          {label("models.action.add")}
                        </Button>
                      </Toolbar>
                    )}
                  </TD>
                </TR>
              ))}
            </tbody>
          </Table>
        )}
      </Panel>

      {dialog && (
        <ModelEditDialog
          model={dialog.mode === "edit" ? dialog.model : null}
          saving={save.isPending}
          onSubmit={(body) => save.mutate(body)}
          onCancel={() => setDialog(null)}
        />
      )}
    </>
  );
}

// ---------------------------------------------------------------------- rôles

export function RolesTab({
  canWrite,
  onError,
}: {
  canWrite: boolean;
  onError: (message: string | null) => void;
}) {
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const backends = useQuery({
    queryKey: ["llm-backends"],
    queryFn: () => api<LlmBackendInfo[]>("/llm/backends"),
  });
  const roles = useQuery({
    queryKey: ["llm-roles"],
    queryFn: () => api<LlmRoleAssignment[]>("/llm/roles"),
  });
  const [tests, setTests] = useState<Record<string, LlmTestResult | "pending">>({});

  const invalidate = () => queryClient.invalidateQueries({ queryKey: ["llm-roles"] });

  async function testRole(role: string) {
    setTests((r) => ({ ...r, [role]: "pending" }));
    try {
      const result = await api<LlmTestResult>(`/llm/roles/${role}/test`, {
        method: "POST",
      });
      setTests((r) => ({ ...r, [role]: result }));
    } catch (err) {
      setTests((r) => ({
        ...r,
        [role]: {
          ok: false,
          role,
          model: null,
          latency_ms: null,
          cost_usd: null,
          response: null,
          error: err instanceof Error ? err.message : t("models.error"),
        },
      }));
    }
  }

  return (
    <>
      <HelpNote topic="models.roles" className="mb-5">
        <p>{t("models.roles.intro")}</p>
        <p className="mt-2">{t("models.roles.guide_intro")}</p>
      </HelpNote>
      <div className="space-y-5">
        {(roles.data ?? []).map((role) => (
          <RoleCard
            key={role.role}
            role={role}
            backends={backends.data ?? []}
            canWrite={canWrite}
            testResult={tests[role.role]}
            onTest={() => void testRole(role.role)}
            onSaved={() => {
              onError(null);
              void invalidate();
            }}
            onError={onError}
            confirm={confirm}
          />
        ))}
      </div>
    </>
  );
}

function RoleCard({
  role,
  backends,
  canWrite,
  testResult,
  onTest,
  onSaved,
  onError,
  confirm,
}: {
  role: LlmRoleAssignment;
  backends: LlmBackendInfo[];
  canWrite: boolean;
  testResult: LlmTestResult | "pending" | undefined;
  onTest: () => void;
  onSaved: () => void;
  onError: (message: string | null) => void;
  confirm: ReturnType<typeof useConfirm>;
}) {
  const { t, label } = useI18n();
  const queryClient = useQueryClient();
  // Modèles **ajoutés** à l'instance, tous backends : un seul choix
  // « backend - modèle » (D-M14 : la page Rôles ne choisit que parmi des
  // objets déjà validés — un modèle jamais ajouté n'est pas listé).
  const catalog = useQuery({
    queryKey: ["llm-catalog"],
    queryFn: () => api<LlmCatalog>("/llm/catalog"),
  });
  const backendName = (id: string) =>
    backends.find((backend) => backend.id === id)?.name ?? id;
  // Valeur du select : `backend_id:model_name` — l'id backend ne contient pas
  // de « : », la coupure se fait donc sur le premier.
  const decodeChoice = (value: string): { backend_id: string; model: string } => {
    const split = value.indexOf(":");
    return split === -1
      ? { backend_id: form.backend_id, model: value }
      : { backend_id: value.slice(0, split), model: value.slice(split + 1) };
  };
  const [form, setForm] = useState({
    backend_id: role.backend_id ?? backends[0]?.id ?? "",
    model: role.model ?? "",
    max_token: role.max_token ?? "",
    temperature: role.temperature ?? "",
    effort_ladder: role.effort_ladder.join(", "),
    output_mode: role.output_mode,
    reason: "",
  });
  // Leviers de raisonnement du ROLE (migration 0030) : etat local du formulaire,
  // bornes lues sur le profil publie du modele choisi.
  const [reasoning, setReasoning] = useState<RoleReasoningForm>(() =>
    roleReasoningFromRole(role),
  );
  // Le défaut de sortie structurée suit le modèle choisi ; un réglage explicite
  // de l'admin ne se laisse plus écraser (`outputTouched`).
  const [outputTouched, setOutputTouched] = useState(role.assigned);
  const selectedModel = (catalog.data?.models ?? []).find(
    (candidate) =>
      candidate.backend_id === form.backend_id && candidate.model_name === form.model,
  );
  const reasoningProfile = selectedModel?.reasoning_options ?? null;
  const reasoningProfileType = (reasoningProfile?.type ?? null) as ReasoningProfileType;
  const effortLevels =
    reasoningProfileType === "effort" ? (reasoningProfile?.values ?? []) : [];
  const thinkingOff = reasoning.thinking === "off";
  const showEffort = reasoningProfileType === null || reasoningProfileType === "effort";
  const showBudget = reasoningProfileType === "budget_tokens";
  // Garde de borne : le modele choisi peut-il porter le raisonnement demande ?
  const selectedCompatibility = selectedModel
    ? modelCompatibility(selectedModel)
    : reasoningCompatibility(null);
  const guardBlocked = selectedModel
    ? reasoningGuardBlocks(selectedCompatibility, reasoning)
    : false;
  const guardMessageKey =
    selectedCompatibility.reason === "reasoning_mandatory"
      ? "models.roles.reasoning_guard_mandatory"
      : "models.roles.reasoning_guard_blocked";
  const defaultOutputMode = (backendId: string, model: string) => {
    const entry = (catalog.data?.models ?? []).find(
      (candidate) => candidate.backend_id === backendId && candidate.model_name === model,
    );
    // `json_schema` quand le modèle le permet (disponibilité publiée ou carte
    // du SDK) ; sinon la valeur du rôle (D-M9).
    return entry?.supports_structured_output ? "json_schema" : role.output_mode;
  };
  const choices = (catalog.data?.models ?? [])
    .map((entry) => ({
      value: `${entry.backend_id}:${entry.model_name}`,
      label: `${backendName(entry.backend_id)} - ${entry.model_name}`,
    }))
    .sort((a, b) => a.label.localeCompare(b.label));
  // L'affectation courante peut viser un modèle retiré du catalogue : la
  // garder en option pour ne jamais perdre l'assignation silencieusement.
  const currentValue = form.model ? `${form.backend_id}:${form.model}` : "";
  if (currentValue && !choices.some((choice) => choice.value === currentValue)) {
    choices.unshift({ value: currentValue, label: `${backendName(form.backend_id)} - ${form.model}` });
  }

  const save = useMutation({
    mutationFn: (body: Record<string, unknown>) =>
      api<LlmRoleAssignment>(`/llm/roles/${role.role}`, {
        method: "PUT",
        body: JSON.stringify(body),
      }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["llm-config"] });
      onSaved();
    },
    onError: (err) => onError(err instanceof Error ? err.message : t("models.error")),
  });

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (guardBlocked) {
      onError(t(guardMessageKey));
      return;
    }
    const ladder = form.effort_ladder
      .split(",")
      .map((item) => item.trim())
      .filter(Boolean);
    const body = {
      backend_id: form.backend_id,
      model: form.model,
      max_token: form.max_token ? Number(form.max_token) : null,
      temperature: form.temperature === "" ? null : Number(form.temperature),
      ...roleReasoningPayload(reasoning, reasoningProfileType),
      effort_ladder: ladder.length ? ladder : null,
      output_mode: form.output_mode,
      reason: form.reason || null,
    };
    // Aperçu d'impact (§7.4) puis confirmation — jamais d'enregistrement à
    // l'aveugle sur un changement qui re-traite du corpus.
    try {
      const impact = await api<LlmRoleImpact>(
        `/llm/roles/${role.role}/impact?` +
          new URLSearchParams({
            backend_id: String(body.backend_id),
            model: String(body.model),
            ...(body.max_token
              ? { max_token: String(body.max_token) }
              : // Champ vidé : la sauvegarde retire le plafond (`max_token: null`
                // → le spec change et invalide). L'aperçu doit projeter ce
                // retrait, pas « conserver la valeur courante ».
                { clear_max_token: "true" }),
            ...(body.temperature === null
              ? // Champ vidé : retrait du réglage (le défaut du rôle s'applique).
                { clear_temperature: "true" }
              : { temperature: String(body.temperature) }),
            ...(ladder.length ? { effort_ladder: ladder.join(",") } : {}),
            ...roleReasoningImpactParams(reasoning, reasoningProfileType),
            output_mode: String(body.output_mode),
          }),
      );
      const ok = await confirm({
        title: t("models.roles.impact_title"),
        message: impact.changed ? impact.message : t("models.roles.impact_none"),
        consequences: impact.changed
          ? [
              impact.global_impact ? t("models.roles.impact_global") : "",
              t("models.roles.spec", { spec: impact.new_spec }),
            ].filter(Boolean)
          : [],
        topic: "models.impact",
        confirmLabel: t("models.roles.impact_confirm"),
        danger: impact.changed,
      });
      if (ok) save.mutate(body);
    } catch (err) {
      onError(err instanceof Error ? err.message : t("models.error"));
    }
  }

  return (
    <Panel
      title={
        <span className="flex items-center gap-2">
          {role.role}
          {!role.assigned && (
            <Chip tone={role.fallback ? "neutral" : "warn"}>
              {role.fallback
                ? t("models.roles.optional_fallback", { role: role.fallback })
                : t("models.roles.unassigned")}
            </Chip>
          )}
          <HelpTip topic="models.roles" />
        </span>
      }
    >
      <HelpNote topic="models.roles" className="mb-4" title={t("models.roles.guide_title")}>
        <p>
          <strong>{t("models.roles.guide_qualities")}</strong> —{" "}
          {t(`${role.guide_key}.qualities`)}
        </p>
        <p className="mt-1">
          <strong>{t("models.roles.guide_thinking")}</strong> —{" "}
          {t(`${role.guide_key}.thinking`)}
        </p>
        <p className="mt-1">
          <strong>{t("models.roles.guide_method")}</strong> —{" "}
          {t(`${role.guide_key}.method`)}
        </p>
      </HelpNote>
      {role.spec && (
        <p className="mb-3 ui-mono text-xs text-ink-mute">
          {t("models.roles.spec", { spec: role.spec })}
        </p>
      )}
      <form onSubmit={submit} className="grid gap-3.5 sm:grid-cols-2">
        <HelpField
          topic="models.roles"
          label={t("models.roles.field.model")}
          hint={t("models.roles.field.model_pick_hint")}
        >
          <Select
            value={currentValue}
            onChange={(e) => {
              const choice = decodeChoice(e.target.value);
              setForm({
                ...form,
                ...choice,
                output_mode: outputTouched
                  ? form.output_mode
                  : defaultOutputMode(choice.backend_id, choice.model),
              });
            }}
            disabled={!canWrite}
            required
          >
            <option value="">{t("models.roles.field.model_placeholder")}</option>
            {choices.map((choice) => (
              <option key={choice.value} value={choice.value}>
                {choice.label}
              </option>
            ))}
          </Select>
        </HelpField>
        {selectedModel && (
          <div className="sm:col-span-2">
            <ReasoningCompatibilityNote t={t} compat={selectedCompatibility} />
            {guardBlocked && (
              <p className="mt-1 text-xs font-medium text-danger">{t(guardMessageKey)}</p>
            )}
          </div>
        )}
        <Field label={t("models.roles.field.max_token")}>
          <TextInput
            type="number"
            min={1}
            value={form.max_token}
            onChange={(e) => setForm({ ...form, max_token: e.target.value })}
            disabled={!canWrite}
          />
        </Field>
        <HelpField
          topic="models.impact"
          label={t("models.roles.field.temperature")}
          hint={t("models.roles.field.temperature_hint")}
        >
          <TextInput
            type="number"
            min={0}
            max={2}
            step={0.1}
            value={form.temperature}
            onChange={(e) => setForm({ ...form, temperature: e.target.value })}
            disabled={!canWrite}
          />
        </HelpField>
        <HelpField
          topic="models.thinking"
          label={t("models.roles.field.thinking")}
          hint={t("models.roles.field.thinking_hint")}
        >
          <Select
            value={reasoning.thinking}
            onChange={(e) =>
              setReasoning({
                ...reasoning,
                thinking: e.target.value as RoleReasoningForm["thinking"],
              })
            }
            disabled={!canWrite}
          >
            <option value="inherit">{t("models.roles.field.thinking_inherit")}</option>
            <option value="on">{t("models.roles.field.thinking_on")}</option>
            <option value="off">{t("models.roles.field.thinking_off")}</option>
          </Select>
        </HelpField>
        {showEffort && (
          <HelpField
            topic="models.thinking"
            label={t("models.roles.field.effort")}
            hint={
              effortLevels.length > 0
                ? t("models.roles.field.effort_hint_published")
                : t("models.roles.field.effort_hint_free")
            }
          >
            {effortLevels.length > 0 ? (
              <Select
                value={reasoning.reasoning_effort}
                onChange={(e) =>
                  setReasoning({ ...reasoning, reasoning_effort: e.target.value })
                }
                disabled={!canWrite || thinkingOff}
              >
                <option value="">—</option>
                {effortLevels.map((level) => (
                  <option key={level} value={level}>
                    {level}
                  </option>
                ))}
                {reasoning.reasoning_effort &&
                  !effortLevels.includes(reasoning.reasoning_effort) && (
                    <option value={reasoning.reasoning_effort}>
                      {reasoning.reasoning_effort}
                    </option>
                  )}
              </Select>
            ) : (
              <TextInput
                value={reasoning.reasoning_effort}
                onChange={(e) =>
                  setReasoning({ ...reasoning, reasoning_effort: e.target.value })
                }
                disabled={!canWrite || thinkingOff}
              />
            )}
          </HelpField>
        )}
        {showBudget && (
          <HelpField
            topic="models.thinking"
            label={t("models.roles.field.budget")}
            hint={t("models.roles.field.budget_hint")}
          >
            <TextInput
              type="number"
              min={reasoningProfile?.min ?? 1}
              max={reasoningProfile?.max}
              value={reasoning.reasoning_budget}
              onChange={(e) =>
                setReasoning({ ...reasoning, reasoning_budget: e.target.value })
              }
              disabled={!canWrite || thinkingOff}
            />
          </HelpField>
        )}
        <HelpField
          topic="models.impact"
          label={t("models.roles.field.ladder")}
          hint={t("models.roles.field.ladder_hint")}
        >
          <TextInput
            value={form.effort_ladder}
            onChange={(e) => setForm({ ...form, effort_ladder: e.target.value })}
            disabled={!canWrite}
          />
        </HelpField>
        <Field label={t("models.roles.field.output_mode")}>
          <Select
            value={form.output_mode}
            onChange={(e) => {
              setOutputTouched(true);
              setForm({ ...form, output_mode: e.target.value });
            }}
            disabled={!canWrite}
          >
            {OUTPUT_MODES.map((mode) => (
              <option key={mode} value={mode}>
                {mode}
              </option>
            ))}
          </Select>
        </Field>
        <Toolbar className="items-end">
          {canWrite && (
            <Button
              type="submit"
              variant="primary"
              busy={save.isPending}
              disabled={guardBlocked}
              title={guardBlocked ? t(guardMessageKey) : undefined}
            >
              {label("models.action.save")}
            </Button>
          )}
          {canWrite && (
            <Button
              type="button"
              variant="secondary"
              busy={testResult === "pending"}
              onClick={onTest}
            >
              {label("models.action.test")}
            </Button>
          )}
        </Toolbar>
      </form>
      {testResult && testResult !== "pending" && (
        <p className="mt-2 text-xs">
          {testResult.ok
            ? `${testResult.model} · ${testResult.latency_ms ?? 0} ms · ${testResult.response ?? ""}`
            : testResult.error}
        </p>
      )}
    </Panel>
  );
}

// ------------------------------------------------------------------ réglages

export function SettingsTab({
  canWrite,
  onError,
}: {
  canWrite: boolean;
  onError: (message: string | null) => void;
}) {
  const { t, label } = useI18n();
  const queryClient = useQueryClient();
  const settings = useQuery({
    queryKey: ["llm-settings"],
    queryFn: () => api<LlmSettings>("/llm/settings"),
  });
  const secrets = useQuery({
    queryKey: ["llm-secrets"],
    queryFn: () => api<LlmSecretsStatus>("/llm/secrets/status"),
    enabled: canWrite,
  });
  const versions = useQuery({
    queryKey: ["llm-versions"],
    queryFn: () => api<LlmConfigVersions>("/llm/versions"),
    enabled: canWrite,
  });
  const [values, setValues] = useState<Record<string, string>>({});

  const invalidate = () => queryClient.invalidateQueries({ queryKey: ["llm-settings"] });

  const saveSetting = useMutation({
    mutationFn: (input: { key: string; value: unknown }) =>
      api<LlmSettingInfo>(`/llm/settings/${input.key}`, {
        method: "PUT",
        body: JSON.stringify({ value: input.value }),
      }),
    onSuccess: () => {
      onError(null);
      void invalidate();
    },
    onError: (err) => onError(err instanceof Error ? err.message : t("models.error")),
  });

  const rotate = useMutation({
    mutationFn: () =>
      api<{ rotated: string[]; needs_reentry: string[] }>("/llm/secrets/rotate", {
        method: "POST",
      }),
    onError: (err) => onError(err instanceof Error ? err.message : t("models.error")),
  });

  function rawValue(setting: LlmSettingInfo): string {
    if (setting.key in values) return values[setting.key];
    return setting.value === null || setting.value === undefined
      ? ""
      : String(setting.value);
  }

  function numericRangeError(setting: LlmSettingInfo): string {
    if (setting.minimum !== null && setting.maximum !== null) {
      return t("models.settings.out_of_range", {
        min: setting.minimum,
        max: setting.maximum,
      });
    }
    if (setting.minimum !== null) {
      return t("models.settings.min_value", { min: setting.minimum });
    }
    if (setting.maximum !== null) {
      return t("models.settings.max_value", { max: setting.maximum });
    }
    return t("models.settings.invalid_number");
  }

  function commit(setting: LlmSettingInfo) {
    const raw = rawValue(setting);
    const current = setting.value === undefined ? null : setting.value;

    if (isNumericKind(setting.kind)) {
      const trimmed = raw.trim();
      if (trimmed === "") {
        // Vide n'est accepte que pour les types nullables : un `int`/`float`
        // obligatoire ne doit jamais partir en `null`.
        if (setting.kind !== "int|null") {
          onError(t("models.settings.value_required"));
          return;
        }
        onError(null);
        if (current === null) return;
        saveSetting.mutate({ key: setting.key, value: null });
        return;
      }
      const parsed = Number(trimmed);
      if (
        !Number.isFinite(parsed) ||
        (setting.kind !== "float" && !Number.isInteger(parsed))
      ) {
        onError(t("models.settings.invalid_number"));
        return;
      }
      if (
        (setting.minimum !== null && parsed < setting.minimum) ||
        (setting.maximum !== null && parsed > setting.maximum)
      ) {
        onError(numericRangeError(setting));
        return;
      }
      if (parsed === current) {
        onError(null);
        return;
      }
      onError(null);
      saveSetting.mutate({ key: setting.key, value: parsed });
      return;
    }

    let parsed: unknown = raw;
    if (setting.kind === "bool") parsed = raw === "true";
    else if (setting.kind === "str|null") parsed = raw === "" ? null : raw;
    // Un blur sans modification ne doit rien persister : ecrire la valeur
    // affichee creerait une ligne `app_settings` qui prime sur `.env`.
    if (parsed === current || (parsed === "" && current === null)) return;
    saveSetting.mutate({ key: setting.key, value: parsed });
  }

  return (
    <>
      <HelpNote topic="models.settings" className="mb-5">
        <p>{t("models.settings.intro")}</p>
      </HelpNote>
      <Panel className="mb-5" title={t("models.settings.title")}>
        <div className="grid gap-4 sm:grid-cols-2">
          {(settings.data?.settings ?? []).map((setting) => (
            <div key={setting.key}>
              {setting.kind === "bool" ? (
                <Checkbox
                  label={t(setting.label_key)}
                  hint={t(setting.help_key)}
                  checked={rawValue(setting) === "true"}
                  disabled={!canWrite}
                  onChange={(e) => {
                    setValues({ ...values, [setting.key]: e.target.checked ? "true" : "false" });
                    saveSetting.mutate({
                      key: setting.key,
                      value: e.target.checked,
                    });
                  }}
                />
              ) : (
                <Field label={t(setting.label_key)} hint={t(setting.help_key)}>
                  {setting.kind === "enum" ? (
                    <Select
                      value={rawValue(setting)}
                      disabled={!canWrite}
                      onChange={(e) => {
                        setValues({ ...values, [setting.key]: e.target.value });
                        saveSetting.mutate({ key: setting.key, value: e.target.value });
                      }}
                    >
                      {setting.choices.map((choice) => (
                        <option key={choice} value={choice}>
                          {choice}
                        </option>
                      ))}
                    </Select>
                  ) : (
                    <TextInput
                      type={isNumericKind(setting.kind) ? "number" : "text"}
                      min={isNumericKind(setting.kind) ? (setting.minimum ?? undefined) : undefined}
                      max={isNumericKind(setting.kind) ? (setting.maximum ?? undefined) : undefined}
                      step={setting.kind === "float" ? "any" : isNumericKind(setting.kind) ? 1 : undefined}
                      value={rawValue(setting)}
                      disabled={!canWrite}
                      onChange={(e) =>
                        setValues({ ...values, [setting.key]: e.target.value })
                      }
                      onBlur={() => commit(setting)}
                    />
                  )}
                </Field>
              )}
              {setting.restart && (
                <p className="mt-1 text-xs text-ink-mute">
                  {t("models.settings.restart_note", { key: setting.key })}
                </p>
              )}
            </div>
          ))}
        </div>
      </Panel>

      {canWrite && (
        <Panel className="mb-5" title={t("models.secrets.title")}>
          <p className="text-sm">
            {secrets.data?.master_key_state === "ok"
              ? t("models.secrets.master_key_ok")
              : secrets.data
                ? t(masterKeyProblemKey(secrets.data.master_key_state), {
                    min: secrets.data.master_key_min_len,
                  })
                : t("models.secrets.master_key_missing")}
          </p>
          <Toolbar className="mt-3">
            <Button
              variant="secondary"
              busy={rotate.isPending}
              disabled={secrets.data?.master_key_state !== "ok"}
              onClick={() => rotate.mutate()}
            >
              {label("models.action.rotate")}
            </Button>
          </Toolbar>
          {rotate.data && (
            <p className="mt-2 text-xs">
              {t("models.secrets.rotate_done", { count: rotate.data.rotated.length })}
              {rotate.data.needs_reentry.length > 0 &&
                ` · ${t("models.secrets.needs_reentry", {
                  names: rotate.data.needs_reentry.join(", "),
                })}`}
            </p>
          )}
        </Panel>
      )}

      {canWrite && (
        <Panel className="mb-5" title={t("models.export.title")}>
          <p className="text-xs text-ink-mute">{t("models.export.hint")}</p>
          <Toolbar className="mt-2">
            <a className={""} href="/api/llm/export" download>
              <Button variant="secondary" type="button">
                {label("models.action.export_json")}
              </Button>
            </a>
          </Toolbar>
        </Panel>
      )}

      {canWrite && (
        <Panel title={t("models.versions.title")}>
          <p className="mb-3 text-xs text-ink-mute">{t("models.versions.note")}</p>
          <Table>
            <thead>
              <tr>
                <TH>#</TH>
                <TH>{t("models.versions.title")}</TH>
                <TH>at</TH>
              </tr>
            </thead>
            <tbody>
              {(versions.data?.versions ?? []).length === 0 ? (
                <TEmpty colSpan={3}>—</TEmpty>
              ) : (
                (versions.data?.versions ?? []).map((row) => (
                  <TR key={row.version}>
                    <TD className="ui-mono text-xs">v{row.version}</TD>
                    <TD className="text-xs">{row.reason ?? "—"}</TD>
                    <TD className="text-xs text-ink-mute">{row.created_at ?? "—"}</TD>
                  </TR>
                ))
              )}
            </tbody>
          </Table>
        </Panel>
      )}
    </>
  );
}
