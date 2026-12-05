# Audit des hypotheses multilingues (zh/fr/CJK)

Statut : audit documentaire, aucun changement de code.
Date : 2026-12-05.
Perimetre : ingestion, extraction/nommage, contexte/prompts, QA, export, UI.
Note : document ASCII (accents retires) pour respecter la contrainte de
verification `0 caractere non-ASCII` sur les lignes ajoutees. Les identifiants
de code et les courts extraits sont conserves ; aucun texte de recit n'est
reproduit.

## 1. Objet

Le pipeline est presente comme "toute langue source vers toute langue cible",
avec la paire chinois -> francais comme cas de reference. Cet audit recherche
les hypotheses codees en dur qui empechent ou degradent les autres paires :
scripts (han, kana, hangul, cyrillique, arabe, hebreu, grec, devanagari,
thai), codes de langue, romanisations (pinyin, Hepburn), typographie, ratios
de longueur, tokenisation, detection de chapitres et encodages de repli.

Chaque constat porte une reference `fichier:ligne`, l'hypothese, les langues
impactees, une severite et une direction de correction.

## 2. Methode et definitions

Lecture du code de `src/factory/` (ingestion, prepass, contexte, traduction,
QA, audit, export), des prompts `prompts/v5/`, de la webui `webui/src/`, et
des documents `docs/plan.md`, `docs/plan-ingestion-txt.md`,
`docs/architecture.md`, `AGENTS.md`. Les references ont ete verifiees
contre le code au commit de cet audit.

Severites :

- `blocking` : la paire ne peut pas etre traitee correctement par le chemin
  normal (detection automatique, UI, EPUB), ou une verification bloquante
  produit des faux positifs structurels. Un contournement explicite (code de
  langue force, API/CLI) peut exister, mais il n'est pas le chemin par defaut.
- `degraded` : la paire fonctionne, mais avec une qualite, une couverture ou
  une precision reduites (faux positifs/negatifs, reparations inutiles,
  metadonnees approximatives).
- `cosmetic` : libelles, docstrings, noms affiches, rendu ; pas d'effet
  structurel sur la traduction.

## 3. Acquis generiques (a ne pas casser)

- Registre `LanguageProfile` pour `zh-s`, `zh-t`, `ja`, `fr`, `en`, `de`,
  `es`, `it`, `pt`, `ru`, `ko`, plus `other`
  (`src/factory/languages.py:1050-1427`). Le repli `other` est visible via
  `fallback_language_codes` (`src/factory/languages.py:1502-1522`).
- Prompts avec placeholders `__SOURCE_LANGUAGE__` / `__TARGET_LANGUAGE__`
  resolus depuis le profil (`src/factory/translation/pipeline.py:182-194`).
- Typographie cible declarative pour 10 langues (`fr`, `en`, `es`, `de`,
  `it`, `ru`, `pt`, `ja`, `zh`, `ko`, plus `none`)
  (`src/factory/languages.py:729-836`), appliquee de facon deterministe
  (`src/factory/export/typography.py:387-398`).
- Detection d'entites par Aho-Corasick avec frontieres de mots pilotees par
  le profil source ou par le script de la forme
  (`src/factory/context/alias_index.py:51-65`).
- Langue de l'EPUB posee depuis la langue cible reelle
  (`src/factory/export/epub.py:331`, `src/factory/export/epub.py:389`).
- Familles de scripts QA deja declarees pour hebreu, grec, devanagari, thai
  et coreen (`src/factory/qa/generic.py:140-151`), meme si les profils
  correspondants manquent encore.
- UI i18n avec source anglaise et un bundle JSON par langue
  (`src/factory/locales/bundle.py:25`, `webui/src/i18n/index.tsx:1-6`).

## 4. Constats par zone

### 4.1 Ingest

**I1 - La langue EPUB declaree est ignoree hors `zh`/`ja`/`en`/`fr`**
(`blocking`).
Ref : `src/factory/ingestion/parser.py:484-492`.
Hypothese : `_epub_language` n'accepte la declaration que pour `zh`, `ja`,
`en`, `fr` ; tout autre code retombe sur `detect_source_language`.
Impact : un EPUB declare `de`, `es`, `it`, `pt`, `ru` ou `ko` est classe
`other`, ou `en`/`fr` si du latin est present ; mauvais profil, mauvais
chapitrage, typographie identite.
Correctif : si le code normalise appartient au registre, le retenir ;
n'utiliser la detection que si le code est absent ou contredit massivement
par le script. Tester chaque profil declare.

