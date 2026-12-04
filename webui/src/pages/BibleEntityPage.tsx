/** Detail page of a bible entity: the full editor on its own route. */

import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router-dom";
import { api, type BibleEntityDetail } from "../api";
import { useAuth } from "../auth";
import { WorkLayout } from "../components/WorkLayout";
import { ErrorNote } from "../help";
import { useI18n } from "../i18n";
import { buttonClass } from "../ui";
import { EntityEditor } from "./BiblePage";

export function BibleEntityPage() {
  const { workId = "", entityId = "" } = useParams();
  const { hasRole } = useAuth();
  const canEdit = hasRole("editor");
  const { t } = useI18n();

  const detail = useQuery({
    queryKey: ["bible-entity", workId, entityId],
    queryFn: () => api<BibleEntityDetail>(`/works/${workId}/bible/entities/${entityId}`),
    enabled: entityId !== "",
  });

  return (
    <WorkLayout>
      <div className="mb-4">
        <Link className={buttonClass("secondary", "sm")} to={`/works/${workId}/bible`}>
          {t("bible.entity.back")}
        </Link>
      </div>
      {detail.isLoading && <p className="text-sm text-ink-mute">{t("bible.loading")}</p>}
      {detail.isError && (
        <ErrorNote hint={t("bible.error.prepass_hint")}>{t("bible.entity.not_found")}</ErrorNote>
      )}
      {detail.data && (
        <EntityEditor
          workId={workId}
          entity={detail.data}
          detail={detail.data}
          canEdit={canEdit}
        />
      )}
    </WorkLayout>
  );
}
