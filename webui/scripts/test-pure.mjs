/** Tests des fonctions pures de la webui (bug fixes BF-13/BF-14).
 *
 * ExÃ©cutÃ© par `npm run test:pure` (`node --experimental-strip-types`) : pas de
 * framework, les modules sources sont importÃ©s directement â€” le comportement
 * testÃ© est celui du code livrÃ©.
 */

import assert from "node:assert/strict";
import { ChaptersParseError, parseChapters } from "../src/pages/chapters.ts";
import { createJobRequest, jobActionRequest } from "../src/pages/jobRequests.ts";
import {
  DEFAULT_NAME_POLICY,
  namePolicyChanged,
  namePolicyDraft,
  namePolicyInherited,
  namePolicyPayload,
} from "../src/pages/namePolicy.ts";
import { nextStepFor } from "../src/pages/nextStep.ts";
import {
  modelFormPayload,
  reasoningCompatibility,
  reasoningGuardBlocks,
  roleReasoningFromRole,
  roleReasoningImpactParams,
  roleReasoningPayload,
} from "../src/pages/modelReasoning.ts";
import { probeMeasure, probeVerdictTone } from "../src/pages/probeReports.ts";
import {
  computeEta,
  etaSampleFromProgress,
  etaStartTime,
  formatEtaParts,
} from "../src/pages/jobEta.ts";
import { progressView } from "../src/pages/jobProgress.ts";
import {
  stagePrerequisites,
  unmetStagePrerequisites,
} from "../src/pages/stagePrerequisites.ts";
import { entityLabelParts, entityOptionLabel } from "../src/pages/entityLabel.ts";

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

// --- ETA : estimation pure pilotee par des echantillons horodates -------------
const etaSample = (seconds, current, total = 10, stage = "translate") => ({
  at: seconds * 1000,
  current,
  total,
  stage,
});

assert.equal(computeEta([], 0).remainingMs, null, "0 echantillon -> pas d'estimation");
assert.equal(
  computeEta([etaSample(0, 0)], 1000).remainingMs,
  null,
  "1 echantillon -> pas d'estimation",
);

const stable = computeEta([etaSample(0, 0), etaSample(1, 2)], 1000);
assert.equal(stable.remainingMs, 4000, "rythme stable : 2 unites/s, 8 restantes -> 4 s");
assert.equal(stable.msPerUnit, 500, "duree par unite : 500 ms");

const early = computeEta([etaSample(0, 0), etaSample(1, 1), etaSample(2, 2)], 2000);
assert.equal(early.remainingMs, 8000, "avant acceleration : 1 unite/s, 8 restantes -> 8 s");
const accelerated = computeEta(
  [
    etaSample(0, 0),
    etaSample(1, 1),
    etaSample(2, 2),
    etaSample(3, 5),
    etaSample(4, 8),
    etaSample(5, 11),
  ],
  5000,
);
assert.ok(
  accelerated.remainingMs !== null && accelerated.remainingMs < 1000,
  "apres acceleration, l'estimation se met a jour au rythme recent",
);

const totalReset = computeEta(
  [etaSample(0, 0, 10), etaSample(1, 2, 10), etaSample(2, 3, 20)],
  2000,
);
assert.equal(totalReset.remainingMs, null, "changement de total -> reinitialisation");
const stageReset = computeEta(
  [etaSample(0, 0, 10, "a"), etaSample(1, 2, 10, "a"), etaSample(2, 3, 10, "b")],
  2000,
);
assert.equal(stageReset.remainingMs, null, "changement d'etape -> reinitialisation");
const afterReset = computeEta(
  [
    etaSample(0, 0, 10, "a"),
    etaSample(1, 2, 10, "a"),
    etaSample(2, 3, 20, "b"),
    etaSample(3, 5, 20, "b"),
  ],
  3000,
);
assert.equal(afterReset.remainingMs, 7500, "apres reinitialisation, le nouveau rythme s'applique");

assert.equal(
  computeEta([etaSample(0, 2), etaSample(1, 0)], 1000).remainingMs,
  null,
  "compteur non monotone -> pas d'estimation",
);
const nonMonotonic = computeEta(
  [etaSample(0, 0), etaSample(1, 4), etaSample(2, 1), etaSample(3, 6)],
  3000,
);
assert.ok(
  nonMonotonic.remainingMs !== null && nonMonotonic.remainingMs > 0,
  "un echantillon non monotone est ignore, pas transforme en rythme negatif",
);

