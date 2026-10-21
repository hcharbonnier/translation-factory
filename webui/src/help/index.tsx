/** Aide contextuelle : infobulles, champs expliqués, notes, dialogues.
 *
 * Objectif : un utilisateur sans culture technique doit comprendre, au moment où
 * il agit, ce que fait chaque bouton et ce que signifie chaque option. Rien
 * n'est masqué : l'aide s'ajoute, elle ne retire aucune fonction.
 *
 * - `HelpTip` : petit bouton « ? » ouvrant une explication contextuelle.
 * - `HelpField` : libellé de champ + infobulle + phrase d'explication.
 * - `HelpNote` : encadré d'explication (page, avertissement, conséquence).
 * - `Term` : mot technique cliquable (glossaire contextuel).
 * - `useConfirm` / `usePrompt` : dialogues explicatifs (remplacent
 *   `window.confirm` / `window.prompt`, qui n'expliquent rien).
 */

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { Link } from "react-router-dom";
import { HELP_TOPICS, LABELS, type LabelKey } from "./content";

export { HELP_TOPICS, LABELS } from "./content";
export type { LabelKey } from "./content";

// ------------------------------------------------------------------ mode guidé

const SIMPLE_STORAGE_KEY = "simple_mode";

interface SimpleModeValue {
  /** `true` : vocabulaire en langage courant. */
  simple: boolean;
  setSimple: (value: boolean) => void;
}

const SimpleModeContext = createContext<SimpleModeValue | null>(null);

