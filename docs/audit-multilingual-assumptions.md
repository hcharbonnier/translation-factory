# Audit des hypotheses multilingues (zh/fr/CJK)

Statut : audit documentaire, aucun changement de code.
Date : 2026-12-05.
Perimetre : ingestion, extraction/nommage, contexte/prompts, QA, export, UI.
Note : ce document est volontairement en ASCII (accents retires) pour respecter
la verification `0 caractere non-ASCII` sur les lignes ajoutees. Les identifiants
de code et les courts extraits sont conserves tels quels ; aucun texte de recit
n'est reproduit.

## 1. Objet

Le pipeline est presente comme "toute langue source vers toute langue cible",
avec la paire chinois -> francais comme cas de reference. Cet audit recherche
les hypotheses codees en dur qui empechent ou degradent les autres paires :
scripts (han, kana, hangul, cyrillique, arabe, hebreu, grec, devanagari, thai),
codes de langue, romanisations (pinyin, Hepburn), typographie, ratios de
longueur, tokenisation, detection de chapitres et encodages de repli.

Chaque constat porte une reference `fichier:ligne`, l'hypothese, les langues
impactees, une severite et une direction de correction.

## 2. Methode et definitions

Lecture du code de `src/factory/` (ingestion, prepass, contexte, traduction, QA,
audit, export), des prompts `prompts/v5/`, de la webui `webui/src/`, et des
documents `docs/plan.md`, `docs/plan-ingestion-txt.md`, `docs/architecture.md`,
`AGENTS.md`.

Severites :

- `blocking` : la paire ne peut pas etre traitee correctement par le chemin
  normal (detection automatique, UI, EPUB), ou une verification bloquante pro-
  duit des faux positifs structurels. Un contournement explicite (code de langue
  force, API/CLI) peut exister, mais il n'est pas le chemin par defaut.
- `degraded` : la paire fonctionne, mais avec une qualite, une couverture ou une
  precision reduites (faux positifs/negatifs, reparations inutiles, metadata
  approximative).
- `cosmetic` : libelles, docstrings, noms affiches, rendu ; pas d'effet
  structurel sur la traduction.

## 3. Acquis generiques (a ne pas casser)

Plusieurs briques sont deja parametrees par langue et ne doivent pas etre
presentees comme des blocages :

- Registre de profils `LanguageProfile` pour `zh-s`, `zh-t`, `ja`, `fr`, `en`,
  `de`, `es`, `it`, `pt`, `ru`, `ko`, plus `other`
  (`src/factory/languages.py:1050-1427`). Le repli `other` est visible
  (`fallback_language_codes`, `src/factory/languages.py:1500-1530`).
- Prompts avec placeholders `__SOURCE_LANGUAGE__` / `__TARGET_LANGUAGE__`
  resolus depuis le profil (`src/factory/translation/pipeline.py:182-194`).
- Typographie cible declarative pour 10 langues (`fr`, `en`, `es`, `de`, `it`,
  `ru`, `pt`, `ja`, `zh`, `ko`, plus `none`)
  (`src/factory/languages.py:729-836`), appliquee de facon deterministe
  (`src/factory/export/typography.py:387-398`).
- Detection d'entites par Aho-Corasick avec frontieres de mots pilotees par le
  profil source ou par le script de la forme
  (`src/factory/context/alias_index.py:51-65`).
- Langue de l'EPUB posee depuis la langue cible reelle
  (`src/factory/export/epub.py:331`, `src/factory/export/epub.py:389`).
- Familles de scripts QA deja declarees pour hebreu, grec, devanagari, thai et
  coreen (`src/factory/qa/generic.py:140-151`), meme si les profils
  correspondants manquent encore.
- UI i18n avec source anglaise et un bundle JSON par langue
  (`src/factory/locales/bundle.py:25`, `webui/src/i18n/index.tsx:1-6`).

## 4. Constats par zone

### 4.1 Ingest

