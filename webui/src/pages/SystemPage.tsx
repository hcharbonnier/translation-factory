import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, type FormEvent } from "react";
import {
  api,
  type Budget,
  type Health,
  type SessionInfo,
} from "../api";
import { useAuth } from "../auth";
import { HelpNote, HelpTip, useConfirm } from "../help";
import { useI18n } from "../i18n";

const BTN = "rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800 disabled:opacity-40";
const BTN_DANGER = "rounded border border-red-300 px-3 py-1.5 text-sm text-red-700 hover:bg-red-50 dark:border-red-800 dark:text-red-400 dark:hover:bg-red-950";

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

/** Écran Système (W6.4/W6.5) : santé, budget, sessions personnelles, langues. */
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
  const sessions = useQuery({
    queryKey: ["auth-sessions"],
    queryFn: () => api<SessionInfo[]>("/auth/sessions"),
  });
  const localeList = useQuery({
    queryKey: ["locales"],
    queryFn: () => api<LocaleListOut>("/locales"),
  });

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

  async function startTranslation(event: FormEvent) {
    event.preventDefault();
    setLocaleError(null);
    try {
      const started = await api<LocaleProgressOut>("/locales", {
        method: "POST",
        body: JSON.stringify({ code: newCode.trim(), label: newLabel.trim() }),
      });
      setProgress(started);
      setAdding(false);
      setNewCode("");
      setNewLabel("");
    } catch (err) {
      setLocaleError(err instanceof Error ? err.message : t("common.error"));
    }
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
      <h1 className="mb-4 text-2xl font-semibold">{t("system.title")}</h1>
      {error && <p className="mb-3 rounded bg-red-50 px-3 py-2 text-sm text-red-700 dark:bg-red-950 dark:text-red-400">{error}</p>}

      <HelpNote topic="sys.health" className="mb-4">
        <p>{t("system.intro")}</p>
      </HelpNote>

      <div className="mb-6 rounded bg-white p-4 shadow dark:bg-slate-900">
        <h2 className="mb-3 font-semibold">
          {t("system.services_title")}
          <HelpTip topic="sys.health" />
        </h2>
        {health.isLoading && <p className="text-sm text-slate-500 dark:text-slate-400">{t("common.loading")}</p>}
        {health.data && (
          <ul className="space-y-2 text-sm">
            {health.data.services.map((s) => (
              <li key={s.name} className="flex items-center gap-2">
                <span
                  className={`rounded px-2 py-0.5 text-xs ${
                    s.ok ? "bg-emerald-100 text-emerald-800 dark:bg-emerald-900 dark:text-emerald-300" : "bg-red-100 text-red-800 dark:bg-red-900 dark:text-red-300"
                  }`}
                >
                  {s.ok ? t("system.service_ok") : t("system.service_down")}
                </span>
                <span className="font-medium">{s.name}</span>
                {s.detail && <span className="text-slate-500 dark:text-slate-400">{s.detail}</span>}
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className="mb-6 rounded bg-white p-4 shadow dark:bg-slate-900">
        <h2 className="mb-3 font-semibold">
          {t("system.budget_title")}
          <HelpTip topic="sys.budget" />
        </h2>
        {budget.data && (
          <>
            <p className="mb-3 text-sm text-slate-600 dark:text-slate-300">
              {t("system.budget_summary", {
                spent: budget.data.spent_usd.toFixed(4),
                limit: budget.data.limit_usd.toFixed(2),
                ratio: (budget.data.ratio * 100).toFixed(1),
                auto: autoLabel ? t(autoLabel) : budget.data.auto_status,
                operator: operatorLabel ? t(operatorLabel) : budget.data.operator_state,
              })}
            </p>
            <div className="mb-3 h-2 w-full rounded bg-slate-100 dark:bg-slate-800">
              <div
                className={`h-2 rounded ${
                  budget.data.ratio >= 1
                    ? "bg-red-500"
                    : budget.data.ratio >= 0.9
                      ? "bg-amber-500"
                      : "bg-emerald-500"
                }`}
                style={{ width: `${Math.min(100, budget.data.ratio * 100)}%` }}
              />
            </div>
            {canEdit && (
              <div className="flex flex-wrap gap-2">
                <button className={BTN} onClick={() => void budgetAction("pause")}>
                  {t("system.budget.pause")}
                  <HelpTip topic="sys.budget" />
                </button>
                <button className={BTN} onClick={() => void budgetAction("resume")}>
                  {t("system.budget.resume")}
                  <HelpTip topic="sys.budget" />
                </button>
                <button className={BTN_DANGER} onClick={() => void budgetAction("stop")}>
                  {t("system.budget.stop")}
                  <HelpTip topic="job.stop" />
                </button>
              </div>
            )}
            <p className="mt-3 text-xs text-slate-500 dark:text-slate-400">
              {t("system.budget_note")}
            </p>
          </>
        )}
      </div>

      <div className="mb-6 rounded bg-white p-4 shadow dark:bg-slate-900">
        <h2 className="mb-3 font-semibold">{t("system.languages_title")}</h2>
        <p className="mb-3 text-sm text-slate-600 dark:text-slate-300">{t("system.languages_intro")}</p>

        <label className="mb-3 flex items-center gap-2 text-sm">
          {t("system.languages_selector")}
          <select
            value={locale}
            onChange={(event) => setLocale(event.target.value)}
            className="rounded border border-slate-300 px-2 py-1 dark:border-slate-700"
          >
            {availableLocales.map((item) => (
              <option key={item.code} value={item.code}>
                {item.label}
              </option>
            ))}
          </select>
        </label>

        {progress && progressKey && (
          <p className="mb-3 text-sm text-slate-600 dark:text-slate-300">
            {t(progressKey)}
            {progress.status === "running" && (
              <> — {t("system.languages_progress", { done: progress.done, total: progress.total })}</>
            )}
            {progress.status === "error" && progress.error && <> — {progress.error}</>}
          </p>
        )}

        {localeError && (
          <p className="mb-3 rounded bg-red-50 px-3 py-2 text-sm text-red-700 dark:bg-red-950 dark:text-red-400">
            {localeError}
          </p>
        )}

        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-slate-200 text-left text-slate-500 dark:border-slate-800 dark:text-slate-400">
                <th className="p-2">{t("system.languages_language_header")}</th>
                <th className="p-2">{t("system.languages_code_header")}</th>
                <th className="p-2">{t("system.languages_origin_header")}</th>
                <th className="p-2">{t("system.languages_strings_header")}</th>
                <th className="p-2"></th>
              </tr>
            </thead>
            <tbody>
              {availableLocales.map((item) => (
                <tr key={item.code} className="border-b border-slate-100 dark:border-slate-800">
                  <td className="p-2">
                    <span className="font-medium">{item.label}</span>
                    {item.code === locale && (
                      <span className="ml-2 rounded bg-blue-100 px-1.5 py-0.5 text-xs text-blue-800 dark:bg-blue-900 dark:text-blue-300">
                        {t("system.languages_current")}
                      </span>
                    )}
                  </td>
                  <td className="p-2 text-xs text-slate-500 dark:text-slate-400">{item.code}</td>
                  <td className="p-2 text-xs text-slate-500 dark:text-slate-400">
                    {item.origin === "source"
                      ? t("system.languages_origin_source")
                      : t("system.languages_origin_translated")}
                    {item.model && (
                      <span className="ml-1">({t("system.languages_model", { model: item.model })})</span>
                    )}
                  </td>
                  <td className="p-2 text-xs text-slate-500 dark:text-slate-400">
                    {item.strings > 0 ? t("system.languages_strings", { count: item.strings }) : "—"}
                  </td>
                  <td className="p-2">
                    <div className="flex flex-wrap gap-2">
                      {item.code !== locale && (
                        <button className={BTN} onClick={() => setLocale(item.code)}>
                          {t("system.languages_use")}
                        </button>
                      )}
                      {canAdmin && item.origin !== "source" && (
                        <button className={BTN_DANGER} onClick={() => void deleteLocale(item)}>
                          {t("system.languages_delete")}
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        {canEdit && !adding && (
          <button className={`${BTN} mt-3`} onClick={() => setAdding(true)}>
            {t("system.languages_add")}
          </button>
        )}

        {canEdit && adding && (
          <form onSubmit={(e) => void startTranslation(e)} className="mt-3 flex flex-wrap items-end gap-2">
            <label className="text-sm">
              {t("system.languages_code")}
              <input
                value={newCode}
                onChange={(event) => setNewCode(event.target.value)}
                placeholder={t("system.languages_code_placeholder")}
                className="mt-1 w-28 rounded border border-slate-300 px-2 py-1 dark:border-slate-700"
              />
            </label>
            <label className="text-sm">
              {t("system.languages_name")}
              <input
                value={newLabel}
                onChange={(event) => setNewLabel(event.target.value)}
                placeholder={t("system.languages_name_placeholder")}
                className="mt-1 w-40 rounded border border-slate-300 px-2 py-1 dark:border-slate-700"
              />
            </label>
            <button type="submit" className={BTN} disabled={!newCode.trim()}>
              {t("system.languages_submit")}
            </button>
            <button type="button" className={BTN} onClick={() => setAdding(false)}>
              {t("common.cancel")}
            </button>
          </form>
        )}
      </div>

      <div className="rounded bg-white p-4 shadow dark:bg-slate-900">
        <h2 className="mb-3 font-semibold">
          {t("system.sessions_title", { username: user?.username ?? "" })}
          <HelpTip topic="sys.sessions" />
        </h2>
        {sessions.data && (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-slate-200 text-left text-slate-500 dark:border-slate-800 dark:text-slate-400">
                  <th className="p-2">#</th>
                  <th className="p-2">{t("system.sessions.opened_at")}</th>
                  <th className="p-2">{t("system.sessions.expires_at")}</th>
                  <th className="p-2">{t("system.sessions.address")}</th>
                  <th className="p-2">{t("system.sessions.browser")}</th>
                  <th className="p-2"></th>
                </tr>
              </thead>
              <tbody>
                {sessions.data.map((s) => (
                  <tr key={s.id} className="border-b border-slate-100 dark:border-slate-800">
                    <td className="p-2">
                      {s.id}
                      {s.current && (
                        <span className="ml-2 rounded bg-blue-100 px-1.5 py-0.5 text-xs text-blue-800 dark:bg-blue-900 dark:text-blue-300">
                          {t("system.sessions.current")}
                        </span>
                      )}
                    </td>
                    <td className="p-2 text-xs text-slate-500 dark:text-slate-400">
                      {new Date(s.created_at).toLocaleString("fr-FR")}
                    </td>
                    <td className="p-2 text-xs text-slate-500 dark:text-slate-400">
                      {new Date(s.expires_at).toLocaleString("fr-FR")}
                    </td>
                    <td className="p-2 text-xs text-slate-500 dark:text-slate-400">{s.ip ?? "—"}</td>
                    <td className="p-2 text-xs text-slate-500 dark:text-slate-400">{s.user_agent ?? "—"}</td>
                    <td className="p-2">
                      <button className={BTN_DANGER} onClick={() => void revokeSession(s)}>
                        {t("system.sessions.close")}
                        <HelpTip topic="sys.sessions" />
                      </button>
                    </td>
                  </tr>
                ))}
                {sessions.data.length === 0 && (
                  <tr>
                    <td colSpan={6} className="p-4 text-center text-slate-500 dark:text-slate-400">
                      {t("system.sessions.empty")}
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </section>
  );
}
