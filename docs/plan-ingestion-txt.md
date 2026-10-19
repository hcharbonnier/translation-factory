# Plan — Ingestion TXT robuste et multilingue (jamais « 0 chapitres »)

**Date** : 19/10/2026 · **Statut** : **validé après revue finale du 19/10/2026**
(aucune ligne de code écrite)
**Problème** : une ingestion de fichier TXT aboutit à « 0 chapitres, 0 segments,
0 caractères · chapters: 0 » sans erreur visible.
**Rappel de portée** : le pipeline traduit de **toute langue vers toute langue**
(`factory/languages.py` est le point d'extension par profil) — aucun correctif ne
peut être biaisé vers le cas zh→fr.

---

## 1. Constat

Chaîne TXT actuelle :

1. `ingestion/pipeline.py:90` — `raw_bytes.decode("utf-8", errors="replace")` :
   un seul encodage, les octets invalides sont remplacés **silencieusement**.
2. `ingestion/parser.py:85` (`_split_lines_into_chapters`) — les lignes ne sont
   conservées qu'**après** un titre de chapitre reconnu (`current_index is not
   None`) ; si aucun titre ne matche → **0 chapitre, tout le texte est écarté**.
   Même avec des titres, le préambule (avant le premier titre) est jeté en silence.
3. `languages.py` — patterns de titres étroits :
   - zh : `第N章/节/回/卷`, chiffres arabes ou chinois (`_ZH_CHAPTER_RE:63`) —
     **pas** les chiffres pleine largeur `０-９`, ni les titres non numérotés
     (序章/楔子/番外/后记) ;
   - ja : `第N話/章/回` ;
   - fr/en/other : `Chapter|Chapitre|Capítulo N` uniquement (`_LATIN_CHAPTER_RES:151`)
     — le profil `other` hérite donc de patterns **latins**, inadaptés aux sources
     cyrilliques, arabes, grecques, thaïes… (le projet est « toute langue »).
4. `ingestion/report.py:53` — `chapter_count == 0` n'est **pas fatal** : la webui
   (`webui/src/pages/ImportPage.tsx:126-128`) et `IngestResultOut.chapters`
   (`web/routers/ingest.py:134`) affichent calmement des zéros.

Symptôme mappé : `report.summary()` (« 0 chapitres, 0 segments, 0 caractères »),
grille ImportPage, et `chapters: 0` de `IngestResultOut`.

## 2. Causes racines (classées)

| # | Cause | Effet | Preuve |
|---|---|---|---|
| C1 | Décodage UTF-8 forcément unique | GB18030/Big5/Shift_JIS/EUC-KR/CP1251/UTF-16… → mojibake (`�`) → aucun titre matche → 0 ch. | `pipeline.py:90` |
| C2 | Aucun repli sans marqueur de chapitre | TXT sans `第N章`/`Chapter N` → 0 ch., texte entier perdu | `parser.py:103-110` |
| C3 | Patterns de titres trop restrictifs + profil `other` latin-only | chiffres pleine largeur, `Глава 1`, `الفصل 1`, titres non numérotés non reconnus | `languages.py:63,151` |
| C4 | Perte silencieuse du préambule | texte avant le 1ᵉʳ titre écarté (violé : critère M0 « ingérées sans perte ») | `parser.py:108` |
| C5 | Rapport vide non fatal | l'échec ressemble à un succès ; aucun diagnostic (encodage, repli) | `report.py:26-28` |

## 3. Décisions

- **D-T1** : le décodage est une fonction déterministe et traçable
  (`decode_text(bytes) -> (text, encoding)`) ; l'encodage retenu est stocké en
  provenance (rapport d'ingestion). Mêmes octets → même texte, quelle que soit la
  machine (invariant 6/9 : reproductibilité).
- **D-T2** : **jamais 0 chapitre**. Un texte qui survit au décodage produit au
  moins un chapitre (index 1) et des segments. Un one-shot sans titre est une
  œuvre valide.
- **D-T3** : les règles de titres restent **pilotées par profil de langue**
  (invariant de conception : `languages.py` généralise l'ingestion) ; le profil
  `other` reçoit un détecteur de titres **agnostique du script**, pas une liste
  de mots latins.
- **D-T4** : un échec réel (octets indéchiffrables, texte vide après
  nettoyage) est une **erreur explicite** (`IngestionError`), jamais un rapport
  de zéros silencieux.
- **D-T5** : pas de dépendance vectorielle ni LLM dans l'ingestion (déterministe,
  sans appel, comme aujourd'hui).
- **D-T6** : un LLM peut **proposer** une règle de découpage (regex de titre +
  exemples), jamais segmenter lui-même. La segmentation reste une fonction pure
  de la regex appliquée au texte ; la règle retenue est validée par contrôles
  déterministes puis stockée en provenance. Justification : des IDs de segments
  produits par un modèle non déterministe changeraient d'un run à l'autre →
  invalidation totale de la traduction (invariants 1 et 6) ; par ailleurs la
  cause n°1 des « 0 chapitres » est le décodage (C1), qu'aucun LLM ne répare.

## 4. Travail

### E1 — Décodage robuste du TXT (C1, D-T1)

Nouveau module `src/factory/ingestion/encoding.py` :

1. **BOM** : UTF-8-sig, UTF-16 LE/BE, UTF-32 LE/BE.
2. **UTF-8 strict** (sans `errors="replace"`).
3. **Détection de charset** : `charset-normalizer` (nouvelle dépendance, version
   épinglée) sur les premiers N Ko ; seuil de confiance, sinon suite.
4. **Échelle de repli déterministe** (ordre fixe, indépendant de la locale) :
   `gb18030, big5, shift_jis, euc-jp, euc-kr, cp1251, koi8-r, windows-1256,
   tis-620, cp1252`. Deux régimes : les codecs multi-octets (gb18030…euc-kr)
   sont validés par **décodage strict** (ils échouent réellement sur le mauvais
   encodage) ; les codecs mono-octet (cp125x, koi8-r, tis-620) décodent
   **toujours** — ils sont départagés par un **score de plausibilité** du texte
   obtenu (`languages.script_counts`, taux de `�`, paires CJK↔latin alternées,
   caractères de contrôle) et ne sont retenus qu'à défaut d'un candidat
   multi-octet plausible. Jamais de candidat « total » (latin-1) dans la
   course : il gagnerait toujours et masquerait le vrai encodage.
5. **Gate de plausibilité terminal** : si aucun candidat n'est plausible, dernier
   recours UTF-8 `errors="replace"` + avertissement au rapport ; si le texte
   final reste incohérent (moins de ~20 % de lettres, plus de ~5 % de `�`,
   caractères de contrôle en excès) → `IngestionError` explicite (« encodage
   indéchiffrable ») plutôt qu'un chapitre de déchets (cohérent D-T4).

`pipeline.ingest_file` (ligne 90) appelle `decode_text` ; l'encodage est propagé
dans `IngestionReport` (champ `encoding: str`) et affiché dans `summary()` +
ImportPage. L'EPUB est inchangé (XHTML UTF-8). `source_sha256` reste calculé sur
les octets bruts — la clé d'idempotence ne change pas.

Généralité « toute langue » : l'échelle couvre les encodages des langues sources
probables (CJK, coréen, cyrillique, arabe, thaï, latin) ; le charset-normalizer
couvre le reste.

### E2 — Replis de découpage : jamais 0 chapitre (C2, D-T2)

Dans `parser.parse_text` / `_split_lines_into_chapters`, échelle de repli :

1. **Patterns du profil** (existant, enrichi par E3).
2. **Titres heuristiques** (si 0 match) : ligne courte isolée (≤ ~40 car.,
   entourée de lignes vides), non ponctuée en fin de phrase, suivie d'un bloc de
   prose ; numérotation détectée dans la ligne (arabe, romain, pleine largeur,
   chiffres propres au script — voir E3.3) et **monotonie** des numéros sur
   l'ensemble du fichier exigée pour valider le découpage. À défaut de
   numérotation, la ligne isolée fait titre de chapitre et l'index est séquentiel.
3. **Chapitre unique de repli** : toujours 1 chapitre (index 1, titre = titre de
   fichier) contenant tout le texte segmenté en paragraphes. Un texte sans aucun
   marqueur est un cas nominal, pas une erreur.

Les index synthétisés (replis 2/3) sont **consécutifs à partir de 1** : la
détection de trous de `report.build_report` (fatal) reste cohérente. Les numéros
déclarés restent visibles dans le titre ; un champ `renumbered: bool` au rapport
signale le renumérotage.

### E3 — Patterns de titres élargis et multilingues (C3, D-T3)

1. **Tous les profils numériques** : accepter les chiffres pleine largeur
   `０-９` (classe des patterns zh/ja + `chinese_to_int`/`_arabic_to_int`
   normalisent via `convert_fullwidth`), chiffres romains (`parse_number`
   dédié), espaces insécables/pleine largeur autour du numéro.
2. **Profils latinisés** (fr/en) : variantes courantes en écriture latine —
   `Chapter/Chapitre/Capítulo/Kapitel/Capitolo N`, décorations (`#`, `*`),
   séparateurs (`:`, `—`, `.`, `-`), numéros romains. Pas de mots-clés
   non-latins ici : une source cyrillique/arabe/… est classée `other` par la
   détection de script et relève d'E3.3.
3. **Profil `other` — détecteur agnostique de script** : plus de mots-clés
   latins ; un titre est une ligne courte dont la structure est
   `[numéro | token de numérotation] + intitulé`, validée par la monotonie des
   numéros sur le fichier (même heuristique qu'E2.2, utilisée comme règle
   primaire). Couvre sans liste de mots « Глава 1 Судьба » (ru),
   « الفصل 12 » (ar), « Κεφάλαιο 3 » (el), « บทที่ 5 » (th)… car le numéro,
   quel que soit le script, suffit à isoler la ligne.
4. **Titres non numérotés connus par profil** (optionnel, en extension des
   `chapter_rules` : `front_rules` ex. 序章/楔子/番外/后记, Prologue/Épilogue,
   終章) : reconnus comme chapitres à index séquentiel (via E2.2), jamais comme
   trous fatals.
5. **Échappatoire explicite** (tout profil) : option `--chapter-regex`
   (CLI + formulaire d'import webui) — regex fournie par l'utilisateur,
   groupes `(numéro, titre)`, compilée une fois, **enregistrée en provenance**.
   Cas exotiques sans heuristique possible. (Regex utilisateur : longueur bornée,
   compilation validée en amont — pas de texte source dans la clé, invariant 1.)
   Peut être auto-remplie par l'assistant LLM d'E8, toujours validée puis
   appliquée de façon déterministe.

### E4 — Fin de la perte silencieuse du préambule (C4)

`parser._split_lines_into_chapters` : les lignes **avant** le premier titre ne
sont plus jetées — elles sont préfixées au texte du premier chapitre (titre
conservé). Si aucun titre : E2.3 les contient déjà. Vérification de non-perte :
`total_chars` après nettoyage ≈ caractères source exploitables (test E6).

### E5 — Rapport : échec visible et diagnostic (C5, D-T4)

- `report.build_report` **marque** l'œuvre vide (`chapter_count == 0` OU
  `total_chars == 0`) comme fatale ; `raise_on_fatal` — déjà appelé par
  `ingest_file` (`pipeline.py:109`) — lève `IngestionError` avec message
  actionnable (« aucun texte extrait — vérifier l'encodage ou fournir
  --chapter-regex »), remontée en HTTP 422 par `web/routers/ingest.py:112`
  (déjà câblé). L'endpoint GET `/works/{id}/ingestion-report` reste **non
  bloquant** : il renvoie `fatal: true` sans lever, les œuvres anciennes à
  0 chapitre restent consultables.
- `IngestionReport` enrichi : `encoding: str | None` (EPUB : `"utf-8 (epub)"`
  ou None), `fallback: str | None` (`"single-chapter" | "heuristic-headings"`),
  `renumbered: bool` (cohérent avec E2), affichés dans `summary()` et
  `ImportPage.tsx`.
- Webui : les compteurs à 0 ne s'affichent plus comme un succès normal (bandeau
  explicatif du repli utilisé).

