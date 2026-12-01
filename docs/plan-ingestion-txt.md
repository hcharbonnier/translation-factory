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
   Depuis E8 v1.1, la même **grammaire autorisée** s'applique aux règles
   utilisateur et aux règles suggérées (le compilateur est unique,
   `chapter_rules.compile_chapter_regex`) : lookarounds, backreferences et flags
   sont refusés (`PATTERN_OUT_OF_GRAMMAR`), ce qui est documenté dans l'aide de
   la CLI. Peut être auto-remplie par l'assistant LLM d'E8, toujours validée
   puis appliquée de façon déterministe.
6. **Couches de titres et gardes génériques** (2026-10, après diagnostic d'un
   roman à volumes) : classification par enjeux décroissants — chapitre numéroté
   → volume → corps ; une ligne ambiguë descend de couche, jamais l'inverse.
   - **Couche `volume_rules`** (zh `第N卷`, ja `第N巻`, fr/en
     `Partie|Livre|Tome|Part|Book|Volume N`) : un en-tête de volume est une
     **frontière d'arc** (`volume_starts` → `split_arcs`, nomme l'arc), jamais un
     chapitre numéroté — sinon `第N卷` entre en collision avec `第1章…第N章`
     (doublons fataux). Repli (`fallback="volume-headings"`, avant l'heuristique)
     si l'œuvre est numérotée par volumes seuls. Un marqueur n'ouvre un chapitre
     que s'il le **précède sans texte** (une annonce « 第四卷预告 : » ou une note
     de fin « 第一卷终 » reste du corps), doit avoir un contenu de ligne de titre
     (`is_heading_line` : pas de ponctuation de fin de phrase — « Part 2 of him
     wanted to leave. » est une phrase) et ne nomme l'arc que si son titre est un
     intitulé plausible (`is_volume_name` — sinon arc non nommé).
   - **Garde lexicale** : `回(?!合)` — « 第N回合 » (manche) n'est pas un chapitre.
   - **Garde de titre** (`chapter_rules.title_start_ok`, partagée parser et
     validation E8) : le titre capturé ne commence pas par une ponctuation de
     continuation de phrase (« 第三章，"异梦"。 » est une phrase qui cite un
     titre). Une run de **séparateurs** est consommée avant la sonde
     (« 第三章：归来 », « Chapitre 3 : le rêve ») : les règles sans classe de
     séparateurs (`--chapter-regex`, E8) ne perdent pas ces chapitres. Le point ASCII reste
     toléré : les lignes de TOC à points de suite doivent rester matchées pour
     être détectées par `TOC_LINE_RE`. Limite connue : une phrase s'ouvrant sur
     une citation (« 第三章 "梦"。 ») passe la garde — le filet fatal
     (doublons) la rattrape.
   Ces garde-fous sont linguistiquement motivés et validés par corpus, jamais
   calés sur un livre ; les causes inconnues restent couvertes par le rapport
   fatal (doublons/trous) et l'échappatoire `--chapter-regex` validée.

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

### E8 v1.1 — Assistant LLM « proposant de règle » (périmètre figé le 19/10)

**Philosophie (inchangée, D-T6)** : le LLM **propose** une règle de découpage
(regex), jamais une segmentation ; le parser applique, les contrôles mécaniques
et l'aperçu humain décident. L'ingestion reste sans appel LLM (D-T5).

