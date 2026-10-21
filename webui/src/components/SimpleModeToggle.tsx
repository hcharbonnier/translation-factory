import { useSimpleMode, HelpTip } from "../help";

/** Bascule « vocabulaire simplifié » : change les libellés, jamais les fonctions. */
export function SimpleModeToggle() {
  const { simple, setSimple } = useSimpleMode();
  return (
    <span className="inline-flex items-center gap-1">
      <button
        type="button"
        onClick={() => setSimple(!simple)}
        aria-pressed={simple}
        title={
          simple
            ? "Les écrans sont affichés en langage courant — cliquer pour le vocabulaire technique"
            : "Cliquer pour afficher les écrans en langage courant"
        }
        className={`rounded border px-3 py-1.5 text-sm ${
          simple
            ? "border-slate-900 bg-slate-900 text-white dark:border-slate-100 dark:bg-slate-100 dark:text-slate-900"
            : "border-slate-300 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800"
        }`}
      >
        {simple ? "Mots simples : oui" : "Mots simples : non"}
      </button>
      <HelpTip topic="simpleMode" />
    </span>
  );
}
