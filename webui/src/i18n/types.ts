/** Types du bundle d'interface (miroir TypeScript du JSON `locales/<code>.json`).
 *
 * Le bundle est la source de vérité de l'interface : une chaîne, un libellé et
 * un sujet d'aide par clé stable. Chaque entrée porte son contexte d'usage et,
 * pour les libellés d'action, le lien vers l'aide contextuelle associée — c'est
 * ce qui permet au modèle de traduction de rendre un texte de qualité.
 */

/** Chaîne d'interface : le texte, son contexte d'usage, son aide liée. */
export interface BundleString {
  /** Texte affiché. */
  text: string;
  /** Où le texte est-il utilisé (écran, emplacement, fonction) ? */
  context?: string;
  /** Sujet d'aide contextuelle lié (clé de la section `help`). */
  help?: string | null;
}

/** Libellé à deux formulations : langage courant / formulation technique. */
export interface BundleLabel {
  /** Formulation en langage courant (mode guidé). */
  simple: string;
  /** Formulation technique (mode complet). */
  tech: string;
  /** Contexte d'usage (pour le modèle de traduction). */
  context?: string;
}

/** Sujet d'aide contextuelle. */
export interface BundleHelp {
  /** Titre court. */
  title: string;
  /** Explication en langage courant. */
  plain: string;
  /** Étapes à suivre, dans l'ordre. */
  steps?: string[];
  /** Complément technique. */
  technical?: string;
  /** Conséquence à connaître avant d'agir. */
  warning?: string;
  /** Autres sujets liés. */
  related?: string[];
}

/** Bundle complet d'une langue. */
export interface Bundle {
  /** Code de la langue (`en`, `fr`, `es`…). */
  locale: string;
  /** Nom de la langue dans cette langue (« English », « Français »). */
  label?: string;
  /** Langue source de la traduction (vide = bundle d'origine). */
  source_locale?: string;
  /** Horodatage de génération. */
  generated_at?: string;
  /** Origine du bundle (`source` ou `llm:<modèle>`). */
  generator?: string;
  /** Chaînes d'interface, par clé stable. */
  strings: Record<string, BundleString>;
  /** Libellés simple/technique, par clé stable. */
  labels: Record<string, BundleLabel>;
  /** Sujets d'aide contextuelle, par clé stable. */
  help: Record<string, BundleHelp>;
}

/** Langue disponible dans l'interface (décrite par l'API). */
export interface LocaleInfo {
  /** Code de la langue. */
  code: string;
  /** Nom de la langue. */
  label: string;
  /** `source` : bundle d'origine ; `llm` : bundle traduit par le modèle. */
  origin: "source" | "llm";
  /** Horodatage de génération (traduit). */
  generated_at?: string;
  /** Modèle ayant produit la traduction. */
  model?: string;
  /** Nombre de chaînes traduites. */
  strings?: number;
}