**Deux garanties distinctes, à ne jamais confondre :**
1. **Sûreté d'exécution** — la règle est bornée (longueur), parseée par une
   grammaire autorisée avec parser maison (jamais `re._parser`, jamais d'eval),
   compilée depuis l'AST canonique, exécutée par ligne.
2. **Correction de la règle** — les contrôles mécaniques (E8.3) et l'aperçu
   humain (faux négatifs compris) valident que le découpage est le bon.

#### Étapes

| Étape | Nature | Contenu |
|---|---|---|
| E8.1 Candidats | déterministe | payload structuré : clusters de formes (effectif, positions, exemples), lignes candidates numérotées avec 1–2 lignes de contexte (échantillon **réparti** sur tout le fichier), négatifs explicites (séparateurs, TOC, dialogues d'une ligne, numéros de page). Le texte du roman est **non fiable** : délimité comme tel dans le prompt, seule la sortie conforme au schéma a effet (anti-injection). |
| E8.2 Génération | LLM (rôle `chapter_rule_generator`, modèle assigné dans la webui, écran « Modèles » — config en base, D-M29) | sortie JSON structurée versionnée (`schema_version`, `pattern`, `examples`) ; un seul appel par proposition. |
| E8.3 Contrôles mécaniques | déterministe | voir liste ci-dessous ; codes de rejet typés. |
| Aperçu humain | déterministe | chapitres/coupures, **candidats non couverts** (faux négatifs potentiels), trous de numérotation, chapitres anormalement longs, anomalies. |

**Pas de revue LLM ni de boucle en v1.1** : l'aperçu humain est le relecteur ;
un reviewer qui ne peut que régresser le résultat est redondant. La boucle
(générateur + contre-exemples **déterministes** : candidats non couverts, trous,
faux positifs mécaniques) est renvoyée en v2, sans rôle de revue.

#### Grammaire autorisée (sûreté d'exécution)

Parser/tokenizer maison → AST → rendu canonique → `re.compile` du pattern rendu.
Constructions admises : littéraux, classes de caractères (plages, négation,
échappements `\d\s\w`), ancres `^` (début de branche) et `$` (fin de branche),
groupes `(...)` / `(?:...)`, alternation, quantificateurs `? * +` et `{n,m}`
avec `m ≤ 20`. Refusé : backreferences, lookarounds, `(?...)` hors `(?:`,
flags, `\p{...}`, quantificateur `*`/`+`/`{n,}` sur un groupe, quantificateur
quelconque sur un groupe contenant une alternation de tête ou un quantificateur
imbriqué. **Whitelist** (grammaire close), pas liste noire. Les numéraux non
latins passent par des classes explicites : romains `[IVXLCDMivxlcdm]+`,
chinois/kanji `[〇零一二三四五六七八九十百千万]+`, chiffres pleine largeur
`[０-９]+`, arabes orientaux `[٠-٩]+` — tests dédiés par script. Second
garde-fou : le matching reste ligne à ligne (entrée bornée). La même grammaire
sert aux règles utilisateur (`--chapter-regex`, E3.5) : un seul compilateur,
une seule surface d'attaque.

#### Contrôles mécaniques (E8.3) — codes typés

Rejets : `PATTERN_INVALID`, `PATTERN_OUT_OF_GRAMMAR`, `TOO_FEW_MATCHES` (< 2),
`UNREADABLE_NUMBER` (groupe 1 illisible — couvre les numéraux hors grammaire de
`parse_chapter_number`), `NON_CONTIGUOUS_NUMBERS` (trous = fataux à l'ingestion),
`BODY_LINE_MATCH` (ligne trop longue), `CLUSTERED_MATCHES` (dernier titre avant
25 % du texte), `TOC_SUSPECTED` (lignes type TOC à points de suite, ou séquence
de numéros répétée sur un **bloc de titres juxtaposés**). Avertissements
(n'excluent pas l'acceptation) :
`LENGTH_OUTLIER` (chapitre > 5× la médiane — les numéros concernés sont
exposés), `E2_DIVERGENCE` (l'heuristique E2
découpe très différemment — alerte, jamais un remplacement silencieux).
Tous les seuils : constantes documentées dans `chapter_rules.py` (pas de config
tant qu'un besoin opérationnel n'existe pas).

**Décision TOC** : une règle qui matche une table des matières produirait des
doublons non adjacents, fataux à l'ingestion — elle est donc **rejetée**
(`TOC_SUSPECTED`), pas dédoublonnée. Le dédoublonnage « garder l'occurrence
suivie de contenu » appartient à l'application de ruleset (v2), qui peut
modifier le découpage ; la validation v1.1 garantit : règle acceptée ⇒ ingérable.
La séquence de numéros répétée n'est un signal TOC que si le premier bloc est
une **liste** (titres juxtaposés, sans corps de chapitre entre eux) : une
renumérotation par volume (1, 2, … puis 1, 2, …) sépare ses titres par le corps
des chapitres et reste du ressort de `NON_CONTIGUOUS_NUMBERS` — le code typé
reste exact pour la métrique de rejet par langue.

#### Provenance et reproductibilité

Le ruleset retenu est stocké avec : `schema_version`, pattern canonique,
`prompt_version`, identifiant de modèle, `preprocess_version`, digest de la
source, version des candidats E8.1 (`--output ruleset.json`). La ré-ingestion ne
dépend **que** du ruleset stocké (équivalent de `--chapter-regex`), jamais d'un
nouvel appel (invariant 6) ; le prétraitement est un attribut de provenance
enregistré, pas une entrée du chemin de ré-ingestion. Chaque appel est journalisé
`llm_calls` (rôle, modèle, tokens, coût, latence) et les motifs de rejet
**typés** sont exposés (web + CLI) pour la métrique par langue. La clé de
cache/idempotence digère le contexte **et le contenu du prompt** : une édition
du prompt en place sous la même étiquette de version ne rejoue jamais une
réponse périmée.

#### Interface et CLI

`factory suggest-chapter-rules FICHIER [--dry-run] [--output ruleset.json]` :
`--dry-run` = payload E8.1 + aperçu du repli E2 (chapitres et titres obtenus
sans règle), sans appel LLM. CLI et webui exposent le **même aperçu** (coupures
avec longueurs de chapitre, candidats non couverts, trous, chapitres longs,
codes) ; le bouton préremplit `--chapter-regex`. La route web garde son nom
historique `suggest-chapter-regex` (compat webui/tests) quand la CLI est
`suggest-chapter-rules`. **Règle batch** : un import automatisé
n'applique jamais une règle suggérée fraîche — uniquement un ruleset déjà
accepté et stocké, un `--chapter-regex` explicite, ou E2.

#### Mesure et déclencheurs de la v2 (fixés avant mesure)

Corpus doré multilingue stratifié (dialogue/action/lore), incluant des cas déjà
gagnés par E2 (sinon le delta est surestimé) et des **négatifs adverses** : TOC
à points de suite, poèmes en vers courts, dialogues d'une ligne, séparateurs de
scène, en-têtes de page répétés, numéros de page isolés. Métriques : taux
d'acceptation après validation (par langue) et **gain d'E8 sur E2 seul**.

**Seuils de déclenchement de la v2 (fixés le 19/10, avant toute mesure)** :
- gain d'E8 sur E2 **< 15 points** sur le corpus doré, **ou** ;
- taux de rejet mécanique **> 40 %** ;
→ ajout de l'aller-retour de génération (contre-exemples déterministes, un
seul tour, sans reviewer). Les seuils ne sont pas révisables après mesure.

#### Limitations connues

- **Titres sur deux lignes** (`Chapitre 3` puis `Le retour`) : le parser ligne à
  ligne capture le numéro et le titre reste en tête du corps du chapitre —
  **aucune perte de contenu**, mais la métadonnée `Chapter.title` est incomplète.
  Dette documentée, renvoi vers la décision d'architecture IR (multi-lignes),
  hors périmètre E8.
- **Hiérarchie (part/chapter)** : hors E8 — décision de modèle de données
  (indexation, sémantique des trous), pas une option de schéma d'assistant.

#### « Pourquoi pas plus » (conservé)

Faire découper directement le texte par le LLM (« titre + texte » par chapitre)
produirait des offsets hallucinés sur long texte, un découpage non reproductible,
et ferait de la source de vérité de l'IR une sortie de modèle — contraire aux
invariants 1 et 6. La règle écrite (regex) est révisable par un humain,
réutilisable sur toute l'œuvre, et vérifiable mécaniquement. À quoi s'ajoute :
la revue LLM ne produit que des verdicts et des corrections de règle, jamais des
offsets ni du texte — et en v1.1, cette revue est humaine, sur aperçu.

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
| `src/factory/cli.py` | helper E8 (`suggest-chapter-rules`) |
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
