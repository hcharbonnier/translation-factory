import { useSimpleMode, HelpTip } from "../help";
import { useI18n } from "../i18n";

/** Bascule « vocabulaire simplifié » : change les libellés, jamais les fonctions. */
export function SimpleModeToggle() {
  const { simple, setSimple } = useSimpleMode();
  const { t } = useI18n();
  return (
    <span className="inline-flex items-center gap-1">
      <button
        type="button"
        onClick={() => setSimple(!simple)}
        aria-pressed={simple}
        title={simple ? t("app.simple_mode_on_title") : t("app.simple_mode_off_title")}
        className={`rounded-control border px-2.5 py-1.5 text-xs font-medium transition-colors ${
          simple
            ? "border-accent bg-accent text-on-accent"
            : "border-line-strong bg-surface text-ink-soft hover:bg-surface-3 hover:text-ink"
        }`}
      >
        {simple ? t("app.simple_mode_on") : t("app.simple_mode_off")}
      </button>
      <HelpTip topic="simpleMode" />
    </span>
  );
}