function readStoredSimple(): boolean {
  try {
    const raw = localStorage.getItem(SIMPLE_STORAGE_KEY);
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
      localStorage.setItem(SIMPLE_STORAGE_KEY, value ? "1" : "0");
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

/** Libellé d'interface adapté au mode guidé. */
export function useT(): (key: LabelKey) => string {
  const { simple } = useSimpleMode();
  return useCallback(
    (key: LabelKey) => {
      const entry = LABELS[key];
      if (!entry) return key;
      return simple ? entry.simple : entry.tech;
    },
    [simple],
  );
}

// ------------------------------------------------------------------ infobulle

const POPOVER_WIDTH = 340;

function usePopover(open: boolean) {
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const [rect, setRect] = useState<DOMRect | null>(null);

  const measure = useCallback(() => {
    const node = triggerRef.current;
    if (node) {
      setRect(node.getBoundingClientRect());
    }
  }, []);

  useEffect(() => {
    if (!open) {
      setRect(null);
      return;
    }
    measure();
    const onScroll = () => measure();
    window.addEventListener("scroll", onScroll, true);
    window.addEventListener("resize", onScroll);
    return () => {
      window.removeEventListener("scroll", onScroll, true);
      window.removeEventListener("resize", onScroll);
    };
  }, [open, measure]);

  return { triggerRef, rect };
}

function positionStyle(rect: DOMRect | null): React.CSSProperties {
  if (!rect) {
    return { top: 0, left: 0, visibility: "hidden" };
  }
  const spaceBelow = window.innerHeight - rect.bottom;
  const openUp = spaceBelow < 220 && rect.top > spaceBelow;
  const left = Math.max(8, Math.min(rect.left, window.innerWidth - POPOVER_WIDTH - 8));
  return {
    position: "fixed",
    width: POPOVER_WIDTH,
    left,
    top: openUp ? undefined : rect.bottom + 6,
    bottom: openUp ? window.innerHeight - rect.top + 6 : undefined,
    maxHeight: "min(70vh, 460px)",
    overflowY: "auto",
  };
}

function PopoverBody({
  topic,
  onPick,
  onClose,
}: {
  topic: string;
  onPick: (id: string) => void;
  onClose: () => void;
}) {
  const content = HELP_TOPICS[topic];
  if (!content) {
    return <p className="text-sm">Aucune aide disponible pour ce sujet.</p>;
  }
  const related = (content.related ?? []).filter((id) => HELP_TOPICS[id]);
  return (
    <div className="space-y-2">
      <p className="text-sm font-semibold">{content.title}</p>
      <p className="text-sm text-slate-700 dark:text-slate-200">{content.plain}</p>
      {content.steps && (
        <ol className="list-inside list-decimal space-y-0.5 text-sm text-slate-700 dark:text-slate-200">
          {content.steps.map((step) => (
            <li key={step}>{step}</li>
          ))}
        </ol>
      )}
      {content.technical && (
        <p className="rounded bg-slate-50 px-2 py-1 text-xs text-slate-600 dark:bg-slate-800 dark:text-slate-300">
          <span className="font-semibold">Détail technique : </span>
          {content.technical}
        </p>
      )}
      {content.warning && (
        <p className="rounded bg-amber-50 px-2 py-1 text-xs text-amber-900 dark:bg-amber-950 dark:text-amber-200">
          <span className="font-semibold">Attention : </span>
          {content.warning}
        </p>
      )}
      {related.length > 0 && (
        <div className="flex flex-wrap gap-1 pt-1">
          {related.map((id) => (
            <button
              key={id}
              type="button"
              className="rounded border border-slate-300 px-2 py-0.5 text-xs hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
              onClick={(event) => {
                event.preventDefault();
                event.stopPropagation();
                onPick(id);
              }}
            >
              {HELP_TOPICS[id].title}
            </button>
          ))}
        </div>
      )}
      <Link
        to={`/guide#topic-${topic}`}
        className="inline-block pt-1 text-xs text-blue-700 hover:underline dark:text-blue-400"
        onClick={(event) => {
          event.stopPropagation();
          onClose();
        }}
      >
        Ouvrir dans le guide complet →
      </Link>
    </div>
  );
}

interface PopoverProps {
  topic: string;
  onClose: () => void;
  onEnter: () => void;
  onLeave: () => void;
  rect: DOMRect | null;
}

/** Contenu flottant (positionné en `fixed` pour ne pas être rogné par un tableau). */
function Popover({ topic, onClose, onEnter, onLeave, rect }: PopoverProps) {
  const [current, setCurrent] = useState(topic);
  useEffect(() => {
    setCurrent(topic);
  }, [topic]);

  return (
    <div
      role="dialog"
      aria-label="Aide contextuelle"
      className="z-50 rounded-lg border border-slate-300 bg-white p-3 text-left shadow-lg dark:border-slate-700 dark:bg-slate-900"
      style={positionStyle(rect)}
      onMouseEnter={onEnter}
      onMouseLeave={onLeave}
      onClick={(event) => event.stopPropagation()}
    >
      <PopoverBody topic={current} onPick={setCurrent} onClose={onClose} />
      <button
        type="button"
        className="absolute right-2 top-2 rounded px-1 text-xs text-slate-400 hover:text-slate-700 dark:hover:text-slate-200"
        onClick={(event) => {
          event.stopPropagation();
          onClose();
        }}
        aria-label="Fermer l'aide"
      >
        ✕
      </button>
    </div>
  );
}

function useHelpPopover() {
  const [open, setOpen] = useState(false);
  const [pinned, setPinned] = useState(false);
  const [overPanel, setOverPanel] = useState(false);
  const { triggerRef, rect } = usePopover(open);

  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setOpen(false);
        setPinned(false);
        setOverPanel(false);
      }
    };
    const onPointerDown = (event: MouseEvent) => {
      const target = event.target as Node | null;
      if (target && triggerRef.current && !triggerRef.current.contains(target)) {
        // le clic en dehors ferme l'infobulle (le panneau est rendu dans le
        // trigger, le `contains` suffit).
        setOpen(false);
        setPinned(false);
        setOverPanel(false);
      }
    };
    document.addEventListener("keydown", onKey);
    document.addEventListener("mousedown", onPointerDown);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("mousedown", onPointerDown);
    };
  }, [open, triggerRef]);

  const show = useCallback(() => setOpen(true), []);
  const hide = useCallback(() => {
    // l'infobulle reste ouverte si le pointeur est dans le panneau ou si
    // l'utilisateur l'a épinglée (clic).
    if (!pinned && !overPanel) setOpen(false);
  }, [pinned, overPanel]);

  const panelEnter = useCallback(() => setOverPanel(true), []);
  const panelLeave = useCallback(() => {
    setOverPanel(false);
    if (!pinned) setOpen(false);
  }, [pinned]);

  return {
    open,
    pinned,
    setPinned,
    setOpen,
    triggerRef,
    rect,
    show,
    hide,
    panelEnter,
    panelLeave,
  };
}

export interface HelpTipProps {
  /** Clé du sujet dans `HELP_TOPICS`. */
  topic: string;
  /** Libellé du bouton (par défaut « ? »). */
  label?: ReactNode;
  className?: string;
  title?: string;
}

