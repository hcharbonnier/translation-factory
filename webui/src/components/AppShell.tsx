import { useCallback, useState, type FormEvent, type ReactNode } from "react";
import { NavLink, Link, useNavigate } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api, type LlmConfig, type User } from "../api";
import { useAuth } from "../auth";
import { HelpTip } from "../help";
import { useI18n } from "../i18n";
import { Button, cn, TextInput } from "../ui";
import { BudgetBadge } from "./BudgetBadge";
import { LiveHud } from "./LiveHud";
import { SimpleModeToggle } from "./SimpleModeToggle";
import { ThemeToggle } from "./ThemeToggle";

// ------------------------------------------------------------- icônes (svg)

function Icon({ path, className }: { path: ReactNode; className?: string }) {
  return (
    <svg
      className={cn("size-4 shrink-0", className)}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {path}
    </svg>
  );
}

const ICON_LIBRARY = (
  <>
    <path d="M4 5.5A1.5 1.5 0 0 1 5.5 4H9v16H5.5A1.5 1.5 0 0 1 4 18.5z" />
    <path d="M9 4h4.5A1.5 1.5 0 0 1 15 5.5v13a1.5 1.5 0 0 1-1.5 1.5H9z" />
    <path d="m16.2 5.2 2.6.7a1.5 1.5 0 0 1 1 1.9l-3.2 12a1.5 1.5 0 0 1-1.9 1l-2.5-.7" />
  </>
);
const ICON_IMPORT = (
  <>
    <path d="M12 3v11" />
    <path d="m7.5 9.5 4.5 4.5 4.5-4.5" />
    <path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2" />
  </>
);
const ICON_GUIDE = (
  <>
    <path d="M5 4.5A1.5 1.5 0 0 1 6.5 3H18a1 1 0 0 1 1 1v14a1 1 0 0 1-1 1H6.5A1.5 1.5 0 0 0 5 20.5z" />
    <path d="M5 17.5A1.5 1.5 0 0 1 6.5 16H19" />
    <path d="M9 7h6" />
    <path d="M9 10.5h4" />
  </>
);
const ICON_SYSTEM = (
  <>
    <circle cx="12" cy="12" r="3" />
    <path d="M19.4 15a1.7 1.7 0 0 0 .34 1.87l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.7 1.7 0 0 0-1.87-.34 1.7 1.7 0 0 0-1.03 1.56V21a2 2 0 1 1-4 0v-.09A1.7 1.7 0 0 0 8.9 19.3a1.7 1.7 0 0 0-1.87.34l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.7 1.7 0 0 0 .34-1.87 1.7 1.7 0 0 0-1.56-1.03H3a2 2 0 1 1 0-4h.09A1.7 1.7 0 0 0 4.7 8.9a1.7 1.7 0 0 0-.34-1.87l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.7 1.7 0 0 0 1.87.34h.08A1.7 1.7 0 0 0 10.17 3V3a2 2 0 1 1 4 0v.09a1.7 1.7 0 0 0 1.03 1.56 1.7 1.7 0 0 0 1.87-.34l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.7 1.7 0 0 0-.34 1.87v.08a1.7 1.7 0 0 0 1.56 1.03H21a2 2 0 1 1 0 4h-.09a1.7 1.7 0 0 0-1.51 1.03z" />
  </>
);
const ICON_USERS = (
  <>
    <circle cx="9" cy="8" r="3.2" />
    <path d="M3.5 20a5.5 5.5 0 0 1 11 0" />
    <path d="M16 5.2a3.2 3.2 0 0 1 0 6.1" />
    <path d="M17.6 14.6A5.5 5.5 0 0 1 20.5 20" />
  </>
);
const ICON_MODELS = (
  <>
    <circle cx="7" cy="8" r="2.5" />
    <circle cx="17" cy="8" r="2.5" />
    <circle cx="12" cy="17" r="2.5" />
    <path d="M8.8 9.8 11 15" />
    <path d="m15.2 9.8-2.2 5.2" />
    <path d="M9.5 8h5" />
  </>
);
const ICON_ANALYTICS = (
  <>
    <path d="M4 20V10" />
    <path d="M10 20V4" />
    <path d="M16 20v-7" />
    <path d="M22 20H2" />
  </>
);
const ICON_COLLAPSE = <path d="m15 6-6 6 6 6" />;
const ICON_EXPAND = <path d="m9 6 6 6-6 6" />;
const ICON_LOGOUT = (
  <>
    <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" />
    <path d="m16 17 5-5-5-5" />
    <path d="M21 12H9" />
  </>
);

