/** Aide contextuelle : infobulles, champs expliqués, notes, dialogues.
 *
 * Objectif : un utilisateur sans culture technique doit comprendre, au moment où
 * il agit, ce que fait chaque bouton et ce que signifie chaque option. Rien
 * n'est masqué : l'aide s'ajoute, elle ne retire aucune fonction.
 *
 * Le contenu (titres, explications, étapes) vit dans le bundle d'interface —
 * voir `locales/<langue>.json` et `webui/src/i18n/`.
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
  useRef,
  useState,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";
import { Link } from "react-router-dom";
import { useDialogFocus, FOCUSABLE } from "../a11y";
import { useI18n } from "../i18n";

export { useSimpleMode } from "../i18n";

// ------------------------------------------------------------------ infobulle

const POPOVER_WIDTH = 340;

function usePopover(open: boolean) {
  const triggerRef = useRef<HTMLElement | null>(null);
  const panelRef = useRef<HTMLDivElement | null>(null);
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

  return { triggerRef, panelRef, rect };
}

function positionStyle(rect: DOMRect | null): React.CSSProperties {
  if (!rect) {
    return { top: 0, left: 0, visibility: "hidden" };
  }
  const spaceBelow = window.innerHeight - rect.bottom;
  const openUp = spaceBelow < 220 && rect.top > spaceBelow;
  const rtl = document.documentElement.dir === "rtl";
  const left = rtl
    ? Math.max(8, Math.min(rect.right - POPOVER_WIDTH, window.innerWidth - POPOVER_WIDTH - 8))
    : Math.max(8, Math.min(rect.left, window.innerWidth - POPOVER_WIDTH - 8));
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
  const { help, t } = useI18n();
  const content = help(topic);
  if (!content) {
    return <p className="text-sm">{t("help.popover.no_help")}</p>;
  }
  const related = (content.related ?? []).filter((id) => help(id));
  return (
    <div className="space-y-2.5">
      <p className="pe-6 text-sm font-semibold text-ink">{content.title}</p>
      <p className="text-sm leading-relaxed text-ink-soft">{content.plain}</p>
      {content.steps && content.steps.length > 0 && (
        <ol className="list-inside list-decimal space-y-1 text-sm text-ink-soft">
          {content.steps.map((step) => (
            <li key={step}>{step}</li>
          ))}
        </ol>
      )}
      {content.technical && (
        <p className="rounded-control bg-surface-3 px-2.5 py-1.5 text-xs text-ink-soft">
          <span className="font-semibold text-ink">{t("help.popover.technical")}</span>
          {content.technical}
        </p>
      )}
      {content.warning && (
        <p className="rounded-control bg-warn-soft px-2.5 py-1.5 text-xs text-warn">
          <span className="font-semibold">{t("help.popover.warning")}</span>
          {content.warning}
        </p>
      )}
      {related.length > 0 && (
        <div className="flex flex-wrap gap-1 pt-1">
          {related.map((id) => (
            <button
              key={id}
              type="button"
              className="rounded-pill border border-line-strong bg-surface px-2 py-0.5 text-xs text-ink-soft hover:bg-surface-3 hover:text-ink"
              onClick={(event) => {
                event.preventDefault();
                event.stopPropagation();
                onPick(id);
              }}
            >
              {help(id)?.title ?? id}
            </button>
          ))}
        </div>
      )}
      <Link
        to={`/guide#topic-${topic}`}
        className="inline-block pt-1 text-xs font-medium text-accent hover:underline"
        onClick={(event) => {
          event.stopPropagation();
          onClose();
        }}
      >
        {t("help.popover.open_guide")}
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
  panelRef: React.RefObject<HTMLDivElement | null>;
}

/** Contenu flottant (positionné en `fixed` pour ne pas être rogné par un tableau). */
function Popover({ topic, onClose, onEnter, onLeave, rect, panelRef }: PopoverProps) {
  const { t } = useI18n();
  const [current, setCurrent] = useState(topic);
  useEffect(() => {
    setCurrent(topic);
  }, [topic]);

  return (
    <div
      ref={panelRef}
      role="dialog"
      aria-label={t("help.popover.title")}
      className="z-50 rounded-card border border-line bg-surface p-4 text-start shadow-pop"
      style={positionStyle(rect)}
      onMouseEnter={onEnter}
      onMouseLeave={onLeave}
      onClick={(event) => event.stopPropagation()}
    >
      <PopoverBody topic={current} onPick={setCurrent} onClose={onClose} />
      <button
        type="button"
        className="absolute end-2 top-2 rounded-control px-1.5 py-0.5 text-xs text-ink-mute hover:bg-surface-3 hover:text-ink"
        onClick={(event) => {
          event.stopPropagation();
          onClose();
        }}
        aria-label={t("help.popover.close")}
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
  // On démarre en indicateur non focalisable : le premier rendu ne peut donc
  // jamais imbriquer un bouton dans un bouton. Après montage, si le déclencheur
  // n'est pas dans un contrôle interactif, il devient un vrai bouton.
  const [nested, setNested] = useState(true);
  const { triggerRef, panelRef, rect } = usePopover(open);
  const pinnedRef = useRef(pinned);
  const overPanelRef = useRef(overPanel);
  const hideTimer = useRef<number | null>(null);
  const focusMoved = useRef(false);

  useEffect(() => {
    pinnedRef.current = pinned;
  }, [pinned]);

  useEffect(() => {
    overPanelRef.current = overPanel;
  }, [overPanel]);

  // Un déclencheur placé dans un bouton, un lien ou un libellé ne doit pas
  // ajouter un contrôle focalisable imbriqué : il devient alors un simple
  // indicateur visuel (le survol et le clic restent fonctionnels).
  useEffect(() => {
    const node = triggerRef.current;
    if (!node) return;
    setNested(
      Boolean(
        node.closest('button, a, label, [role="button"], [role="link"], [role="tab"]'),
      ),
    );
  }, [triggerRef]);

  const clearHide = useCallback(() => {
    if (hideTimer.current !== null) {
      window.clearTimeout(hideTimer.current);
      hideTimer.current = null;
    }
  }, []);

  useEffect(() => clearHide, [clearHide]);

  // Une infobulle épinglée (clic ou Entrée) contient des liens et un bouton de
  // fermeture : le focus doit y entrer, puis revenir au déclencheur à la
  // fermeture. Une ouverture au survol ne déplace jamais le focus.
  useEffect(() => {
    if (open && pinned && panelRef.current) {
      const panel = panelRef.current;
      const first = panel.querySelector<HTMLElement>(FOCUSABLE) ?? panel;
      first.focus();
      focusMoved.current = true;
    } else if (!open && focusMoved.current) {
      focusMoved.current = false;
      triggerRef.current?.focus();
    }
    return () => {
      if (focusMoved.current) {
        focusMoved.current = false;
        triggerRef.current?.focus();
      }
    };
  }, [open, pinned, panelRef, triggerRef]);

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
      if (!target) return;
      if (triggerRef.current?.contains(target) || panelRef.current?.contains(target)) return;
      setOpen(false);
      setPinned(false);
      setOverPanel(false);
    };
    document.addEventListener("keydown", onKey);
    document.addEventListener("mousedown", onPointerDown);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("mousedown", onPointerDown);
    };
  }, [open, triggerRef, panelRef]);

  const show = useCallback(() => {
    clearHide();
    setOpen(true);
  }, [clearHide]);

  const hide = useCallback(() => {
    // Petit délai : le pointeur doit pouvoir passer du déclencheur au panneau
    // (rendu dans un portail, donc hors du DOM du déclencheur).
    clearHide();
    hideTimer.current = window.setTimeout(() => {
      if (!pinnedRef.current && !overPanelRef.current) setOpen(false);
    }, 120);
  }, [clearHide]);

  const panelEnter = useCallback(() => {
    clearHide();
    setOverPanel(true);
  }, [clearHide]);

  const panelLeave = useCallback(() => {
    setOverPanel(false);
    if (!pinnedRef.current) setOpen(false);
  }, []);

  return {
    open,
    pinned,
    nested,
    setPinned,
    setOpen,
    triggerRef,
    panelRef,
    rect,
    show,
    hide,
    panelEnter,
    panelLeave,
  };
}

