/** Internationalisation de l'interface.
 *
 * - La langue par défaut est **l'anglais** (`locales/en.json`, langue source).
 * - Chaque langue est un **fichier JSON unique** (`locales/<code>.json`) :
 *   chaînes, libellés simple/technique et sujets d'aide contextuelle.
 * - Les langues traduites par le modèle de traduction sont produites par le
 *   backend à partir du bundle source (voir `POST /api/locales`).
 *
 * Les clés sont stables (jamais de texte brut comme clé) : le lien entre un
 * libellé d'action et son aide contextuelle est porté par le champ `help` de
 * chaque chaîne, ce qui donne au modèle le contexte d'usage de chaque texte.
 */

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import enBundle from "@locales/en.json";
import { useSimpleMode } from "./simpleMode";
import type { Bundle, BundleHelp, LocaleInfo } from "./types";

export { SimpleModeProvider, useSimpleMode } from "./simpleMode";
export type { Bundle, BundleHelp, BundleLabel, BundleString, LocaleInfo } from "./types";

/** Langue par défaut de l'interface (invariant : l'anglais). */
export const DEFAULT_LOCALE = "en";

const STORAGE_KEY = "ui_locale";

/** Locales écrites de droite à gauche (attribut `dir` de `<html>`). */
const RTL_LOCALES = new Set(["ar", "arc", "ckb", "dv", "fa", "he", "ku", "ps", "sd", "ug", "ur", "yi"]);

function directionFor(code: string): "ltr" | "rtl" {
  return RTL_LOCALES.has(code.split("-")[0]?.toLowerCase() ?? "") ? "rtl" : "ltr";
}


/** Bundles livrés avec le front (aucun appel réseau nécessaire). */
const BUNDLED: Record<string, Bundle> = {
  en: enBundle as unknown as Bundle,
};

interface I18nValue {
  /** Code de la langue courante. */
  locale: string;
  /** Change la langue (persistée dans le navigateur). */
  setLocale: (code: string) => void;
  /** Chaîne d'interface par clé (paramètres : `{nom}` dans le texte). */
  t: (key: string, params?: Record<string, string | number>) => string;
  /** Libellé simple/technique par clé (selon le mode guidé). */
  label: (key: string) => string;
  /** Sujet d'aide contextuelle par clé. */
  help: (topic: string) => BundleHelp | undefined;
  /** Langues disponibles (bundles d'origine + traductions générées). */
  locales: LocaleInfo[];
  /** Une traduction est-elle en cours de chargement ? */
  loading: boolean;
  /** Message d'erreur du dernier chargement. */
  error: string | null;
}

const I18nContext = createContext<I18nValue | null>(null);

function readStoredLocale(): string {
  try {
    const stored = localStorage.getItem(STORAGE_KEY);
    if (stored) return stored;
  } catch {
    // stockage indisponible : on garde la langue par défaut.
  }
  return DEFAULT_LOCALE;
}

/** Traducteur accessible hors React (messages d'erreur de l'API). */
let globalTranslator: (key: string) => string = (key) => key;

export function setGlobalTranslator(fn: (key: string) => string): void {
  globalTranslator = fn;
}

/** Traduit une clé hors React (fallback : la clé elle-même). */
export function translateNow(key: string): string {
  return globalTranslator(key);
}

