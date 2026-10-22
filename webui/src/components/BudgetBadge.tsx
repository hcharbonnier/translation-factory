/** Barre « budget consommé » (W6.4) — visible en permanence dans le bandeau. */

import { useQuery } from "@tanstack/react-query";
import { api, type Budget } from "../api";
import { HelpTip } from "../help";
import { useI18n } from "../i18n";
import { Chip } from "../ui";

export function BudgetBadge() {
  const budget = useQuery({ queryKey: ["budget"], queryFn: () => api<Budget>("/budget") });
  const { t, label } = useI18n();
  if (!budget.data) {
    return null;
  }
  const { spent_usd, limit_usd, operator_state, auto_status } = budget.data;
  const warn = operator_state !== "running" || auto_status !== "ok";
  return (
    <Chip
      tone={warn ? "warn" : "neutral"}
      title={t("dashboard.budget.title", { limit: limit_usd.toFixed(2), status: auto_status })}
    >
      {label("hud.budget")} : {spent_usd.toFixed(4)} $
      {operator_state !== "running" &&
        ` · ${operator_state === "paused" ? t("dashboard.budget.paused") : t("dashboard.budget.stopped")}`}
      <HelpTip topic="sys.budget" />
    </Chip>
  );
}