export interface HelpTipProps {
  /** Clé du sujet d'aide (section `help` du bundle). */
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
    nested,
    setPinned,
    setOpen,
    triggerRef,
    panelRef,
    rect,
    show,
    hide,
    panelEnter,
    panelLeave,
  } = useHelpPopover();
  const { help, t } = useI18n();
  const content = help(topic);

  if (!content) {
    return null;
  }

  const toggle = (event: React.MouseEvent) => {
    // `preventDefault` : évite d'activer un `<label>` ou un bouton englobant.
    event.preventDefault();
    event.stopPropagation();
    if (pinned && open) {
      setOpen(false);
      setPinned(false);
    } else {
      setPinned(true);
      setOpen(true);
    }
  };

  const triggerClass = `ms-1 inline-flex size-5 items-center justify-center rounded-full border border-line-strong bg-surface-2 text-[11px] font-semibold leading-none text-ink-mute hover:border-accent hover:bg-accent-soft hover:text-accent ${className ?? ""}`;

  return (
    <span className="relative inline-block align-middle">
      {nested ? (
        <span
          ref={(node) => {
            triggerRef.current = node;
          }}
          title={title ?? content.title}
          aria-hidden="true"
          className={triggerClass}
          onMouseEnter={show}
          onMouseLeave={hide}
          onClick={toggle}
        >
          {label}
        </span>
      ) : (
        <button
          type="button"
          ref={(node) => {
            triggerRef.current = node;
          }}
          title={title ?? content.title}
          aria-label={t("help.tip.aria", { title: content.title })}
          aria-expanded={open}
          aria-haspopup="dialog"
          className={triggerClass}
          onMouseEnter={show}
          onMouseLeave={hide}
          onFocus={show}
          onBlur={hide}
          onClick={toggle}
        >
          {label}
        </button>
      )}
      {open &&
        typeof document !== "undefined" &&
        createPortal(
          <Popover
            topic={topic}
            rect={rect}
            panelRef={panelRef}
            onEnter={panelEnter}
            onLeave={panelLeave}
            onClose={() => {
              setOpen(false);
              setPinned(false);
            }}
          />,
          document.body,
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
    nested,
    setPinned,
    setOpen,
    triggerRef,
    panelRef,
    rect,
    show,
    hide,
    panelEnter,
    panelLeave,
  } = useHelpPopover();
  const { help } = useI18n();
  const content = help(topic);
  if (!content) {
    return <>{children}</>;
  }

  const toggle = (event: React.MouseEvent) => {
    event.preventDefault();
    event.stopPropagation();
    if (pinned && open) {
      setOpen(false);
      setPinned(false);
    } else {
      setPinned(true);
      setOpen(true);
    }
  };

  const triggerClass = `cursor-help border-b border-dotted border-line-strong text-start text-ink hover:border-accent hover:text-accent ${className ?? ""}`;

  return (
    <span className="relative inline-block">
      {nested ? (
        <span
          ref={(node) => {
            triggerRef.current = node;
          }}
          title={content.title}
          className={triggerClass}
          onMouseEnter={show}
          onMouseLeave={hide}
          onClick={toggle}
        >
          {children ?? content.title}
        </span>
      ) : (
        <button
          type="button"
          ref={(node) => {
            triggerRef.current = node;
          }}
          title={content.title}
          className={triggerClass}
          onMouseEnter={show}
          onMouseLeave={hide}
          onFocus={show}
          onBlur={hide}
          onClick={toggle}
        >
          {children ?? content.title}
        </button>
      )}
      {open &&
        typeof document !== "undefined" &&
        createPortal(
          <Popover
            topic={topic}
            rect={rect}
            panelRef={panelRef}
            onEnter={panelEnter}
            onLeave={panelLeave}
            onClose={() => {
              setOpen(false);
              setPinned(false);
            }}
          />,
          document.body,
        )}
    </span>
  );
}

// ------------------------------------------------------------------ champs

export interface HelpFieldProps {
  /** Sujet d'aide (clé du bundle). */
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
    <div className={className}>
      <label className="block text-sm">
        <span className="inline-flex items-baseline gap-0.5 text-xs font-medium text-ink-soft">
          <span>{label}</span>
          {topic && <HelpTip topic={topic} />}
        </span>
        {children}
      </label>
      {hint && <span className="mt-1 block text-xs text-ink-mute">{hint}</span>}
    </div>
  );
}