### E6 — Tests (accompagnent chaque étape)

Priorité AGENTS.md : déterminisme, invalidation, typographie, checks QA — ici
ordre : **déterminisme + non-perte + multilingue**.

| Test | Contenu |
|---|---|
| `tests/unit/test_encoding.py` | octets GB18030/Big5/Shift_JIS/EUC-KR/CP1251/UTF-16(BOM)/UTF-8(BOM)/UTF-8 → texte correct ; déterminisme (2 appels identiques) ; dernier recours → avertissement ; octets indéchiffrables (aléatoires) → `IngestionError` |
| `tests/unit/test_parser.py` (maj) | `test_parse_text_no_chapters` **change de contrat** : 1 chapitre de repli, texte conservé ; chiffres pleine largeur `第１章` ; préambule conservé ; `Глава 1` (ru) ; titre arabe ; romains `Chapter XII` ; heuristique « ligne isolée » ; renumérotation séquentielle sans trous |
| `tests/unit/test_report.py` | œuvre vide → `IngestionError` ; champs `encoding`/`fallback` renseignés |
| `tests/web/test_ingest.py` | upload GB18030 → `chapters > 0` ; upload sans marqueur → `chapters == 1` ; fichier d'octets aléatoires → 422 explicite |
| Non-perte | somme des `char_count` ≈ texte source nettoyé (invariant M0) |
| Multilingue | un même TXT structuré en ru/ar/ja/en/zh ingéré avec `chapters >= 1` pour chaque profil |

