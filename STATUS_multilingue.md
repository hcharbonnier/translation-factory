# STATUS — Généralisation multilingue (reprise)

> ## ✅ COMPLET (2026-10-16 16:05)
>
> Les **étapes 1 à 7 sont terminées** : 237 tests verts (`pytest -q`), mypy strict
> clean, ruff clean (hors 2 SIM105 préexistants hors périmètre :
> `tests/integration/test_book_workflow.py:332,350`). Le fichier de référence pour le
> suivi est désormais **`docs/CHECKLIST-multilingue.md`** (à jour). Il reste hors code :
> la fumée bout-en-bout non-chinoise (passerelle `.env`) et le re-pilote de coût (R8).
>
> Ce qui suit est l'historique d'avancement (pause 14:20), conservé pour référence.

> **But de ce fichier** : permettre à un agent avec un contexte vierge de reprendre
> l'implémentation de `docs/rapport-multilingue.md` exactement là où elle en est.
> Lire en premier : ce fichier, puis `docs/rapport-multilingue.md` (le cahier des
> charges, surtout §3 « profil de langue », §4 « renommages », §7 « ordre de
> réalisation »), puis `docs/CHECKLIST-multilingue.md` (suivi opérationnel).
>
> **Date de la pause** : 2026-10-16 14:20 · **État** : 208 tests verts (`pytest -q`),
> ruff clean (hors 2 SIM105 préexistants hors périmètre), mypy à valider (pas 0 §8).

## 0. Environnement & commandes

- Repo : `<local-repo>` (Windows, PowerShell 5.1)
- Interpréteur : `.venv\Scripts\python.exe`
- Tests : `.venv\Scripts\python.exe -m pytest -q` (baseline initiale : 208 passed)
- Lint : `.venv\Scripts\python.exe -m ruff check src tests`
- Typage : `.venv\Scripts\python.exe -m mypy` (strict, plugin pydantic, `packages = ["factory"]`)
- Code : `src/factory/...` · Tests : `tests/` (unit / integration / contract vide) ·
  Prompts : `prompts/v1/...` · Migrations : `src/factory/db/migrations/versions/`
- Les tests de DB utilisent SQLite in-mémoire via `Base.metadata.create_all`
  (`tests/conftest.py`) — la migration 0004 n'est pas exercée par les tests (elle
  vise PostgreSQL).

## 1. Rappel de l'objectif (invariants)

Passer le pipeline de « zh (s/t) → fr » à « toute source → toute cible ». Le design
retenu (rapport §3) : un module central `factory/languages.py` avec un registre de
`LanguageProfile` ; tous les modules d'ingestion/QA/export consultent le profil au
lieu de constantes durcies. Non-régression : les tests zh→fr existants doivent
garder la même sémantique et rester verts à chaque étape. Dépendances zh-only
(`opencc`, `pypinyin`) → imports paresseux (risque R6).

## 2. ÉTAPE 1 (Socle) — TERMINÉE

### 2.1 Nouveau module `src/factory/languages.py` (~370 lignes)

