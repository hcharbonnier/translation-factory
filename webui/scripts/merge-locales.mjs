/**
 * Merge UI bundle parts.
 *
 * Sources are `locales/parts/<part>.<locale>.json` files; the merge produces
 * one file per locale (`locales/<locale>.json`), imported by the front and
 * translated by the backend on demand.
 *
 * Only English is shipped and required. Other locales are generated at runtime
 * by `POST /api/locales` and never come from bundled parts.
 *
 * Checks (failure if an invariant is broken):
 *   - a key may only be defined by a single part;
 *   - every `help` link of a string points to an existing help topic.
 *
 * Usage: `node scripts/merge-locales.mjs [--check]`
 */

import { readdir, readFile, writeFile } from "node:fs/promises";
import { existsSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const localesDir = resolve(here, "../../locales");
const partsDir = join(localesDir, "parts");

const LOCALES = ["en"];

/** Noms de langue par défaut (utilisés quand la partie ne les fournit pas). */
const LOCALE_LABELS = {
  en: "English",
  fr: "Français",
  de: "Deutsch",
  es: "Español",
  it: "Italiano",
  ja: "日本語",
  ko: "한국어",
  nl: "Nederlands",
  pt: "Português",
  ru: "Русский",
  zh: "中文",
};

async function readJson(path) {
  return JSON.parse(await readFile(path, "utf8"));
}

async function listParts(locale) {
  if (!existsSync(partsDir)) return [];
  const names = await readdir(partsDir);
  return names.filter((name) => name.endsWith(`.${locale}.json`)).sort();
}

function mergeSection(parts, section, locale, errors) {
  const merged = {};
  for (const part of parts) {
    const section_data = part[section] ?? {};
    for (const [key, value] of Object.entries(section_data)) {
      if (key in merged) {
        errors.push(`clé dupliquée dans « ${section} » : ${key} (${locale})`);
        continue;
      }
      merged[key] = value;
    }
  }
  return merged;
}

async function buildLocale(locale, errors) {
  const files = await listParts(locale);
  const parts = [];
  for (const name of files) {
    parts.push(await readJson(join(partsDir, name)));
  }
  const strings = mergeSection(parts, "strings", locale, errors);
  const labels = mergeSection(parts, "labels", locale, errors);
  const help = mergeSection(parts, "help", locale, errors);

  // Libellé de la langue : fourni par une partie (`meta.label`) sinon table.
  let label = LOCALE_LABELS[locale] ?? locale;
  for (const part of parts) {
    if (part.meta?.label) label = part.meta.label;
  }

  return {
    locale,
    label,
    source_locale: "",
    generated_at: "",
    generator: "source",
    strings,
    labels,
    help,
  };
}

async function writeBundle(bundle) {
  const path = join(localesDir, `${bundle.locale}.json`);
  // En-tête stable : on ne réécrit pas le fichier si le contenu n'a pas bougé
  // (évite un diff horodaté à chaque fusion).
  if (existsSync(path)) {
    const current = await readJson(path);
    const same =
      JSON.stringify(current.strings) === JSON.stringify(bundle.strings) &&
      JSON.stringify(current.labels) === JSON.stringify(bundle.labels) &&
      JSON.stringify(current.help) === JSON.stringify(bundle.help);
    if (same) {
      return { path, changed: false };
    }
  }
  bundle.generated_at = new Date().toISOString();
  await writeFile(path, `${JSON.stringify(bundle, null, 2)}\n`, "utf8");
  return { path, changed: true };
}

async function main() {
  const checkOnly = process.argv.includes("--check");
  const errors = [];

  const bundles = {};
  for (const locale of LOCALES) {
    bundles[locale] = await buildLocale(locale, errors);
  }

  // Liens d'aide : toute chaîne liée doit pointer un sujet existant.
  for (const locale of LOCALES) {
    const bundle = bundles[locale];
    for (const [key, entry] of Object.entries(bundle.strings)) {
      if (entry.help && !(entry.help in bundle.help)) {
        errors.push(`lien d'aide inconnu — ${locale} / ${key} → ${entry.help}`);
      }
    }
  }

  if (errors.length > 0) {
    console.error("✗ fusion des bundles impossible :");
    for (const error of errors) console.error(`  - ${error}`);
    process.exit(1);
  }

  const stats = LOCALES.map(
    (locale) =>
      `${locale}: ${Object.keys(bundles[locale].strings).length} chaînes, ` +
      `${Object.keys(bundles[locale].labels).length} libellés, ` +
      `${Object.keys(bundles[locale].help).length} sujets d'aide`,
  );
  console.log(`✓ bundles : ${stats.join(" | ")}`);

  if (checkOnly) {
    // En mode contrôle, on vérifie que les fichiers fusionnés sont à jour.
    for (const locale of LOCALES) {
      const path = join(localesDir, `${locale}.json`);
      if (!existsSync(path)) {
        console.error(`✗ ${path} absent (lancez « npm run i18n:bundle »)`);
        process.exit(1);
      }
      const onDisk = await readJson(path);
      const fresh = bundles[locale];
      if (
        JSON.stringify(onDisk.strings) !== JSON.stringify(fresh.strings) ||
        JSON.stringify(onDisk.labels) !== JSON.stringify(fresh.labels) ||
        JSON.stringify(onDisk.help) !== JSON.stringify(fresh.help)
      ) {
        console.error(`✗ ${path} périmé (lancez « npm run i18n:bundle »)`);
        process.exit(1);
      }
    }
    console.log("✓ bundles fusionnés à jour");
    return;
  }

  for (const locale of LOCALES) {
    const { path, changed } = await writeBundle(bundles[locale]);
    console.log(`${changed ? "↻" : "="} ${path}`);
  }
}

await main();
