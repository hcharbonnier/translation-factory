/** Système de design de la webui — primitives partagées.
 *
 * Toutes les couleurs passent par les jetons de `styles.css` (`--color-*`) :
 * les composants ne portent aucune paire `dark:`, le thème sombre redéfinit
 * uniquement les variables. API volontairement petite : Button, Panel,
 * StatusPill, Progress, Field/inputs, Table, Tabs, Stat, EmptyState, Chip,
 * Collapsible, Toolbar, PageHeader.
 */

import {
  forwardRef,
  useId,
  useRef,
  useState,
  type ButtonHTMLAttributes,
  type HTMLAttributes,
  type InputHTMLAttributes,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
  type SelectHTMLAttributes,
  type TextareaHTMLAttributes,
} from "react";

export function cn(...parts: Array<string | false | null | undefined>): string {
  return parts.filter(Boolean).join(" ");
}

// ---------------------------------------------------------------- Button

export type ButtonVariant = "primary" | "secondary" | "ghost" | "danger" | "quiet";

const BUTTON_BASE =
  "inline-flex items-center justify-center gap-1.5 rounded-control font-medium transition-colors " +
  "disabled:cursor-not-allowed disabled:opacity-45 select-none";

const BUTTON_VARIANT: Record<ButtonVariant, string> = {
  primary:
    "bg-accent text-on-accent hover:bg-accent-ink shadow-[0_1px_2px_rgb(15_23_42/0.12)]",
  secondary:
    "border border-line-strong bg-surface text-ink hover:bg-surface-3",
  ghost: "text-ink-soft hover:bg-surface-3 hover:text-ink",
  danger: "bg-danger text-on-accent hover:opacity-90",
  quiet: "border border-danger/35 bg-transparent text-danger hover:bg-danger-soft",
};

const BUTTON_SIZE = {
  sm: "px-2.5 py-1 text-xs",
  md: "px-3.5 py-1.5 text-sm",
  lg: "px-4 py-2 text-sm",
};

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
  size?: keyof typeof BUTTON_SIZE;
  /** Affiche l'état d'attente (désactivé + aria-busy). */
  busy?: boolean;
}

/** Classes d'un bouton, pour les liens (`<Link>`, `<a>`) habillés en bouton. */
export function buttonClass(
  variant: ButtonVariant = "secondary",
  size: keyof typeof BUTTON_SIZE = "md",
): string {
  return cn(BUTTON_BASE, BUTTON_VARIANT[variant], BUTTON_SIZE[size]);
}

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(function Button(
  { variant = "secondary", size = "md", busy = false, className, disabled, children, ...rest },
  ref,
) {
  return (
    <button
      ref={ref}
      type="button"
      disabled={disabled || busy}
      aria-busy={busy || undefined}
      className={cn(BUTTON_BASE, BUTTON_VARIANT[variant], BUTTON_SIZE[size], className)}
      {...rest}
    >
      {children}
    </button>
  );
});

// ---------------------------------------------------------------- Panel

export function Panel({
  title,
  description,
  actions,
  children,
  className,
  bodyClassName,
  padded = true,
}: {
  title?: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
  bodyClassName?: string;
  padded?: boolean;
}) {
  return (
    <section className={cn("rounded-card border border-line bg-surface shadow-card", className)}>
      {(title || actions) && (
        <header className="flex flex-wrap items-center gap-3 border-b border-line px-5 py-3.5">
          <div className="min-w-0">
            {title && <h2 className="text-sm font-semibold text-ink">{title}</h2>}
            {description && <p className="mt-0.5 text-xs text-ink-mute">{description}</p>}
          </div>
          {actions && <div className="ms-auto flex flex-wrap items-center gap-2">{actions}</div>}
        </header>
      )}
      <div className={cn(padded && "px-5 py-4", bodyClassName)}>{children}</div>
    </section>
  );
}

/** En-tête de page : titre, méta, actions. */
export function PageHeader({
  title,
  meta,
  actions,
  children,
}: {
  title: ReactNode;
  meta?: ReactNode;
  actions?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <header className="mb-5">
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="text-xl font-semibold tracking-tight text-ink">{title}</h1>
        {meta}
        {actions && <div className="ms-auto flex flex-wrap items-center gap-2">{actions}</div>}
      </div>
      {children && <div className="mt-1.5 text-sm text-ink-soft">{children}</div>}
    </header>
  );
}

