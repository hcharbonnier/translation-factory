/** Thème clair/sombre : préférence compte (API) miroirée dans `localStorage`.
 *
 * Priorité : préférence du compte (`users.theme`) > `localStorage` (navigateur)
 * > `prefers-color-scheme`. Le script de `index.html` applique le niveau
 * navigateur avant tout rendu React (pas de flash) ; la préférence du compte
 * est appliquée à l'ouverture de la session (voir `ThemeToggle`).
 */

export type Theme = "dark" | "light";

const STORAGE_KEY = "theme";

export function isDark(): boolean {
  return document.documentElement.classList.contains("dark");
}

function systemPrefersDark(): boolean {
  return window.matchMedia("(prefers-color-scheme: dark)").matches;
}

/** Préférence navigateur (`localStorage`), `null` si absente ou stockage indisponible. */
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
    // Stockage indisponible (mode privé strict) : le thème reste actif pour l'onglet.
  }
}

export function toggleTheme(): Theme {
  const next: Theme = isDark() ? "light" : "dark";
  applyTheme(next);
  return next;
}

/** Applique la préférence du compte si elle est explicite (miroir `localStorage`).
 *
 * Retourne `true` si une préférence a été appliquée ; `false` si le compte suit
 * le navigateur (on ne touche alors à rien).
 */
export function applyUserTheme(theme: string | null | undefined): boolean {
  if (theme === "dark" || theme === "light") {
    applyTheme(theme);
    return true;
  }
  return false;
}

/** Suit `prefers-color-scheme` — à n'appeler qu'aucune préférence explicite. */
export function followSystemTheme(): void {
  document.documentElement.classList.toggle("dark", systemPrefersDark());
}
