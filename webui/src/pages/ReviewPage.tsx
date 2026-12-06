/** Relecture bilingue : source / traduction / QA, par chapitre et par segment. */

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { useParams } from "react-router-dom";
import {
  api,
  type AiProposal,
  type AuthorNoteInfo,
  type ChapterInfo,
  type ExpressionInfo,
  type ExpressionUsages,
  type FlagReason,
  type LlmCatalog,
  type LlmCatalogModel,
  type ProposalStatus,
  type QaResultInfo,
  type SegmentInfo,
} from "../api";
import { useAuth } from "../auth";
import { WorkLayout } from "../components/WorkLayout";
import { ErrorNote, HelpNote, HelpTip, Term, useConfirm } from "../help";
import { useI18n } from "../i18n";
import {
  Button,
  Checkbox,
  Chip,
  Panel,
  Select,
  Table,
  TD,
  TH,
  TR,
  TEmpty,
  TextArea,
  TextInput,
  Toolbar,
  cn,
} from "../ui";

/** Expression recherchée dans l'œuvre (entité de la bible ou texte libre). */
type ExpressionLookup =
  | { kind: "entity"; id: string; label: string }
  | { kind: "text"; q: string; label: string };

/** Clé de libellé du verdict consultatif du juge (worth keeping / …). */
function verdictLabelKey(verdict: string | null | undefined) {
  return verdict === "accepted"
    ? "review.draft.verdict.accepted"
    : verdict === "flagged"
      ? "review.draft.verdict.flagged"
      : "review.draft.verdict.repair";
}

/** Provenance de la borne de ratio (B-9, politique à trois niveaux). */
export type RatioCalibrationInfo = {
  state: "pair" | "online" | "default";
  samples: number;
  median: number | null;
  bounds: number[] | Record<string, number[]>;
  source_family: string;
};

function formatRatioBounds(bounds: RatioCalibrationInfo["bounds"]): string {
  if (Array.isArray(bounds)) {
    return `[${bounds.map((value) => value.toFixed(2)).join(", ")}]`;
  }
  return Object.entries(bounds)
    .map(([type, range]) => `${type} [${range.map((value) => value.toFixed(2)).join(", ")}]`)
    .join(" · ");
}

/** Puce unique d'état de calibration du ratio, avec provenance en infobulle. */
export function RatioCalibrationChip({ checks }: { checks: unknown }) {
  const { t } = useI18n();
  const list = Array.isArray(checks)
    ? (checks as Array<{ name?: string; calibration?: RatioCalibrationInfo | null }>)
    : [];
  const calibration = list.find((check) => check.name === "ratio")?.calibration;
  if (!calibration) return null;
  const label =
    calibration.state === "default"
      ? t("review.draft.ratio_calibration.default")
      : calibration.state === "online"
        ? t("review.draft.ratio_calibration.online", { samples: calibration.samples })
        : t("review.draft.ratio_calibration.pair");
  const median =
    calibration.median === null || calibration.median === undefined
      ? "-"
      : calibration.median.toFixed(2);
  const tooltip = t("review.draft.ratio_calibration.tooltip", {
    family: calibration.source_family,
    samples: calibration.samples,
    median,
    bounds: formatRatioBounds(calibration.bounds),
  });
  return (
    <Chip tone={calibration.state === "default" ? "warn" : "ok"} title={tooltip}>
      {label}
    </Chip>
  );
}

type Translate = (key: string, params?: Record<string, string | number>) => string;

function flagSeverityLabel(severity: string | null | undefined, t: Translate): string {
  if (!severity) return "";
  const key = `review.flag_reason.severity.${severity}`;
  const translated = t(key);
  return translated === key ? severity : translated;
}

function flagReasonLabel(reason: FlagReason, t: Translate): string {
  switch (reason.code) {
    case "status_flagged":
      return t("review.flag_reason.status");
    case "deterministic_check_failed":
      return t("review.flag_reason.deterministic", { name: reason.detail ?? "check" });
    case "judge_issue":
      return t("review.flag_reason.judge_issue", {
        severity: flagSeverityLabel(reason.severity, t),
        category: reason.detail ?? "issue",
      });
    case "judge_low_confidence":
      return t("review.flag_reason.confidence", {
        value: reason.confidence === null ? "?" : reason.confidence.toFixed(2),
      });
    case "judge_minor_issues":
      return t("review.flag_reason.minor_count", { count: reason.count ?? 0 });
    case "judge_verdict":
      return t("review.flag_reason.verdict", {
        verdict: t(verdictLabelKey(reason.detail)),
      });
    case "judge_unavailable":
      return t("review.flag_reason.judge_unavailable", {
        reason: reason.detail ?? "unavailable",
      });
    case "bible_name_missing":
      return reason.expected
        ? `${t("review.flag_reason.bible_missing")} - ${t("review.flag_reason.expected", {
            form: reason.expected,
          })}`
        : t("review.flag_reason.bible_missing");
    case "bible_name_stray":
      return reason.expected
        ? `${t("review.flag_reason.bible_stray")} - ${t("review.flag_reason.expected", {
            form: reason.expected,
          })}`
        : t("review.flag_reason.bible_stray");
    default:
      return reason.detail ?? reason.code;
  }
}

function flagReasonTone(severity: string | null | undefined): "danger" | "warn" | "neutral" {
  if (severity === "critical" || severity === "blocking") return "danger";
  if (severity === "major" || severity === "warning" || severity === "minor") return "warn";
  return "neutral";
}

/** Nombre maximal d'occurrences surlignees (borne anti-boucle pathologique). */
const MAX_QUOTE_HIGHLIGHTS = 20;

type QuoteRange = { start: number; end: number };

/** Occurrences exactes de `quote` dans `text`, par `indexOf` (aucune regex). */
function exactQuoteRanges(text: string, quote: string): QuoteRange[] {
  const ranges: QuoteRange[] = [];
  if (!quote) return ranges;
  let from = 0;
  while (ranges.length < MAX_QUOTE_HIGHLIGHTS && from <= text.length - quote.length) {
    const at = text.indexOf(quote, from);
    if (at === -1) break;
    ranges.push({ start: at, end: at + quote.length });
    from = at + quote.length;
  }
  return ranges;
}

/**
 * Pliage de casse commun aux deux cotes de la recherche. Le repli par point de
 * code evite le decalage des plages, et le sigma final est ramene a sigma pour
 * que « ΣΟΦΟΣ » et « σοφος » se rencontrent.
 */
function foldForSearch(char: string): string {
  return char.toLowerCase().split("\u03C2").join("\u03C3");
}