// ------------------------------------------------------------ StatusPill

/** Statuts de job exposés par l'API (`jobs.status`). */
export const JOB_STATUS_KEYS: Record<string, string> = {
  none: "status.none",
  pending: "status.pending",
  running: "status.running",
  paused: "status.paused",
  stopping: "status.stopping",
  done: "status.done",
  failed: "status.failed",
  canceled: "status.canceled",
};

/** Phases et statuts terminaux d'un appel LLM en vol (HUD). */
export const LLM_CALL_STATUS_KEYS: Record<string, string> = {
  queued: "hud.llm.status.queued",
  rate_limited: "hud.llm.status.rate_limited",
  running: "hud.llm.status.running",
  ok: "hud.llm.status.ok",
  error: "hud.llm.status.error",
  canceled: "hud.llm.status.canceled",
};

const STATUS_TONE: Record<string, string> = {
  none: "bg-idle-soft text-idle",
  pending: "bg-run-soft text-run",
  queued: "bg-idle-soft text-idle",
  rate_limited: "bg-warn-soft text-warn",
  running: "bg-run-soft text-run",
  paused: "bg-warn-soft text-warn",
  stopping: "bg-warn-soft text-warn",
  ok: "bg-ok-soft text-ok",
  done: "bg-ok-soft text-ok",
  error: "bg-danger-soft text-danger",
  failed: "bg-danger-soft text-danger",
  canceled: "bg-idle-soft text-idle",
};

/** Ton d'une pastille ou d'une étiquette. */
export type ChipTone = "neutral" | "accent" | "ok" | "warn" | "danger" | "run";

const STATUS_TONE_TOKEN: Record<string, ChipTone> = {
  none: "neutral",
  pending: "run",
  queued: "neutral",
  rate_limited: "warn",
  running: "run",
  paused: "warn",
  stopping: "warn",
  ok: "ok",
  done: "ok",
  error: "danger",
  failed: "danger",
  canceled: "neutral",
};

/** Ton d'un statut de job : règle unique (pastilles, puces, marqueurs d'étape). */
export function statusTone(status: string): ChipTone {
  return STATUS_TONE_TOKEN[status] ?? "neutral";
}

/** Classes de surface encadrée d'un ton (marqueurs d'étape, cartes). */
export function toneSurface(tone: ChipTone): string {
  return {
    neutral: "border-line-strong bg-surface-2 text-ink-mute",
    accent: "border-accent bg-accent-soft text-accent-ink",
    ok: "border-ok bg-ok-soft text-ok",
    warn: "border-warn bg-warn-soft text-warn",
    danger: "border-danger bg-danger-soft text-danger",
    run: "border-run bg-run-soft text-run",
  }[tone];
}

// ------------------------------------------------------- Statuts de chapitre

/** Ton restreint des statuts de chapitre (compatible `Stat` et `Chip`). */
export type ChapterTone = "neutral" | "ok" | "warn" | "danger";

/** Libellés des statuts de chapitre (`chapters.status`) — règle unique. */
export const CHAPTER_STATUS_KEY: Record<string, string> = {
  ingested: "chapter.ingested",
  translated: "chapter.translated",
  flagged: "chapter.flagged",
  stale: "chapter.stale",
};

const CHAPTER_STATUS_TONE: Record<string, ChapterTone> = {
  ingested: "neutral",
  translated: "ok",
  flagged: "warn",
  stale: "danger",
};

/** Ton d'un statut de chapitre — règle unique (tableau de bord, fiche œuvre). */
export function chapterStatusTone(status: string): ChapterTone {
  return CHAPTER_STATUS_TONE[status] ?? "neutral";
}

const TONE_DOT: Record<ChapterTone, string> = {
  neutral: "bg-idle",
  ok: "bg-ok",
  warn: "bg-warn",
  danger: "bg-danger",
};

/** Classe de puce d'un statut de chapitre (barre de répartition). */
export function chapterStatusDot(status: string): string {
  return TONE_DOT[chapterStatusTone(status)];
}

const STATUS_DOT: Record<string, string> = {
  none: "bg-idle",
  pending: "bg-run/50",
  queued: "bg-idle",
  rate_limited: "bg-warn",
  running: "bg-run",
  paused: "bg-warn",
  stopping: "bg-warn",
  ok: "bg-ok",
  done: "bg-ok",
  error: "bg-danger",
  failed: "bg-danger",
  canceled: "bg-idle",
};

