# Plan — Qualité du pipeline de traduction (audit aval et corrections SOTA, toute paire de langues)

**Date** : 26/10/2026 · **Statut** : **en cours** — première tranche livrée le 27/10
(`A-1` à `A-6`, **`A-7`/`A-8`**, `D-1`, `B-9` partiel, `E-1/E-2` partiel) ; les lots
restants (`C`, `F`, `G`, fin de `B`, `D`, `E`) sont toujours à écrire.
**Origine** : audit de l'ensemble du pipeline **hors nommage des entités** (traité par
`docs/plan-nommage-entites.md`) : traduction, QA/juge, pré-passe/bible/contexte, aval
(audit, invalidation, export, orchestration).
**Rappel de portée** : le pipeline traduit de **toute langue vers toute langue**
(`factory/languages.py` est le point d'extension par profil) — aucune correction ne
doit être biaisée vers zh→fr ni coder en dur une règle par paire de langues.
**Méthode** : quatre audits en lecture seule (un par étage), puis **revérification
directe** des constats les plus lourds (marqués ✔ ci-dessous). Les constats non
revérifiés sont marqués ○ (cités depuis l'audit, code lu par le sous-agent) ;
les hypothèses sont marquées ◇ et demandent une mesure avant d'agir.

---

## 1. Synthèse : les dix défauts qui pèsent le plus sur la qualité

| # | Défaut | Effet sur la qualité | Preuve |
|---|---|---|---|
| Q1 | **Aucun genre grammatical / pronom / honorifique** dans le schéma d'extraction, la bible, le rendu et le hash | zh/ja/ko→fr : « il/elle », accords, participes **devinés chapitre par chapitre** ; un personnage peut changer de sexe | ✔ grep `gender\|pronoun\|honorific` : 1 seule occurrence (`style_guide.py:34`) ; `extract.json:25-48`, `models/prepass.py:24-27` |
| Q2 | **Audit de cohérence en lecture seule** : rien ne re-traduit | la boucle « audit global → re-traduction ciblée » (invariant 8) n'est pas bouclée | ✔ `invalidate_activity` enregistrée (`temporal/app.py:27,49`) mais jamais appelée ; `book_workflow.py:178-186` : audit puis `summarize` |
| Q3 | **Prompt du juge quasi inexistant** et **score ad hoc** | verdicts peu discriminants, scores non comparables entre chapitres | ✔ `prompts/v4/judge.md` = 21 lignes ; `qa/routing.py:51-56` (`confiance − 0,1 × Σ poids`, sans normalisation par volume) |
| Q4 | **Verdict porté par le chapitre entier**, pas par segment | une issue mineure en trop flagge 200 segments ; un chapitre « accepted » masque des segments défaillants (viole l'esprit de l'invariant 5) | ✔ `translation/pipeline.py:838` (`final_status` appliqué à toute la fenêtre), `routing.py:38-48` |
| Q5 | **Défaut critique vu par une minorité de passes supprimé** | les amorces sont conçues pour diverger ; la majorité stricte les écrase | ✔ `qa/judge.py:197-212` : clé de vote `(segment, catégorie, **sévérité**)`, `votes > len/2` |
| Q6 | **Aucune détection de « source non traduite » ni de langue de sortie** | en→fr, fr→en… : un segment copié tel quel passe tous les contrôles (ratio ≈ 1, `residual_re=None`) | ✔ grep `rapidfuzz\|lingua\|langdetect\|copy_of_source` : aucun résultat ; `languages.py:510,530` |
| Q7 | **Pas de repli si la sortie du traducteur est tronquée**, alignement non validé | un chapitre long échoue entièrement ; doublons d'ID écrasés silencieusement ; ID inventé comme seul défaut → réparation de **toute** la fenêtre | ✔ `translator.py:119-132` (`gateway.complete` simple, dict construit sans validation) ; ✔ `deterministic.py:64-75` (test `len(got) != len(expected)` inatteignable : `translations` est un dict) ; ✔ `pipeline.py:792-796` |
| Q8 | **Typographie : seul `fr` existe**, dispatch en dur, et le profil `fr` ne **normalise** pas l'espace avant `? ! ; :` | toute autre cible est « identité » ; en `fr`, le résultat **dépend de ce que le modèle émet** (`Quoi?` reste `Quoi?`, `Quoi ?` devient `Quoi ?` fine insécable) : une règle de pure forme est laissée implicitement au modèle, contre D12/invariant 7 | ✔ `typography.py:225` (`language == "fr"`), `LanguageProfile.typography` jamais lu ; ✔ `fix_spacing` (l.119-127) : « N'agit que sur une espace existante (aucune insertion) » ; aucun échantillon réel de sortie du modèle dans le dépôt ◇ (le taux de `Quoi?` émis est **inconnu** — raison de plus de ne pas en dépendre) |
| Q9 | **`context_hash` ne couvre pas les alias** rendus dans le prompt | un alias ajouté change le prompt **sans** invalider : traductions périmées jugées à jour (invariant 6) | ✔ `assembler.py:531-533` rend les alias ; `entity_refs` (l.689-699) = `id/v/fv` ; `persist._bible_version` (l.179-191) ignore les alias |
| Q10 | **Anti-spoiler incomplet** : alias, entités et décisions non filtrés à date | un alias révélant une identité (« le vieux mendiant » = « l'Empereur ») est injecté dès le chapitre 1 | ○ `Entity.revealed_at_chapter`, `first_chapter`, `TermDecision.valid_from_chapter` écrits mais jamais lus en contexte/QA |

Défauts de **fonctionnement** vérifiés à corriger au passage : `core_limit` inopérant
(✔ `assembler.py:234,401-405,808` : jamais transmis), couture Temporal sautée pour le
dernier lot (✔ `book_workflow.py:124`), titres de chapitre et de l'œuvre jamais traduits
(✔ `epub.py:99-101,176`).

## 2. Constats détaillés par étage

### 2.1 Étage traduction (prompts, fenêtre, scène, réparation)

| # | Constat | Gravité | Source |
|---|---|---|---|
| T1 | `translate.md` (18 lignes) + `translate-constraints.md` (9 lignes) : fidélité aux termes, matrice d'appel, balises, guillemets droits, longueur, pas de note. **Absents** : arbitrage fidélité/naturalité, dialogues, onomatopées, idiomes, humour, poésie, références culturelles, messages système, pensées, titres/segments courts, répétitions voulues de l'auteur | Haute | ✔ lecture des deux fichiers |
| T2 | Aucune consigne sur le bloc « ANALYSE DE SCÈNE » (respecter `intent` preserve/adapt/gloss, politesse par locuteur) : l'effet dépend de l'initiative du modèle | Moyenne | ✔ `translate.md`, `scene.md` ; ○ `scene.py:49-70` |
| T3 | Le bloc fenêtre rend `[id] texte` **sans le type** (dialogue/narration/poème/système) : un titre court, un poème ou un message système n'est pas signalé | Moyenne | ○ `assembler.py:587-591` |
| T4 | L'analyste ne reçoit pas le guide de style (voix, temps) : il peut proposer un registre qui contredit le pré-passe | Moyenne | ✔ `scene.md:5-6` (« Pas de guide de style ») ; ○ `assembler.py:470-485` |
| T5 | **Réparation appauvrie** : n'envoie que les entités, les segments fautifs et les défauts — ni guide de style, ni scène, ni continuité, ni voisinage. `retranslate_segments` passe `issues=[]`/`failures=[]` | Haute | ○ `repair.py:213-258`, `pipeline.py:1695-1703` |
| T6 | **Défaut déterministe global → réparation de la fenêtre entière** (aucun `segment_ids`) : contredit l'invariant 4 (« pas de réécriture systématique ») | Moyenne | ✔ `pipeline.py:792-796` ; ○ `deterministic.py:289-292` |
| T7 | Continuité en début d'arc : `_last_translated` retombe sur le **texte source** si le chapitre N-1 n'est pas traduit, sans étiquette (« Dernières lignes traduites (verbatim) » contient du chinois) ; la couture re-traduit ensuite → double coût | Moyenne | ○ `pipeline.py:261-305,1512-1548`, `assembler.py:580-583` |
| T8 | Seconde chance : `repair_window` sans `reasoning_effort` ; sélection globale de fenêtre par le même juge, sans marge ; un candidat `flagged` « meilleur » qu'une ligne `REPAIR` remplace une ligne déjà publiée `flagged` sans amélioration réelle | Moyenne | ✔ `routing.py:69-86` ; ○ `pipeline.py:1173-1182,838` |
| T9 | `is_hard_window` : un seul segment poème/système escalade tout le chapitre ; `scene.risk_segments` n'escalade que la réparation, jamais la passe initiale ; heuristiques `POEM`/`SYSTEM` propres au chinois (`歌\|词\|诗` donne des faux positifs) ; aucune escalade pour ja/fr/en | Moyenne | ○ `assembler.py:318-328`, `languages.py:104-105,486,507,527` |
| T10 | Hardcodés zh→fr en chemin générique : champ `chengyu` rendu pour toute paire ; « MATRICE D'APPEL (tu/vous) » ; bloc politesse en français ; **seul `fr` a un profil `politeness`** (es, de, it, ru, pt : aucun contrôle T-V ; ja/ko : registres non modélisés) ; typos « d arc », « l œuvre » | Moyenne | ○ `assembler.py:355,504,539,579`, `pipeline.py:81-86`, `languages.py:511` |
| T11 | Température 0,2 en dur (non paramétrable par rôle) | Basse | ○ `translator.py:34`, `repair.py:314` |

### 2.2 Étage QA (déterministe, juge, routage)

| # | Constat | Gravité | Source |
|---|---|---|---|
| A1 | Prompt du juge : 4 axes en une ligne, sévérités en une demi-ligne ; **pas** de définitions, d'exemples, de contre-exemples (« ne pas signaler » : adaptation, explicitation, licence littéraire), de barème, ni de définition de `confidence` ; « vouvoiement hors matrice » classé `terminology` alors que c'est un registre | Haute | ✔ `judge.md:1-21` |
| A2 | Score non MQM : `confiance − 0,1 × Σ poids` (5/2/0,5/0,1), **sans normalisation par volume** source ; mélange d'une grandeur méta (confiance auto-déclarée) et d'une pénalité | Haute | ✔ `routing.py:19-24,51-56` |
| A3 | Verdict par fenêtre, une ligne QA ancrée sur le premier segment | Haute | ✔ `pipeline.py:838-839,862-899` |
| A4 | Agrégation : clé de vote avec sévérité, majorité stricte, pas de règle de sécurité pour `critical` ; les amorces sont **divergentes par conception** | Haute | ✔ `judge.py:197-212,68-81` |
| A5 | Aucune détection de copie de source ni d'identification de langue de sortie ; amorce « résidus de source » n'est jouée qu'en 12ᵉ passe (défaut : 3 passes) | Haute | ✔ grep négatif ; ○ `judge.py:68-81` |
| A6 | Contrôles déterministes **s'arrêtent au premier défaut** (un segment signalé par appel) → 2 rondes de réparation insuffisantes sur une fenêtre à 20 défauts | Moyenne | ○ `deterministic.py:78-90,93-112,141-152,155-212,232-257` |
| A7 | Ratio de longueur calibré **uniquement** zh→fr ; défaut `(0,5, 3,0)` pour tout le reste, sans plancher de longueur ; faux positifs ja→en/ru→fr | Moyenne | ✔ `deterministic.py:33-44` (lu) ; ○ l.129-137 |
| A8 | `check_numbers` : `\d+` ASCII, recherche par **sous-chaîne** (`3` trouvé dans « 2015 »), pas de chiffres chinois/lettres/pleine largeur, `1,5` éclaté | Moyenne | ○ `deterministic.py:141-152` |
| A9 | `check_dialogue_punctuation` : accepte seulement `"` ou `«` en sortie, quelle que soit la cible ; pas d'équilibre ni de tiret de dialogue | Moyenne | ○ `deterministic.py:232-257` |
| A10 | `check_tu_vous` : texte concaténé de **toute la fenêtre**, pas d'attribution par locuteur, `_FR_TU_RE` matche `ton`/`ta`/`te` (noms communs), règles lues **sans filtre de chapitre** (incohérence prompt/QA : le prompt voit `_address_rules_a_date`), pas de `segment_ids` → réparation de tout | Moyenne | ○ `deterministic.py:260-293`, `languages.py:134`, `assembler.py:253-273` |
| A11 | Le juge ne reçoit ni le bloc **arc**, ni la **continuité**, ni l'analyse de scène ; le fenêtrage dynamique le prive de repères inter-lots | Moyenne | ✔ `judge.py:160-169` (lu : style, série, œuvre, entités, fenêtre) |
| A12 | Routage : tout contrôle déterministe en échec → `repair` (aucune graduation bloquant/avertissement) ; confiance basse → `flagged`, jamais `repair` ; `CONFIDENCE_THRESHOLD = 0.6` non calibré (aucun jeu annoté dans le dépôt) ; confiance LLM auto-déclarée, mal calibrée ◇ | Moyenne | ✔ `routing.py:16,38-48` ; ○ `models/qa.py:34` |
| A13 | Contrôles absents : équilibre guillemets/parenthèses, majuscule initiale, méta-texte (« Voici la traduction : », Markdown, balises de raisonnement), mojibake/caractères de remplacement, répétition de n-grammes intra-segment, ajout (borne haute), URLs/emojis | Basse | ○ `deterministic.py:296-316` |

Points **solides** à conserver (vérifiés) : `qa/term_check.py` (frontières de mots,
flexions par profil cible, modes par type d'entité, insertions parasites sur alias
connus), `qa/omission.py` (baseline auto-calibrée par strate, indépendante de la
paire), clés d'idempotence du juge, fenêtrage dynamique et repli par division,
`evaluation/calibration.py` (kappa de Cohen, seuil balayé, `MIN_ANNOTATED = 30`).

### 2.3 Pré-passe, bible, contexte

| # | Constat | Gravité | Source |
|---|---|---|---|
| P1 | **Aucun genre / pronom / honorifique / auto-désignation** (俺/僕/私) : schéma `form/type/role` ; faits en texte libre | Haute | ✔ voir Q1 |
| P2 | **Index d'alias = sous-chaîne brute** (`ahocorasick`, sans frontières) : « Han » ⊂ « Hannah », « Lin » ⊂ « Linda » ; **pas de `TermRules` côté source** (flexions russes/polonaises/allemandes) ; `_compact` retire espaces **et apostrophes** : « Ma Ry » et « Mary » fusionnent en une clé sans verdict LLM | Haute | ✔ `alias_index.py:35,49` (lu) ; ○ `reduce.py:110-119,167-172` |
| P3 | **Pas d'enrichissement continu** (invariant 2 : « enrichie en continu ») : aucune découverte d'entités nouvelles pendant/après la traduction ; `check_new_entities` ne compte que les entités déjà en bible sans décision | Haute | ○ `arc_audit.py:138-168`, `stages.py:480-524` |
| P4 | **Anti-spoiler** : seuls faits/relations/preuves sont filtrés à date ; alias, `revealed_at_chapter`, `first_chapter`, `valid_from_chapter` jamais lus | Haute | ○ `assembler.py:243-250,288,306,811` ; `reduce.py:626-646` ; `nomenclature.py:236` |
| P5 | `_MAX_VARIANT_VALIDATIONS = 100` : troncature **silencieuse** de la longue traîne des fusions (« Zhang San » / « Zhang » / « Zhang Laoda ») ; seuil de longueur 2 (« Al » ⊂ « Alan ») | Moyenne | ○ `reduce.py:47,196-199,291-292` |
| P6 | Fusions et validations de type **sans contexte** : le LLM ne reçoit ni extrait, ni relation, ni fait (devinette) ; paramètre nommé `zh` hérité | Moyenne | ○ `reduce.py:344-376,474-529` |
| P7 | Homonymes et titres évolutifs : `entity_id = sha256(compact(canonique))` → deux personnages homonymes de même type **fusionnent** sans validation ; aucun lien daté « devient » | Moyenne | ○ `reduce.py:99-107,175-177,407-408` |
| P8 | Fiches à date : déduplication par chaîne exacte, **aucun plafond** de faits par entité (croissance linéaire), pas de contradiction (« est vivant » reste à côté de son remplaçant) | Moyenne | ○ `reduce.py:692`, `assembler.py:243-250` |
| P9 | Matrice d'appel rendue **symétrique** (`A ↔ B : tu`) alors que le sens est calculé ; seul `tu/vous`, pas de niveau honorifique/familier/rude ; `Speaker.politeness` chaîne libre | Moyenne | ○ `assembler.py:547`, `reduce.py:742,792-813` |
| P10 | Guide de style : champs orientés zh (`chengyu`) ; aiguillage `startswith("zh")`/`== "ja"` ; **construit sur les résumés, jamais sur un extrait source** ; un seul appel, jamais mis à jour | Moyenne | ○ `models/prepass.py:101-110`, `style_guide.py:27-36,118-121` |
| P11 | Résumés : plafond de sortie `MAX_SUMMARY_CHARS = 6000` ; résumé d'œuvre coupé à 2000 caractères quelle que soit la taille ; repli mécanique qui coupe la **fin** (l'état du récit) ; aucun « état de fin d'arc » structuré pour amorcer les arcs parallèles | Moyenne | ○ `summaries.py:39,142-157`, `assembler.py:70,417-437` |
| P12 | **`core_limit` inopérant** ; critère du noyau = nombre de chapitres où un alias paraît (ignore le type et le `role`) ; lignes sans alias ni stratégie ; aucun budget de préfixe | Moyenne | ✔ `assembler.py:234,401-405,808` ; ○ l.234-240 |
| P13 | Extraction : aucune vérification que `form` est dans le texte (formes non retrouvées ignorées silencieusement) ; `extract.md:1` dit « v3 » dans `prompts/v4` ; `ChapterExtraction` référence `prompts/v1/extract.json` | Basse | ○ `reduce.py:122-138`, `extract.md:1`, `models/prepass.py:5` |

### 2.4 Aval (audit, invalidation, export, orchestration)

| # | Constat | Gravité | Source |
|---|---|---|---|
| V1 | **Audit en lecture seule** ; `invalidate_activity` jamais appelée ; la CLI n'invalide que sur `--invalidate` | Haute | ✔ voir Q2 |
| V2 | L'audit ne détecte que **écarts de bible** (`term_variant`, `new_entity`, `tu_vous`) : rien sur style, ton, registre, continuité narrative, **dérive stylistique** (risque nommé dans AGENTS.md) | Haute | ○ `arc_audit.py:69-218` |
| V3 | **Titres de chapitre et titre de l'œuvre jamais traduits** ; le titre n'est pas un segment (ni QA, ni bible, ni hash) ; `_chapter_title` : seuls `fr`/`en` ont un libellé, les autres cibles reçoivent « Chapitre » ; description DC et glossaire en français pour toute cible | Haute | ✔ `epub.py:99-102,176,181` |
| V4 | **Couture Temporal** : exécutée seulement `if offset < len(arcs)` → **jamais pour le dernier lot** (et jamais si tout tient en un lot) ; seuls `seam_chapters=2` chapitres repris alors que le `context_hash` dépend du verbatim N-1 (cascade stale au-delà) ; la voie locale parcourt tous les chapitres | Haute | ✔ `book_workflow.py:124,152-165` |
| V5 | **`context_hash`** : alias absents (voir Q9) ; textes de résumés non hachés (seulement `(ref, v)`, suppose une version strictement incrémentée) ◇ ; troncature `WORK_SUMMARY_CHARS` couverte seulement par `CONTEXT_RENDER_VERSION` ; toute nouvelle décision invalide **toute l'œuvre** (granularité chapitre) ; `_prev_summary`/`_last_translated` **dupliqués** dans `invalidation.py:33-83` et `pipeline.py:248-305` avec `.c{index-1:04d}` en dur | Haute | ✔ `assembler.py:728-776` ; ○ le reste |
| V6 | **Typographie** : dispatch `language == "fr"` en dur ; `LanguageProfile.typography` jamais lu ; `fr-CA`/`fr_FR` non traités. Profil `fr` — **manques avérés** : pas de **normalisation** de l'espace avant `: ; ! ?` (`fix_spacing` n'insère jamais) ; ordinaux sans `re`/`nde` ; tiret de dialogue non géré ; idempotence `»` (NBSP vs U+202F) ◇. **Choix à trancher, PAS des bugs** (comportement spécifié et testé) : casse des titres « chaque mot » (`test_typography.py:90-94,117-118`) ; `1,234` volontairement préservé (`test_typography.py:79`, « ambiguïté décimale ») | Haute | ✔ `typography.py:119-127,160-165,225` ; ✔ `test_typography.py:79,90-94,117-118` ; ◇ `_THIN_BEFORE` vs `convert_quotes` |
| V7 | Seconde chance : voir T8 ; en plus, aucun plafond par fenêtre hors budget global | Moyenne | ✔ `routing.py:69-86` ; ○ `pipeline.py` |
| V8 | **Budget** : `budget_status_activity` ne lit que `translate-{work_id}` ; les coutures (`seam-{work_id}`) ne comptent pas ; `BudgetExceeded` (`RuntimeError`) absente de `non_retryable_error_types` → retentée 3 fois ; contrôle seulement aux frontières de lot | Moyenne | ○ `activities/translation.py:96-102`, `audit.py:48`, `budget.py:18` |
| V9 | **Notes d'auteur** non persistées en base (extraites à l'ingestion vers `Chapter.author_notes`, absentes de `db/`), donc absentes de l'export ; commentaire « conservé tel quel » faux ; seul zh a une règle `author_note` | Moyenne | ○ `ir.py:60`, `deterministic.py:27`, `languages.py:101,457` |
| V10 | **Profils de langue absents** pour `ko`, `ru`, `de`, `es`, `it`, `pt` (→ `other`) : `politeness=None`, `term_rules` sans flexions, `dialog_quotes=('"',)`, QA dégradée en silence | Moyenne | ✔ `languages.py:471-555` (registre lu : `zh-s`, `zh-t`, `ja`, `fr`, `en`, `other`) |
| V11 | EPUB : TOC plate (ni arc ni tome) ; JSONL sans `context_hash`/modèle/statut ; « traduction finale » = tentative la plus haute **sans tie-break par `id`** (le pipeline utilise `(attempt, id)`) | Basse | ○ `epub.py:120-125,206-215,246` ; `pipeline.py:1355` |
| V12 | **Paratexte de traducteur/éditeur ingéré comme récit** : un EPUB de traduction de fans porte en tête de **chaque** chapitre `Translator: … Editor: …` ; `parse_epub` conserve tout le corps (`parser.py:396-399`) ; le profil `en` n'a **aucune** règle `author_note` (`cleaner=None`, `languages.py:527`), seul `zh` en a ; le paragraphe devient un segment narratif → traduit, extrait en entités (« Strivon », « Ash », « Geoffrey_ ») et injecté dans la bible. Fréquent pour la cible d'usage du projet (web-novels traduits par des fans) | Haute | ✔ mesuré sur `example/` : présent dans les **20/20** chapitres anglais (`Translator: Strivon, Ash  Editor: Geoffrey_, Lancent`) ; ✔ `parser.py:396-399`, `languages.py:362-368,527`, `ingestion/cleaner.py:38-47` |
| V13 | **Aucun aligneur inter-versions** : toute comparaison de deux versions d'une œuvre (corpus de référence, relecture en aveugle d'AGENTS.md, ablations) bute sur l'absence d'alignement ; un appariement par index est **faux** (mesuré : zh 990 ¶ ↔ en 1038 ¶ sur 20 chapitres, fusions/scissions dès le ~8ᵉ paragraphe du chap. 7) | Moyenne | ✔ mesuré sur `example/` ; grep : aucun module d'alignement dans `src/` |