### E7 — Docs

- `docs/CHECKLIST.md` §M0 : entrée « ingestion TXT multilingue (encodages,
  replis, jamais 0) » + note de validation (nb tests, mypy/ruff).
- Ce plan reste en `docs/plan-ingestion-txt.md` comme trace de décision.

### E8 — Assistant LLM « proposant de règle » (optionnel, **implémenté le 19/10**)

Un petit modèle rapide (1B–9B, rôle configurable `chapter_suggester` dans
`models.yaml`, appel distant via la passerelle existante — le projet n'héberge
aucun LLM) analyse un **échantillon** du fichier et renvoie au format JSON
structuré une **regex de titre de chapitre** (groupes `(numéro, titre)`) + 5 à 10
lignes d'exemple matchées. Ce n'est pas un segmenteur : la regex est appliquée
ensuite par le parser, de façon purement déterministe.

- **Emplacement** : helper CLI (`factory suggest-chapter-regex FICHIER`) et bouton
  « proposer un découpage » dans l'écran d'import — **hors** `ingest_file`.
  L'ingestion reste sans appel LLM (D-T5).
- **Validation déterministe de la règle proposée** avant acceptation :
  ≥ N matches, numéros monotones ou index séquentiels, couverture > X % du
  texte, aucun match dans le corps des paragraphes (lignes trop longues).
  Échec → rejet, échelle de repli E2.