/** Pastille d'état : pastille + libellé (jamais la couleur seule). */
export function StatusPill({
  status,
  label,
  className,
}: {
  status: string;
  label: string;
  className?: string;
}) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 rounded-pill px-2.5 py-1 text-xs font-medium whitespace-nowrap",
        STATUS_TONE[status] ?? STATUS_TONE.none,
        className,
      )}
    >
      <span
        className={cn("size-1.5 rounded-full", STATUS_DOT[status] ?? STATUS_DOT.none)}
        aria-hidden="true"
      />
      {label}
    </span>
  );
}

/** Petite étiquette neutre (métadonnée, badge de série, etc.). */
export function Chip({
  children,
  tone = "neutral",
  className,
  title,
}: {
  children: ReactNode;
  tone?: ChipTone;
  className?: string;
  title?: string;
}) {
  const tones = {
    neutral: "bg-surface-3 text-ink-soft",
    accent: "bg-accent-soft text-accent-ink",
    ok: "bg-ok-soft text-ok",
    warn: "bg-warn-soft text-warn",
    danger: "bg-danger-soft text-danger",
    run: "bg-run-soft text-run",
  } as const;
  return (
    <span
      title={title}
      className={cn(
        "inline-flex items-center gap-1 rounded-pill px-2 py-0.5 text-xs font-medium",
        tones[tone],
        className,
      )}
    >
      {children}
    </span>
  );
}

// -------------------------------------------------------------- Progress

/** Barre de progression (ratio connu ou `current`/`total`). */
export function Progress({
  value,
  tone = "run",
  className,
  label,
}: {
  value: number | null;
  tone?: "run" | "ok" | "warn" | "danger";
  className?: string;
  /** Nom accessible de la barre (recommandé : le libellé de l'étape). */
  label?: string;
}) {
  const pct = value === null ? 8 : Math.min(100, Math.max(0, Math.round(value * 100)));
  const bar = {
    run: "bg-run",
    ok: "bg-ok",
    warn: "bg-warn",
    danger: "bg-danger",
  } as const;
  return (
    <div
      role="progressbar"
      aria-label={label}
      aria-valuenow={value === null ? undefined : Math.round(value * 100)}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuetext={value === null ? label : undefined}
      className={cn("h-1.5 w-full overflow-hidden rounded-pill bg-surface-3", className)}
    >
      <div
        className={cn(
          "h-full rounded-pill transition-[width] duration-300",
          bar[tone],
          value === null && "animate-pulse",
        )}
        style={{ width: `${pct}%` }}
      />
    </div>
  );
}

// ------------------------------------------------------- Fields & inputs

export const INPUT_CLASS =
  "w-full rounded-control border border-line-strong bg-surface px-2.5 py-1.5 text-sm text-ink " +
  "placeholder:text-ink-mute focus:border-accent disabled:opacity-50";

export function TextInput({
  className,
  ...rest
}: InputHTMLAttributes<HTMLInputElement>) {
  return <input className={cn(INPUT_CLASS, className)} {...rest} />;
}

export function TextArea({
  className,
  ...rest
}: TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return <textarea className={cn(INPUT_CLASS, "min-h-20 leading-relaxed", className)} {...rest} />;
}

export function Select({
  className,
  ...rest
}: SelectHTMLAttributes<HTMLSelectElement>) {
  return <select className={cn(INPUT_CLASS, "cursor-pointer", className)} {...rest} />;
}

export function Checkbox({
  label,
  hint,
  className,
  ...rest
}: InputHTMLAttributes<HTMLInputElement> & { label: ReactNode; hint?: ReactNode }) {
  const hintId = useId();
  return (
    <div className={className}>
      <label className="flex items-start gap-2 text-sm text-ink">
        <input
          type="checkbox"
          className="mt-0.5 size-4 shrink-0 cursor-pointer accent-[var(--color-accent)]"
          aria-describedby={hint ? hintId : undefined}
          {...rest}
        />
        <span>{label}</span>
      </label>
      {hint && (
        <span id={hintId} className="mt-0.5 ms-6 block text-xs text-ink-mute">
          {hint}
        </span>
      )}
    </div>
  );
}

/** Champ de formulaire : libellé, contrôle, aide contextuelle, indicateur.
 *
 * Le libellé est un `<label>` qui enveloppe le contrôle (input, select,
 * textarea) : le nom accessible ne contient donc ni l'aide (`hint`) ni le
 * `HelpTip`, tous deux rendus hors du `<label>` ou masqués aux lecteurs
 * d'écran. `HelpTip` sait qu'il est imbriqué et ne rend alors pas de contrôle
 * focalisable.
 */
