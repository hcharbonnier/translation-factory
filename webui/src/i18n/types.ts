/** Types of the interface bundle (TypeScript mirror of the JSON `locales/<code>.json`).
 *
 * The bundle is the source of truth of the interface: one string, one label and
 * one help topic per stable key. Each entry carries its usage context and,
 * for action labels, the link to the associated contextual help - this is
 * what lets the translation model render a quality text.
 */

/** Interface string: the text, its usage context, its linked help. */
export interface BundleString {
  /** Displayed text. */
  text: string;
  /** Where is the text used (screen, location, function)? */
  context?: string;
  /** Linked contextual help topic (key of the `help` section). */
  help?: string | null;
}

/** Label with two wordings: plain language / technical wording. */
export interface BundleLabel {
  /** Plain-language wording (guided mode). */
  simple: string;
  /** Technical wording (full mode). */
  tech: string;
  /** Usage context (for the translation model). */
  context?: string;
}

/** Contextual help topic. */
export interface BundleHelp {
  /** Short title. */
  title: string;
  /** Plain-language explanation. */
  plain: string;
  /** Steps to follow, in order. */
  steps?: string[];
  /** Technical complement. */
  technical?: string;
  /** Consequence to know before acting. */
  warning?: string;
  /** Other related topics. */
  related?: string[];
}

/** Full bundle of a language. */
export interface Bundle {
  /** Language code (`en`, `fr`, `es`...). */
  locale: string;
  /** Name of the language in that language ("English", "Francais"). */
  label?: string;
  /** Source language of the translation (empty = original bundle). */
  source_locale?: string;
  /** Generation timestamp. */
  generated_at?: string;
  /** Origin of the bundle (`source` or `llm:<model>`). */
  generator?: string;
  /** Interface strings, by stable key. */
  strings: Record<string, BundleString>;
  /** Simple/technical labels, by stable key. */
  labels: Record<string, BundleLabel>;
  /** Contextual help topics, by stable key. */
  help: Record<string, BundleHelp>;
}

/** Language available in the interface (described by the API). */
export interface LocaleInfo {
  /** Language code. */
  code: string;
  /** Language name. */
  label: string;
  /** `source`: original bundle; `llm`: bundle translated by the model. */
  origin: "source" | "llm";
  /** Generation timestamp (translated). */
  generated_at?: string;
  /** Model that produced the translation. */
  model?: string;
  /** Number of translated strings. */
  strings?: number;
}