| ID | Reference | Hypothese | Impact | Severite | Correctif |
|---|---|---|---|---|---|
| I1 | `src/factory/ingestion/parser.py:484-492` | La langue declaree d'un EPUB n'est acceptee que pour `zh`, `ja`, `en`, `fr` ; tout autre code retombe sur `detect_source_language`. | Un EPUB declare `de`, `es`, `it`, `pt`, `ru` ou `ko` est classe `other` (ou `en`/`fr` si du latin est present), donc mauvais profil, mauvais chapitrage, typographie identite. | `blocking` | Si le code normalise appartient au registre, le retenir ; n'utiliser la detection que si le code est absent ou contredit massivement par le script. Tester chaque profil declare. |
| I2 | `src/factory/languages.py:1616-1664` | `script_counts` ne compte que latin, cjk, kana, cyrillique et arabe ; `detect_source_language` ne choisit ensuite qu'entre ces scripts, et tout latin non francais devient `en`. | Detection TXT fausse pour `de`, `es`, `it`, `pt`, `nl`, `pl`, `tr`, `vi` (classes `en` ou `fr`), et pour `ru`, `ko`, `ar`, `hi`, `th`, `he`, `el` (classes `other` ou `en` si du latin apparait). | `blocking` | Ajouter hangul, hebreu, grec, devanagari et thai a `script_counts` ; utiliser `lingua` (optionnel) ou un detecteur de mots fonctionnels pour les scripts latins ; ne jamais reduire le latin a `fr`/`en`. |
| I3 | `src/factory/languages.py:1613`, `src/factory/languages.py:1663` | Les marqueurs francais incluent `le`, `la`, `des`, `une`, `est`, `et` ; le test est binaire francais/anglais. | Un texte allemand contenant `des`, ou espagnol/italien contenant `la`/`le`, est classe `fr` ; le profil source, le nettoyage et les regles de chapitres sont ceux du francais. | `degraded` | Retirer les mots ambigus, exiger plusieurs marqueurs ou des diacritiques discriminants, et preferer un detecteur statistique pour le latin. |
| I4 | `src/factory/ingestion/encoding.py:64-65`, `src/factory/ingestion/encoding.py:71-79`, `src/factory/ingestion/encoding.py:96-119` | Les echelles de repli ne contiennent pas `cp1253` (grec), `cp1255` (hebreu), `cp1254` (turc) ni `cp1257` (baltique) ; la liste blanche couvre `cp1257` et `iso8859-9` mais pas `cp1253`/`cp1255`/`cp1254`. | Un TXT cp1253 (grec), cp1255 (hebreu), cp1254 (turc) ou cp1257 (baltique) peut echouer ou produire du mojibake ; les candidats de `charset-normalizer` sont filtres par `_ALLOWED_CODECS`. | `degraded` | Ajouter `cp1253`, `cp1255`, `cp1254`, `cp1257`, `cp1258`, `iso8859-7/8` a la liste blanche et aux echelles, avec bonus de famille. |
| I5 | `src/factory/ingestion/encoding.py:130-135`, `src/factory/ingestion/encoding.py:306-341` | La ponctuation autorisee et le melange de scripts sont calibres latin/CJK/francais ; les scripts non mesures sont traites comme "exotiques". | La ponctuation arabe, hebraique, devanagari ou thai peut faire echouer la gate de plausibilite, et un mauvais decodage de ces scripts n'est pas detecte par `_script_mix_ok`. | `degraded` | Utiliser les categories Unicode de ponctuation (`P*`) plutot qu'une liste blanche, et etendre `_script_mix_ok` aux scripts ajoutes. |
| I6 | `src/factory/ingestion/chapter_rules.py:99`, `src/factory/languages.py:358-410`, `src/factory/languages.py:463-471` | La detection generique de numero de titre ne connait que les chiffres arabes, pleine largeur, arabes orientaux et romains ; `parse_chapter_number` ne convertit que latin/chinois. | Les titres numerotes en chiffres natifs (hindi, thai, bengali, tamoul, etc.) ne sont pas reconnus ; repli sur chapitre unique ou renumerotation heuristique. | `degraded` | Accepter la categorie Unicode `Nd` et ajouter une conversion generique par script, ou au moins un parseur de chiffres par profil. |
| I7 | `src/factory/languages.py:227-243`, `src/factory/languages.py:247-256` | Les mots-cles latins de chapitre et de volume sont limites a quelques langues ; les regles de front matter sont `fr`, `en`, `de`, `es`, `it`, `pt`, `ru`, `ko`. | Pour `nl`, `pl`, `tr`, `vi`, `id`, etc., le chapitrage depend de l'heuristique numerique ; les prologues/epilogues non numerotes et les volumes ne sont pas reconnus. | `degraded` | Etendre les jeux de mots-cles par profil, ou generaliser un detecteur de titre numerote et de front matter avec liste par langue. |
| I8 | `src/factory/ingestion/normalizer.py:43-47`, `src/factory/languages.py:29-53` | `normalize` applique la conversion pleine largeur et la ponctuation CJK a tout profil `is_cjk`, donc aussi au japonais ; les guillemets japonais sont transformes avant la segmentation. | Les formes de citation japonaises sont perdues tot ; le typage systeme/poeme est absent car `segment_rules=None` pour `ja` (`src/factory/languages.py:1059`). Le dialogue reste detecte par `"`, mais les metriques et la QA de ponctuation sont appauvries. | `degraded` | Porter des drapeaux de normalisation par profil (pleine largeur, ponctuation, conversion des citations) et ajouter des `segment_rules` `ja`/`ko`. |
| I9 | `src/factory/languages.py:866`, `src/factory/ingestion/segmenter.py:54-61` | `LanguageProfile.dialog_quotes` vaut `('"',)` par defaut ; seul `ja` le surcharge ; `zh` utilise le defaut, mais ses guillemets sont convertis en `"` par la normalisation. | Un dialogue source en guillemets francais (fr), guillemets allemands (de), tiret cadratin (es/ru) ou guillemets coreens (ko) n'est pas type `dialogue` ; les controles de ponctuation, la matrice T-V et les metriques de style sont moins pertinents. | `degraded` | Deriver `dialog_quotes` du profil de typographie (qui contient deja ces conventions) ou le declarer par profil. |
| I10 | `src/factory/models/ir.py:87-88`, `src/factory/db/orm.py:47-48`, `src/factory/config.py:220`, `src/factory/ingestion/pipeline.py:56` | Les valeurs par defaut restent `source_language="zh-s"` et `target_language="fr"`. | Un appelant qui omet la langue obtient silencieusement zh -> fr ; la fiche provisoire d'upload utilise aussi `zh-s` (`src/factory/web/routers/ingest.py:220`). | `cosmetic` | Rendre la cible obligatoire a l'API/UI, garder les defauts uniquement pour compatibilite, et marquer explicitement le repli. |
| I11 | `src/factory/__init__.py:1`, `src/factory/export/__init__.py:1`, `docs/architecture.md:1` | La documentation et les docstrings presentent encore le pipeline comme "chinois vers francais". | Lecture trompeuse pour les contributeurs ; pas d'effet runtime. | `cosmetic` | Mettre a jour les docstrings et l'introduction d'architecture vers "toute langue vers toute langue". |

