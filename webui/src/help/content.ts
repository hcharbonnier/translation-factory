/** Structure du guide : groupes de sujets d'aide, dans l'ordre d'affichage.
 *
 * Le contenu (libellés, introductions, sujets) vit dans le bundle d'interface
 * (`locales/<langue>.json`) : ce module ne porte que les clés stables et
 * l'ordre, jamais de texte traduisible.
 */

export interface HelpGroup {
  /** Clé du groupe (utilisée par les sujets `group` du bundle). */
  key: "general" | "pipeline" | "bible" | "review" | "evaluation" | "system" | "faq" | "glossary";
  /** Clé du libellé dans le bundle. */
  labelKey: string;
  /** Clé de l'introduction dans le bundle. */
  introKey: string;
}

export const HELP_GROUPS: HelpGroup[] = [
  {
    key: "general",
    labelKey: "guide.group.general.label",
    introKey: "guide.group.general.intro",
  },
  {
    key: "pipeline",
    labelKey: "guide.group.pipeline.label",
    introKey: "guide.group.pipeline.intro",
  },
  {
    key: "bible",
    labelKey: "guide.group.bible.label",
    introKey: "guide.group.bible.intro",
  },
  {
    key: "review",
    labelKey: "guide.group.review.label",
    introKey: "guide.group.review.intro",
  },
  {
    key: "evaluation",
    labelKey: "guide.group.evaluation.label",
    introKey: "guide.group.evaluation.intro",
  },
  {
    key: "system",
    labelKey: "guide.group.system.label",
    introKey: "guide.group.system.intro",
  },
  {
    key: "faq",
    labelKey: "guide.group.faq.label",
    introKey: "guide.group.faq.intro",
  },
  {
    key: "glossary",
    labelKey: "guide.group.glossary.label",
    introKey: "guide.group.glossary.intro",
  },
];

/** Groupe d'un sujet d'aide (par défaut : « Premiers pas »). */
export function helpGroupOf(group: string | undefined): HelpGroup["key"] {
  const known = HELP_GROUPS.find((entry) => entry.key === group);
  return known ? known.key : "general";
}

/** Rattachement structurel de chaque sujet d'aide à son groupe du guide. */
export const HELP_TOPIC_GROUPS: Record<string, HelpGroup["key"]> = {
  app: "general",
  simpleMode: "general",
  nav: "general",
  roles: "general",
  "role.reader": "general",
  "role.editor": "general",
  "role.admin": "general",
  glossary: "general",
  "import.file": "general",
  "import.langs": "general",
  "import.workId": "general",
  "import.regex": "general",
  "import.suggest": "general",
  "import.series": "general",
  "import.report": "general",
  "export.epub": "general",
  "export.jsonl": "general",
  "export.glossary": "general",
  "export.outputDir": "general",
  "options.advanced": "general",
  pipeline: "pipeline",
  "stage.ingest": "pipeline",
  "stage.prepass": "pipeline",
  "stage.translate": "pipeline",
  "stage.audit": "pipeline",
  "stage.bench": "pipeline",
  "stage.export": "pipeline",
  job: "pipeline",
  "job.status": "pipeline",
  "job.progress": "pipeline",
  "job.pause": "pipeline",
  "job.resume": "pipeline",
  "job.stop": "pipeline",
  "job.rerun": "pipeline",
  "work.archive": "pipeline",
  "work.purge": "pipeline",
  bible: "bible",
  "bible.entity": "bible",
  "bible.decision": "bible",
  "bible.targetForm": "bible",
  "bible.strategy": "bible",
  "bible.justification": "bible",
  "bible.bounds": "bible",
  "bible.reason": "bible",
  "bible.invalidate": "bible",
  "bible.impact": "bible",
  "bible.synonyms": "bible",
  "bible.alias": "bible",
  "bible.facts": "bible",
  "bible.gender": "bible",
  "bible.address": "bible",
  "bible.relations": "bible",
  "bible.style": "bible",
  "bible.history": "bible",
  review: "review",
  "review.source": "review",
  "review.translation": "review",
  "review.attempt": "review",
  "review.qa": "review",
  "review.edit": "review",
  "review.retranslate": "review",
  "review.accept": "review",
  "review.flag": "review",
  audit: "review",
  "audit.findings": "review",
  "audit.invalidate": "review",
  "audit.costs": "system",
  "audit.config": "system",
  "prov.runs": "system",
  "prov.calls": "system",
  "prov.payload": "system",
  "prov.debug": "system",
  "sys.health": "system",
  "sys.budget": "system",
  "sys.sessions": "system",
  "users.intro": "system",
  "users.reset": "system",
  "users.revoke": "system",
  "eval.bench": "evaluation",
  "eval.sample": "evaluation",
  "eval.probe": "evaluation",
  "eval.witness": "evaluation",
  "eval.contamination": "evaluation",
  "eval.calibration": "evaluation",
  "eval.kappa": "evaluation",
  "faq.cost": "faq",
  "faq.interrupt": "faq",
  "faq.mistake": "faq",
  "faq.privacy": "faq",
  "faq.order": "faq",
  "term.bible": "glossary",
  "term.segment": "glossary",
  "term.chapter": "glossary",
  "term.arc": "glossary",
  "term.stale": "glossary",
  "term.flag": "glossary",
  "term.attempt": "glossary",
  "term.qa": "glossary",
  "term.judge": "glossary",
  "term.mqm": "glossary",
  "term.llm": "glossary",
  "term.idempotence": "glossary",
  "term.hash": "glossary",
  "term.temporal": "glossary",
  "term.artifact": "glossary",
  "term.prompt": "glossary",
  "term.jsonl": "glossary",
  "term.epub": "glossary",
  "term.regex": "glossary",
  "term.kappa": "glossary",
  "term.concurrency": "glossary",
  "term.budget": "glossary",
  "term.commit": "glossary",
};
