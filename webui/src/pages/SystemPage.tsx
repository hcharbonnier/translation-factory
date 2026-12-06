/** Écran Système (W6.4/W6.5) : santé, budget, langues d'interface, sessions. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import {
  api,
  type Budget,
  type Health,
  type LocaleCoverage,
  type LlmConfig,
  type LocalesCoverage,
  type SessionInfo,
} from "../api";
import { useAuth } from "../auth";
import { HelpNote, HelpTip, useConfirm } from "../help";
import { useI18n } from "../i18n";
import {
  Button,
  Chip,
  PageHeader,
  Panel,
  Progress,
  Select,
  Table,
  TD,
  TH,
  TR,
  TEmpty,
  TextInput,
  Toolbar,
  buttonClass,
} from "../ui";

/** Clés de bundle des états de budget (valeurs renvoyées par l'API). */
const AUTO_KEY: Record<string, string> = {
  ok: "system.budget_auto_ok",
  pause: "system.budget_auto_pause",
  stop: "system.budget_auto_stop",
};

const OPERATOR_KEY: Record<string, string> = {
  running: "system.operator_running",
  paused: "system.operator_paused",
  stopped: "system.operator_stopped",
};

/** Clés de bundle des états de traduction d'une langue. */
const PROGRESS_KEY: Record<string, string> = {
  running: "system.languages_status_running",
  done: "system.languages_status_done",
  error: "system.languages_status_error",
  interrupted: "system.languages_status_interrupted",
};

/** États de service renvoyés par l'API : libellé et ton de la pastille. */
const SERVICE_KEY: Record<string, string> = {
  ok: "system.service_ok",
  down: "system.service_down",
  not_configured: "system.service_not_configured",
};

const SERVICE_TONE: Record<string, "ok" | "danger" | "neutral"> = {
  ok: "ok",
  down: "danger",
  not_configured: "neutral",
};

const BUDGET_RESET_INVALIDATED_KEYS = [
  ["analytics"],
  ["budget"],
  ["works"],
  ["work"],
  ["llm-calls"],
  ["llm-payload"],
  ["live"],
  ["audit-log"],
];

interface LocaleInfoOut {
  code: string;
  label: string;
  origin: string;
  generated_at: string;
  model: string;
  strings: number;
}

interface LocaleListOut {
  locales: LocaleInfoOut[];
  default_locale: string;
}

interface LocaleProgressOut {
  code: string;
  status: string;
  done: number;
  total: number;
  error: string;
  model: string;
  cost_usd: number;
  strings: number;
  started_at: string;
  finished_at: string;
}

/** Jeton CSRF : l'API l'exige pour les écritures. */
function csrfToken(): string | null {
  const match = document.cookie.match(/(?:^|;\s*)factory_csrf=([^;]*)/);
  return match ? decodeURIComponent(match[1]) : null;
}