/** Petit bouton « ? » : explication contextuelle au clic et au survol. */
export function HelpTip({ topic, label = "?", className, title }: HelpTipProps) {
  const {
    open,
    pinned,
    setPinned,
    setOpen,
    triggerRef,
    rect,
    show,
    hide,
    panelEnter,
    panelLeave,
  } = useHelpPopover();
  const content = HELP_TOPICS[topic];

  if (!content) {
    return null;
  }

  return (
    <span className="relative inline-block align-middle">
      <button
        type="button"
        ref={triggerRef}
        title={title ?? content.title}
        aria-label={`Aide : ${content.title}`}
        aria-expanded={open}
        className={`ml-1 inline-flex h-5 w-5 items-center justify-center rounded-full border border-slate-400 bg-slate-100 text-[11px] font-semibold leading-none text-slate-600 hover:border-slate-700 hover:bg-slate-200 hover:text-slate-900 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-200 dark:hover:border-slate-300 dark:hover:bg-slate-700 dark:hover:text-white ${className ?? ""}`}
        onMouseEnter={show}
        onMouseLeave={hide}
        onFocus={show}
        onBlur={hide}
        onClick={(event) => {
          // `preventDefault` : évite d'activer un `<label>` englobant (case à
          // cocher) quand le « ? » est posé à côté d'un contrôle.
          event.preventDefault();
          event.stopPropagation();
          if (pinned && open) {
            setOpen(false);
            setPinned(false);
          } else {
            setPinned(true);
            setOpen(true);
          }
        }}
      >
        {label}
      </button>
      {open && (
        <Popover
          topic={topic}
          rect={rect}
          onEnter={panelEnter}
          onLeave={panelLeave}
          onClose={() => {
            setOpen(false);
            setPinned(false);
          }}
        />
      )}
    </span>
  );
}

/** Mot technique cliquable : ouvre la même explication qu'un bouton « ? ». */
export function Term({
  topic,
  children,
  className,
}: {
  topic: string;
  children?: ReactNode;
  className?: string;
}) {
  const {
    open,
    pinned,
    setPinned,
    setOpen,
    triggerRef,
    rect,
    show,
    hide,
    panelEnter,
    panelLeave,
  } = useHelpPopover();
  const content = HELP_TOPICS[topic];
  if (!content) {
    return <>{children}</>;
  }
  return (
    <span className="relative inline-block">
      <button
        type="button"
        ref={triggerRef}
        title={content.title}
        className={`cursor-help border-b border-dotted border-slate-400 text-left hover:border-slate-700 dark:border-slate-500 dark:hover:border-slate-200 ${className ?? ""}`}
        onMouseEnter={show}
        onMouseLeave={hide}
        onFocus={show}
        onBlur={hide}
        onClick={(event) => {
          event.preventDefault();
          event.stopPropagation();
          if (pinned && open) {
            setOpen(false);
            setPinned(false);
          } else {
            setPinned(true);
            setOpen(true);
          }
        }}
      >
        {children ?? content.title}
      </button>
      {open && (
        <Popover
          topic={topic}
          rect={rect}
          onEnter={panelEnter}
          onLeave={panelLeave}
          onClose={() => {
            setOpen(false);
            setPinned(false);
          }}
        />
      )}
    </span>
  );
}

// ------------------------------------------------------------------ champs

export interface HelpFieldProps {
  /** Sujet d'aide (clé `HELP_TOPICS`). */
  topic?: string;
  /** Libellé du champ. */
  label: ReactNode;
  /** Phrase d'explication affichée sous le champ. */
  hint?: ReactNode;
  /** Contrôle(s) du champ. */
  children: ReactNode;
  className?: string;
}

/** Libellé + infobulle + phrase d'explication : le trio de base d'un champ. */
export function HelpField({ topic, label, hint, children, className }: HelpFieldProps) {
  return (
    <label className={`block text-sm ${className ?? ""}`}>
      <span className="inline-flex items-baseline gap-0.5">
        <span>{label}</span>
        {topic && <HelpTip topic={topic} />}
      </span>
      {children}
      {hint && (
        <span className="mt-1 block text-xs text-slate-500 dark:text-slate-400">{hint}</span>
      )}
    </label>
  );
}

export type NoteTone = "info" | "warning" | "danger" | "success";