/**
 * Repli : espaces normalises et casse ignoree.
 *
 * La correspondance est construite par point de code, et chaque unite de la
 * forme minuscule est liee a la plage d'origine du point de code entier. Une
 * minuscule qui s'allonge (`I` turc, par exemple) ne decale donc jamais la
 * plage rendue : le debut et la fin pointent toujours sur l'original.
 */
function normalizedQuoteRanges(text: string, quote: string): QuoteRange[] {
  const needle = Array.from(quote.trim().split(/\s+/).join(" "))
    .map(foldForSearch)
    .join("");
  if (!needle) return [];
  const chars: string[] = [];
  const starts: number[] = [];
  const ends: number[] = [];
  let pendingSpace = false;
  let offset = 0;
  for (const char of Array.from(text)) {
    const size = char.length;
    if (/\s/u.test(char)) {
      pendingSpace = chars.length > 0;
      offset += size;
      continue;
    }
    if (pendingSpace) {
      chars.push(" ");
      starts.push(offset);
      ends.push(offset);
      pendingSpace = false;
    }
    const lowered = foldForSearch(char);
    for (let index = 0; index < lowered.length; index += 1) {
      chars.push(lowered[index]);
      starts.push(offset);
      ends.push(offset + size);
    }
    offset += size;
  }
  const haystack = chars.join("");
  const ranges: QuoteRange[] = [];
  let from = 0;
  while (ranges.length < MAX_QUOTE_HIGHLIGHTS && from <= haystack.length - needle.length) {
    const at = haystack.indexOf(needle, from);
    if (at === -1) break;
    ranges.push({ start: starts[at], end: ends[at + needle.length - 1] });
    from = at + needle.length;
  }
  return ranges;
}

/** Exact d'abord, puis repli insensible a la casse et aux espaces. */
function quoteRanges(text: string, quote: string): QuoteRange[] {
  const exact = exactQuoteRanges(text, quote);
  return exact.length > 0 ? exact : normalizedQuoteRanges(text, quote);
}

/** Ranges triees, bornees et non chevauchantes, plafonnees avant rendu. */
function sanitizeQuoteRanges(ranges: QuoteRange[], length: number): QuoteRange[] {
  const sorted = ranges
    .map((range) => ({
      start: Math.max(0, Math.min(range.start, length)),
      end: Math.max(0, Math.min(range.end, length)),
    }))
    .filter((range) => range.end > range.start)
    .sort((left, right) => left.start - right.start || left.end - right.end);
  const kept: QuoteRange[] = [];
  for (const range of sorted) {
    if (kept.length >= MAX_QUOTE_HIGHLIGHTS) break;
    if (range.start >= (kept[kept.length - 1]?.end ?? 0)) kept.push(range);
  }
  return kept;
}

/** Traduction avec chaque occurrence de `quote` enveloppee dans `<mark>`. */
function HighlightedQuote({ text, quote }: { text: string; quote: string | null }) {
  const ranges = quote ? sanitizeQuoteRanges(quoteRanges(text, quote), text.length) : [];
  if (ranges.length === 0) return <>{text}</>;
  const nodes: ReactNode[] = [];
  let cursor = 0;
  ranges.forEach((range, index) => {
    if (range.start > cursor) nodes.push(text.slice(cursor, range.start));
    nodes.push(
      <mark key={`quote-mark-${index}`} className="rounded-sm bg-warn-soft px-0.5 text-ink">
        {text.slice(range.start, range.end)}
      </mark>,
    );
    cursor = range.end;
  });
  if (cursor < text.length) nodes.push(text.slice(cursor));
  return <>{nodes}</>;
}

/** Note compacte sous la traduction : citation surlignee ou forme attendue. */
function FlagEvidenceNote({ reason, text }: { reason: FlagReason | null; text: string }) {
  const { t } = useI18n();
  const quote = reason?.quote?.trim() || null;
  const expected = reason?.expected?.trim() || null;
  const found = quote !== null && quoteRanges(text, quote).length > 0;
  return (
    <div
      aria-live="polite"
      className={quote || expected ? "mt-1.5 text-xs leading-snug text-warn" : undefined}
    >
      {quote || expected ? (
        <p>
          <strong>{t("review.flag_reason.evidence_hint")}</strong>
          {quote && <span className="ui-mono">: "{quote}"</span>}
          {quote && !found && <> - {t("review.flag_reason.evidence_not_found")}</>}
          {expected && (
            <>
              {quote ? " - " : ": "}
              {t("review.flag_reason.expected", { form: expected })}
            </>
          )}
        </p>
      ) : null}
    </div>
  );
}

const REASON_CHIP_TONE: Record<"danger" | "warn" | "neutral", string> = {
  neutral: "bg-surface-3 text-ink-soft",
  warn: "bg-warn-soft text-warn",
  danger: "bg-danger-soft text-danger",
};

/** Puce-raison interactive : survol, focus clavier ou clic active la preuve. */
function ReasonChip({
  reason,
  active,
  onHover,
  onHoverEnd,
  onFocus,
  onBlur,
  onDismiss,
}: {
  reason: FlagReason;
  active: boolean;
  onHover: () => void;
  onHoverEnd: () => void;
  onFocus: () => void;
  onBlur: () => void;
  onDismiss: () => void;
}) {
  const { t } = useI18n();
  return (
    <button
      type="button"
      aria-pressed={active}
      title={reason.detail ?? undefined}
      onClick={(event) => {
        // Un tap doit activer, pas basculer : le focus precede le clic et
        // pourrait deja avoir active la preuve.
        event.currentTarget.focus();
        onFocus();
      }}
      onMouseEnter={onHover}
      onMouseLeave={onHoverEnd}
      onFocus={onFocus}
      onBlur={onBlur}
      onKeyDown={(event) => {
        if (event.key === "Escape") {
          event.preventDefault();
          onDismiss();
        }
      }}
      className={cn(
        "inline-flex max-w-full items-center gap-1 whitespace-normal break-words rounded-pill px-2 py-0.5 text-xs font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent",
        REASON_CHIP_TONE[flagReasonTone(reason.severity)],
        active ? "ring-2 ring-accent" : "hover:ring-2 hover:ring-accent/40",
      )}
    >
      {flagReasonLabel(reason, t)}
    </button>
  );
}

