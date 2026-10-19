# Rapport — Généralisation du pipeline à toutes les paires de langues

**Objectif** : faire passer le pipeline de « chinois (simplifié/traditionnel) → français »
à « toute langue source → toute langue cible », entrée et sortie.

**Méthode** : audit complet du code (src, prompts, tests, migrations) à la date du rapport.
Aucun code n'est modifié dans ce rapport ; il décrit ce qui est lié à la langue, ce qui ne
l'est pas, et les changements proposés.

**Suivi** : le suivi opérationnel de l'implémentation est porté par `docs/CHECKLIST-multilingue.md`.

---

## 1. Ce qui est déjà agnostique (pas de changement requis)

Cœur du système, indépendant de la langue :

- **IDs stables et hachage** : `segment_id`, `source_hash`, `chapter_hash`, `entity_id`
  (hash de la forme canonique) — fonctionnent sur n'importe quel texte UTF-8.
- **Assemblage du contexte** (`context/assembler.py`) : 5 blocs, `context_hash` calculé
  uniquement sur IDs et versions (invariant 1). Seuls les libellés affichés (`canonical_zh`,
  `traduction_fr`) sont liés à la langue.
- **Index Aho-Corasick** (`context/alias_index.py`) : matching exact de sous-chaînes,
  indépendant de la langue (seul le nom du champ `forme_zh` est à renommer).
- **QA étage 2 (juge MQM)** : grille exactitude/terminologie/fluidité/style, sévérités,
  routage accepté/flaggé/réparation — conceptuellement indépendant de la langue.
- **Invalidation par hash** (`audit/invalidation.py`), **orchestration Temporal**,
  **passerelle LLM**, **batch**, **budget**, **provenance** — aucun couplage à la langue.

La généralisation se concentre donc sur les **périphéries linguistiques** listées ci-dessous.

---

## 2. Zones de couplage à la langue (par fichier)

### 2.1 Représentation de la langue

| Fichier | Élément verrouillé | Changement proposé |
|---|---|---|
| `models/ir.py:16,77` | `Language = Literal["zh-s", "zh-t"]` ; `Work.language` (source seule) | Codes BCP-47 libres ; `Work.source_language` + `Work.target_language` |
| `db/orm.py:45` | `works.language` (String(8), défaut `zh-s`) | Ajouter `target_language` ; **renommer `language` → `source_language`** (décision 16/10) |
| `db/migrations/versions/0001_m0_ir.py:23` | `server_default="zh-s"` | Migration 0004 : ajout de `target_language` (défaut `fr`) + renommage `language` → `source_language` |
| `ingestion/normalizer.py:43-51` | `detect_language()` : heuristique simplifié/traditionnel uniquement | Détection par script (CJK / cyrillique / arabe / latin…) + option explicite `--source-lang` ; sous-détection zh-s/zh-t conservée seulement si source = zh |

### 2.2 Normalisation source

`ingestion/normalizer.py` :

- `opencc` (traditionnel→simplifié) : **spécifique au chinois** → appliquer seulement si
  source = zh-t ; import paresseux ou profil de langue.
- `_convert_fullwidth` (U+FF01–U+FF5E, U+3000) : CJK → le garder dans le profil zh,
  inactif ailleurs.
