# Checklist — Généralisation multilingue

Suivi opérationnel de l'implémentation de `docs/rapport-multilingue.md` : passer le
pipeline de « zh (s/t) → fr » à « toute langue source → toute langue cible ».
Convention : `- [ ]` à faire · `- [x]` fait · `- [~]` en cours · `- [!]` bloqué (ajouter la raison).
À mettre à jour à chaque étape terminée, avec la date. Les étapes 1→7 doivent chacune
laisser la suite de tests verte (règle de non-régression : les tests zh→fr existants
gardent la même sémantique).

## État (16/10 16:05)

- Étapes 1–7 **terminées** : 237 tests verts, mypy strict clean, ruff clean (hors 2
  SIM105 préexistants hors périmètre : `tests/integration/test_book_workflow.py:332,350`).
- Étape 6 (Export) : dispatcher de typographie par profil + EPUB piloté par
  `work.source_language`/`work.target_language` (attribut `lang`, métadonnées DC,
  libellés « Chapitre »/« Glossaire », clés JSONL `source`/`target`) — tests M5 adaptés
  + wiring test `lang`.
- Étape 7 : CLI/config faits ; `pyproject.toml`, `README.md`, `docs/architecture.md`,
  `docs/implementation-plan.md` et `AGENTS.md` (invariants n°4, n°5, n°7 + description)
  généralisés.
- Extension japonaise (16/10, post-étape 7) : profil `ja` dans `languages.py`
  (chapitres `第N話/章/回`, dialogues 「…」, résiduel kanji+kana, nomenclature
  `hepburn` via pykakasi en import paresseux), détection kana prioritaire dans
  `detect_source_language`, consigne de revue des lectures de noms propres dans le
  prompt juge de la pré-passe, suggestions honorifiques/onomatopées dans le guide de
  style. 12 nouveaux tests (détection, parser, nomenclature, résiduel). Reste hors
  code : pilote ja→fr pour calibrer `RATIO_BOUNDS` et le coût (R8).- Résiduel (hors code) : fumée bout-en-bout non-chinoise (requiert la passerelle `.env`)
  et re-pilote de coût sur une nouvelle paire (R8) — à faire avant mise à l'échelle.

## Étape 1 — Socle