export type NoteTone = "info" | "warning" | "danger" | "success";

const NOTE_CLASS: Record<NoteTone, string> = {
  info: "border-run/25 bg-run-soft text-run",
  warning: "border-warn/25 bg-warn-soft text-warn",
  danger: "border-danger/25 bg-danger-soft text-danger",
  success: "border-ok/25 bg-ok-soft text-ok",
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
    <div className={`rounded-control border px-3.5 py-2.5 text-sm leading-relaxed ${NOTE_CLASS[tone]} ${className ?? ""}`}>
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
      role="alert"
      className={`rounded-control border border-danger/30 bg-danger-soft px-3.5 py-2.5 text-sm text-danger ${className ?? ""}`}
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
  const { t } = useI18n();
  const titleId = useId();
  const messageId = useId();
  const confirmRef = useRef<HTMLButtonElement | null>(null);
  const dialogRef = useRef<HTMLDivElement | null>(null);

  useDialogFocus(dialogRef, confirmRef);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onCancel();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onCancel]);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 p-4"
      onClick={onCancel}
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={options.message ? messageId : undefined}
        className="w-full max-w-lg rounded-card border border-line bg-surface p-6 shadow-pop"
        onClick={(event) => event.stopPropagation()}
      >
        <h2 id={titleId} className="flex items-center gap-1 text-base font-semibold text-ink">
          {options.title}
          {options.topic && <HelpTip topic={options.topic} />}
        </h2>
        {options.message && (
          <p id={messageId} className="mt-2 text-sm leading-relaxed text-ink-soft">
            {options.message}
          </p>
        )}
        {options.consequences && options.consequences.length > 0 && (
          <ul className="mt-3.5 list-inside list-disc space-y-1 rounded-control bg-surface-2 p-3.5 text-sm text-ink-soft">
            {options.consequences.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        )}
        <div className="mt-6 flex justify-end gap-2">
          <button
            type="button"
            className="rounded-control border border-line-strong bg-surface px-3.5 py-1.5 text-sm font-medium text-ink hover:bg-surface-3"
            onClick={onCancel}
          >
            {options.cancelLabel ?? t("dialog.cancel")}
          </button>
          <button
            type="button"
            ref={confirmRef}
            className={`rounded-control px-3.5 py-1.5 text-sm font-medium text-on-accent ${
              options.danger ? "bg-danger hover:opacity-90" : "bg-accent text-on-accent hover:bg-accent-ink"
            }`}
            onClick={onConfirm}
          >
            {options.confirmLabel ?? t("dialog.confirm")}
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
  const { t } = useI18n();
  const titleId = useId();
  const messageId = useId();
  const errorId = useId();
  const [value, setValue] = useState(options.defaultValue ?? "");
  const [error, setError] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const dialogRef = useRef<HTMLFormElement | null>(null);

  useDialogFocus(dialogRef, inputRef);

  useEffect(() => {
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
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 p-4"
      onClick={onCancel}
    >
      <form
        ref={dialogRef}
        onSubmit={submit}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={options.message ? messageId : undefined}
        className="w-full max-w-md rounded-card border border-line bg-surface p-6 shadow-pop"
        onClick={(event) => event.stopPropagation()}
      >
        <h2 id={titleId} className="flex items-center gap-1 text-base font-semibold text-ink">
          {options.title}
          {options.topic && <HelpTip topic={options.topic} />}
        </h2>
        {options.message && (
          <p id={messageId} className="mt-2 text-sm leading-relaxed text-ink-soft">
            {options.message}
          </p>
        )}
        <label className="mt-4 block text-xs font-medium text-ink-soft">
          {options.label}
          <input
            ref={inputRef}
            type={options.type ?? "password"}
            value={value}
            placeholder={options.placeholder}
            aria-invalid={error ? true : undefined}
            aria-describedby={error ? errorId : undefined}
            onChange={(event) => {
              setValue(event.target.value);
              setError(null);
            }}
            className="mt-1.5 w-full rounded-control border border-line-strong bg-surface px-2.5 py-1.5 text-sm text-ink placeholder:text-ink-mute focus:border-accent"
          />
        </label>
        {error && (
          <p id={errorId} role="alert" className="mt-2 text-sm text-danger">
            {error}
          </p>
        )}
        <div className="mt-6 flex justify-end gap-2">
          <button
            type="button"
            className="rounded-control border border-line-strong bg-surface px-3.5 py-1.5 text-sm font-medium text-ink hover:bg-surface-3"
            onClick={onCancel}
          >
            {options.cancelLabel ?? t("dialog.cancel")}
          </button>
          <button
            type="submit"
            className="rounded-control bg-accent px-3.5 py-1.5 text-sm font-medium text-on-accent hover:bg-accent-ink"
          >
            {options.confirmLabel ?? t("dialog.validate")}
          </button>
        </div>
      </form>
    </div>
  );
}
