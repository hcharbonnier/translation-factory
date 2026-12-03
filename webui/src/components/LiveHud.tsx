import { useEffect, useId, useState } from "react";
import { createPortal } from "react-dom";
import { useQuery } from "@tanstack/react-query";
import { api, type JobProgress, type LiveSnapshot } from "../api";
import { useI18n } from "../i18n";
import { Chip, cn, JOB_STATUS_KEYS, StatusPill } from "../ui";

/** Intervalle de rafraichissement des compteurs (fenetre visible uniquement). */
const IDLE_POLL_MS = 4000;
/** Intervalle de rafraichissement du detail ouvert (2 s, cote fenetre visible). */
const OPEN_POLL_MS = 2000;
/** Borne d'affichage du detail (l'API borne deja, ceci est une ceinture). */
const DETAIL_LIMIT = 50;

type DetailKind = "llm" | "jobs";

function asNumber(value: number | null | undefined): number {
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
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

/**
 * Compteurs temps reel du bandeau : requetes LLM en vol et jobs actifs.
 *
 * Le detail s'ouvre dans un dialogue (Escape ou clic sur le fond). Les
 * compteurs sont rafraichis regulierement tant que la fenetre est visible ; le
 * detail ouvert passe a 2 s. Le registre LLM est process-local : les appels du
 * worker Temporal ne sont pas comptes ici (limite assumee, jamais inventee).
 */
export function LiveHud() {
  const { t, label, locale } = useI18n();
  const [open, setOpen] = useState<DetailKind | null>(null);
  const titleId = useId();

  const live = useQuery({
    queryKey: ["live"],
    queryFn: () => api<LiveSnapshot>("/live"),
    refetchInterval: open ? OPEN_POLL_MS : IDLE_POLL_MS,
    refetchIntervalInBackground: false,
    staleTime: 1000,
  });

  const data = live.data;
  const llmCount = asNumber(data?.llm.count);
  const jobsCount = asNumber(data?.jobs.count);
  const calls = (data?.llm.calls ?? []).slice(0, DETAIL_LIMIT);
  const jobs = (data?.jobs.jobs ?? []).slice(0, DETAIL_LIMIT);

  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = previous;
    };
  }, [open]);

  const close = () => setOpen(null);

  return (
    <>
      <div className="flex items-center gap-1.5">
        <button
          type="button"
          onClick={() => setOpen("llm")}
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
      </div>

      {open !== null &&
        typeof document !== "undefined" &&
        createPortal(
        <div
          className="fixed inset-0 z-[100] flex items-start justify-center overflow-y-auto bg-black/45 p-4"
          onClick={close}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-labelledby={titleId}
            className="my-6 w-full max-w-3xl rounded-card border border-line bg-surface shadow-pop"
            onClick={(event) => event.stopPropagation()}
          >
            <header className="flex flex-wrap items-center gap-2.5 border-b border-line px-6 py-4">
              <h2 id={titleId} className="text-base font-semibold text-ink">
                {open === "llm" ? t("hud.title.llm") : t("hud.title.jobs")}
              </h2>
              <Chip tone={open === "llm" ? "run" : "accent"}>
                {open === "llm" ? llmCount : jobsCount}
              </Chip>
              <span className="text-xs text-ink-mute">{t("hud.refresh_note")}</span>
              <button
                type="button"
                onClick={close}
                aria-label={t("hud.close")}
                autoFocus
                className="ml-auto rounded-control border border-line-strong bg-surface-2 px-2.5 py-1 text-xs font-medium text-ink-soft hover:text-ink"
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
                calls.length === 0 ? (
                  <p className="text-sm text-ink-mute">{t("hud.empty.llm")}</p>
                ) : (
                  <div className="ui-scroll overflow-x-auto">
                    <table className="w-full border-collapse text-sm">
                      <thead>
                        <tr className="border-b border-line text-left text-xs uppercase tracking-wide text-ink-mute">
                          <th scope="col" className="px-2 py-2">{t("hud.col.role")}</th>
                          <th scope="col" className="px-2 py-2">{t("hud.col.model")}</th>
                          <th scope="col" className="px-2 py-2">{t("hud.col.run")}</th>
                          <th scope="col" className="px-2 py-2">{t("hud.col.backend")}</th>
                          <th scope="col" className="px-2 py-2">{t("hud.col.duration")}</th>
                          <th scope="col" className="px-2 py-2">{t("hud.col.thinking")}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {calls.map((call, index) => (
                          <tr
                            key={`${call.role}:${call.model}:${call.run_id ?? ""}:${call.started_at}:${index}`}
                            className="border-b border-line/60 last:border-0"
                          >
                            <td className="px-2 py-2 font-medium text-ink">{call.role}</td>
                            <td className="ui-mono px-2 py-2 text-ink-soft">{call.model}</td>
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
              ) : jobs.length === 0 ? (
                <p className="text-sm text-ink-mute">{t("hud.empty.jobs")}</p>
              ) : (
                <div className="ui-scroll overflow-x-auto">
                  <table className="w-full border-collapse text-sm">
                    <thead>
                      <tr className="border-b border-line text-left text-xs uppercase tracking-wide text-ink-mute">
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
                          <tr key={job.id} className="border-b border-line/60 last:border-0">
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
    </>
  );
}
