/** Tests des fonctions pures de la webui (bug fixes BF-13/BF-14).
 *
 * ExÃ©cutÃ© par `npm run test:pure` (`node --experimental-strip-types`) : pas de
 * framework, les modules sources sont importÃ©s directement â€” le comportement
 * testÃ© est celui du code livrÃ©.
 */

import assert from "node:assert/strict";
import { ChaptersParseError, parseChapters } from "../src/pages/chapters.ts";
import { createJobRequest, jobActionRequest } from "../src/pages/jobRequests.ts";
import { nextStepFor } from "../src/pages/nextStep.ts";
import { probeMeasure, probeVerdictTone } from "../src/pages/probeReports.ts";
import { progressView } from "../src/pages/jobProgress.ts";
import {
  stagePrerequisites,
  unmetStagePrerequisites,
} from "../src/pages/stagePrerequisites.ts";

// --- V-10b : affichage des rapports de sondes --------------------------------
assert.equal(probeVerdictTone("ok"), "ok", "verdict ok -> ton ok");
assert.equal(probeVerdictTone("alert"), "danger", "verdict alert -> ton danger");
assert.equal(probeVerdictTone("skipped"), "neutral", "verdict skipped -> ton neutre");
assert.equal(probeMeasure(0.25, 0.1), "0.250 / 0.100", "valeur et seuil formates");
assert.equal(probeMeasure(3, 2), "3 / 2", "entiers sans decimales");
assert.equal(probeMeasure(null, null), "- / -", "absence de mesure -> tiret");

// --- BF-14 : parsing **strict** du filtre Â« chapitres Â» -----------------------
assert.equal(parseChapters(""), undefined, "saisie vide â†’ aucun filtre");
assert.equal(parseChapters("   "), undefined, "saisie blanche â†’ aucun filtre");
assert.deepEqual(parseChapters("1,2,5"), [1, 2, 5], "liste valide");
assert.deepEqual(parseChapters(" 1 , 2 "), [1, 2], "espaces tolÃ©rÃ©s");

// Toute entrÃ©e invalide **bloque** le lancement : jamais silencieusement
// transformÃ©e en absence de filtre (un run complet et son coÃ»t LLM).
assert.throws(() => parseChapters("abc"), ChaptersParseError, "abc â†’ refus");
assert.throws(() => parseChapters("0"), ChaptersParseError, "0 â†’ refus");
assert.throws(() => parseChapters("-1"), ChaptersParseError, "-1 â†’ refus");
assert.throws(
  () => parseChapters("1,abc"),
  (err) => {
    assert.ok(err instanceof ChaptersParseError);
    assert.deepEqual(err.entries, ["abc"], "l'entrÃ©e fautive est nommÃ©e");
    return true;
  },
  "1,abc â†’ refus, la portÃ©e n'est jamais rÃ©duite silencieusement Ã  [1]",
);
for (const raw of [",,", " , ", "1,,2", "1,"]) {
  assert.throws(
    () => parseChapters(raw),
    ChaptersParseError,
    `${JSON.stringify(raw)} â†’ entrÃ©e vide refusÃ©e, jamais un run complet`,
  );
}

// --- BF-08 : lancer avec les options affichÃ©es vs refaire l'original ---------
const displayedParams = { force: true, only_chapters: [2], prepass: { chapters: 20 } };
const launch = createJobRequest("w1", { stage: "translate", params: displayedParams });
assert.equal(launch.path, "/works/w1/jobs");
assert.deepEqual(
  JSON.parse(String(launch.options.body)).params,
  displayedParams,
  "Lancer envoie exactement les options affichÃ©es",
);
const rerun = jobActionRequest({ jobId: 42, action: "rerun", force: false });
assert.equal(rerun.path, "/jobs/42/rerun");
assert.deepEqual(JSON.parse(String(rerun.options.body)), {
  force: false,
  stop_active: false,
  stop_job_ids: null,
});
assert.equal(
  "params" in JSON.parse(String(rerun.options.body)),
  false,
  "Refaire ne substitue pas les options affichÃ©es aux paramÃ¨tres du job d'origine",
);

// --- BF-13 : recommandation Â« que faire maintenant Â» --------------------------
const work = (chapterStatus) => ({
  archived_at: null,
  active_jobs: 0,
  bible_version: 1,
  chapter_status: chapterStatus,
});

assert.equal(
  nextStepFor(work({ ingested: 1, translated: 2 }))?.key,
  "dashboard.next.translate_step",
  "run partiel â†’ la traduction reste la prochaine Ã©tape, pas l'export",
);
assert.equal(
  nextStepFor(work({ ingested: 3 }))?.key,
  "dashboard.next.translate_step",
);
assert.equal(
  nextStepFor(work({ translated: 2 }))?.key,
  "dashboard.next.export_step",
  "tout est traduit â†’ l'export",
);
assert.equal(
  nextStepFor(work({ stale: 1, ingested: 5 }))?.key,
  "dashboard.next.stale",
  "les prioritÃ©s stale/flag sont conservÃ©es",
);

// --- W6 detail : jauges globale + tache, repli legacy ------------------------
const detailed = progressView({
  phase: "traduction",
  current: 2,
  total: 4,
  message: "chapitre 2",
  overall: { current: 20, total: 40, unit: "segments", label: "translate" },
  task: { current: 1, total: 3, unit: "windows", label: "translation" },
});
assert.equal(detailed.overall?.count, "20/40", "jauge globale : compteur");
assert.equal(detailed.overall?.ratio, 0.5, "jauge globale : ratio");
assert.equal(
  detailed.overall?.labelKey,
  "work.progress.stage.translate",
  "jauge globale : libelle d'etape traduit",
);
assert.equal(
  detailed.overall?.unitKey,
  "work.progress.unit.segments",
  "jauge globale : unite traduite",
);
assert.equal(detailed.task?.count, "1/3", "jauge de tache : compteur");
assert.equal(
  detailed.task?.labelKey,
  "work.progress.task.translation",
  "jauge de tache : libelle traduit",
);
assert.equal(detailed.task?.unitKey, "work.progress.unit.windows", "jauge de tache : unite");