export function Field({
  label,
  hint,
  aside,
  children,
  className,
}: {
  label: ReactNode;
  hint?: ReactNode;
  aside?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <div className={className}>
      <label className="block space-y-1">
        <span className="flex flex-wrap items-center gap-1.5 text-xs font-medium text-ink-soft">
          <span>{label}</span>
          {aside}
        </span>
        {children}
      </label>
      {hint && <span className="mt-1 block text-xs text-ink-mute">{hint}</span>}
    </div>
  );
}

// ----------------------------------------------------------------- Table

export function Table({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <div className={cn("ui-scroll overflow-x-auto", className)}>
      <table className="w-full border-collapse text-sm">{children}</table>
    </div>
  );
}

export function TH({
  children,
  className,
  ...rest
}: HTMLAttributes<HTMLTableCellElement> & { children?: ReactNode }) {
  return (
    <th
      scope="col"
      className={cn(
        "border-b border-line px-3 py-2 text-start text-xs font-semibold uppercase tracking-wide text-ink-mute",
        className,
      )}
      {...rest}
    >
      {children}
    </th>
  );
}

export function TD({
  children,
  className,
  ...rest
}: HTMLAttributes<HTMLTableCellElement> & { children?: ReactNode }) {
  return (
    <td className={cn("border-b border-line px-3 py-2.5 align-top text-ink", className)} {...rest}>
      {children}
    </td>
  );
}

export function TR({
  children,
  className,
  ...rest
}: HTMLAttributes<HTMLTableRowElement> & { children: ReactNode }) {
  return (
    <tr className={cn("hover:bg-surface-2", className)} {...rest}>
      {children}
    </tr>
  );
}

export function TEmpty({ colSpan, children }: { colSpan: number; children: ReactNode }) {
  return (
    <tr>
      <td colSpan={colSpan} className="px-3 py-8 text-center text-sm text-ink-mute">
        {children}
      </td>
    </tr>
  );
}

// ------------------------------------------------------------------ Tabs

export interface TabItem {
  key: string;
  label: ReactNode;
  badge?: ReactNode;
  /** Id du panneau contrôlé (ajoute `aria-controls` et l'id de l'onglet). */
  panelId?: string;
}

/** Onglets internes à une page (état local).
 *
 * Navigation clavier conforme au motif ARIA « tabs » : une seule tabulation
 * entre dans la liste (`tabIndex` mobile), puis flèches / Home / End changent
 * d'onglet. Le sens des flèches suit `dir` (RTL prêt).
 */
export function Tabs({
  items,
  value,
  onChange,
  className,
}: {
  items: TabItem[];
  value: string;
  onChange: (key: string) => void;
  className?: string;
}) {
  const tabRefs = useRef<Array<HTMLButtonElement | null>>([]);

  function move(event: ReactKeyboardEvent<HTMLButtonElement>, index: number) {
    const rtl = document.documentElement.dir === "rtl";
    const previousKey = rtl ? "ArrowRight" : "ArrowLeft";
    const nextKey = rtl ? "ArrowLeft" : "ArrowRight";
    let target: number | null = null;
    if (event.key === previousKey) target = (index - 1 + items.length) % items.length;
    else if (event.key === nextKey) target = (index + 1) % items.length;
    else if (event.key === "Home") target = 0;
    else if (event.key === "End") target = items.length - 1;
    if (target === null) return;
    event.preventDefault();
    const item = items[target];
    if (!item) return;
    onChange(item.key);
    tabRefs.current[target]?.focus();
  }

  return (
    <div
      className={cn("ui-scroll flex gap-1 overflow-x-auto border-b border-line", className)}
      role="tablist"
      aria-orientation="horizontal"
    >
      {items.map((item, index) => {
        const active = item.key === value;
        return (
          <button
            key={item.key}
            ref={(node) => {
              tabRefs.current[index] = node;
            }}
            type="button"
            role="tab"
            id={item.panelId ? `${item.panelId}-tab` : undefined}
            aria-controls={active ? item.panelId : undefined}
            aria-selected={active}
            tabIndex={active ? 0 : -1}
            onClick={() => onChange(item.key)}
            onKeyDown={(event) => move(event, index)}
            className={cn(
              "-mb-px flex items-center gap-2 border-b-2 px-3.5 py-2.5 text-sm font-medium whitespace-nowrap transition-colors",
              active
                ? "border-accent text-accent-ink"
                : "border-transparent text-ink-mute hover:border-line-strong hover:text-ink",
            )}
          >
            {item.label}
            {item.badge !== undefined && item.badge !== null && (
              <span className="rounded-pill bg-surface-3 px-1.5 py-0.5 text-[11px] text-ink-soft">
                {item.badge}
              </span>
            )}
          </button>
        );
      })}
    </div>
  );
}

