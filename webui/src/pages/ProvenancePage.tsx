import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useParams } from "react-router-dom";
import { api, type LlmCallDetail, type LlmCallPage, type RunInfo } from "../api";
import { HelpNote, HelpTip } from "../help";
import { useI18n } from "../i18n";

const INPUT = "mt-1 block w-full rounded border border-slate-300 px-2 py-1.5 text-sm dark:border-slate-700";
const BTN = "rounded border border-slate-300 px-2 py-1 text-xs hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800 disabled:opacity-40";

/** Écran Provenance (W6.3) : manifestes de run + journal d'appels LLM détaillé. */
export function ProvenancePage() {
  const { workId = "" } = useParams();
  const { t } = useI18n();
  const [role, setRole] = useState("");
  const [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0);
  const [openPayload, setOpenPayload] = useState<number | null>(null);
  const limit = 25;

  const runs = useQuery({
    queryKey: ["runs", workId],
    queryFn: () => api<RunInfo[]>(`/works/${workId}/runs`),
  });

  const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  if (role) {
    params.set("role", role);
  }
  if (status) {
    params.set("status", status);
  }
  const calls = useQuery({
    queryKey: ["llm-calls", params.toString()],
    queryFn: () => api<LlmCallPage>(`/llm-calls/detail?${params.toString()}`),
  });

  return (
    <section>
      <h1 className="mb-1 text-2xl font-semibold">{t("provenance.title")}</h1>
      <p className="mb-4 text-sm text-slate-500 dark:text-slate-400">{t("provenance.intro")}</p>

      <HelpNote topic="prov.runs" className="mb-4">
        <p>{t("provenance.note")}</p>
      </HelpNote>

      <div className="mb-6 rounded bg-white p-4 shadow dark:bg-slate-900">
        <h2 className="mb-3 font-semibold">
          {t("provenance.runs.title")}
          <HelpTip topic="prov.runs" />
        </h2>
        {runs.data && runs.data.length > 0 ? (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-slate-200 text-left text-slate-500 dark:border-slate-800 dark:text-slate-400">
                  <th className="p-2">{t("provenance.runs.col_run")}</th>
                  <th className="p-2">{t("provenance.runs.col_models")}</th>
                  <th className="p-2">{t("provenance.runs.col_prompts")}</th>
                  <th className="p-2">{t("provenance.runs.col_bible")}</th>
                  <th className="p-2">{t("provenance.runs.col_commit")}</th>
                  <th className="p-2">{t("provenance.runs.col_config")}</th>
                  <th className="p-2">{t("provenance.runs.col_status")}</th>
                </tr>
              </thead>
              <tbody>
                {runs.data.map((r) => (
                  <tr key={r.id} className="border-b border-slate-100 align-top dark:border-slate-800">
                    <td className="p-2 font-mono text-xs">{r.id}</td>
                    <td className="p-2 text-xs text-slate-600 dark:text-slate-300">
                      {r.models
                        ? Object.entries(r.models)
                            .map(([k, v]) => `${k}: ${String(v)}`)
                            .join(" · ")
                        : "—"}
                    </td>
                    <td className="p-2 text-xs">{r.prompts_version ?? "—"}</td>
                    <td className="p-2 text-xs">{r.bible_version ?? "—"}</td>
                    <td className="p-2 font-mono text-xs">{r.git_commit ?? "—"}</td>
                    <td className="p-2 text-xs text-slate-500 dark:text-slate-400">
                      {r.config ? JSON.stringify(r.config) : "—"}
                    </td>
                    <td className="p-2 text-xs">{r.status}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="text-sm text-slate-500 dark:text-slate-400">{t("provenance.runs.empty")}</p>
        )}
      </div>

      <div className="rounded bg-white p-4 shadow dark:bg-slate-900">
        <h2 className="mb-3 font-semibold">
          {t("provenance.calls.title")}
          <HelpTip topic="prov.calls" />
        </h2>
        <div className="mb-3 flex flex-wrap items-end gap-3">
          <label className="text-xs">
            {t("provenance.calls.filter_role")}
            <HelpTip topic="term.llm" />
            <select className={`${INPUT} w-36`} value={role} onChange={(e) => { setRole(e.target.value); setOffset(0); }}>
              <option value="">{t("provenance.calls.filter_all")}</option>
              <option value="extractor">extractor</option>
              <option value="translator">translator</option>
              <option value="judge">judge</option>
              <option value="auditor">auditor</option>
            </select>
          </label>
          <label className="text-xs">
            {t("provenance.calls.filter_status")}
            <select className={`${INPUT} w-32`} value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }}>
              <option value="">{t("provenance.calls.filter_all")}</option>
              <option value="ok">ok</option>
              <option value="error">error</option>
            </select>
          </label>
          {calls.data && (
            <span className="pb-2 text-xs text-slate-500 dark:text-slate-400">
              {t("provenance.calls.count", { total: calls.data.total })}
            </span>
          )}
        </div>
        {calls.data && (
          <>
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b border-slate-200 text-left text-slate-500 dark:border-slate-800 dark:text-slate-400">
                    <th className="p-2">#</th>
                    <th className="p-2">{t("provenance.calls.col_run")}</th>
                    <th className="p-2">{t("provenance.calls.col_role")}</th>
                    <th className="p-2">{t("provenance.calls.col_model")}</th>
                    <th className="p-2">{t("provenance.calls.col_prompts")}</th>
                    <th className="p-2">{t("provenance.calls.col_bible")}</th>
                    <th className="p-2">{t("provenance.calls.col_words")}</th>
                    <th className="p-2">{t("provenance.calls.col_cost")}</th>
                    <th className="p-2">{t("provenance.calls.col_duration")}</th>
                    <th className="p-2">{t("provenance.calls.col_status")}</th>
                    <th className="p-2">{t("provenance.calls.col_key")}</th>
                    <th className="p-2"></th>
                  </tr>
                </thead>
                <tbody>
                  {calls.data.items.map((c) => (
                    <CallRow
                      key={c.id}
                      call={c}
                      open={openPayload === c.id}
                      onToggle={() => setOpenPayload(openPayload === c.id ? null : c.id)}
                    />
                  ))}
                  {calls.data.items.length === 0 && (
                    <tr>
                      <td colSpan={12} className="p-4 text-center text-slate-500 dark:text-slate-400">
                        {t("provenance.calls.empty")}
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
            <div className="mt-3 flex items-center gap-2 text-sm">
              <button
                className={BTN}
                disabled={offset === 0}
                onClick={() => setOffset(Math.max(0, offset - limit))}
              >
                {t("provenance.calls.prev")}
              </button>
              <button
                className={BTN}
                disabled={offset + limit >= calls.data.total}
                onClick={() => setOffset(offset + limit)}
              >
                {t("provenance.calls.next")}
              </button>
              <span className="text-xs text-slate-500 dark:text-slate-400">
                {t("provenance.calls.range", {
                  from: offset + 1,
                  to: Math.min(offset + limit, calls.data.total),
                  total: calls.data.total,
                })}
              </span>
            </div>
          </>
        )}
      </div>
    </section>
  );
}

function CallRow({
  call,
  open,
  onToggle,
}: {
  call: LlmCallDetail;
  open: boolean;
  onToggle: () => void;
}) {
  const { t } = useI18n();
  const payload = useQuery({
    queryKey: ["llm-payload", call.id],
    queryFn: () => api<Record<string, unknown>>(`/llm-calls/${call.id}/payload`),
    enabled: open,
    retry: false,
  });

  return (
    <>
      <tr className="border-b border-slate-100 dark:border-slate-800">
        <td className="p-2">{call.id}</td>
        <td className="p-2 font-mono text-xs">{call.run_id ?? "—"}</td>
        <td className="p-2 text-xs">{call.role}</td>
        <td className="p-2 text-xs">{call.model}</td>
        <td className="p-2 text-xs">{call.prompt_version ?? "—"}</td>
        <td className="p-2 text-xs">{call.bible_version ?? "—"}</td>
        <td className="p-2 text-xs">
          {call.input_tokens}/{call.output_tokens}
          {call.cached_tokens > 0 &&
            ` ${t("provenance.calls.cached", { count: call.cached_tokens })}`}
        </td>
        <td className="p-2 text-xs">{call.cost_usd.toFixed(4)} $</td>
        <td className="p-2 text-xs">{call.latency_ms} ms</td>
        <td className="p-2 text-xs">{call.status}</td>
        <td
          className="p-2 font-mono text-xs text-slate-500 dark:text-slate-400"
          title={t("provenance.calls.key_tooltip")}
        >
          {call.idempotency_key ?? "—"}
        </td>
        <td className="p-2">
          {call.payload_ref && (
            <button className={BTN} onClick={onToggle}>
              {open ? t("provenance.payload.hide") : t("provenance.payload.show")}
              <HelpTip topic="prov.payload" />
            </button>
          )}
        </td>
      </tr>
      {open && (
        <tr className="border-b border-slate-100 dark:border-slate-800">
          <td colSpan={12} className="bg-slate-50 p-3 dark:bg-slate-800">
            {payload.isLoading && <p className="text-xs text-slate-500 dark:text-slate-400">{t("provenance.payload.loading")}</p>}
            {payload.isError && (
              <p className="text-xs text-red-700 dark:text-red-400">{t("provenance.payload.error")}</p>
            )}
            {payload.data && (
              <>
                <p className="mb-2 text-xs text-slate-500 dark:text-slate-400">
                  {t("provenance.payload.description")}
                </p>
                <pre className="max-h-80 overflow-auto rounded bg-white p-3 text-xs dark:bg-slate-900">
                  {JSON.stringify(payload.data, null, 2)}
                </pre>
              </>
            )}
          </td>
        </tr>
      )}
    </>
  );
}