assert.equal(
  computeEta([etaSample(0, 10), etaSample(1, 10)], 1000).remainingMs,
  0,
  "total atteint -> 0 ms restant",
);
assert.equal(
  computeEta([etaSample(0, 0), etaSample(1, 0.001)], 1000, { maxRemainingMs: 60_000 })
    .remainingMs,
  60_000,
  "duree absurde -> bornee",
);
assert.equal(
  computeEta([etaSample(0, 0), etaSample(1, 2)], 1000, { maxRemainingMs: -500 })
    .remainingMs,
  0,
  "borne negative -> 0, jamais une duree negative",
);
assert.equal(
  computeEta([etaSample(0, 0), etaSample(1, 2)], 1000, { maxRemainingMs: Number.NaN })
    .remainingMs,
  4000,
  "borne NaN -> borne par defaut, pas de NaN propage",
);
assert.equal(
  computeEta([etaSample(0, 0), etaSample(1, 2)], 1000, { windowSize: Number.NaN })
    .remainingMs,
  4000,
  "taille de fenetre NaN -> valeur par defaut",
);
assert.equal(
  computeEta([etaSample(0, 0), etaSample(1, 2)], 60_000).remainingMs,
  null,
  "echantillons hors fenetre -> plus d'estimation",
);

// Cadence longue (un chapitre toutes les minutes) : la fenetre adaptative garde
// tout l'historique de l'etape au lieu de jeter le point precedent apres 45 s.
const longCadence = computeEta(
  [etaSample(0, 0), etaSample(120, 2), etaSample(240, 4)],
  240_000,
  { adaptiveWindow: true },
);
assert.equal(
  longCadence.remainingMs,
  360_000,
  "cadence > 45 s : 2 unites/120 s, 6 restantes -> 6 min",
);
assert.equal(longCadence.msPerUnit, 60_000, "cadence longue : duree par unite");

// Un echantillon trop vieux (job bloque) n'est jamais extrapole indefiniment.
assert.equal(
  computeEta(
    [etaSample(0, 0), etaSample(120, 2)],
    120_000 + 31 * 60_000,
    { adaptiveWindow: true },
  ).remainingMs,
  null,
  "echantillon adaptatif trop vieux -> pas d'estimation",
);

// Une cadence deja longue repousse la limite : une longue fin de chapitre n'est
// pas declaree perimee alors que le job progresse encore normalement.
const longChapterAge = computeEta(
  [etaSample(0, 0), etaSample(1800, 2)],
  1800_000 + 40 * 60_000,
  { adaptiveWindow: true },
);
assert.ok(
  longChapterAge.remainingMs !== null && longChapterAge.remainingMs > 0,
  "cadence de 30 min : l'echantillon n'est pas perime dans le chapitre suivant",
);

// Ancre de demarrage : un seul echantillon posterieur au debut du job suffit.
const anchoredStart = computeEta([etaSample(10, 2)], 10_000, {
  adaptiveWindow: true,
  anchor: etaSample(0, 0),
});
assert.equal(
  anchoredStart.remainingMs,
  40_000,
  "un echantillon + ancre de demarrage : 2 unites/10 s, 8 restantes -> 40 s",
);
assert.equal(anchoredStart.msPerUnit, 5_000, "ancre de demarrage : duree par unite");

// Une ancre d'une autre etape est ignoree ; l'estimation repart de l'etape neuve.
const staleAnchor = computeEta(
  [etaSample(0, 0, 10, "a"), etaSample(1, 2, 10, "a"), etaSample(2, 3, 10, "b")],
  2000,
  { adaptiveWindow: true, anchor: etaSample(0, 0, 10, "a") },
);
assert.equal(staleAnchor.remainingMs, null, "ancre d'etape perimee + une seule mesure -> pas d'estimation");
const newStage = computeEta(
  [
    etaSample(0, 0, 10, "a"),
    etaSample(1, 2, 10, "a"),
    etaSample(2, 3, 10, "b"),
    etaSample(3, 5, 10, "b"),
  ],
  3000,
  { adaptiveWindow: true, anchor: etaSample(0, 0, 10, "a") },
);
assert.equal(newStage.remainingMs, 2500, "nouvelle etape : 2 unites/s, 5 restantes -> 2.5 s");

// Une ancre dont le total ne correspond pas est ignoree, jamais combinee.
const mismatchedAnchor = computeEta(
  [etaSample(0, 2, 10), etaSample(1, 4, 10)],
  1000,
  { adaptiveWindow: true, anchor: etaSample(0, 0, 20) },
);
assert.equal(mismatchedAnchor.remainingMs, 3000, "ancre de total different ignoree");