### 4.2 Extraction et nommage

| ID | Reference | Hypothese | Impact | Severite | Correctif |
|---|---|---|---|---|---|
| N1 | `src/factory/prepass/nomenclature.py:32-84`, `src/factory/prepass/nomenclature.py:203-279`, `src/factory/prepass/nomenclature.py:313-356` | Les tables de genericite (`PLACE_GENERIC`, `FACTION_SUFFIX`, `TECHNIQUE_SUFFIX`, `TITLE_SEMANTIC`) traduisent le chinois vers le **francais** ; `decide` et `mechanical_candidates` ne recoivent pas la langue cible. | Pour `zh -> en`, les candidats mecaniques produisent des formes francaises (`Secte`, `ville`, `Technique`) ; pour `zh -> ja` ou `zh -> ko`, le pinyin est propose alors que la cible n'est pas latine. | `blocking` | Passer le profil cible ; deplacer les generiques par langue cible ; pour une cible non latine, ne pas proposer pinyin/Hepburn comme candidat par defaut. |
| N2 | `src/factory/languages.py:1008-1048`, `src/factory/languages.py:1050-1077`, `src/factory/prepass/nomenclature.py:240-249` | Le schema de romanisation depend de la source (`pinyin` pour zh, `hepburn` pour ja), jamais de la cible. | `zh -> ja` propose du pinyin, `ja -> zh` propose du Hepburn ; le namer peut corriger, mais les candidats sont trompeurs et le cout de decision augmente. | `degraded` | Choisir la strategie de candidat selon la source **et** la cible (script cible, politique de noms), avec repli `keep`/`translate`. |
| N3 | `src/factory/languages.py:682`, `src/factory/prepass/reduce.py:271-306` | `variant_min_len` vaut 2 pour tous les scripts ; le commentaire indique pourtant que deux lettres latines sont du bruit. | Des variantes courtes latines (`Ma`, `Li`) deviennent des candidats de fusion ; le LLM filtre, mais le bruit augmente et le risque de fausse fusion aussi. | `degraded` | Seuil dependant du script : 2 pour han/kana, 3 ou 4 pour latin ; tester les noms courts reels. |
| N4 | `src/factory/models/prepass.py:18`, `prompts/v5/extract.md:50` | `RegisterKind` est une liste fermee orientee web-novel chinois : `formal`, `familiar`, `martial`, `supernatural`, `humorous`, `mixed`. | Un roman d'amour, juridique, historique ou contemporain n'a pas de valeur adaptee ; le modele force une categorie approximative. | `degraded` | Ajouter un registre libre ou une taxonomie generique (soutenu/neutre/familier + domaine), avec mapping vers les valeurs historiques. |
| N5 | `src/factory/models/prepass.py:78-96` | Les formes d'adresse sont `Literal["tu", "vous"]`, avec des niveaux `familier`, `neutre`, `respectueux`, `honorifique`. | Les systemes a plus de deux niveaux (japonais keigo, coreen, that, javanais) sont compresses dans un axe europeen ; la matrice T-V perd de l'information. | `degraded` | Garder `tu`/`vous` comme etiquette canonique pour la matrice, mais ajouter une echelle generique et des formes par profil cible. |
| N6 | `prompts/v5/namer.md`, `src/factory/prepass/review.py:101-139` | Les prompts de nommage et de revue sont rediges en francais, avec des exemples chinois/francais ; la sortie est bien parametree par la cible. | Pas de blocage ; biais de meta-langue et dette de localisation pour les paires sans francais. | `cosmetic` | Factoriser un squelette de prompt neutre ou anglais, avec exemples par famille de script. |

