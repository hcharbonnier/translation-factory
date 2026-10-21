/** Mode guidé : formulation « langage courant » ou « formulation technique ».
 *
 * Ce mode ne change que le vocabulaire affiché : aucune fonction n'est
 * masquée, les options avancées restent accessibles dans les deux cas.
 */

import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";

const STORAGE_KEY = "simple_mode";

interface SimpleModeValue {
  /** `true` : vocabulaire en langage courant. */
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
    // stockage indisponible (mode privé strict) : on garde le défaut.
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
      // sans stockage : la préférence ne survivra pas à la fermeture, sans plus.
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
