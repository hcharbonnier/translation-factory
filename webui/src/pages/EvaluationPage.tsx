/** Écran Évaluation (W6.3) : banc d'essai + calibration du juge. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useParams } from "react-router-dom";
import {
  api,
  workQueryKey,
  type BenchResult,
  type Calibration,
  type Job,
  type ProbeReports,
  type WorkDetail,
} from "../api";
import { useAuth } from "../auth";
import { WorkLayout } from "../components/WorkLayout";
import { HelpField, HelpNote, HelpTip } from "../help";
import { useI18n } from "../i18n";
import {
  Button,
  Checkbox,
  Chip,
  EmptyState,
  Panel,
  Table,
  Tabs,
  TD,
  TH,
  TR,
  TextArea,
  TextInput,
  Toolbar,
  cn,
} from "../ui";
import { probeMeasure, probeVerdictTone } from "./probeReports";

/** Tuile de résultat (statistique ponctuelle du banc d'essai). */
function Tile({
  children,
  tone = "neutral",
  className,
}: {
  children: React.ReactNode;
  tone?: "neutral" | "ok" | "warn";
  className?: string;
}) {
  return (
    <div
      className={cn(
        "rounded-card border px-3.5 py-3 text-sm",
        tone === "ok"
          ? "border-ok/25 bg-ok-soft text-ok"
          : tone === "warn"
            ? "border-warn/25 bg-warn-soft text-warn"
            : "border-line bg-surface-2 text-ink",
        className,
      )}
    >
      {children}
    </div>
  );
}