// --- ETA : parsing de l'ancre de demarrage ------------------------------------
// Une valeur ISO sans fuseau est UTC par convention du projet (jamais l'heure
// locale du navigateur) ; une valeur invalide desactive simplement l'ancre.
assert.equal(
  etaStartTime("2026-01-01T00:00:00"),
  Date.UTC(2026, 0, 1, 0, 0, 0),
  "ISO sans fuseau -> interprete comme UTC",
);
assert.equal(
  etaStartTime("2026-01-01T00:00:00.250"),
  Date.UTC(2026, 0, 1, 0, 0, 0, 250),
  "ISO sans fuseau avec millisecondes -> UTC",
);
assert.equal(
  etaStartTime("2026-01-01T00:00:00+02:00"),
  Date.UTC(2025, 11, 31, 22, 0, 0),
  "ISO avec fuseau -> offset respecte",
);
assert.equal(etaStartTime("not-a-date"), null, "date invalide -> pas d'ancre");
assert.equal(etaStartTime(""), null, "date vide -> pas d'ancre");
assert.equal(etaStartTime(null), null, "date absente -> pas d'ancre");

const structuredSample = etaSampleFromProgress(
  {
    phase: "translate",
    current: 1,
    total: 5,
    overall: { current: 2, total: 10, label: "translate" },
  },
  42,
);
assert.deepEqual(
  structuredSample,
  { at: 42, current: 2, total: 10, stage: "overall:translate" },
  "jauge globale prioritaire",
);
assert.deepEqual(
  etaSampleFromProgress({ phase: "parsing", current: 1, total: 5 }, 7),
  { at: 7, current: 1, total: 5, stage: "legacy:parsing" },
  "repli legacy quand overall est absent",
);
assert.equal(
  etaSampleFromProgress({ phase: "parsing", current: 1 }, 0),
  null,
  "sans total, pas d'echantillon",
);

assert.deepEqual(formatEtaParts(30_000), {
  key: "work.eta.unit.seconds",
  params: { count: 30 },
});
assert.deepEqual(formatEtaParts(12 * 60_000), {
  key: "work.eta.unit.minutes",
  params: { count: 12 },
});
assert.deepEqual(formatEtaParts(90 * 60_000), {
  key: "work.eta.unit.hours_minutes",
  params: { hours: 1, minutes: 30 },
});
assert.deepEqual(formatEtaParts(3599 * 1000), {
  key: "work.eta.unit.hours",
  params: { count: 1 },
});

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

// --- Garde de borne du raisonnement -------------------------------------------
assert.equal(
  reasoningCompatibility({ type: "budget_tokens", min: 1024, max: 8192 }).status,
  "compatible",
  "budget_tokens : borne dure",
);
assert.equal(
  reasoningCompatibility({ type: "budget_tokens" }).hard_bound,
  true,
  "budget_tokens : hard_bound",
);
assert.equal(
  reasoningCompatibility({ type: "budget_tokens", mandatory: true }).can_disable,
  false,
  "budget_tokens mandatory : borne dure mais kill-switch ignore",
);
assert.equal(
  reasoningCompatibility({ type: "effort" }).can_disable,
  true,
  "effort : kill-switch disponible",
);
assert.equal(
  reasoningCompatibility({ type: "effort", mandatory: true }).can_disable,
  false,
  "effort mandatory : borne indicative mais kill-switch ignore",
);
assert.equal(
  reasoningCompatibility({ type: "effort", values: ["low", "high"] }).status,
  "indicative",
  "effort : borne indicative, pas un plafond dur",
);
assert.equal(
  reasoningCompatibility({ type: "toggle" }).status,
  "compatible",
  "toggle qui honore le kill-switch : compatible",
);
assert.equal(
  reasoningCompatibility({ type: "toggle", mandatory: true }).status,
  "incompatible",
  "toggle mandatory : incompatible",
);
assert.equal(
  reasoningCompatibility({ type: "toggle", can_disable: false }).reason,
  "reasoning_mandatory",
  "toggle can_disable=false : raisonnement impose",
);
assert.equal(
  reasoningCompatibility({ type: "toggle", disable: false }).reason,
  "reasoning_mandatory",
  "toggle disable=false : raisonnement impose",
);
assert.equal(
  reasoningCompatibility({ type: "toggle", mandatory: "true" }).status,
  "incompatible",
  "mandatory truthy (chaine) : incompatible, pas de faux compatible",
);
assert.equal(
  reasoningCompatibility({ type: "toggle", mandatory: true, can_disable: true }).status,
  "incompatible",
  "champs contradictoires : le risque publie gagne",
);
assert.equal(reasoningCompatibility(null).status, "incompatible", "profil absent : incompatible");
assert.equal(reasoningCompatibility(null).reason, "unknown", "profil absent : unknown");