// ------------------------------------------------------------ navigation

interface NavItem {
  to: string;
  labelKey: string;
  icon: ReactNode;
  end?: boolean;
  minRole?: "editor" | "admin";
}

const NAV_GROUPS: Array<{ labelKey: string; items: NavItem[] }> = [
  {
    labelKey: "nav.section.library",
    items: [
      { to: "/", labelKey: "nav.dashboard", icon: ICON_LIBRARY, end: true },
      { to: "/import", labelKey: "nav.import", icon: ICON_IMPORT, minRole: "editor" },
    ],
  },
  {
    labelKey: "nav.section.reference",
    items: [{ to: "/guide", labelKey: "nav.guide", icon: ICON_GUIDE }],
  },
  {
    labelKey: "nav.section.operations",
    items: [
      { to: "/system", labelKey: "nav.system", icon: ICON_SYSTEM },
      { to: "/analytics", labelKey: "nav.analytics", icon: ICON_ANALYTICS },
      { to: "/models", labelKey: "nav.models", icon: ICON_MODELS },
      { to: "/users", labelKey: "nav.users", icon: ICON_USERS, minRole: "admin" },
    ],
  },
];

function navClass({ isActive }: { isActive: boolean }, collapsed = false): string {
  return cn(
    "flex items-center rounded-control text-sm font-medium transition-colors",
    collapsed ? "justify-center px-2 py-2" : "gap-2.5 px-3 py-2",
    isActive
      ? "bg-accent-soft text-accent-ink"
      : "text-ink-soft hover:bg-surface-3 hover:text-ink",
  );
}

// Collapsed preference is browser-local and must survive reloads.
const SIDEBAR_STORAGE_KEY = "factory.sidebar.collapsed";

function readSidebarCollapsed(): boolean {
  try {
    return localStorage.getItem(SIDEBAR_STORAGE_KEY) === "true";
  } catch {
    return false;
  }
}

// --------------------------------------------------- changement de mot de passe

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
    return <span className="text-sm font-medium text-ok">{t("app.password_changed")}</span>;
  }

  return (
    <form onSubmit={(e) => void submit(e)} className="flex flex-wrap items-center gap-2">
      <TextInput
        type="password"
        value={current}
        onChange={(e) => setCurrent(e.target.value)}
        placeholder={t("app.password_current_placeholder")}
        aria-label={t("app.password_current_placeholder")}
        autoComplete="current-password"
        className="w-48 bg-surface"
      />
      <TextInput
        type="password"
        value={next}
        onChange={(e) => setNext(e.target.value)}
        placeholder={t("app.password_new_placeholder")}
        aria-label={t("app.password_new_placeholder")}
        autoComplete="new-password"
        className="w-48 bg-surface"
      />
      <Button type="submit" variant="primary" size="sm">
        {t("app.password_change_submit")}
      </Button>
      {error && <span className="text-sm text-danger">{error}</span>}
    </form>
  );
}

// ------------------------------------------------------------------ shell