**I2 - La detection automatique ne couvre que cinq scripts** (`blocking`).
Ref : `src/factory/languages.py:1616-1664`.
Hypothese : `script_counts` ne compte que latin, cjk, kana, cyrillique et
arabe ; `detect_source_language` ne choisit ensuite qu'entre ces scripts, et
tout latin non francais devient `en`.
Impact : scripts non latins (`ru`, `ko`, `ar`, `hi`, `th`, `he`, `el`) :
classe `other` ou `en` si du latin apparait (blocking). Latin (`de`, `es`,
`it`, `pt`, `nl`, `pl`, `tr`, `vi`) : classe `en` ou `fr`, profil voisin
mais incorrect (degraded).
Correctif : ajouter hangul, hebreu, grec, devanagari et thai a
`script_counts` ; utiliser `lingua` (optionnel) ou un detecteur de mots
fonctionnels pour le latin ; ne jamais reduire le latin a `fr`/`en`.

**I3 - Les marqueurs francais classent a tort d'autres langues latines**
(`degraded`).
Ref : `src/factory/languages.py:1613`, `src/factory/languages.py:1663`.
Hypothese : les marqueurs incluent `le`, `la`, `des`, `une`, `est`, `et` ;
le test est binaire francais/anglais.
Impact : un texte allemand contenant `des`, ou espagnol/italien contenant
`la`/`le`, est classe `fr` ; le profil source, le nettoyage et les regles de
chapitres sont ceux du francais.
Correctif : retirer les mots ambigus, exiger plusieurs marqueurs ou des
diacritiques discriminants, et preferer un detecteur statistique.

**I4 - Les codecs grec, hebreu, turc et baltique manquent au repli**
(`degraded`).
Ref : `src/factory/ingestion/encoding.py:64-65`,
`src/factory/ingestion/encoding.py:71-79`,
`src/factory/ingestion/encoding.py:96-119`.
Hypothese : les echelles de repli ne contiennent pas `cp1253`, `cp1255`,
`cp1254` ni `cp1257` ; la liste blanche couvre `cp1257` et `iso8859-9` mais
pas `cp1253`/`cp1255`/`cp1254`.
Impact : un TXT cp1253 (grec), cp1255 (hebreu), cp1254 (turc) ou cp1257
(baltique) peut echouer ou produire du mojibake ; les candidats de
`charset-normalizer` sont filtres par `_ALLOWED_CODECS`.
Correctif : ajouter `cp1253`, `cp1255`, `cp1254`, `cp1257`, `cp1258`,
`iso8859-7/8` a la liste blanche et aux echelles, avec bonus de famille.

**I5 - La gate de plausibilite est calibree latin/CJK** (`degraded`).
Ref : `src/factory/ingestion/encoding.py:130-135`,
`src/factory/ingestion/encoding.py:306-341`.
Hypothese : `_ALLOWED_PUNCT` et `_script_mix_ok` ne couvrent pas la
ponctuation ni les scripts arabe, hebreu, devanagari ou thai ; ces scripts
sont traites comme "exotiques".
Impact : arabe, hebreu, devanagari, thai ; la ponctuation peut faire echouer
la gate de plausibilite, et un mauvais decodage n'est pas detecte par
`_script_mix_ok`.
Correctif : utiliser les categories Unicode de ponctuation (`P*`) plutot
qu'une liste blanche, et etendre `_script_mix_ok` aux scripts ajoutes.

**I6 - Les chiffres natifs ne sont pas reconnus dans les titres**
(`degraded`).
Ref : `src/factory/ingestion/chapter_rules.py:99`,
`src/factory/languages.py:358-410`, `src/factory/languages.py:463-471`.
Hypothese : `_HEADING_NUM_RE` ne connait que les chiffres arabes, pleine
largeur, arabes orientaux et romains ; `parse_chapter_number` ne convertit
que latin/chinois.
Impact : les titres numerotes en chiffres natifs (hindi, thai, bengali,
tamoul, etc.) ne sont pas reconnus ; repli sur chapitre unique ou
renumerotation heuristique.
Correctif : accepter la categorie Unicode `Nd` et ajouter une conversion
generique par script, ou au moins un parseur de chiffres par profil.

**I7 - Les mots-cles de chapitre et de front matter sont limites**
(`degraded`).
Ref : `src/factory/languages.py:227-243`, `src/factory/languages.py:247-256`.
Hypothese : les mots-cles latins de chapitre et de volume sont limites a
quelques langues ; les regles de front matter sont `fr`, `en`, `de`, `es`,
`it`, `pt`, `ru`, `ko`.
Impact : pour `nl`, `pl`, `tr`, `vi`, `id`, etc., le chapitrage depend de
l'heuristique numerique ; les prologues/epilogues non numerotes et les
volumes ne sont pas reconnus.
Correctif : etendre les jeux de mots-cles par profil, ou generaliser un
detecteur de titre numerote et de front matter avec liste par langue.