const unknownCompat = reasoningCompatibility(null);
const reasoningOn = { thinking: "on", reasoning_effort: "", reasoning_budget: "" };
const reasoningOff = { thinking: "off", reasoning_effort: "", reasoning_budget: "" };
assert.equal(
  reasoningGuardBlocks(unknownCompat, reasoningOn),
  true,
  "profil inconnu + raisonnement demande : sauvegarde bloquee",
);
assert.equal(
  reasoningGuardBlocks(unknownCompat, reasoningOff),
  false,
  "profil inconnu + pensee coupee : sauvegarde autorisee",
);
assert.equal(
  reasoningGuardBlocks(reasoningCompatibility({ type: "toggle", mandatory: true }), reasoningOff),
  true,
  "raisonnement impose : thinking off ne debloque pas",
);
assert.equal(
  reasoningGuardBlocks(reasoningCompatibility({ type: "effort" }), reasoningOn),
  false,
  "effort : autorise (indicatif), pas bloque",
);

// --- Politique de traduction des noms ------------------------------------------
assert.deepEqual(
  namePolicyDraft(undefined),
  DEFAULT_NAME_POLICY,
  "absence de politique -> auto partout (oeuvres existantes inchangees)",
);
assert.deepEqual(
  namePolicyPayload({ characters: "keep", organizations: "translate", places: "auto" }),
  { characters: "keep", organizations: "translate", places: "auto" },
  "le PUT ne porte que les trois categories",
);
assert.deepEqual(
  namePolicyPayload(namePolicyDraft({
    characters: "meaningful",
    organizations: "auto",
    places: "keep",
    origin: "w0",
    origin_title: "Tome 0",
  })),
  { characters: "meaningful", organizations: "auto", places: "keep" },
  "la provenance heritee n'est jamais renvoyee au serveur",
);
assert.equal(
  namePolicyInherited({ characters: "auto", organizations: "auto", places: "auto", origin: "w0", origin_title: null }),
  true,
  "une origine non nulle signale un heritage",
);
assert.equal(namePolicyChanged(DEFAULT_NAME_POLICY, undefined), false, "rien a enregistrer au depart");
assert.equal(
  namePolicyChanged({ ...DEFAULT_NAME_POLICY, places: "keep" }, undefined),
  true,
  "un choix local active l'enregistrement",
);

// --- Etiquette d'entite : forme source + traduction courante non validee ---
const noDecision = { canonical_form: "Lin", current_decision: null };
assert.deepEqual(
  entityLabelParts(noDecision),
  { original: "Lin", target: null, same: false },
  "sans decision : la forme source seule",
);
assert.equal(entityOptionLabel(noDecision), "Lin", "option sans decision : forme source seule");

const decision = (target, auteur = "namer", version = 3) => ({
  version,
  target_form: target,
  strategie: null,
  justification: null,
  valid_from_chapter: null,
  valid_to_chapter: null,
  auteur,
  created_at: null,
});

const translated = { canonical_form: "Lin", current_decision: decision("Lin Xuan") };
assert.deepEqual(
  entityLabelParts(translated),
  { original: "Lin", target: "Lin Xuan", same: false },
  "decision courante : original et traduction",
);
assert.equal(
  entityOptionLabel(translated),
  "Lin (Lin Xuan)",
  "option : original et traduction courante",
);
for (const auteur of ["namer", "council", "human"]) {
  assert.equal(
    entityLabelParts({ canonical_form: "Lin", current_decision: decision("Lin Xuan", auteur) })
      .target,
    "Lin Xuan",
    `la traduction reste affichee pour l'auteur ${auteur}`,
  );
}

const identical = { canonical_form: "Lin", current_decision: decision("Lin") };
assert.deepEqual(
  entityLabelParts(identical),
  { original: "Lin", target: "Lin", same: true },
  "traduction identique : marquee comme conservee",
);
assert.equal(entityOptionLabel(identical), "Lin", "option identique : pas de doublon");

assert.equal(
  entityLabelParts({ canonical_form: "Lin", current_decision: decision("") }).target,
  null,
  "forme cible vide : traitee comme absente",
);

console.log("[ok] parseChapters (BF-14), jobRequests (BF-08), nextStepFor (BF-13), stagePrerequisites, politique de noms, etiquette d'entite et leviers de raisonnement du role");