const NOTE_CLASS: Record<NoteTone, string> = {
  info: "bg-sky-50 text-sky-900 dark:bg-sky-950 dark:text-sky-200 border-sky-200 dark:border-sky-900",
  warning:
    "bg-amber-50 text-amber-900 dark:bg-amber-950 dark:text-amber-200 border-amber-200 dark:border-amber-900",
  danger:
    "bg-red-50 text-red-800 dark:bg-red-950 dark:text-red-300 border-red-200 dark:border-red-900",
  success:
    "bg-emerald-50 text-emerald-900 dark:bg-emerald-950 dark:text-emerald-200 border-emerald-200 dark:border-emerald-900",
};

/** Encadré d'explication (aide de page, avertissement, conséquence). */
export function HelpNote({
  topic,
  title,
  children,
  tone = "info",
  className,
}: {
  topic?: string;
  title?: ReactNode;
  children?: ReactNode;
  tone?: NoteTone;
  className?: string;
}) {
  return (
    <div className={`rounded border px-3 py-2 text-sm ${NOTE_CLASS[tone]} ${className ?? ""}`}>
      {title && (
        <p className="font-semibold">
          <span>{title}</span>
          {topic && <HelpTip topic={topic} className="align-middle" />}
        </p>
      )}
      {children && <div className={title ? "mt-1" : ""}>{children}</div>}
    </div>
  );
}

/** Message d'erreur accompagné d'un conseil d'action. */
export function ErrorNote({
  children,
  hint,
  topic,
  className,
}: {
  children: ReactNode;
  hint?: ReactNode;
  topic?: string;
  className?: string;
}) {
  return (
    <div
      className={`rounded border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-800 dark:border-red-900 dark:bg-red-950 dark:text-red-300 ${className ?? ""}`}
    >
      <p className="font-semibold">
        {children}
        {topic && <HelpTip topic={topic} className="align-middle" />}
      </p>
      {hint && <p className="mt-1 text-xs">{hint}</p>}
    </div>
  );
}

// ------------------------------------------------------------------ dialogues

export interface ConfirmOptions {
  title: string;
  /** Explication principale (une ou deux phrases). */
  message?: ReactNode;
  /** Liste des conséquences concrètes, affichée point par point. */
  consequences?: string[];
  /** Sujet d'aide affiché dans le dialogue. */
  topic?: string;
  confirmLabel?: string;
  cancelLabel?: string;
  danger?: boolean;
}

interface ConfirmState extends ConfirmOptions {
  resolve: (value: boolean) => void;
}

const ConfirmContext = createContext<((options: ConfirmOptions) => Promise<boolean>) | null>(
  null,
);

export function ConfirmProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<ConfirmState | null>(null);

  const confirm = useCallback(
    (options: ConfirmOptions) =>
      new Promise<boolean>((resolve) => {
        setState({ ...options, resolve });
      }),
    [],
  );

  const close = (value: boolean) => {
    setState((current) => {
      current?.resolve(value);
      return null;
    });
  };

  return (
    <ConfirmContext.Provider value={confirm}>
      {children}
      {state && (
        <ConfirmDialog
          options={state}
          onCancel={() => close(false)}
          onConfirm={() => close(true)}
        />
      )}
    </ConfirmContext.Provider>
  );
}

/** Dialogue de confirmation explicatif (remplace `window.confirm`). */
export function useConfirm(): (options: ConfirmOptions) => Promise<boolean> {
  const context = useContext(ConfirmContext);
  if (!context) {
    throw new Error("useConfirm hors ConfirmProvider");
  }
  return context;
}

function ConfirmDialog({
  options,
  onCancel,
  onConfirm,
}: {
  options: ConfirmOptions;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  const titleId = useId();
  const confirmRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    confirmRef.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onCancel();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onCancel]);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4"
      onClick={onCancel}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className="w-full max-w-lg rounded-lg bg-white p-5 shadow-xl dark:bg-slate-900"
        onClick={(event) => event.stopPropagation()}
      >
        <h2 id={titleId} className="flex items-center gap-1 text-lg font-semibold">
          {options.title}
          {options.topic && <HelpTip topic={options.topic} />}
        </h2>
        {options.message && (
          <p className="mt-2 text-sm text-slate-700 dark:text-slate-200">{options.message}</p>
        )}
        {options.consequences && options.consequences.length > 0 && (
          <ul className="mt-3 list-inside list-disc space-y-1 rounded bg-slate-50 p-3 text-sm text-slate-700 dark:bg-slate-800 dark:text-slate-200">
            {options.consequences.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        )}
        <div className="mt-5 flex justify-end gap-2">
          <button
            type="button"
            className="rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
            onClick={onCancel}
          >
            {options.cancelLabel ?? "Annuler"}
          </button>
          <button
            type="button"
            ref={confirmRef}
            className={`rounded px-3 py-1.5 text-sm text-white ${
              options.danger
                ? "bg-red-700 hover:bg-red-800"
                : "bg-slate-900 hover:bg-slate-700 dark:bg-slate-100 dark:text-slate-900 dark:hover:bg-white"
            }`}
            onClick={onConfirm}
          >
            {options.confirmLabel ?? "Confirmer"}
          </button>
        </div>
      </div>
    </div>
  );
}