export function I18nProvider({ children }: { children: ReactNode }) {
  const { simple } = useSimpleMode();
  const [locale, setLocaleState] = useState<string>(readStoredLocale);
  const [bundles, setBundles] = useState<Record<string, Bundle>>(() => ({ ...BUNDLED }));
  const [locales, setLocales] = useState<LocaleInfo[]>(() =>
    Object.entries(BUNDLED).map(([code, bundle]) => ({
      code,
      label: bundle.label ?? code,
      origin: "source" as const,
    })),
  );
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const bundleFor = useCallback(
    (code: string): Bundle => bundles[code] ?? BUNDLED[DEFAULT_LOCALE],
    [bundles],
  );

  const t = useCallback(
    (key: string, params?: Record<string, string | number>): string => {
      const current = bundleFor(locale).strings[key]?.text;
      const raw = current ?? BUNDLED[DEFAULT_LOCALE].strings[key]?.text ?? key;
      if (!params) return raw;
      return raw.replace(/\{(\w+)\}/g, (match, name: string) =>
        name in params ? String(params[name]) : match,
      );
    },
    [bundleFor, locale],
  );

  const label = useCallback(
    (key: string): string => {
      const mode = simple ? "simple" : "tech";
      const current = bundleFor(locale).labels[key]?.[mode];
      if (current) return current;
      return BUNDLED[DEFAULT_LOCALE].labels[key]?.[mode] ?? key;
    },
    [bundleFor, locale, simple],
  );

  const help = useCallback(
    (topic: string): BundleHelp | undefined =>
      bundleFor(locale).help[topic] ?? BUNDLED[DEFAULT_LOCALE].help[topic],
    [bundleFor, locale],
  );

  // Le traducteur global (messages d'erreur de l'API) suit la langue courante.
  useEffect(() => {
    setGlobalTranslator(t);
  }, [t]);

  // Langue et sens de lecture du document : `lang` reflète la langue active
  // (jamais un code figé) et `dir` prépare les locales RTL sans traduction.
  useEffect(() => {
    const root = document.documentElement;
    root.lang = locale;
    root.dir = directionFor(locale);
  }, [locale]);


  // Liste des langues disponibles (bundles d'origine + traductions générées).
  useEffect(() => {
    let canceled = false;
    void (async () => {
      try {
        const response = await fetch("/api/locales", { credentials: "include" });
        if (!response.ok) return;
        const payload = (await response.json()) as { locales?: LocaleInfo[] };
        if (canceled || !payload.locales) return;
        setLocales((current) => {
          const merged = new Map(current.map((item) => [item.code, item]));
          for (const item of payload.locales ?? []) {
            merged.set(item.code, { ...merged.get(item.code), ...item });
          }
          return [...merged.values()].sort((a, b) => a.code.localeCompare(b.code));
        });
      } catch {
        // hors ligne : les bundles livrés suffisent.
      }
    })();
    return () => {
      canceled = true;
    };
  }, []);

  // Chargement du bundle d'une langue générée (absent du front).
  const ensureBundle = useCallback(
    async (code: string): Promise<void> => {
      if (BUNDLED[code]) return;
      setLoading(true);
      setError(null);
      try {
        const response = await fetch(`/api/locales/${encodeURIComponent(code)}`, {
          credentials: "include",
        });
        if (!response.ok) {
          throw new Error(`HTTP ${response.status}`);
        }
        const bundle = (await response.json()) as Bundle;
        setBundles((current) => ({ ...current, [code]: bundle }));
      } catch (err) {
        setError(err instanceof Error ? err.message : "chargement impossible");
      } finally {
        setLoading(false);
      }
    },
    [],
  );

  const setLocale = useCallback(
    (code: string) => {
      setLocaleState(code);
      try {
        localStorage.setItem(STORAGE_KEY, code);
      } catch {
        // sans stockage : la langue ne survivra pas à la fermeture.
      }
      void ensureBundle(code);
    },
    [ensureBundle],
  );

  // La langue mémorisée peut ne pas être chargée (traduction ajoutée depuis une
  // autre session) : on la récupère au démarrage.
  useEffect(() => {
    if (!BUNDLED[locale]) {
      void ensureBundle(locale);
    }
  }, [locale, ensureBundle]);

  const value = useMemo<I18nValue>(
    () => ({ locale, setLocale, t, label, help, locales, loading, error }),
    [locale, setLocale, t, label, help, locales, loading, error],
  );

  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

export function useI18n(): I18nValue {
  const context = useContext(I18nContext);
  if (!context) {
    throw new Error("useI18n hors I18nProvider");
  }
  return context;
}
