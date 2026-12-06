import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { useDialogFocus } from "../a11y";
import {
  api,
  type JobProgress,
  type LiveJob,
  type LiveLlmCall,
  type LiveLlmCallDetail,
  type LiveSnapshot,
  type LocaleJob,
} from "../api";
import { useI18n } from "../i18n";
import { Chip, cn, JOB_STATUS_KEYS, LLM_CALL_STATUS_KEYS, StatusPill } from "../ui";
import { JsonBlock } from "./JsonBlock";

/** Intervalle de rafraichissement des compteurs (fenetre visible uniquement). */
const IDLE_POLL_MS = 4000;
/** Intervalle de rafraichissement du detail ouvert (2 s, cote fenetre visible). */
const OPEN_POLL_MS = 2000;
/** Borne d'affichage du detail (l'API borne deja, ceci est une ceinture). */
const DETAIL_LIMIT = 50;
/** Phases en vol : tout autre statut est terminal (`ok`, `error`, `canceled`). */
const INFLIGHT_STATUSES = new Set(["queued", "rate_limited", "running"]);
/** Borne des resolutions ponctuelles d'un statut final (une par ligne). */
const MAX_FALLBACK_LOOKUPS = 5;

type DetailKind = "llm" | "jobs" | "locales";

function isInflightStatus(status: string): boolean {
  return INFLIGHT_STATUSES.has(status);
}

/**
 * Fusionne un instantane (en vol + recemment termines) dans la liste retenue.
 *
 * Les lignes disparues de l'instantane restent listees, un statut terminal et sa
 * duree finale ne sont jamais ecrases par une phase en vol tardive, et les
 * nouvelles lignes en vol sont ajoutees. `completed` ne fait que mettre a jour
 * des lignes deja retenues : a la reouverture, la liste repart des seuls appels
 * en vol courants. L'ordre reste le plus recent d'abord, comme l'API.
 */
function mergeRetained(
  retained: LiveLlmCall[],
  calls: LiveLlmCall[],
  completed: LiveLlmCall[],
): LiveLlmCall[] {
  const merged = retained.map((row) => ({ ...row }));
  const index = new Map(merged.map((row, position) => [row.id, position]));

  const upsert = (incoming: LiveLlmCall, final: boolean) => {
    const position = index.get(incoming.id);
    if (position === undefined) {
      // Un termine jamais vu dans `calls` n'entre pas dans la liste retenue.
      if (final) return;
      index.set(incoming.id, merged.length);
      merged.push(incoming);
      return;
    }
    // Une ligne terminee garde son statut final et sa duree figee.
    if (final || isInflightStatus(merged[position].status)) {
      merged[position] = { ...merged[position], ...incoming };
    }
  };

  for (const call of calls) upsert(call, false);
  for (const call of completed) upsert(call, true);

  return merged.sort((left, right) => right.started_at.localeCompare(left.started_at));
}

function asNumber(value: number | null | undefined): number {
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

/**
 * Identifiant de detail prefere : le numero persiste `llm_calls.id` quand il est
 * connu, sinon le jeton du registre process-local. Une entree evincee du cache
 * reste ainsi resolvable via la table, meme si son UUID n'y correspond a rien.
 */
function detailLookupId(call: LiveLlmCall): number | string {
  return call.llm_call_id ?? call.id;
}

function formatDuration(ms: number, locale: string): string {
  const safe = Math.max(0, ms);
  if (safe < 1000) return `${safe} ms`;
  return `${(safe / 1000).toLocaleString(locale, { maximumFractionDigits: 1 })} s`;
}

function formatTime(value: string | null, locale: string): string {
  if (!value) return "--";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "--";
  return date.toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

function formatBytes(value: number | null | undefined, locale: string): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "--";
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) {
    return `${(value / 1024).toLocaleString(locale, { maximumFractionDigits: 1 })} KiB`;
  }
  return `${(value / (1024 * 1024)).toLocaleString(locale, { maximumFractionDigits: 1 })} MiB`;
}

function formatCost(value: number | null | undefined, locale: string): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "--";
  return `$${value.toLocaleString(locale, {
    minimumFractionDigits: 4,
    maximumFractionDigits: 4,
  })}`;
}