// ------------------------------------------------------------------ Stat

export function Stat({
  label,
  value,
  hint,
  tone = "neutral",
}: {
  label: ReactNode;
  value: ReactNode;
  hint?: ReactNode;
  tone?: "neutral" | "ok" | "warn" | "danger" | "run";
}) {
  const valueTone = {
    neutral: "text-ink",
    ok: "text-ok",
    warn: "text-warn",
    danger: "text-danger",
    run: "text-run",
  } as const;
  return (
    <div className="rounded-card border border-line bg-surface-2 px-3.5 py-3">
      <div className="text-xs font-medium text-ink-mute">{label}</div>
      <div className={cn("mt-1 text-lg font-semibold tabular-nums", valueTone[tone])}>{value}</div>
      {hint && <div className="mt-0.5 text-xs text-ink-mute">{hint}</div>}
    </div>
  );
}

export function StatGrid({ children }: { children: ReactNode }) {
  return <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">{children}</div>;
}

// ------------------------------------------------------------- EmptyState

export function EmptyState({
  title,
  children,
  action,
  className,
}: {
  title?: ReactNode;
  children?: ReactNode;
  action?: ReactNode;
  className?: string;
}) {
  return (
    <div
      className={cn(
        "rounded-card border border-dashed border-line-strong bg-surface-2 px-6 py-8 text-center",
        className,
      )}
    >
      {title && <p className="text-sm font-medium text-ink">{title}</p>}
      {children && <div className="mx-auto mt-1 max-w-md text-xs text-ink-mute">{children}</div>}
      {action && <div className="mt-3 flex justify-center">{action}</div>}
    </div>
  );
}

// ------------------------------------------------------------ Collapsible

export function Collapsible({
  summary,
  actions,
  children,
  defaultOpen = false,
  className,
}: {
  summary: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  defaultOpen?: boolean;
  className?: string;
}) {
  const [open, setOpen] = useState(defaultOpen);
  const contentId = useId();
  return (
    <div className={cn("rounded-card border border-line bg-surface", className)}>
      <div className="flex items-center gap-2 px-4 py-2.5">
        <button
          type="button"
          onClick={() => setOpen(!open)}
          aria-expanded={open}
          aria-controls={contentId}
          className="flex min-w-0 flex-1 items-center gap-2 text-start text-sm font-medium text-ink"
        >
          <svg
            className={cn("size-3.5 shrink-0 text-ink-mute transition-transform", open && "rotate-90")}
            viewBox="0 0 16 16"
            fill="none"
            aria-hidden="true"
          >
            <path d="M6 3.5 10.5 8 6 12.5" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
          </svg>
          <span className="truncate">{summary}</span>
        </button>
        {actions && <div className="flex items-center gap-2">{actions}</div>}
      </div>
      {open && (
        <div id={contentId} className="border-t border-line px-4 py-3.5">
          {children}
        </div>
      )}
    </div>
  );
}

/** Petit chevron pour les dépliants internes d'une carte. */
export function Disclosure({
  summary,
  children,
  className,
}: {
  summary: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <details className={cn("group", className)}>
      <summary className="flex cursor-pointer list-none items-center gap-1.5 text-xs font-medium text-ink-soft hover:text-ink [&::-webkit-details-marker]:hidden">
        <svg
          className="size-3 text-ink-mute transition-transform group-open:rotate-90"
          viewBox="0 0 16 16"
          fill="none"
          aria-hidden="true"
        >
          <path d="M6 3.5 10.5 8 6 12.5" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
        </svg>
        {summary}
      </summary>
      <div className="mt-2">{children}</div>
    </details>
  );
}

// ---------------------------------------------------------------- Toolbar

export function Toolbar({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <div className={cn("flex flex-wrap items-center gap-2.5", className)}>{children}</div>
  );
}
