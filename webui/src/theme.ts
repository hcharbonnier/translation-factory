/** Light/dark theme: account preference (API) mirrored in `localStorage`.
 *
 * Priority: account preference (`users.theme`) > `localStorage` (browser)
 * > `prefers-color-scheme`. The `index.html` script applies the browser
 * level before any React render (no flash); the account preference
 * is applied when the session opens (see `ThemeToggle`).
 */

export type Theme = "dark" | "light";

const STORAGE_KEY = "theme";

export function isDark(): boolean {
  return document.documentElement.classList.contains("dark");
}

function systemPrefersDark(): boolean {
  return window.matchMedia("(prefers-color-scheme: dark)").matches;
}

/** Browser preference (`localStorage`), `null` if absent or storage unavailable. */
export function storedTheme(): Theme | null {
  try {
    const value = localStorage.getItem(STORAGE_KEY);
    return value === "dark" || value === "light" ? value : null;
  } catch {
    return null;
  }
}

export function applyTheme(theme: Theme): void {
  document.documentElement.classList.toggle("dark", theme === "dark");
  try {
    localStorage.setItem(STORAGE_KEY, theme);
  } catch {
    // Storage unavailable (strict private mode): the theme stays active for the tab.
  }
}

export function toggleTheme(): Theme {
  const next: Theme = isDark() ? "light" : "dark";
  applyTheme(next);
  return next;
}

/** Applies the account preference if it is explicit (mirror to `localStorage`).
 *
 * Returns `true` if a preference was applied; `false` if the account follows
 * the browser (in which case nothing is touched).
 */
export function applyUserTheme(theme: string | null | undefined): boolean {
  if (theme === "dark" || theme === "light") {
    applyTheme(theme);
    return true;
  }
  return false;
}

/** Follows `prefers-color-scheme` - call only when no explicit preference exists. */
export function followSystemTheme(): void {
  document.documentElement.classList.toggle("dark", systemPrefersDark());
}
