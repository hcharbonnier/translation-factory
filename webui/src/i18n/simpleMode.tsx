/** Guided mode: "plain language" wording or "technical wording".
 *
 * This mode only changes the vocabulary displayed: no function is
 * hidden, advanced options remain accessible in both cases.
 */

import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";

const STORAGE_KEY = "simple_mode";

interface SimpleModeValue {
  /** `true`: plain-language vocabulary. */
  simple: boolean;
  setSimple: (value: boolean) => void;
}

const SimpleModeContext = createContext<SimpleModeValue | null>(null);

function readStoredSimple(): boolean {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (raw === "1") return true;
    if (raw === "0") return false;
  } catch {
    // storage unavailable (strict private mode): keep the default.
  }
  return true;
}

export function SimpleModeProvider({ children }: { children: ReactNode }) {
  const [simple, setSimpleState] = useState<boolean>(readStoredSimple);

  const setSimple = useCallback((value: boolean) => {
    setSimpleState(value);
    try {
      localStorage.setItem(STORAGE_KEY, value ? "1" : "0");
    } catch {
      // without storage: the preference will not survive closing, nothing more.
    }
  }, []);

  const value = useMemo(() => ({ simple, setSimple }), [simple, setSimple]);
  return <SimpleModeContext.Provider value={value}>{children}</SimpleModeContext.Provider>;
}

export function useSimpleMode(): SimpleModeValue {
  const context = useContext(SimpleModeContext);
  if (!context) {
    throw new Error("useSimpleMode hors SimpleModeProvider");
  }
  return context;
}
