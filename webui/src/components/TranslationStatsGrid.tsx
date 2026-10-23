/** Statistiques de traduction publiée : flaggés et réparations (seconde chance). */

import { useI18n } from "../i18n";
import type { TranslationStats } from "../api";
import { Stat, StatGrid } from "../ui";

export function TranslationStatsGrid({ stats }: { stats: TranslationStats }) {
  const { t } = useI18n();
  return (
    <StatGrid>
      <Stat label={t("work.translations.performed")} value={stats.performed} />
      <Stat
        label={t("work.translations.flagged_pct")}
        value={`${stats.flagged_pct.toFixed(1)} %`}
        tone={stats.flagged > 0 ? "warn" : "ok"}
        hint={t("work.translations.flagged_hint", {
          flagged: stats.flagged,
          performed: stats.performed,
        })}
      />
      <Stat
        label={t("work.translations.translator_pct")}
        value={`${stats.translator_flagged_pct.toFixed(1)} %`}
        tone={stats.translator_flagged > 0 ? "warn" : "ok"}
        hint={t("work.translations.translator_hint", {
          flagged: stats.translator_flagged,
          performed: stats.translator_performed,
        })}
      />
      <Stat
        label={t("work.translations.second_chance_pct")}
        value={`${stats.second_chance_repair_pct.toFixed(1)} %`}
        tone={stats.second_chance_repaired > 0 ? "ok" : "neutral"}
        hint={t("work.translations.second_chance_hint", {
          repaired: stats.second_chance_repaired,
          flagged: stats.flagged_original,
        })}
      />
    </StatGrid>
  );
}