## 3. Décisions

- **D-Q1** : le **genre grammatical** et les **marqueurs de personne** (pronom,
  honorifique, auto-désignation) deviennent des données **structurées, versionnées et
  hachées** de la bible, extraites par le pré-passe, injectées dans la ligne d'entité,
  contrôlées par la QA quand la cible a du genre. Ils sont pilotés par un **drapeau de
  profil** (`has_grammatical_gender` côté cible, `gendered_source` côté source), pas
  par une paire de langues.
- **D-Q2** : **fermer la boucle d'audit** : audit → sélection de segments en écart →
  re-traduction ciblée → ré-audit, **bornée** (N rondes, arrêt si le nombre d'écarts ne
  baisse plus). L'audit reste lecture seule ; c'est le workflow qui orchestre la
  correction (invariants 6 et 8).
- **D-Q3** : le juge suit un **protocole MQM explicite** (prompt versionné avec
  définitions, exemples, contre-exemples, `quote`, échelle de confiance), un **score
  MQM normalisé par volume source**, un **verdict par segment**, et une **agrégation
  sans perte pour `critical`/`major`**.
- **D-Q4** : la QA déterministe **gradue** ses contrôles (`blocking` / `warning`),
  **collecte tous** les segments fautifs, et gagne trois contrôles **indépendants de
  la paire** : copie de source, identification de langue/script de sortie, méta-texte.