### 4.3 Contexte et prompts

| ID | Reference | Hypothese | Impact | Severite | Correctif |
|---|---|---|---|---|---|
| C1 | `src/factory/context/assembler.py:625-636`, `src/factory/context/assembler.py:662`, `src/factory/translation/repair.py:473-513`, `src/factory/qa/judge.py:326-338` | Les libelles de blocs et la plupart des prompts sont en francais, quelle que soit la paire ; seule la langue de sortie est passee par placeholder. | Pour une paire `en -> ja` ou `ar -> de`, le modele recoit un cadre francais ; les modeles multilingues le supportent, mais les modeles faibles ou non francophones peuvent deriver, et la localisation est bloquee. | `degraded` | Localiser le squelette par langue d'interface/meta, ou standardiser un meta-langage anglais avec sortie cible explicite. |
| C2 | `prompts/v5/style_audit.md:15`, `prompts/v5/style_audit.md:32`, `src/factory/audit/style.py:252-260` | L'audit de style cite les `chengyu` (specifique chinois) et demande des observations "en francais". | L'audit de derive est zh-centre et rend ses observations en francais meme pour une cible allemande ou japonaise ; l'ecran d'audit affiche une langue incoherente. | `degraded` | Retirer `chengyu` du prompt generique et demander les observations dans la langue cible (ou dans la langue d'interface). |
| C3 | `prompts/v5/ui_locales.md:30` | La traduction de l'interface impose le vouvoiement et des phrases courtes sans point final. | Regle francaise appliquee a toutes les langues d'interface : politesse inadaptee en japonais/coreen/chinois/arabe, et ponctuation parfois fausse. | `degraded` | Porter la consigne de politesse dans le profil de la langue d'interface ; conserver une consigne neutre par defaut. |
| C4 | `src/factory/translation/translator.py:60`, `src/factory/translation/translator.py:215-221`, `src/factory/llm/tokens.py:12-20`, `src/factory/qa/judge.py:676-682` | L'estimation de sortie suppose un facteur `1.5` (han -> latin) et `2` octets UTF-8 par token. | Pour le latin -> latin, le facteur surestime ; pour l'arabe/hebreu/thai, le ratio octets/token est faux ; les fenetres et lots du juge sont mal dimensionnes (sur-decoupage ou troncature). | `degraded` | Estimation par famille de script ou tokenizer du modele ; calibrer sur des echantillons par script. |

### 4.4 QA

| ID | Reference | Hypothese | Impact | Severite | Correctif |
|---|---|---|---|---|---|
| Q1 | `src/factory/qa/deterministic.py:457-501`, `src/factory/languages.py:887`, `src/factory/languages.py:1101`, `src/factory/languages.py:1146` | `number_words` n'est renseigne que pour `fr` et `en` ; les numeraux chinois sont lus pour les sources han/japanese et les cibles CJK. | Une cible `de`, `es`, `it`, `pt`, `ru` ou `ko` qui ecrit les nombres en mots est signalee "nombre manquant" ; le controle est bloquant et declenche des reparations inutiles. Le coreen en hangul n'est pas couvert par `_chinese_ints`. | `degraded` | Ajouter les tables de nombres par profil cible, ou passer le controle en `warning` tant qu'une paire n'est pas calibree ; ajouter les numeraux hangul. |
| Q2 | `src/factory/qa/deterministic.py:59-70` | `RATIO_BOUNDS` n'est calibre que pour `zh-s -> fr` et `zh-t -> fr` ; les autres paires utilisent les bornes de famille. | Les paires non calibrees ont un controle de ratio grossier (faux positifs/negatifs), mais restent en `warning` et ne bloquent pas. | `degraded` | Calibrer par paire avec `probes.propose_ratio_bounds` ; conserver les bornes de famille comme repli visible. |
| Q3 | `src/factory/qa/deterministic.py:269-273` | Le plancher de ratio alphabetique -> CJK ne considere que `han` et `japanese`. | `en -> ko` n'est pas reconnu comme cible "compacte" ; les bornes de ratio restent trop hautes et signalent de fausses omissions. | `degraded` | Inclure `korean` (ou toute cible non `space_aware`) dans le calcul du plancher. |
| Q4 | `src/factory/qa/generic.py:140-151`, `src/factory/qa/generic.py:293-310`, `src/factory/config.py:191` | `SCRIPT_FAMILIES["japanese"]` accepte `han` **ou** `kana` ; `target_language_id` est desactive par defaut. | Une sortie chinoise (han uniquement) passe `target_script` pour une cible japonaise ; sans `lingua`, aucun second filet. | `degraded` | Exiger une part minimale de kana pour `ja`, ou activer `target_language_id` sur les paires a risque. |
| Q5 | `src/factory/qa/generic.py:72-80` | `META_TEXT_RE` ne connait que des mots anglais/francais (`translator`, `traducteur`, `editor`, `editeur`, etc.). | Le paratexte parasite en allemand, espagnol, italien, russe, coreen, japonais ou chinois n'est pas detecte. | `degraded` | Ajouter des mots-cles par profil ou des motifs generiques (`note`, `translation`, prefixe de role) multilingues. |
| Q6 | `src/factory/qa/generic.py:98-111` | Les paires de guillemets couvrent les formes francaises, anglaises et CJK, plus le guillemet droit ; pas les formes allemandes, arabes ou hebraiques. | Les delimiteurs non equilibres ne sont pas detectes pour l'allemand, l'arabe ou l'hebreu. | `degraded` | Completer `QUOTE_PAIRS` ou le deriver des profils de typographie. |
| Q7 | `src/factory/qa/term_check.py:45`, `src/factory/qa/term_check.py:90-96` | `fold` supprime toutes les marques combinantes NFD et `_SEPARATORS` ne couvre que les tirets latins. | En devanagari, les signes de voyelle sont des marques combinantes : le repli deforme les termes. En arabe/hebreu, les harakat/niqqud sont supprimes ; le matching `preferred` devient faux. | `degraded` | Limiter le repli des diacritiques aux scripts latins ; normaliser par script (pas de NFD global). |
| Q8 | `src/factory/qa/omission.py:35-38`, `src/factory/qa/omission.py:114` | Le seuil d'omission est un nombre absolu de 15 caracteres. | Pour une cible CJK, 15 caracteres representent beaucoup plus de contenu que pour une cible latine ; des omissions reelles passent sous le seuil. | `degraded` | Rendre le seuil dependant du script cible ou de l'estimation de tokens. |
| Q9 | `src/factory/qa/deterministic.py:614-650` | La ponctuation de dialogue traite `zh` a part, puis utilise `dialog_quotes` du profil source ; les cibles sans typographie enregistree rendent le controle inerte. | Les dialogues source `es`/`ru` en tiret et `fr` en guillemets francais ne sont pas reconnus (lien I9) ; le controle ne signale rien. | `degraded` | Utiliser la source de verite `dialog_quotes`/`dialogue_style` du profil source, alignee sur la typographie. |
| Q10 | `src/factory/audit/style.py:72-94` | La ponctuation, le decoupage de phrases et la tokenisation supposent latin/CJK ou des espaces. | Le thai (sans espaces entre mots) est tokenise comme une seule unite ; la ponctuation arabe/hebraique/devanagari n'est pas comptee ; les metriques de derive sont bruitees. | `degraded` | Ponctuation et decoupage par profil ; tokenizer adapte (ou segmentation externe) pour les scripts sans espaces. |
| Q11 | `src/factory/qa/generic.py:82-90` | `MOJIBAKE_RE` cible surtout le UTF-8 lu en latin-1 (cas francais). | Le mojibake cyrillique, grec, hebreu, thai ou devanagari n'est pas detecte. | `degraded` | Ajouter des signatures par famille d'encodage ou s'appuyer sur `charset-normalizer`/`ftfy` en verification. |
| Q12 | `src/factory/evaluation/proxy_annotation.py:69-70`, `src/factory/evaluation/translator_ab.py:325`, `src/factory/evaluation/repair_eval.py:8` | Les prompts d'annotation et d'evaluation demandent des sorties en francais. | Les artefacts d'evaluation sont francais pour toutes les paires ; comparaison et relecture moins lisibles pour les operateurs non francophones. | `cosmetic` | Parametrer la langue des annotations par la langue cible ou la langue d'interface. |

### 4.5 Export

| ID | Reference | Hypothese | Impact | Severite | Correctif |
|---|---|---|---|---|---|
| E1 | `src/factory/export/typography.py:57`, `src/factory/export/typography.py:387-398` | `_LETTER` ne couvre que `A-Za-z` et Latin-1 ; les regex d'apostrophe et de tiret s'appuient dessus. | Pour le polonais, le turc ou le vietnamien, les lettres hors Latin-1 ne declenchent pas l'espacement typographique ; le rendu est incomplet. | `degraded` | Utiliser une classe Unicode de lettres (`[^\W\d_]`) plutot qu'une plage Latin-1. |
| E2 | `src/factory/export/epub.py:83-96`, `src/factory/export/epub.py:239`, `src/factory/export/epub.py:257`, `src/factory/export/epub.py:291`, `src/factory/languages.py:903` | Les libelles d'annexes, les causes de notes et la description par defaut retombent sur le francais ; `_NOTES_CAUSE_LABELS` n'a que `fr`/`en`. | Pour une cible `de`, `es`, `it`, `pt`, `ru`, `ko` ou `other`, le glossaire, les notes ou la metadata EPUB peuvent afficher du francais. | `degraded` | Fournir des libelles par profil ou des replis neutres (anglais), et etendre `_NOTES_CAUSE_LABELS`. |
| E3 | `src/factory/export/epub.py:64-70` | La CSS impose `Georgia, serif` sans pile de repli par script. | Rendu potentiellement pauvre pour le CJK, l'arabe, l'hebreu ou le devanagari selon le lecteur. | `cosmetic` | Ajouter une pile `font-family` avec replis par script. |
| E4 | `src/factory/export/typography.py:387-398` | Un profil de langue sans `TypographyProfile` enregistre leve `KeyError` (erreur de configuration assumee). | Ajouter une langue au registre sans sa typographie casse l'export ; ce n'est pas silencieux, mais c'est un pre-requis operateur pour toute nouvelle cible. | `degraded` | Valider le registre au demarrage ; documenter le profil `identity` pour les nouvelles cibles. |
| E5 | `src/factory/export/typography.py:257-272` | `format_numbers` et `format_ordinals` ne sont actifs que pour `fr`. | Les ordinaux anglais residuels (`1st`) restent tels quels dans une cible `de`, `es` ou `it` ; les separateurs de milliers ne suivent pas la cible. | `degraded` | Ajouter les regles d'ordinaux/separateurs par profil, ou laisser le modele les produire et les controler en QA. |
| E6 | `src/factory/export/typography.py:75-80`, `src/factory/export/typography.py:275-339` | La casse de titre et les mots-outils sont francais ; seuls `fr` et `en` declarent `title_case`. | Une cible qui voudrait une casse de titre propre n'a pas de regle ; aujourd'hui le risque est limite car les autres profils sont en `sentence`. | `cosmetic` | Ajouter `title_case` par profil avec mots-outils locaux. |

### 4.6 UI

| ID | Reference | Hypothese | Impact | Severite | Correctif |
|---|---|---|---|---|---|
| U1 | `webui/src/pages/ImportPage.tsx:33-41`, `webui/src/pages/ImportPage.tsx:144`, `webui/src/pages/ImportPage.tsx:287-305` | La liste `LANGS` ne propose que `auto`, `zh-s`, `zh-t`, `ja`, `ko`, `en`, `fr` ; la cible par defaut est `fr`. | Les profils `de`, `es`, `it`, `pt`, `ru` existent cote backend mais ne sont pas selectionnables ; l'UI ne permet pas les paires "toute langue" qu'elle pretend couvrir. | `blocking` | Exposer le registre de langues via une route API et peupler les deux selects ; ne pas maintenir une liste en dur. |
| U2 | `webui/src/components/WorkLayout.tsx:79`, `webui/src/pages/DashboardPage.tsx:202` | L'UI affiche les codes bruts (`zh-s -> fr`). | Lecture peu claire pour les operateurs non techniques ; les libelles localises existent deja dans les profils. | `cosmetic` | Afficher le nom du profil et le code, avec traduction dans la langue d'interface. |
| U3 | `webui/src/pages/ImportPage.tsx:144`, `src/factory/ingestion/pipeline.py:56`, `src/factory/config.py:220` | Trois defauts de cible coexistent : `fr` en UI, `DEFAULT_TARGET_LANG = "fr"`, `default_target_language = "fr"`. | Une evolution de la cible par defaut peut diverger entre UI, CLI et job ; le comportement n'est pas pilote par une seule source. | `cosmetic` | Exposer le defaut backend a l'UI et supprimer la constante UI. |

## 5. Feuille de route priorisee

Priorites : `P0` = a traiter avant d'annoncer une nouvelle paire ; `P1` =
degradation forte mais contournable ; `P2` = finition/dette. La colonne "Sans
input operateur" indique si l'item peut etre implemente sans decision de
produit ou validation linguistique prealable.

### 5.1 Ingest

| Priorite | Item | Sans input operateur | Reference |
|---|---|---|---|
| P0 | I1 - respecter la langue EPUB declaree si elle est au registre | oui (test unitaire par profil) | `parser.py:484-492` |
| P0 | I2 - etendre `script_counts` et la detection | partiel (compteurs oui ; ajout de `lingua` = decision de dependance) | `languages.py:1616-1664` |
| P1 | I3 - retirer les marqueurs francais ambigus | oui | `languages.py:1613` |
| P1 | I4/I5 - codecs grec/hebreu/turc/baltique + ponctuation Unicode | oui | `encoding.py:64-79`, `encoding.py:130-135` |
| P1 | I6 - chiffres natifs dans les titres | oui (categorie `Nd`) ; conversion par script = partiel | `chapter_rules.py:99`, `languages.py:358-471` |
| P1 | I7 - etendre mots-cles de chapitre/front matter | oui (donnees factuelles) | `languages.py:227-256` |
| P1 | I8 - normalisation et `segment_rules` par profil | partiel (ja/ko demandent validation sur corpus) | `normalizer.py:43-47`, `languages.py:1059` |
| P1 | I9 - `dialog_quotes` derives de la typographie | oui | `languages.py:866`, `typography.py:729-836` |
| P2 | I10/I11 - defauts et docstrings | non (decision produit pour les defauts) ; oui pour les docstrings | `config.py:220`, `__init__.py:1` |

### 5.2 Extraction et nommage

| Priorite | Item | Sans input operateur | Reference |
|---|---|---|---|
| P0 | N1 - langue cible dans `decide`/`mechanical_candidates` | partiel (plomberie oui ; tables par cible = validation linguistique) | `nomenclature.py:32-84`, `nomenclature.py:240-356` |
| P1 | N2 - strategie de candidat selon source et cible | oui | `nomenclature.py:240-249` |
| P1 | N3 - seuil de variante par script | oui | `languages.py:682`, `reduce.py:271-306` |
| P2 | N4/N5 - taxonomie de registre et d'adresse | non (decision linguistique) | `models/prepass.py:18-96` |
| P2 | N6 - meta-langue des prompts de nommage | oui | `prompts/v5/namer.md` |

### 5.3 Contexte et prompts

| Priorite | Item | Sans input operateur | Reference |
|---|---|---|---|
| P1 | C2 - retirer `chengyu`, observations dans la langue cible | oui | `prompts/v5/style_audit.md:15-32`, `audit/style.py:252-260` |
| P1 | C3 - politesse de l'UI par profil | oui (consigne neutre par defaut) | `prompts/v5/ui_locales.md:30` |
| P2 | C1 - squelette de prompt localise | partiel (choix de meta-langue = decision produit) | `context/assembler.py:625-636`, `repair.py:473-513` |
| P2 | C4 - estimation tokens par script | partiel (heuristique oui ; calibration = donnees) | `translator.py:60`, `llm/tokens.py:12` |

### 5.4 QA

| Priorite | Item | Sans input operateur | Reference |
|---|---|---|---|
| P0 | Q1 - nombres en mots par cible ou controle non bloquant | partiel (tables = validation) | `deterministic.py:457-501` |
| P1 | Q4 - exiger kana pour `ja` | oui | `generic.py:140-151` |
| P1 | Q5/Q6 - meta-texte et guillemets multilingues | oui | `generic.py:72-111` |
| P1 | Q7 - repli des diacritiques limite au latin | oui | `term_check.py:45-96` |
| P1 | Q9 - source `dialog_quotes`/tiret | oui (avec I9) | `deterministic.py:614-650` |
| P1 | Q10 - metriques de style par profil | partiel (tokenizer thai = choix technique) | `audit/style.py:72-94` |
| P1 | Q11 - mojibake multi-scripts | oui | `generic.py:82-90` |
| P2 | Q2/Q3/Q8 - calibration ratios et omissions | non (calibration operateur) | `deterministic.py:59-70`, `omission.py:38` |
| P2 | Q12 - langue des annotations d'evaluation | oui | `evaluation/proxy_annotation.py:69-70` |

### 5.5 Export

| Priorite | Item | Sans input operateur | Reference |
|---|---|---|---|
| P1 | E1 - classe de lettres Unicode | oui | `typography.py:57` |
| P1 | E2 - libelles/metadata non francais | oui (repli neutre) | `epub.py:83-96`, `languages.py:903` |
| P1 | E4 - validation du registre de typographie | oui | `typography.py:387-398` |
| P2 | E5/E6 - ordinaux et casse de titre par profil | partiel (regles linguistiques) | `typography.py:75-80`, `typography.py:257-272` |
| P2 | E3 - pile de polices par script | oui | `epub.py:64-70` |

### 5.6 UI

| Priorite | Item | Sans input operateur | Reference |
|---|---|---|---|
| P0 | U1 - selects alimentes par le registre backend | oui | `ImportPage.tsx:33-41`, `:287-305` |
| P1 | U3 - source unique du defaut de cible | oui | `ImportPage.tsx:144`, `config.py:220` |
| P2 | U2 - noms de langues localises | oui | `WorkLayout.tsx:79`, `DashboardPage.tsx:202` |

### 5.7 Synthese P0

Avant d'annoncer une paire nouvelle, traiter :

1. I1 et I2 : la langue declaree et la detection automatique doivent couvrir
   tous les profils du registre, sinon la paire est silencieusement mauvaise.
2. U1 : l'UI doit proposer tous les profils, sinon la paire n'est pas
   accessible au chemin normal.
3. N1 : les candidats de nommage ne doivent pas injecter du francais dans une
   cible non francaise.
4. Q1 : les nombres en mots ne doivent pas declencher des reparations
   bloquantes sur les cibles non `fr`/`en`.
5. I9/Q9 : les dialogues source non ASCII (guillemets francais, allemands, tiret
   cadratin, guillemets coreens) doivent etre types et verifies, sinon la QA de
   dialogue est inerte sur une partie des paires.

## 6. Decisions operateur requises

Les elements suivants ne sont pas de simples corrections deterministes :

- Ajouter des profils complets pour `ar`, `hi`, `th`, `he`, `el`, `vi`, `tr`,
  `nl`, `pl`, etc. (chapitrage, typographie, politesse, nombres, ratio).
- Calibrer `RATIO_BOUNDS` et les seuils d'omission par paire (donnees de
  traduction publiees, jamais une valeur inventee).
- Valider les tables de nombres en mots, les ordinaux et les regles de casse
  par langue cible.
- Choisir la taxonomie de registre et l'echelle d'adresse (N4/N5).
- Choisir la meta-langue des prompts (francais historique ou anglais).
- Decider du support officiel de `lingua` (dependance optionnelle) pour la
  detection et `target_language_id`.
- Traduire les bundles d'interface supplementaires et valider la politesse de
  l'UI par langue.

## 7. Verification

- `git diff --check` : a executer apres ecriture.
- Scan ASCII des lignes ajoutees : attendu `0` caractere non-ASCII.
- Controle de perimetre : seul `docs/audit-multilingual-assumptions.md` est
  ajoute ; aucun autre fichier modifie.
- Aucun code, test ou appel LLM n'est modifie par cet audit.