/** JSON lisible ; une chaine JSON est reformatee, un texte brut est rendu tel quel. */
function prettyPayload(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "string") {
    try {
      return JSON.stringify(JSON.parse(value), null, 2);
    } catch {
      return value;
    }
  }
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

function progressLine(progress: JobProgress | null, t: (key: string) => string): string | null {
  if (!progress) return null;
  if (progress.message) return progress.message;
  const overall = progress.overall;
  if (overall && (overall.current !== undefined || overall.total !== undefined)) {
    const label = overall.label ?? t("hud.progress");
    return `${label} : ${asNumber(overall.current)} / ${asNumber(overall.total)}`;
  }
  if (progress.current !== undefined || progress.total !== undefined) {
    return `${asNumber(progress.current)} / ${asNumber(progress.total)}`;
  }
  return progress.phase ?? null;
}

function MetaItem({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div>
      <dt className="text-[11px] uppercase tracking-wide text-ink-mute">{label}</dt>
      <dd className="mt-0.5 text-ink-soft">{children}</dd>
    </div>
  );
}

function LlmCallDetailBody({
  call,
  detail,
  onCopy,
  copyState,
}: {
  call: LiveLlmCall;
  detail: LiveLlmCallDetail;
  onCopy: () => void;
  copyState: "idle" | "copied" | "failed";
}) {
  const { t, locale } = useI18n();
  const request = prettyPayload(detail.request_payload);
  const response = prettyPayload(detail.response_payload);
  const thinking =
    detail.thinking === null
      ? "--"
      : detail.thinking
        ? t("hud.thinking.on")
        : t("hud.thinking.off");

  return (
    <div className="space-y-5">
      <dl className="grid grid-cols-2 gap-x-4 gap-y-2 text-xs sm:grid-cols-4">
        <MetaItem label={t("hud.col.role")}>{detail.role || call.role}</MetaItem>
        <MetaItem label={t("hud.col.model")}>{detail.model || call.model}</MetaItem>
        <MetaItem label={t("hud.detail.status")}>
          {LLM_CALL_STATUS_KEYS[detail.status]
            ? t(LLM_CALL_STATUS_KEYS[detail.status])
            : detail.status}
        </MetaItem>
        <MetaItem label={t("hud.col.duration")}>
          {formatDuration(asNumber(detail.elapsed_ms ?? call.elapsed_ms), locale)}
        </MetaItem>
        <MetaItem label={t("hud.detail.cost")}>{formatCost(detail.cost_usd, locale)}</MetaItem>
        <MetaItem label={t("hud.col.thinking")}>{thinking}</MetaItem>
        <MetaItem label={t("hud.detail.request_size")}>
          {formatBytes(detail.request_bytes, locale)}
        </MetaItem>
        <MetaItem label={t("hud.detail.response_size")}>
          {formatBytes(detail.response_bytes, locale)}
        </MetaItem>
        <MetaItem label={t("hud.col.backend")}>{detail.backend_id ?? "--"}</MetaItem>
        <MetaItem label={t("hud.col.run")}>{detail.run_id ?? "--"}</MetaItem>
        <MetaItem label={t("hud.col.started")}>
          {formatTime(detail.started_at ?? call.started_at, locale)}
        </MetaItem>
      </dl>

      {detail.truncated && (
        <p className="text-xs text-warn">{t("hud.detail.truncated")}</p>
      )}

      {!detail.available ? (
        <div className="rounded-control border border-dashed border-line-strong bg-surface-2 px-4 py-6 text-center">
          <p className="text-sm font-medium text-ink-soft">{t("hud.detail.not_recorded")}</p>
          {detail.reason && (
            <p className="mt-1 text-xs text-ink-mute">{detail.reason}</p>
          )}
        </div>
      ) : (
        <>
          {detail.request_payload !== null && detail.request_payload !== undefined && (
            <section aria-label={t("hud.detail.request")}>
              <div className="mb-2 flex items-center gap-2">
                <h3 className="text-xs font-semibold uppercase tracking-wide text-ink-soft">
                  {t("hud.detail.request")}
                </h3>
                <button
                  type="button"
                  onClick={onCopy}
                  className="rounded-control border border-line-strong bg-surface-2 px-2 py-0.5 text-xs font-medium text-ink-soft hover:text-ink"
                >
                  {copyState === "copied"
                    ? t("hud.detail.copied")
                    : copyState === "failed"
                      ? t("hud.detail.copy_failed")
                      : t("hud.detail.copy")}
                </button>
              </div>
              <JsonBlock source={request} />
            </section>
          )}

          {detail.response_payload !== null && detail.response_payload !== undefined && (
            <section aria-label={t("hud.detail.response")}>
              <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-ink-soft">
                {t("hud.detail.response")}
              </h3>
              <JsonBlock source={response} />
            </section>
          )}

          {detail.reasoning_note && (
            <section aria-label={t("hud.col.thinking")}>
              <h3 className="mb-1 text-xs font-semibold uppercase tracking-wide text-ink-soft">
                {t("hud.col.thinking")}
              </h3>
              <p className="ui-mono text-xs text-ink-mute">{detail.reasoning_note}</p>
            </section>
          )}
        </>
      )}
    </div>
  );
}