/** Raison du flag : puces compactes + details depliables (segment, confiance, compte). */
export function FlagReasons({
  reasons,
  level,
  activeIndex = null,
  onHoverChange,
  onFocusChange,
  onDismiss,
}: {
  reasons: FlagReason[];
  level?: "blocking" | "warning" | null;
  activeIndex?: number | null;
  onHoverChange?: (index: number | null) => void;
  onFocusChange?: (index: number | null) => void;
  onDismiss?: () => void;
}) {
  const { t } = useI18n();
  if (reasons.length === 0) {
    return <span className="text-ink-mute">-</span>;
  }
  return (
    <div className="mb-2 rounded-control border border-warn/30 bg-warn-soft/40 px-2.5 py-1.5">
      <p className="flex flex-wrap items-center gap-1.5 text-xs font-semibold text-warn">
        {t("review.flag_reason.title")}{" "}
        <span className="font-normal text-ink-soft">
          {t("review.flag_reason.count", { count: reasons.length })}
        </span>
        {level && (
          <Chip tone={level === "blocking" ? "danger" : "warn"}>
            {t(`review.flag_reason.level.${level}`)}
          </Chip>
        )}
      </p>
      <div className="mt-1 flex flex-wrap gap-1">
        {reasons.map((reason, index) => (
          <ReasonChip
            key={`${reason.code}:${index}`}
            reason={reason}
            active={activeIndex === index}
            onHover={() => onHoverChange?.(index)}
            onHoverEnd={() => onHoverChange?.(null)}
            onFocus={() => onFocusChange?.(index)}
            onBlur={() => onFocusChange?.(null)}
            onDismiss={() => onDismiss?.()}
          />
        ))}
      </div>
      <details className="mt-1">
        <summary className="cursor-pointer text-[11px] text-ink-mute">
          {t("review.flag_reason.details")}
        </summary>
        <ul className="mt-1 space-y-0.5 break-words text-[11px] text-ink-soft">
          {reasons.map((reason, index) => (
            <li
              key={`${reason.code}:detail:${index}`}
              className="flex flex-wrap items-center gap-1.5"
            >
              <span className="font-medium text-ink">{flagReasonLabel(reason, t)}</span>
              {reason.segment_id && (
                <span className="ui-mono break-all">
                  {t("review.flag_reason.detail.segment", { id: reason.segment_id })}
                </span>
              )}
              {reason.expected && (
                <span className="text-warn">
                  {t("review.flag_reason.expected", { form: reason.expected })}
                </span>
              )}
              {reason.quote && (
                <span className="ui-mono break-all">
                  {t("review.flag_reason.detail.quote", { quote: reason.quote })}
                </span>
              )}
              {reason.confidence !== null && (
                <span>
                  {t("review.flag_reason.detail.confidence", {
                    value: reason.confidence.toFixed(2),
                  })}
                </span>
              )}
              {reason.count !== null && (
                <span>{t("review.flag_reason.detail.count", { count: reason.count })}</span>
              )}
            </li>
          ))}
        </ul>
      </details>
    </div>
  );
}

/** Évaluation du juge sur une proposition manuelle (brouillon en attente).
 *
 * Charge utile enrichie côté relecture : issues agrégées du juge + confiance
 * (`qa_results.checks`), contrôles déterministes. Le verdict est consultatif —
 * c'est l'humain qui accepte ou signale ensuite. `originalQa` porte la QA de la
 * traduction remplacée : les deux scores ne sont comparables qu'à **même
 * version de protocole** (`score_version`, migration 0021) — sinon pas de delta.
 */