- `_PUNCT_TABLE` (，。？！：；「」『』…) : ponctuation CJK pleine largeur → profil zh.
- « suppression des espaces multiples intra-ligne (le texte chinois n'en a pas besoin) »
  (`normalizer.py:62-63`) : **dangereux pour les langues espacées** (fr, en, …) — cette
  règle doit devenir un attribut du profil de langue (`space_aware: bool`), active pour
  zh, inactive sinon.
- NFC, unification des fins de ligne : universels, à conserver.

### 2.3 Ingestion

| Fichier | Élément verrouillé | Changement proposé |
|---|---|---|
| `ingestion/parser.py:14-46` | `_CHAPTER_TITLE_RE` : `第N章/节/回/卷` ; `chinese_to_int` + `_CN_DIGITS` | Patterns de titre de chapitre **par profil de langue** : zh (inchangé), en (`Chapter N`, `Chapter N. Title`), fr (`Chapitre N`), générique (`^Chapter \d+`…). Pour l'EPUB (revu le 16/10) : documents ordonnés par le **spine** > TOC > manifeste (nav exclu), extraction du texte par BeautifulSoup (`lxml`) avec jetons `<i>/<b>/<br/>` équilibrés ligne par ligne, langue source résolue depuis `DC:language` (garantie par comparaison au script, exposée sur `ParsedWork.language`), fusion des fragments adjacents d'un chapitre scindé ; le découpage par titre reste le repli. |
| `ingestion/cleaner.py:14-29` | `_AD_LINE_RE`, `_WATERMARK_RE`, `_AUTHOR_NOTE_RE` : pubs/filigranes/notes d'auteur de web-novels chinois (月票, 笔趣阁, 作者的话…) | Profils de nettoyage par langue ; profils vides (ou génériques : URLs) pour les autres langues. Les patterns zh sont conservés tels quels. |
| `ingestion/segmenter.py:23-24` | `_SYSTEM_RE` (`系统\|【.*?】\|叮`), `_POEM_HINT_RE` (`吟\|诗\|词\|歌\|赋`) | Typage par profil de langue ; le détecteur de dialogue (`segmenter.py:58`, guillemet droit `"` uniquement) est déjà générique — vérifié, aucun guillemet chinois en dur. Défaut : narration. |
| `ingestion/arcs.py:15` | `_VOLUME_RE` (`卷`) | Pattern de frontière d'arc par profil ; défaut : découpage par taille fixe uniquement (déjà le repli). |

### 2.4 Bible et terminologie

| Fichier | Élément verrouillé | Changement proposé |
|---|---|---|
| `models/bible.py:24,31,42` | `Entity.canonical_zh`, `Alias.forme_zh`, `TermDecision.traduction_fr` | Renommer : `canonical_form`, `alias_form` (ou `form`), `target_form` |
| `db/orm.py:104,117,133` + `0002_m1_bible.py` | Colonnes `canonical_zh`, `forme_zh`, `traduction_fr` | Migration 0004 : `op.alter_column(..., new_column_name=...)` (renommage, données conservées) |
| `prepass/nomenclature.py` (entier) | Romanisation **pinyin** (`pypinyin`), tables sémantiques zh→fr (`PLACE_GENERIC`, `FACTION_SUFFIX`, `TECHNIQUE_SUFFIX`, `TITLE_SEMANTIC`) | Stratégie de nomenclature **par langue source** : `zh` → pinyin + tables (inchangé) ; scripts latins → **identité** (conserver le nom original, stratégie documentée « romanisation non nécessaire ») ; autres → identité par défaut, la revue LLM (judge/council) restant la passe de correction. `pypinyin` en import paresseux. |
| `prepass/reduce.py:40-43` | `entity_id(work_id, canonical_zh)` | Inchangé (le hash est agnostique) ; seul le paramètre est renommé. |
| `prepass/review.py` | `Collision.traduction_fr`, `Correction.traduction_fr`, prompts `chinois traduit en français` | Renommage des champs ; prompts paramétrés par source/cible. |
| `context/alias_index.py:21` | `AliasMatch.forme_zh` | Renommer `form`. |

### 2.5 Traduction (LLM)

| Fichier | Élément verrouillé | Changement proposé |
|---|---|---|
| `models/translation.py:14` | `Politeness = Literal["tu", "vous", "unknown"]` | Système de vouvoiement **spécifique au français**. Option A (simple) : champ texte libre `politeness: str` ; option B : profil par langue cible (fr → tu/vous, en → none, …). L'option A évite de verrouiller d'autres systèmes (vous-formes allemandes, keigo japonais…). |
| `models/translation.py:47-51` | `TranslationItem.fr` | Renommer `target` (ou `text`). Affects : `translation/translator.py:80`, `translation/repair.py:150`. |
| `translation/translator.py:50-56`, `scene.py:31-36`, `repair.py:116-119` | Chaînes de prompt en français (« Traduis la fenêtre source… », JSON `{"id","fr"}`) | Injection de la paire de langues + clé de sortie générique. |
| `prompts/v1/translate.md` | « traducteur littéraire chinois→français », « pas de pivot anglais », matrice tu/vous, sortie `fr` | **Nouvelle version de prompt (v2)** : gabarits génériques avec placeholders `{source_language}`, `{target_language}`, `{politeness_rules}`, clé de sortie `target`. La contrainte « pas de pivot » devient « traduction directe source→cible ». |
| `prompts/v1/scene.md` | « web-novel chinois », « chengyu », tu/vous | Idem : générique (« références culturelles idiomatiques »), vouvoiement conditionnel. |
| `prompts/v1/judge.md` | « correcteur bilingue chinois-français », « tu/vous hors matrice » | « correcteur bilingue {source}–{cible} » ; critère de vouvoiement conditionnel. |
| `prompts/v1/repair.md` | Sortie `fr` | Clé `target`. |
| `prompts/v1/extract.md` + `extract.json` | « pipeline de trad… de web-novel chinois », champ `zh` de `ExtractedEntity`, résumé « en chinois simplifié » | Champ `form` (ou `source_form`) ; résumé « dans la langue source » ; prompt paramétré. |

> **Note provenance** : changer les prompts = nouvelle version (v2) → tous les
> `context_hash`/clés d'idempotence changent → re-traduction complète en cas de données
> existantes. C'est le comportement attendu (invariant 6) et il faut le documenter.

### 2.6 Pré-passe (prompts en dur)

| Fichier | Élément verrouillé | Changement proposé |
|---|---|---|
| `prepass/map.py:26-33` | `SYSTEM_PROMPT` : « web-novel chinois vers le français », « chengyu » | Paramétrage source/cible |
| `prepass/reduce.py:119-121` | Prompt « entité ambiguë d'un web-novel chinois » | Paramétrage |
| `prepass/style_guide.py:20-26` | Prompt « chinois vers le français », conventions chengyu/poésie/onomatopées | Paramétrage ; les conventions spécifiques (chengyu) deviennent des suggestions conditionnelles |
| `prepass/review.py:27-39` | Prompts juge/conseil « web-novel chinois traduit en français » | Paramétrage |
| `models/prepass.py:80,91` | `ReviewVerdict.proposed_traduction_fr`, `CouncilDecision.traduction_fr` | Renommer `proposed_target_form`, `target_form` |

### 2.7 QA déterministe

`qa/deterministic.py` :

| Élément | Couplage | Changement proposé |
|---|---|---|
| `CJK_RE` (l.32) + `check_cjk_residual` | Détecte les caractères chinois résiduels dans la sortie | Généraliser en « caractères du **script source** résiduels » : classes par langue (CJK pour zh, cyrillique pour ru/sr, arabe pour ar/fa, …). Profil `zh` inchangé. |
| `RATIO_BOUNDS` (l.24-30) | Ratios de longueur **fr/zh** par type | Table par **paire** (source, cible) ; le repli existant `(0.5, 3.0)` (`deterministic.py:89`) devient le défaut des paires non calibrées. Les valeurs zh→fr actuelles sont conservées comme calibration de référence. |
| `check_dialogue_punctuation` + `_has_chinese_quotes` (l.144-152, 208-209) | Guillemets chinois `“”「」『』` | Vérifier la présence de guillemets du **profil source** en sortie ; générique pour les langues à guillemets latins. |
| `check_tu_vous` + `_has_tu_marker`/`_has_vous_marker` (l.155-181, 212-217) | Marqueurs français tu/vous | Contrôle **par profil de langue cible** : actif pour `fr`, inactif (ou adapté) sinon. Le libellé du check (`tu_vous`) peut rester, géré par le profil. |

`audit/arc_audit.py:115-154` : `check_tu_vous` dupliqué avec les mêmes marqueurs français
→ même traitement (profil de langue cible).

### 2.8 Export

| Fichier | Élément verrouillé | Changement proposé |
|---|---|---|
| `export/typography.py` (entier) | Typographie **française** : guillemets « », NBSP, apostrophe U+2019, séparateur de milliers, ordinaux `1st→1er`, title case français | Motoriser par **profil de langue cible** : `fr` = implémentation actuelle (inchangée, idempotente) ; autres = profil identité (ou minimal) au départ. L'invariant 7 (déterministe, hors LLM, idempotent) s'applique à tous les profils. |
| `export/epub.py:151-154` | `book.set_language("fr")`, `add_metadata("DC","source-language","zh")` | Depuis `work.target_language` / `work.source_language` |
| `export/epub.py:183-184` | Clés JSONL `"zh"` / `"fr"` | `"source"` / `"target"` |
| `export/epub.py:80,124,193` | « Chapitre N », `lang="fr"` sur les éléments XHTML, annexe « Glossaire » | Langue de sortie ; « Chapitre » à traduire dans la langue cible (ou laisser tel quel — décision mineure). |

### 2.9 CLI, configuration, docs

| Fichier | Élément | Changement proposé |
|---|---|---|
| `cli.py:27` | Help « Pipeline de traduction de web-novels chinois vers le français » | Textes généralisés |
| `cli.py:42-54` (`ingest`) | Pas d'option de langue (détection interne zh seulement) | `--source-lang` (optionnel, défaut = détection) ; `--target-lang` (obligatoire ou défaut global) ; `target_language` stocké sur l'œuvre **avant** le pré-passe/traduction |
| `config.py` | Aucun paramètre de langue | Optionnel : `FACTORY_DEFAULT_TARGET_LANGUAGE=fr` |
| `__init__.py:1`, `README.md`, `AGENTS.md`, `docs/*` | Description zh→fr partout | Mise à jour rédactionnelle |
| `pyproject.toml` | `opencc-python-reimplemented`, `pypinyin` | Dépendances **zh-only** : les garder (utilisées par le profil zh) mais en imports paresseux pour ne pas bloquer les autres langues ; documenter |
| `evaluation/bench.py` | Agnostique, sauf la référence `work.language` (`bench.py:67`) | Renommage seul (`source_language`). **Attention** : l'extrapolation de coût (pilote) est calibrée sur zh→fr ; chaque nouvelle paire modifie les ratios tokens source/cible → voir §5.8. |

---

## 3. Concevoir les changements : le profil de langue

Proposition : un module `factory/languages.py` centralisant un registre de profils.

```text
@dataclass(frozen=True)
class LanguageProfile:
    code: str                      # BCP-47, ex. "zh-s", "fr", "en"
    name: str                      # libellé pour les prompts
    scripts: tuple[str, ...]       # classes de caractères source (QA résiduel)
    space_aware: bool              # normalisation : préserver les espaces (fr/en) ou non (zh)
    chapter_patterns: tuple[...]   # regex de titres de chapitre
    number_parser: callable        # "123" | "一百二十三" | ...
    cleaner: CleanerRules | None   # pubs/filigranes/notes d'auteur
    segment_rules: SegmentRules    # patterns système/poème
    volume_rules: tuple[...]        # en-têtes de volume (frontières d'arc, jamais numérotés)
    nomenclature: str              # "pinyin" | "identity" | ...
    typography: str                # "fr" | "none" | ...
    politeness: PolitenessRules | None   # tu/vous pour fr, sinon None

REGISTRY: dict[str, LanguageProfile]   # zh-s, zh-t, fr, en + repli "other"
```

- `detect_source_language(text) -> str` : par script d'abord (robuste, sans dépendance),
  puis sous-détection zh-s/zh-t si CJK.
- Tous les modules d'ingestion/QA/export consultent le profil au lieu de constantes
  durcies. Les profils `zh-s`/`zh-t` reproduisent exactement le comportement actuel
  (règle de non-régression : les tests existants zh→fr passent sans changement de sémantique).
- Les couples manquants reçoivent des valeurs par défaut sûres (nomenclature identité,
  typographie identité, QA résiduel par script, ratios neutres).

## 4. Récapitulatif des renommages (champ → nouvel identifiant)

| Actuel | Proposé | Impact |
|---|---|---|
| `Entity.canonical_zh` | `canonical_form` | bible, orm, persist, assembler, nomenclature, reduce, review, arc_audit, epub, tests |
| `Alias.forme_zh` | `alias_form` | idem + `AliasMatch.forme_zh` → `form`, AliasIndex, cli, pipeline, activities |
| `TermDecision.traduction_fr` | `target_form` | idem + `proposed_traduction_fr`, `CouncilDecision.traduction_fr`, NomenclatureDecision, Collision, Correction |
| `TranslationItem.fr` | `target` | translator, repair, tests (payloads JSON `{"id","fr"}` → `{"id","target"}`) |
| `ExtractedEntity.zh` | `form` | prepass (map/reduce), `extract.json`, payloads de tests |
| `Work.language` | `source_language` (+ `target_language`) | ir, orm, persist, bench, cli, migrations |

> Les payloads JSON des stubs de tests (`{"traduction_fr": "X", ...}`, `{"zh": ..., }`)
> devront suivre les renommages — ils font partie du contrat des schémas.

## 5. Risques et points de décision

1. **Migration de schéma** : renommage de 4 colonnes (`language`→`source_language`,
   `canonical_zh`→`canonical_form`, `forme_zh`→`alias_form`, `traduction_fr`→`target_form`)
   + ajout de `target_language`.
   Renommage Alembic (`op.alter_column(..., new_column_name=...)`) — les données sont
   conservées ; les œuvres déjà ingérées n'ont pas de `target_language` → backfill `fr`
   (l'historique du dépôt est zh→fr).
2. **Version des prompts** : v1 → v2. Toutes les clés d'idempotence/changements de
   `context_hash` → re-traduction des données existantes. Acceptable (provenance), à
   documenter dans le rapport de migration.
3. **Ratios QA par paire** : seuls zh→fr est calibré aujourd'hui. Le code applique déjà
   un repli générique `(0.5, 3.0)` (`deterministic.py:89`) pour les types absents de
   `RATIO_BOUNDS` — ce repli devient le défaut des paires non calibrées, à affiner au
   fil de l'eau ; risque de faux positifs `ratio` sur des paires très asymétriques
   (ex. zh→en, en→ja).
4. **Nomenclature hors-chinois** : « identité » (conserver le nom d'origine) est un
   défaut raisonnable pour les sources à script latin ; la chaîne revue (judge → council)
   reste la passe de correction. Pour les sources non-latinisées (japonais, arabe…), une
   translittération dédiée serait un ajout futur (hors périmètre initial).
5. **Typographie hors-français** : profil identité au départ. L'export restera correct
   (EPUB valide, alignement préservé) mais sans mise en forme éditoriale ciblée — à
   étendre profil par profil si besoin.
6. **Dépendances** : `opencc` et `pypinyin` restent indispensables au profil zh ; en
   imports paresseux, un environnement sans elles peut traiter d'autres paires.
7. **Vouvoiement** : le passage de `Politeness` à du texte libre (option A) simplifie le
   modèle mais affaiblit la validation pydantic ; la matrice d'appel (`AddressRule.form`)
   reste une donnée libre — impact faible.
8. **Coût par paire de langues** : l'extrapolation du pilote (`evaluation/bench.py`,
   critère M2 des 100 chapitres) est calibrée sur zh→fr. Le ratio tokens source/cible
   varie fortement selon la paire (le chinois est dense en tokens, les langues
   alphabetiques beaucoup moins) : toute nouvelle paire exige un **re-pilote** avant
   mise à l'échelle, sous peine de sous-estimer le budget.

## 6. Points vérifiés sans couplage (confirmés à l'audit)

- **Détecteur de dialogue** (`segmenter.py:58`) : guillemet droit `"` uniquement —
  déjà générique, aucun guillemet chinois en dur dans la segmentation.
- **`evaluation/bench.py`** : agnostique hors renommage `work.language` (mais voir §5.8
  pour la calibration du coût).
- **Pas d'attribut de langue par segment/chapitre** : la langue n'existe qu'au niveau
  `Work` (`ir.py`) — aucun renommage à prévoir sous ce niveau.
- **Repli de ratio QA** `(0.5, 3.0)` (`deterministic.py:89`) : déjà en place, réutilisé
  comme défaut des paires non calibrées.

## 7. Surface estimée et ordre de réalisation proposé

**Surface** : ~20 fichiers src, ~6 prompts, ~1 migration, ~12 fichiers de tests,
1 nouveau module (`languages.py`), docs.

Ordre proposé (chaque étape laisse la suite de tests verte) :

1. **Socle** : `languages.py` + `Work.source_language`/`target_language` + migration 0004
   (renommages colonnes) + renommages des modèles pydantic/ORM + `persist.py`.
2. **Ingestion** : normalizer (profils), parser (patterns par langue), cleaner, segmenter,
   arcs + tests (les tests zh existants servent de garde-fou).
3. **Bible/pré-passe** : nomenclature par source, prompts pré-passe paramétrés,
   `extract.json` (`form`), revue.
4. **Traduction** : `TranslationItem.target`, prompts v2 (translate/scene/judge/repair),
   scène (politeness).
5. **QA/audit** : résiduel par script, ratios par paire, vouvoiement par profil, audit.
6. **Export** : typographie par profil (fr inchangé), epub (métadonnées, JSONL).
7. **CLI/config/docs** : options `--source-lang`/`--target-lang`, texte d'aide, README/AGENTS/docs.
   Invariants AGENTS.md à reformuler : n°4 (« traduction directe zh→fr, sans pivot anglais »
   → « traduction directe source→cible, sans pivot intermédiaire ») et n°7 (« export
   typographique déterministe » : la typographie française devient le profil `fr`, le
   déterminisme/idempotence restant l'invariant pour tous les profils), ainsi que la
   description du pipeline en tête d'AGENTS.md et `docs/architecture.md`.

## 8. Vérification proposée (après implémentation)

- Suite de tests existante verte : elle couvre le cas de référence zh→fr et constitue le
  garde-fou de non-régression. Les fixtures chinoises (`tests/data/smoke.txt`, stubs de
  payloads LLM dans `tests/helpers.py`) **restent inchangées en sémantique** — seuls les
  noms de champs renommés (§4) sont mis à jour dans les payloads JSON.
- Nouveaux tests : ingestion d'un fichier `en` et `fr` (chapitres `Chapter N` /
  `Chapitre N`), détection de langue par script, nomenclature identité, QA résiduel
  cyrillique, export EPUB avec `lang` correct, typographie identité (idempotence).
- Fumée de bout en bout sur une œuvre non-chinoise (petit corpus EN→FR puis FR→EN)
  avec la passerelle LLM du `.env`.
- Re-pilote de coût (banc d'essai) sur la première nouvelle paire avant toute mise à
  l'échelle (§5.8).