/**
 * Compteurs temps reel du bandeau : requetes LLM en vol et jobs actifs.
 *
 * Le detail s'ouvre dans un dialogue (Escape ou clic sur le fond). Les
 * compteurs sont rafraichis regulierement tant que la fenetre est visible ; le
 * detail ouvert passe a 2 s. Un clic sur une ligne LLM ouvre une seconde vue,
 * en lecture seule, du corps de requete et de la reponse (debug opt-in).
 * Un clic sur une ligne de job ferme le bandeau et ouvre le pipeline de l'oeuvre.
 * Le registre LLM est process-local : les appels du worker Temporal ne sont pas
 * comptes ici (limite assumee, jamais inventee).
 */
export function LiveHud() {
  const { t, label, locale } = useI18n();
  const navigate = useNavigate();
  const [open, setOpen] = useState<DetailKind | null>(null);
  const [selectedCall, setSelectedCall] = useState<LiveLlmCall | null>(null);
  const [copyState, setCopyState] = useState<"idle" | "copied" | "failed">("idle");
  /** Lignes vues pendant que le dialogue LLM est ouvert (elles y restent). */
  const [retainedCalls, setRetainedCalls] = useState<LiveLlmCall[]>([]);
  /** Identifiants dont le statut final a deja ete tente d'etre resolu. */
  const resolvedFallbacks = useRef<Set<string>>(new Set());
  /** Generation du dialogue : invalide une resolution lancee avant sa fermeture. */
  const dialogSession = useRef(0);
  /** Instantane deja consomme par la resolution : borne a un lot par poll. */
  const fallbackPoll = useRef<unknown>(null);
  const titleId = useId();
  const detailTitleId = useId();
  const listDialogRef = useRef<HTMLDivElement | null>(null);
  const detailDialogRef = useRef<HTMLDivElement | null>(null);

  useDialogFocus(listDialogRef, undefined, open !== null && selectedCall === null, () =>
    setOpen(null),
  );
  useDialogFocus(detailDialogRef, undefined, selectedCall !== null, () => setSelectedCall(null));

  const live = useQuery({
    queryKey: ["live"],
    queryFn: () => api<LiveSnapshot>("/live"),
    refetchInterval: open ? OPEN_POLL_MS : IDLE_POLL_MS,
    refetchIntervalInBackground: false,
    staleTime: 1000,
    // Chaque poll doit produire une identite de donnees distincte, meme si le
    // serveur renvoie un instantane identique : le budget de resolution des
    // lignes evincees est indexe sur cette identite.
    structuralSharing: false,
  });

  const detail = useQuery({
    queryKey: ["live", "llm", selectedCall ? detailLookupId(selectedCall) : ""],
    queryFn: () =>
      api<LiveLlmCallDetail>(
        `/live/llm/${encodeURIComponent(String(detailLookupId(selectedCall!)))}`,
      ),
    enabled: selectedCall !== null,
    retry: false,
    staleTime: 1000,
  });

  const data = live.data;
  const llmCount = asNumber(data?.llm.count);
  const jobsCount = asNumber(data?.jobs.count);
  const calls = (data?.llm.calls ?? []).slice(0, DETAIL_LIMIT);
  const jobs = (data?.jobs.jobs ?? []).slice(0, DETAIL_LIMIT);
  const localeJobs = (data?.locale_jobs ?? []).slice(0, DETAIL_LIMIT);
  const localeCount = localeJobs.length;
  // Le dialogue garde les lignes vues ; le badge reste le compte en vol seul.
  const visibleCalls = (open === "llm" ? retainedCalls : calls).slice(0, DETAIL_LIMIT);

  useEffect(() => {
    if (!open && !selectedCall) return;
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = previous;
    };
  }, [open, selectedCall]);

  useEffect(() => {
    if (open !== "llm" || !data) return;
    setRetainedCalls((previous) =>
      mergeRetained(previous, data.llm.calls ?? [], data.llm.completed ?? []),
    );
  }, [open, data]);

  useEffect(() => {
    if (open === "llm") return;
    // Toute fermeture invalide les resolutions encore en vol et les marques
    // posees : la prochaine ouverture repart d'une liste et d'un etat neufs.
    dialogSession.current += 1;
    resolvedFallbacks.current.clear();
    fallbackPoll.current = null;
  }, [open]);

  useEffect(() => {
    if (open !== "llm" || !data) return;
    if (fallbackPoll.current === data) return;
    const liveIds = new Set((data.llm.calls ?? []).map((row) => row.id));
    const completedIds = new Set((data.llm.completed ?? []).map((row) => row.id));
    // Une ligne disparue des deux listes alors qu'elle etait encore en vol :
    // on resout son statut final une seule fois (cache evince, onglet en fond).
    const candidates = retainedCalls
      .filter(
        (row) =>
          !resolvedFallbacks.current.has(String(detailLookupId(row))) &&
          !liveIds.has(row.id) &&
          !completedIds.has(row.id) &&
          isInflightStatus(row.status),
      )
      .slice(0, MAX_FALLBACK_LOOKUPS);
    if (candidates.length === 0) return;
    // Un seul lot par poll : la mise a jour d'etat issue de la reponse ne
    // declenche pas un second lot avant le fetch suivant.
    fallbackPoll.current = data;
    for (const row of candidates) resolvedFallbacks.current.add(String(detailLookupId(row)));
    const session = dialogSession.current;
    void Promise.all(
      candidates.map(async (row) => {
        try {
          const detail = await api<LiveLlmCallDetail>(
            `/live/llm/${encodeURIComponent(String(detailLookupId(row)))}`,
          );
          return {
            id: row.id,
            status: detail.status,
            elapsed_ms:
              typeof detail.elapsed_ms === "number" ? detail.elapsed_ms : row.elapsed_ms,
          };
        } catch {
          // Detail indisponible : la derniere phase connue est conservee.
          return null;
        }
      }),
    ).then((results) => {
      // Dialogue ferme ou rouvert entre-temps : cette reponse est perimee.
      if (dialogSession.current !== session) return;
      const updates = new Map<string, { status: string; elapsed_ms: number }>();
      for (const result of results) {
        if (result !== null) {
          updates.set(result.id, { status: result.status, elapsed_ms: result.elapsed_ms });
        }
      }
      if (updates.size === 0) return;
      setRetainedCalls((previous) =>
        previous.map((row) => {
          const update = updates.get(row.id);
          return update === undefined
            ? row
            : { ...row, status: update.status, elapsed_ms: update.elapsed_ms };
        }),
      );
    });
  }, [open, data, retainedCalls]);

  useEffect(() => {
    setCopyState("idle");
  }, [selectedCall?.id]);

  const openLlm = () => {
    dialogSession.current += 1;
    resolvedFallbacks.current.clear();
    fallbackPoll.current = null;
    setRetainedCalls((data?.llm.calls ?? []).slice(0, DETAIL_LIMIT));
    setOpen("llm");
  };

  const close = () => {
    setSelectedCall(null);
    setOpen(null);
  };

  const closeCall = () => setSelectedCall(null);

  const openWork = (job: LiveJob) => {
    setOpen(null);
    navigate(`/works/${job.work_id}`);
  };

  const copyRequest = async () => {
    if (!detail.data) return;
    const text = prettyPayload(detail.data.request_payload);
    try {
      if (!navigator.clipboard) throw new Error("clipboard unavailable");
      await navigator.clipboard.writeText(text);
      setCopyState("copied");
    } catch {
      setCopyState("failed");
    }
  };

  return (
    <>
      <div className="flex items-center gap-1.5">
        <button
          type="button"
          onClick={openLlm}
          aria-label={t("hud.llm.aria", { count: llmCount })}
          aria-haspopup="dialog"
          aria-expanded={open === "llm"}
          title={t("hud.llm.title")}
          className={cn(
            "inline-flex items-center gap-1.5 rounded-pill border px-2.5 py-1 text-xs font-medium transition-colors",
            "border-line-strong bg-surface-2 text-ink-soft hover:border-accent hover:text-accent-ink",
            live.isError && "border-danger/50 text-danger",
          )}
        >
          <span className="size-1.5 rounded-full bg-run" aria-hidden="true" />
          <span>{t("hud.llm.short")}</span>
          <span className="tabular-nums font-semibold text-ink">{llmCount}</span>
        </button>

        <button
          type="button"
          onClick={() => setOpen("jobs")}
          aria-label={t("hud.jobs.aria", { count: jobsCount })}
          aria-haspopup="dialog"
          aria-expanded={open === "jobs"}
          title={t("hud.jobs.title")}
          className={cn(
            "inline-flex items-center gap-1.5 rounded-pill border px-2.5 py-1 text-xs font-medium transition-colors",
            "border-line-strong bg-surface-2 text-ink-soft hover:border-accent hover:text-accent-ink",
            live.isError && "border-danger/50 text-danger",
          )}
        >
          <span className="size-1.5 rounded-full bg-accent" aria-hidden="true" />
          <span>{t("hud.jobs.short")}</span>
          <span className="tabular-nums font-semibold text-ink">{jobsCount}</span>
        </button>

        {localeCount > 0 && (
          <button
            type="button"
            onClick={() => setOpen("locales")}
            aria-label={t("hud.locales.aria", { count: localeCount })}
            aria-haspopup="dialog"
            aria-expanded={open === "locales"}
            title={t("hud.locales.title")}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-pill border px-2.5 py-1 text-xs font-medium transition-colors",
              "border-line-strong bg-surface-2 text-ink-soft hover:border-accent hover:text-accent-ink",
              live.isError && "border-danger/50 text-danger",
            )}
          >
            <span className="size-1.5 rounded-full bg-warn" aria-hidden="true" />
            <span>{t("hud.locales.short")}</span>
            <span className="tabular-nums font-semibold text-ink">{localeCount}</span>
          </button>
        )}
      </div>

      {open !== null &&
        typeof document !== "undefined" &&
        createPortal(
          <div
            className="fixed inset-0 z-[100] flex items-start justify-center overflow-y-auto bg-black/45 p-4"
            onClick={close}
          >
            <div
              ref={listDialogRef}
              role="dialog"
              aria-modal="true"
              inert={selectedCall !== null || undefined}
              aria-labelledby={titleId}
              className="my-6 w-full max-w-3xl rounded-card border border-line bg-surface shadow-pop"
              onClick={(event) => event.stopPropagation()}
            >
              <header className="flex flex-wrap items-center gap-2.5 border-b border-line px-6 py-4">
                <h2 id={titleId} className="text-base font-semibold text-ink">
                  {open === "llm"
                    ? t("hud.title.llm")
                    : open === "jobs"
                      ? t("hud.title.jobs")
                      : t("hud.title.locales")}
                </h2>
                <Chip tone={open === "llm" ? "run" : open === "jobs" ? "accent" : "warn"}>
                  {open === "llm" ? llmCount : open === "jobs" ? jobsCount : localeCount}
                </Chip>
                <span className="text-xs text-ink-mute">{t("hud.refresh_note")}</span>
                <button
                  type="button"
                  onClick={close}
                  aria-label={t("hud.close")}
                  autoFocus
                  className="ms-auto rounded-control border border-line-strong bg-surface-2 px-2.5 py-1 text-xs font-medium text-ink-soft hover:text-ink"
                >
                  {t("hud.close")}
                </button>
              </header>

              <div className="px-6 py-5">
                {live.isError ? (
                  <p className="text-sm text-danger">{t("hud.error")}</p>
                ) : live.isLoading && !data ? (
                  <p className="text-sm text-ink-mute">{t("common.loading")}</p>
                ) : open === "llm" ? (
                  visibleCalls.length === 0 ? (
                    <p className="text-sm text-ink-mute">{t("hud.empty.llm")}</p>
                  ) : (
                    <div className="ui-scroll overflow-x-auto">
                      <table className="w-full border-collapse text-sm">
                        <caption className="sr-only">{t("hud.title.llm")}</caption>
                        <thead>
                          <tr className="border-b border-line text-start text-xs uppercase tracking-wide text-ink-mute">
                            <th scope="col" className="px-2 py-2">{t("hud.col.role")}</th>
                            <th scope="col" className="px-2 py-2">{t("hud.col.model")}</th>
                            <th scope="col" className="px-2 py-2">{t("hud.col.status")}</th>
                            <th scope="col" className="px-2 py-2">{t("hud.col.run")}</th>
                            <th scope="col" className="px-2 py-2">{t("hud.col.backend")}</th>
                            <th scope="col" className="px-2 py-2">{t("hud.col.duration")}</th>
                            <th scope="col" className="px-2 py-2">{t("hud.col.thinking")}</th>
                          </tr>
                        </thead>
                        <tbody>
                          {visibleCalls.map((call) => (
                            <tr
                              key={call.id}
                              role="button"
                              tabIndex={0}
                              aria-label={t("hud.llm.row_aria", {
                                role: call.role,
                                model: call.model,
                              })}
                              title={t("hud.llm.row_title")}
                              onClick={() => setSelectedCall(call)}
                              onKeyDown={(event) => {
                                if (event.key === "Enter" || event.key === " ") {
                                  event.preventDefault();
                                  setSelectedCall(call);
                                }
                              }}
                              className="cursor-pointer border-b border-line/60 last:border-0 hover:bg-surface-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
                            >
                              <td className="px-2 py-2 font-medium text-ink">{call.role}</td>
                              <td className="ui-mono px-2 py-2 text-ink-soft">{call.model}</td>
                              <td className="px-2 py-2">
                                <StatusPill
                                  status={call.status}
                                  label={
                                    LLM_CALL_STATUS_KEYS[call.status]
                                      ? t(LLM_CALL_STATUS_KEYS[call.status])
                                      : call.status
                                  }
                                />
                              </td>
                              <td className="ui-mono px-2 py-2 text-ink-mute">
                                {call.run_id ? call.run_id.slice(0, 8) : "--"}
                              </td>
                              <td className="ui-mono px-2 py-2 text-ink-mute">
                                {call.backend_id ?? "--"}
                              </td>
                              <td className="px-2 py-2 tabular-nums text-ink-soft">
                                {formatDuration(call.elapsed_ms, locale)}
                              </td>
                              <td className="px-2 py-2 text-ink-mute">
                                {call.thinking === null
                                  ? "--"
                                  : call.thinking
                                    ? t("hud.thinking.on")
                                    : t("hud.thinking.off")}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )
                ) : open === "locales" ? (
                  localeJobs.length === 0 ? (
                    <p className="text-sm text-ink-mute">{t("hud.empty.locales")}</p>
                  ) : (
                    <div className="ui-scroll overflow-x-auto">
                      <table className="w-full border-collapse text-sm">
                        <caption className="sr-only">{t("hud.title.locales")}</caption>
                        <thead>
                          <tr className="border-b border-line text-start text-xs uppercase tracking-wide text-ink-mute">
                            <th scope="col" className="px-2 py-2">{t("hud.col.language")}</th>
                            <th scope="col" className="px-2 py-2">{t("hud.col.status")}</th>
                            <th scope="col" className="px-2 py-2">{t("hud.col.started")}</th>
                            <th scope="col" className="px-2 py-2">{t("hud.col.progress")}</th>
                          </tr>
                        </thead>
                        <tbody>
                          {localeJobs.map((job: LocaleJob) => {
                            const statusKey = JOB_STATUS_KEYS[job.status];
                            return (
                              <tr
                                key={job.code}
                                className="border-b border-line/60 last:border-0"
                              >
                                <td className="px-2 py-2">
                                  <div className="font-medium text-ink">
                                    {job.label || job.code}
                                  </div>
                                  {job.label && job.label !== job.code && (
                                    <div className="ui-mono text-xs text-ink-mute">{job.code}</div>
                                  )}
                                </td>
                                <td className="px-2 py-2">
                                  <StatusPill
                                    status={job.status}
                                    label={statusKey ? label(statusKey) : job.status}
                                  />
                                </td>
                                <td className="px-2 py-2 tabular-nums text-ink-mute">
                                  {formatTime(job.started_at, locale)}
                                </td>
                                <td className="px-2 py-2 text-ink-soft">
                                  {job.total > 0
                                    ? t("hud.locale.progress", {
                                        done: job.done,
                                        total: job.total,
                                      })
                                    : "--"}
                                </td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                  )
                ) : jobs.length === 0 ? (
                  <p className="text-sm text-ink-mute">{t("hud.empty.jobs")}</p>
                ) : (
                  <div className="ui-scroll overflow-x-auto">
                    <table className="w-full border-collapse text-sm">
                      <caption className="sr-only">{t("hud.title.jobs")}</caption>
                      <thead>
                        <tr className="border-b border-line text-start text-xs uppercase tracking-wide text-ink-mute">
                          <th scope="col" className="px-2 py-2">{t("hud.col.work")}</th>
                          <th scope="col" className="px-2 py-2">{t("hud.col.stage")}</th>
                          <th scope="col" className="px-2 py-2">{t("hud.col.status")}</th>
                          <th scope="col" className="px-2 py-2">{t("hud.col.started")}</th>
                          <th scope="col" className="px-2 py-2">{t("hud.col.progress")}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {jobs.map((job) => {
                          const statusKey = JOB_STATUS_KEYS[job.status];
                          const progress = progressLine(job.progress, t);
                          return (
                            <tr
                              key={job.id}
                              role="button"
                              tabIndex={0}
                              aria-label={t("hud.jobs.row_aria", {
                                work: job.work_title ?? job.work_id,
                                stage: job.stage,
                              })}
                              title={t("hud.jobs.row_title")}
                              onClick={() => openWork(job)}
                              onKeyDown={(event) => {
                                if (event.key === "Enter" || event.key === " ") {
                                  event.preventDefault();
                                  openWork(job);
                                }
                              }}
                              className="cursor-pointer border-b border-line/60 last:border-0 hover:bg-surface-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
                            >
                              <td className="px-2 py-2">
                                <div className="font-medium text-ink">
                                  {job.work_title ?? job.work_id}
                                </div>
                                <div className="ui-mono text-xs text-ink-mute">{job.work_id}</div>
                              </td>
                              <td className="px-2 py-2 text-ink-soft">{job.stage}</td>
                              <td className="px-2 py-2">
                                <StatusPill
                                  status={job.status}
                                  label={statusKey ? label(statusKey) : job.status}
                                />
                              </td>
                              <td className="px-2 py-2 tabular-nums text-ink-mute">
                                {formatTime(job.started_at, locale)}
                              </td>
                              <td className="px-2 py-2 text-ink-soft">{progress ?? "--"}</td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            </div>
          </div>,
          document.body,
        )}

      {selectedCall !== null &&
        typeof document !== "undefined" &&
        createPortal(
          <div
            className="fixed inset-0 z-[110] flex items-start justify-center overflow-y-auto bg-black/45 p-4"
            onClick={closeCall}
          >
            <div
              ref={detailDialogRef}
              role="dialog"
              aria-modal="true"
              aria-labelledby={detailTitleId}
              className="my-6 w-full max-w-3xl rounded-card border border-line bg-surface shadow-pop"
              onClick={(event) => event.stopPropagation()}
            >
              <header className="flex flex-wrap items-center gap-2.5 border-b border-line px-6 py-4">
                <h2 id={detailTitleId} className="text-base font-semibold text-ink">
                  {t("hud.detail.title")}
                </h2>
                <Chip tone="run">{selectedCall.role}</Chip>
                <span className="ui-mono text-xs text-ink-mute">{selectedCall.model}</span>
                <button
                  type="button"
                  onClick={closeCall}
                  aria-label={t("hud.close")}
                  autoFocus
                  className="ms-auto rounded-control border border-line-strong bg-surface-2 px-2.5 py-1 text-xs font-medium text-ink-soft hover:text-ink"
                >
                  {t("hud.close")}
                </button>
              </header>

              <div className="px-6 py-5">
                {detail.isError ? (
                  <p className="text-sm text-danger">{t("hud.detail.error")}</p>
                ) : detail.isLoading || !detail.data ? (
                  <p className="text-sm text-ink-mute">{t("common.loading")}</p>
                ) : (
                  <LlmCallDetailBody
                    call={selectedCall}
                    detail={detail.data}
                    onCopy={() => void copyRequest()}
                    copyState={copyState}
                  />
                )}
              </div>
            </div>
          </div>,
          document.body,
        )}
    </>
  );
}