- [x] `factory/languages.py` : registre de profils (`LanguageProfile` + `REGISTRY` : zh-s, zh-t, fr, en + repli « other ») — 16/10
- [x] `detect_source_language(text)` : détection par script (CJK / cyrillique / arabe / latin…), sous-détection zh-s/zh-t si CJK — 16/10
- [x] `Work.source_language` + `Work.target_language` (BCP-47) — `models/ir.py` — 16/10
- [x] Migration 0004 : ajout `target_language` (défaut `fr`) + renommage colonnes `language`→`source_language`, `canonical_zh`→`canonical_form`, `forme_zh`→`alias_form`, `traduction_fr`→`target_form` (données conservées) — 16/10
- [x] Backfill `target_language = fr` sur les œuvres déjà ingérées (historique zh→fr) — 16/10
- [x] Renommage colonnes ORM — `db/orm.py` (`works.source_language`/`target_language`, `entities`, `aliases`, `term_decisions`) — 16/10
- [x] Renommage modèles pydantic/ORM : `Entity.canonical_form`, `Alias.alias_form`, `TermDecision.target_form` — `models/bible.py` — 16/10
- [x] Renommage `ReviewVerdict.proposed_target_form`, `CouncilDecision.target_form` — `models/prepass.py` — 16/10
- [x] Renommage `TranslationItem.target` — `models/translation.py` — 16/10
- [x] Renommage `ExtractedEntity.form` — `models/prepass.py` (+ clé `form` dans `prompts/v1/extract.json`, payloads JSON de tests alignés) — 16/10
- [x] `persist.py` : aligné sur les nouveaux champs — 16/10
- [x] Références code `work.language` → `work.source_language` : `persist.py`, `evaluation/bench.py`, `cli.py` (tous les usages de l'ancienne propriété) — 16/10
- [x] mypy strict : correction du spread `dict[str, object]` dans `languages.py` (helper `_make_zh_profile` typé) + annotation de `_get_t2s()` — 16/10

> **Décision (16/10)** : renommer la colonne `language` en `source_language` (plutôt que conserver le nom + documenter). Conséquence : `Work.language` → `Work.source_language` dans l'IR, l'ORM, `persist`, `bench`, `cli` ; migration 0004 inclut le renommage (données conservées) + backfill `target_language = fr`.

## Étape 2 — Ingestion

- [x] `normalizer.py` : profil par langue ; `opencc` (traditionnel→simplifié) seulement si source = zh-t (import paresseux) — 16/10
- [x] `normalizer.py` : `_convert_fullwidth` + `_PUNCT_TABLE` (CJK) confinés au profil zh — 16/10
- [x] `normalizer.py` : suppression d'espaces multiples = attribut `space_aware` (actif zh, inactif fr/en, …) — 16/10
- [x] `normalizer.py` : NFC + unification des fins de ligne conservés (universels) — 16/10
- [x] `parser.py` : `_CHAPTER_TITLE_RE` par profil (zh inchangé ; en `Chapter N` ; fr `Chapitre N` ; générique) + `number_parser` — 16/10
- [x] `cleaner.py` : profils de nettoyage par langue (zh inchangé ; vides/génériques — URLs — pour les autres) — 16/10
- [x] `segmenter.py` : `_SYSTEM_RE` / `_POEM_HINT_RE` par profil ; défaut narration (détecteur de dialogue déjà générique — confirmé) — 16/10
- [x] `arcs.py` : `_VOLUME_RE` par profil (`get_profile(language).volume_pattern`) ; défaut = découpage par taille fixe — 16/10. Évolué le 19/10 : les frontières naturelles viennent de la couche `volume_rules` du profil (marqueurs vus par le parser → `volume_starts`), plus de devination sur les titres — 19/10
- [x] Câblage `ingestion/pipeline.py::ingest_file` : signature `(session, path, work_id, source_lang, target_lang)` ; détection si `source_lang` absent ; langue propagée à parse/clean/segment/arcs ; `target_language` stocké sur l'œuvre — 16/10
- [x] Tests : les tests zh existants passent + nouveaux tests en/fr (`test_parser.py` : `Chapter N`/`Chapitre N` + détection auto ; `test_normalizer.py` : space_aware en/zh + détection en/fr/cyrillique ; `test_arcs.py` : pas de frontière volume hors zh) — 16/10
- [x] Nouveau `tests/unit/test_languages.py` : détection par script (zh-s, zh-t, en, fr, cyrillique, vide), repli `get_profile`, profils zh-s/fr/en — 16/10

## Étape 3 — Bible / pré-passe

- [x] `nomenclature.py` : stratégie par langue source — `decide(entity, source_language)` : profil `pinyin` → comportement actuel inchangé ; profil `identity` → `target_form` = forme canonique, stratégie « identité » — 16/10
- [x] `nomenclature.py` : `pypinyin` en import paresseux (dans `_pinyin_nospace`) — 16/10
- [x] `prepass/map.py` : `SYSTEM_PROMPT` → `build_system_prompt(source, target)` (noms de profils) ; `build_map_messages` paramétré ; `map_chapter`/`map_work_batch` passent la paire depuis `work` — 16/10
- [x] `prepass/reduce.py` : prompt d'entité ambiguë générique (« œuvre narrative ») — 16/10
- [x] `prepass/style_guide.py` : prompt paramétré ; conventions chengyu/poésie/onomatopées conditionnelles (seulement si source zh) — 16/10
- [x] `prepass/review.py` : prompts juge/conseil paramétrés (« correcteur bilingue {src}–{tgt} ») — 16/10
- [x] `prepass/pipeline.py` : `build_decisions(entities, work.source_language)` — 16/10
- [x] `prompts/v1/extract.md` : générique (champ `form`, résumé « dans la langue source », expressions idiomatiques) — 16/10
- [x] Nomenclature identité testée unitairement (`test_nomenclature.py::test_identity_nomenclature_outside_zh`) — 16/10

## Étape 4 — Traduction

- [x] `models/translation.py` : `Politeness` → texte libre `politeness: str` (option A retenue — 16/10)
- [x] `TranslationItem.target` : affects `translation/translator.py`, `translation/repair.py` (+ clé JSON `target` dans les messages) — 16/10
- [x] `prompts/v2/translate.md` : gabarit générique avec placeholders `__SOURCE_LANGUAGE__`/`__TARGET_LANGUAGE__` (noms de profils), « traduction directe source→cible, jamais de pivot intermédiaire », clé `target` — 16/10
- [x] `prompts/v2/scene.md` : générique (références culturelles idiomatiques), vouvoiement conditionnel — 16/10
- [x] `prompts/v2/judge.md` : « correcteur bilingue {src}–{tgt} », vouvoiement conditionnel — 16/10
- [x] `prompts/v2/repair.md` : clé `target` — 16/10
- [x] `prompts/v2/extract.md` + `extract.json` : copies du v1 (déjà `form`) — 16/10
- [x] `config.py` : `prompts_version` → `"v2"` — 16/10
- [x] `translation/pipeline.py` : `_format_prompts(...)` remplace les placeholders avec les noms des profils source/cible (dans `run_translation` et `translate_chapter`) — 16/10
- [x] Docstrings « zh→fr » → « source→cible » dans `translation/translator.py` — 16/10
- [x] **Note provenance** : passage v1→v2 → tous les `context_hash`/clés d'idempotence changent → re-traduction des données existantes (déjà documenté §2.5 du rapport) — 16/10

## Étape 5 — QA / audit

- [x] `qa/deterministic.py` : `check_cjk_residual(window, translations, source_language="zh-s")` → résiduel du **script source** via `profile.residual_re` (None → check passé) ; libellé « CJK » conservé pour zh — 16/10
- [x] `qa/deterministic.py` : `RATIO_BOUNDS` par **paire** `(source, target)` ; `("zh-s","fr")`/`("zh-t","fr")` = valeurs actuelles conservées ; repli `_DEFAULT_RATIO (0.5, 3.0)` pour les paires non calibrées — 16/10
- [x] `qa/deterministic.py` : `check_dialogue_punctuation(..., source_language)` : zh → guillemets chinois typographiques (comportement observable conservé) ; autres → guillemets du profil source — 16/10
- [x] `qa/deterministic.py` : `check_tu_vous(..., target_language)` : actif seulement si `profile.politeness` non None ; marqueurs du profil — 16/10
- [x] `qa/deterministic.py` : `run_deterministic_checks(..., source_language, target_language)` (défauts zh-s/fr) — 16/10
- [x] `translation/pipeline.py::_translate_chapter` : passe `work.source_language`/`work.target_language` aux checks — 16/10
- [x] `audit/arc_audit.py` : `check_tu_vous(..., target_language)` (profil de langue cible) ; `audit_work` charge `WorkRow.target_language` de la DB — 16/10
- [x] Tests existants QA verts sans modification (défauts rétro-compatibles) — 16/10
- [ ] Tests nouveaux QA (résiduel cyrillique, ratios par paire, vouvoiement inactif hors fr) — à ajouter

## Étape 6 — Export

- [x] `export/typography.py` : dispatcher `apply_typography(text, language="fr", *, is_title=False)` — `"fr"` → pipeline actuel inchangé (`_apply_typography_fr`) ; autre → identité ; invariants 7 (déterministe, idempotent) pour tous les profils. Toutes les fonctions existantes conservées (les tests `test_typography.py` les importent directement) — 16/10
- [x] `export/epub.py` : `book.set_language(work.target_language)` (était `"fr"`) — 16/10
- [x] `export/epub.py` : `book.add_metadata("DC", "source-language", work.source_language)` (était `"zh"`) — 16/10
- [x] `export/epub.py` : clés JSONL `"zh"`/`"fr"` → `"source"`/`"target"` — `tests/integration/test_m5.py:193-198` mis à jour — 16/10
- [x] `export/epub.py` : `lang=work.target_language` sur les `EpubHtml` (chapitres + glossaire) — 16/10
- [x] `export/epub.py` : `apply_typography(..., language=work.target_language)` (paragraphes + `_chapter_title`) — 16/10
- [x] `export/epub.py` : libellé « Chapitre N » / annexe « Glossaire » : mapping par langue cible (fr inchangé ; en « Chapter »/« Glossary » ; défaut français) — 16/10
- [x] Tests : EPUB `lang` correct (wiring test `test_export_lang_follows_work` : `lang="en"` + `<dc:language>en` + source `zh-s`), typographie identité idempotente (`test_apply_typography_identity_non_fr`) — 16/10

## Étape 7 — CLI / config / docs

- [x] `cli.py` : option `--source-lang` (optionnel, défaut = détection) — 16/10
- [x] `cli.py` : option `--target-lang` (optionnel, défaut `fr`) ; `target_language` stocké **avant** le pré-passe/traduction — 16/10
- [x] `cli.py` : texte d'aide généralisé (« ... de toute langue source vers toute langue cible ») — 16/10
- [x] `config.py` : `default_target_language: str = "fr"` (`FACTORY_DEFAULT_TARGET_LANGUAGE`) — 16/10
- [x] `pyproject.toml` : `opencc` + `pypinyin` en imports paresseux (`normalizer._get_t2s`, `nomenclature._pinyin_nospace`) — 16/10
- [x] `evaluation/bench.py` : renommage `source_language` (calibration coût zh→fr — voir Risque R8) — 16/10
- [x] `pyproject.toml` : description projet généralisée (« toute langue source vers toute langue cible ») — 16/10
- [x] Docs : `README.md`, `docs/architecture.md`, `docs/implementation-plan.md` — généralisation rédactionnelle (titres, non-objectifs, décisions D4/D12, typographie par profil, exemples CLI `--source-lang`/`--target-lang`) — 16/10
- [x] AGENTS.md invariants reformulés : n°4 (« traduction directe source→cible, sans pivot intermédiaire »), n°5 (résiduel du script source, ratio par paire), n°7 (typographie française = profil `fr`, déterminisme/idempotence pour tous les profils), description du pipeline en tête — 16/10

## Vérification finale (après implémentation)

- [x] Suite de tests existante verte (garde-fou de non-régression zh→fr) — 16/10 : 229 passed (208 initiaux + 21 nouveaux)
- [x] Fixtures chinoises (`tests/data/smoke.txt`, stubs `tests/helpers.py`) : sémantique inchangée, seuls les champs renommés mis à jour dans les payloads JSON — 16/10
- [x] mypy strict clean — 16/10
- [x] ruff clean (hors 2 SIM105 préexistants hors périmètre : `test_book_workflow.py:332,350` — à signaler, non bloquants) — 16/10
- [x] Nouveaux tests : ingestion `en`/`fr`, détection par script — 16/10
- [x] Nouveaux tests restants : nomenclature identité, QA résiduel cyrillique (`test_cjk_residual_cyrillic_source`), ratios par paire (`test_ratio_calibrated_vs_fallback_pair`), vouvoiement inactif hors fr (`test_tu_vous_inactive_outside_fr`), EPUB `lang` correct (`test_export_lang_follows_work`), typographie identité idempotente — 16/10
- [ ] Fumée de bout en bout sur œuvre non-chinoise (EN→FR puis FR→EN) avec la passerelle LLM du `.env` — hors session (variables `OPENAI_*`), à documenter
- [ ] Re-pilote de coût sur la première nouvelle paire avant mise à l'échelle (Risque R8) — hors code

> **Reprise** : voir `STATUS_multilingue.md` (racine du dépôt) pour l'état détaillé,
> les pointer-notes par phase et les pièges connus.

## Risques à surveiller (à cocher à chaque jalon)

- [ ] R1 Migration de schéma : renommage 3 colonnes + ajout `target_language` + backfill — données conservées, œuvres existantes cohérentes
- [x] R2 Version des prompts v1→v2 : `prompts_version` passé à `v2` (16/10) — re-traduction des données existantes attendue (provenance), documentée
- [x] R3 Ratios QA par paire : table par `(source, cible)` + repli `(0.5, 3.0)` implémentés et testés (`test_ratio_calibrated_vs_fallback_pair`) (16/10) ; raffinement des bornes par paire = suivi continu au fil des paires
- [x] R4 Nomenclature hors-chinois : « identité » par défaut (latin) implémentée (16/10) ; translittération dédiée (ja, ar…) = ajout futur hors périmètre
- [x] R5 Typographie hors-français : profil identité en place (dispatcher `apply_typography`, idempotence testée) (16/10) — EPUB valide ; mise en forme éditoriale ciblée à étendre profil par profil si besoin
- [x] R6 Dépendances zh-only (`opencc`, `pypinyin`) : imports paresseux en place (16/10) — environnement sans elles peut traiter d'autres paires
- [x] R7 Vouvoiement : option A (texte libre) retenue et implémentée (16/10) — impact faible
- [ ] R8 Coût par paire de langues : extrapolation du pilote calibrée zh→fr ; ratio tokens source/cible varie → **re-pilote obligatoire** avant mise à l'échelle de chaque nouvelle paire
