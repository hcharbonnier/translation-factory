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
import {
  modelFormPayload,
  roleReasoningFromRole,
  roleReasoningImpactParams,
  roleReasoningPayload,
} from "../src/pages/modelReasoning.ts";
import { probeMeasure, probeVerdictTone } from "../src/pages/probeReports.ts";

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

// --- 0030 : leviers de raisonnement portes par le ROLE ----------------------
// Le formulaire de role expose thinking/effort/budget ; le dialogue de modele
// n'en porte aucun (le profil publie reste en lecture seule).
assert.deepEqual(
  roleReasoningFromRole({ thinking: null, reasoning_effort: null, reasoning_budget: null }),
  { thinking: "inherit", reasoning_effort: "", reasoning_budget: "" },
  "un role sans reglage affiche « heriter »",
);
assert.deepEqual(
  roleReasoningPayload({ thinking: "on", reasoning_effort: " high ", reasoning_budget: "8192" }, "effort"),
  { thinking: true, reasoning_effort: "high", reasoning_budget: null },
  "profil effort : l'effort est transmis, le budget retire",
);
assert.deepEqual(
  roleReasoningPayload({ thinking: "on", reasoning_effort: "", reasoning_budget: "8192" }, "budget_tokens"),
  { thinking: true, reasoning_effort: null, reasoning_budget: 8192 },
  "profil budget : le budget est transmis, l'effort retire",
);
assert.deepEqual(
  roleReasoningPayload({ thinking: "on", reasoning_effort: "high", reasoning_budget: "8192" }, "toggle"),
  { thinking: true, reasoning_effort: null, reasoning_budget: null },
  "profil toggle : aucun levier",
);
assert.deepEqual(
  roleReasoningPayload({ thinking: "off", reasoning_effort: "high", reasoning_budget: "8192" }, "effort"),
  { thinking: false, reasoning_effort: null, reasoning_budget: null },
  "off retire effort et budget (kill-switch)",
);
assert.deepEqual(
  roleReasoningImpactParams({ thinking: "inherit", reasoning_effort: "", reasoning_budget: "" }, null),
  {
    clear_thinking: "true",
    clear_reasoning_effort: "true",
    clear_reasoning_budget: "true",
  },
  "champs vides : l'apercu projette le retrait",
);
const modelBody = modelFormPayload({
  model_name: "m/one",
  context_window: 1000,
  supports_structured_output: true,
});
assert.deepEqual(
  Object.keys(modelBody).sort(),
  ["context_window", "model_name", "source", "supports_structured_output"],
  "le dialogue de modele ne porte plus thinking/effort/budget",
);
for (const forbidden of ["thinking", "reasoning_effort", "reasoning_budget"]) {
  assert.equal(forbidden in modelBody, false, `le modele n'envoie pas ${forbidden}`);
}

console.log("✓ parseChapters (BF-14), jobRequests (BF-08) et nextStepFor (BF-13)");