const qa = progressView({
  phase: "qa",
  current: 1,
  total: 2,
  overall: { current: 5, total: 10, unit: "segments", label: "translate" },
  task: { current: 2, total: 3, unit: "windows", label: "qa" },
});
assert.equal(qa.task?.labelKey, "work.progress.task.qa", "jauge QA : libelle traduit");

const unknown = progressView({
  phase: "custom",
  current: 0,
  total: 0,
  overall: { current: 1, total: 2, unit: "mystery", label: "future" },
});
assert.equal(unknown.overall?.labelKey, null, "libelle inconnu : pas de cle");
assert.equal(unknown.overall?.labelText, "future", "libelle inconnu : texte brut conserve");
assert.equal(unknown.overall?.unitKey, null, "unite inconnue : pas de cle");
assert.equal(unknown.overall?.unitText, "mystery", "unite inconnue : texte brut conserve");

const legacy = progressView({ phase: "map", current: 1, total: 2, message: "chapitre 1" });
assert.equal(legacy.overall, null, "payload legacy : pas de jauge globale");
assert.equal(legacy.task, null, "payload legacy : pas de jauge de tache");
assert.equal(legacy.legacy.count, "1/2", "payload legacy : compteur conserve");
assert.equal(legacy.legacy.ratio, 0.5, "payload legacy : ratio conserve");
assert.equal(legacy.legacy.phase, "map", "payload legacy : phase conservee");
assert.equal(legacy.legacy.message, "chapitre 1", "payload legacy : message conserve");

// --- Prerequis consultatifs de lancement (avertissement seul, jamais un blocage)
const emptyWork = { chapter_count: 0, chapter_status: {}, bible_version: null };
const prereqKeys = (stage, work) =>
  unmetStagePrerequisites(stage, work).map((prerequisite) => prerequisite.key);

assert.deepEqual(
  prereqKeys("prepass", emptyWork),
  ["work.prereq.ingested"],
  "pre-passe : aucun chapitre ingere -> prerequis manquant",
);
assert.deepEqual(
  prereqKeys("prepass", { ...emptyWork, chapter_status: { ingested: 1 } }),
  [],
  "pre-passe : un chapitre ingere suffit",
);
assert.deepEqual(
  prereqKeys("translate", { ...emptyWork, chapter_status: { ingested: 2 } }),
  ["work.prereq.bible"],
  "traduction : chapitres ingeres mais pas de bible -> prerequis bible manquant",
);
assert.deepEqual(
  prereqKeys("translate", { ...emptyWork, bible_version: 1 }),
  ["work.prereq.ingested"],
  "traduction : bible presente mais aucun chapitre ingere -> prerequis ingestion manquant",
);
assert.deepEqual(
  prereqKeys("translate", { chapter_count: 2, chapter_status: { ingested: 2 }, bible_version: 1 }),
  [],
  "traduction : bible et chapitres ingeres -> aucun prerequis manquant",
);
for (const stage of ["audit", "export"]) {
  assert.deepEqual(
    prereqKeys(stage, { ...emptyWork, chapter_status: { ingested: 3 } }),
    ["work.prereq.translated"],
    `${stage} : aucun chapitre traduit -> prerequis traduction manquant`,
  );
  assert.deepEqual(
    prereqKeys(stage, { ...emptyWork, chapter_status: { translated: 1 } }),
    [],
    `${stage} : un chapitre traduit suffit`,
  );
  assert.deepEqual(
    prereqKeys(stage, { ...emptyWork, chapter_status: { flagged: 1 } }),
    [],
    `${stage} : un chapitre signale reste un chapitre traduit`,
  );
}
assert.deepEqual(
  prereqKeys("pipeline", emptyWork),
  ["work.prereq.ingestion_done"],
  "pipeline complet : aucune ingestion -> prerequis manquant",
);
assert.deepEqual(
  prereqKeys("pipeline", { chapter_count: 2, chapter_status: { translated: 2 }, bible_version: 2 }),
  [],
  "pipeline complet : des chapitres existent, l'ingestion est faite",
);
assert.deepEqual(stagePrerequisites("ingest", emptyWork), [], "ingestion : aucun prerequis");
assert.deepEqual(
  prereqKeys("unknown", emptyWork),
  [],
  "etape inconnue : aucun prerequis, jamais de blocage",
);

// Donnees absentes ou partielles : inconnu, jamais un faux avertissement.
assert.deepEqual(prereqKeys("prepass", {}), [], "statut de chapitres absent -> pas d'avertissement");
assert.deepEqual(prereqKeys("prepass", null), [], "donnees absentes -> pas d'avertissement");
assert.deepEqual(
  prereqKeys("translate", { bible_version: null }),
  ["work.prereq.bible"],
  "statut absent mais bible explicitement absente -> seul le prerequis connu manque",
);
assert.deepEqual(
  prereqKeys("audit", { chapter_status: null }),
  [],
  "statut de chapitres null -> pas d'avertissement",
);
assert.deepEqual(prereqKeys("pipeline", {}), [], "nombre de chapitres absent -> pas d'avertissement");
assert.deepEqual(
  prereqKeys("pipeline", { chapter_count: Number.NaN }),
  [],
  "nombre de chapitres invalide -> pas d'avertissement",
);

console.log("[ok] parseChapters (BF-14), jobRequests (BF-08), nextStepFor (BF-13) et stagePrerequisites");
