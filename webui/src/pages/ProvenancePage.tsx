/** Écran Provenance (W6.3) : manifestes de run + journal d'appels LLM détaillé. */

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useParams } from "react-router-dom";
import { api, type LlmCallDetail, type LlmCallPage, type LlmRoleAssignment, type RunInfo } from "../api";
import { WorkLayout } from "../components/WorkLayout";
import { HelpNote, HelpTip } from "../help";
import { useI18n } from "../i18n";
import { Button, Chip, EmptyState, Panel, Select, Table, TD, TH, TR, TEmpty, Toolbar } from "../ui";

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
  const roles = useQuery({
    queryKey: ["llm-roles"],
    queryFn: () => api<LlmRoleAssignment[]>("/llm/roles"),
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
    <WorkLayout>
      <p className="mb-4 text-sm text-ink-soft">{t("provenance.intro")}</p>

      <HelpNote topic="prov.runs" className="mb-5">
        <p>{t("provenance.note")}</p>
      </HelpNote>

      <Panel
        className="mb-5"
        title={
          <span className="flex items-center gap-1">
            {t("provenance.runs.title")}
            <HelpTip topic="prov.runs" />
          </span>
        }
      >
        {runs.data && runs.data.length > 0 ? (
          <Table>
            <thead>
              <tr>
                <TH>{t("provenance.runs.col_run")}</TH>
                <TH>{t("provenance.runs.col_models")}</TH>
                <TH>{t("provenance.runs.col_prompts")}</TH>
                <TH>{t("provenance.runs.col_bible")}</TH>
                <TH>{t("provenance.runs.col_commit")}</TH>
                <TH>{t("provenance.runs.col_config")}</TH>
                <TH>{t("provenance.runs.col_status")}</TH>
              </tr>
            </thead>
            <tbody>
              {runs.data.map((r) => (
                <TR key={r.id}>
                  <TD className="ui-mono">{r.id}</TD>
                  <TD className="text-xs text-ink-soft">
                    {r.models
                      ? Object.entries(r.models)
                          .map(([k, v]) => `${k}: ${String(v)}`)
                          .join(" · ")
                      : "—"}
                  </TD>
                  <TD className="text-xs">{r.prompts_version ?? "—"}</TD>
                  <TD className="text-xs">{r.bible_version ?? "—"}</TD>
                  <TD className="ui-mono">{r.git_commit ?? "—"}</TD>
                  <TD className="text-xs text-ink-mute">
                    {r.config ? JSON.stringify(r.config) : "—"}
                  </TD>
                  <TD>
                    <Chip tone={r.status === "done" ? "ok" : "neutral"}>{r.status}</Chip>
                  </TD>
                </TR>
              ))}
            </tbody>
          </Table>
        ) : (
          <EmptyState>{t("provenance.runs.empty")}</EmptyState>
        )}
      </Panel>

      <Panel
        title={
          <span className="flex items-center gap-1">
            {t("provenance.calls.title")}
            <HelpTip topic="prov.calls" />
          </span>
        }
      >
        <Toolbar className="mb-3.5">
          <label className="flex items-center gap-1.5 text-xs font-medium text-ink-soft">
            <span className="flex items-center gap-1">
              {t("provenance.calls.filter_role")}
              <HelpTip topic="term.llm" />
            </span>
            <Select
              className="w-36"
              value={role}
              onChange={(e) => {
                setRole(e.target.value);
                setOffset(0);
              }}
            >
              <option value="">{t("provenance.calls.filter_all")}</option>
              {(roles.data ?? []).map((item) => (
                <option key={item.role} value={item.role}>
                  {item.role}
                </option>
              ))}
            </Select>
          </label>
          <label className="flex items-center gap-1.5 text-xs font-medium text-ink-soft">
            {t("provenance.calls.filter_status")}
            <Select
              className="w-32"
              value={status}
              onChange={(e) => {
                setStatus(e.target.value);
                setOffset(0);
              }}
            >
              <option value="">{t("provenance.calls.filter_all")}</option>
              <option value="ok">ok</option>
              <option value="error">error</option>
            </Select>
          </label>
          {calls.data && (
            <span className="text-xs text-ink-mute">
              {t("provenance.calls.count", { total: calls.data.total })}
            </span>
          )}
        </Toolbar>

        {calls.data && (
          <>
            <Table>
              <thead>
                <tr>
                  <TH>#</TH>
                  <TH>{t("provenance.calls.col_run")}</TH>
                  <TH>{t("provenance.calls.col_role")}</TH>
                  <TH>{t("provenance.calls.col_model")}</TH>
                  <TH>{t("provenance.calls.col_prompts")}</TH>
                  <TH>{t("provenance.calls.col_bible")}</TH>
                  <TH>{t("provenance.calls.col_words")}</TH>
                  <TH>{t("provenance.calls.col_cost")}</TH>
                  <TH>{t("provenance.calls.col_duration")}</TH>
                  <TH>{t("provenance.calls.col_status")}</TH>
                  <TH>{t("provenance.calls.col_key")}</TH>
                  <TH />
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
                  <TEmpty colSpan={12}>{t("provenance.calls.empty")}</TEmpty>
                )}
              </tbody>
            </Table>

            <Toolbar className="mt-3.5">
              <Button
                size="sm"
                disabled={offset === 0}
                onClick={() => setOffset(Math.max(0, offset - limit))}
              >
                {t("provenance.calls.prev")}
              </Button>
              <Button
                size="sm"
                disabled={offset + limit >= calls.data.total}
                onClick={() => setOffset(offset + limit)}
              >
                {t("provenance.calls.next")}
              </Button>
              <span className="text-xs text-ink-mute">
                {t("provenance.calls.range", {
                  from: offset + 1,
                  to: Math.min(offset + limit, calls.data.total),
                  total: calls.data.total,
                })}
              </span>
            </Toolbar>
          </>
        )}
      </Panel>
    </WorkLayout>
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
      <TR>
        <TD className="ui-mono">{call.id}</TD>
        <TD className="ui-mono">{call.run_id ?? "—"}</TD>
        <TD className="text-xs">{call.role}</TD>
        <TD className="text-xs">{call.model}</TD>
        <TD className="text-xs">{call.prompt_version ?? "—"}</TD>
        <TD className="text-xs">{call.bible_version ?? "—"}</TD>
        <TD className="text-xs tabular-nums">
          {call.input_tokens}/{call.output_tokens}
          {call.cached_tokens > 0 && ` ${t("provenance.calls.cached", { count: call.cached_tokens })}`}
        </TD>
        <TD className="text-xs tabular-nums">{call.cost_usd.toFixed(6)} $</TD>
        <TD className="text-xs tabular-nums">{call.latency_ms} ms</TD>
        <TD>
          <Chip tone={call.status === "error" ? "danger" : "ok"}>{call.status}</Chip>
        </TD>
        <TD className="ui-mono text-ink-mute" title={t("provenance.calls.key_tooltip")}>
          {call.idempotency_key ?? "—"}
        </TD>
        <TD>
          {call.payload_ref && (
            <Button size="sm" onClick={onToggle}>
              {open ? t("provenance.payload.hide") : t("provenance.payload.show")}
              <HelpTip topic="prov.payload" />
            </Button>
          )}
        </TD>
      </TR>
      {open && (
        <tr className="border-b border-line">
          <td colSpan={12} className="bg-surface-2 px-3 py-3">
            {payload.isLoading && (
              <p className="text-xs text-ink-mute">{t("provenance.payload.loading")}</p>
            )}
            {payload.isError && (
              <p className="text-xs text-danger">{t("provenance.payload.error")}</p>
            )}
            {payload.data && (
              <>
                <p className="mb-2 text-xs text-ink-mute">{t("provenance.payload.description")}</p>
                <pre className="ui-scroll ui-mono max-h-80 overflow-auto rounded-control bg-surface p-3 text-xs leading-relaxed text-ink">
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