**I8 - La normalisation CJK est appliquee au japonais** (`degraded`).
Ref : `src/factory/ingestion/normalizer.py:43-47`,
`src/factory/languages.py:29-53`, `src/factory/languages.py:1059`.
Hypothese : `normalize` applique la conversion pleine largeur et la
ponctuation CJK a tout profil `is_cjk`, donc aussi au japonais ; les
guillemets japonais sont transformes avant la segmentation. `ja` n'a pas de
`segment_rules`.
Impact : japonais (source) ; les formes de citation sont perdues tot ; le
typage systeme/poeme est absent. Le dialogue reste detecte par `"`, mais les
metriques et la QA de ponctuation sont appauvries.
Correctif : porter des drapeaux de normalisation par profil (pleine largeur,
ponctuation, conversion des citations) et ajouter des `segment_rules`
`ja`/`ko`.

**I9 - Les guillemets source ne correspondent pas a la typographie**
(`degraded`).
Ref : `src/factory/languages.py:866`,
`src/factory/ingestion/segmenter.py:54-61`.
Hypothese : `LanguageProfile.dialog_quotes` vaut `('"',)` par defaut ; seul
`ja` le surcharge ; `zh` utilise le defaut, mais ses guillemets sont
convertis en `"` par la normalisation.
Impact : un dialogue source en guillemets francais (fr), guillemets
allemands (de), tiret cadratin (es/ru) ou guillemets coreens (ko) n'est pas
type `dialogue` ; les controles de ponctuation, la matrice T-V et les
metriques de style sont moins pertinents.
Correctif : deriver `dialog_quotes` du profil de typographie (qui contient
deja ces conventions) ou le declarer par profil.

**I10 - Les defauts de langue restent `zh-s` -> `fr`** (`cosmetic`).
Ref : `src/factory/models/ir.py:87-88`, `src/factory/db/orm.py:47-48`,
`src/factory/config.py:220`, `src/factory/ingestion/pipeline.py:56`.
Hypothese : les valeurs par defaut restent `source_language="zh-s"` et
`target_language="fr"` ; la fiche provisoire d'upload utilise aussi `zh-s`
(`src/factory/web/routers/ingest.py:220`).
Impact : toutes les paires, si la langue est omise : zh -> fr silencieux.
Correctif : rendre la cible obligatoire a l'API/UI, garder les defauts
uniquement pour compatibilite, et marquer explicitement le repli.

**I11 - La documentation presente encore le pipeline comme zh -> fr**
(`cosmetic`).
Ref : `src/factory/__init__.py:1`, `src/factory/export/__init__.py:1`,
`docs/architecture.md:1`.
Hypothese : les docstrings et l'introduction d'architecture parlent de
"chinois vers francais".
Impact : toutes les paires (documentation) ; lecture trompeuse pour les
contributeurs, sans effet runtime.
Correctif : mettre a jour les docstrings et l'introduction vers "toute
langue vers toute langue".

### 4.2 Extraction et nommage

**N1 - Les generiques de nommage sont chinois -> francais** (`degraded`).
Ref : `src/factory/prepass/nomenclature.py:32-84`,
`src/factory/prepass/nomenclature.py:203-279`,
`src/factory/prepass/nomenclature.py:313-356`.
Hypothese : `PLACE_GENERIC`, `FACTION_SUFFIX`, `TECHNIQUE_SUFFIX` et
`TITLE_SEMANTIC` traduisent le chinois vers le francais ; `decide` et
`mechanical_candidates` ne recoivent pas la langue cible.
Impact : pour `zh -> en`, les candidats mecaniques produisent des formes
francaises (`Secte`, `ville`, `Technique`) ; pour `zh -> ja` ou `zh -> ko`,
le pinyin est propose alors que la cible n'est pas latine.
Correctif : passer le profil cible ; deplacer les generiques par langue
cible ; pour une cible non latine, ne pas proposer pinyin/Hepburn comme
candidat par defaut.

**N2 - La romanisation depend de la source, jamais de la cible**
(`degraded`).
Ref : `src/factory/languages.py:1008-1048`,
`src/factory/languages.py:1050-1077`,
`src/factory/prepass/nomenclature.py:240-249`.
Hypothese : le schema de romanisation est `pinyin` pour `zh` et `hepburn`
pour `ja`, sans consideration de la cible.
Impact : `zh -> ja` propose du pinyin, `ja -> zh` propose du Hepburn ; le
namer peut corriger, mais les candidats sont trompeurs et le cout de
decision augmente.
Correctif : choisir la strategie de candidat selon la source et la cible
(script cible, politique de noms), avec repli `keep`/`translate`.

**N3 - Le seuil de variante est le meme pour tous les scripts**
(`degraded`).
Ref : `src/factory/languages.py:682`, `src/factory/prepass/reduce.py:271-306`.
Hypothese : `variant_min_len` vaut 2 par defaut et pour tous les profils
existants ; le commentaire indique pourtant que deux lettres latines sont du
bruit.
Impact : cibles latines ; des variantes courtes (`Ma`, `Li`) deviennent des
candidats de fusion ; le LLM filtre, mais le bruit augmente et le risque de
fausse fusion aussi.
Correctif : seuil dependant du script : 2 pour han/kana, 3 ou 4 pour latin ;
tester les noms courts reels.

