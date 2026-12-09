/** Interface internationalization.
 *
 * - The default language is **English** (`locales/en.json`, source language).
 * - Each language is a **single JSON file** (`locales/<code>.json`):
 *   strings, simple/technical labels and contextual help topics.
 * - Languages translated by the translation model are produced by the
 *   backend from the source bundle (see `POST /api/locales`).
 *
 * Keys are stable (never raw text as a key): the link between an
 * action label and its contextual help is carried by the `help` field of
 * each string, which gives the model the usage context of each text.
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

/** Default interface language (invariant: English). */
export const DEFAULT_LOCALE = "en";

const STORAGE_KEY = "ui_locale";

/** Right-to-left written locales (`dir` attribute of `<html>`). */
const RTL_LOCALES = new Set(["ar", "arc", "ckb", "dv", "fa", "he", "ku", "ps", "sd", "ug", "ur", "yi"]);

function directionFor(code: string): "ltr" | "rtl" {
  return RTL_LOCALES.has(code.split("-")[0]?.toLowerCase() ?? "") ? "rtl" : "ltr";
}


/** Bundles shipped with the front (no network call needed). */
const BUNDLED: Record<string, Bundle> = {
  en: enBundle as unknown as Bundle,
};

interface I18nValue {
  /** Code of the current language. */
  locale: string;
  /** Changes the language (persisted in the browser). */
  setLocale: (code: string) => void;
  /** Interface string by key (parameters: `{name}` in the text). */
  t: (key: string, params?: Record<string, string | number>) => string;
  /** Simple/technical label by key (depending on guided mode). */
  label: (key: string) => string;
  /** Contextual help topic by key. */
  help: (topic: string) => BundleHelp | undefined;
  /** Available languages (original bundles + generated translations). */
  locales: LocaleInfo[];
  /** Is a translation currently loading? */
  loading: boolean;
  /** Error message of the last load. */
  error: string | null;
}

const I18nContext = createContext<I18nValue | null>(null);

function readStoredLocale(): string {
  try {
    const stored = localStorage.getItem(STORAGE_KEY);
    if (stored) return stored;
  } catch {
    // storage unavailable: keep the default language.
  }
  return DEFAULT_LOCALE;
}

/** Translator accessible outside React (API error messages). */
let globalTranslator: (key: string) => string = (key) => key;

export function setGlobalTranslator(fn: (key: string) => string): void {
  globalTranslator = fn;
}

/** Translates a key outside React (fallback: the key itself). */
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

  // The global translator (API error messages) follows the current language.
  useEffect(() => {
    setGlobalTranslator(t);
  }, [t]);

  // Language and reading direction of the document: `lang` reflects the active language
  // (never a hard-coded code) and `dir` prepares RTL locales without translation.
  useEffect(() => {
    const root = document.documentElement;
    root.lang = locale;
    root.dir = directionFor(locale);
  }, [locale]);


  // List of available languages (original bundles + generated translations).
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
        // offline: the shipped bundles are enough.
      }
    })();
    return () => {
      canceled = true;
    };
  }, []);

  // Loading the bundle of a generated language (absent from the front).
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
        // without storage: the language will not survive closing.
      }
      void ensureBundle(code);
    },
    [ensureBundle],
  );

  // The remembered language may not be loaded (translation added from another
  // session): fetch it at startup.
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