export interface PromptOptions {
  title: string;
  message?: ReactNode;
  label: string;
  /** Type du champ (password par défaut pour les mots de passe). */
  type?: "text" | "password";
  placeholder?: string;
  defaultValue?: string;
  confirmLabel?: string;
  cancelLabel?: string;
  /** Règle de validation simple (message d'erreur si non respectée). */
  validate?: (value: string) => string | null;
  topic?: string;
}

interface PromptState extends PromptOptions {
  resolve: (value: string | null) => void;
}

const PromptContext = createContext<
  ((options: PromptOptions) => Promise<string | null>) | null
>(null);

export function PromptProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<PromptState | null>(null);

  const prompt = useCallback(
    (options: PromptOptions) =>
      new Promise<string | null>((resolve) => {
        setState({ ...options, resolve });
      }),
    [],
  );

  const close = (value: string | null) => {
    setState((current) => {
      current?.resolve(value);
      return null;
    });
  };

  return (
    <PromptContext.Provider value={prompt}>
      {children}
      {state && (
        <PromptDialog
          options={state}
          onCancel={() => close(null)}
          onSubmit={(value) => close(value)}
        />
      )}
    </PromptContext.Provider>
  );
}

/** Dialogue de saisie explicatif (remplace `window.prompt`). */
export function usePrompt(): (options: PromptOptions) => Promise<string | null> {
  const context = useContext(PromptContext);
  if (!context) {
    throw new Error("usePrompt hors PromptProvider");
  }
  return context;
}

function PromptDialog({
  options,
  onCancel,
  onSubmit,
}: {
  options: PromptOptions;
  onCancel: () => void;
  onSubmit: (value: string) => void;
}) {
  const titleId = useId();
  const [value, setValue] = useState(options.defaultValue ?? "");
  const [error, setError] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    inputRef.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onCancel();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onCancel]);

  function submit(event: React.FormEvent) {
    event.preventDefault();
    const problem = options.validate?.(value) ?? null;
    if (problem) {
      setError(problem);
      return;
    }
    onSubmit(value);
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4"
      onClick={onCancel}
    >
      <form
        onSubmit={submit}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className="w-full max-w-md rounded-lg bg-white p-5 shadow-xl dark:bg-slate-900"
        onClick={(event) => event.stopPropagation()}
      >
        <h2 id={titleId} className="flex items-center gap-1 text-lg font-semibold">
          {options.title}
          {options.topic && <HelpTip topic={options.topic} />}
        </h2>
        {options.message && (
          <p className="mt-2 text-sm text-slate-700 dark:text-slate-200">{options.message}</p>
        )}
        <label className="mt-4 block text-sm">
          {options.label}
          <input
            ref={inputRef}
            type={options.type ?? "password"}
            value={value}
            placeholder={options.placeholder}
            onChange={(event) => {
              setValue(event.target.value);
              setError(null);
            }}
            className="mt-1 w-full rounded border border-slate-300 px-2 py-1.5 dark:border-slate-700"
          />
        </label>
        {error && <p className="mt-2 text-sm text-red-700 dark:text-red-400">{error}</p>}
        <div className="mt-5 flex justify-end gap-2">
          <button
            type="button"
            className="rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
            onClick={onCancel}
          >
            {options.cancelLabel ?? "Annuler"}
          </button>
          <button
            type="submit"
            className="rounded bg-slate-900 px-3 py-1.5 text-sm text-white hover:bg-slate-700 dark:bg-slate-100 dark:text-slate-900 dark:hover:bg-white"
          >
            {options.confirmLabel ?? "Valider"}
          </button>
        </div>
      </form>
    </div>
  );
}