- **Provenance** : la regex retenue est stockée comme l'option
  `--chapter-regex` (E3.5) ; re-ingestion avec la même règle = même IR
  (invariant 6). L'appel LLM est journalisé (rôle, modèle, coût, latence —
  invariant observabilité) ; le JSON reçu n'est jamais exécuté ni injecté tel
  quel : compilation validée, bornes de longueur.
- **Coût** : quelques appels par fichier importé, pas par chapitre (échantillon
  de quelques dizaines de Ko) — négligeable face au pipeline de traduction.
- **Pourquoi pas plus** : faire découper directement le texte par le LLM
  (« titre + texte » par chapitre) produirait des offsets hallucinés sur long
  texte, un découpage non reproductible, et ferait de la source de vérité de
  l'IR une sortie de modèle — contraire aux invariants 1 et 6. La règle écrite
  (regex) est révisable par un humain, réutilisable sur toute l'œuvre, et
  vérifiable mécaniquement.

**Implémentation (19/10)** : `ingestion/suggest.py` (schéma `ChapterRuleSuggestion`,
`validate_chapter_rule`, `suggest_chapter_rule`), prompt `prompts/v3/chapter_rule.md`,
rôle `chapter_suggester` (models.yaml), CLI `suggest-chapter-regex`, endpoint
`POST /api/works/ingest/suggest-chapter-regex` + bouton Import, 19 tests. La
validation décide toujours : une règle rejetée ou une réponse non exploitable
rend `valid=false` avec son motif, jamais une règle appliquée de force.