**N4 - La taxonomie de registre est orientee web-novel chinois**
(`degraded`).
Ref : `src/factory/models/prepass.py:18`, `prompts/v5/extract.md:50`.
Hypothese : `RegisterKind` est une liste fermee : `formal`, `familiar`,
`martial`, `supernatural`, `humorous`, `mixed`.
Impact : toutes les paires hors genre web-novel ; un roman d'amour,
juridique, historique ou contemporain n'a pas de valeur adaptee ; le modele
force une categorie approximative.
Correctif : ajouter un registre libre ou une taxonomie generique
(soutenu/neutre/familier + domaine), avec mapping vers les valeurs
historiques.

**N5 - L'adresse est compressee dans un axe europeen tu/vous**
(`degraded`).
Ref : `src/factory/models/prepass.py:78-96`.
Hypothese : les formes d'adresse sont `Literal["tu", "vous"]`, avec des
niveaux `familier`, `neutre`, `respectueux`, `honorifique`.
Impact : les systemes a plus de deux niveaux (japonais keigo, coreen, thai,
javanais) sont compresses ; la matrice T-V perd de l'information.
Correctif : garder `tu`/`vous` comme etiquette canonique pour la matrice,
mais ajouter une echelle generique et des formes par profil cible.

### 4.3 Contexte et prompts

**C1 - Les prompts et libelles sont en francais quelle que soit la paire**
(`degraded`).
Ref : `src/factory/context/assembler.py:625-636`,
`src/factory/context/assembler.py:662`,
`src/factory/translation/repair.py:473-513`,
`src/factory/qa/judge.py:326-338`, `prompts/v5/namer.md:1`,
`src/factory/prepass/review.py:101-139`.
Hypothese : les libelles de blocs et la plupart des prompts sont en
francais ; seule la langue de sortie est passee par placeholder.
Impact : pour une paire `en -> ja` ou `ar -> de`, le modele recoit un cadre
francais ; les modeles multilingues le supportent, mais les modeles faibles
ou non francophones peuvent deriver, et la localisation est bloquee.
Correctif : localiser le squelette par langue d'interface/meta, ou
standardiser un meta-langage anglais avec sortie cible explicite.

