/** Tests des fonctions pures de la webui (bug fixes BF-13/BF-14).
 *
 * Exécuté par `npm run test:pure` (`node --experimental-strip-types`) : pas de
 * framework, les modules sources sont importés directement — le comportement
 * testé est celui du code livré.
 */

import assert from "node:assert/strict";
import { ChaptersParseError, parseChapters } from "../src/pages/chapters.ts";
import { createJobRequest, jobActionRequest } from "../src/pages/jobRequests.ts";
import { nextStepFor } from "../src/pages/nextStep.ts";
import { probeMeasure, probeVerdictTone } from "../src/pages/probeReports.ts";
import { progressView } from "../src/pages/jobProgress.ts";

// --- V-10b : affichage des rapports de sondes --------------------------------
assert.equal(probeVerdictTone("ok"), "ok", "verdict ok -> ton ok");
assert.equal(probeVerdictTone("alert"), "danger", "verdict alert -> ton danger");
assert.equal(probeVerdictTone("skipped"), "neutral", "verdict skipped -> ton neutre");
assert.equal(probeMeasure(0.25, 0.1), "0.250 / 0.100", "valeur et seuil formates");
assert.equal(probeMeasure(3, 2), "3 / 2", "entiers sans decimales");
assert.equal(probeMeasure(null, null), "- / -", "absence de mesure -> tiret");

// --- BF-14 : parsing **strict** du filtre « chapitres » -----------------------
assert.equal(parseChapters(""), undefined, "saisie vide → aucun filtre");
assert.equal(parseChapters("   "), undefined, "saisie blanche → aucun filtre");
assert.deepEqual(parseChapters("1,2,5"), [1, 2, 5], "liste valide");
assert.deepEqual(parseChapters(" 1 , 2 "), [1, 2], "espaces tolérés");

// Toute entrée invalide **bloque** le lancement : jamais silencieusement
// transformée en absence de filtre (un run complet et son coût LLM).
assert.throws(() => parseChapters("abc"), ChaptersParseError, "abc → refus");
assert.throws(() => parseChapters("0"), ChaptersParseError, "0 → refus");
assert.throws(() => parseChapters("-1"), ChaptersParseError, "-1 → refus");
assert.throws(
  () => parseChapters("1,abc"),
  (err) => {
    assert.ok(err instanceof ChaptersParseError);
    assert.deepEqual(err.entries, ["abc"], "l'entrée fautive est nommée");
    return true;
  },
  "1,abc → refus, la portée n'est jamais réduite silencieusement à [1]",
);
for (const raw of [",,", " , ", "1,,2", "1,"]) {
  assert.throws(
    () => parseChapters(raw),
    ChaptersParseError,
    `${JSON.stringify(raw)} → entrée vide refusée, jamais un run complet`,
  );
}

// --- BF-08 : lancer avec les options affichées vs refaire l'original ---------
const displayedParams = { force: true, only_chapters: [2], prepass: { chapters: 20 } };
const launch = createJobRequest("w1", { stage: "translate", params: displayedParams });
assert.equal(launch.path, "/works/w1/jobs");
assert.deepEqual(
  JSON.parse(String(launch.options.body)).params,
  displayedParams,
  "Lancer envoie exactement les options affichées",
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
  "Refaire ne substitue pas les options affichées aux paramètres du job d'origine",
);

// --- BF-13 : recommandation « que faire maintenant » --------------------------
const work = (chapterStatus) => ({
  archived_at: null,
  active_jobs: 0,
  bible_version: 1,
  chapter_status: chapterStatus,
});

assert.equal(
  nextStepFor(work({ ingested: 1, translated: 2 }))?.key,
  "dashboard.next.translate_step",
  "run partiel → la traduction reste la prochaine étape, pas l'export",
);
assert.equal(
  nextStepFor(work({ ingested: 3 }))?.key,
  "dashboard.next.translate_step",
);
assert.equal(
  nextStepFor(work({ translated: 2 }))?.key,
  "dashboard.next.export_step",
  "tout est traduit → l'export",
);
assert.equal(
  nextStepFor(work({ stale: 1, ingested: 5 }))?.key,
  "dashboard.next.stale",
  "les priorités stale/flag sont conservées",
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

console.log(
  "parseChapters (BF-14), jobRequests (BF-08), nextStepFor (BF-13) et progressView (W6)",
);
