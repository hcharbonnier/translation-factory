import { useState, type FormEvent, type ReactNode } from "react";
import { NavLink, Link, useNavigate } from "react-router-dom";
import { api, type User } from "../api";
import { useAuth } from "../auth";
import { HelpTip } from "../help";
import { useI18n } from "../i18n";
import { SimpleModeToggle } from "./SimpleModeToggle";
import { ThemeToggle } from "./ThemeToggle";

const NAV_LINK =
  "rounded px-3 py-2 text-sm font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-200 dark:hover:bg-slate-700 aria-[current=page]:bg-slate-900 dark:aria-[current=page]:bg-slate-100 aria-[current=page]:text-white dark:aria-[current=page]:text-slate-900";

function PasswordChangeForm() {
  const { refresh } = useAuth();
  const { t } = useI18n();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError(null);
    try {
      await api<User>("/auth/password", {
        method: "POST",
        body: JSON.stringify({ current_password: current, new_password: next }),
      });
      setDone(true);
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("common.error"));
    }
  }

  if (done) {
    return (
      <span className="text-sm text-emerald-800 dark:text-emerald-300">
        {t("app.password_changed")}
      </span>
    );
  }

  return (
    <form onSubmit={(e) => void submit(e)} className="flex flex-wrap items-center gap-2">
      <input
        type="password"
        value={current}
        onChange={(e) => setCurrent(e.target.value)}
        placeholder={t("app.password_current_placeholder")}
        className="rounded border border-amber-300 dark:border-amber-700 px-2 py-1 text-sm"
        autoComplete="current-password"
      />
      <input
        type="password"
        value={next}
        onChange={(e) => setNext(e.target.value)}
        placeholder={t("app.password_new_placeholder")}
        className="rounded border border-amber-300 dark:border-amber-700 px-2 py-1 text-sm"
        autoComplete="new-password"
      />
      <button type="submit" className="rounded bg-amber-900 dark:bg-amber-200 px-3 py-1 text-sm text-white dark:text-slate-900">
        {t("app.password_change_submit")}
      </button>
      {error && <span className="text-sm text-red-800 dark:text-red-300">{error}</span>}
    </form>
  );
}

export function AppShell({ children }: { children: ReactNode }) {
  const { user, logout, hasRole } = useAuth();
  const navigate = useNavigate();
  const { t, label, locale, setLocale, locales } = useI18n();

  // La langue courante peut ne pas être dans la liste connue du client
  // (traduction ajoutée depuis une autre session) : on l'affiche quand même.
  const languageOptions = locales.some((item) => item.code === locale)
    ? locales
    : [...locales, { code: locale, label: locale, origin: "llm" as const }];

  return (
    <div className="min-h-screen bg-slate-100 dark:bg-slate-950">
      <header className="flex flex-wrap items-center gap-4 bg-white dark:bg-slate-900 px-6 py-3 shadow">
        <Link to="/" className="text-lg font-semibold">
          translation-factory
        </Link>
        <nav className="flex flex-wrap gap-2">
          <NavLink to="/" className={NAV_LINK} end>
            {label("nav.dashboard")}
          </NavLink>
          {hasRole("editor") && (
            <NavLink to="/import" className={NAV_LINK}>
              {label("nav.import")}
            </NavLink>
          )}
          <NavLink to="/guide" className={NAV_LINK}>
            {label("nav.guide")}
          </NavLink>
          <NavLink to="/system" className={NAV_LINK}>
            {label("nav.system")}
          </NavLink>
          {hasRole("admin") && (
            <NavLink to="/users" className={NAV_LINK}>
              {label("nav.users")}
            </NavLink>
          )}
        </nav>
        <div className="ml-auto flex flex-wrap items-center gap-3">
          <span className="text-sm text-slate-600 dark:text-slate-300">
            {user?.username} · {user ? label(`role.${user.role}`) : ""}
          </span>
          <select
            value={locale}
            onChange={(event) => setLocale(event.target.value)}
            aria-label={t("app.language_selector")}
            className="rounded border border-slate-300 bg-white px-2 py-1.5 text-sm dark:border-slate-700 dark:bg-slate-900"
          >
            {languageOptions.map((item) => (
              <option key={item.code} value={item.code}>
                {item.label}
              </option>
            ))}
          </select>
          <SimpleModeToggle />
          <ThemeToggle />
          <button
            className="rounded border border-slate-300 dark:border-slate-700 px-3 py-1.5 text-sm hover:bg-slate-100 dark:hover:bg-slate-800"
            onClick={() => {
              void logout().then(() => navigate("/login"));
            }}
          >
            {t("app.logout")}
          </button>
        </div>
      </header>
      {user?.must_change_password && (
        <div className="flex flex-wrap items-center gap-4 bg-amber-100 dark:bg-amber-900 px-6 py-2">
          <span className="text-sm font-medium text-amber-900 dark:text-amber-200">
            {t("app.default_account_notice")}
          </span>
          <PasswordChangeForm />
        </div>
      )}
      <main className="mx-auto max-w-6xl p-6">{children}</main>
      <footer className="mx-auto max-w-6xl px-6 pb-8 text-xs text-slate-400 dark:text-slate-500">
        <span className="inline-flex items-center gap-1">
          {t("app.need_explanation")}
          <HelpTip topic="app" />
          <Link to="/guide" className="text-blue-700 hover:underline dark:text-blue-400">
            {t("app.open_guide")}
          </Link>
        </span>
      </footer>
    </div>
  );
}