export function SystemPage() {
  const { hasRole, user } = useAuth();
  const canEdit = hasRole("editor");
  const canAdmin = hasRole("admin");
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const { t, locale, setLocale, locales } = useI18n();
  const [error, setError] = useState<string | null>(null);
  const [localeError, setLocaleError] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [newCode, setNewCode] = useState("");
  const [newLabel, setNewLabel] = useState("");
  const [progress, setProgress] = useState<LocaleProgressOut | null>(null);

  const health = useQuery({ queryKey: ["health"], queryFn: () => api<Health>("/system/health") });
  const budget = useQuery({ queryKey: ["budget"], queryFn: () => api<Budget>("/budget") });
  const llmConfig = useQuery({
    queryKey: ["llm-config"],
    queryFn: () => api<LlmConfig>("/llm/config"),
  });
  const sessions = useQuery({
    queryKey: ["auth-sessions"],
    queryFn: () => api<SessionInfo[]>("/auth/sessions"),
  });
  const localeList = useQuery({
    queryKey: ["locales"],
    queryFn: () => api<LocaleListOut>("/locales"),
  });
  const coverage = useQuery({
    queryKey: ["locales-coverage"],
    queryFn: () => api<LocalesCoverage>("/locales/coverage"),
  });

  const coverageByCode = new Map<string, LocaleCoverage>(
    (coverage.data?.locales ?? []).map((item) => [item.code, item]),
  );
  // La langue source est designee par son code, pas par le generateur : un
  // bundle cible ancien sans generateur reste une traduction modifiable.
  const sourceCode =
    coverage.data?.default_locale ?? localeList.data?.default_locale ?? "en";

  // La liste du client peut être plus récente que celle connue du front.
  const availableLocales: LocaleInfoOut[] = (localeList.data?.locales ?? locales).map((item) => ({
    code: item.code,
    label: item.label,
    origin: item.origin,
    generated_at: item.generated_at ?? "",
    model: item.model ?? "",
    strings: item.strings ?? 0,
  }));

  const onError = (err: unknown) => setError(err instanceof Error ? err.message : t("common.error"));

  const budgetCmd = useMutation({
    mutationFn: (action: string) =>
      api<Budget>(`/budget/${action}`, { method: "POST", body: JSON.stringify({}) }),
    onSuccess: () => {
      setError(null);
      void queryClient.invalidateQueries({ queryKey: ["budget"] });
    },
    onError,
  });

  const budgetReset = useMutation({
    mutationFn: () =>
      api<Budget>("/budget/reset", { method: "POST", body: JSON.stringify({}) }),
    onSuccess: () => {
      setError(null);
      for (const key of BUDGET_RESET_INVALIDATED_KEYS) {
        void queryClient.invalidateQueries({ queryKey: key });
      }
    },
    onError,
  });

  const revoke = useMutation({
    mutationFn: (id: number) => api<{ ok: boolean }>(`/auth/sessions/${id}`, { method: "DELETE" }),
    onSuccess: () => {
      setError(null);
      void queryClient.invalidateQueries({ queryKey: ["auth-sessions"] });
    },
    onError,
  });

  async function revokeSession(session: SessionInfo) {
    const ok = await confirm({
      title: t("system.sessions.close_title"),
      message: t("system.sessions.close_message"),
      topic: "sys.sessions",
      confirmLabel: t("system.sessions.close_confirm"),
      danger: true,
    });
    if (ok) {
      revoke.mutate(session.id);
    }
  }

  async function budgetAction(action: "pause" | "resume" | "stop") {
    if (action === "stop") {
      const ok = await confirm({
        title: t("system.budget.stop_title"),
        message: t("system.budget.stop_message"),
        topic: "sys.budget",
        consequences: [
          t("system.budget.stop_consequence_1"),
          t("system.budget.stop_consequence_2"),
          t("system.budget.stop_consequence_3"),
        ],
        confirmLabel: t("system.budget.stop_confirm"),
        danger: true,
      });
      if (!ok) {
        return;
      }
    }
    budgetCmd.mutate(action);
  }

  async function resetBudgetHistory() {
    const ok = await confirm({
      title: t("system.budget.reset_title"),
      message: t("system.budget.reset_message"),
      topic: "sys.budget",
      consequences: [
        t("system.budget.reset_consequence_1"),
        t("system.budget.reset_consequence_2"),
        t("system.budget.reset_consequence_3"),
      ],
      confirmLabel: t("system.budget.reset_confirm"),
      danger: true,
    });
    if (ok) {
      budgetReset.mutate();
    }
  }

  async function requestTranslation(code: string, label: string): Promise<boolean> {
    setLocaleError(null);
    try {
      const started = await api<LocaleProgressOut>("/locales", {
        method: "POST",
        body: JSON.stringify({ code: code.trim(), label: label.trim() }),
      });
      setProgress(started);
      void queryClient.invalidateQueries({ queryKey: ["locales-coverage"] });
      return true;
    } catch (err) {
      setLocaleError(err instanceof Error ? err.message : t("common.error"));
      return false;
    }
  }

  async function startTranslation(event: FormEvent) {
    event.preventDefault();
    const started = await requestTranslation(newCode, newLabel);
    if (started) {
      setAdding(false);
      setNewCode("");
      setNewLabel("");
    }
  }

  function updateTranslation(item: LocaleInfoOut) {
    void requestTranslation(item.code, item.label);
  }

  async function deleteLocale(item: LocaleInfoOut) {
    const ok = await confirm({
      title: t("system.languages_delete_title"),
      message: t("system.languages_delete_message"),
      confirmLabel: t("system.languages_delete_confirm"),
      danger: true,
    });
    if (!ok) {
      return;
    }
    setLocaleError(null);
    try {
      const token = csrfToken();
      const response = await fetch(`/api/locales/${encodeURIComponent(item.code)}`, {
        method: "DELETE",
        credentials: "include",
        headers: token ? { "X-CSRF-Token": token } : undefined,
      });
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      void queryClient.invalidateQueries({ queryKey: ["locales"] });
    } catch (err) {
      setLocaleError(err instanceof Error ? err.message : t("common.error"));
    }
  }

  // Traduction d'une langue : on suit l'avancement jusqu'au bout.
  useEffect(() => {
    if (!progress || progress.status !== "running") {
      return;
    }
    const timer = setTimeout(() => {
      void api<LocaleProgressOut>(`/locales/${encodeURIComponent(progress.code)}/progress`)
        .then((next) => {
          setProgress(next);
          if (next.status === "done" || next.status === "error") {
            void queryClient.invalidateQueries({ queryKey: ["locales"] });
            void queryClient.invalidateQueries({ queryKey: ["locales-coverage"] });
          }
        })
        .catch((err) => {
          setLocaleError(err instanceof Error ? err.message : t("common.error"));
          setProgress((current) => (current ? { ...current, status: "error" } : current));
        });
    }, 2000);
    return () => clearTimeout(timer);
  }, [progress, queryClient, t]);

  const autoLabel = budget.data ? AUTO_KEY[budget.data.auto_status] : undefined;
  const operatorLabel = budget.data ? OPERATOR_KEY[budget.data.operator_state] : undefined;
  const progressKey = progress ? PROGRESS_KEY[progress.status] : undefined;

  return (
    <section>
      <PageHeader title={t("system.title")} />

      {error && (
        <HelpNote tone="danger" className="mb-4">
          {error}
        </HelpNote>
      )}

      <HelpNote topic="sys.health" className="mb-5">
        <p>{t("system.intro")}</p>
      </HelpNote>

      {/* Santé des services */}
      <Panel
        className="mb-5"
        title={
          <span className="flex items-center gap-1">
            {t("system.services_title")}
            <HelpTip topic="sys.health" />
          </span>
        }
      >
        {health.isLoading && <p className="text-sm text-ink-mute">{t("common.loading")}</p>}
        {health.data && (
          <ul className="space-y-2">
            {health.data.services.map((s) => (
              <li key={s.name} className="flex flex-wrap items-center gap-2.5 text-sm">
                <Chip tone={SERVICE_TONE[s.status] ?? "neutral"}>
                  {t(SERVICE_KEY[s.status] ?? "system.service_down")}
                </Chip>
                <span className="font-medium text-ink">{s.name}</span>
                {s.detail && <span className="text-xs text-ink-mute">{s.detail}</span>}
                {s.backends.length > 0 && (
                  <ul className="mt-1 w-full space-y-1 ps-5">
                    <li className="text-xs font-medium text-ink-mute">
                      {t("system.llm.backends_title")}
                    </li>
                    {s.backends.map((backend) => (
                      <li key={backend.id} className="flex flex-wrap items-center gap-2 text-xs">
                        <Chip tone={backend.ok ? "ok" : "danger"}>
                          {backend.ok
                            ? t("system.llm.backend_ok")
                            : t("system.llm.backend_down")}
                        </Chip>
                        <span className="font-medium text-ink-soft">{backend.name}</span>
                        {backend.status_code != null && (
                          <span className="text-ink-mute">HTTP {backend.status_code}</span>
                        )}
                        {backend.latency_ms != null && (
                          <span className="text-ink-mute">{backend.latency_ms} ms</span>
                        )}
                        {backend.detail && <span className="text-ink-mute">{backend.detail}</span>}
                      </li>
                    ))}
                  </ul>
                )}
              </li>
            ))}
          </ul>
        )}
      </Panel>

      {/* Modèles (encart de l'espace admin, §7.5) */}
      <Panel
        className="mb-5"
        title={
          <span className="flex items-center gap-1">
            {t("models.title")}
            <HelpTip topic="models.overview" />
          </span>
        }
        actions={
          <Link to="/models" className={buttonClass("secondary", "sm")}>
            {t("models.audit.manage_link")}
          </Link>
        }
      >
        <p className="text-sm text-ink-soft">
          {health.data?.services.find((s) => s.name === "llm")?.detail ?? t("common.loading")}
        </p>
        <p className="mt-1 text-xs text-ink-mute">
          {llmConfig.data?.config_ready
            ? t("models.source.db")
            : t("models.source.incomplete")}
        </p>
      </Panel>

      {/* Budget LLM */}
      <Panel
        className="mb-5"
        title={
          <span className="flex items-center gap-1">
            {t("system.budget_title")}
            <HelpTip topic="sys.budget" />
          </span>
        }
        actions={
          canEdit && (
            <>
              <Button size="sm" onClick={() => void budgetAction("pause")}>
                {t("system.budget.pause")}
                <HelpTip topic="sys.budget" />
              </Button>
              <Button size="sm" onClick={() => void budgetAction("resume")}>
                {t("system.budget.resume")}
                <HelpTip topic="sys.budget" />
              </Button>
              <Button size="sm" variant="quiet" onClick={() => void budgetAction("stop")}>
                {t("system.budget.stop")}
                <HelpTip topic="job.stop" />
              </Button>
              <Button
                size="sm"
                variant="quiet"
                disabled={budgetReset.isPending}
                onClick={() => void resetBudgetHistory()}
              >
                {budgetReset.isPending
                  ? t("system.budget.reset_pending")
                  : t("system.budget.reset")}
              </Button>
            </>
          )
        }
      >
        {budget.data && (
          <>
            <p className="mb-3 text-sm text-ink-soft">
              {t("system.budget_summary", {
                spent: budget.data.spent_usd.toFixed(6),
                limit: budget.data.limit_usd.toFixed(2),
                ratio: (budget.data.ratio * 100).toFixed(1),
                auto: autoLabel ? t(autoLabel) : budget.data.auto_status,
                operator: operatorLabel ? t(operatorLabel) : budget.data.operator_state,
              })}
            </p>
            <Progress
              label={t("system.budget_title")}
              value={Math.min(1, budget.data.ratio)}
              tone={
                budget.data.ratio >= 1 ? "danger" : budget.data.ratio >= 0.9 ? "warn" : "ok"
              }
            />
            <p className="mt-3 text-xs text-ink-mute">{t("system.budget_note")}</p>
          </>
        )}
      </Panel>

      {/* Langues de l'interface */}
      <Panel
        className="mb-5"
        title={t("system.languages_title")}
        description={t("system.languages_intro")}
        actions={
          <label className="flex items-center gap-2 text-sm text-ink-soft">
            {t("system.languages_selector")}
            <Select
              className="w-44"
              value={locale}
              onChange={(event) => setLocale(event.target.value)}
            >
              {availableLocales.map((item) => (
                <option key={item.code} value={item.code}>
                  {item.label}
                </option>
              ))}
            </Select>
          </label>
        }
      >
        {coverage.data && coverage.data.needs_update > 0 && (
          <HelpNote tone="warning" className="mb-3">
            {t("system.languages_update_banner", { count: coverage.data.needs_update })}
          </HelpNote>
        )}

        {coverage.isError && (
          <HelpNote tone="danger" className="mb-3">
            {t("system.languages_coverage_error")}
          </HelpNote>
        )}

        {progress && progressKey && (
          <p className="mb-3 text-sm text-ink-soft">
            {t(progressKey)}
            {progress.status === "running" && (
              <> — {t("system.languages_progress", { done: progress.done, total: progress.total })}</>
            )}
            {progress.status === "error" && progress.error && <> — {progress.error}</>}
          </p>
        )}

        {localeError && (
          <HelpNote tone="danger" className="mb-3">
            {localeError}
          </HelpNote>
        )}

        <Table>
          <thead>
            <tr>
              <TH>{t("system.languages_language_header")}</TH>
              <TH>{t("system.languages_code_header")}</TH>
              <TH>{t("system.languages_origin_header")}</TH>
              <TH>{t("system.languages_coverage_header")}</TH>
              <TH />
            </tr>
          </thead>
          <tbody>
            {availableLocales.map((item) => {
              const cov = coverageByCode.get(item.code);
              const isSource = item.code === sourceCode;
              const upToDate = cov?.up_to_date ?? isSource;
              const running =
                progress?.code === item.code && progress.status === "running";
              return (
                <TR key={item.code}>
                  <TD>
                    <span className="flex items-center gap-2">
                      <span className="font-medium">{item.label}</span>
                      {item.code === locale && (
                        <Chip tone="run">{t("system.languages_current")}</Chip>
                      )}
                    </span>
                  </TD>
                  <TD className="ui-mono">{item.code}</TD>
                  <TD className="text-xs text-ink-mute">
                    {isSource
                      ? t("system.languages_origin_source")
                      : t("system.languages_origin_translated")}
                    {item.model && (
                      <span className="ms-1">
                        ({t("system.languages_model", { model: item.model })})
                      </span>
                    )}
                  </TD>
                  <TD className="text-xs text-ink-mute">
                    {cov ? (
                      <span className="flex flex-col gap-1">
                        <span className="tabular-nums">
                          {t("system.languages_coverage", {
                            translated: cov.translated,
                            total: cov.total,
                          })}
                        </span>
                        {cov.missing > 0 && (
                          <span>{t("system.languages_missing", { count: cov.missing })}</span>
                        )}
                        {cov.source_changed && (
                          <Chip tone="warn">{t("system.languages_source_changed")}</Chip>
                        )}
                        {upToDate && <Chip tone="ok">{t("system.languages_up_to_date")}</Chip>}
                        {cov.missing_keys.length > 0 && (
                          <span className="ui-mono break-all">
                            {t("system.languages_missing_sample", {
                              keys: cov.missing_keys.join(", "),
                            })}
                          </span>
                        )}
                      </span>
                    ) : item.strings > 0 ? (
                      t("system.languages_strings", { count: item.strings })
                    ) : (
                      "—"
                    )}
                  </TD>
                  <TD>
                    <Toolbar>
                      {canEdit && !isSource && cov && !upToDate && (
                        <Button
                          size="sm"
                          variant="primary"
                          disabled={running}
                          onClick={() => updateTranslation(item)}
                        >
                          {t("system.languages_update")}
                        </Button>
                      )}
                      {item.code !== locale && (
                        <Button size="sm" onClick={() => setLocale(item.code)}>
                          {t("system.languages_use")}
                        </Button>
                      )}
                      {canAdmin && !isSource && (
                        <Button size="sm" variant="quiet" onClick={() => void deleteLocale(item)}>
                          {t("system.languages_delete")}
                        </Button>
                      )}
                    </Toolbar>
                  </TD>
                </TR>
              );
            })}
          </tbody>
        </Table>

        <p className="mt-3 text-xs text-ink-mute">{t("system.languages_update_note")}</p>

        {canEdit && !adding && (
          <Button className="mt-3.5" onClick={() => setAdding(true)}>
            {t("system.languages_add")}
          </Button>
        )}

        {canEdit && adding && (
          <form
            onSubmit={(e) => void startTranslation(e)}
            className="mt-3.5 flex flex-wrap items-end gap-3"
          >
            <label className="text-xs font-medium text-ink-soft">
              {t("system.languages_code")}
              <TextInput
                className="mt-1 w-28"
                value={newCode}
                onChange={(event) => setNewCode(event.target.value)}
                placeholder={t("system.languages_code_placeholder")}
              />
            </label>
            <label className="text-xs font-medium text-ink-soft">
              {t("system.languages_name")}
              <TextInput
                className="mt-1 w-44"
                value={newLabel}
                onChange={(event) => setNewLabel(event.target.value)}
                placeholder={t("system.languages_name_placeholder")}
              />
            </label>
            <Button type="submit" variant="primary" disabled={!newCode.trim()}>
              {t("system.languages_submit")}
            </Button>
            <Button type="button" onClick={() => setAdding(false)}>
              {t("common.cancel")}
            </Button>
          </form>
        )}
      </Panel>

      {/* Sessions personnelles */}
      <Panel
        title={
          <span className="flex items-center gap-1">
            {t("system.sessions_title", { username: user?.username ?? "" })}
            <HelpTip topic="sys.sessions" />
          </span>
        }
      >
        {sessions.data && (
          <Table>
            <thead>
              <tr>
                <TH>#</TH>
                <TH>{t("system.sessions.opened_at")}</TH>
                <TH>{t("system.sessions.expires_at")}</TH>
                <TH>{t("system.sessions.address")}</TH>
                <TH>{t("system.sessions.browser")}</TH>
                <TH />
              </tr>
            </thead>
            <tbody>
              {sessions.data.map((s) => (
                <TR key={s.id}>
                  <TD>
                    <span className="flex items-center gap-2">
                      <span className="ui-mono">{s.id}</span>
                      {s.current && <Chip tone="run">{t("system.sessions.current")}</Chip>}
                    </span>
                  </TD>
                  <TD className="text-xs text-ink-mute">
                    {new Date(s.created_at).toLocaleString(locale)}
                  </TD>
                  <TD className="text-xs text-ink-mute">
                    {new Date(s.expires_at).toLocaleString(locale)}
                  </TD>
                  <TD className="text-xs text-ink-mute">{s.ip ?? "—"}</TD>
                  <TD className="text-xs text-ink-mute">{s.user_agent ?? "—"}</TD>
                  <TD>
                    <Button size="sm" variant="quiet" onClick={() => void revokeSession(s)}>
                      {t("system.sessions.close")}
                      <HelpTip topic="sys.sessions" />
                    </Button>
                  </TD>
                </TR>
              ))}
              {sessions.data.length === 0 && (
                <TEmpty colSpan={6}>{t("system.sessions.empty")}</TEmpty>
              )}
            </tbody>
          </Table>
        )}
      </Panel>
    </section>
  );
}