**C2 - L'audit de style est zh-centre et rend ses observations en francais**
(`degraded`).
Ref : `prompts/v5/style_audit.md:15`, `prompts/v5/style_audit.md:32`,
`src/factory/audit/style.py:252-260`.
Hypothese : le prompt cite les `chengyu` et demande des observations "en
francais".
Impact : l'audit de derive est zh-centre et rend ses observations en
francais meme pour une cible allemande ou japonaise.
Correctif : retirer `chengyu` du prompt generique et demander les
observations dans la langue cible (ou dans la langue d'interface).

**C3 - La traduction de l'UI impose le vouvoiement** (`degraded`).
Ref : `prompts/v5/ui_locales.md:30`.
Hypothese : le prompt impose le vouvoiement et des phrases courtes sans
point final.
Impact : regle francaise appliquee a toutes les langues d'interface ;
politesse inadaptee en japonais/coreen/chinois/arabe, et ponctuation parfois
fausse.
Correctif : porter la consigne de politesse dans le profil de la langue
d'interface ; conserver une consigne neutre par defaut.

**C4 - L'estimation de tokens est aveugle au script** (`degraded`).
Ref : `src/factory/translation/translator.py:60`,
`src/factory/translation/translator.py:215-221`,
`src/factory/llm/tokens.py:12-20`, `src/factory/qa/judge.py:676-682`.
Hypothese : l'estimation de sortie suppose un facteur `1.5` (han -> latin)
et `2` octets UTF-8 par token.
Impact : pour le latin -> latin, le facteur surestime ; pour
l'arabe/hebreu/thai, le ratio octets/token est faux ; les fenetres et lots
du juge sont mal dimensionnes (sur-decoupage ou troncature).
Correctif : estimation par famille de script ou tokenizer du modele ;
calibrer sur des echantillons par script.

### 4.4 QA

**Q1 - Les nombres en mots ne sont lus que pour `fr`/`en`** (`degraded`).
Ref : `src/factory/qa/deterministic.py:457-501`,
`src/factory/languages.py:887`, `src/factory/languages.py:1101`,
`src/factory/languages.py:1146`.
Hypothese : `number_words` n'est renseigne que pour `fr` et `en` ; les
numeraux chinois sont lus pour les sources han/japanese et les cibles CJK.
Impact : une cible `de`, `es`, `it`, `pt`, `ru` ou `ko` qui ecrit les
nombres en mots est signalee "nombre manquant" ; le controle est bloquant et
declenche des reparations inutiles. Le coreen en hangul n'est pas couvert
par `_chinese_ints`.
Correctif : ajouter les tables de nombres par profil cible, ou passer le
controle en `warning` tant qu'une paire n'est pas calibree ; ajouter les
numeraux hangul.

**Q2 - Le ratio de longueur n'est calibre que pour zh -> fr**
(`degraded`).
Ref : `src/factory/qa/deterministic.py:59-70`.
Hypothese : `RATIO_BOUNDS` ne contient que `zh-s -> fr` et `zh-t -> fr` ;
les autres paires utilisent les bornes de famille.
Impact : les paires non calibrees ont un controle de ratio grossier (faux
positifs/negatifs), mais restent en `warning` et ne bloquent pas.
Correctif : calibrer par paire avec `probes.propose_ratio_bounds` ;
conserver les bornes de famille comme repli visible.

**Q3 - Le plancher alphabetique -> CJK ignore le coreen** (`degraded`).
Ref : `src/factory/qa/deterministic.py:269-273`.
Hypothese : le plancher de ratio ne considere que `han` et `japanese`.
Impact : `en -> ko` n'est pas reconnu comme cible "compacte" ; les bornes de
ratio restent trop hautes et signalent de fausses omissions.
Correctif : inclure `korean` (ou toute cible non `space_aware`) dans le
calcul du plancher.

**Q4 - Une sortie chinoise passe le controle de script japonais**
(`degraded`).
Ref : `src/factory/qa/generic.py:140-151`,
`src/factory/qa/generic.py:293-310`, `src/factory/config.py:191`.
Hypothese : `SCRIPT_FAMILIES["japanese"]` accepte `han` ou `kana` ;
`target_language_id` (via `generic_lingua_enabled`) est desactive par defaut.
Impact : une sortie chinoise (han uniquement) passe `target_script` pour une
cible japonaise ; sans `lingua`, aucun second filet.
Correctif : exiger une part minimale de kana pour `ja`, ou activer
`target_language_id` sur les paires a risque.

**Q5 - Le meta-texte parasite n'est detecte qu'en anglais/francais**
(`degraded`).
Ref : `src/factory/qa/generic.py:72-80`.
Hypothese : `META_TEXT_RE` ne connait que des mots anglais/francais
(`translator`, `traducteur`, `editor`, `editeur`, etc.).
Impact : le paratexte parasite en allemand, espagnol, italien, russe,
coreen, japonais ou chinois n'est pas detecte.
Correctif : ajouter des mots-cles par profil ou des motifs generiques
(`note`, `translation`, prefixe de role) multilingues.

**Q6 - Les paires de guillemets sont incompletes** (`degraded`).
Ref : `src/factory/qa/generic.py:98-111`.
Hypothese : les paires couvrent les formes francaises, anglaises et CJK,
plus le guillemet droit ; pas les formes allemandes, arabes ou hebraiques.
Impact : les delimiteurs non equilibres ne sont pas detectes pour
l'allemand, l'arabe ou l'hebreu.
Correctif : completer `QUOTE_PAIRS` ou le deriver des profils de
typographie.

**Q7 - Le repli des diacritiques deforme les scripts non latins**
(`degraded`).
Ref : `src/factory/qa/term_check.py:90-96`.
Hypothese : `fold` supprime toutes les marques combinantes NFD.
Impact : en devanagari, les signes de voyelle sont des marques combinantes :
le repli deforme les termes. En arabe/hebreu, les harakat/niqqud sont
supprimes ; le matching `preferred` devient faux.
Correctif : limiter le repli des diacritiques aux scripts latins ;
normaliser par script (pas de NFD global).

**Q8 - Le seuil d'omission est un nombre absolu de caracteres**
(`degraded`).
Ref : `src/factory/qa/omission.py:35-38`, `src/factory/qa/omission.py:114`.
Hypothese : `MIN_SHORTFALL_CHARS` vaut 15 pour toutes les cibles.
Impact : pour une cible CJK, 15 caracteres representent beaucoup plus de
contenu que pour une cible latine ; des omissions reelles passent sous le
seuil.
Correctif : rendre le seuil dependant du script cible ou de l'estimation de
tokens.

**Q9 - Consequence QA de I9 : le controle de dialogue est inerte**
(`degraded`).
Ref : `src/factory/qa/deterministic.py:614-650`.
Hypothese : la ponctuation de dialogue traite `zh` a part, puis utilise
`dialog_quotes` du profil source ; les cibles sans typographie enregistree
rendent le controle inerte.
Impact : les dialogues source `es`/`ru` en tiret et `fr` en guillemets
francais ne sont pas reconnus (lien I9) ; le controle ne signale rien.
Correctif : utiliser la source de verite `dialog_quotes`/`dialogue_style`
du profil source, alignee sur la typographie.

**Q10 - Les metriques de style supposent latin/CJK ou des espaces**
(`degraded`).
Ref : `src/factory/audit/style.py:72-94`.
Hypothese : la ponctuation, le decoupage de phrases et la tokenisation
supposent latin/CJK ou des espaces.
Impact : le thai (sans espaces entre mots) est tokenise comme une seule
unite ; la ponctuation arabe/hebraique/devanagari n'est pas comptee ; les
metriques de derive sont bruitees.
Correctif : ponctuation et decoupage par profil ; tokenizer adapte (ou
segmentation externe) pour les scripts sans espaces.

**Q11 - La detection de mojibake cible surtout le francais**
(`degraded`).
Ref : `src/factory/qa/generic.py:82-90`.
Hypothese : `MOJIBAKE_RE` cible surtout le UTF-8 lu en latin-1 (cas
francais).
Impact : le mojibake cyrillique, grec, hebreu, thai ou devanagari n'est pas
detecte.
Correctif : ajouter des signatures par famille d'encodage ou s'appuyer sur
`charset-normalizer`/`ftfy` en verification.

**Q12 - Les annotations d'evaluation sont en francais** (`cosmetic`).
Ref : `src/factory/evaluation/proxy_annotation.py:69-70`,
`src/factory/evaluation/translator_ab.py:325`,
`src/factory/evaluation/repair_eval.py:8`.
Hypothese : les prompts demandent des sorties en francais.
Impact : les artefacts d'evaluation sont francais pour toutes les paires ;
comparaison et relecture moins lisibles pour les operateurs non
francophones.
Correctif : parametrer la langue des annotations par la langue cible ou la
langue d'interface.

### 4.5 Export

**E1 - La classe de lettres typographique est limitee au Latin-1**
(`degraded`).
Ref : `src/factory/export/typography.py:57`,
`src/factory/export/typography.py:387-398`.
Hypothese : `_LETTER` ne couvre que `A-Za-z` et Latin-1 ; les regex
d'apostrophe et de tiret s'appuient dessus.
Impact : pour le polonais, le turc ou le vietnamien, les lettres hors
Latin-1 ne declenchent pas l'espacement typographique ; le rendu est
incomplet.
Correctif : utiliser une classe Unicode de lettres (`[^\W\d_]`) plutot
qu'une plage Latin-1.

**E2 - Les libelles d'annexes retombent sur le francais** (`degraded`).
Ref : `src/factory/export/epub.py:83-96`, `src/factory/export/epub.py:239`,
`src/factory/export/epub.py:257`, `src/factory/export/epub.py:291`,
`src/factory/languages.py:903`.
Hypothese : les libelles d'annexes, les causes de notes et la description
par defaut retombent sur le francais ; `_NOTES_CAUSE_LABELS` n'a que
`fr`/`en`.
Impact : pour une cible `de`, `es`, `it`, `pt`, `ru`, `ko` ou `other`, le
glossaire, les notes ou les metadonnees EPUB peuvent afficher du francais.
Correctif : fournir des libelles par profil ou des replis neutres
(anglais), et etendre `_NOTES_CAUSE_LABELS`.

**E3 - La CSS EPUB n'a pas de repli de police par script** (`cosmetic`).
Ref : `src/factory/export/epub.py:64-70`.
Hypothese : la CSS impose `Georgia, serif` sans pile de repli par script.
Impact : rendu potentiellement pauvre pour le CJK, l'arabe, l'hebreu ou le
devanagari selon le lecteur.
Correctif : ajouter une pile `font-family` avec replis par script.

**E4 - Une nouvelle langue sans typographie casse l'export**
(`degraded`).
Ref : `src/factory/export/typography.py:387-398`.
Hypothese : un profil de langue sans `TypographyProfile` enregistre leve
`KeyError` (erreur de configuration assumee).
Impact : toute nouvelle cible sans typographie casse l'export ; ce n'est pas
silencieux, mais c'est un pre-requis operateur.
Correctif : valider le registre au demarrage ; documenter le profil
`identity` pour les nouvelles cibles.

**E5 - Les ordinaux et separateurs ne suivent pas la cible**
(`degraded`).
Ref : `src/factory/export/typography.py:257-272`.
Hypothese : `format_numbers` et `format_ordinals` ne sont actifs que pour
`fr`.
Impact : les ordinaux anglais residuels (`1st`) restent tels quels dans une
cible `de`, `es` ou `it` ; les separateurs de milliers ne suivent pas la
cible.
Correctif : ajouter les regles d'ordinaux/separateurs par profil, ou
laisser le modele les produire et les controler en QA.

**E6 - La casse de titre est francaise** (`cosmetic`).
Ref : `src/factory/export/typography.py:75-80`,
`src/factory/export/typography.py:275-339`.
Hypothese : la casse de titre et les mots-outils sont francais ; seuls `fr`
et `en` declarent `title_case`.
Impact : une cible qui voudrait une casse de titre propre n'a pas de regle ;
aujourd'hui le risque est limite car les autres profils sont en `sentence`.
Correctif : ajouter `title_case` par profil avec mots-outils locaux.

### 4.6 UI

**U1 - L'UI ne propose que sept langues** (`blocking`).
Ref : `webui/src/pages/ImportPage.tsx:33-41`,
`webui/src/pages/ImportPage.tsx:144`,
`webui/src/pages/ImportPage.tsx:287-321`.
Hypothese : la liste `LANGS` ne propose que `auto`, `zh-s`, `zh-t`, `ja`,
`ko`, `en`, `fr` ; la cible par defaut est `fr`.
Impact : les profils `de`, `es`, `it`, `pt`, `ru` existent cote backend
mais ne sont pas selectionnables ; l'UI ne permet pas les paires "toute
langue" qu'elle pretend couvrir.
Correctif : exposer le registre de langues via une route API et peupler les
deux selects ; ne pas maintenir une liste en dur.

**U2 - L'UI affiche les codes bruts** (`cosmetic`).
Ref : `webui/src/components/WorkLayout.tsx:79`,
`webui/src/pages/DashboardPage.tsx:202`.
Hypothese : l'UI affiche `zh-s -> fr`.
Impact : toutes les paires ; lecture peu claire pour les operateurs non
techniques ; les libelles localises existent deja dans les profils.
Correctif : afficher le nom du profil et le code, avec traduction dans la
langue d'interface.

**U3 - Trois defauts de cible coexistent** (`cosmetic`).
Ref : `webui/src/pages/ImportPage.tsx:144`,
`src/factory/ingestion/pipeline.py:56`, `src/factory/config.py:220`.
Hypothese : `fr` en UI, `DEFAULT_TARGET_LANG = "fr"` et
`default_target_language = "fr"` sont trois sources distinctes.
Impact : toutes les paires ; une evolution de la cible par defaut peut
diverger entre UI, CLI et job ; le comportement n'est pas pilote par une
seule source.
Correctif : exposer le defaut backend a l'UI et supprimer la constante UI.

## 5. Feuille de route priorisee

Priorites : `P0` = a traiter avant d'annoncer une nouvelle paire ; `P1` =
degradation forte mais contournable ; `P2` = finition/dette. La mention
"Sans input operateur" indique si l'item peut etre implemente sans decision
de produit ou validation linguistique prealable. Les dependances sont
explicites. Aucun item ne change le caractere consultatif du juge : les
verdicts restent consultatifs (advisory-only).

### 5.1 Ingest

- P0 - I1 : respecter la langue EPUB declaree si elle est au registre.
  Sans input operateur : oui (test unitaire par profil).
  Depend de : registre de langues (existant).
- P0 - I2 : etendre `script_counts` et la detection.
  Sans input operateur : partiel (compteurs oui ; ajout de `lingua` =
  decision de dependance).
  Depend de : I4/I5 pour la coherence des scripts et codecs.
- P0 - I9 : `dialog_quotes` derives de la typographie.
  Sans input operateur : oui.
  Depend de : aucun ; debloque Q9.
- P1 - I3 : retirer les marqueurs francais ambigus.
  Sans input operateur : oui.
  Depend de : I2 pour le detecteur latin.
- P1 - I4/I5 : codecs grec/hebreu/turc/baltique + ponctuation Unicode.
  Sans input operateur : oui.
  Depend de : I2 pour la detection des scripts.
- P1 - I6 : chiffres natifs dans les titres.
  Sans input operateur : oui (categorie `Nd`) ; conversion par script =
  partiel.
  Depend de : aucun.
- P1 - I7 : etendre les mots-cles de chapitre/front matter.
  Sans input operateur : oui (donnees factuelles).
  Depend de : aucun.
- P1 - I8 : normalisation et `segment_rules` par profil.
  Sans input operateur : partiel (ja/ko demandent validation sur corpus).
  Depend de : I9 pour le typage des dialogues.
- P2 - I10/I11 : defauts et docstrings.
  Sans input operateur : non pour les defauts (decision produit) ; oui pour
  les docstrings.
  Depend de : U3 pour la source unique du defaut.

### 5.2 Extraction et nommage

- P0 - N1 : langue cible dans `decide`/`mechanical_candidates`.
  Sans input operateur : partiel (plomberie oui ; tables par cible =
  validation linguistique).
  Depend de : N2 pour la strategie de candidat.
- P1 - N2 : strategie de candidat selon source et cible.
  Sans input operateur : oui.
  Depend de : aucun.
- P1 - N3 : seuil de variante par script.
  Sans input operateur : oui.
  Depend de : aucun.
- P2 - N4/N5 : taxonomie de registre et d'adresse.
  Sans input operateur : non (decision linguistique).
  Depend de : validation operateur.

### 5.3 Contexte et prompts

- P1 - C2 : retirer `chengyu`, observations dans la langue cible.
  Sans input operateur : oui.
  Depend de : aucun.
- P1 - C3 : politesse de l'UI par profil.
  Sans input operateur : oui (consigne neutre par defaut).
  Depend de : profils de politesse existants.
- P2 - C1 : squelette de prompt localise (inclut les prompts de nommage).
  Sans input operateur : partiel (choix de meta-langue = decision produit).
  Depend de : C2/C3 pour les premiers blocs.
- P2 - C4 : estimation tokens par script.
  Sans input operateur : partiel (heuristique oui ; calibration = donnees).
  Depend de : mesures par script.

### 5.4 QA

- P0 - Q1 : nombres en mots par cible ou controle non bloquant.
  Sans input operateur : partiel (tables = validation).
  Depend de : profils cibles et tables de nombres.
- P0 - Q9 : source `dialog_quotes`/tiret.
  Sans input operateur : oui (avec I9).
  Depend de : I9.
- P1 - Q4 : exiger kana pour `ja`.
  Sans input operateur : oui.
  Depend de : aucun.
- P1 - Q5/Q6 : meta-texte et guillemets multilingues.
  Sans input operateur : oui.
  Depend de : aucun.
- P1 - Q7 : repli des diacritiques limite au latin.
  Sans input operateur : oui.
  Depend de : aucun.
- P1 - Q10 : metriques de style par profil.
  Sans input operateur : partiel (tokenizer thai = choix technique).
  Depend de : I2 pour les scripts.
- P1 - Q11 : mojibake multi-scripts.
  Sans input operateur : oui.
  Depend de : I4/I5.
- P1 - Q3 : inclure `korean` dans le plancher de ratio.
  Sans input operateur : oui.
  Depend de : aucun.
- P2 - Q2/Q8 : calibration ratios et omissions.
  Sans input operateur : non (calibration operateur).
  Depend de : corpus par paire.
- P2 - Q12 : langue des annotations d'evaluation.
  Sans input operateur : oui.
  Depend de : aucun.

### 5.5 Export

- P1 - E1 : classe de lettres Unicode.
  Sans input operateur : oui.
  Depend de : aucun.
- P1 - E2 : libelles/metadonnees non francais.
  Sans input operateur : oui (repli neutre).
  Depend de : profils cibles.
- P1 - E4 : validation du registre de typographie.
  Sans input operateur : oui.
  Depend de : aucun.
- P2 - E5/E6 : ordinaux et casse de titre par profil.
  Sans input operateur : partiel (regles linguistiques).
  Depend de : validation operateur.
- P2 - E3 : pile de polices par script.
  Sans input operateur : oui.
  Depend de : aucun.

### 5.6 UI

- P0 - U1 : selects alimentes par le registre backend.
  Sans input operateur : oui.
  Depend de : route API du registre ; I2 pour l'affichage des profils.
- P1 - U3 : source unique du defaut de cible.
  Sans input operateur : oui.
  Depend de : U1.
- P2 - U2 : noms de langues localises.
  Sans input operateur : oui.
  Depend de : U1.

### 5.7 Synthese P0

Avant d'annoncer une paire nouvelle, traiter :

1. I1 et I2 : la langue declaree et la detection automatique doivent couvrir
   tous les profils du registre, sinon la paire est silencieusement
   mauvaise.
2. U1 : l'UI doit proposer tous les profils, sinon la paire n'est pas
   accessible au chemin normal.
3. N1 : les candidats de nommage ne doivent pas injecter du francais dans
   une cible non francaise.
4. Q1 : les nombres en mots ne doivent pas declencher des reparations
   bloquantes sur les cibles non `fr`/`en`.
5. I9/Q9 : les dialogues source non ASCII (guillemets francais, allemands,
   tiret cadratin, guillemets coreens) doivent etre types et verifies, sinon
   la QA de dialogue est inerte sur une partie des paires.

## 6. Decisions operateur requises

- Ajouter des profils complets pour `ar`, `hi`, `th`, `he`, `el`, `vi`,
  `tr`, `nl`, `pl`, etc. (chapitrage, typographie, politesse, nombres,
  ratio).
- Calibrer `RATIO_BOUNDS` et les seuils d'omission par paire (donnees de
  traduction publiees, jamais une valeur inventee).
- Valider les tables de nombres en mots, les ordinaux et les regles de casse
  par langue cible.
- Choisir la taxonomie de registre et l'echelle d'adresse (N4/N5).
- Choisir la meta-langue des prompts (francais historique ou anglais).
- Decider du support officiel de `lingua` (dependance optionnelle) pour la
  detection et `target_language_id`.
- Traduire les bundles d'interface supplementaires et valider la politesse
  de l'UI par langue.

## 7. Verification

- `git diff --check` : a executer apres ecriture.
- Scan ASCII des lignes ajoutees : attendu `0` caractere non-ASCII.
- Largeur des lignes : maximum 80 colonnes.
- Controle de perimetre : seul `docs/audit-multilingual-assumptions.md` est
  modifie ; aucun autre fichier.
- Aucun code, test ou appel LLM n'est modifie par cet audit.