export function EvaluationPage() {
  const { workId = "" } = useParams();
  const { hasRole } = useAuth();
  const canEdit = hasRole("editor");
  const queryClient = useQueryClient();
  const { t } = useI18n();
  const [tab, setTab] = useState<"bench" | "probes">("bench");
  const [error, setError] = useState<string | null>(null);
  const [sampleSize, setSampleSize] = useState(10);
  const [probeSize, setProbeSize] = useState(5);
  const [isWitness, setIsWitness] = useState(false);
  const [annotations, setAnnotations] = useState("");
  const [calibration, setCalibration] = useState<Calibration | null>(null);

  const work = useQuery({
    queryKey: workQueryKey(workId),
    queryFn: () => api<WorkDetail>(`/works/${workId}`),
  });
  const bench = useQuery({
    queryKey: ["bench", workId],
    queryFn: () => api<BenchResult>(`/works/${workId}/bench`),
    retry: false,
  });
  const probes = useQuery({
    queryKey: ["probes", workId],
    queryFn: () => api<ProbeReports>(`/works/${workId}/probes`),
    retry: false,
    enabled: tab === "probes",
  });

  const onError = (err: unknown) => setError(err instanceof Error ? err.message : t("eval.error"));

  const startBench = useMutation({
    mutationFn: () =>
      api<Job>(`/works/${workId}/bench`, {
        method: "POST",
        body: JSON.stringify({
          sample_size: sampleSize,
          probe_size: probeSize,
          is_witness: isWitness,
        }),
      }),
    onSuccess: () => {
      setError(null);
      void queryClient.invalidateQueries({ queryKey: workQueryKey(workId) });
    },
    onError,
  });

  const runCalibration = useMutation({
    mutationFn: () =>
      api<Calibration>("/calibrate", {
        method: "POST",
        body: JSON.stringify({ annotations }),
      }),
    onSuccess: (data) => {
      setCalibration(data);
      setError(null);
    },
    onError,
  });

  const benchJob = work.data?.jobs.find((j) => j.stage === "bench");
  const running = benchJob?.status === "running" || benchJob?.status === "pending";
  const result = bench.data;

  return (
    <WorkLayout>
      <p className="mb-4 text-sm text-ink-soft">{t("eval.subtitle")}</p>
      {error && (
        <HelpNote tone="danger" className="mb-4">
          {error}
        </HelpNote>
      )}

      <HelpNote topic="eval.bench" className="mb-5">
        <p>{t("eval.intro")}</p>
      </HelpNote>

      <Tabs
        className="mb-5"
        value={tab}
        onChange={(key) => setTab(key as "bench" | "probes")}
        items={[
          { key: "bench", label: t("eval.tab.bench"), panelId: "eval-panel-bench" },
          { key: "probes", label: t("eval.tab.probes"), panelId: "eval-panel-probes" },
        ]}
      />

      {tab === "bench" && (
        <div role="tabpanel" id="eval-panel-bench" aria-labelledby="eval-panel-bench-tab" tabIndex={0}>
          <Panel
        className="mb-5"
        title={
          <span className="flex items-center gap-1">
            {t("eval.bench.title")}
            <HelpTip topic="stage.bench" />
          </span>
        }
        actions={
          canEdit && (
            <Button
              variant="primary"
              busy={startBench.isPending}
              disabled={running}
              onClick={() => startBench.mutate()}
            >
              {running ? t("eval.bench.running") : t("eval.bench.start")}
              <HelpTip topic="stage.bench" />
            </Button>
          )
        }
      >
        {canEdit && (
          <Toolbar className="mb-4 items-end">
            <HelpField topic="eval.sample" label={t("eval.sample.label")} hint={t("eval.sample.hint")}>
              <TextInput
                type="number"
                min={1}
                max={200}
                className="mt-1 w-28"
                value={sampleSize}
                onChange={(e) => setSampleSize(Number(e.target.value))}
              />
            </HelpField>
            <HelpField topic="eval.probe" label={t("eval.probe.label")} hint={t("eval.probe.hint")}>
              <TextInput
                type="number"
                min={0}
                max={50}
                className="mt-1 w-28"
                value={probeSize}
                onChange={(e) => setProbeSize(Number(e.target.value))}
              />
            </HelpField>
            <Checkbox
              className="pb-2"
              checked={isWitness}
              onChange={(e) => setIsWitness(e.target.checked)}
              label={
                <span>
                  {t("eval.witness.label")}
                  <HelpTip topic="eval.witness" />
                </span>
              }
            />
          </Toolbar>
        )}

        {bench.isError && !result && <EmptyState>{t("eval.bench.empty")}</EmptyState>}

        {result && (
          <div>
            <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
              <Tile>
                {t("eval.result.chapters", {
                  tested: result.chapters_tested,
                  total: result.total_chapters,
                })}
              </Tile>
              <Tile>{t("eval.result.segments", { segments: result.segments_tested })}</Tile>
              <Tile tone="ok">{t("eval.result.accepted", { accepted: result.accepted })}</Tile>
              <Tile tone="warn">{t("eval.result.flagged", { flagged: result.flagged })}</Tile>
              <Tile>{t("eval.result.repairs", { repairs: result.repairs })}</Tile>
              <Tile>{t("eval.result.llm_calls", { calls: result.llm_calls })}</Tile>
              <Tile>
                {t("eval.result.words", {
                  input: result.input_tokens,
                  output: result.output_tokens,
                })}
              </Tile>
              <Tile>{t("eval.result.cost", { cost: result.cost_usd.toFixed(6) })}</Tile>
            </div>

            <p className="mt-3.5 rounded-control bg-accent-soft px-3.5 py-2.5 text-sm text-accent-ink">
              {t("eval.extrapolation", {
                total: result.total_chapters,
                cost: result.est_cost_usd.toFixed(6),
                minutes: Math.round(result.est_duration_s / 60),
                calls: result.est_llm_calls,
              })}
            </p>

            {result.contamination && (
              <div className="mt-3.5 rounded-card border border-line bg-surface-2 px-4 py-3 text-sm">
                <h3 className="mb-1.5 flex items-center gap-1.5 font-medium text-ink">
                  {t("eval.contamination.title")}
                  <HelpTip topic="eval.contamination" />
                  {result.contamination.is_witness && (
                    <Chip tone="warn">{t("eval.contamination.witness_badge")}</Chip>
                  )}
                </h3>
                <p className="text-ink-soft">
                  {t("eval.contamination.stats", {
                    probed: result.contamination.segments_probed,
                    drop: result.contamination.substitution_drop.toFixed(2),
                    reconstruction: (result.contamination.reconstruction_score * 100).toFixed(0),
                  })}
                </p>
                {result.contamination.reconstructed_names.length > 0 && (
                  <p className="mt-1 text-xs text-ink-mute">
                    {t("eval.contamination.reconstructed_names", {
                      names: result.contamination.reconstructed_names.join(", "),
                    })}
                  </p>
                )}
                {result.contamination.warnings.map((w) => (
                  <p key={w} className="mt-1 text-xs text-warn">
                    ! {w}
                  </p>
                ))}
              </div>
            )}

            {result.warnings.map((w) => (
              <p key={w} className="mt-1.5 text-sm text-warn">
                ! {w}
              </p>
            ))}

            {result.job_id !== null && (
              <p className="mt-2 text-xs text-ink-mute">
                {t("eval.job_ref", { id: result.job_id })}
              </p>
            )}
          </div>
        )}
      </Panel>

      <Panel
        title={
          <span className="flex items-center gap-1">
            {t("eval.calibration.title")}
            <HelpTip topic="eval.calibration" />
          </span>
        }
      >
        <p className="mb-2 text-sm text-ink-soft">{t("eval.calibration.intro")}</p>
        <p className="mb-3 text-xs text-ink-mute">
          {t("eval.calibration.format_start")}
          <code className="ui-mono text-[11px]">segment_id</code>,{" "}
          <code className="ui-mono text-[11px]">human</code>
          {t("eval.calibration.format_mid")}
          <code className="ui-mono text-[11px]">issues</code>,{" "}
          <code className="ui-mono text-[11px]">confidence</code>
          {t("eval.calibration.format_last")}
          <code className="ui-mono text-[11px]">checks</code>
          {t("eval.calibration.format_end")}
        </p>
        {canEdit && (
          <>
            <TextArea
              rows={6}
              className="ui-mono text-xs"
              aria-label={t("eval.calibration.title")}
              placeholder='{"segment_id": "w1.c0001.p00001", "human": "accepted", "issues": [], "confidence": 0.9}'
              value={annotations}
              onChange={(e) => setAnnotations(e.target.value)}
            />
            <Button
              variant="primary"
              className="mt-2.5"
              busy={runCalibration.isPending}
              disabled={!annotations.trim()}
              onClick={() => runCalibration.mutate()}
            >
              {runCalibration.isPending
                ? t("eval.calibration.running")
                : t("eval.calibration.button")}
            </Button>
          </>
        )}
        {calibration && (
          <div className="mt-4">
            <p className="text-sm text-ink">
              {t("eval.calibration.threshold_label")}{" "}
              <strong>{calibration.suggested_threshold.toFixed(2)}</strong>{" "}
              {t("eval.calibration.threshold_details", {
                operational: calibration.operational_threshold.toFixed(2),
                accuracy: calibration.agreement.accuracy.toFixed(3),
                kappa:
                  calibration.agreement.kappa === null
                    ? t("eval.calibration.kappa_undefined")
                    : calibration.agreement.kappa.toFixed(3),
              })}
              <HelpTip topic="eval.kappa" />
            </p>
            <pre className="ui-scroll ui-mono mt-2.5 max-h-80 overflow-auto rounded-control bg-surface-3 p-3.5 text-xs leading-relaxed text-ink">
              {calibration.report}
            </pre>
          </div>
        )}
      </Panel>
        </div>
      )}

      {tab === "probes" && (
        <div role="tabpanel" id="eval-panel-probes" aria-labelledby="eval-panel-probes-tab" tabIndex={0}>
        <Panel
          title={
            <span className="flex items-center gap-1">
              {t("eval.probes.title")}
              <HelpTip topic="eval.probes" />
            </span>
          }
        >
          <p className="mb-3 text-sm text-ink-soft">{t("eval.probes.intro")}</p>
          {probes.isLoading && <p className="text-sm text-ink-mute">{t("eval.probes.loading")}</p>}
          {probes.isError && <EmptyState>{t("eval.probes.error")}</EmptyState>}
          {probes.data && probes.data.items.length === 0 && (
            <EmptyState>{t("eval.probes.empty")}</EmptyState>
          )}
          {probes.data && probes.data.items.length > 0 && (
            <Table>
              <thead>
                <tr>
                  <TH>{t("eval.probes.col.date")}</TH>
                  <TH>{t("eval.probes.col.probe")}</TH>
                  <TH>{t("eval.probes.col.verdict")}</TH>
                  <TH>{t("eval.probes.col.measure")}</TH>
                  <TH>{t("eval.probes.col.versions")}</TH>
                  <TH>{t("eval.probes.col.commit")}</TH>
                </tr>
              </thead>
              <tbody>
                {probes.data.items.map((item) => {
                  const verdict = item.report.verdict;
                  const result = item.report.result;
                  const versions = item.report.versions;
                  const verdictKey =
                    verdict === "ok"
                      ? "eval.probes.verdict.ok"
                      : verdict === "alert"
                        ? "eval.probes.verdict.alert"
                        : "eval.probes.verdict.skipped";
                  return (
                    <TR key={`${item.date}-${item.report.probe}`}>
                      <TD className="ui-mono whitespace-nowrap">{item.date}</TD>
                      <TD className="ui-mono">{item.report.probe}</TD>
                      <TD>
                        <Chip tone={probeVerdictTone(verdict)}>{t(verdictKey)}</Chip>
                      </TD>
                      <TD className="ui-mono whitespace-nowrap">
                        {probeMeasure(result?.value ?? null, result?.threshold ?? null)}
                      </TD>
                      <TD className="text-xs text-ink-soft">
                        {t("eval.probes.versions", {
                          probe: versions?.probe ?? "-",
                          threshold: versions?.threshold_fixed_on ?? "-",
                        })}
                      </TD>
                      <TD className="ui-mono text-xs">
                        {item.report.commit ? item.report.commit.slice(0, 12) : "-"}
                      </TD>
                    </TR>
                  );
                })}
              </tbody>
            </Table>
          )}
        </Panel>
        </div>
      )}
    </WorkLayout>
  );
}
