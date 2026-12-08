/** Grouped read-only bible view across a series (S12.3). */

import { useState } from "react";
import { Link } from "react-router-dom";
import type { SeriesBible, SeriesBibleEntry, SeriesBibleWork } from "../api";
import { ErrorNote, HelpNote, HelpTip } from "../help";
import { useI18n } from "../i18n";
import { auteurLabel } from "./BibleFamilies";
import {
  CHAPTER_STATUS_KEY,
  Chip,
  Panel,
  Select,
  Table,
  TD,
  TH,
  TR,
  TEmpty,
  Toolbar,
} from "../ui";

const ENTRY_FILTERS = ["all", "inherited", "local", "undecided"] as const;
type EntryFilter = (typeof ENTRY_FILTERS)[number];

function matchesFilter(entry: SeriesBibleEntry, filter: EntryFilter): boolean {
  if (filter === "inherited") return entry.inherited;
  if (filter === "local") return !entry.inherited && entry.auteur !== null;
  if (filter === "undecided") return entry.auteur === null;
  return true;
}

function typeLabel(label: (key: string) => string, type: string): string {
  const key = `type.${type}`;
  const text = label(key);
  return text === key ? type : text;
}

function WorkRelations({
  workId,
  data,
}: {
  workId: string;
  data: SeriesBible;
}) {
  const { t } = useI18n();
  const relations = data.relations.filter(
    (relation) => relation.work_id === workId || relation.related_work_id === workId,
  );
  if (relations.length === 0) {
    return <span className="text-ink-mute">-</span>;
  }
  const byId = new Map(data.works.map((work) => [work.id, work]));
  return (
    <span className="flex flex-wrap gap-1.5">
      {relations.map((relation) => {
        const outgoing = relation.work_id === workId;
        const otherId = outgoing ? relation.related_work_id : relation.work_id;
        const other = byId.get(otherId);
        const labelKey =
          outgoing || relation.kind === "same_universe"
            ? `work.series.kind.${relation.kind}`
            : `work.series.inverse.${relation.kind}`;
        return (
          <Chip key={`${relation.work_id}:${relation.related_work_id}:${relation.kind}`} tone="accent">
            {t(labelKey)}{" "}
            <Link className="underline" to={`/works/${otherId}`}>
              {other?.title ?? otherId}
            </Link>
          </Chip>
        );
      })}
    </span>
  );
}

function OriginCell({ entry }: { entry: SeriesBibleEntry }) {
  const { t } = useI18n();
  if (entry.auteur === null) {
    return <Chip tone="warn">{t("bible.series.undecided")}</Chip>;
  }
  if (!entry.inherited) {
    return <Chip tone="neutral">{t("bible.series.local")}</Chip>;
  }
  const origin = entry.origin_work_title ?? entry.origin_work_id ?? "-";
  return (
    <span className="flex flex-wrap items-center gap-1.5">
      <Chip tone="accent">{t("bible.series.inherited")}</Chip>
      <span className="text-xs text-ink-mute">{t("bible.series.origin")}</span>
      {entry.origin_work_id ? (
        <Link className="text-xs underline" to={`/works/${entry.origin_work_id}`}>
          {origin}
        </Link>
      ) : (
        <span className="text-xs">{origin}</span>
      )}
      {entry.origin_ref_id && (
        <span className="ui-mono text-xs text-ink-mute">{entry.origin_ref_id}</span>
      )}
    </span>
  );
}

function WorkHeader({ work, focus }: { work: SeriesBibleWork; focus: boolean }) {
  const { t } = useI18n();
  return (
    <span className="flex flex-wrap items-center gap-2">
      <Link className="text-accent hover:underline" to={`/works/${work.id}`}>
        {work.title}
      </Link>
      <span className="ui-mono text-xs text-ink-mute">{work.id}</span>
      {focus && <Chip tone="neutral">{t("bible.series.focus")}</Chip>}
      {work.archived_at && <Chip>{t("work.archived")}</Chip>}
    </span>
  );
}