function ProposalEvaluation({
  qa,
  originalQa,
}: {
  qa: QaResultInfo[];
  originalQa: QaResultInfo[];
}) {
  const { t } = useI18n();
  const judge = qa.find((q) => q.kind === "judge");
  const deterministic = qa.find((q) => q.kind === "deterministic");
  const originalJudge = originalQa.find((q) => q.kind === "judge");
  // Jamais de delta entre deux protocoles de notation (invariant 6) : les
  // scores d'une autre version ne sont ni soustraits ni comparés.
  const sameScale = judge?.score_version === originalJudge?.score_version;
  const delta =
    sameScale && judge?.score != null && originalJudge?.score != null
      ? judge.score - originalJudge.score
      : null;
  const deltaText = delta === null ? "" : `${delta >= 0 ? "+" : ""}${delta.toFixed(2)}`;
  const judgeChecks = (judge?.checks ?? {}) as {
    issues?: Array<{ category: string; severity: string; description: string }>;
    confidence?: number;
    notes?: string | null;
    unavailable?: string;
  };
  // Juge indisponible : marque explicite, jamais présentée comme un verdict
  // propre (score absent, aucune issue) ni comme une absence d'issue.
  const judgeUnavailable =
    typeof judgeChecks.unavailable === "string" ? judgeChecks.unavailable : null;
  const checks = (deterministic?.checks ?? []) as Array<{
    name: string;
    passed: boolean;
    details?: string | null;
  }>;
  const failed = checks.filter((c) => !c.passed);
  if (qa.length === 0) {
    return (
      <div className="mt-2.5 rounded-control border border-warn/30 bg-warn-soft/50 px-3 py-2 text-xs leading-relaxed">
        <p className="flex items-center gap-1 font-semibold text-warn">
          {t("review.draft.title")}
          <HelpTip topic="review.qa" />
        </p>
        <p className="mt-0.5 text-ink-soft">{t("review.draft.evaluating")}</p>
        {originalJudge?.score != null && (
          <p className="mt-1 text-ink">
            {t("review.draft.compare.title")} — {t("review.draft.compare.original")} :{" "}
            <strong>{originalJudge.score.toFixed(2)}</strong>
            {originalJudge.verdict && <> · {t(verdictLabelKey(originalJudge.verdict))}</>}
          </p>
        )}
      </div>
    );
  }
  return (
    <div className="mt-2.5 rounded-control border border-warn/30 bg-warn-soft/50 px-3 py-2 text-xs leading-relaxed">
      <p className="flex items-center gap-1 font-semibold text-warn">
        {t("review.draft.title")}
        <HelpTip topic="review.qa" />
      </p>
      <p className="mt-0.5 text-ink-soft">{t("review.draft.pending")}</p>
      {judge && (
        <p className="mt-1.5 text-ink">
          {judgeUnavailable ? (
            <strong className="text-warn">
              {t("review.draft.judge_unavailable", { reason: judgeUnavailable })}
            </strong>
          ) : (
            <>
              {t("review.draft.verdict")} :{" "}
              <strong>{t(verdictLabelKey(judge.verdict))}</strong>
              {judge.score !== null && (
                <> · {t("review.qa.score", { score: judge.score.toFixed(2) })}</>
              )}
              {typeof judgeChecks.confidence === "number" && (
                <> · {t("review.draft.confidence", { value: judgeChecks.confidence.toFixed(2) })}</>
              )}
              {judge.judge_model && (
                <span className="ui-mono text-ink-mute"> · {judge.judge_model}</span>
              )}
            </>
          )}
        </p>
      )}
      {originalJudge?.score != null && (
        <p className="mt-1.5 text-ink">
          <span className="font-medium text-ink-soft">{t("review.draft.compare.title")}</span>{" "}
          {t("review.draft.compare.original")} : <strong>{originalJudge.score.toFixed(2)}</strong>
          {originalJudge.verdict && <> · {t(verdictLabelKey(originalJudge.verdict))}</>}
          {judge?.score != null && delta !== null && (
            <>
              {" → "}
              {t("review.draft.compare.proposal")} : <strong>{judge.score.toFixed(2)}</strong>
              {judge.verdict && <> · {t(verdictLabelKey(judge.verdict))}</>}{" "}
              <span className={delta >= 0 ? "text-ok" : "text-danger"}>
                {t("review.draft.compare.delta", { delta: deltaText })}
              </span>
            </>
          )}
        </p>
      )}
      {!judgeUnavailable && (
        <div className="mt-1">
          <span className="font-medium text-ink-soft">{t("review.draft.issues")}</span>
          {(judgeChecks.issues ?? []).length === 0 ? (
            <span className="text-ink-mute"> {t("review.draft.no_issues")}</span>
          ) : (
            <ul className="mt-0.5 space-y-0.5">
              {(judgeChecks.issues ?? []).map((issue, i) => (
                <li key={i} className="text-ink-soft">
                  {issue.category} · {issue.severity} — {issue.description}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
      {deterministic && (
        <div className="mt-1 flex flex-wrap items-center gap-1.5">
          <p className="text-ink-mute">
            {t("review.draft.checks")} :{" "}
            {checks.length === 0
              ? "—"
              : failed.length === 0
                ? t("review.draft.checks_ok")
                : failed.map((c) => `${c.name}${c.details ? ` (${c.details})` : ""}`).join(" · ")}
          </p>
          <RatioCalibrationChip checks={deterministic.checks} />
        </div>
      )}
    </div>
  );
}

export function SegmentRow({
  workId,
  chapterIndex,
  segment,
  models,
  canEdit,
}: {
  workId: string;
  chapterIndex: number;
  segment: SegmentInfo;
  models: LlmCatalogModel[];
  canEdit: boolean;
}) {
  const queryClient = useQueryClient();
  const { t, label } = useI18n();
  const [editing, setEditing] = useState(false);
  const [texte, setTexte] = useState(segment.translation?.texte ?? "");
  // Verrou optimiste (BF-12) : identifiant de la ligne **affichée** quand
  // l'édition s'ouvre — le serveur refuse (409) toute écriture qui ne
  // remplacerait pas cette ligne, jamais d'écrasement silencieux.
  const [baseId, setBaseId] = useState<number | null>(segment.translation?.id ?? null);
  const [reason, setReason] = useState("");
  const [error, setError] = useState<string | null>(null);
  // Proposition IA non persistee : le modele choisi ne sert qu'a remplir
  // l'editeur ; l'utilisateur clique ensuite sur Propose pour soumettre au juge.
  const [proposalModel, setProposalModel] = useState<number | null>(null);
  const [proposalNote, setProposalNote] = useState<string | null>(null);
  // Preuve active (surlignage/forme attendue) : survol et focus sont suivis
  // separement. Quitter une puce survolee rend donc la main a la puce qui a
  // encore le focus, au lieu d'effacer toute preuve.
  const [hoveredReasonIndex, setHoveredReasonIndex] = useState<number | null>(null);
  const [focusedReasonIndex, setFocusedReasonIndex] = useState<number | null>(null);

  // Synchronisation (BF-12) : après une re-traduction ou une édition
  // concurrente, l'éditeur fermé montre la ligne courante — jamais l'ancien
  // texte figé à l'initialisation du composant.
  useEffect(() => {
    if (!editing) {
      setTexte(segment.translation?.texte ?? "");
      setBaseId(segment.translation?.id ?? null);
    }
  }, [editing, segment.translation?.id, segment.translation?.texte]);

  // Defaut du selecteur : modele de la traduction courante s'il est encore
  // actif (present au catalogue), sinon le premier modele actif. Un modele
  // retire de l'instance ne peut jamais etre propose.
  function defaultProposalModel(): number | null {
    const spec = segment.translation?.model;
    if (spec) {
      const match = models.find(
        (m) =>
          spec === `${m.backend_id}:${m.model_name}` ||
          spec.startsWith(`${m.backend_id}:${m.model_name}|`) ||
          spec === m.model_name ||
          spec.startsWith(`${m.model_name}|`),
      );
      if (match) return match.id;
    }
    return models[0]?.id ?? null;
  }

  useEffect(() => {
    if (!editing) {
      setProposalNote(null);
      return;
    }
    setProposalModel((current) =>
      current !== null && models.some((m) => m.id === current)
        ? current
        : defaultProposalModel(),
    );
  }, [editing, models, segment.translation?.model]);

  function startEditing() {
    setTexte(segment.translation?.texte ?? "");
    setBaseId(segment.translation?.id ?? null);
    setProposalNote(null);
    setEditing(true);
  }

  const invalidate = () => {
    void queryClient.invalidateQueries({
      queryKey: ["segments", workId, chapterIndex],
    });
    // La sonde de propositions pilote l'attente du verdict : la relancer aussi.
    void queryClient.invalidateQueries({
      queryKey: ["proposals", workId, chapterIndex],
    });
  };

  // Relecture en deux temps (option A) : la proposition manuelle est soumise au
  // juge (déterministe + MQM) et reste un brouillon **tant qu'elle n'est pas
  // acceptée** — l'utilisateur évalue sa qualité avant toute décision.
  const propose = useMutation({
    mutationFn: () =>
      api<SegmentInfo>(`/segments/${segment.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          texte,
          reason: reason || null,
          evaluate: true,
          expected_translation_id: baseId,
        }),
      }),
    onSuccess: () => {
      setEditing(false);
      setError(null);
      invalidate();
    },
    onError: (err) => setError(err instanceof Error ? err.message : t("review.error")),
  });

  // Proposition IA : alternative non enregistree. Aucun PATCH/POST de la
  // proposition ici — elle remplit seulement l'editeur, puis Propose decidera.
  const aiProposal = useMutation({
    mutationFn: (model: number) =>
      api<AiProposal>(`/segments/${segment.id}/ai-proposal`, {
        method: "POST",
        body: JSON.stringify({ model }),
      }),
    onSuccess: (proposal) => {
      setTexte(proposal.text);
      setError(null);
      setProposalNote(
        t("review.proposal.note", {
          model: proposal.model_label,
          cost: proposal.cost_usd.toFixed(4),
          latency: proposal.latency_ms,
        }) +
          (proposal.reasoning_fallback && proposal.reasoning_note
            ? ` · ${proposal.reasoning_note}`
            : ""),
      );
    },
    onError: (err) => {
      setProposalNote(null);
      setError(err instanceof Error ? err.message : t("review.error"));
    },
  });

  const mark = useMutation({
    mutationFn: (status: "accepted" | "flagged" | "rejected") =>
      api<SegmentInfo>(`/segments/${segment.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          status,
          expected_translation_id: segment.translation?.id ?? null,
        }),
      }),
    onSuccess: () => {
      setError(null);
      invalidate();
    },
    onError: (err) => setError(err instanceof Error ? err.message : t("review.error")),
  });

  const retranslate = useMutation({
    mutationFn: () =>
      api<SegmentInfo>(`/segments/${segment.id}/retranslate`, { method: "POST" }),
    onSuccess: () => {
      setError(null);
      invalidate();
    },
    onError: (err) => setError(err instanceof Error ? err.message : t("review.error")),
  });

  // Contexte d'utilisation : expressions du passage + occurrences dans l'œuvre.
  const [contextOpen, setContextOpen] = useState(false);
  const [lookup, setLookup] = useState<ExpressionLookup | null>(null);
  const [search, setSearch] = useState("");

  const expressions = useQuery({
    queryKey: ["expressions", segment.id],
    queryFn: () => api<ExpressionInfo[]>(`/works/${workId}/segments/${segment.id}/expressions`),
    enabled: contextOpen,
  });

  // Contexte d'utilisation paginé : `limit`/`offset` demandés, `total` annoncé
  // par le serveur (« load more » par offset).
  const usages = useInfiniteQuery({
    queryKey: ["expression-usages", workId, lookup?.kind ?? "", lookup?.label ?? ""],
    queryFn: ({ pageParam }) => {
      const params = new URLSearchParams({ limit: "50", offset: String(pageParam) });
      if (lookup?.kind === "entity") {
        params.set("entity_id", lookup.id);
      } else if (lookup?.kind === "text") {
        params.set("q", lookup.q);
      }
      return api<ExpressionUsages>(`/works/${workId}/expression-usages?${params.toString()}`);
    },
    initialPageParam: 0,
    getNextPageParam: (last) =>
      last.offset + last.items.length < last.total ? last.offset + last.limit : undefined,
    enabled: contextOpen && lookup !== null,
  });
  const usageItems = usages.data?.pages.flatMap((page) => page.items) ?? [];
  const usageTotal = usages.data?.pages[0]?.total ?? 0;
  const usageExpression = usages.data?.pages[0]?.expression ?? lookup?.label ?? "";
  const usageTarget = usages.data?.pages[0]?.entity?.target_form ?? null;

  const tr = segment.translation;
  const flagged = tr?.status === "flagged";
  const pending = tr?.status === "draft";
  // Raison ciblee par l'autre segment : ignoree, meme si le serveur l'a laissee.
  const flagReasons = (segment.flag_reasons ?? []).filter(
    (candidate) => !candidate.segment_id || candidate.segment_id === segment.id,
  );
  const activeReasonIndex = hoveredReasonIndex ?? focusedReasonIndex;
  const activeReason =
    activeReasonIndex === null ? null : (flagReasons[activeReasonIndex] ?? null);
  const activeQuote = activeReason?.quote?.trim() || null;
  // QA de fenêtre : une paire de résultats par fenêtre, ancrée sur la première
  // ligne publiée et partagée par tous ses segments. Les brouillons et les
  // retouches humaines gardent, eux, une QA propre au segment.
  const human = (tr?.model ?? "").split("|", 1)[0] === "human";
  const windowQa = tr !== null && !pending && !human;
  const hasQa = flagged || segment.qa.length > 0;

  return (
    <>
      <TR className={flagged ? "bg-warn-soft/40 hover:bg-warn-soft/60" : undefined}>
      <TD className="ui-mono text-xs text-ink-mute">{segment.index + 1}</TD>
      <TD className="max-w-md">
        <p className="leading-relaxed">{segment.source_text}</p>
        {segment.source_text && (
          <div className="mt-1 text-xs text-ink-mute">
            {t("review.char_count", { count: segment.char_count })}
          </div>
        )}
      </TD>
      <TD className="max-w-md">
        {editing ? (
          <div className="space-y-2">
            <TextArea
              rows={3}
              aria-label="Translated paragraph"
              value={texte}
              onChange={(e) => setTexte(e.target.value)}
              className="font-sans text-sm"
            />
            <TextInput
              aria-label={t("review.edit.reason_placeholder")}
              placeholder={t("review.edit.reason_placeholder")}
              value={reason}
              onChange={(e) => setReason(e.target.value)}
            />
            <p className="text-xs text-ink-mute">{t("review.edit.version_note")}</p>
            <div className="flex flex-wrap items-center gap-2">
              <Select
                className="w-60"
                value={proposalModel ?? ""}
                onChange={(e) =>
                  setProposalModel(e.target.value ? Number(e.target.value) : null)
                }
                aria-label={t("review.proposal.model_label")}
                disabled={models.length === 0 || aiProposal.isPending}
              >
                {models.length === 0 ? (
                  <option value="">{t("review.proposal.no_model")}</option>
                ) : (
                  models.map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.model_name}
                    </option>
                  ))
                )}
              </Select>
              <Button
                size="sm"
                variant="secondary"
                busy={aiProposal.isPending}
                disabled={proposalModel === null || models.length === 0}
                onClick={() => {
                  if (proposalModel !== null) aiProposal.mutate(proposalModel);
                }}
              >
                {t("review.proposal.button")}
                <HelpTip topic="review.edit" />
              </Button>
            </div>
            {proposalNote && <p className="text-xs text-ink-mute">{proposalNote}</p>}
            <Toolbar>
              <Button
                size="sm"
                variant="primary"
                busy={propose.isPending}
                onClick={() => propose.mutate()}
              >
                {t("review.edit.propose_button")}
                <HelpTip topic="review.edit" />
              </Button>
              <Button size="sm" onClick={() => setEditing(false)}>
                {t("review.edit.cancel_button")}
              </Button>
            </Toolbar>
          </div>
        ) : (
          <div>
            <p className="leading-relaxed">
              {tr ? (
                <HighlightedQuote text={tr.texte} quote={activeQuote} />
              ) : (
                <span className="text-ink-mute">{t("review.translation.not_translated")}</span>
              )}
            </p>
            {tr && (
              <div className="mt-1.5 flex flex-wrap items-center gap-1.5 text-xs text-ink-mute">
                <Chip>{t("review.translation.version", { version: tr.attempt })}</Chip>
                <Chip>{tr.model ?? "—"}</Chip>
                <Chip tone={tr.status === "flagged" || tr.status === "draft" ? "warn" : "ok"}>
                  {tr.status === "flagged"
                    ? t("review.status.flagged")
                    : tr.status === "draft"
                      ? t("review.status.draft")
                      : tr.status === "accepted"
                        ? t("review.status.accepted")
                        : tr.status}
                </Chip>
                {tr.prompt_outdated && (
                  <Chip tone="warn">{t("review.status.prompt_outdated")}</Chip>
                )}
              </div>
            )}
            {tr && <FlagEvidenceNote reason={activeReason} text={tr.texte} />}
            {pending && <ProposalEvaluation qa={segment.qa} originalQa={segment.original_qa ?? []} />}
          </div>
        )}
      </TD>
      <TD className="border-l border-line text-xs">
        {hasQa ? (
          <>
            {/* Séparateur textuel explicite : sans lui, copier la ligne ou en
                extraire le textContent colle la traduction aux libellés QA.
                Le libellé porte aussi la portée (fenêtre vs segment). */}
            <div className="mb-1.5">
              <p className="text-[11px] font-semibold uppercase tracking-wide text-ink-mute">
                <span aria-hidden="true">{" | "}</span>
                {windowQa ? t("review.qa.window_label") : t("review.qa.segment_label")}
              </p>
              <p className="text-[11px] leading-snug text-ink-mute">
                {windowQa ? t("review.qa.window_note") : t("review.qa.segment_note")}
              </p>
            </div>
            {flagged && (
              <FlagReasons
                reasons={flagReasons}
                level={segment.flag_severity ?? null}
                activeIndex={activeReasonIndex}
                onHoverChange={setHoveredReasonIndex}
                onFocusChange={setFocusedReasonIndex}
                onDismiss={() => {
                  setHoveredReasonIndex(null);
                  setFocusedReasonIndex(null);
                }}
              />
            )}
            {segment.qa.map((q, i) => {
              const unavailable =
                q.kind === "judge" &&
                typeof (q.checks as { unavailable?: unknown } | null)?.unavailable === "string"
                  ? (q.checks as { unavailable: string }).unavailable
                  : null;
              return (
                <div key={i} className="text-ink-soft">
                  {q.kind}
                  {unavailable
                    ? ` · ${t("review.draft.judge_unavailable", { reason: unavailable })}`
                    : (
                        <>
                          {q.score !== null &&
                            ` · ${t("review.qa.score", { score: q.score.toFixed(2) })}`}
                          {q.verdict && ` · ${q.verdict}`}
                          {q.judge_model && ` · ${q.judge_model}`}
                        </>
                      )}
                </div>
              );
            })}
          </>
        ) : (
          <span className="text-ink-mute">—</span>
        )}
      </TD>
      <TD>
        {error && (
          <div className="mb-1.5">
            <ErrorNote>{error}</ErrorNote>
          </div>
        )}
        {canEdit && !editing && (
          <Toolbar>
            <Button size="sm" onClick={startEditing}>
              {label("btn.edit")}
              <HelpTip topic="review.edit" />
            </Button>
            {!pending && (
              <Button size="sm" busy={retranslate.isPending} onClick={() => retranslate.mutate()}>
                {label("btn.retranslate")}
                <HelpTip topic="review.retranslate" />
              </Button>
            )}
            <Button
              size="sm"
              busy={mark.isPending}
              disabled={pending && segment.qa.length === 0}
              onClick={() => mark.mutate("accepted")}
            >
              {label("btn.accept")}
              <HelpTip topic="review.accept" />
            </Button>
            <Button
              size="sm"
              busy={mark.isPending}
              disabled={pending && segment.qa.length === 0}
              onClick={() => mark.mutate("flagged")}
            >
              {label("btn.flag")}
              <HelpTip topic="review.flag" />
            </Button>
            {pending && (
              <Button
                size="sm"
                variant="quiet"
                busy={mark.isPending}
                onClick={() => mark.mutate("rejected")}
              >
                {t("review.draft.reject_button")}
              </Button>
            )}
          </Toolbar>
        )}
        <Toolbar className={canEdit && !editing ? "mt-1.5" : undefined}>
          <Button
            size="sm"
            variant={contextOpen ? "secondary" : "ghost"}
            onClick={() => setContextOpen(!contextOpen)}
          >
            {t("review.context.button")}
            <HelpTip topic="review" />
          </Button>
        </Toolbar>
      </TD>
      </TR>
      {contextOpen && (
        <tr className="border-b border-line">
          <td colSpan={5} className="bg-surface-2 px-3 py-3">
            <div className="space-y-3.5">
              <div>
                <div className="mb-1.5 flex items-center gap-1 text-xs font-semibold text-ink-soft">
                  {t("review.context.expressions")}
                  <HelpTip topic="review" />
                </div>
                {expressions.isLoading && (
                  <p className="text-xs text-ink-mute">{t("review.context.loading")}</p>
                )}
                {expressions.data && expressions.data.length === 0 && (
                  <p className="text-xs text-ink-mute">{t("review.context.expressions_empty")}</p>
                )}
                <div className="flex flex-wrap gap-1.5">
                  {(expressions.data ?? []).map((expr) => {
                    const active = lookup?.kind === "entity" && lookup.id === expr.entity_id;
                    return (
                      <button
                        key={`${expr.entity_id}:${expr.form}`}
                        type="button"
                        disabled={!expr.entity_id}
                        onClick={() =>
                          expr.entity_id &&
                          setLookup({ kind: "entity", id: expr.entity_id, label: expr.form })
                        }
                        title={`${expr.canonical_form ?? ""} ${expr.auteur ?? ""} v${expr.decision_version ?? 0}`}
                        className={cn(
                          "rounded-pill border px-2.5 py-1 text-xs",
                          active
                            ? "border-accent bg-accent-soft text-accent-ink"
                            : "border-line-strong bg-surface text-ink hover:bg-surface-3",
                        )}
                      >
                        <span className="font-medium">{expr.form}</span>
                        {expr.target_form && (
                          <span className="text-ink-mute"> → {expr.target_form}</span>
                        )}
                        {expr.occurrences > 1 && (
                          <span className="text-ink-mute"> ×{expr.occurrences}</span>
                        )}
                      </button>
                    );
                  })}
                </div>
              </div>

              <form
                className="flex flex-wrap items-center gap-2"
                onSubmit={(e) => {
                  e.preventDefault();
                  const q = search.trim();
                  if (q) {
                    setLookup({ kind: "text", q, label: q });
                  }
                }}
              >
                <TextInput
                  className="w-64"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder={t("review.context.search_hint")}
                  aria-label={t("review.context.search_label")}
                />
                <Button size="sm" type="submit">
                  {t("review.context.search_button")}
                </Button>
              </form>

              {lookup && (
                <div>
                  <div className="mb-1.5 text-xs font-semibold text-ink-soft">
                    {t("review.context.usages", { count: usageTotal })} ·{" "}
                    <span className="ui-mono">{usageExpression}</span>
                    {usageTarget && <span className="text-ink-mute"> → {usageTarget}</span>}
                  </div>
                  {usages.isLoading && (
                    <p className="text-xs text-ink-mute">{t("review.context.loading")}</p>
                  )}
                  {usages.isError && (
                    <p className="text-xs text-danger">{t("review.context.error")}</p>
                  )}
                  {usageItems.length === 0 && !usages.isLoading && (
                    <p className="text-xs text-ink-mute">{t("review.context.empty")}</p>
                  )}
                  <ul className="space-y-1.5">
                    {usageItems.map((usage) => (
                      <li
                        key={usage.segment_id}
                        className={cn(
                          "rounded-control border px-3 py-2",
                          usage.segment_id === segment.id
                            ? "border-accent/40 bg-accent-soft/50"
                            : "border-line bg-surface",
                        )}
                      >
                        <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-ink-mute">
                          <span className="ui-mono">
                            {t("review.context.usage_ref", {
                              chapter: usage.chapter_index,
                              index: usage.segment_index + 1,
                            })}
                          </span>
                          {usage.segment_id === segment.id && (
                            <Chip tone="accent">{t("review.context.here")}</Chip>
                          )}
                          {usage.translation_status && (
                            <Chip tone={usage.flagged ? "warn" : "ok"}>
                              {usage.flagged
                                ? t("review.status.flagged")
                                : t("review.status.accepted")}
                            </Chip>
                          )}
                        </div>
                        <p className="mt-1 text-xs leading-relaxed text-ink">{usage.source_text}</p>
                        <p className="mt-0.5 text-xs leading-relaxed text-ink-soft">
                          {usage.translation_text ?? t("review.translation.not_translated")}
                        </p>
                      </li>
                    ))}
                  </ul>
                  {usages.hasNextPage && (
                    <div className="mt-2">
                      <Button
                        size="sm"
                        variant="quiet"
                        busy={usages.isFetchingNextPage}
                        onClick={() => usages.fetchNextPage()}
                      >
                        {t("review.context.more")}
                      </Button>
                    </div>
                  )}
                </div>
              )}
            </div>
          </td>
        </tr>
      )}
    </>
  );
}

/** Note d'auteur (E-5) : paratexte retiré à l'ingestion, texte éditable. */
function AuthorNoteRow({
  note,
  canEdit,
  busy,
  onSave,
  onDelete,
}: {
  note: AuthorNoteInfo;
  canEdit: boolean;
  busy: boolean;
  onSave: (text: string) => void;
  onDelete: () => void;
}) {
  const { t } = useI18n();
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(note.text);
  const cause =
    note.cause === "rule"
      ? t("review.notes.cause.rule")
      : note.cause === "repeated-header"
        ? t("review.notes.cause.repeated-header")
        : note.cause;
  return (
    <li className="rounded-control border border-line bg-surface-2 px-3.5 py-2.5">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-xs font-medium text-ink-soft">{cause}</span>
        {canEdit && !editing && (
          <span className="ms-auto flex items-center gap-2">
            <Button
              variant="quiet"
              size="sm"
              busy={busy}
              onClick={() => {
                setDraft(note.text);
                setEditing(true);
              }}
            >
              {t("review.notes.btn.edit")}
            </Button>
            <Button variant="quiet" size="sm" busy={busy} onClick={onDelete}>
              {t("review.notes.btn.delete")}
            </Button>
          </span>
        )}
      </div>
      {editing ? (
        <div className="mt-2">
          <TextArea
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            rows={3}
            aria-label={t("review.notes.title")}
          />
          <div className="mt-2 flex items-center gap-2">
            <Button
              variant="primary"
              size="sm"
              busy={busy}
              onClick={() => {
                onSave(draft);
                setEditing(false);
              }}
            >
              {t("review.notes.btn.save")}
            </Button>
            <Button variant="secondary" size="sm" onClick={() => setEditing(false)}>
              {t("review.notes.btn.cancel")}
            </Button>
          </div>
        </div>
      ) : (
        <p className="mt-1 whitespace-pre-wrap text-sm text-ink">{note.text}</p>
      )}
    </li>
  );
}

/** Notes d'auteur du chapitre (E-5) : affichage + édition, au-dessus de la vue bilingue. */
function AuthorNotes({
  workId,
  chapterIndex,
  canEdit,
}: {
  workId: string;
  chapterIndex: number;
  canEdit: boolean;
}) {
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const { t } = useI18n();
  const [error, setError] = useState<string | null>(null);
  const notes = useQuery({
    queryKey: ["author-notes", workId, chapterIndex],
    queryFn: () =>
      api<AuthorNoteInfo[]>(`/works/${workId}/chapters/${chapterIndex}/author-notes`),
  });
  const invalidate = () =>
    void queryClient.invalidateQueries({ queryKey: ["author-notes", workId, chapterIndex] });
  const saveNote = useMutation({
    mutationFn: (input: { id: number; text: string }) =>
      api<AuthorNoteInfo>(`/author-notes/${input.id}`, {
        method: "PATCH",
        body: JSON.stringify({ text: input.text }),
      }),
    onSuccess: invalidate,
    onError: (err) => setError(err instanceof Error ? err.message : t("review.error")),
  });
  const deleteNote = useMutation({
    mutationFn: (id: number) => api<{ ok: boolean }>(`/author-notes/${id}`, { method: "DELETE" }),
    onSuccess: invalidate,
    onError: (err) => setError(err instanceof Error ? err.message : t("review.error")),
  });
  const items = notes.data ?? [];
  if (items.length === 0) {
    return null;
  }
  return (
    <Panel
      className="mb-5"
      title={t("review.notes.title")}
      description={t("review.notes.intro")}
    >
      {error && <p className="mb-3 text-xs text-danger">{error}</p>}
      <ul className="space-y-3">
        {items.map((note) => (
          <AuthorNoteRow
            key={note.id}
            note={note}
            canEdit={canEdit}
            busy={saveNote.isPending || deleteNote.isPending}
            onSave={(text) => saveNote.mutate({ id: note.id, text })}
            onDelete={() => {
              void (async () => {
                const ok = await confirm({
                  title: t("review.notes.confirm.delete_title"),
                  message: t("review.notes.confirm.delete_message"),
                  confirmLabel: t("review.notes.confirm.delete_button"),
                  danger: true,
                });
                if (ok) deleteNote.mutate(note.id);
              })();
            }}
          />
        ))}
      </ul>
    </Panel>
  );
}

export function ReviewPage() {
  const { workId = "" } = useParams();
  const queryClient = useQueryClient();
  const { hasRole } = useAuth();
  const canEdit = hasRole("editor");
  const { t, label } = useI18n();
  // Sélection explicite de l'utilisateur, sinon le premier chapitre à relire
  // (flaggué), sinon le chapitre 1.
  const [chapterIndex, setChapterIndex] = useState<number | null>(null);
  // Filtre "signales seulement" : etat local conserve quand on change de
  // chapitre, pour comparer les chapitres sans re-cocher a chaque fois.
  const [flaggedOnly, setFlaggedOnly] = useState(false);

  const chapters = useQuery({
    queryKey: ["chapters", workId],
    queryFn: () => api<ChapterInfo[]>(`/works/${workId}/chapters`),
  });
  const activeChapter =
    chapterIndex ?? chapters.data?.find((c) => c.status === "flagged")?.index ?? 1;
  const segments = useQuery({
    queryKey: ["segments", workId, activeChapter],
    queryFn: () => api<SegmentInfo[]>(`/works/${workId}/chapters/${activeChapter}/segments`),
  });
  // Proposition en cours d'évaluation hors requête : sonde légère (jamais la
  // vue bilingue entière) jusqu'au verdict du juge.
  const proposals = useQuery({
    queryKey: ["proposals", workId, activeChapter],
    queryFn: () =>
      api<ProposalStatus[]>(`/works/${workId}/chapters/${activeChapter}/proposals`),
    refetchInterval: (query) =>
      query.state.data?.some((p) => !p.evaluated) ? 2500 : false,
  });
  // Catalogue des modeles actifs de l'instance (reutilise l'API admin, aucune
  // seconde liste) : alimente le selecteur compact des propositions IA.
  const catalog = useQuery({
    queryKey: ["llm-catalog"],
    queryFn: () => api<LlmCatalog>("/llm/catalog"),
  });
  const models = catalog.data?.models ?? [];
  // Dès qu'un verdict tombe sur une proposition suivie, la vue bilingue se
  // recharge — une seule fois par verdict.
  const evaluatedRef = useRef<Map<string, boolean>>(new Map());
  useEffect(() => {
    const prev = evaluatedRef.current;
    const landed =
      prev.size > 0 &&
      (proposals.data ?? []).some((p) => prev.get(p.segment_id) === false && p.evaluated);
    evaluatedRef.current = new Map(
      (proposals.data ?? []).map((p) => [p.segment_id, p.evaluated]),
    );
    if (landed) {
      void queryClient.invalidateQueries({ queryKey: ["segments", workId, activeChapter] });
    }
  }, [proposals.data, queryClient, workId, activeChapter]);

  const allSegments = segments.data ?? [];
  const segmentsLoaded = segments.data !== undefined;
  const flaggedCount = allSegments.filter((s) => s.translation?.status === "flagged").length;
  const visibleSegments = flaggedOnly
    ? allSegments.filter((s) => s.translation?.status === "flagged")
    : allSegments;

  return (
    <WorkLayout>
      <HelpNote topic="review" className="mb-5">
        <p>{t("review.intro")}</p>
      </HelpNote>

      <AuthorNotes workId={workId} chapterIndex={activeChapter} canEdit={canEdit} />

      <Panel
        title={t("review.title")}
        actions={
          <>
            <label className="flex items-center gap-2 text-sm text-ink-soft">
              <span className="flex items-center gap-1">
                {t("review.chapter_label")}
                <HelpTip topic="term.chapter" />
              </span>
              <Select
                className="w-64"
                value={activeChapter}
                onChange={(e) => setChapterIndex(Number(e.target.value))}
              >
                {chapters.data?.map((c) => (
                  <option key={c.index} value={c.index}>
                    {t("review.chapter_option", {
                      index: c.index,
                      status: c.status,
                      paragraphs: c.segment_count,
                    })}
                  </option>
                ))}
              </Select>
            </label>
            <div className="flex flex-wrap items-center gap-2">
              <Checkbox
                label={t("review.filter.flagged_only")}
                checked={flaggedOnly}
                onChange={(e) => setFlaggedOnly(e.target.checked)}
              />
              {flaggedOnly && segmentsLoaded && (
                <span aria-live="polite">
                  <Chip tone="warn">{t("review.filter.flagged_count", { count: flaggedCount })}</Chip>
                </span>
              )}
            </div>
          </>
        }
      >
        <Table>
          <thead>
            <tr>
              <TH>#</TH>
              <TH>
                <span className="flex items-center gap-1">
                  {label("col.source")}
                  <HelpTip topic="review.source" />
                </span>
              </TH>
              <TH>
                <span className="flex items-center gap-1">
                  {label("col.translation")}
                  <HelpTip topic="review.translation" />
                </span>
              </TH>
              <TH className="border-l border-line">
                <span className="flex items-center gap-1">
                  <Term topic="term.qa">{label("col.qa")}</Term>
                  <HelpTip topic="review.qa" />
                </span>
              </TH>
              <TH>
                <span className="flex items-center gap-1">
                  {label("col.action")}
                  <HelpTip topic="review" />
                </span>
              </TH>
            </tr>
          </thead>
          <tbody>
            {visibleSegments.map((s) => (
              <SegmentRow
                key={s.id}
                workId={workId}
                chapterIndex={activeChapter}
                segment={s}
                models={models}
                canEdit={canEdit}
              />
            ))}
            {segmentsLoaded && allSegments.length === 0 && (
              <TEmpty colSpan={5}>{t("review.empty")}</TEmpty>
            )}
            {flaggedOnly && segmentsLoaded && allSegments.length > 0 && flaggedCount === 0 && (
              <TEmpty colSpan={5}>
                <span className="flex flex-col items-center gap-2">
                  <span>{t("review.filter.empty")}</span>
                  <Button size="sm" variant="ghost" onClick={() => setFlaggedOnly(false)}>
                    {t("review.filter.clear")}
                  </Button>
                </span>
              </TEmpty>
            )}
          </tbody>
        </Table>
      </Panel>
    </WorkLayout>
  );
}