- **D-Q5** : la typographie est un **`TypographyProfile`** déclaratif dans le registre
  de profils (`LanguageProfile.typography` enfin lu), avec profils `fr` (complété), `en`,
  `es`, `de`, `it`, `ru`, `ja` au minimum ; idempotence testée **par profil**.
  **Répartition explicite** (E-2) : toute règle est portée soit par le **post-traitement
  déterministe** (fonction pure du texte, sans sens), soit par le **profil/la bible**
  (choix de convention ou d'œuvre), soit par le **LLM** (exige le sens) — ce dernier cas
  n'étant **jamais seul** : un contrôle déterministe le rend visible. Aucune règle n'est
  laissée implicitement au modèle ; un comportement **spécifié et testé** n'est jamais
  requalifié en bug sans décision explicite.
- **D-Q6** : le contexte est **fidèle à la date** : alias, décisions et entités ne
  sont rendus qu'à partir de leur chapitre de révélation ; le `context_hash` couvre
  **tout ce que le prompt rend** (alias, glossaire de noyau, textes de résumés).
- **D-Q7** : le **titre** (chapitre, œuvre) est traité comme un **segment de type
  `title`** : traduit, jugé, haché, exporté ; aucun libellé d'export codé en français.
- **D-Q8** : les **prompts de traduction/réparation/scène** sont enrichis par blocs
  **paramétrés par profil**, jamais par des règles par paire ; la réparation reçoit
  le **même contexte** que la traduction (préfixe, scène, voisinage).
- **D-Q9** : toute dégradation silencieuse devient **visible** (plafonds de fusion,
  profils manquants → `other`, entités non retrouvées, couture sautée) dans le bilan
  du job (invariant 9).
- **D-Q10** : aucune de ces corrections ne contourne un invariant ; en cas de conflit,
  l'invariant l'emporte et le conflit est signalé (AGENTS.md).

## 4. Travail (par lot, dans l'ordre de gain qualité / risque)

### Lot A — Corrections de **correction** (aucun changement de comportement attendu hors bug)

Petits, localisés, à livrer en premier : ils suppriment des défauts avérés sans
dépendre d'un choix éditorial.

- **A-1 `context_hash` complet (Q9, V5)** — `context/assembler.py` :
  1. ajouter aux `entity_refs` un digest des **alias rendus** (`sha256` de la liste
     triée des `alias_form` de l'entité, version d'alias max) ;
  2. ajouter au `refs` un digest du **noyau de bible rendu** (liste `(entity_id,
     decision.version)` du noyau) — il n'entre aujourd'hui que par `bible_version` ;
  3. ajouter le **digest du texte** des résumés d'arc/œuvre/précédent (en plus de
     `(ref, v)`) pour ne plus dépendre d'une version strictement incrémentée ;
  4. incrémenter `CONTEXT_RENDER_VERSION` (invalide volontairement : à annoncer, voir
     migration §6) ;
  5. factoriser `_prev_summary`/`_last_translated` (dupliqués dans
     `audit/invalidation.py:33-83` et `translation/pipeline.py:248-305`) en **une**
     fonction partagée, sans `.c{index-1:04d}` en dur : résoudre le chapitre
     précédent par **index d'ordre** dans l'œuvre, pas par format d'ID.
  Tests : un alias ajouté change `context_hash` ; un résumé modifié sans changement de
  version le change ; parité traduction/invalidation (test existant renforcé).
- **A-2 Câbler `core_limit` (P12)** — `_block_core_decisions(bible, limit)` →
  `_core_decisions(bible, limit)` ; `assemble_context(core_limit=…)` le transmet.
  Test : `core_limit=3` → 3 lignes. Critère de sélection amélioré dans le lot D.
- **A-3 Alignement validé à la source (Q7)** — `translation/translator.py:132` construit
  `{item.id: item.target …}` : les **doublons** s'écrasent silencieusement (dernier
  gagnant) et les IDs **superflus** (inventés) traversent jusqu'à la QA. Correction :
  1. valider les IDs **juste après l'appel**, **avant** de construire le dict : les
     doublons sont détectés (et signalés dans le bilan, A-8), les IDs **hors fenêtre**
     sont **écartés** à la source (un ID inventé n'appartient pas à la fenêtre : il ne
     peut jamais être une cible de réparation) ;
  2. second appel **limité aux segments manquants**, avec le même contexte et la même
     clé d'idempotence étendue de `(missing_ids, version de prompt, modèle)` ;
  3. `check_alignment` (`deterministic.py:64-75`) : renvoyer `segment_ids = missing`
     comme aujourd'hui (seuls des IDs valides) ; le test `len(got) != len(expected)`
     (l.73, **inatteignable** car `translations` est un dict) est **retiré** et la
     détection de doublons migre vers (1) ;
  4. conséquence attendue : un ID inventé comme **seul** défaut ne déclenche plus la
     réparation de **toute** la fenêtre (`pipeline.py:792-796`), puisqu'il n'atteint plus
     la QA.
- **A-4 Couture Temporal (V4)** — `temporal/book_workflow.py` : exécuter la couture
  **après chaque lot, dernier compris** (sortir le bloc de `if offset < len(arcs)`) ;
  après tous les lots, **stabilisation jusqu'au point fixe** (cascade stale au-delà des
  `seam_chapters`, comme la voie locale `pipeline.py:1512-1548`) avec un plafond de
  tours ; documenter `seam_chapters` comme minimum, pas comme borne de cascade.
- **A-5 Budget (V8)** — compter `translate-{work_id}` **et** `seam-{work_id}` dans
  `budget_status_activity` ; déclarer `BudgetExceeded` dans `non_retryable_error_types`
  de `RETRY_POLICY`.
- **A-6 Seconde chance (T8, V7)** — comparer sur le **statut publié** (ramener
  `REPAIR` à `FLAGGED` avant `is_better`), imposer une **marge minimale** de score
  (`Settings.second_chance_min_gain`, défaut 0,05, **fixé avant mesure**), transmettre
  `reasoning_effort` à `repair_window`.
- **A-7 Hygiène** — typos « d arc », « l œuvre » (`assembler.py:504,579`) : **changement
  de rendu → `CONTEXT_RENDER_VERSION`** (à grouper avec A-1) ; `extract.md:1` « v3 » →
  « v4 » ; docstring `models/prepass.py:5` ; paramètre `zh` de `_validate_type` →
  `source` ; tie-break `(attempt, id)` dans `epub.py:120-125` et `arc_audit.py:267-272`
  (aligné sur `pipeline.py:1355`).
- **A-8 Dégradations visibles (D-Q9)** — bilan du job : nombre de paires de variantes
  non examinées (plafond 100), entités « form non retrouvée dans le texte », profil
  de langue de repli (`other`) actif, couture sautée.

### Lot B — QA SOTA : juge, score, verdict par segment, contrôles génériques

C'est le lot qui rend la qualité **mesurable** ; à livrer avant d'ajuster les prompts de
traduction (sans mesure fiable, on optimise à l'aveugle).

> **Livré le 27/10 — première tranche (B-2 + gradation B-6), aucun prompt touché.**
> **B-2** : `qa/routing.py` — poids MQM standard (`MQM_SEVERITY_WEIGHT` :
> critical 25 / major 5 / minor 1 / cosmetic 0), densité normalisée par volume
> source (`count_source_units` : mots en alphabétique, caractères en CJK via
> `LanguageProfile.is_cjk`), `score = 1 − min(1, densité / MQM_FAIL_THRESHOLD)`
> avec `MQM_FAIL_THRESHOLD` fixé avant mesure (recalibrable par B-8, ce qui
> change `SCORE_VERSION`) ; la `confidence` du juge redevient un signal séparé ;
> `score()` garde sa signature (volume en mot-clé `source_units`, volume
>   nominal `SCORE_REFERENCE_UNITS` sinon) ; tous les appels de
> `pipeline.py` passent le volume réel de la fenêtre. **B-6 (gradation)** :
> `models/qa.py` — `CheckSeverity` (`blocking`/`warning`) porté par
> `DeterministicCheck.severity` (défaut `blocking` = comportement historique) ;
> `route()` ne répare plus que sur les `blocking` — `ratio`, `omission`,
> `loops`, `tu_vous` démarrent en `warning` (jamais de réparation déclenchée par
> un contrôle non calibré, §9), les contrôles non listés (dont `numbers`,
> `names`, `cjk_residual`, `dialogue_punctuation`) gardent `blocking` pour la
> non-régression zh→fr ; un échec `warning` seul donne `flagged`, jamais
> `accepted`. **`QaIssue.quote`** (modèle, persisté dans le JSON de
> `qa_results.checks`). **Migration `0021`** : `qa_results.score_version`
> (nullable, sans backfill) marquant le protocole — `NULL` = historique,
> `"mqm1-window"` = B-2 ; les scores par segment (B-3) porteront leur propre
> version. `SQLITE_COLUMN_PATCHES` complété (dev SQLite), avec rattrapage du
> patch manquant `term_decisions.confidence` (migration `0020`). Reste à
> livrer : B-1 (livré en deuxième tranche, voir ci-dessous), B-3, B-4, B-5,
> le reste de B-6 (collecte exhaustive, re-juge renforcé), B-7, B-8, B-9.

> **Livré le 27/10 — deuxième tranche (arbitrage §6.1 + B-1).**
> **Arbitrage §6.1 tranché** : l'empreinte de **contenu** du prompt effectif
> (`prompt_fingerprint`, `llm/client.py` — patron `_seeds_digest`) entre dans
> les clés d'appel et de ligne de chaque étape à prompt fichier (map, nommage,
> scène, traduction, juge, réparation / seconde chance, synonymes, `ui_locales`)
> ; le `context_hash` reste l'ancrage de fraîcheur, l'édition de `v5/`
> n'invalide que l'étape concernée ; coût unique assumé (changement de forme des
> clés). Preuves : `tests/unit/test_prompt_fingerprint.py` (+4) et les tests de
> sensibilité de clés dans `test_judge.py`, `test_scene.py`,
> `test_open_fixes.py`, `test_second_chance.py`,
> `tests/integration/test_translation_pipeline.py`.
> **B-1 livré** : `prompts/v5/judge.md` réécrit (définitions opérationnelles des
> **six** axes — `QaCategory` gagne `locale_convention` et `audience` pour la
> parité prompt/schéma, registre sorti de `terminology` au profit de `style` —
> barème de sévérité avec exemples par niveau, contre-exemples « ne pas
> signaler », localisation par `segment_id`, `quote`, `confidence` =
> P(verdict correct) ancrée, « `issues` vide si aucun défaut »). Preuve :
> `tests/unit/test_judge_prompt_v5.py` (+7, dont la parité axes ↔ `QaCategory`).
> Reste à livrer : B-3, B-4, B-5, le reste de B-6, B-7, B-8, B-9.

