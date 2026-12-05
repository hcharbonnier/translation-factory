import { useCallback, useEffect, useRef, useState } from "react";
import { api, type User } from "../api";
import { useAuth } from "../auth";
import {
  applyUserTheme,
  followSystemTheme,
  isDark,
  storedTheme,
  toggleTheme,
} from "../theme";

function MoonIcon() {
  return (
    <svg
      width="16"
      height="16"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z" />
    </svg>
  );
}

function SunIcon() {
  return (
    <svg
      width="16"
      height="16"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <circle cx="12" cy="12" r="4" />
      <path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41" />
    </svg>
  );
}

export function ThemeToggle() {
  const { user } = useAuth();
  const [dark, setDark] = useState(isDark);
  const appliedFor = useRef<number | null>(null);

  // Préférence du compte (« session utilisateur ») : prioritaire au premier
  // rendu authentifié, miroirée dans `localStorage` (appliquée avant login par
  // le script de `index.html`, qui évite le flash). Appliquée une seule fois
  // par session : une bascule reste acquise même si un refresh de `/auth/me`
  // revient avec la valeur d'avant la synchro serveur.
  useEffect(() => {
    if (!user || appliedFor.current === user.id) return;
    appliedFor.current = user.id;
    if (applyUserTheme(user.theme)) {
      setDark(isDark());
    }
  }, [user]);

  // Sans préférence explicite : suivre le système au fil des changements.
  useEffect(() => {
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    const onChange = () => {
      if (storedTheme()) return;
      followSystemTheme();
      setDark(isDark());
    };
    media.addEventListener("change", onChange);
    return () => media.removeEventListener("change", onChange);
  }, []);

  const toggle = useCallback(() => {
    const next = toggleTheme();
    setDark(next === "dark");
    if (user) {
      // Synchro compte, sans bloquer l'UI : en cas d'échec réseau la préférence
      // navigateur reste acquise.
      void api<User>("/auth/theme", {
        method: "PUT",
        body: JSON.stringify({ theme: next }),
      }).catch(() => {});
    }
  }, [user]);

  return (
    <button
      type="button"
      onClick={toggle}
      aria-pressed={dark}
      aria-label={dark ? "Switch to light theme" : "Switch to dark theme"}
      title={dark ? "Switch to light theme" : "Switch to dark theme"}
      className="inline-flex size-8 items-center justify-center rounded-control border border-line-strong bg-surface text-ink-soft transition-colors hover:bg-surface-3 hover:text-ink"
    >
      {dark ? <SunIcon /> : <MoonIcon />}
    </button>
  );
}
