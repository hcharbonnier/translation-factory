/** Espace admin Modèles (M4) : backends, modèles, rôles, réglages (§7 du plan).
 *
 * Trois écrans en cascade (D-M14) + Réglages : chaque écran ne dépend que du
 * précédent. Écriture réservée à `admin` (D-M10) ; la lecture et les tests
 * restent ouverts à `editor`. Les secrets ne sortent jamais : la clé API est en
 * écriture seule (D-M11), l'aperçu d'impact (§7.4) précède tout changement de
 * rôle.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import {
  api,
  type LlmBackendInfo,
  type LlmBackendInput,
  type LlmBackendTest,
  type LlmCatalog,
  type LlmConfig,
  type LlmConfigVersions,
  type LlmModelInfo,
  type LlmModelInput,
  type LlmModelsRefresh,
  type LlmProviderPreset,
  type LlmRoleAssignment,
  type LlmRoleImpact,
  type LlmSecretsStatus,
  type LlmSettingInfo,
  type LlmSettings,
  type LlmTestResult,
} from "../api";
import { useAuth } from "../auth";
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

type TabKey = "backends" | "models" | "roles" | "settings";

const PROTOCOLS = ["openai_chat", "openai_responses"];
const OUTPUT_MODES = ["tool_call", "json_schema", "auto"];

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
    { key: "backends", label: label("models.tab.backends") },
    { key: "models", label: label("models.tab.models") },
    { key: "roles", label: label("models.tab.roles") },
    { key: "settings", label: label("models.tab.settings") },
  ];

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
        <BackendsTab canWrite={canWrite} onError={setError} />
      )}
      {tab === "models" && <ModelsTab canWrite={canWrite} onError={setError} />}
      {tab === "roles" && <RolesTab canWrite={canWrite} onError={setError} />}
      {tab === "settings" && <SettingsTab canWrite={canWrite} onError={setError} />}
    </section>
  );
}

// ------------------------------------------------------------------ backends

function BackendsTab({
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
  const [form, setForm] = useState<LlmBackendInput & { headers_text: string }>({
    name: "",
    provider: "openai_compatible",
    protocol: "openai_chat",
    base_url: "",
    api_key: "",
    headers_text: "",
    timeout_s: 600,
    max_concurrency: 0,
    enabled: true,
  });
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
      setForm({ ...form, name: "", base_url: "", api_key: "", headers_text: "" });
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
    save.mutate({
      name: form.name,
      provider: form.provider,
      protocol: activePreset?.protocols[0] ?? form.protocol,
      base_url: isCustom ? form.base_url : (activePreset?.base_url ?? form.base_url),
      api_key: form.api_key || undefined,
      extra_headers: headers,
      timeout_s: form.timeout_s,
      max_concurrency: form.max_concurrency,
      enabled: form.enabled,
    });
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
        <Panel title={label("models.action.add_backend")}>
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
              hint={t("models.backends.form.api_key_hint")}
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
                onChange={(e) => setForm({ ...form, timeout_s: Number(e.target.value) })}
              />
            </Field>
            <Field label={t("models.backends.form.concurrency")}>
              <TextInput
                type="number"
                min={0}
                value={form.max_concurrency ?? 0}
                onChange={(e) => setForm({ ...form, max_concurrency: Number(e.target.value) })}
              />
            </Field>
            <Checkbox
              label={t("models.backends.form.enabled")}
              checked={form.enabled ?? true}
              onChange={(e) => setForm({ ...form, enabled: e.target.checked })}
            />
            <div className="sm:col-span-2">
              <Button type="submit" busy={save.isPending}>
                {label("models.action.save")}
              </Button>
            </div>
          </form>
        </Panel>
      )}
    </>
  );
}

// -------------------------------------------------------------------- modèles

function ModelsTab({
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
  const activeBackend = backendId || backends.data?.[0]?.id || "";
  const models = useQuery({
    queryKey: ["llm-models", activeBackend],
    queryFn: () => api<LlmModelInfo[]>(`/llm/backends/${activeBackend}/models`),
    enabled: Boolean(activeBackend),
  });
  const [form, setForm] = useState<LlmModelInput>({
    model_name: "",
    source: "manual",
  });
  const [published, setPublished] = useState<LlmModelInfo["reasoning_options"]>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const [filter, setFilter] = useState("");

  /** Mots saisis → tous doivent apparaître (ET), casse et accents ignorés. */
  function matchesWords(model: LlmModelInfo, words: string[]): boolean {
    const norm = (text: string) =>
      text.toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "");
    const haystack = norm(`${model.model_name} ${model.source}`);
    return words.every((word) => haystack.includes(norm(word)));
  }

  // Modèles ajoutés à la main d'abord (§7.2 : la sélection se fait parmi eux),
  // puis alphabétique ; le filtre réduit la liste affichée.
  const visibleModels = (models.data ?? [])
    .filter((model) =>
      matchesWords(model, filter.split(/\s+/).filter(Boolean)),
    )
    .sort((a, b) => {
      const rank = (m: LlmModelInfo) => (m.source === "manual" ? 0 : 1);
      return rank(a) - rank(b) || a.model_name.localeCompare(b.model_name);
    });

  const invalidate = () =>
    queryClient.invalidateQueries({ queryKey: ["llm-models"] });

  const save = useMutation({
    mutationFn: (body: LlmModelInput) =>
      api<LlmModelInfo>(`/llm/backends/${activeBackend}/models`, {
        method: "POST",
        body: JSON.stringify(body),
      }),
    onSuccess: () => {
      setForm({ model_name: "", source: "manual" });
      setPublished(null);
      setEditing(null);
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
    onSuccess: () => void invalidate(),
    onError: (err) => onError(err instanceof Error ? err.message : t("models.error")),
  });

  const remove = useMutation({
    mutationFn: (name: string) =>
      api(`/llm/backends/${activeBackend}/models/${name}`, { method: "DELETE" }),
    onSuccess: () => void invalidate(),
    onError: (err) => onError(err instanceof Error ? err.message : t("models.error")),
  });

  function profileLine(model: LlmModelInfo): string {
    const options = model.reasoning_options;
    const parts: string[] = [];
    if (!options) {
      parts.push(t("models.models.profile_none"));
    } else if (options.type === "effort") {
      const values = options.values ?? [];
      parts.push(
        values.length > 0
          ? t("models.models.profile_effort", { values: values.join(", ") })
          : t("models.models.profile_effort_unlisted"),
      );
    } else if (options.type === "toggle") {
      parts.push(t("models.models.profile_toggle"));
    } else {
      parts.push(
        t("models.models.profile_budget", { min: options.min ?? 0, max: options.max ?? 0 }),
      );
    }
    // Coût : carte du SDK, en lecture seule (D-M22) — hors carte / local = 0 $.
    // Repli sur les prix **publiés** par le provider (information, pas la
    // facturation : le budget reste sur la carte du SDK).
    const perM = (value: number | null) =>
      value === null ? "—" : `$${(value * 1_000_000).toFixed(2)}/Mtok`;
    const card = model.sdk_card;
    const published = model.published_card;
    if (card) {
      parts.push(`${perM(card.input_cost_per_mtok)} in · ${perM(card.output_cost_per_mtok)} out`);
    } else if (published) {
      parts.push(
        t("models.models.cost_published", {
          prices: `${perM(published.input_cost_per_mtok)} in · ${perM(published.output_cost_per_mtok)} out`,
        }),
      );
    } else {
      parts.push(t("models.models.cost_off_card"));
    }
    return parts.join(" · ");
  }

  async function deleteModel(model: LlmModelInfo) {
    const ok = await confirm({
      title: t("models.models.delete_title", { name: model.model_name }),
      message: t("models.models.delete_message"),
      topic: "models.thinking",
      confirmLabel: label("models.action.delete"),
      danger: true,
    });
    if (ok) remove.mutate(model.model_name);
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    save.mutate(form);
  }

  /** Édition : le thinking se choisit **parmi les options publiées** (D-M7). */
  function startEdit(model: LlmModelInfo) {
    setPublished(model.reasoning_options);
    setEditing(model.model_name);
    setForm({
      model_name: model.model_name,
      source: model.source,
      context_window: model.context_window,
      supports_structured_output: model.supports_structured_output,
      thinking: model.thinking,
      reasoning_effort: model.reasoning_effort,
      reasoning_budget: model.reasoning_budget,
    });
    onError(null);
  }

  function cancelEdit() {
    setEditing(null);
    setPublished(null);
    setForm({ model_name: "", source: "manual" });
  }

  return (
    <>
      <Panel className="mb-5" title={t("models.models.title")}>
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
        <Field
          label={t("models.models.filter_label")}
          hint={t("models.models.filter_hint")}
          className="mb-3"
        >
          <TextInput
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
            placeholder={t("models.models.filter_placeholder")}
          />
        </Field>
        {visibleModels.length === 0 ? (
          <p className="text-sm text-ink-mute">
            {models.data?.length
              ? t("models.models.empty_filtered")
              : t("models.models.empty")}
          </p>
        ) : (
          <Table>
            <thead>
              <tr>
                <TH>{t("models.models.col.model")}</TH>
                <TH>{t("models.models.col.source")}</TH>
                <TH>{t("models.models.col.context")}</TH>
                <TH>{t("models.models.col.thinking")}</TH>
                <TH>{t("models.models.col.budget")}</TH>
                <TH />
              </tr>
            </thead>
            <tbody>
              {visibleModels.map((model) => (
                <TR key={model.model_name}>
                  <TD className="ui-mono text-xs">{model.model_name}</TD>
                  <TD className="text-xs">{model.source}</TD>
                  <TD className="text-xs">{model.context_window ?? "—"}</TD>
                  <TD className="text-xs">
                    {model.thinking === null
                      ? "—"
                      : model.thinking
                        ? t("models.models.form.thinking_on")
                        : t("models.models.form.thinking_off")}
                    {model.reasoning_effort ? ` · ${model.reasoning_effort}` : ""}
                  </TD>
                  <TD className="text-xs">{model.reasoning_budget ?? "—"}</TD>
                  <TD>
                    <p className="text-xs text-ink-mute">{profileLine(model)}</p>
                    {canWrite && (
                      <Toolbar>
                        <Button size="sm" variant="secondary" onClick={() => startEdit(model)}>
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

      {canWrite && (
        <Panel
          title={
            editing
              ? t("models.models.form.edit_title")
              : label("models.action.add_model")
          }
        >
          <form onSubmit={submit} className="grid gap-3.5 sm:grid-cols-2">
            <HelpField
              topic="models.thinking"
              label={t("models.models.form.model")}
              hint={t("models.models.form.model_hint")}
            >
              <TextInput
                value={form.model_name}
                onChange={(e) => setForm({ ...form, model_name: e.target.value })}
                required
                disabled={editing !== null}
              />
            </HelpField>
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
            <HelpField
              topic="models.thinking"
              label={t("models.models.form.thinking")}
            >
              <Select
                value={
                  form.thinking === null || form.thinking === undefined
                    ? ""
                    : form.thinking
                      ? "on"
                      : "off"
                }
                onChange={(e) =>
                  setForm({
                    ...form,
                    thinking: e.target.value === "" ? null : e.target.value === "on",
                  })
                }
              >
                <option value="">—</option>
                <option value="on">{t("models.models.form.thinking_on")}</option>
                <option value="off">{t("models.models.form.thinking_off")}</option>
              </Select>
            </HelpField>
            <HelpField topic="models.thinking" label={t("models.models.form.effort")}>
              {published?.type === "effort" && (published.values ?? []).length > 0 ? (
                <Select
                  value={form.reasoning_effort ?? ""}
                  onChange={(e) =>
                    setForm({ ...form, reasoning_effort: e.target.value || null })
                  }
                >
                  <option value="">—</option>
                  {(published.values ?? []).map((value) => (
                    <option key={value} value={value}>
                      {value}
                    </option>
                  ))}
                </Select>
              ) : (
                <TextInput
                  value={form.reasoning_effort ?? ""}
                  onChange={(e) =>
                    setForm({
                      ...form,
                      reasoning_effort: e.target.value || null,
                    })
                  }
                />
              )}
            </HelpField>
            {published?.type !== "effort" && (
              <HelpField topic="models.thinking" label={t("models.models.form.budget")}>
                <TextInput
                  type="number"
                  min={published?.type === "budget_tokens" ? published.min ?? 1 : 1}
                  max={published?.type === "budget_tokens" ? published.max : undefined}
                  value={form.reasoning_budget ?? ""}
                  onChange={(e) =>
                    setForm({
                      ...form,
                      reasoning_budget: e.target.value ? Number(e.target.value) : null,
                    })
                  }
                />
              </HelpField>
            )}
            <Checkbox
              label={t("models.models.form.structured")}
              checked={form.supports_structured_output === true}
              onChange={(e) =>
                setForm({
                  ...form,
                  supports_structured_output: e.target.checked ? true : null,
                })
              }
            />
            <div className="flex gap-2 sm:col-span-2">
              <Button type="submit" busy={save.isPending}>
                {editing ? label("models.action.save") : label("models.action.add")}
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

// ---------------------------------------------------------------------- rôles

function RolesTab({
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
  // Catalogue enregistré **tous backends** : un seul choix « backend - modèle »
  // (D-M14 : la page Rôles ne choisit que parmi des objets déjà validés).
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
    effort_ladder: role.effort_ladder.join(", "),
    output_mode: role.output_mode,
    reason: "",
  });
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
    const ladder = form.effort_ladder
      .split(",")
      .map((item) => item.trim())
      .filter(Boolean);
    const body = {
      backend_id: form.backend_id,
      model: form.model,
      max_token: form.max_token ? Number(form.max_token) : null,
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
            ...(ladder.length ? { effort_ladder: ladder.join(",") } : {}),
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
            <Chip tone="warn">{t("models.roles.unassigned")}</Chip>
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
            onChange={(e) =>
              setForm({ ...form, ...decodeChoice(e.target.value) })
            }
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
            onChange={(e) => setForm({ ...form, output_mode: e.target.value })}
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
            <Button type="submit" busy={save.isPending}>
              {t("models.roles.impact_button")}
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

function SettingsTab({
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

  function commit(setting: LlmSettingInfo) {
    const raw = rawValue(setting);
    let parsed: unknown = raw;
    if (setting.kind === "int") parsed = raw === "" ? null : Number.parseInt(raw, 10);
    else if (setting.kind === "float") parsed = raw === "" ? null : Number.parseFloat(raw);
    else if (setting.kind === "bool") parsed = raw === "true";
    else if (setting.kind === "str|null") parsed = raw === "" ? null : raw;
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
                      type={setting.kind === "int" || setting.kind === "float" ? "number" : "text"}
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