> **Livré le 27/10 — quatrième tranche (B-4).**
> **Agrégation sans perte** : la clé de vote devient `(segment_id, category)`
> (**sans la sévérité**) et la sévérité retenue est le **max** des passes
> signalantes — un défaut noté `major` puis `critical` par deux passes votait
> sous deux clés et tombait chacune sous la majorité (Q5) ; description =
> première passe signante, un vote par clé et par passe. **Plancher de
> conservation** : un `critical` vu par ≥ 1 passe (≥ 2 en mode renforcé, où
> une passe isolée est du bruit) survit à la minorité, marqué
> `needs_confirmation` — `minor`/`cosmetic` à minorité tombent, `major` à
> minorité tombe sous la majorité stricte (le plancher est **`critical` seul**,
> conformément à B-4 et au plan de tests ; D-Q3 « sans perte pour
> critical/major » vise la clé sans sévérité : aucune sévérité `critical`/
> `major` signalée n'est plus perdue par scission de clé).
> **Passe de confirmation dédiée** (`prompts/v5/judge_confirm.md`, même rôle
> `judge`) : « vérifie ce défaut précis : confirme ou infirme avec citation »,
> verdict binaire `ConfirmationResult` (`confirmed`, `quote`, `rationale`) ;
> **tranche avant réparation** dans `judge_window` (tous les flux : réparation,
> seconde chance, re-traduction ciblée) — infirmé → écarté, confirmé →
> conservé avec sa marque (provenance : conservé hors majorité et validé ;
> `JudgeResult.notes` porte le compte). Doute sincère → **confirme** (un
> `critical` n'est écarté que sur preuve). **Idempotence** : la clé porte
> `(segment_id, category, version de prompt, modèle)` + `prompt_fingerprint`
> du prompt de confirmation **effectif** (§6.1 : digest du texte réellement
> envoyé — défaut + segment — jamais le texte brut) : éditer
> `judge_confirm.md` ou re-vérifier un défaut sur une traduction réparée
> re-confirme. Sans prompt (prompts < v5), les défauts marqués sont conservés
> sans arbitrage (patron `load_namer_prompt`, jamais écartés par défaut).
> **Amorces réordonnées** : les 3 premières (mode par défaut) couvrent
> exactitude+complétude, terminologie+noms, résidus+fluidité (constat A5 : les
> résidus jouaient en 12ᵉ passe) ; table ramenée à **10 amorces** (3 paires +
> 7 angles, dont locale+audience) — `JUDGE_PASSES_MAX` = 10 (une valeur
> persistée > 10 serait refusée ; défauts 3/10 inchangés). **Harmonisation
> sans perte** : `sanitize_judge_result` et `merge_judge_results` dédoublonnent
> sur `(segment_id, category)` avec sévérité = max (jamais d'écrasement d'un
> doublon plus grave) ; `QaIssue.needs_confirmation` est hors schéma du juge
> (`SkipJsonSchema`). Preuves : `tests/unit/test_judge.py` (+7 : vote sans
> sévérité, plancher, plancher renforcé, clé de confirmation, amorces,
> confirmation confirmée/infirmée/sans prompt), `test_judge_guard.py` (+1),
> `test_judge_prompt_v5.py` (+3 : `judge_confirm.md`).
> Reste à livrer : B-5, le reste de B-6, B-7, B-8, B-9.

- **B-1 Prompt du juge v5 (Q3, A1)** — `prompts/v5/judge.md` : définitions
  opérationnelles par axe (accuracy, terminology, fluency, style **+ locale convention
  et audience appropriateness**, registre sorti de `terminology`), barème de sévérité
  avec 2–3 exemples par niveau (`critical` = contresens/information inventée ;
  `major` = terme de bible violé, omission d'une proposition ; `minor` ; `cosmetic`),
  **contre-exemples « ne pas signaler »** (adaptation idiomatique justifiée, variation de
  registre voulue, explicitation légitime, déplacement de ponctuation), consigne de
  **localisation par `segment_id`**, champ `quote` (extrait fautif), `confidence`
  définie comme P(verdict correct) avec échelle ancrée, règle explicite « `issues`
  vide si aucun défaut ». Paramétré par `__SOURCE_LANGUAGE__`/`__TARGET_LANGUAGE__`.
  `QaIssue` gagne `quote: str | None` ; `QaCategory` gagne `locale_convention` et
  `audience` (parité prompt ↔ schéma, le reste du pipeline est agnostique de la
  catégorie). **Livré le 27/10** (deuxième tranche).
- **B-2 Score MQM normalisé (Q3, A2)** — `qa/routing.py` : `penalty = Σ poids(sévérité)`
  avec poids MQM standard (critical 25 / major 5 / minor 1 / cosmetic 0), normalisé par
  volume source (`mots/caractères`, **unité par profil** : mots en alphabétique,
  caractères en CJK via `LanguageProfile.is_cjk`) ; `score = 1 − min(1, mqm / seuil_échec)`
  avec `seuil_échec` **fixé avant mesure** ; la `confidence` redevient un **signal
  séparé** (plus mélangée au score). `score()` garde sa signature (`float` 0→1) ;
  `is_better` compare à fenêtre égale (inchangé). Calibration : `evaluation/
  calibration.py` rejoue les poids sur le jeu annoté (B-8).
- **B-3 Verdict par segment (Q4, A3)** — `translation/pipeline.py` : dériver pour
  **chaque segment** un statut de ses issues localisées + suspects déterministes :
  `accepted` s'il n'a aucune issue `major+`, aucun suspect déterministe et des
  `minor` sous seuil ; sinon `flagged`. Le score par segment suit B-2 (normalisé sur le
  segment). Faisabilité vérifiée : `translations.status` est **déjà par segment**
  (`_persist_translation(..., status=final_status)` appelé dans la boucle par `seg_id`,
  `pipeline.py:862-884`) — il suffit de remplacer la valeur unique `final_status` par un
  statut **dérivé par segment**, **sans nouvelle colonne**. Conséquences à traiter
  **explicitement** (elles lisent aujourd'hui le statut de **fenêtre**) :
  1. `result.accepted` / `result.flagged` (`pipeline.py:901-904`) comptent désormais les
     **segments** par statut, plus `len(window.segment_ids)` en bloc ;
  2. `sync_chapter_status` (`pipeline.py:568-593`) : `flagged` si **un** segment l'est —
     comportement conservé, mais maintenant **significatif** (aujourd'hui tout le
     chapitre bascule ensemble) ; l'écran de relecture n'affiche que les segments
     réellement douteux ;
  3. la **seconde chance** (`pipeline.py:907`, `final_status == "flagged"`) se déclenche
     sur la présence d'**au moins un** segment `flagged`, et `sc_targets` est **limité
     aux segments `flagged`** (au lieu de la fenêtre entière) — réduit le coût et le
     risque de dégrader des segments acceptés ;
  4. le verdict de **fenêtre** reste un agrégat (pire segment) pour le routage de
     réparation (`routing.route`) — la boucle de réparation (`pipeline.py:781-821`) est
     inchangée ;
  5. la ligne QA de fenêtre reste **ancrée** sur le premier segment (BF-10,
     `_qa_outs`/`_shared_qa_outs`) ; chaque segment lit ses propres issues (filtrées par
     `segment_id`) en plus de la QA partagée ;
  6. `is_better` (`routing.py:69-86`) compare à fenêtre égale : inchangé, mais il compare
     désormais **le nombre de segments `accepted`** avant le score (sinon un candidat qui
     améliore 1 segment et en dégrade 5 serait retenu — constat T8).
  Migration : aucune colonne ; `score_version` (migration `0021`) distingue les scores
  par segment des scores de fenêtre historiques.

  > **Livré le 27/10** (troisième tranche). `routing.segment_statuses` dérive le
  > verdict par segment (règle stricte du §ci-dessus ; **doute non localisable** —
  > verdict de fenêtre défavorable sans aucun signal localisable — → fenêtre
  > entière flaggée, graduation B-6 ; un signal localisé, même `minor`, ne doute
  > que de son segment). `translations.status` porte le statut par segment
  > (finalisation **et** publication seconde chance) ; les compteurs
  > `result.accepted`/`flagged` comptent par segment (§1) ;
  > `sync_chapter_status` inchangé mais significatif (§2) ; la seconde chance se
  > déclenche sur fenêtre douteuse (agrégat des segments douteux) et
  > `sc_targets` **focalise** les segments douteux (signaux ∪ `flaggés`, repli
  > fenêtre entière seulement sans signal — §3) ; verdict de fenêtre inchangé
  > pour la boucle de réparation (§4) ; QA de fenêtre inchangée, issues du juge
  > **filtrées par `segment_id`** dans les vues segment
  > (`review._qa_outs(segment_id=…)`, §5) ; `is_better` départage par le nombre
  > de segments `accepted` avant le score (§6). `SEGMENT_SCORE_VERSION =
  > "mqm1-segment"` : `evaluate_candidate` (évaluation par segment) la porte,
  > `_original_qa_out` ne compare plus que du segment-à-segment (masquage des
  > autres protocoles) — le gate `score_version` du front est inchangé. Garde
  > anti-écrasement : **statut épinglé par segment** (`published_statuses`) — un
  > marquage humain (`accepted` ↔ `flagged`, sans nouvelle ligne) rend le
  > segment inéligible (faille refermée : une ligne `accepted` humaine n'est
  > plus réécrivable par la seconde chance). Preuves :
  > `tests/unit/test_routing.py` (+7 : `segment_statuses`, T8),
  > `tests/integration/test_translation_pipeline.py` (comptes par segment,
  > ciblage focalisé, garde à statut épinglé),
  > `tests/web/test_review.py` (comparaison segment-à-segment). 1259 tests verts.
- **B-4 Agrégation sans perte (Q5, A4)** — `qa/judge.py:aggregate_judge_results` :
  clé de vote `(segment_id, category)` ; sévérité retenue = **max** des passes
  signalantes ; un `critical` vu par **≥ 1 passe** (≥ 2 en mode renforcé) est conservé
  et marqué `needs_confirmation` ; une passe de **confirmation** dédiée (même juge,
  prompt « vérifie ce défaut précis : confirme ou infirme avec citation ») tranche
  avant réparation. Les amorces sont **réordonnées** pour que les 3 premières couvrent
  exactitude+complétude, terminologie+noms, résidus+fluidité (mode par défaut).
  Idempotence : la clé de confirmation porte `(segment_id, category, version de prompt,
  modèle)`, jamais le texte.

> **Livré le 27/10** (quatrième tranche) — décisions sémantiques et
> preuves dans le bloc « quatrième tranche » ci-dessus.

> **Livré le 27/10 — cinquième tranche (B-5).**
> **`qa/generic.py`** (pur, sans LLM, sans import `Settings` — les seuils lui
> sont passés via `GenericThresholds`) : sept contrôles, gradués —
> `copy_of_source` (rapidfuzz **épinglé `3.14.6`**, normalisation
> lettres/chiffres NFKC, seuil `generic_copy_of_source_ratio` = 90, segments
> < 10 caractères normalisés non jugés, **hors formes `keep`** : les
> `TermDecision.strategie == "keep"` sont exclues de la similarité —
> identiques par conception, jamais un signal de non-traduction — et hors
> `author_note`) **blocking** ; `target_script` (`LanguageProfile.script`,
> **nouveau champ** — « latin », « han », « japanese » kanji-ou-kana,
> « cyrillic », …, `None` = inerte ; majorité stricte des lettres)
> **blocking** ; `target_language_id` (**`lingua` optionnel** — extra
> `[lingua]` **épinglée `lingua-language-detector==2.2.0`**, mypy override —
> derrière le drapeau `generic_lingua_enabled` **et** le seuil de confiance
> `generic_lingua_min_confidence` (0.5) : en dessous, indéterminé, jamais
> signalé ; inerte **et explicite** sans drapeau ni dépendance) **blocking** ;
> `encoding` (mojibake : U+FFFD, C1, « Ã© »-style, « â€ »-style)
> **blocking** ; `meta_text` (marqueurs auteur/éditeur — constat E-5b —
> **et** item 3 du présent B-5 : formules méta « Voici la traduction »,
> fences Markdown, balises de raisonnement résiduelles, JSON parasite)
> **warning** ; `balanced_delimiters` (paires + guillemets droits, par
> segment) **warning** ; `ngram_repetition` (motif 1–8 jetons répété
> `generic_ngram_min_repeats` (3) fois de suite, jetons mots ou caractères
> selon `space_aware`, + boucle de texte entier) **warning**.
> **Décision de graduation** : `meta_text` reste `warning` (B-5 et la
> doctrine « un contrôle non calibré ne fait jamais réécrire du texte » — la
> liste B-6 qui le met en `blocking` sera réexaminée à la calibration) ;
> `target_script` suit `target_language_id` en `blocking`.
> Intégrés en fin de `run_deterministic_checks` (17 contrôles) via
> `run_generic_checks(..., bible=)` ; `pipeline._generic_thresholds(settings)`
> alimente les 4 points d'appel ; registre `SETTING_SCHEMAS` +
> `SETTINGS_FIELDS` + libellés en/fr (913 chaînes, parité). Seuils **fixés
> avant mesure** (calibration B-8). Preuves : `tests/unit/test_generic.py`
> (+14, dont formes `keep`, meta/fences/JSON, détection lingua réelle sous
> garde de disponibilité), `tests/unit/test_deterministic.py` (inventaire et
> graduation étendus), `tests/unit/test_config_store.py` (inventaire).
> Reste à livrer : le reste de B-6, B-7, B-8, B-9.

> **Revue locale du 27/10 soir (4 constats, tous traités).**
> **(1) Escalade de sévérité minoritaire contournant la confirmation** — la
> clé `(segment_id, category)` survit à la majorité, mais le niveau `max` peut
> n'être porté que par une passe isolée (deux `minor` + un `critical` :
> réparation sans arbitrage). La **sévérité retenue** `critical`/`major` dont
> les votes de niveau restent sous la majorité est désormais marquée
> `needs_confirmation` même sur une clé majoritaire — cette lecture donne enfin
> son sens exact à §9 (« confirmation limitée aux `critical`/`major` à
> minorité de passes »). **Deuxième passe de revue** : l'infirmation
> n'écrase plus le défaut — repli sur `QaIssue.fallback_severity`, la sévérité
> la plus haute soutenue par une **majorité cumulée** de passes (deux `minor`
> + un `critical` infirmé reste un `minor` que la majorité a vu) ; seule une
> survie par le plancher (aucune sévérité majoritaire) est écartée sur
> infirmation — la garantie « agrégation sans perte » tient jusqu'au verdict.
> **(2) Détecteur `lingua` reconstruit
> à chaque appel** — construit une fois (`lru_cache`), les modèles sont
> lourds. **(3) `balanced_delimiters` : faux positifs** sur citations
> multi-paragraphes (`«` en tête de paragraphe, `»` en fin du dernier),
> amorces `1)`, émoticônes `:)` — le contrôle compare désormais à la
> **source** : par classe (parenthèses/crochets, guillemets), seul un
> déséquilibre **introduit par la traduction** (source équilibrée, ouverture
> tentée côté cible ou présente côté source) est signalé ; les faux positifs
> ne déclenchent plus la seconde chance sur du texte correct. **(4)
> `ngram_repetition` : faux positifs** sur « Non, non, non ! », « Vite,
> vite ! », onomatopées — seuil de répétitions **échelonné par taille du
> motif** (1 jeton : `min+2` ; 2 : `min+1` ; ≥3 : `min`) et **garde source**
> (une répétition déjà présente dans la source — anaphore — n'est jamais une
> boucle de génération). Preuves : `test_judge.py` (+2 : escalade minoritaire
> marquée/arbitrée), `test_generic.py` (+2 : délimiteurs vs source, rhétorique
> et anaphores).
- **B-5 Contrôles génériques (Q6, A5, A13)** — `qa/deterministic.py` + `qa/generic.py`
  (nouveau, pur) :
  1. `copy_of_source` : similarité normalisée source/cible (`rapidfuzz`, dépendance
     **épinglée**) ≥ 0,9 sur un segment de plus de `N` caractères, **hors** formes
     de bible conservées par décision (`strategie="keep"`), hors `author_note` ;
  2. `target_script` / `target_language_id` : au minimum **détection de script** de la
     sortie vs script attendu du profil cible (`LanguageProfile.script`, nouveau champ) ;
     détecteur de langue (`lingua`, épinglé) **optionnel** derrière un seuil de
     confiance et un drapeau de config — dégradation sûre si absent ;
  3. `meta_text` : « Voici la traduction », fences Markdown, balises de raisonnement
     résiduelles, JSON parasite ;
  4. `balanced_delimiters` (guillemets, parenthèses, crochets) ;
  5. `ngram_repetition` intra-segment (boucle de génération) ;
  6. `encoding` : caractères de remplacement (`�`), mojibake courant.
  Tous **sans** règle par paire ; seuils dans `Settings`, **fixés avant mesure**.
- **B-6 Gradation et exhaustivité (A6, A12)** — `DeterministicCheck.severity ∈
  {blocking, warning}` ; seuls les `blocking` déclenchent `repair` (`ratio`, `omission`,
  `tu_vous`, `loops`, `ngram` démarrent en `warning` tant qu'ils ne sont pas calibrés ;
  `alignment`, `inline_tags`, `copy_of_source`, `target_script`, `meta_text` en
  `blocking`). Chaque contrôle **collecte tous** ses segments fautifs
  (`segment_ids` complet, `details` tronqué). Une **confiance basse** déclenche une
  **passe de re-juge renforcée** (mode 10 passes) avant `flagged`, plutôt qu'un flag
  direct.
- **B-7 Contexte du juge (A11)** — `qa/judge.py:build_judge_messages` : ajouter les
  blocs **arc** (`blocks[1]`) et **continuité** (`blocks[3]`) et une **version compacte**
  de l'analyse de scène (locuteur, registre par segment). `slice_context` conserve ces
  blocs en tête de chaque lot (repères inter-lots). Les budgets de `plan_judge_batches`
  les comptent (`JUDGE_STRUCTURED_REQUEST_TOKENS`).
- **B-8 Calibration** — constituer un **jeu annoté** (≥ `MIN_ANNOTATED = 30`, par
  paire de langues) ; `calibration.py` rejoue poids MQM, `seuil_échec`, seuil de
  confiance et mode de confirmation ; rapport kappa. Les seuils retenus sont figés
  dans `Settings` avec la date de calibration (provenance, invariant 9).
- **B-9 Contrôles réorientés (A7, A8, A9, A10)** :
  - `check_ratio` : bornes par **famille de scripts** (CJK→latin, latin→latin,
    cyrillique→latin…) dans `LanguageProfile`, plancher de longueur source, borne
    robuste par médiane de fenêtre (comme `omission.py`) ; script de calibration par
    quantiles 1 %/99 % sur corpus parallèle ;
  - `check_numbers` : tokenisation à **frontières** (`(?<!\d)…(?!\d)`), normalisation
    des séparateurs de milliers/décimaux par profil, chiffres chinois via
    `chinese_to_int` (existe), table « nombre en lettres » **optionnelle** par langue
    cible ;
  - `check_dialogue_punctuation` : les conventions acceptées viennent de
    `TypographyProfile` de la **cible** (lot E), pas de `"`/`«` en dur ; vérifier
    l'équilibre ;
  - `check_tu_vous` : **par segment**, via les locuteurs de l'analyse de scène,
    règles **à date** (`_address_rules_a_date`, même fonction que le prompt),
    `segment_ids` renseignés, marqueurs par profil cible.

### Lot C — Genre grammatical et marqueurs de personne (Q1, P1, P9)

Gain qualité majeur pour toute source sans genre explicite (zh/ja/ko) vers une cible à
accords ; sans effet de bord pour les autres (drapeaux de profil).

- **C-1 Schéma d'extraction** — `models/prepass.py` : `ExtractedEntity.gender ∈
  {masculine, feminine, neuter, plural, unknown}` + `gender_evidence: str | None`
  (fragment source) ; `ExtractedAddress.honorific: str | None` (forme source :
  -san/-sama, 先生…) ; nouveau `ExtractedSelfRef` (auto-désignation : 俺/僕/私,
  « je »/« moi » avec registre). `prompts/v5/extract.md` + `extract.json` : consignes
  paramétrées par `LanguageProfile.gendered_source` (la source marque-t-elle le genre ?)
  et par la cible (`has_grammatical_gender`) ; « ne pas deviner : `unknown` plutôt
  qu'inventer ».
- **C-2 Persistance versionnée** — `entities.gender` (+ `gender_from_chapter` pour les
  transitions) et `character_facts`-like append-only pour les marqueurs de personne ;
  migration Alembic **nullable, sans backfill** ; réduction dans `reduce.py` par **vote
  majoritaire pondéré par les preuves** (une transition explicite l'emporte à date) ;
  `auteur` ∈ `prepass | human | inherited` (même régime que les autres familles).
- **C-3 Rendu et hash** — `assembler.py:_block_entities` : ligne `genre : féminin` /
  pronoms attendus ; `entity_refs` gagne `gv` (version de genre) → `context_hash` ;
  matrice d'appel rendue **dirigée** (`A → B : vous`, P9) avec plage, niveau
  (`familier/neutre/respectueux/honorifique`) au-delà de `tu/vous`.
- **C-4 QA d'accord** — contrôle déterministe **optionnel** quand
  `has_grammatical_gender` (cible) : marqueurs d'accord par profil cible
  (`TermRules`-like : pronoms, déterminants, participes à désinence) ; démarre en
  `warning` (B-6), promu `blocking` après calibration.
- **C-5 Webui** — écran Bible : champ genre éditable (édition `auteur="human"`,
  invalidation), indicateur « N entités de genre inconnu ».
- **C-6 Prompt** — `translate-constraints.md` : « respecter le genre/pronoms fournis
  par entité ; ne jamais en changer d'un chapitre à l'autre ».

### Lot D — Contexte fidèle, résumés, noyau (Q10, P2–P4, P7, P8, P10–P12)

- **D-1 Anti-spoiler à date (Q10, P4)** — le rendu de la ligne d'entité n'inclut un
  alias que s'il est **apparu avant ou au chapitre courant** (`from_chapter ≤ ch`) ;
  `AliasIndex` accepte un **filtre de chapitre** (index par arc ou filtre
  post-détection), `present` ne contient que les entités dont `first_chapter ≤ ch` ;
  `TermDecision.valid_from_chapter/valid_to_chapter` enfin lus à la sélection de
  décision. Tout entre dans `context_hash` (A-1). Test : un alias révélé au chapitre
  300 n'apparaît pas au chapitre 1.
- **D-2 Index d'alias source-aware (P2)** — `AliasIndex(aliases, source_profile)` :
  vérification des **frontières de mots** après l'automate pour les scripts à espaces
  (réutilise `TermRules.word_boundaries` du profil **source**) ; sous-chaîne conservée
  pour les scripts sans espaces ; extraction : demander **toutes les surfaces
  fléchies vues** (lemme + formes) pour les langues flexionnelles ; `_compact` ne
  retire plus apostrophes ni espaces internes en alphabet latin (casse, NFC, espaces
  multiples seulement) ; tests : « Han » ≠ « Hannah », « Ma Ry » ≠ « Mary ».
- **D-3 Fusions avec contexte et sans plafond silencieux (P5, P6)** — `_alias_messages`
  et `_validate_type` reçoivent **2–3 extraits** (`segment_id` + court texte source) et
  les relations/faits déjà extraits du groupe ; le plafond 100 est remplacé par un
  traitement **par lots** de paires (comme `COUNCIL_CHUNK`) avec **bilan du reliquat**
  (A-8) ; seuil de longueur par script (2 caractères CJK, ≥ 3 latins).
- **D-4 Homonymes et titres évolutifs (P7)** — extraction : champ `disambiguator`
  optionnel ; `entity_id` reste `sha256(compact(canonique))` mais un conflit même nom /
  contextes divergents déclenche une **validation LLM de séparation** (verdict `split`)
  ; lien daté `alias_of(from_chapter)` pour les titres évolutifs (« Prince » → « Roi »).
- **D-5 Fiches à date bornées (P8)** — plafond de `K` faits par entité (les plus récents
  et les plus importants), **fold périodique** en fiche condensée, `supersedes` pour les
  faits contradictoires issus de la pré-passe (pas seulement édition humaine) ; champs
  structurés optionnels `statut`/`camp`.
- **D-6 Guide de style sur extraits (P10)** — `prepass/style_guide.py` : 3–6 **extraits
  source stratifiés** (`segment_id`) en entrée en plus des résumés ; `chengyu` →
  `idioms_fixed_expressions` (champ libre `conventions` avec libellés fournis par le
  profil source) ; champ `address_and_names` (patronymes, ordre nom/prénom,
  honorifiques) ; rendu `assembler.py:355` neutre ; migration de lecture pour les
  anciens guides (`chengyu` → alias).
- **D-7 Résumés (P11)** — **troncature par la tête** (jamais la fin de l'arc) ;
  « **état de fin d'arc** » structuré (matrice d'appel + faits retenus + entités actives)
  en plus du texte, injecté au début de l'arc suivant (invariant 8 : point de départ
  des arcs parallèles) ; plafond de résumé d'œuvre rendu **proportionnel** (budget de
  préfixe, voir D-8) ; le repli mécanique de `bound_summary` documenté et visible (A-8).
- **D-8 Noyau et budget de préfixe (P12)** — critère composite : nombre de chapitres
  distincts × poids du type + priorité aux `role == protagonist` (champ aujourd'hui
  jeté, `models/prepass.py:29-45`) ; lignes avec alias et stratégie ; **budget de
  préfixe** en tokens estimés (guide + résumé d'œuvre + résumé de série + noyau) avec
  **dégradation déterministe** (réduire d'abord le noyau périphérique, puis les
  résumés) — jamais de troncature silencieuse.
- **D-9 Découverte d'entités nouvelles (P3)** — phase « **delta** » en fin d'arc :
  extraction sur les segments **sources** de l'arc, noms inconnus par différence avec
  l'index ; nouvelles entités/alias/faits en `auteur="delta"` version +1 ; décision de
  nommage via le rôle `namer` (`docs/plan-nommage-entites.md`).
  **Conflit d'invariants à arbitrer avant de coder** (AGENTS.md : « signaler le conflit
  plutôt que de le contourner ») :
  - invariant 2 demande une bible **« enrichie en continu »** ; invariant 8 demande une
    **bible v0 gelée** pour le parallélisme des arcs. Ils ne se contredisent que si le
    delta modifie la bible **pendant** que des arcs parallèles la lisent.
  - **Arbitrage proposé** : le delta s'exécute **entre** deux lots d'arcs (et en fin de
    run), jamais pendant un lot. Les arcs d'un même lot partent de la **même** version de
    bible (invariant 8 préservé) ; le lot suivant part de la bible **v0 + deltas** déjà
    validés (invariant 2 respecté). Les entités découvertes ne **modifient** aucune
    décision existante (append-only, `auteur="delta"`), donc ne rendent **jamais**
    périmée une traduction qui ne contient pas la nouvelle forme.
  - **Invalidation ciblée** : `invalidate_stale` ne marque `stale` que les chapitres dont
    la fenêtre **contient** la nouvelle forme. Pour que ce soit exact, le `context_hash`
    doit dépendre des **entités présentes** (déjà le cas : `entity_refs` ne porte que
    `present`), donc une nouvelle entité absente d'un chapitre **ne change pas** son
    hash. La granularité reste le **chapitre** (`mark_stale`, `invalidation.py:201-242`) ;
    un hash par segment est **hors périmètre** (coût/bénéfice, voir risques).
  - Cohérence avec `plan-nommage-entites.md` : une entité `delta` sans décision reste
    **non décidée** jusqu'au `namer` (D-N1) — jamais de repli « identité ».

### Lot E — Typographie par profil et export (Q8, V3, V6, V9–V11)

- **E-1 `TypographyProfile` (Q8, V6)** — `languages.py` : dataclass déclarative (guillemets
  par niveau, tiret de dialogue, tiret de plage, espaces avant `: ; ! ?`, suspensions,
  apostrophe, séparateurs de milliers/décimaux, casse des titres : `sentence | title`,
  ordinaux) ; `apply_typography(text, language)` lit `get_profile(language).typography`
  via `normalize_language_code` (donc `fr-CA`, `fr_FR` traités) ; **profils livrés** :
  `fr` (corrigé), `en`, `es`, `de`, `it`, `ru`, `ja`, `zh`/`ko` (ponctuation pleine
  largeur) ; `other` = identité **déclarée** (pas implicite).
- **E-2 Profil `fr` : répartition explicite déterministe / LLM (V6, D12, invariant 7)** —
  **Principe de décision** (aucune règle de typographie n'est laissée *implicitement* au
  modèle) : pour chaque règle, on tranche **qui la porte** selon un critère unique.

  | Qui la porte | Critère | Garantie |
  |---|---|---|
  | **Post-traitement déterministe** | la règle est une **fonction pure du texte de sortie**, sans jugement sémantique (caractères, espaces, séquences) | idempotente, testée, indépendante du modèle (D12) |
  | **LLM (prompt)** | la règle **exige de comprendre le sens** (choix éditorial, nom propre, registre) | **jamais seule** : un **contrôle déterministe** détecte l'écart (`warning`, B-6) et le rend visible |
  | **Décision de bible / profil** | la règle est un **choix d'œuvre ou de convention** (casse des titres, tiret de dialogue) | déclarée dans `TypographyProfile` / bible, versionnée, hachée |

  Application aux points litigieux :
  1. **Espace avant `: ; ! ?` et `»`** → **déterministe, par insertion**. C'est une pure
     fonction des caractères : ne pas dépendre de ce que le modèle émet (« Quoi? » comme
     « Quoi ? » doivent donner le même résultat). Normalisation d'abord
     (supprimer toute espace/NBSP/NNBSP existante avant ces signes), **puis** insertion de
     la bonne espace — c'est ce qui règle l'idempotence NBSP/U+202F (◇) **par
     construction** et non par correctif. Gardes : `://`, horodatages `\d:\d`, nombres,
     balisage inline, contenu entre balises de code. **Pas** de décision LLM.
  2. **Guillemets, apostrophes, suspensions, tirets `--`, séparateurs de milliers** →
     **déterministe** (déjà le cas). Le prompt continue de demander des guillemets droits
     neutres (`translate-constraints.md:6-7`) mais le post-traitement **accepte** aussi les
     guillemets typographiques déjà émis (idempotence existante).
  3. **Casse des titres** → **choix de convention, pas de bug** : `title_case` met une
     majuscule à chaque mot hors mots fonctionnels, et ce comportement est **spécifié**
     (`test_typography.py:90-94`, `:117-118`). Il n'est donc **pas** un défaut : c'est
     **un des deux usages** (`title` : « Le Retour du Roi » ; `sentence` :
     « Le retour du roi »). La **décision est portée par le profil** (`TypographyProfile.
     title_case ∈ {"sentence", "title"}`), `fr` conservant sa valeur actuelle **par
     défaut** (aucun changement de comportement sans décision explicite) ; la **bible** peut
     la surcharger par œuvre. Le **LLM ne décide jamais** la casse d'un titre (il sort un
     titre ; le profil le met en forme).
  4. **`format_numbers("1,234")`** → **conservé tel quel** : l'ambiguïté décimale est un
     choix **documenté et testé** (`test_typography.py:79`). Ne **pas** « corriger » : sans
     le sens (« 1,234 » est-il 1,234 ou 1 234 ?), toute règle déterministe serait fausse
     dans un cas. **Ce qui relève du sens relève du LLM + contrôle** : le prompt demande
     d'écrire les nombres avec la convention de la langue cible (séparateur décimal et de
     milliers) ; `check_numbers` (B-9) vérifie la **présence** du nombre après
     normalisation. Le post-traitement ne touche que les cas **non ambigus** (≥ 2
     séparateurs, déjà couvert).
  5. **Ordinaux** (`1st` → `1er`, `2nd` → `2e`) → **déterministe uniquement pour les
     résidus anglais**, étendu à `1re` (féminin) **si et seulement si** le genre du nom
     est connu (lot C) ; sinon **non touché** et signalé par un contrôle (`warning`). Les
     ordinaux **en toutes lettres** (« deuxième ») sont du ressort du LLM.
  6. **Tiret de dialogue** (cadratin en début de réplique vs guillemets) → **décision de
     profil** (`TypographyProfile.dialogue_style ∈ {"quotes", "dash"}`) : `fr` garde
     `quotes` (comportement actuel) ; `es`/`ru` utiliseront `dash`. Le post-traitement
     **convertit** entre les deux selon le profil ; le LLM n'a pas à choisir.
  7. **Noms propres, termes de bible, registre** → **LLM + bible** (invariant 2), jamais le
     post-traitement. Le contrôle `check_names` reste le garde-fou.

  **Invariants à tenir** : idempotence `f(f(x)) == f(x)` **par profil** (E-3) ;
  déterminisme (mêmes entrées → mêmes sorties) ; le balisage inline de l'IR n'est jamais
  altéré ; toute règle ajoutée au post-traitement a un test **avant** et **après** (golden)
  et un test de propriété.
- **E-3 Idempotence par profil** — tests de propriété (Hypothesis) `f(f(x)) == f(x)`
  paramétrés sur **tous** les profils ; golden files par profil.
- **E-4 Titres traduits (V3, D-Q7)** — le titre de chapitre devient un **segment
  `title`** (nouveau `SegmentType.TITLE` ou drapeau `Chapter.title_segment_id`), traduit
  avec les décisions de bible, jugé (axe `fluency`/`terminology`), haché ; le **titre de
  l'œuvre** et l'auteur suivent le même chemin (étape d'export « métadonnées ») ;
  `_chapter_title` : libellé de chapitre issu du **profil cible** (`chapter_label`), repli
  générique `#N` plutôt que « Chapitre » français ; description DC et libellés de
  glossaire par profil. Migration : segments `title` créés à la **ré-ingestion** ou par
  commande dédiée (les IDs de segments d'une œuvre déjà traduite ne changent pas : ajout
  en fin d'index de chapitre, voir risques).
- **E-5 Notes d'auteur (V9)** — **persister** `Chapter.author_notes` (table dédiée,
  migration), exposer dans la webui, **choix assumé** : non traduites par défaut, option
  d'export « section Notes » ; commentaire `deterministic.py:27` corrigé ; règles
  `author_note` par profil source (au-delà de zh) via `CleanerRules` — **sans** mots-clés
  d'une langue dans le chemin par défaut de `other`.
- **E-5b Paratexte de traducteur/éditeur (V12)** — le mécanisme existe déjà
  (`CleanerRules.author_note` + `cleaner.clean` qui route vers `author_notes`,
  `ingestion/cleaner.py:38-47`) : le correctif est une **règle de profil**, pas un nouveau
  module.
  1. **Règle `en`** : `LanguageProfile("en").cleaner = CleanerRules(author_note=…)` avec un
     motif de **crédits de traduction** en tête de chapitre (`Translator:`, `Editor:`,
     `Proofreader:`, `Translated by`, `Edited by`), **ancré en début de ligne** et **borné**
     (ligne courte) pour ne **jamais** capturer du récit (« The translator nodded. » ne
     matche pas). Même démarche pour `fr` (« Traduction : », « Relecture : ») et `ja`/`zh`
     (déjà traité côté zh). **Légitime dans le profil** : `languages.py` est la seule source de
     règles linguistiques par profil (CHECKLIST §0) ; **interdit** dans le chemin par défaut
     de `other` (aucun mot-clé d'une langue — plan-ingestion D-T3).
  2. **Repli agnostique du script** pour `other` et les profils sans règle : détecter le
     paratexte par **structure**, pas par mots — une **même ligne courte répétée en tête de
     ≥ 80 % des chapitres** est du paratexte (signal statistique indépendant de la langue ;
     c'est exactement le cas de `example/` : 20/20). Seuil **fixé avant mesure**, revue
     humaine via le rapport d'ingestion (`fallback`/`renumbered` existants) plutôt que
     suppression silencieuse.
  3. **Provenance** : le paratexte retiré va dans `chapter_author_notes` (E-5, jamais jeté),
     avec la **cause** (`rule` | `repeated-header`) — invariant 9 ; **rien n'est supprimé
     sans trace**.
  4. **Tests** : sur extraits minimaux versionnés (pas `example/`, ignoré par git) — « Translator:
     … Editor: … » en tête retiré ; une phrase de récit contenant « translator » **conservée** ;
     répétition en tête de 20/20 chapitres détectée ; répétition sur 2/20 **non** détectée ;
     idempotence de `clean`.
  Effet attendu : le paragraphe de crédits **n'entre plus** dans l'IR anglais, donc n'est ni
  traduit ni extrait comme entité (« Strivon », « Ash », « Geoffrey_ »).
- **E-5c Alignement inter-versions (V13)** — module `evaluation/parallel_corpus.py` (voir
  `plan-validation-hypotheses.md` V-11/V-12) : appariement **par chapitre** d'abord (suffit à
  H5), aligneur paragraphe **monotone** (programmation dynamique sur longueurs, type
  Gale–Church) **différé** et décidé sur les données de V-11 ; réutilise `parse_epub`.
  **Hors chemin de traduction** : outil d'évaluation, pas une étape du pipeline.
- **E-6 Profils de langue manquants (V10)** — profils **déclaratifs** pour `ko`, `ru`,
  `de`, `es`, `it`, `pt` (chapitrage, `politeness` T-V morphologique, `term_rules` avec
  flexions, `dialog_quotes`, `script`, `typography`, `RATIO` par famille) ; `other` reste
  le repli et **déclenche un avertissement visible** (A-8) ; un profil se teste par un
  jeu minimal (chapitrage, typographie, T-V, résiduel) pour entrer au registre.
- **E-7 EPUB (V11)** — TOC hiérarchique (arc → chapitre) ; JSONL avec `context_hash`,
  modèle, statut, `auteur` de la décision ; tie-break `(attempt, id)` (A-7).

### Lot F — Prompts de traduction, scène, réparation (T1–T11)

À livrer **après** le lot B (mesure fiable) pour pouvoir **attribuer** les gains.

- **F-1 Prompt de traduction v5 (T1)** — `translate.md` + `translate-constraints.md`
  enrichis par **blocs paramétrés par profil** (jamais par paire) : arbitrage fidélité/
  naturalité, voix et temps narratif (rappel du guide de style), dialogues (conventions
  de la cible via `TypographyProfile`), onomatopées, idiomes/expressions figées (« adapter
  vs gloser selon `intent` »), humour, poésie, messages système, pensées, titres et
  segments courts, répétitions voulues, genre/pronoms (C-6), `__DIALOGUE_RULES__`,
  `__IDIOM_RULES__`, `__NARRATIVE_TENSE__` renseignés par le profil.
- **F-2 Lecture de la scène (T2)** — consigne explicite : suivre `intent`
  preserve/adapt/gloss, politesse par locuteur ; `Speaker.politeness` devient une
  **énumération** alignée sur la matrice d'appel (C-3) ; `speakers[].entity` inconnus
  remontent comme **candidats d'entités** au delta (D-9).
- **F-3 Type de segment dans la fenêtre (T3)** — `[id|type] texte` dans
  `_block_window` ; consigne associée (titre court, poème, système).
- **F-4 Guide de style à l'analyste (T4)** — `scene_prefix` inclut au moins
  `voice`/`tense` ; la mention « Pas de guide de style » est retirée de `scene.md`.
- **F-5 Réparation à contexte complet (T5)** — `build_repair_messages` : préfixe stable,
  scène (registre + références pertinentes), continuité, **voisinage** (±2 segments avec
  leur traduction courante) ; `repair.md` : consigne de voix/temps ; pour
  `retranslate_segments` (demande humaine), consigne « autre formulation, même
  fidélité » plutôt que `issues=[]`.
- **F-6 Réparation locale (T6)** — un défaut sans `segment_ids` ne déclenche plus la
  réparation de la fenêtre entière : **attribution déterministe** au segment le plus
  probable ou passage en `warning` (B-6) ; la fenêtre entière n'est réparée que sur
  décision explicite.
- **F-7 Fenêtrage adaptatif de la traduction (Q7, T-)** — `translate_window` : découpage
  **a priori** au-delà d'un seuil estimé de tokens de sortie (sur le modèle de
  `plan_judge_batches`), **repli par division** sur `LlmTruncatedError` (comme le juge),
  avec **chevauchement de continuité intra-chapitre** (dernières lignes traduites de la
  sous-fenêtre précédente) ; `context_hash` par sous-fenêtre ; `complete_resilient`
  utilisé comme pour la scène. L'architecture le notait déjà comme chantier distinct
  (`architecture.md` §7.1).
- **F-8 Continuité inter-arcs (T7)** — le bloc continuité **étiquette** explicitement
  « source non traduite » quand N-1 est absent, ou omet le verbatim au premier passage
  (la couture A-4 corrige ensuite) ; avec D-7, l'**état de fin d'arc** amorce l'arc.
- **F-9 Effort et risque (T9, T11)** — `is_hard_window` : escalade **proportionnelle**
  (part de segments `poem`/`system`, pas un seul) ; `scene.risk_segments` peut escalader
  la **passe initiale** via un second appel ciblé ; heuristiques `POEM`/`SYSTEM`
  déplacées en **règles de profil** (`SegmentRules`) pour ja/en/fr, faux positifs
  `歌|词|诗` bornés (longueur, position) ; température par rôle (`RoleConfig`, vérifiée
  avec le mode de thinking du provider).
- **F-10 Politesse et libellés génériques (T10)** — `PolitenessRules` étendu aux
  profils T-V morphologique (es, de, it, ru, pt) ; rendu « MATRICE D'APPEL » et
  marqueurs lus du **profil cible** ; plus de « tu/vous » en dur dans
  `pipeline.py:81-86` ; typos corrigées (A-7).

### Lot G — Audit, dérive stylistique, boucle fermée (Q2, V1, V2)

- **G-1 Boucle audit → correction (Q2, V1)** — `BookWorkflow` (et `stages.py`, CLI) :
  audit → `AuditFinding.segment_id` → `invalidate_stale` ciblé → `retranslate_segments`
  → ré-audit ; **N rondes maximum** (`Settings.audit_max_rounds`, défaut 2), arrêt si
  le nombre d'écarts ne baisse plus (pas de ping-pong) ; budget : compté dans le
  même `run_id` agrégé que les coutures (A-5) ; résultat **persisté** (table
  `audit_findings` : round, type, segment, statut) au lieu de simples compteurs.
- **G-2 Audit de dérive stylistique (V2)** — **statistiques stylométriques
  déterministes** par arc et par chapitre (longueur moyenne de phrase, taux de dialogue,
  ratio de longueur source/cible, richesse lexicale, ponctuation) comparées **arc à
  arc** (z-score borné) ; **audit LLM échantillonné** (extraits de fin de l'arc N-1 et
  de début de l'arc N + guide de style → verdict de continuité de ton/registre) ;
  seuils **fixés avant mesure** ; sortie : `AuditFinding(type="style_drift")`.
- **G-3 Audit tu/vous et noms** — alignés sur les règles **à date** et par segment
  (même fonction que le prompt et que la QA, B-9) ; plages `from_chapter/to_chapter`
  respectées.
- **G-4 Critère de re-traduction** — seuls les écarts `blocking` rouvrent une
  traduction ; les `warning` sont rapportés (donnée de comparaison, invariant 5).

## 5. Fichiers touchés (principaux)

| Fichier | Lot | Changement |
|---|---|---|
| `src/factory/context/assembler.py` | A, C, D, F | hash alias/noyau/texte résumés, `core_limit`, genre, matrice dirigée, anti-spoiler, type de segment, budget de préfixe |
| `src/factory/context/alias_index.py` | D | frontières de mots par profil source, filtre de chapitre |
| `src/factory/translation/translator.py` | A, F | validation d'alignement, rappel des manquants, fenêtrage adaptatif |
| `src/factory/translation/pipeline.py` | A, B, F | statut par segment, comparaison sur statut publié, marge de score, réparation locale |
| `src/factory/translation/repair.py` | F | contexte complet, voisinage |
| `src/factory/translation/scene.py` | F | guide de style, `politeness` énuméré |
| `src/factory/qa/routing.py` | B | score MQM normalisé, gradation, re-juge sur confiance basse |
| `src/factory/qa/judge.py` | B | agrégation sans perte, confirmation, amorces, contexte étendu |
| `src/factory/qa/deterministic.py` | A, B | exhaustivité, nouveaux contrôles, ratio/nombres/dialogues/T-V réorientés |
| `src/factory/qa/generic.py` | B | **nouveau** : copie de source, script/langue, méta-texte, délimiteurs, n-grammes, encodage |
| `src/factory/models/qa.py` | B | `QaIssue.quote`, `DeterministicCheck.severity` |
| `src/factory/models/prepass.py` | C, D | genre, honorifique, auto-désignation, `disambiguator` |
| `src/factory/prepass/{map,reduce,style_guide,summaries}.py` | C, D | extraction enrichie, fusions avec contexte, guide sur extraits, résumés par la tête, état de fin d'arc |
| `src/factory/export/typography.py` + `languages.py` | E | `TypographyProfile`, profils, `fr` corrigé |
| `src/factory/export/epub.py` | E | titres traduits, libellés de profil, TOC hiérarchique, JSONL complet |
| `src/factory/audit/{arc_audit,invalidation}.py` | A, G | fonctions partagées, boucle fermée, dérive, règles à date |
| `src/factory/temporal/{book_workflow,activities/*}.py` | A, G | couture complète, point fixe, budget agrégé, boucle d'audit |
| `src/factory/db/orm.py` + migrations | C, E, G | `entities.gender`, marqueurs de personne, `audit_findings`, notes d'auteur |
| `src/factory/db/persist.py` | A, C | version de bible incluant alias/genre, lecture/écriture |
| `src/factory/config.py` | A, B, G | `second_chance_min_gain`, seuils QA, `audit_max_rounds`, `prompts_version="v5"` |
| `prompts/v5/*` | B, C, F | `judge.md`, `translate*.md`, `scene.md`, `repair.md`, `extract.md/json` |
| `webui/…` + `locales/parts/*.en.json` | C, G | genre éditable, résultats d'audit, indicateurs ; i18n |
| `docs/*`, `AGENTS.md` | tous | architecture §6–§10, rapport, CHECKLIST §4ter |
| `tests/…` | tous | cf. §7 |

## 6. Migration et compatibilité

### 6.1 Jalon de version partagé avec le plan nommage

Les deux plans (`plan-nommage-entites.md` et celui-ci) modifient des prompts et le rendu
du contexte ; **un seul jalon de version** doit les porter, sinon l'opérateur subit deux
invalidations complètes de l'œuvre.

- `Settings.prompts_version` : `"v4"` → **`"v5"`** (`config.py:99-104`), **une seule fois**.
  `prompts/v5/` est créé **par copie de `prompts/v4/`** par le **premier lot livré**,
  puis **complété** par les suivants (`namer.md` du plan nommage ; `judge.md`,
  `translate*.md`, `scene.md`, `repair.md`, `extract.md/json` de ce plan). Tant que
  `prompts_version` reste `"v4"`, aucun fichier de `prompts/v5/` n'est lu : on peut
  donc les préparer **sans effet**, puis basculer la version en **un seul commit**.
  Un fichier de `v5` livré **avant** la bascule peut être **complété en place**
  par les lots suivants : l'empreinte de contenu dans les clés (ci-dessous) rend
  chaque édition visible et n'invalide que l'étape concernée — la convention de
  `config.py` (« pas d'édition silencieuse d'une version livrée ») redevient
  ainsi **mécaniquement vérifiable** ; une nouvelle étiquette de version reste la
  voie d'une invalidation volontairement large.

  > **Conflit tranché et livré le 27/10 (empreinte de contenu des prompts)** :
  > la bascule avait eu lieu au plan nommage (N2) avec `v5/` = copie de `v4/` +
  > `namer.md` — les réécritures promues par ce plan (`judge.md`,
  > `translate*.md`…) sont des **modifications de fichiers déjà livrés**, que le
  > transchamp opérationnel (« les lots du plan qualité modifient `v5/` en
  > place ») autorisait mais que la convention ci-dessus interdisait. Le
  > garde-fou manquant était mécanique : les clés d'idempotence ne portaient que
  > le **nom** de version (`prompt_version="v5"`, `context_hash`), pas
  > l'empreinte du fichier — une édition en place ne re-jouait **rien**
  > (invariant 6 en esprit). **Décision livrée** : l'empreinte de **contenu** du
  > prompt **effectif** (texte réellement envoyé, fragment de contraintes
  > développé inclus) entre dans les clés d'appel **et** les clés de ligne de
  > chaque étape à prompt fichier — helper `prompt_fingerprint`
  > (`llm/client.py`), patron `_seeds_digest` de `judge_key` et de
  > `chapter_rule_idempotency_key`. Couverture : map (`extract.md` ou repli en
  > code), nommage (`namer.md`), scène, traduction, juge, réparation / seconde
  > chance, synonymes, `ui_locales` ; les prompts **en code** (revue, style,
  > résumés) restent versionnés par `prompt_version` (transchant connu) ;
  > `extract.json` est la doc du schéma, non lue par le code. L'édition de
  > `v5/` invalide **exactement** l'étape concernée (`judge.md` ne re-traduit
  > rien), **sans** marquer les traductions `stale` : le `context_hash` reste
  > l'ancrage de fraîcheur (source/bible/fenêtre/modèle) et la procédure
  > « invalidation volontaire » décide des re-traductions. Coût unique assumé :
  > les clés changent de forme, les appels déjà cachés sous l'ancienne forme ne
  > sont pas réutilisés au premier rejeu. Preuves :
  > `tests/unit/test_prompt_fingerprint.py`, `tests/unit/test_judge.py`
  > (`test_judge_key_tracks_prompt_content`), `tests/unit/test_scene.py`,
  > `tests/unit/test_open_fixes.py`, `tests/unit/test_second_chance.py`,
  > `tests/integration/test_translation_pipeline.py`.
- `CONTEXT_RENDER_VERSION` : `2` → **`3`** (`context/assembler.py:62`), **une seule
  fois**, au moment de la bascule ; ajouter la ligne d'historique correspondante au
  commentaire (`3` = hash complet alias/noyau/résumés, genre, type de segment dans la
  fenêtre, typos corrigées, anti-spoiler à date).
- **Séquençage** : A-1 (hash), A-7 (typos) et F-3 (type de segment) **préparés** dans
  leurs lots mais **activés ensemble** derrière cette bascule unique ; les lots qui ne
  changent ni prompt ni rendu (A-2…A-6, A-8, B-2…B-6, E, G) se livrent **indépendamment
  de la bascule**.
- **Numérotation des migrations Alembic** (dernière existante : `0019`) :

  | N° | Contenu | Plan |
  |---|---|---|
  | `0020` | `term_decisions.confidence` (nullable) | nommage (N5) |
  | `0021` | `qa_results.score_version`, `QaIssue.quote` persisté, sévérité des contrôles | qualité (lot B) |
  | `0022` | `chapter_author_notes` (V9, lot E-5), segment/drapeau `title` (E-4) | qualité (lot E) |
  | `0023` | `entities.gender` + `gender_from_chapter`, marqueurs de personne | qualité (lot C) |
  | `0024` | `audit_findings` (G-1) | qualité (lot G) |

  Les numéros suivent l'**ordre d'exécution du §8** (A → B → E → C → … → G) et sont
  **indicatifs** : chaque migration est **nullable, sans backfill**, et `down_revision`
  pointe sur la dernière **réellement fusionnée** au moment du commit — si l'ordre de
  livraison change, on renumérote avant fusion, jamais de numéro réservé d'avance.
- **Invalidation volontaire** : A-1 (hash complet), A-7 (typos) et F-3 (type dans la
  fenêtre) changent le rendu/hash → **toutes** les traductions deviennent `stale`.
  Procédure : **annoncer** l'impact (`impact_preview` exact avant écriture, même
  mécanisme que `bible/edit.py:175`), ne **pas** retraduire automatiquement :
  l'opérateur décide (coût), les œuvres terminées gardent leurs textes publiés.
- **Colonnes** nullables sans backfill (genre, marqueurs de personne) ; lecture
  tolérante des anciens guides de style (`chengyu`).
- **Titres** : segments `title` ajoutés **sans renuméroter** les segments existants
  (index dédié ou drapeau), pour ne pas casser les IDs stables (invariant 1) d'une
  œuvre déjà traduite.
- **Scores** : le nouveau score MQM n'est **pas comparable** à l'ancien ; les
  comparaisons « original vs proposition » (relecture) doivent recalculer l'original
  avec le même protocole (déjà le cas : `_evaluate_baseline_if_needed`) ; marquer
  `score_version` dans `qa_results` pour ne jamais comparer deux versions.
- **Rôles** : aucun rôle nouveau ici (le `namer` relève du plan nommage) ; B-4 utilise le
  rôle `judge` pour la confirmation ; G-2 utilise `analyst` (volume faible) — à
  documenter dans les cartes-guides.

## 7. Tests (priorités d'AGENTS.md)

**Unit (sans LLM)**
- *Contexte* : `context_hash` change si un alias est ajouté, si un texte de résumé
  change à version égale, si le noyau change ; stable sinon ; **parité**
  traduction/invalidation (fonction partagée). Déterminisme du contexte assemblé
  (test existant renforcé : alias à date, anti-spoiler chapitre 1 vs 300).
- *Alias* : frontières de mots par profil source (« Han » ≠ « Hannah »), scripts sans
  espaces (sous-chaîne), `_compact` conservant apostrophes/espaces latins.
- *Alignement* : doublons, superflus, manquants, second appel limité aux manquants.
- *Juge* : agrégation sans perte (critical par 1 passe conservé et confirmé), clé de vote
  sans sévérité, ordre des amorces ; score MQM normalisé (invariance à la taille de
  fenêtre : même densité de défauts → même score) ; verdict par segment.
- *Contrôles génériques* : `copy_of_source` (copie vs traduction, formes `keep` exclues),
  script de sortie, méta-texte, délimiteurs, n-grammes, encodage ; **exhaustivité**
  (tous les segments fautifs) ; gradation `blocking`/`warning` ; `check_numbers` à
  frontières (`3` ≠ « 2015 »), chiffres chinois ; `check_tu_vous` par segment et à date.
- *Typographie* : golden files **par profil** ; idempotence de propriété (Hypothesis) sur
  tous les profils. `fr` : **indépendance vis-à-vis du modèle** — « Quoi? », « Quoi ? »,
  « Quoi\u00a0? » et « Quoi\u202f? » donnent **exactement** le même résultat (normalisation
  puis insertion) ; garde `://`, `10:30`, nombres, balisage inline ; `fr-CA`/`fr_FR`
  résolus vers le profil `fr`. **Non-régression des comportements spécifiés** (les tests
  existants `test_typography.py:79,90-94,117-118` restent **verts sans modification**) :
  `1,234` préservé, casse des titres inchangée par défaut. Les nouvelles options
  (`title_case="sentence"`, `dialogue_style="dash"`) sont testées **séparément**, par
  profil, et ne s'activent que par déclaration explicite. Ordinaux : `1re` seulement si le
  genre est connu (lot C), sinon non touché + `warning`.
- *Genre* : extraction → réduction (vote pondéré, transition à date) → rendu →
  `context_hash` ; contrôle d'accord (`warning`) ; `unknown` jamais inventé.
- *Orchestration* : couture du dernier lot, point fixe borné, budget agrégé
  (`translate-*` + `seam-*`), `BudgetExceeded` non retryable.
- *Seconde chance* : comparaison sur statut publié, marge minimale, pas de remplacement
  `flagged` → `flagged` sans gain.
- *Notes d'auteur / titres* : persistance, export, segments `title` sans renumérotation.

**Intégration (LLM simulé)**
- Pipeline complet zh→fr, en→fr, ja→fr, ru→fr (non-régression multi-paires) : aucun
  contrôle en échec silencieux ; profil de repli signalé ; copie de source détectée sur
  en→fr.
- Boucle d'audit : un écart de bible injecté → re-traduction ciblée → ré-audit → plus
  d'écart ; arrêt si pas d'amélioration (pas de ping-pong).
- Reprise après crash sous Temporal : activités idempotentes avec le nouveau hash.

**Évaluation (protocole d'AGENTS.md)**
- Jeu annoté humainement par paire (≥ 30 segments stratifiés dialogue/action/poésie/lore
  dense) ; **au moins une œuvre peu diffusée** comme témoin (piège de contamination) ;
  grille MQM **identique** pour humain et machine.
- **Ablation par lot** (chaque lot mesuré séparément, **dans l'ordre d'exécution du §8**) :
  (0) état actuel, (1) + lot A, (2) + lot B (QA), (3) + lot E (typographie/export),
  (4) + lot C (genre), (5) + lot D (contexte), (6) + lot F (prompts), (7) + lot G (audit) ;
  métriques : score MQM humain, kappa juge/humain, taux de faux positifs/négatifs par
  contrôle, taux de segments `flagged`, coût et latence.
- **Seuils fixés avant mesure** (non révisables après) : `second_chance_min_gain = 0,05` ;
  `seuil_échec` MQM ; seuil de similarité `copy_of_source = 0,9` ; poids MQM
  25/5/1/0 ; `audit_max_rounds = 2`. Les seuils sans jeu annoté (ratio, confiance) sont
  **marqués non calibrés** dans `Settings` jusqu'à B-8.
- **Critère d'acceptation global** : kappa juge/humain ≥ seuil `calibration.py` sur chaque
  paire testée ; 0 segment « copie de source » non détecté sur le jeu adverse ; 0 écart de
  genre non signalé sur les personnages à genre connu.

## 8. Ordre d'exécution et critères d'acceptation

1. **Lot A** (correction : hash, `core_limit`, alignement, couture, budget, seconde
   chance, hygiène, dégradations visibles) → **une seule montée** de `CONTEXT_RENDER_VERSION`.
2. **Lot B** (QA : prompt juge v5, score MQM, verdict par segment, agrégation, contrôles
   génériques, gradation, contexte du juge, jeu annoté + calibration) — **la qualité devient
   mesurable**.
3. **Lot E** (typographie par profil, titres, notes d'auteur, profils manquants) — gain
   visible immédiat sur toute cible non française.
4. **Lot C** (genre et marqueurs de personne) — gain majeur zh/ja/ko→fr.
5. **Lot D** (contexte fidèle, alias source-aware, fusions, résumés, noyau, delta).
6. **Lot F** (prompts, scène, réparation, fenêtrage adaptatif) — mesuré par ablation.
7. **Lot G** (boucle d'audit fermée, dérive stylistique).

Le plan `docs/plan-nommage-entites.md` s'intercale **avant le lot D** (le `namer` alimente
le delta D-9 et la cohérence des décisions) mais n'a **aucune dépendance** avec A, B, E.

**Acceptation** : `mypy --strict`, `ruff`, suite complète verte à chaque lot ; chaque lot
livré avec son ablation mesurée ; aucune traduction publiée ne devient périmée sans
`context_hash` correspondant ; rerun sur même œuvre = mêmes clés (idempotence) ; aucun
contournement d'invariant.

## 9. Risques et garde-fous

- **Invalidation massive** à la montée de version : `impact_preview` exact avant écriture,
  aucune re-traduction automatique ; œuvres terminées préservées ; opérateur décide.
- **Coût** : juge (confirmation, contexte étendu, re-juge sur confiance basse), delta
  d'entités, audit LLM de dérive, fenêtrage adaptatif ajoutent des appels. Mitigations :
  confirmation limitée aux `critical`/`major` à minorité de passes, audit de dérive
  **échantillonné**, `review_max_decisions`-like borné, pilote de 20 chapitres pour
  extrapoler **avant** mise à l'échelle (AGENTS.md).
- **Régression zh→fr** : les chemins zh restent le cas de référence ; chaque lot a un test
  de non-régression zh→fr dédié. Les nouveaux contrôles démarrent en `warning` tant qu'ils
  ne sont pas calibrés — **jamais** de réparation déclenchée par un contrôle non calibré.
- **Faux positifs des nouveaux contrôles** (copie de source sur noms propres, langue de
  sortie sur citations assumées) : exclusions explicites (`keep`, citations `author_note`),
  seuils fixés avant mesure, gradation `warning` par défaut.
- **Biais d'auto-préférence** : juge, confirmation et seconde chance restent d'une
  **autre famille** que le traducteur ; garde-fou porté par l'admin (D-M9), rappelé dans
  les cartes-guides ; la **comparaison par paires aveugle** est préférée pour les
  sélections de candidats (T8).
- **Contamination** : œuvres célèbres probablement mémorisées ; le jeu annoté inclut une
  œuvre peu diffusée ; sinon on mesure de la mémorisation plutôt que de la traduction.
- **Dérive des seuils** : tout seuil est un **paramètre versionné** (`Settings`, `score_version`,
  date de calibration) ; changer un seuil change la clé de comparaison, jamais en silence.
- **Genre mal extrait** : une erreur de genre se propage partout → `unknown` préféré à
  l'invention, vote pondéré par les preuves, édition humaine prioritaire (`auteur=human`),
  invalidation ciblée par entité.
- **Dépendances** : `rapidfuzz` (et `lingua` optionnel) **épinglées** dans `uv.lock` ;
  dégradation sûre si absentes (contrôle désactivé, signalé).
- **Biais de langue** : aucune règle par paire dans le code ; tout vit dans les profils
  (`languages.py` reste la seule source de règles linguistiques par profil, règle déjà
  actée en CHECKLIST §0) ; revue de code dédiée sur ce point à chaque lot.
- **Hypothèses ◇ : chacune a un mécanisme de validation défini dans
  `docs/plan-validation-hypotheses.md`**, classé par ce qui peut réellement la trancher :
  **P** (propriété du code, test en CI) — idempotence NBSP/U+202F avant `»` (H1), couverture
  du `context_hash` par le texte des résumés (H4), anti-spoiler des alias (H3) ;
  **M** (mesure déterministe sans LLM) — effet du plafond de 100 fusions (H2), part de
  `risks` qui escalade (H7), faux positifs de `ratio` (H5) et de `tu_vous` (H6) ;
  **J** (jugement, hors CI) — biais de longueur du juge (H8), calibration de la confiance
  (H9). Une hypothèse n'est retirée du plan qu'avec un **verdict issu de données** ;
  une sonde sans données rend `skipped`, jamais `ok`. Les tests de la classe **P** sont à
  écrire **avant** les lots qu'ils guident (A-1, B-9, D-1, E).