export function SeriesBiblePanel({
  data,
  loading,
  error,
}: {
  data: SeriesBible | undefined;
  loading: boolean;
  error: boolean;
}) {
  const { t, label } = useI18n();
  const [filter, setFilter] = useState<EntryFilter>("all");

  if (loading) {
    return <p className="text-sm text-ink-mute">{t("bible.series.loading")}</p>;
  }
  if (error || !data) {
    return (
      <ErrorNote hint={t("bible.error.check_field")}>{t("bible.series.error")}</ErrorNote>
    );
  }

  const grouped = new Map<string, SeriesBibleEntry[]>();
  for (const entry of data.entries) {
    if (!matchesFilter(entry, filter)) continue;
    const current = grouped.get(entry.work_id) ?? [];
    current.push(entry);
    grouped.set(entry.work_id, current);
  }

  return (
    <div>
      <HelpNote tone="info" topic="import.series">
        <p>{t("bible.series.intro")}</p>
        <p className="mt-1 text-xs">{t("bible.series.readonly")}</p>
      </HelpNote>

      <Toolbar className="mt-4 mb-4">
        <label className="flex items-center gap-2 text-sm text-ink-soft">
          <span className="flex items-center gap-1">
            {t("bible.series.filter")}
            <HelpTip topic="import.series" />
          </span>
          <Select
            className="w-44"
            value={filter}
            onChange={(event) => setFilter(event.target.value as EntryFilter)}
          >
            {ENTRY_FILTERS.map((value) => (
              <option key={value} value={value}>
                {t(`bible.series.filter.${value}`)}
              </option>
            ))}
          </Select>
        </label>
        <span className="text-xs text-ink-mute">
          {t("bible.series.series_key", { key: data.series_key })}
        </span>
      </Toolbar>

      {data.truncated && (
        <p className="mb-4 text-xs text-ink-mute" role="status">
          {t("bible.series.truncated", {
            shown: data.entries.length,
            total: data.total_entries,
          })}
        </p>
      )}

      <Panel className="mb-5" title={t("bible.series.works_title")}>
        <Table>
          <thead>
            <tr>
              <TH>{t("bible.series.col.work")}</TH>
              <TH>{t("bible.series.col.relations")}</TH>
              <TH>{t("bible.series.col.chapters")}</TH>
              <TH>{t("bible.series.col.bible")}</TH>
              <TH>{t("bible.series.col.decisions")}</TH>
            </tr>
          </thead>
          <tbody>
            {data.works.map((work) => (
              <TR key={work.id}>
                <TD>
                  <WorkHeader work={work} focus={work.id === data.focus_work_id} />
                </TD>
                <TD>
                  <WorkRelations workId={work.id} data={data} />
                </TD>
                <TD>
                  <span className="flex flex-wrap gap-1.5">
                    <Chip tone="neutral">
                      {t("bible.series.chapter_count", { count: work.chapter_count })}
                    </Chip>
                    {Object.entries(work.chapter_status)
                      .sort(([a], [b]) => a.localeCompare(b))
                      .map(([status, count]) => (
                        <Chip key={status} tone="neutral">
                          {label(CHAPTER_STATUS_KEY[status] ?? status)}: {count}
                        </Chip>
                      ))}
                  </span>
                </TD>
                <TD className="tabular-nums">
                  {work.bible_version ? `v${work.bible_version}` : "-"}
                </TD>
                <TD>
                  <span className="text-xs text-ink-soft">
                    {t("bible.series.counts", {
                      inherited: work.inherited_decisions,
                      local: work.local_decisions,
                      undecided: work.undecided_entities,
                    })}
                  </span>
                </TD>
              </TR>
            ))}
          </tbody>
        </Table>
      </Panel>

      {data.relations.length === 0 && (
        <p className="mb-4 text-sm text-ink-mute">{t("bible.series.no_relations")}</p>
      )}

      {data.works.map((work) => {
        const rows = grouped.get(work.id) ?? [];
        return (
          <Panel
            key={work.id}
            className="mb-4"
            title={<WorkHeader work={work} focus={work.id === data.focus_work_id} />}
          >
            <p className="mb-3 text-xs text-ink-mute">
              {t("bible.series.counts", {
                inherited: work.inherited_decisions,
                local: work.local_decisions,
                undecided: work.undecided_entities,
              })}
            </p>
            <Table>
              <thead>
                <tr>
                  <TH>{t("bible.series.col.entity")}</TH>
                  <TH>{t("bible.series.col.type")}</TH>
                  <TH>{t("bible.series.col.decision")}</TH>
                  <TH>{t("bible.series.col.origin")}</TH>
                  <TH>{t("bible.series.col.auteur")}</TH>
                </tr>
              </thead>
              <tbody>
                {rows.map((entry) => (
                  <TR key={`${entry.work_id}:${entry.entity_id}`}>
                    <TD>
                      <Link
                        className="font-medium underline-offset-2 hover:underline"
                        to={`/works/${entry.work_id}/bible/${entry.entity_id}`}
                      >
                        {entry.canonical_form}
                      </Link>
                    </TD>
                    <TD className="text-xs text-ink-soft">
                      {typeLabel(label, entry.type)}
                    </TD>
                    <TD>
                      {entry.target_form ? (
                        <Chip tone="accent">
                          v{entry.version} - {entry.target_form}
                        </Chip>
                      ) : (
                        "-"
                      )}
                    </TD>
                    <TD>
                      <OriginCell entry={entry} />
                    </TD>
                    <TD className="text-xs text-ink-soft">
                      {entry.auteur ? auteurLabel(t, entry.auteur) : "-"}
                    </TD>
                  </TR>
                ))}
                {rows.length === 0 && (
                  <TEmpty colSpan={5}>{t("bible.series.empty")}</TEmpty>
                )}
              </tbody>
            </Table>
          </Panel>
        );
      })}
    </div>
  );
}