export function AppShell({ children }: { children: ReactNode }) {
  const { user, logout, hasRole } = useAuth();
  const navigate = useNavigate();
  const { t, label, locale, setLocale, locales } = useI18n();
  const [sidebarCollapsed, setSidebarCollapsed] = useState(readSidebarCollapsed);

  const toggleSidebar = useCallback(() => {
    setSidebarCollapsed((current) => {
      const next = !current;
      try {
        localStorage.setItem(SIDEBAR_STORAGE_KEY, String(next));
      } catch {
        // Without storage the state still holds for this session.
      }
      return next;
    });
  }, []);

  // Bandeau « mode dev/test » (D-M13) : la surcharge de modèle est active, les
  // résultats valident la pipeline et non la qualité.
  const devMode = useQuery({
    queryKey: ["llm-config", "dev-banner"],
    queryFn: () => api<LlmConfig>("/llm/config"),
    select: (config) => config.dev_mode,
  });

  // La langue courante peut ne pas être dans la liste connue du client
  // (traduction ajoutée depuis une autre session) : on l'affiche quand même.
  const languageOptions = locales.some((item) => item.code === locale)
    ? locales
    : [...locales, { code: locale, label: locale, origin: "llm" as const }];

  const visibleGroups = NAV_GROUPS.map((group) => ({
    ...group,
    items: group.items.filter((item) => !item.minRole || hasRole(item.minRole)),
  })).filter((group) => group.items.length > 0);

  return (
    <div className="flex min-h-screen">
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:fixed focus:start-4 focus:top-4 focus:z-[200] focus:rounded-control focus:border focus:border-accent focus:bg-surface focus:px-3 focus:py-2 focus:text-sm focus:font-medium focus:text-ink focus:shadow-pop"
      >
        Skip to main content
      </a>
      {/* Rail de navigation (desktop) */}
      <aside
        id="app-sidebar"
        className={cn(
          "sticky top-0 hidden h-screen shrink-0 flex-col overflow-hidden border-e border-line bg-surface transition-[width] duration-200 ease-out lg:flex",
          sidebarCollapsed ? "w-16" : "w-60",
        )}
      >
        <div
          className={cn(
            "flex",
            sidebarCollapsed ? "flex-col items-center px-2 py-4" : "items-center px-5 py-5",
          )}
        >
          <Link
            to="/"
            aria-label="translation-factory"
            title={sidebarCollapsed ? "translation-factory" : undefined}
            className="flex min-w-0 items-center gap-2.5"
          >
            <span className="flex size-8 shrink-0 items-center justify-center rounded-control bg-accent text-sm font-bold text-on-accent">
              tf
            </span>
            {!sidebarCollapsed && (
              <span className="truncate text-sm font-semibold tracking-tight text-ink">
                translation-factory
              </span>
            )}
          </Link>
        </div>

        <nav
          aria-label="Main navigation"
          className={cn(
            "flex-1 overflow-y-auto pb-4",
            sidebarCollapsed ? "space-y-1 px-2" : "space-y-5 px-3",
          )}
        >
          {visibleGroups.map((group) => (
            <div key={group.labelKey}>
              {!sidebarCollapsed && (
                <div className="px-3 pb-1.5 text-[11px] font-semibold uppercase tracking-wider text-ink-mute">
                  {t(group.labelKey)}
                </div>
              )}
              <div className="space-y-0.5">
                {group.items.map((item) => (
                  <NavLink
                    key={item.to}
                    to={item.to}
                    end={item.end}
                    className={(props) => navClass(props, sidebarCollapsed)}
                    title={sidebarCollapsed ? label(item.labelKey) : undefined}
                    aria-label={sidebarCollapsed ? label(item.labelKey) : undefined}
                  >
                    <Icon path={item.icon} />
                    {!sidebarCollapsed && label(item.labelKey)}
                  </NavLink>
                ))}
              </div>
            </div>
          ))}
        </nav>

        <div className={cn("border-t border-line", sidebarCollapsed ? "px-2 py-3" : "px-4 py-3.5")}>
          {sidebarCollapsed ? (
            <div className="flex flex-col items-center gap-2">
              <span
                title={user?.username}
                className="flex size-8 items-center justify-center rounded-pill bg-accent-soft text-xs font-semibold text-accent-ink"
              >
                {(user?.username ?? "?").slice(0, 2).toUpperCase()}
              </span>
              <button
                type="button"
                onClick={() => {
                  void logout().then(() => navigate("/login"));
                }}
                aria-label={t("app.logout")}
                title={t("app.logout")}
                className="inline-flex size-8 items-center justify-center rounded-control text-ink-soft transition-colors hover:bg-surface-3 hover:text-ink"
              >
                <Icon path={ICON_LOGOUT} />
              </button>
            </div>
          ) : (
            <div className="flex items-center gap-2.5">
              <span className="flex size-8 items-center justify-center rounded-pill bg-accent-soft text-xs font-semibold text-accent-ink">
                {(user?.username ?? "?").slice(0, 2).toUpperCase()}
              </span>
              <div className="min-w-0">
                <div className="truncate text-sm font-medium text-ink">{user?.username}</div>
                <div className="text-xs text-ink-mute">{user ? label(`role.${user.role}`) : ""}</div>
              </div>
              <Button
                size="sm"
                variant="ghost"
                className="ms-auto"
                onClick={() => {
                  void logout().then(() => navigate("/login"));
                }}
              >
                {t("app.logout")}
              </Button>
            </div>
          )}
        </div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        {/* Bandeau : préférences (thème, langue, mode guidé) + budget */}
        <header className="sticky top-0 z-30 border-b border-line bg-surface/90 backdrop-blur">
          <div className="flex flex-wrap items-center gap-2.5 px-4 py-2.5 lg:px-8">
            <Link to="/" className="flex items-center gap-2 lg:hidden">
              <span className="flex size-7 items-center justify-center rounded-control bg-accent text-xs font-bold text-on-accent">
                tf
              </span>
              <span className="text-sm font-semibold text-ink">translation-factory</span>
            </Link>
            <button
              type="button"
              onClick={toggleSidebar}
              aria-expanded={!sidebarCollapsed}
              aria-controls="app-sidebar"
              aria-label={sidebarCollapsed ? t("nav.expand") : t("nav.collapse")}
              title={sidebarCollapsed ? t("nav.expand") : t("nav.collapse")}
              className="hidden size-8 shrink-0 items-center justify-center rounded-control border border-line-strong bg-surface text-ink-soft transition-colors hover:bg-surface-3 hover:text-ink lg:inline-flex"
            >
              <Icon path={sidebarCollapsed ? ICON_EXPAND : ICON_COLLAPSE} />
            </button>
            <div className="ms-auto flex flex-wrap items-center gap-2">
              <LiveHud />
              <BudgetBadge />
              <select
                value={locale}
                onChange={(event) => setLocale(event.target.value)}
                aria-label={t("app.language_selector")}
                className="rounded-control border border-line-strong bg-surface px-2 py-1.5 text-xs text-ink"
              >
                {languageOptions.map((item) => (
                  <option key={item.code} value={item.code}>
                    {item.label}
                  </option>
                ))}
              </select>
              <SimpleModeToggle />
              <ThemeToggle />
              <Button
                size="sm"
                variant="ghost"
                className="lg:hidden"
                onClick={() => {
                  void logout().then(() => navigate("/login"));
                }}
              >
                {t("app.logout")}
              </Button>
            </div>
          </div>

          {/* Navigation mobile */}
          <nav aria-label="Main navigation" className="ui-scroll flex gap-1 overflow-x-auto px-4 pb-2 lg:hidden">
            {visibleGroups.flatMap((group) =>
              group.items.map((item) => (
                <NavLink key={item.to} to={item.to} end={item.end} className={navClass}>
                  <Icon path={item.icon} />
                  {label(item.labelKey)}
                </NavLink>
              )),
            )}
          </nav>
        </header>

        {user?.must_change_password && (
          <div className="flex flex-wrap items-center gap-4 border-b border-warn/30 bg-warn-soft px-6 py-2.5">
            <span className="text-sm font-medium text-warn">{t("app.default_account_notice")}</span>
            <PasswordChangeForm />
          </div>
        )}

        {devMode.data === true && (
          <div className="border-b border-warn/30 bg-warn-soft px-6 py-2.5">
            <span className="text-sm font-medium text-warn">{t("models.dev_banner")}</span>
          </div>
        )}

        <main
          id="main-content"
          tabIndex={-1}
          className="mx-auto w-full max-w-[1180px] flex-1 px-5 py-6 lg:px-8"
        >
          {children}
        </main>

        <footer className="mx-auto w-full max-w-[1180px] px-5 pb-8 text-xs text-ink-mute lg:px-8">
          <span className="inline-flex items-center gap-1">
            {t("app.need_explanation")}
            <HelpTip topic="app" />
            <Link to="/guide" className="font-medium text-accent hover:underline">
              {t("app.open_guide")}
            </Link>
          </span>
        </footer>
      </div>
    </div>
  );
}