- `LanguageProfile` (frozen dataclass) : `code`, `name`, `is_cjk`, `space_aware`,
  `chapter_rules: tuple[ChapterRule, ...]`, `cleaner: CleanerRules | None`,
  `segment_rules: SegmentRules | None`, `volume_rules` (en-têtes de volume,
  frontières d'arc), `nomenclature`
  (`"pinyin" | "identity"`), `typography` (`"fr" | "none"`), `residual_re`,
  `politeness: PolitenessRules | None`, `dialog_quotes` (défaut `('"",)`).
- Sous-structures : `ChapterRule(pattern, parse_number)` — **convention : groupe 1
  = numéro, groupe 2 = titre optionnel** (la regex zh a été re-travaillée en 2
  groupes pour cela) ; `CleanerRules(ad_line, watermark, author_note)` ;
  `SegmentRules(system, poem_hint)` ; `PolitenessRules(markers: dict[str, re.Pattern])`
  (clé = forme, ex. `"tu"`/`"vous"`).
- `REGISTRY` :
  - `zh-s`, `zh-t` : profil chinois complet (is_cjk, non space_aware, pattern
    `第N章/节/回/卷` + `chinese_to_int`, pubs/filigranes/notes d'auteur, patterns
    système/poème, volume `卷`, nomenclature `pinyin`, residual CJK,
    politeness None, dialog_quotes `('"",)`).
  - `fr` : space_aware, patterns `Chapter|Chapitre|Capítulo|Kāb` + numéro arabe,
    cleaner/segment None, nomenclature `identity`, **typography `"fr"`**,
    **politeness tu/vous** (regex `_FR_TU_RE`/`_FR_VOUS_RE`), residual None.
  - `en` : comme `fr` sans typography/politeness.
  - `other` : repli (space_aware, patterns latins, tout le reste neutre/None).
- `get_profile(code)` : case/space-insensitif, repli `other` si inconnu/absent.
- `detect_source_language(text) -> str` : **par script** (échantillon 50k) :
  CJK → `detect_zh_variant` (`zh-s`/`zh-t`) ; cyrillique → `other` ; arabe → `other`
  ; latin → `fr` si marqueurs français (diacritiques + mots invariables
  le/la/des/une/est/et), sinon `en` ; sinon `other`. Vérifié manuellement :
  zh-s / en / fr / other ✓.
- Helpers centralisés ici (plus de doublons dans les modules) :
  `chinese_to_int`, `convert_fullwidth`, `translate_cjk_punct`, `detect_zh_variant`.
- **Discipline R6** : aucun import `opencc`/`pypinyin` dans ce module.

### 2.2 Renommages (rapport §4) — faits partout (src + tests + payloads JSON)

| Avant | Après | Où |
|---|---|---|
| `Language = Literal["zh-s","zh-t"]` | supprimé | `models/ir.py` |
| `Work.language` | `Work.source_language: str = "zh-s"` + `Work.target_language: str = "fr"` | `models/ir.py`, `db/orm.py` (String(16), défauts), `db/persist.py`, `evaluation/bench.py`, `cli.py` (status), `ingestion/pipeline.py` (`build_ir(..., target_language="fr")`) |
| `Entity.canonical_zh` | `canonical_form` | `models/bible.py`, orm, persist, assembler, arc_audit, nomenclature, review, reduce, deterministic, epub + tests |
| `Alias.forme_zh` | `alias_form` | idem + `AliasMatch.forme_zh` → `form` (`context/alias_index.py`), `temporal/activities/audit.py`, `translation/pipeline.py`, cli + tests |
| `TermDecision.traduction_fr` | `target_form` | `models/bible.py`, orm, persist, assembler, arc_audit, nomenclature (`NomenclatureDecision`), review (`Collision`, `Correction`, payload `_decisions_payload`), deterministic, epub + tests |
| `ReviewVerdict.proposed_traduction_fr` | `proposed_target_form` | `models/prepass.py`, `prepass/review.py` |
| `CouncilDecision.traduction_fr` | `target_form` | `models/prepass.py`, `prepass/review.py` |
| `Politeness = Literal["tu","vous","unknown"]` | supprimé → `Speaker.politeness: str = "unknown"` (**option A** du rapport, texte libre) | `models/translation.py` |
| `TranslationItem.fr` | `target` | `models/translation.py`, `translation/translator.py`, `translation/repair.py` (+ prompts de sortie `{ "id", "target" }` dans les deux `build_*_messages`) |
| `ExtractedEntity.zh` | `form` | `models/prepass.py`, `prepass/reduce.py` (`_Mention.form`), `prompts/v1/extract.json` (clé du schéma LLM) |
| payloads JSON de tests | `{"zh": ...}` → `{"form": ...}` (stubs extract) ; `{"id","fr"}` → `{"id","target"}` (stubs translation) | tests unit/integration |

- **Migration 0004** (`src/factory/db/migrations/versions/0004_multilingue.py`,
  `down_revision="0003"`) : `works.language` → `source_language` (+ String(16)),
  ajout `target_language` String(16) `server_default="fr"` + backfill
  `UPDATE works SET target_language='fr' WHERE ... IS NULL`,
  `entities.canonical_zh` → `canonical_form`, `aliases.forme_zh` → `alias_form`,
  `term_decisions.traduction_fr` → `target_form`. Réversible (downgrade inverse).
  Les migrations 0001–0003 sont **historiques, non modifiées** (0002 garde les
  anciens noms — c'est normal, c'est l'histoire).
- Migration **non** exercée par les tests (SQLite `create_all` en mémoire).

### 2.3 Points d'attention déjà traités

- `parser.py` **ré-exporte** `chinese_to_int` (les tests l'importent de là).
- `normalizer.py` : `_t2s: Any = None` global annoté (mypy strict).
- `models/translation.py` : l'import `Literal` reste utilisé (`SceneReference.intent`,
  `RegisterKind`) — pas d'import mort.
- `prompts/v1/extract.json` : clé `form` (contrat de sortie LLM aligné sur le modèle).

## 3. ÉTAPE 2 (Ingestion) — EN COURS

### 3.1 Fait (tests verts)

- `ingestion/normalizer.py` **réécrit** : `normalize(text, language="zh-s")` via
  `get_profile` : NFC universel ; OpenCC **seulement si `code == "zh-t"`** (import
  paresseux `_get_t2s()`, cache global) ; pleine largeur + ponctuation CJK
  seulement si `profile.is_cjk` ; réduction des espaces multiples intra-ligne
  **seulement si non `space_aware`** (les fr/en gardent leurs espaces) ; fins de
  ligne universelles. `detect_language` délègue à `languages.detect_source_language`.
- `ingestion/parser.py` **réécrit** : `_match_chapter_title(line, profile)` parcourt
  `profile.chapter_rules` (groupe 1 = numéro via `rule.parse_number`, groupe 2 =
  titre) ; `parse_text(raw, title=None, language=None)` (détection auto si
  `language is None`) ; `parse_epub(path, language=None)` — extrait d'abord tous les
  blocs HTML, détecte la langue sur le texte combiné si non fournie, puis découpe
  par profil. `parse_text("aucun chapitre ici")` → `[]` (comportement conservé).
- `ingestion/cleaner.py` **réécrit** : `clean(text, language="zh-s")` ; URLs
  universelles ; pubs/filigranes/notes d'auteur via `profile.cleaner` (None-safe) ;
  profil zh inchangé sémantiquement.
- `ingestion/segmenter.py` **réécrit** : `classify_segment(text, language="zh-s")`
  (système/poème via `profile.segment_rules`, dialogue via `profile.dialog_quotes`) ;
  `segment_chapter(work_id, chapter_index, text, language="zh-s")`.

### 3.2 RESTE (cœur de la reprise)

1. **`ingestion/arcs.py`** : `split_arcs(chapters, default_size=80)` utilise encore
   `_VOLUME_RE = re.compile(r"卷")` en dur. → Ajouter paramètre `language: str =
   "zh-s"`, utiliser `get_profile(language).volume_pattern` (None → découpage taille
   fixe uniquement, c'est déjà le repli). Tests `tests/unit/test_arcs.py` appellent
   `split_arcs(...)` sans langue → le défaut `"zh-s"` les laisse passer.
   *(Résolu le 19/10, autrement : `split_arcs(chapters, default_size=80,
   volume_starts=…)` — les frontières viennent des marqueurs de la couche
   `volume_rules` vus par le parser, plus de devination sur les titres.)*
2. **`ingestion/pipeline.py::ingest_file`** — câblage manquant (état actuel :
   `parse_text(raw, title=path.stem)` sans langue, `cleaner.clean(text)` et
   `segment_chapter(...)` avec leur défaut `"zh-s"`, `split_arcs(chapters)` sans
   langue, `build_ir` sans `target_language`). À faire :
   - Signature : `ingest_file(session, path, work_id=None, source_lang=None,
     target_lang=None)` (rétro-compatible — les tests appellent
     `ingest_file(session, path, work_id="w1")`).
   - Flow : texte brut → `src = source_lang or detect_language(texte)` →
     `parse_text(raw, title=path.stem, language=src)` / `parse_epub(str(path),
     language=src)` → `tgt = target_lang or "fr"` → `build_ir(parsed, work_id, src,
     source_file=str(path), target_language=tgt)`.
   - Dans `build_ir` (a déjà le paramètre `language`) : passer la langue à
     `cleaner.clean(text, language)`, `segment_chapter(..., language)`,
     `arcs_mod.split_arcs(chapters, language=language)` (après le point 1).
   - Conserver `work.source_sha256 = source_sha256` + `report.build_report` +
     `persist.save_work` tels quels.
   - Détail EPUB : la détection doit se faire sur le texte des chapitres (comme
     avant) ; `parse_epub` le fait déjà en interne si `language=None`, mais passer
     `src` explicitement est plus propre (détection unique).
3. **`cli.py::ingest`** : options `--source-lang` (optionnelle) et `--target-lang`
   (optionnelle, défaut `fr`) → transmises à `ingest_file`.
4. **`config.py`** (optionnel, rapport §2.9) : `default_target_language: str = "fr"`
   (`FACTORY_DEFAULT_TARGET_LANGUAGE`) — à utiliser comme défaut de `--target-lang`.
5. **Nouveaux tests** (à ajouter, ex. `tests/unit/test_parser.py`,
   `tests/unit/test_normalizer.py`, nouveau `tests/unit/test_languages.py`) :
   - `parse_text("Chapter 1 The Start\nText A\nChapter 2 The End\nText B")` → 2
     chapitres indices 1,2 titres "The Start"/"The End" (détection `en` auto ou
     `language="en"` explicite) ; idem `Chapitre 1`.
   - `detect_source_language` : zh-s, zh-t, en, fr, other (cyrillique).
   - `space_aware` : `normalize("Word   1\nWord 2", "en")` préserve les espaces
     multiples intra-ligne ; zh les réduit.
   - `build_ir` sur un ParsedWork EN : segments typés narration, `work.source_language
     == "en"`, `target_language == "fr"`.
   - arcs : `split_arcs` sans volume sur un texte non-zh → taille fixe.

## 4. ÉTAPES 3–7 — À FAIRE

> Le rapport §7 donne l'ordre ; la checklist détaille. Pointer-notes par phase :

### Étape 3 — Bible / pré-passe
- `prepass/nomenclature.py` : `decide(entity)` ne connaît que le pinyin. →
  `build_decisions(entities, source_language="zh-s")` + `decide(entity, profile)` :
  `profile.nomenclature == "pinyin"` → comportement actuel **inchangé** ;
  `"identity"` → `target_form` = forme canonique telle quelle, stratégie
  `"identité"`, justification documentée (« romanisation non nécessaire »).
  `pypinyin` en import paresseux (comme opencc : `lazy_pinyin`/`Style` importés
  dans les fonctions qui les utilisent). `persist_decisions` OK (utilise
  `target_form`), mais `entity_id(work.id, d.entity.canonical_form)` — déjà aligné.
- `prepass/map.py` : `SYSTEM_PROMPT` durci « web-novel chinois vers le français ». →
  fonction paramétrée (ex. `build_system_prompt(source_name, target_name)` avec
  `get_profile(...).name`) ; `map_chapter`/`map_work`/`map_work_batch` reçoivent
  déjà `work: Work` → prendre `work.source_language`/`work.target_language` (pas de
  nouveau paramètre obligatoire). `build_map_messages(chapter, schema_text)` →
  ajouter le prompt système paramétré.
- `prepass/reduce.py::_validate_type` : prompt « entité ambiguë d'un web-novel
  chinois » → générique.
- `prepass/style_guide.py` : `SYSTEM_PROMPT` paramétré ; les conventions chengyu/
  poésie/onomatopées → suggestions conditionnelles (seulement si source zh).
- `prepass/review.py` : `JUDGE_SYSTEM_PROMPT`/`COUNCIL_SYSTEM_PROMPT` paramétrés
  (« correcteur bilingue {source}–{cible} ») ; `_decisions_payload` utilise encore
  la clé `"canonical_zh"` → `"canonical_form"` (payload d'entrée, pas de sortie —
  renommage sûr).
- `prompts/v1/extract.md` : « web-novel chinois » → générique ; champ `form` ;
  résumé « dans la langue source » (et non « en chinois simplifié »).
- `prepass/pipeline.py::run_prepass` : quasi rien (reçoit `work` porteur des
  langues) — vérifier que les appels map/style/review reçoivent la paire.
- **Important idempotence** : ces prompts en dur entrent dans les clés
  `idempotency_key(..., prompt_version, model)` via la *version* de prompt, pas le
  texte — changer le texte d'un prompt inline ne change PAS la clé. La vraie
  rupture de clé vient du passage à la **version v2** (étape 4).

### Étape 4 — Traduction + prompts v2
- Créer `prompts/v2/` : `translate.md`, `scene.md`, `judge.md`, `repair.md`,
  `extract.md`, `extract.json` — gabarits génériques avec placeholders
  `{source_language}` / `{target_language}` (noms des profils), vouvoiement
  conditionnel (seulement si cible = fr), « traduction directe source→cible, sans
  pivot intermédiaire », clé de sortie `target`. `extract.json` v2 = copie du v1
  (déjà `form`).
- `config.py::prompts_version` → `"v2"`.
- `translation/translator.py::build_translate_messages` : injecter la paire (ex.
  formater le prompt système chargé avec `.format(source_language=..., 
  target_language=...)` + bloc de règles de vouvoiement si le profil cible en a ;
  le message user garde déjà la clé `target`).
- Idem `scene.py`, `repair.py`, `judge.py` (QA, voir étape 5 — charger le prompt
  juge paramétré).
- **Provenance (R2)** : v1→v2 → `prompt_version` change → tous les
  `context_hash`/clés d'idempotence changent → re-traduction des données
  existantes. Documenter dans `docs/rapport-multilingue.md` (note §2.5 déjà
  présente) ou un court paragraphe « migration ».
- Mettre à jour les docstrings « zh→fr » dans `translation/*` (invariant 4
  reformulé : « traduction directe source→cible, sans pivot intermédiaire »).

### Étape 5 — QA / audit
- `qa/deterministic.py` :
  - `check_cjk_residual` → résiduel du **script source** : paramètre
    `source_language="zh-s"` (défaut = compat tests), `residual_re` du profil
    (None → check passé). **Les tests appellent `det.check_cjk_residual(w, {...})`
    en 2 args** → garder le défaut pour ne pas casser ; nom de la fonction à
    conserver ou à renommer `check_script_residual` (les tests n'assertent PAS le
    `name` du check — vérifié ; mais ils appellent la fonction directement →
    choisir : garder le nom `check_cjk_residual` (option la plus sûre) ou renommer
    + mettre à jour `test_deterministic.py`).
  - `RATIO_BOUNDS` → table par **paire** : clé `(source_code, target_code)` ;
    `("zh-s","fr")`/`("zh-t","fr")` = valeurs actuelles conservées ; repli
    `(0.5, 3.0)` (déjà présent ligne « .get(seg.type, (0.5, 3.0)) » → le rendre
    défaut paire non calibrée). `check_ratio(window, translations, 
    source_language="zh-s", target_language="fr")`.
  - `check_dialogue_punctuation` : généraliser via guillemets du profil source
    (`dialog_quotes`) : si le source contient des guillemets du profil et la
    sortie aucun guillemet → échec. (Note : après normalisation, le zh a des
    guillemets droits — le check actuel `_has_chinese_quotes` est donc quasi
    inerte sur zh normalisé ; conserver le comportement observable.)
  - `check_tu_vous(..., target_language="fr")` : actif seulement si
    `get_profile(target_language).politeness` non None ; utiliser
    `profile.politeness.markers["tu"]/["vous"]` au lieu des `_has_tu_marker`/
    `_has_vous_marker` durcis.
  - `run_deterministic_checks(...)` : ajouter `source_language`/`target_language`
    (défauts zh-s/fr) → **à propager** depuis `translation/pipeline.py::
    _translate_chapter` (a `work` → `work.source_language`/`work.target_language`).
- `audit/arc_audit.py::check_tu_vous` (dupliqué) : même traitement ; `audit_work`
  doit recevoir les langues (paramètre, ou chargement de la ligne work — la
  fonction `audit_work(session, work_id, ...)` peut faire `session.get(WorkRow,
  work_id)` pour lire les langues).
- Le libellé `name="tu_vous"` du check peut rester (géré par le profil), mais le
  check est inactif hors-fr.

### Étape 6 — Export
- `export/typography.py` : **conserver toutes les fonctions existantes** (les tests
  `test_typography.py` les importent directement) ; ajouter un dispatcheur
  `apply_typography(text, language="fr", is_title=False)` : `"fr"` → pipeline
  actuel inchangé ; `"none"`/autre → retour identique (identité). Idempotence
  garantie (le pipeline actuel est idempotent ; l'identité aussi).
- `export/epub.py::build_epub` :
  - `book.set_language(work.target_language)` (actuel `"fr"`).
  - `book.add_metadata("DC", "source-language", work.source_language)` (actuel
    `"zh"`).
  - Clés JSONL `"zh"`/`"fr"` → `"source"`/`"target"` — **MAJ OBLIGATOIRE de
    `tests/integration/test_m5.py:193`** qui assert `set(rec) == {"id","chapter",
    "segment","type","zh","fr"}` (et `rec["zh"]`/`rec["fr"]` ligne 194,
    `dialogue["fr"]` ligne 198).
  - `lang="fr"` sur les `EpubHtml` (chapitres + glossaire) → `work.target_language`.
  - `apply_typography(..., language=work.target_language)` (paragraphes +
    `_chapter_title`).
  - Libellé « Chapitre N » et annexe « Glossaire » : petit mapping par langue
    cible (fr : inchangé ; en : "Chapter"/"Glossary" ; défaut : garder « Chapitre »/
    « Glossaire » — décision mineure du rapport §2.8).
- Tests : EPUB `lang` correct (déjà un test M5 à adapter), typographie identité
  idempotente (nouveau).

### Étape 7 — CLI / config / docs
- `cli.py` : `--source-lang`/`--target-lang` sur `ingest` (étape 2.3-3) ; texte
  d'aide Typer généralisé (« Pipeline de traduction de web-novels chinois vers le
  français » → « ... de toute langue source vers toute langue cible »).
- `config.py` : `default_target_language` (optionnel).
- `pyproject.toml` : description projet généralisée ; noter que `opencc`/`pypinyin`
  sont des dépendances du profil zh (imports paresseux, R6) — rester dans
  `dependencies` (utilisées par le profil zh).
- Docs rédactionnelles : `README.md`, `AGENTS.md` (description pipeline +
  invariants n°4 « traduction directe source→cible, sans pivot intermédiaire » et
  n°7 « typographie française = profil `fr`, déterminisme/idempotence pour tous
  les profils »), `docs/architecture.md`, `docs/implementation-plan.md` (passage
  de balayage : les passages « chinois→français » verrouillés).
- `STATUS_M1/M2/M3.md` : historiques, à laisser.

## 5. Vérification finale (quand tout est implémenté)

- `.venv\Scripts\python.exe -m pytest -q` → 208 + nouveaux tests, verts.
  - **État à la pause (16/10 14:20)** : 208 passed.
- `.venv\Scripts\python.exe -m ruff check src tests` → clean.
  - **État à la pause** : les 2 seules erreurs restantes sont **préexistantes** et
    hors périmètre : `tests/integration/test_book_workflow.py:332` et `:350`
    (SIM105, `contextlib.suppress`) — dans du code de shutdown de worker, non touché
    par cette implémentation. Tout le reste (src + tests) est clean ; les 3 erreurs
    ruff introduites par le renommage (tri d'imports `models/translation.py`,
    longueur de ligne ×2 dans `qa/deterministic.py`) ont été corrigées.
  - Note : ne pas « réparer » les 2 SIM105 préexistants dans le même commit que la
    multilingue (hors périmètre, `--unsafe-fixes`) ; à signaler au user.
- `.venv\Scripts\python.exe -m mypy` → clean (strict).
  - **État à la pause** : **non exécuté** cette session (ruff oui). À lancer en
    premier à la reprise ; les points d'attention mypy sont documentés en §2.3
    (`_t2s: Any`, pas d'import mort) et §7 (pas d'import opencc/pypinyin au niveau
    module). `languages.py` est nouveau et non encore validé par mypy strict.
- Fumée bout-en-bout non-chinoise (EN→FR puis FR→EN) avec la passerelle du `.env`
  (variables `OPENAI_APIKEY`/`OPENAI_URL`/`OPENAI_MODEL` — ne pas committer, ne pas
  logger) : optionnel en session, à documenter.
- Re-pilote de coût sur une nouvelle paire avant mise à l'échelle (R8) — hors code.

## 6. Décisions prises (à conserver pour la cohérence)

1. **Vouvoiement = option A** : `politeness: str` libre dans `Speaker` (pas de
   profil de validation pydantic) ; le contrôle QA reste porté par le profil cible.
2. **`AliasMatch.forme_zh` → `form`** (comme proposé au rapport).
3. **Centralisation des constantes** : les regex/chiffres CJK/patterns vivent dans
   `languages.py` (source unique) ; les modules ingestion n'ont plus de copies
   locales (elles ont été supprimées du normalizer/parser/cleaner/segmenter).
4. **Convention regex chapitre** : groupe 1 = numéro, groupe 2 = titre (regex zh
   adaptée en conséquence).
5. **`detect_source_language`** : script d'abord ; latin → heuristique fr/en ;
   cyrillique/arabe → `other` (profil neutre, nomenclature identité).
6. **Migration 0004** réversible, `server_default="fr"` + backfill ; colonnes
   `source_language`/`target_language` en `String(16)` (BCP-47 libre).
7. **`extract.json` v1** déjà passé en clé `form` (contrat LLM aligné) ; v2 =
   copie + prompts généralisés.
8. **Défauts partout** : les nouvelles signatures portent des défauts
   (`language="zh-s"`, `target_language="fr"`) → rétro-compat maximal des tests.
9. **Provenance** : la rupture de clés vient de la version de prompt (v2), pas des
   changements de texte inline.

## 7. Pièges connus

- `tests/integration/test_m5.py:193-198` : asserts les clés JSONL `zh`/`fr` — à
  mettre à jour **quand** l'étape 6 sera faite (les tests passent aujourd'hui car
  les clés n'ont pas encore changé).
- `tests/unit/test_deterministic.py` appelle `det.check_cjk_residual(w, {...})` et
  `det.check_names(...)` directement → si signatures changées, garder des défauts
  ou mettre à jour les tests dans le même commit.
- `tests/integration/test_ingest_pipeline.py:92` :
  `cleaner.clean(normalizer.normalize(raw_ch.text, "zh-s"))` — signatures
  conservées, ça passe.
- `parse_epub` a changé d'ordre : extraction de tous les blocs **avant** la
  détection (nécessaire pour détecter sur le texte complet).
- `smoke.db` (racine) : DB SQLite de dev locale — après la migration 0004, une
  re-ingestion sera nécessaire pour ce fichier local (les colonnes renommées n'y
  existent pas). Ne pas « corriger » la migration pour SQLite : elle cible
  PostgreSQL ; les tests ne passent jamais par Alembic.
- Ruff : `parser.py` ré-exporte `chinese_to_int` avec `# noqa: F401` (re-export
  assumé pour les tests).
- Ne JAMAIS importer `opencc`/`pypinyin` au niveau module (R6) — seulement dans
  les fonctions (`_get_t2s()` pour opencc ; à faire pareil pour `lazy_pinyin`).

## 8. Prochaines actions recommandées (ordre)

0. **`mypy` baseline** : `.venv\Scripts\python.exe -m mypy` (non exécuté à la pause ;
   valider que `languages.py` + renommages sont clean strict avant de continuer ;
   corriger les imports paresseux / annotations signalées).
1. `ingestion/arcs.py` : paramètre `language` + `profile.volume_pattern` (10 min).
2. Câblage `ingestion/pipeline.py::ingest_file` (§3.2-2) — cœur de l'étape 2.
3. `cli.py::ingest` options + `config.py` défaut cible (§3.2-3,4).
4. Nouveaux tests ingestion en/fr + détection (§3.2-5) → `pytest -q` vert.
5. Étapes 3 → 4 → 5 → 6 → 7 dans l'ordre (chacune : tests verts avant de passer),
   en suivant les pointer-notes ci-dessus.
6. Fin : `ruff check` (2 SIM105 préexistants à signaler, non bloquants) + `mypy` +
   mise à jour de `docs/CHECKLIST-multilingue.md` (cases `[x]`) et de ce fichier
   (ou le supprimer, son rôle étant rempli).