## 5. Fichiers touchés

| Fichier | Changement |
|---|---|
| `src/factory/ingestion/encoding.py` | **nouveau** : `decode_text` |
| `src/factory/ingestion/parser.py` | replis E2, préambule E4, consommation de `decode_text` |
| `src/factory/ingestion/pipeline.py` | `decode_text` + propagation `encoding` |
| `src/factory/ingestion/report.py` | fatal vide, champs `encoding`/`fallback` |
| `src/factory/languages.py` | chiffres pleine largeur/romains, patterns latinisés élargis, `other` agnostique, `front_rules` |
| `src/factory/web/routers/ingest.py` + `web/schemas.py` | exposition `encoding`/`fallback`, option `chapter_regex` |
| `webui/src/pages/ImportPage.tsx` (+ `api.ts`) | affichage diagnostic, bouton E8 |
| `src/factory/cli.py` | helper E8 (`suggest-chapter-regex`) |
| `pyproject.toml` | `charset-normalizer` (épinglé) |
| `tests/…` | cf. E6 |

## 6. Ordre d'exécution et critères d'acceptation

1. E1 (encodage) + test encoding → 2. E5 (fatal visible) → 3. E2+E4 (replis,
   préambule) → 4. E3 (patterns multilingues) → 5. E6 complet → 6. E7 docs →
   7. E8 (optionnel, indépendant : améliore la saisie de `--chapter-regex` sans
   toucher au chemin d'ingestion).

**Acceptation** : pour tout fichier TXT fourni, soit une ingestion avec
`chapter_count >= 1`, `segment_count >= 1`, `total_chars > 0` et le diagnostic
(encodage + repli éventuel) affiché ; soit une erreur explicite indiquant la
cause — plus jamais un succès à zéros. Rerun sur même fichier = même IR
(idempotence, source_sha256 inchangé). `mypy --strict`, `ruff`, suite complète
verts.

## 7. Risques et garde-fous

- **Faux positifs de titres heuristiques** (une ligne courte isolée qui n'est
  pas un titre) : mitigé par la monotonie des numéros et le repli ultime
  « chapitre unique » — un découpage douteux est préférable à 0, et le rapport
  signale `fallback` pour relecture humaine.
- **Renumérotation vs détection de trous fataux** : sur le chemin des patterns
  de profil (numéros **déclarés**), trous et doublons restent fatals
  (comportement actuel préservé) ; les chemins heuristiques (E2.2/2.3) indexent
  séquentiellement et ne créent jamais de trous — le champ `renumbered` signale
  la renumérotation pour relecture humaine.
- **Stabilité des IDs** : `wNNN.cINDEX.pNNN` dépend de l'index de chapitre ; un
  changement de découpage modifie les IDs → ré-ingestion d'une œuvre existante
  reste le remplacement idempotent prévu (`persist.save_work`), mais ne pas
  re-numéroter silencieusement une œuvre déjà traduite : le re-ingest via webui
  avertit déjà (« chapitres/segments recréés »).
- **Biais de langue** : aucun mot-clé français/anglais ne doit entrer dans le
  chemin par défaut du profil `other` (revue de code dédiée sur ce point) ;
  invariant : `languages.py` reste la seule source de règles par profil.
- **Charset-normalizer** : dépendance externe — version épinglée dans
  `uv.lock`, ordre de repli déterministe si la confiance est faible.
- **E8 (assistant LLM)** : sortie jamais crue — regex compilée/validée,
  appliquée par le parser ; l'assistant est optionnel et hors `ingest_file`,
  donc son indisponibilité ou son coût ne bloque jamais une ingestion.
